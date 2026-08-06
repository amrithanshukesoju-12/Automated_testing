"""Live Companion mode.

Attach (over the Chrome DevTools Protocol) to a browser the USER is driving and
*passively* audit every page they visit and every click they make — without ever
clicking or navigating on its own. Ideal for authenticated apps: the user logs in
and walks through the site while the QA team rides along and streams findings.

Usage: the user launches Chrome with a remote-debugging port, then this connects
to it. On disconnect (or Ctrl-C) it writes the usual HTML + JSON report.
"""
from __future__ import annotations

import asyncio
import functools
import hashlib
import http.server
import json
import os
import shutil
import socketserver
import threading
import time
import webbrowser
from typing import Callable, Dict, List, Optional

from .config import AgentConfig
from .llm import LLMClient
from .models import Category, Report, Severity, Status, TestCase, TestResult
from .reporter import Reporter

ProgressFn = Callable[[str], None]


def _noop(_: str) -> None:  # pragma: no cover
    pass


# Read-only structural accessibility heuristic (no axe injection — stays passive).
_A11Y_JS = r"""
() => {
  const out = [];
  const imgs = Array.from(document.querySelectorAll('img')).filter(i => !i.getAttribute('alt'));
  if (imgs.length) out.push({id:'image-alt', count: imgs.length, help:'Images missing alt text'});
  const noLabel = Array.from(document.querySelectorAll('input,select,textarea')).filter(i => {
    const t=(i.getAttribute('type')||'').toLowerCase();
    if(['hidden','submit','button'].includes(t)) return false;
    if(i.getAttribute('aria-label')||i.getAttribute('aria-labelledby')||i.getAttribute('title')) return false;
    if(i.id && document.querySelector(`label[for="${CSS.escape(i.id)}"]`)) return false;
    return !i.closest('label');
  });
  if(noLabel.length) out.push({id:'label', count:noLabel.length, help:'Form fields missing accessible labels'});
  if(!document.querySelector('h1')) out.push({id:'page-has-heading-one', count:1, help:'No H1 on page'});
  if(!document.querySelector('html[lang]')) out.push({id:'html-has-lang', count:1, help:'html element missing lang attribute'});
  if(!document.querySelector('main,[role=main]')) out.push({id:'landmark-one-main', count:1, help:'No main landmark'});
  return out;
}
"""

_PERF_JS = r"""
() => {
  const nav = performance.getEntriesByType('navigation')[0] || {};
  const paints = {};
  performance.getEntriesByType('paint').forEach(e => paints[e.name] = e.startTime);
  return {
    dom_content_loaded: Math.round(nav.domContentLoadedEventEnd || 0),
    load: Math.round(nav.loadEventEnd || 0),
    first_contentful_paint: Math.round(paints['first-contentful-paint'] || 0),
  };
}
"""

PERF_BUDGET = {"dom_content_loaded": 3000, "load": 5000, "first_contentful_paint": 2500}

# Injected once per page: reports the user's clicks on interactive elements back
# to Python (via the exposed __qaClick binding) so the dashboard can show the
# action trail — what the user *did*, not just what broke.
_CLICK_JS = r"""
() => {
  if (window.__qaClickAttached) return;
  window.__qaClickAttached = true;
  document.addEventListener('click', (e) => {
    try {
      const el = e.target.closest('button, a, [role=button], input[type=submit], input[type=button], [data-testid]');
      if (!el) return;
      const text = (el.innerText || el.value || el.getAttribute('aria-label') ||
                    el.getAttribute('title') || el.getAttribute('data-testid') || '').trim().slice(0, 60);
      window.__qaClick({ text: text, tag: el.tagName.toLowerCase() });
    } catch (_) {}
  }, true);
}
"""

# Read-only page fingerprint used to verify that a user action actually changed
# the UI (e.g. a created zone appearing). Counts list-like items, total nodes, and
# derives a small signature of the largest <canvas> (the 3D/detect viewer) so we
# can tell whether the viewer's pixels changed after a create/save.
_STATE_JS = r"""
() => {
  const items = document.querySelectorAll(
    'li,tr,[role=listitem],[role=row],[role=option],[class*="item" i],[class*="zone" i]').length;
  let canvasSig = null;
  const cs = Array.from(document.querySelectorAll('canvas'));
  if (cs.length) {
    let c = cs[0], area = 0;
    for (const x of cs){ const a = (x.width||0)*(x.height||0); if (a > area){ area = a; c = x; } }
    try {
      const o = document.createElement('canvas'); o.width = 24; o.height = 24;
      const g = o.getContext('2d'); g.drawImage(c, 0, 0, 24, 24);
      const d = g.getImageData(0, 0, 24, 24).data;
      let sum = 0, h = '';
      for (let i = 0; i < d.length; i += 4){ sum += d[i] + d[i+1] + d[i+2]; }
      for (let i = 0; i < d.length; i += 96){ h += (d[i] >> 4).toString(16); }
      canvasSig = h + ':' + Math.round(sum / (d.length / 4));
    } catch (e) { canvasSig = 'protected'; }
  }
  return { nodes: document.getElementsByTagName('*').length, items: items, canvasSig: canvasSig };
}
"""

# Button labels that imply the user expects a persistent change / new UI element.
_CREATE_WORDS = ("create", "add", "save", "apply", "submit", "new", "generate", "confirm", "done")

_DASH = "\u2014"  # em dash (kept out of f-string expressions for py3.9)

