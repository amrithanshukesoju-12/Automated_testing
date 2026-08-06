"""Executes the test plan against the live site using Playwright."""
from __future__ import annotations

import hashlib
import os
import re
import ssl
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional, Tuple

from .config import AgentConfig
from .models import Category, PageSnapshot, Severity, Status, TestCase, TestResult

# Performance budgets (ms). Warnings above these thresholds.
PERF_BUDGET = {"dom_content_loaded": 3000, "load": 5000, "first_contentful_paint": 2500}

AXE_CDN = "https://cdnjs.cloudflare.com/ajax/libs/axe-core/4.9.1/axe.min.js"

# Only non-deterministic, interaction-heavy categories are retried. Deterministic
# fact checks (availability, console, network, perf, links) are not — retrying a
# genuine failure there just wastes time and hides real problems. Stability and
# consistency are excluded because they already replay the flow internally.
RETRYABLE = {Category.FUNCTIONAL, Category.FORMS, Category.WORKFLOW}
FAILING = (Status.FAILED, Status.ERROR)


class PageCapture:
    """Navigates to a URL once, capturing console errors/warnings and network failures."""

    def __init__(self, url: str, status: Optional[int], console_errors, network_failures,
                 nav_error, console_warnings=None):
        self.url = url
        self.status = status
        self.console_errors = console_errors
        self.console_warnings = console_warnings or []
        self.network_failures = network_failures
        self.nav_error = nav_error