# Maps a live-alert kind -> (report Category, Severity) so bugs caught during a
# live session are written into the final HTML/JSON report, not just the
# real-time dashboard.
_ALERT_CATEGORY = {
    "functional": (Category.FUNCTIONAL, Severity.HIGH),
    "network": (Category.NETWORK, Severity.HIGH),
    "console error": (Category.CONSOLE, Severity.HIGH),
    "uncaught exception": (Category.CONSOLE, Severity.HIGH),
}

# Read-only parser for a "zones" (or similar) table/list. Pulls each row's
# name + volume + last-measured so we can verify a created zone is actually
# projected (non-zero volume, measured) — the app's own data is the oracle.
_ZONES_JS = r"""
() => {
  const measRe = /just now|never|\bago\b|\bmin\b|\bhour|\bday|\bsec|\d{1,2}:\d\d/i;
  const volCell = c => /^-{2,}$/.test(c) || /\d[\d,]*\.?\d*\s*ft/i.test(c);
  const out = [], seen = new Set();
  const els = document.querySelectorAll('tr,[role=row],li,div');
  for (const el of els) {
    const kids = el.children;
    if (kids.length < 2 || kids.length > 12) continue;
    const txt = (el.innerText || '').trim();
    if (!txt || txt.length > 160) continue;
    if (!/ft\b|-{2,}/i.test(txt)) continue;
    const cells = Array.from(kids).map(c => (c.innerText || '').trim()).filter(Boolean);
    if (cells.length < 2) continue;
    const vol = cells.find(volCell);
    if (vol === undefined) continue;
    const name = cells[0];
    if (!name || name.length > 60 || /volume/i.test(name)) continue;
    const meas = cells.find(c => measRe.test(c)) || '';
    if (seen.has(name)) continue;
    seen.add(name);
    out.push({ name: name, volume: vol, measured: meas });
  }
  return out.slice(0, 100);
}
"""


class _PageMonitor:
    """Per-page rolling buffers of console/network activity since last navigation."""

    def __init__(self) -> None:
        self.errors: List[str] = []
        self.warnings: List[str] = []
        self.net_failures: List[Dict] = []
        self.last_url: str = ""

    def reset(self, url: str) -> None:
        self.errors.clear()
        self.warnings.clear()
        self.net_failures.clear()
        self.last_url = url


class LiveCompanion:
    def __init__(self, cdp_url: str, config: AgentConfig, progress: Optional[ProgressFn] = None):
        self.cdp_url = cdp_url
        self.config = config
        self.progress = progress or _noop
        self.report = Report(config={
            "url": f"(live session via {cdp_url})",
            "feature": config.feature,
            "mode": "live-companion",
            "ai_enabled": config.ai_enabled,
        })
        self._monitors: Dict[int, _PageMonitor] = {}
        self._page_ids: Dict[object, int] = {}
        self._counter = 0
        self._audit_seq = 0
        self._seen_bugs: set = set()
        self._bug_count = 0
        # -- live dashboard state -------------------------------------- #
        self.run_dir: str = ""
        self.dashboard_url: str = ""
        self._httpd: Optional[socketserver.TCPServer] = None
        self._session_start = time.time()
        self._status = "starting"
        self._current_url = ""
        self._bugs: List[Dict] = []
        self._pages: Dict[str, Dict] = {}      # url -> record (insertion-ordered)
        self._warn_count = 0
        self._lock = threading.Lock()
        # -- user-action tracking (passed clicks + successful calls) ---- #
        self._actions: List[Dict] = []
        self._action_count = 0
        self._pass_count = 0
        self._pending_click: Optional[Dict] = None
        # -- functional outcome verification --------------------------- #
        self._shots_dir = ""
        self._last_create: Optional[Dict] = None   # a create/save that succeeded recently
        self._func_issues = 0
        self._func_passes = 0
        self._flagged_zones: set = set()           # dedup zone-volume findings

    # -- attribution helpers ------------------------------------------- #
    def _say(self, agent: str, msg: str) -> None:
        self.progress(f"{agent}: {msg}")

    def _short(self, url: str, n: int = 70) -> str:
        return url if len(url) <= n else url[: n - 1] + "\u2026"

    # -- noise filtering ----------------------------------------------- #
    @staticmethod
    def _is_app_url(url: str) -> bool:
        """True only for real web app pages (skip Chrome/browser-internal noise)."""
        if not url:
            return False
        for prefix in ("chrome://", "chrome-extension://", "devtools://",
                       "about:", "edge://", "view-source:"):
            if url.startswith(prefix):
                return False
        return url.startswith("http://") or url.startswith("https://")

    @staticmethod
    def _registrable(host: str) -> str:
        parts = host.split(":")[0].split(".")
        return ".".join(parts[-2:]) if len(parts) >= 2 else host

    def _same_site(self, resource_url: str, page_url: str) -> bool:
        """Only care about requests to the app itself, not 3rd-party widgets/CDNs."""
        try:
            from urllib.parse import urlparse
            rh = self._registrable(urlparse(resource_url).netloc)
            ph = self._registrable(urlparse(page_url).netloc)
            return bool(rh) and rh == ph
        except Exception:  # noqa: BLE001
            return True

    def _alert(self, kind: str, detail: str, url: str = "") -> None:
        """Loud, de-duplicated bug alert so the user can watch hands-free."""
        sig = f"{kind}|{detail}"
        if sig in self._seen_bugs:
            return
        self._seen_bugs.add(sig)
        self._bug_count += 1
        self._bugs.append({
            "n": self._bug_count,
            "time": time.strftime("%H:%M:%S"),
            "kind": kind,
            "detail": detail,
            "url": url or self._current_url,
        })
        page_url = url or self._current_url
        if page_url in self._pages:
            self._pages[page_url]["status"] = "failed"
            self._pages[page_url]["bugs"] = self._pages[page_url].get("bugs", 0) + 1
        # Record it in the report too, so the final HTML/JSON shows the finding
        # under the right category (functionality/console/network).
        cat, sev = _ALERT_CATEGORY.get(kind, (Category.FUNCTIONAL, Severity.HIGH))
        self._add(f"bug{self._bug_count}", kind.replace(" ", "-"), cat, sev,
                  Status.FAILED, detail, page_url, {"kind": kind})
        self.progress(f"[bold red]\U0001F41E BUG #{self._bug_count} [{kind}][/bold red] {detail}")
        self._write_state()

    # -- user actions (what passed) ------------------------------------ #
    def _record_action(self, kind: str, label: str, url: str = "", detail: str = "") -> None:
        """kind: 'click' (user did something) or 'pass' (action succeeded)."""
        self._action_count += 1
        if kind == "pass":
            self._pass_count += 1
        self._actions.append({
            "n": self._action_count,
            "time": time.strftime("%H:%M:%S"),
            "kind": kind,
            "label": label,
            "detail": detail,
            "url": url or self._current_url,
        })
        icon = "\u2705" if kind == "pass" else "\U0001F5B1"
        self.progress(f"Marco (SDET): {icon} {label}")
        self._write_state()

    def _on_click(self, source, arg) -> None:
        try:
            text = (arg or {}).get("text") or ""
            tag = (arg or {}).get("tag") or "element"
        except Exception:  # noqa: BLE001
            text, tag = "", "element"
        label = f"clicked \u201c{text}\u201d" if text else f"clicked <{tag}>"
        self._pending_click = {"label": (f"\u201c{text}\u201d" if text else f"<{tag}>"),
                               "time": time.time(),
                               "create_intent": any(w in text.lower() for w in _CREATE_WORDS)}
        self._record_action("click", label, self._current_url)

    @staticmethod
    def _friendly(method: str, url: str) -> str:
        from urllib.parse import urlparse
        path = urlparse(url).path
        low = path.lower()
        verb = {"POST": "created", "PUT": "updated", "PATCH": "updated", "DELETE": "deleted"}.get(method, method)
        noun = None
        for key, name in (("rois", "Zone"), ("zones", "Zone"), ("assets", "Zone"), ("sync", "Zone sync"),
                          ("edge_device", "Edge device"), ("notifications", "Notification"),
                          ("users", "User"), ("sites", "Site"), ("access", "Access")):
            if key in low:
                noun = name
                break
        if noun:
            if "sync" in low:
                return "Zone sync succeeded"
            return f"{noun} {verb}"
        short = path if len(path) <= 46 else "\u2026" + path[-45:]
        return f"{method} {short} ok"

    @staticmethod
    def _vol_number(vol: str):
        import re
        m = re.search(r"[\d][\d,]*\.?\d*", vol or "")
        if not m:
            return None
        try:
            return float(m.group(0).replace(",", ""))
        except Exception:  # noqa: BLE001
            return None

    @classmethod
    def _zone_defect(cls, z: Dict) -> str:
        """Return a human reason if a zone row looks un-projected, else ''."""
        import re
        vol = (z.get("volume") or "").strip()
        meas = (z.get("measured") or "").strip().lower()
        if vol == "" or re.match(r"^-{2,}$", vol):
            return "has no projected volume (shows \u2014)"
        n = cls._vol_number(vol)
        if n is not None and n == 0:
            return "has 0.00 volume (nothing projected)"
        if "never" in meas:
            return "was never measured"
        return ""

    def _note_success(self, method: str, url: str, status: int, resource_type: str, page_url: str) -> None:
        method = (method or "GET").upper()
        is_mutation = method in ("POST", "PUT", "PATCH", "DELETE")
        pend = self._pending_click
        recent_click = bool(pend and (time.time() - pend["time"] < 6))
        if is_mutation:
            label = self._friendly(method, url)
            create_intent = bool(recent_click and pend.get("create_intent"))
            if recent_click:
                label = f"{pend['label']} \u2192 {label}"
                self._pending_click = None
            self._record_action("pass", label, page_url,
                                 detail=f"{method} {self._short(url)} \u2192 {status}")
            # Arm a functional check: the server accepted a create/update; the next
            # audit of a page we've seen before should show the change take effect.
            if method in ("POST", "PUT", "PATCH") and (create_intent or method == "POST"):
                low = url.lower()
                is_zone = any(k in low for k in ("rois", "zones", "/assets"))
                self._last_create = {"label": label, "time": time.time(), "is_zone": is_zone,
                                     "is_create": method == "POST",
                                     "detail": f"{method} {self._short(url)} \u2192 {status}"}
        elif recent_click and resource_type in ("xhr", "fetch"):
            from urllib.parse import urlparse
            path = urlparse(url).path
            self._record_action("pass", f"{pend['label']} \u2192 verified",
                                 page_url, detail=f"GET {self._short(path)} \u2192 {status}")
            self._pending_click = None

    # -- public entrypoint --------------------------------------------- #
    def run(self, run_dir: str) -> Report:
        self.run_dir = run_dir
        self._shots_dir = os.path.join(run_dir, "shots")
        os.makedirs(self._shots_dir, exist_ok=True)
        self._start_dashboard(run_dir)
        try:
            asyncio.run(self._run_async())
        except KeyboardInterrupt:  # pragma: no cover - interactive
            self._say("Alex (QA Lead)", "session ended by user")
        self._status = "stopped"
        self._write_state()
        self.report.finished_at = time.time()
        reporter = Reporter(LLMClient(self.config))
        paths = reporter.write(self.report, run_dir)
        self.report.config["report_paths"] = paths
        self._write_state()
        self._say("Nadia (Release Manager)",
                  f"verdict {self.report.verdict()} -> {paths['html']}")
        return self.report

    async def _run_async(self) -> None:
        from playwright.async_api import async_playwright

        async with async_playwright() as pw:
            self._say("Alex (QA Lead)", f"connecting to your Chrome at {self.cdp_url} ...")
            self._status = "connecting"
            self._write_state()
            browser = await pw.chromium.connect_over_cdp(self.cdp_url)
            contexts = browser.contexts or [await browser.new_context()]
            self._status = "connected"
            self._write_state()
            self._say("Alex (QA Lead)",
                      "connected. Walk through the site — I'll audit passively. Press Ctrl-C to stop.")

            disconnected = asyncio.Event()
            browser.on("disconnected", lambda: disconnected.set())

            for ctx in contexts:
                # Expose the click reporter + auto-inject the listener on every page.
                try:
                    await ctx.expose_binding("__qaClick", lambda source, arg: self._on_click(source, arg))
                    await ctx.add_init_script(f"({_CLICK_JS})()")
                except Exception:  # noqa: BLE001
                    pass
                ctx.on("page", lambda page: self._attach_page(page))
                for page in ctx.pages:
                    self._attach_page(page)
                    # Attach the click listener to already-open pages too.
                    try:
                        await page.evaluate(_CLICK_JS)
                    except Exception:  # noqa: BLE001
                        pass
                    # Audit whatever is already on screen.
                    asyncio.create_task(self._audit(page, reason="initial"))

            await disconnected.wait()
            self._status = "disconnected"
            self._write_state()
            self._say("Alex (QA Lead)", "browser disconnected")

    # -- attachment ---------------------------------------------------- #
    def _attach_page(self, page) -> None:
        if page in self._page_ids:
            return
        self._counter += 1
        pid = self._counter
        self._page_ids[page] = pid
        self._monitors[pid] = _PageMonitor()

        def on_console(msg):
            if not self._is_app_url(page.url):
                return
            mon = self._monitors[pid]
            if msg.type == "error":
                mon.errors.append(msg.text)
                self._alert("console error", msg.text[:200], page.url)
            elif msg.type == "warning":
                mon.warnings.append(msg.text)
                self._warn_count += 1

        def on_pageerror(err):
            if not self._is_app_url(page.url):
                return
            self._monitors[pid].errors.append(f"pageerror: {err}")
            self._alert("uncaught exception", str(err)[:200], page.url)

        def on_response(resp):
            try:
                if not (self._is_app_url(page.url) and self._same_site(resp.url, page.url)):
                    return
                req = resp.request
                if resp.status >= 400:
                    self._monitors[pid].net_failures.append(
                        {"url": resp.url, "status": resp.status, "method": req.method})
                    self._alert("network", f"{req.method} {self._short(resp.url)} -> {resp.status}", page.url)
                else:
                    self._note_success(req.method, resp.url, resp.status, req.resource_type, page.url)
            except Exception:  # noqa: BLE001
                pass

        def on_requestfailed(req):
            if not (self._is_app_url(page.url) and self._same_site(req.url, page.url)):
                return
            # Requests canceled by navigation surface as failures but aren't bugs.
            failure = ""
            try:
                failure = req.failure or ""
            except Exception:  # noqa: BLE001
                failure = ""
            low = failure.lower()
            if "err_aborted" in low or "cancel" in low:
                return
            self._monitors[pid].net_failures.append({"url": req.url, "status": "failed", "method": req.method})
            self._alert("network", f"{req.method} {self._short(req.url)} -> failed ({failure or 'network error'})", page.url)

        def on_framenavigated(frame):
            if frame == page.main_frame:
                self._monitors[pid].reset(frame.url)
                if self._is_app_url(frame.url):
                    self._current_url = frame.url
                    self._record_page(frame.url)
                    self._say("Ellie (Exploratory)", f"you are on -> {self._short(frame.url)}")
                    self._write_state()
                    asyncio.create_task(self._audit(page, reason="navigation"))

        page.on("console", on_console)
        page.on("pageerror", on_pageerror)
        page.on("response", on_response)
        page.on("requestfailed", on_requestfailed)
        page.on("framenavigated", on_framenavigated)
        page.on("close", lambda: self._page_ids.pop(page, None))

    # -- passive audit ------------------------------------------------- #
    async def _audit(self, page, reason: str) -> None:
        pid = self._page_ids.get(page)
        if pid is None:
            return
        try:
            if not self._is_app_url(page.url):
                return
            try:
                await page.wait_for_load_state("networkidle", timeout=4000)
            except Exception:  # noqa: BLE001
                pass
            url = page.url
            self._current_url = url
            try:
                title = await page.title()
            except Exception:  # noqa: BLE001
                title = ""
            self._audit_seq += 1
            slug = f"live{self._audit_seq}"
            mon = self._monitors[pid]
            rec = self._record_page(url, title)

            # Screenshot evidence + UI fingerprint (for functional verification).
            prev_fp = rec.get("fp")
            shot_rel = await self._snap(page, url)
            if shot_rel:
                rec["shot"] = shot_rel
            try:
                fp = await page.evaluate(_STATE_JS)
            except Exception:  # noqa: BLE001
                fp = {}
            rec["fp"] = fp

            # Parse the zones table (the app's own data = our functional oracle).
            try:
                zones = await page.evaluate(_ZONES_JS)
            except Exception:  # noqa: BLE001
                zones = []
            prev_zones = rec.get("zones")
            rec["zones"] = zones
            rec["zones_bad"] = self._audit_zones(zones, url)

            # Logging (Ravi)
            errs, warns, nets = list(mon.errors), list(mon.warnings), list(mon.net_failures)
            if errs or nets:
                st, sev, msg = Status.FAILED, Severity.HIGH, f"{len(errs)} error(s), {len(nets)} failed request(s)"
            elif warns:
                st, sev, msg = Status.WARNING, Severity.MEDIUM, f"{len(warns)} console warning(s)"
            else:
                st, sev, msg = Status.PASSED, Severity.MEDIUM, "clean logs"
            self._add(slug, "logging", Category.LOGGING, sev, st, msg, url,
                      {"errors": errs[:10], "warnings": warns[:10], "network_failures": nets[:10]})
            self._say("Ravi (Reliability)", f"log audit @ {self._short(url)} :: {msg}")
            # Reflect network/log status on the page record (unless already failed by a bug).
            if rec.get("status") != "failed":
                rec["status"] = {"failed": "failed", "warning": "warning", "passed": "clean"}[st.value] \
                    if st.value in ("failed", "warning", "passed") else "clean"

            # Accessibility (Sam) — read-only heuristic
            try:
                issues = await page.evaluate(_A11Y_JS)
            except Exception:  # noqa: BLE001
                issues = []
            rec["a11y"] = [i["id"] for i in issues]
            if issues:
                self._add(slug, "a11y", Category.ACCESSIBILITY, Severity.MEDIUM, Status.WARNING,
                          f"{len(issues)} structural a11y issue type(s)", url, {"violations": issues})
                self._say("Sam (Accessibility)",
                          f"a11y @ {self._short(url)} :: " + ", ".join(i["id"] for i in issues))

            # Performance (Dana)
            try:
                metrics = await page.evaluate(_PERF_JS)
            except Exception:  # noqa: BLE001
                metrics = {}
            rec["perf"] = metrics
            if metrics:
                breaches = {k: metrics[k] for k, b in PERF_BUDGET.items() if metrics.get(k, 0) > b}
                rec["perf_breach"] = bool(breaches)
                if breaches:
                    self._add(slug, "perf", Category.PERFORMANCE, Severity.MEDIUM, Status.WARNING,
                              "over budget: " + ", ".join(f"{k}={v}ms" for k, v in breaches.items()),
                              url, {"metrics": metrics, "budget": PERF_BUDGET})
                    self._say("Dana (Performance)", f"perf @ {self._short(url)} :: over budget")

            # Functional outcome check: did a recent create/save actually change the UI?
            self._verify_outcome(url, prev_fp, fp, rec, prev_zones)
            self._write_state()
        except Exception as exc:  # noqa: BLE001
            self._say("Alex (QA Lead)", f"audit skipped ({str(exc)[:80]})")

    # -- functional verification helpers ------------------------------- #
    async def _snap(self, page, url: str) -> str:
        if not self._shots_dir:
            return ""
        try:
            h = hashlib.md5(url.encode("utf-8")).hexdigest()[:10]
            cur = os.path.join(self._shots_dir, f"{h}.png")
            prev = os.path.join(self._shots_dir, f"{h}_prev.png")
            if os.path.exists(cur):
                try:
                    shutil.copyfile(cur, prev)
                except Exception:  # noqa: BLE001
                    pass
            await page.screenshot(path=cur, full_page=False, timeout=4000)
            return f"shots/{h}.png"
        except Exception:  # noqa: BLE001
            return ""

    def _audit_zones(self, zones: List[Dict], url: str) -> int:
        """Standing audit: flag any zone that isn't projected (--, 0.00, or never
        measured). Deduplicated per zone so it reports each defect once."""
        bad = 0
        missing_names: List[str] = []
        for z in zones:
            reason = self._zone_defect(z)
            if not reason:
                continue
            bad += 1
            missing_names.append(z["name"])
            key = f"{url}|{z['name']}|{reason}"
            if key in self._flagged_zones:
                continue
            self._flagged_zones.add(key)
            self._func_issues += 1
            vol = z.get("volume") or _DASH
            meas = z.get("measured") or "n/a"
            self._alert("functional",
                        f"Zone \u201c{z['name']}\u201d {reason} "
                        f"(volume {vol}, last measured {meas}) "
                        f"\u2014 present in the list but not rendered/measured in the 3D viewer",
                        url)
        # Count-level mismatch: created (list rows) vs rendered in the 3D viewer
        # (zones with a real, measured volume). Surfaced once per composition.
        created = len(zones)
        if created and bad:
            rendered = created - bad
            shown = ", ".join(missing_names[:8]) + ("\u2026" if len(missing_names) > 8 else "")
            self._alert("functional",
                        f"Zone count mismatch: {created} zone(s) created but only "
                        f"{rendered} rendered in the 3D viewer \u2014 {bad} missing "
                        f"from the viewer ({shown})",
                        url)
        return bad

    def _verify_outcome(self, url: str, prev_fp: Optional[Dict], fp: Dict, rec: Dict,
                        prev_zones: Optional[List[Dict]]) -> None:
        lc = self._last_create
        if not lc or (time.time() - lc["time"] > 15):
            return
        h = hashlib.md5(url.encode("utf-8")).hexdigest()[:10]
        evidence = f"before: shots/{h}_prev.png  after: shots/{h}.png"

        # Zone/ROI create -> verify the NEW zone actually projects (non-zero volume).
        if lc.get("is_zone"):
            cur = rec.get("zones") or []
            prev = prev_zones or []
            prev_names = {z["name"] for z in prev}
            new_zones = [z for z in cur if z["name"] not in prev_names]
            if new_zones:
                for z in new_zones:
                    reason = self._zone_defect(z)
                    if reason:
                        self._func_issues += 1
                        self._alert("functional",
                                    f"Zone \u201c{z['name']}\u201d was created but {reason} "
                                    f"\u2014 it is NOT rendered in the 3D viewer ({evidence})", url)
                    else:
                        self._func_passes += 1
                        self._record_action("pass",
                                            f"Zone \u201c{z['name']}\u201d created and projected "
                                            f"(volume {z.get('volume')})", url)
                self._last_create = None
                return

            # No newly-named zone row matched. A zone create is only a real pass
            # if the number of *projected* zones (real, measured volume = rendered
            # in the 3D viewer) went up. If a row was added to the list but the
            # projected count did NOT rise, the zone was added to the list but
            # never created in the 3D viewer -> flag it (do NOT call it a pass).
            def _proj(zs: List[Dict]) -> int:
                return sum(1 for z in zs if not self._zone_defect(z))

            prev_proj, cur_proj = _proj(prev), _proj(cur)
            if cur_proj > prev_proj:
                self._func_passes += 1
                self._record_action("pass",
                                    f"{lc['label']} \u2014 new zone rendered in the 3D viewer "
                                    f"(projected {prev_proj}\u2192{cur_proj})", url)
            elif len(cur) > len(prev):
                self._func_issues += 1
                self._alert("functional",
                            f"{lc['label']}: zone added to the list but NOT created in the "
                            f"3D viewer (no new projected volume; list {len(prev)}\u2192{len(cur)}) "
                            f"({evidence})", url)
            else:
                self._record_action("click",
                                    f"{lc['label']} \u2014 no zone rendered yet "
                                    f"(verifying via standing audit)", url, detail=evidence)
            self._last_create = None
            return

        # Generic (non-zone) create/update: confirm *something* changed, but never
        # hard-fail (an update may legitimately not add a list row).
        if prev_fp and fp and fp.get("items", 0) > prev_fp.get("items", 0):
            self._func_passes += 1
            self._record_action("pass",
                                f"{lc['label']} \u2014 change visible in UI "
                                f"(list {prev_fp.get('items')}\u2192{fp.get('items')})", url)
        else:
            self._record_action("click",
                                f"{lc['label']} \u2014 no visible list change (verify via screenshots)",
                                url, detail=evidence)
        self._last_create = None

    def _add(self, slug: str, kind: str, cat: Category, sev: Severity, status: Status,
             msg: str, url: str, details: Dict) -> None:
        case = TestCase(id=f"{kind}-{slug}", title=f"{cat.value}: {self._short(url, 60)}",
                        category=cat, severity=sev, description="Live passive audit.")
        self.report.results.append(TestResult(case, status, msg, details={**details, "url": url}))

    # -- live dashboard ------------------------------------------------ #
    def _record_page(self, url: str, title: str = "") -> Dict:
        rec = self._pages.get(url)
        if rec is None:
            rec = {
                "url": url,
                "title": title,
                "first_seen": time.strftime("%H:%M:%S"),
                "visits": 0,
                "status": "auditing",
                "bugs": 0,
                "a11y": [],
                "perf": {},
                "perf_breach": False,
            }
            self._pages[url] = rec
        if title:
            rec["title"] = title
        rec["visits"] += 1
        rec["last_seen"] = time.strftime("%H:%M:%S")
        return rec

    def _state(self) -> Dict:
        pages = list(self._pages.values())
        return {
            "status": self._status,
            "cdp_url": self.cdp_url,
            "feature": self.config.feature or "",
            "started_at": self._session_start,
            "updated_at": time.time(),
            "elapsed_s": int(time.time() - self._session_start),
            "current_url": self._current_url,
            "counts": {
                "pages": len(pages),
                "bugs": self._bug_count,
                "warnings": self._warn_count,
                "clean_pages": sum(1 for p in pages if p.get("status") == "clean"),
                "actions_passed": self._pass_count,
                "functional_issues": self._func_issues,
                "functional_passes": self._func_passes,
            },
            "bugs": list(reversed(self._bugs))[:100],
            "actions": list(reversed(self._actions))[:100],
            "pages": pages,
        }

    def _write_state(self) -> None:
        if not self.run_dir:
            return
        try:
            with self._lock:
                path = os.path.join(self.run_dir, "live.json")
                tmp = path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(self._state(), fh)
                os.replace(tmp, path)
        except Exception:  # noqa: BLE001
            pass

    def _start_dashboard(self, run_dir: str) -> None:
        os.makedirs(run_dir, exist_ok=True)
        with open(os.path.join(run_dir, "live_dashboard.html"), "w", encoding="utf-8") as fh:
            fh.write(_DASHBOARD_HTML)
        self._write_state()

        class _QuietHandler(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *a):  # noqa: D401 - silence request logs
                pass

        try:
            handler = functools.partial(_QuietHandler, directory=run_dir)
            httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
            httpd.allow_reuse_address = True
            self._httpd = httpd
            port = httpd.server_address[1]
            self.dashboard_url = f"http://127.0.0.1:{port}/live_dashboard.html"
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            self._say("Alex (QA Lead)", f"live dashboard -> {self.dashboard_url}")
            try:
                webbrowser.open(self.dashboard_url)
            except Exception:  # noqa: BLE001
                pass
        except Exception as exc:  # noqa: BLE001
            self._say("Alex (QA Lead)", f"dashboard server unavailable ({str(exc)[:60]}); live.json still updates")