class Executor:
    def __init__(self, context, config: AgentConfig, pages: List[PageSnapshot], screenshot_dir: str):
        self.context = context
        self.config = config
        self.pages = pages
        self.screenshot_dir = screenshot_dir
        os.makedirs(screenshot_dir, exist_ok=True)
        self._capture_cache: Dict[str, PageCapture] = {}
        self._slug_map = {f"p{i}": p for i, p in enumerate(pages)}

    # ------------------------------------------------------------------ #
    def run(self, cases: List[TestCase]) -> List[TestResult]:
        return [self._run_case(case) for case in cases]

    def _execute_once(self, case: TestCase) -> TestResult:
        start = time.time()
        try:
            result = self._dispatch(case)
        except Exception as exc:  # noqa: BLE001
            result = TestResult(case, Status.ERROR, f"Executor crashed: {exc}")
        result.duration_ms = (time.time() - start) * 1000
        return result

    def _run_case(self, case: TestCase) -> TestResult:
        """Execute a case, retrying flaky interactive tests and quarantining them."""
        result = self._execute_once(case)
        retries = max(0, self.config.functional_retries)
        if case.category not in RETRYABLE or retries == 0:
            result.attempts = 1
            return result

        attempt = 1
        while result.status in FAILING and attempt <= retries:
            attempt += 1
            retry = self._execute_once(case)
            if retry.status not in FAILING:
                # Passed on retry -> flaky/quarantined, not a hard pass.
                retry.attempts = attempt
                retry.flaky = True
                retry.message = (
                    f"FLAKY: passed on attempt {attempt}/{retries + 1}. {retry.message}"
                ).strip()
                retry.details = {**retry.details, "flaky": True, "total_attempts": attempt}
                return retry
            result = retry
        result.attempts = attempt
        return result

    def _dispatch(self, case: TestCase) -> TestResult:
        cat = case.category
        if cat == Category.AVAILABILITY:
            return self._run_availability(case)
        if cat == Category.CONSOLE:
            return self._run_console(case)
        if cat == Category.NETWORK:
            return self._run_network(case)
        if cat == Category.ACCESSIBILITY:
            return self._run_accessibility(case)
        if cat == Category.PERFORMANCE:
            return self._run_performance(case)
        if cat == Category.LINKS:
            return self._run_links(case)
        if cat == Category.FORMS:
            return self._run_form(case)
        if cat == Category.FUNCTIONAL or cat == Category.WORKFLOW:
            return self._run_functional(case)
        if cat == Category.LOGGING:
            return self._run_logging(case)
        if cat == Category.BUTTON:
            return self._run_button_sweep(case)
        if cat == Category.STABILITY:
            return self._run_stability(case)
        if cat == Category.CONSISTENCY:
            return self._run_consistency(case)
        if cat == Category.STRESS:
            return self._run_stress(case)
        return TestResult(case, Status.SKIPPED, "No executor for category.")

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #
    def _page_for(self, case: TestCase) -> Optional[PageSnapshot]:
        m = re.search(r"-(p\d+)", case.id)
        if m:
            return self._slug_map.get(m.group(1))
        return None

    def _capture(self, url: str) -> PageCapture:
        if url in self._capture_cache:
            return self._capture_cache[url]
        console_errors: List[str] = []
        console_warnings: List[str] = []
        network_failures: List[Dict] = []
        page = self.context.new_page()

        def _on_console(msg):
            if msg.type == "error":
                console_errors.append(msg.text)
            elif msg.type == "warning":
                console_warnings.append(msg.text)

        page.on("console", _on_console)
        page.on("pageerror", lambda err: console_errors.append(f"pageerror: {err}"))

        def _on_response(resp):
            try:
                if resp.status >= 400:
                    network_failures.append({"url": resp.url, "status": resp.status})
            except Exception:  # noqa: BLE001
                pass

        def _on_requestfailed(req):
            network_failures.append({"url": req.url, "status": "failed", "error": req.failure})

        page.on("response", _on_response)
        page.on("requestfailed", _on_requestfailed)

        status = None
        nav_error = None
        try:
            resp = page.goto(url, wait_until="load", timeout=self.config.nav_timeout_ms)
            if resp is not None:
                status = resp.status
            try:
                page.wait_for_load_state("networkidle", timeout=5_000)
            except Exception:  # noqa: BLE001
                pass
        except Exception as exc:  # noqa: BLE001
            nav_error = str(exc)
        finally:
            page.close()

        cap = PageCapture(url, status, console_errors, network_failures, nav_error,
                          console_warnings=console_warnings)
        self._capture_cache[url] = cap
        return cap

    def _shot(self, page, name: str) -> Optional[str]:
        path = os.path.join(self.screenshot_dir, f"{name}.png")
        try:
            page.screenshot(path=path, full_page=False)
            return path
        except Exception:  # noqa: BLE001
            return None

    # ------------------------------------------------------------------ #
    # Category runners
    # ------------------------------------------------------------------ #
    def _run_availability(self, case: TestCase) -> TestResult:
        page = self._page_for(case)
        url = page.url if page else self.config.url
        cap = self._capture(url)
        if cap.nav_error:
            return TestResult(case, Status.FAILED, f"Navigation failed: {cap.nav_error}",
                              details={"url": url})
        if cap.status is None:
            return TestResult(case, Status.WARNING, "No HTTP status captured (client navigation?).",
                              details={"url": url})
        if cap.status >= 400:
            return TestResult(case, Status.FAILED, f"HTTP {cap.status}", details={"url": url, "status": cap.status})
        return TestResult(case, Status.PASSED, f"HTTP {cap.status}", details={"url": url, "status": cap.status})

    def _run_console(self, case: TestCase) -> TestResult:
        page = self._page_for(case)
        url = page.url if page else self.config.url
        cap = self._capture(url)
        if cap.console_errors:
            return TestResult(case, Status.FAILED,
                              f"{len(cap.console_errors)} console error(s) detected.",
                              details={"errors": cap.console_errors[:20]})
        return TestResult(case, Status.PASSED, "No console errors.")

    def _run_network(self, case: TestCase) -> TestResult:
        page = self._page_for(case)
        url = page.url if page else self.config.url
        cap = self._capture(url)
        if cap.network_failures:
            return TestResult(case, Status.FAILED,
                              f"{len(cap.network_failures)} failed request(s).",
                              details={"failures": cap.network_failures[:20]})
        return TestResult(case, Status.PASSED, "All requests succeeded.")

    def _run_accessibility(self, case: TestCase) -> TestResult:
        page = self._page_for(case)
        url = page.url if page else self.config.url
        p = self.context.new_page()
        try:
            p.goto(url, wait_until="load", timeout=self.config.nav_timeout_ms)
            violations = self._axe_scan(p)
            if violations is None:
                return self._a11y_heuristic(case, p)
            serious = [v for v in violations if v.get("impact") in ("critical", "serious")]
            total = sum(len(v.get("nodes", [])) for v in violations)
            summary = [
                {"id": v.get("id"), "impact": v.get("impact"), "help": v.get("help"),
                 "count": len(v.get("nodes", []))}
                for v in violations[:25]
            ]
            if serious:
                return TestResult(case, Status.FAILED,
                                  f"{len(serious)} serious/critical a11y rule(s), {total} node(s).",
                                  details={"violations": summary})
            if violations:
                return TestResult(case, Status.WARNING,
                                  f"{len(violations)} minor a11y rule(s), {total} node(s).",
                                  details={"violations": summary})
            return TestResult(case, Status.PASSED, "No axe-core violations.")
        finally:
            p.close()

    def _axe_scan(self, page) -> Optional[List[Dict]]:
        try:
            page.add_script_tag(url=AXE_CDN)
            page.wait_for_function("() => window.axe !== undefined", timeout=5_000)
            result = page.evaluate("async () => await window.axe.run(document, {resultTypes:['violations']})")
            return result.get("violations", [])
        except Exception:  # noqa: BLE001
            return None

    def _a11y_heuristic(self, case: TestCase, page) -> TestResult:
        issues = page.evaluate(r"""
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
          return out;
        }
        """)
        if not issues:
            return TestResult(case, Status.PASSED, "No structural a11y issues (heuristic; axe unavailable).")
        return TestResult(case, Status.WARNING,
                          f"{len(issues)} structural a11y issue type(s) (heuristic; axe unavailable).",
                          details={"violations": issues})

    def _run_performance(self, case: TestCase) -> TestResult:
        page = self._page_for(case)
        url = page.url if page else self.config.url
        p = self.context.new_page()
        try:
            p.goto(url, wait_until="load", timeout=self.config.nav_timeout_ms)
            metrics = p.evaluate(r"""
            () => {
              const nav = performance.getEntriesByType('navigation')[0] || {};
              const paints = {};
              performance.getEntriesByType('paint').forEach(e => paints[e.name] = e.startTime);
              return {
                dom_content_loaded: nav.domContentLoadedEventEnd || 0,
                load: nav.loadEventEnd || 0,
                first_contentful_paint: paints['first-contentful-paint'] || 0,
                transfer_kb: Math.round((nav.transferSize || 0) / 1024),
              };
            }
            """)
            breaches = {k: round(metrics.get(k, 0)) for k, budget in PERF_BUDGET.items()
                        if metrics.get(k, 0) > budget}
            metrics = {k: round(v, 1) for k, v in metrics.items()}
            if breaches:
                return TestResult(case, Status.WARNING,
                                  "Metrics exceed budget: " + ", ".join(f"{k}={v}ms" for k, v in breaches.items()),
                                  details={"metrics": metrics, "budget": PERF_BUDGET})
            return TestResult(case, Status.PASSED, "Within performance budget.",
                              details={"metrics": metrics, "budget": PERF_BUDGET})
        finally:
            p.close()

    def _run_links(self, case: TestCase) -> TestResult:
        seen = set()
        to_check = []
        for pg in self.pages:
            for link in pg.links:
                href = link.get("href", "")
                if not href.startswith(("http://", "https://")):
                    continue
                if self.config.same_origin_only:
                    from urllib.parse import urlparse
                    if urlparse(href).netloc != urlparse(self.config.url).netloc:
                        continue
                if href in seen:
                    continue
                seen.add(href)
                to_check.append(href)
                if len(to_check) >= self.config.max_links_checked:
                    break
            if len(to_check) >= self.config.max_links_checked:
                break

        broken = []
        for href in to_check:
            try:
                resp = self.context.request.get(href, timeout=self.config.action_timeout_ms)
                if resp.status >= 400:
                    broken.append({"url": href, "status": resp.status})
            except Exception as exc:  # noqa: BLE001
                broken.append({"url": href, "status": "error", "error": str(exc)[:120]})

        if broken:
            return TestResult(case, Status.FAILED, f"{len(broken)}/{len(to_check)} link(s) broken.",
                              details={"broken": broken, "checked": len(to_check)})
        return TestResult(case, Status.PASSED, f"All {len(to_check)} link(s) OK.",
                          details={"checked": len(to_check)})

    def _run_form(self, case: TestCase) -> TestResult:
        page_snap = self._page_for(case)
        if not page_snap or not case.actions:
            return TestResult(case, Status.SKIPPED, "No form metadata.")
        form_index = case.actions[0].get("form_index", 0)
        if form_index >= len(page_snap.forms):
            return TestResult(case, Status.SKIPPED, "Form index out of range.")
        form = page_snap.forms[form_index]
        p = self.context.new_page()
        console_errors: List[str] = []
        p.on("pageerror", lambda err: console_errors.append(str(err)))
        evidence = []
        try:
            p.goto(page_snap.url, wait_until="load", timeout=self.config.nav_timeout_ms)
            details: Dict = {"form": form.get("selector"), "steps": []}

            # 1) Empty submit -> expect it does not silently succeed for required fields.
            required = [f for f in form.get("fields", []) if f.get("required")]
            if required and form.get("submit"):
                try:
                    p.click(form["submit"], timeout=self.config.action_timeout_ms)
                    invalid = p.evaluate(
                        "() => Array.from(document.querySelectorAll('input,select,textarea'))"
                        ".filter(e => e.willValidate && !e.checkValidity()).length"
                    )
                    details["steps"].append(f"Empty submit -> {invalid} field(s) flagged invalid")
                except Exception as exc:  # noqa: BLE001
                    details["steps"].append(f"Empty submit raised: {exc}")

            # 2) Fill with plausible data.
            filled = 0
            for f in form.get("fields", []):
                sel = f.get("selector")
                if not sel:
                    continue
                val = self._sample_value(f)
                if val is None:
                    continue
                try:
                    p.fill(sel, val, timeout=self.config.action_timeout_ms)
                    filled += 1
                except Exception:  # noqa: BLE001
                    pass
            details["steps"].append(f"Filled {filled} field(s) with test data")
            evidence.append(self._shot(p, f"{case.id}-filled"))

            # 3) Submit valid.
            if form.get("submit"):
                try:
                    p.click(form["submit"], timeout=self.config.action_timeout_ms)
                    p.wait_for_timeout(1000)
                    details["steps"].append("Submitted populated form")
                except Exception as exc:  # noqa: BLE001
                    details["steps"].append(f"Submit raised: {exc}")

            evidence = [e for e in evidence if e]
            if console_errors:
                return TestResult(case, Status.FAILED, "Form interaction produced JS errors.",
                                  details={**details, "errors": console_errors[:10]}, evidence=evidence)
            return TestResult(case, Status.PASSED, "Form accepted validation + input without JS errors.",
                              details=details, evidence=evidence)
        finally:
            p.close()

    @staticmethod
    def _sample_value(field: Dict) -> Optional[str]:
        t = (field.get("type") or "").lower()
        mapping = {
            "email": "qa.tester@example.com",
            "password": "Passw0rd!123",
            "tel": "+15551234567",
            "number": "42",
            "url": "https://example.com",
            "search": "test query",
            "date": "2026-01-01",
            "text": "QA Test Value",
            "textarea": "This is an automated QA test message.",
        }
        if t in ("hidden", "submit", "button", "checkbox", "radio", "file", "select"):
            return None
        return mapping.get(t, "QA Test Value")

    def _run_functional(self, case: TestCase) -> TestResult:
        p = self.context.new_page()
        console_errors: List[str] = []
        p.on("pageerror", lambda err: console_errors.append(str(err)))
        p.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
        log: List[str] = []
        evidence = []
        try:
            # Ensure we start somewhere; default to target URL if no navigate action.
            if not any(a.get("type") == "navigate" for a in case.actions):
                p.goto(self.config.url, wait_until="load", timeout=self.config.nav_timeout_ms)
            for a in case.actions:
                ok, msg = self._do_action(p, a)
                log.append(msg)
                if not ok:
                    evidence.append(self._shot(p, f"{case.id}-fail"))
                    evidence = [e for e in evidence if e]
                    return TestResult(case, Status.FAILED, msg, details={"log": log}, evidence=evidence)
            evidence.append(self._shot(p, f"{case.id}-pass"))
            evidence = [e for e in evidence if e]
            if console_errors:
                return TestResult(case, Status.WARNING, "Flow passed but console errors were logged.",
                                  details={"log": log, "errors": console_errors[:10]}, evidence=evidence)
            return TestResult(case, Status.PASSED, "All assertions passed.",
                              details={"log": log}, evidence=evidence)
        finally:
            p.close()

    # ------------------------------------------------------------------ #
    # New feature-testing pillars
    # ------------------------------------------------------------------ #
    def _run_logging(self, case: TestCase) -> TestResult:
        """Consolidated browser-side log audit: errors, warnings, network failures."""
        page = self._page_for(case)
        url = page.url if page else self.config.url
        cap = self._capture(url)
        errors = list(cap.console_errors)
        warnings = list(cap.console_warnings)
        net = list(cap.network_failures)
        details = {
            "url": url,
            "console_errors": errors[:20],
            "console_warnings": warnings[:20],
            "network_failures": net[:20],
        }
        if cap.nav_error:
            return TestResult(case, Status.FAILED, f"Navigation failed: {cap.nav_error}", details=details)
        if errors or net:
            return TestResult(
                case, Status.FAILED,
                f"{len(errors)} error(s), {len(net)} network failure(s), {len(warnings)} warning(s).",
                details=details,
            )
        if warnings:
            return TestResult(case, Status.WARNING,
                              f"{len(warnings)} console warning(s) logged.", details=details)
        return TestResult(case, Status.PASSED, "Clean logs: no errors, warnings, or network failures.",
                          details=details)

    def _run_button_sweep(self, case: TestCase) -> TestResult:
        """Click each interactive button (in isolation, fresh page) and flag errors."""
        page_snap = self._page_for(case)
        if not page_snap or not page_snap.buttons:
            return TestResult(case, Status.SKIPPED, "No buttons discovered on page.")
        buttons = page_snap.buttons[: self.config.max_buttons_checked]
        failures: List[Dict] = []
        evidence: List[str] = []
        checked = 0
        for idx, b in enumerate(buttons):
            sel = b.get("selector")
            label = b.get("text") or sel or f"button#{idx}"
            if not sel:
                continue
            p = self.context.new_page()
            errs: List[str] = []
            p.on("pageerror", lambda e, _errs=errs: _errs.append(str(e)))
            p.on("console", lambda m, _errs=errs: _errs.append(m.text) if m.type == "error" else None)
            try:
                p.goto(page_snap.url, wait_until="load", timeout=self.config.nav_timeout_ms)
                errs.clear()  # ignore load-time noise; focus on the click itself
                try:
                    p.click(sel, timeout=self.config.action_timeout_ms)
                    p.wait_for_timeout(300)
                except Exception as exc:  # noqa: BLE001
                    failures.append({"button": label, "selector": sel,
                                     "error": f"click failed: {str(exc).splitlines()[0][:140]}"})
                    shot = self._shot(p, f"{case.id}-btn{idx}-fail")
                    if shot:
                        evidence.append(shot)
                    continue
                if errs:
                    failures.append({"button": label, "selector": sel, "error": "; ".join(errs[:3])})
                    shot = self._shot(p, f"{case.id}-btn{idx}-err")
                    if shot:
                        evidence.append(shot)
                checked += 1
            finally:
                p.close()
        if failures:
            return TestResult(case, Status.FAILED,
                              f"{len(failures)}/{len(buttons)} button(s) errored on click.",
                              details={"failures": failures, "buttons_checked": len(buttons)},
                              evidence=evidence)
        return TestResult(case, Status.PASSED,
                          f"All {len(buttons)} button(s) clicked without errors.",
                          details={"buttons_checked": len(buttons)})

    def _run_stability(self, case: TestCase) -> TestResult:
        """Replay a flow N times; flag pass/fail variance (flakiness)."""
        runs = max(2, self.config.repeat_runs)
        page = self._page_for(case)
        default_url = page.url if page else self.config.url
        statuses: List[Status] = []
        log: List[Dict] = []
        for i in range(runs):
            p = self.context.new_page()
            try:
                ok, steps, errors = self._play_actions(p, case.actions or [], default_url)
                st = Status.PASSED if (ok and not errors) else Status.FAILED
            except Exception as exc:  # noqa: BLE001
                st, steps, errors = Status.ERROR, [f"exception: {exc}"], []
            finally:
                p.close()
            statuses.append(st)
            log.append({"run": i + 1, "status": st.value, "errors": errors[:3]})
        status, msg = self._stability_verdict(statuses)
        result = TestResult(case, status, msg,
                            details={"runs": runs, "statuses": [s.value for s in statuses], "log": log})
        if status == Status.WARNING:  # mixed pass/fail == flaky
            result.flaky = True
        return result

    def _run_consistency(self, case: TestCase) -> TestResult:
        """Replay a flow N times; flag run-to-run output variance (non-determinism)."""
        runs = max(2, self.config.repeat_runs)
        page = self._page_for(case)
        default_url = page.url if page else self.config.url
        signatures: List[Dict] = []
        for _ in range(runs):
            p = self.context.new_page()
            try:
                self._play_actions(p, case.actions or [], default_url)
                signatures.append(self._signature(p))
            except Exception as exc:  # noqa: BLE001
                signatures.append({"error": str(exc)})
            finally:
                p.close()
        status, msg, diverged = self._consistency_verdict(signatures)
        return TestResult(case, status, msg,
                          details={"runs": runs, "diverged": diverged, "signatures": signatures})

    def _run_stress(self, case: TestCase) -> TestResult:
        """Concurrent load test: fire N requests at the URL, grade latency + error rate.

        Uses plain threaded HTTP (not the Playwright browser) so we can generate
        real concurrency without a browser tab per request.
        """
        page = self._page_for(case)
        url = page.url if page else self.config.url
        total = max(1, self.config.stress_requests)
        concurrency = max(1, min(self.config.stress_concurrency, total))
        timeout_s = self.config.nav_timeout_ms / 1000

        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

        def _one(_i: int):
            t0 = time.time()
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "QA-Stress/1.0"})
                with urllib.request.urlopen(req, timeout=timeout_s, context=ctx) as resp:
                    resp.read()
                    code = getattr(resp, "status", None) or resp.getcode()
                return code, (time.time() - t0) * 1000, None
            except urllib.error.HTTPError as exc:  # noqa: PERF203
                return exc.code, (time.time() - t0) * 1000, f"HTTP {exc.code}"
            except Exception as exc:  # noqa: BLE001
                return None, (time.time() - t0) * 1000, str(exc)[:120]

        wall_start = time.time()
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            outcomes = list(pool.map(_one, range(total)))
        wall_s = max(1e-6, time.time() - wall_start)

        latencies = sorted(dt for _, dt, _ in outcomes)
        ok = [o for o in outcomes if o[0] is not None and o[0] < 400 and o[2] is None]
        failed = [o for o in outcomes if o not in ok]
        error_rate = len(failed) / total
        errors = [o[2] for o in failed if o[2]][:8]
        status_breakdown: Dict[str, int] = {}
        for code, _, _ in outcomes:
            key = str(code) if code is not None else "error"
            status_breakdown[key] = status_breakdown.get(key, 0) + 1

        def _pct(p: float) -> float:
            if not latencies:
                return 0.0
            idx = min(len(latencies) - 1, int(round(p / 100 * (len(latencies) - 1))))
            return round(latencies[idx], 1)

        metrics = {
            "requests": total,
            "concurrency": concurrency,
            "ok": len(ok),
            "failed": len(failed),
            "error_rate": round(error_rate, 3),
            "throughput_rps": round(total / wall_s, 1),
            "latency_ms": {
                "p50": _pct(50), "p90": _pct(90), "p95": _pct(95),
                "max": round(latencies[-1], 1) if latencies else 0.0,
            },
            "status_breakdown": status_breakdown,
            "sample_errors": errors,
        }
        budget = {"p95_ms": self.config.stress_p95_budget_ms,
                  "error_rate": self.config.stress_error_rate_budget}

        p95 = metrics["latency_ms"]["p95"]
        if error_rate > self.config.stress_error_rate_budget:
            status = Status.FAILED
            msg = (f"{len(failed)}/{total} request(s) failed under load "
                   f"({error_rate:.0%} > {self.config.stress_error_rate_budget:.0%} budget), p95={p95:.0f}ms.")
        elif p95 > self.config.stress_p95_budget_ms:
            status = Status.WARNING
            msg = (f"Held up ({len(ok)}/{total} ok) but slow under load: "
                   f"p95={p95:.0f}ms > {self.config.stress_p95_budget_ms}ms budget.")
        else:
            status = Status.PASSED
            msg = (f"Handled {total} requests @ {concurrency} concurrent: "
                   f"{len(ok)} ok, p95={p95:.0f}ms, {metrics['throughput_rps']:.0f} req/s.")
        return TestResult(case, status, msg, details={"url": url, "metrics": metrics, "budget": budget})

    # -- shared helpers for the pillars above --------------------------- #
    def _play_actions(self, page, actions: List[Dict], default_url: str) -> Tuple[bool, List[str], List[str]]:
        """Run an action list on a page, returning (ok, step_log, console_errors)."""
        console_errors: List[str] = []
        page.on("pageerror", lambda err: console_errors.append(str(err)))
        page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
        log: List[str] = []
        if not any(a.get("type") == "navigate" for a in actions):
            page.goto(default_url, wait_until="load", timeout=self.config.nav_timeout_ms)
        for a in actions:
            ok, msg = self._do_action(page, a)
            log.append(msg)
            if not ok:
                return False, log, console_errors
        return True, log, console_errors

    def _signature(self, page) -> Dict:
        """A normalized fingerprint of the rendered page for consistency comparison."""
        try:
            data = page.evaluate(r"""
            () => {
              const text = (document.body ? document.body.innerText : '').replace(/\s+/g, ' ').trim();
              return {
                url: location.pathname + location.search,
                text_sample: text.slice(0, 4000),
                elements: document.querySelectorAll('*').length,
                interactive: document.querySelectorAll('a,button,input,select,textarea,[role=button]').length,
              };
            }
            """)
        except Exception:  # noqa: BLE001
            data = {}
        sample = data.get("text_sample", "")
        return {
            "url": data.get("url"),
            "text_hash": hashlib.sha256(sample.encode("utf-8")).hexdigest()[:16],
            "elements": data.get("elements"),
            "interactive": data.get("interactive"),
        }

    @staticmethod
    def _stability_verdict(statuses: List[Status]) -> Tuple[Status, str]:
        n = len(statuses)
        passed = sum(1 for s in statuses if s == Status.PASSED)
        if passed == n:
            return Status.PASSED, f"Stable: {passed}/{n} runs passed."
        if passed == 0:
            return Status.FAILED, f"Consistently failing: 0/{n} runs passed."
        return Status.WARNING, f"Unstable/flaky: only {passed}/{n} runs passed."

    @staticmethod
    def _consistency_verdict(signatures: List[Dict]) -> Tuple[Status, str, bool]:
        if not signatures:
            return Status.SKIPPED, "No signatures captured.", False
        first = signatures[0]
        differing = [s for s in signatures[1:] if s != first]
        if differing:
            return (Status.FAILED,
                    f"Inconsistent output across {len(signatures)} runs "
                    f"({len(differing)} differed from run 1).", True)
        return Status.PASSED, f"Consistent output across {len(signatures)} runs.", False

    def _do_action(self, page, a: Dict) -> Tuple[bool, str]:
        t = a.get("type")
        sel = a.get("selector", "")
        val = a.get("value", "")
        to = self.config.action_timeout_ms
        try:
            if t == "navigate":
                page.goto(val, wait_until="load", timeout=self.config.nav_timeout_ms)
                return True, f"navigate -> {val}"
            if t == "click":
                page.click(sel, timeout=to)
                return True, f"click {sel}"
            if t == "fill":
                page.fill(sel, str(val), timeout=to)
                return True, f"fill {sel} = {val!r}"
            if t == "press":
                page.keyboard.press(str(val))
                return True, f"press {val}"
            if t == "wait":
                page.wait_for_timeout(int(val) if str(val).isdigit() else 500)
                return True, f"wait {val}ms"
            if t == "expect_visible":
                page.wait_for_selector(sel, state="visible", timeout=to)
                return True, f"expect_visible {sel} ✓"
            if t == "expect_text":
                page.wait_for_function(
                    "t => document.body && document.body.innerText.includes(t)",
                    arg=str(val), timeout=to,
                )
                return True, f"expect_text {val!r} ✓"
            if t == "expect_not_text":
                present = page.evaluate("t => document.body && document.body.innerText.includes(t)", str(val))
                if present:
                    return False, f"expect_not_text FAILED: found {val!r}"
                return True, f"expect_not_text {val!r} ✓"
            if t == "expect_url_contains":
                if str(val) in page.url:
                    return True, f"expect_url_contains {val!r} ✓"
                return False, f"expect_url_contains FAILED: url={page.url}"
            return True, f"(skipped unknown action {t})"
        except Exception as exc:  # noqa: BLE001
            return False, f"{t} {sel} FAILED: {str(exc).splitlines()[0][:160]}"