_DASHBOARD_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>QA Live Companion</title>
<style>
  :root{
    --bg:#0b0f17; --panel:#141b26; --panel2:#1b2431; --line:#26303f;
    --txt:#e6edf3; --muted:#8b98a9; --accent:#4f9dff;
    --ok:#2ecc71; --warn:#f1c40f; --bad:#ff5c5c;
  }
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--txt);
    font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;}
  header{display:flex;align-items:center;gap:16px;padding:14px 22px;
    border-bottom:1px solid var(--line);background:var(--panel);position:sticky;top:0;z-index:5}
  header h1{font-size:16px;margin:0;font-weight:600;letter-spacing:.2px}
  .dot{width:10px;height:10px;border-radius:50%;background:var(--muted);display:inline-block}
  .dot.connected{background:var(--ok);box-shadow:0 0 0 4px rgba(46,204,113,.15)}
  .dot.connecting{background:var(--warn)}
  .dot.disconnected,.dot.stopped{background:var(--bad)}
  .pill{font-size:12px;color:var(--muted);border:1px solid var(--line);
    padding:3px 9px;border-radius:999px}
  .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:14px;padding:18px 22px}
  .card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:16px}
  .card .n{font-size:30px;font-weight:700}
  .card .l{color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.6px}
  .card.bad .n{color:var(--bad)} .card.ok .n{color:var(--ok)} .card.warn .n{color:var(--warn)}
  .cols{display:grid;grid-template-columns:1fr 1fr 1fr;gap:14px;padding:0 22px 26px}
  @media(max-width:1100px){.cols{grid-template-columns:1fr}}
  .section{background:var(--panel);border:1px solid var(--line);border-radius:12px;overflow:hidden}
  .section h2{font-size:13px;margin:0;padding:12px 16px;border-bottom:1px solid var(--line);
    color:var(--muted);text-transform:uppercase;letter-spacing:.6px;font-weight:600}
  .feed{max-height:60vh;overflow:auto}
  .bug{display:flex;gap:10px;padding:11px 16px;border-bottom:1px solid var(--line)}
  .bug:last-child{border-bottom:0}
  .bug .b-n{color:var(--bad);font-weight:700;min-width:34px}
  .bug .b-body{flex:1;min-width:0}
  .bug .b-kind{display:inline-block;font-size:11px;color:var(--bad);
    border:1px solid rgba(255,92,92,.4);border-radius:6px;padding:1px 6px;margin-right:6px}
  .bug .b-detail{word-break:break-all;color:var(--txt)}
  .bug .b-url{color:var(--muted);font-size:12px;word-break:break-all}
  .bug .b-time{color:var(--muted);font-size:12px;white-space:nowrap}
  .act{display:flex;gap:10px;padding:11px 16px;border-bottom:1px solid var(--line)}
  .act:last-child{border-bottom:0}
  .act .a-ico{min-width:20px;font-size:15px}
  .act .a-body{flex:1;min-width:0}
  .act .a-label{color:var(--txt)}
  .act.pass .a-label{color:var(--ok)}
  .act .a-detail{color:var(--muted);font-size:12px;word-break:break-all}
  .act .a-time{color:var(--muted);font-size:12px;white-space:nowrap}
  table{width:100%;border-collapse:collapse}
  th,td{text-align:left;padding:9px 16px;border-bottom:1px solid var(--line);font-size:13px;vertical-align:top}
  th{color:var(--muted);font-weight:600;font-size:11px;text-transform:uppercase;letter-spacing:.5px}
  td .u{word-break:break-all}
  .badge{font-size:11px;padding:2px 8px;border-radius:999px;white-space:nowrap}
  .badge.clean{background:rgba(46,204,113,.15);color:var(--ok)}
  .badge.warning{background:rgba(241,196,15,.15);color:var(--warn)}
  .badge.failed{background:rgba(255,92,92,.15);color:var(--bad)}
  .badge.auditing{background:rgba(139,152,169,.15);color:var(--muted)}
  .current{padding:10px 22px;color:var(--muted);font-size:13px}
  .current b{color:var(--accent);word-break:break-all}
  .empty{padding:24px 16px;color:var(--muted);text-align:center}
  .tag{font-size:11px;color:var(--muted)}
  a{color:var(--accent)}
</style>
</head>
<body>
<header>
  <span class="dot" id="dot"></span>
  <h1>QA Live Companion</h1>
  <span class="pill" id="statusPill">starting</span>
  <span class="pill" id="elapsed">0s</span>
  <span class="pill" id="feature" style="display:none"></span>
  <span style="flex:1"></span>
  <span class="pill"><a id="reportLink" href="report.html" target="_blank">Open full report</a></span>
</header>

<div class="current">Currently on: <b id="current">—</b></div>

<div class="grid">
  <div class="card"><div class="n" id="cPages">0</div><div class="l">Pages visited</div></div>
  <div class="card ok"><div class="n" id="cActions">0</div><div class="l">Actions passed</div></div>
  <div class="card ok"><div class="n" id="cVerified">0</div><div class="l">UI outcomes verified</div></div>
  <div class="card bad"><div class="n" id="cBugs">0</div><div class="l">Bugs found</div></div>
  <div class="card warn"><div class="n" id="cWarn">0</div><div class="l">Warnings</div></div>
  <div class="card ok"><div class="n" id="cClean">0</div><div class="l">Clean pages</div></div>
</div>

<div class="cols">
  <div class="section">
    <h2>User actions (what passed)</h2>
    <div class="feed" id="actions"><div class="empty">No actions yet — click around and successful actions show here.</div></div>
  </div>
  <div class="section">
    <h2>Live bug feed</h2>
    <div class="feed" id="bugs"><div class="empty">No bugs yet — browse the app and issues will appear here.</div></div>
  </div>
  <div class="section">
    <h2>Pages timeline</h2>
    <div class="feed">
      <table>
        <thead><tr><th>Page</th><th>Status</th><th>Notes</th></tr></thead>
        <tbody id="pages"><tr><td colspan="3" class="empty">Waiting for navigation…</td></tr></tbody>
      </table>
    </div>
  </div>
</div>

<script>
function esc(s){return (s||"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));}
function linkify(s){return esc(s).replace(/shots\/[\w]+\.png/g,m=>`<a href="${m}" target="_blank">${m.includes('_prev')?'before ↗':'after ↗'}</a>`);}
function fmtElapsed(s){const m=Math.floor(s/60),ss=s%60;return m?`${m}m ${ss}s`:`${ss}s`;}
async function tick(){
  try{
    const r = await fetch('live.json?t='+Date.now(), {cache:'no-store'});
    if(!r.ok) return;
    const d = await r.json();
    const st = d.status||'';
    document.getElementById('dot').className = 'dot '+st;
    document.getElementById('statusPill').textContent = st;
    document.getElementById('elapsed').textContent = fmtElapsed(d.elapsed_s||0);
    if(d.feature){const f=document.getElementById('feature');f.style.display='';f.textContent='feature: '+d.feature;}
    document.getElementById('current').textContent = d.current_url || '—';
    const c = d.counts||{};
    document.getElementById('cPages').textContent = c.pages||0;
    document.getElementById('cActions').textContent = c.actions_passed||0;
    document.getElementById('cVerified').textContent = c.functional_passes||0;
    document.getElementById('cBugs').textContent = c.bugs||0;
    document.getElementById('cWarn').textContent = c.warnings||0;
    document.getElementById('cClean').textContent = c.clean_pages||0;

    const acts = d.actions||[];
    const awrap = document.getElementById('actions');
    if(!acts.length){ awrap.innerHTML='<div class="empty">No actions yet — click around and successful actions show here.</div>'; }
    else{
      awrap.innerHTML = acts.map(a=>`
        <div class="act ${a.kind}">
          <div class="a-ico">${a.kind==='pass'?'\u2705':'\ud83d\uddb1'}</div>
          <div class="a-body">
            <div class="a-label">${esc(a.label)}</div>
            ${a.detail?`<div class="a-detail">${linkify(a.detail)}</div>`:''}
          </div>
          <div class="a-time">${esc(a.time||'')}</div>
        </div>`).join('');
    }

    const bugs = d.bugs||[];
    const bwrap = document.getElementById('bugs');
    if(!bugs.length){ bwrap.innerHTML='<div class="empty">No bugs yet — browse the app and issues will appear here.</div>'; }
    else{
      bwrap.innerHTML = bugs.map(b=>`
        <div class="bug">
          <div class="b-n">#${b.n}</div>
          <div class="b-body">
            <div><span class="b-kind">${esc(b.kind)}</span><span class="b-detail">${linkify(b.detail)}</span></div>
            <div class="b-url">${esc(b.url||'')}</div>
          </div>
          <div class="b-time">${esc(b.time||'')}</div>
        </div>`).join('');
    }

    const pages = d.pages||[];
    const pwrap = document.getElementById('pages');
    if(!pages.length){ pwrap.innerHTML='<tr><td colspan="3" class="empty">Waiting for navigation…</td></tr>'; }
    else{
      pwrap.innerHTML = pages.slice().reverse().map(p=>{
        const notes=[];
        if(p.bugs) notes.push(`${p.bugs} bug(s)`);
        if((p.a11y||[]).length) notes.push('a11y: '+p.a11y.join(', '));
        if(p.perf_breach) notes.push('slow');
        if(p.zones_bad) notes.push(`${p.zones_bad} zone(s) no volume`);
        if(p.visits>1) notes.push(`${p.visits}× visits`);
        let notesHtml = esc(notes.join(' · '));
        if(p.shot){ notesHtml += (notesHtml?' · ':'') + `<a href="${esc(p.shot)}" target="_blank">screenshot ↗</a>`; }
        return `<tr>
          <td><div class="u">${esc(p.url)}</div><div class="tag">${esc(p.title||'')}</div></td>
          <td><span class="badge ${p.status}">${p.status}</span></td>
          <td>${notesHtml || '<span class="tag">—</span>'}</td>
        </tr>`;
      }).join('');
    }
  }catch(e){/* keep polling */}
}
tick(); setInterval(tick, 1500);
</script>
</body>
</html>
"""
