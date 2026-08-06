"""Crawls the target site and builds structured PageSnapshots."""
from __future__ import annotations

from collections import deque
from typing import List, Set, Tuple
from urllib.parse import urljoin, urlparse

from .config import AgentConfig
from .models import PageSnapshot

# JS that runs in the page to extract an accessibility/interaction-focused snapshot.
_EXTRACT_JS = r"""
() => {
  const trim = (s) => (s || "").replace(/\s+/g, " ").trim();
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    return r.width > 0 && r.height > 0 && style.visibility !== "hidden" && style.display !== "none";
  };
  const cssPath = (el) => {
    if (!el) return "";
    if (el.id) return "#" + CSS.escape(el.id);
    const parts = [];
    let node = el;
    while (node && node.nodeType === 1 && parts.length < 5) {
      let sel = node.nodeName.toLowerCase();
      if (node.className && typeof node.className === "string") {
        const cls = node.className.trim().split(/\s+/).slice(0, 2).map(c => "." + CSS.escape(c)).join("");
        sel += cls;
      }
      const parent = node.parentNode;
      if (parent) {
        const siblings = Array.from(parent.children).filter(c => c.nodeName === node.nodeName);
        if (siblings.length > 1) sel += `:nth-of-type(${siblings.indexOf(node) + 1})`;
      }
      parts.unshift(sel);
      node = node.parentElement;
    }
    return parts.join(" > ");
  };

  const headings = Array.from(document.querySelectorAll("h1,h2,h3,h4,h5,h6"))
    .filter(visible).slice(0, 40)
    .map(h => ({ level: h.tagName, text: trim(h.innerText).slice(0, 160) }));

  const links = Array.from(document.querySelectorAll("a[href]"))
    .filter(visible).slice(0, 200)
    .map(a => ({ text: trim(a.innerText).slice(0, 80), href: a.href, selector: cssPath(a) }));

  const buttons = Array.from(document.querySelectorAll("button, [role=button], input[type=submit], input[type=button]"))
    .filter(visible).slice(0, 60)
    .map(b => ({ text: trim(b.innerText || b.value || b.getAttribute("aria-label")).slice(0, 80), selector: cssPath(b) }));

  const inputs = Array.from(document.querySelectorAll("input, textarea, select"))
    .filter(visible).slice(0, 80)
    .map(i => ({
      type: (i.getAttribute("type") || i.tagName).toLowerCase(),
      name: i.getAttribute("name") || "",
      id: i.id || "",
      placeholder: i.getAttribute("placeholder") || "",
      required: i.required || false,
      ariaLabel: i.getAttribute("aria-label") || "",
      selector: cssPath(i),
    }));

  const forms = Array.from(document.querySelectorAll("form")).slice(0, 15).map(f => ({
    selector: cssPath(f),
    action: f.getAttribute("action") || "",
    method: (f.getAttribute("method") || "get").toLowerCase(),
    fields: Array.from(f.querySelectorAll("input, textarea, select"))
      .filter(visible)
      .map(i => ({
        type: (i.getAttribute("type") || i.tagName).toLowerCase(),
        name: i.getAttribute("name") || "",
        placeholder: i.getAttribute("placeholder") || "",
        required: i.required || false,
        selector: cssPath(i),
      })),
    submit: (() => {
      const s = f.querySelector("[type=submit], button:not([type=button])");
      return s ? cssPath(s) : "";
    })(),
  }));

  const images = Array.from(document.querySelectorAll("img"))
    .filter(visible).slice(0, 100)
    .map(img => ({ src: img.currentSrc || img.src || "", alt: img.getAttribute("alt"), selector: cssPath(img) }));

  const landmarkSelectors = ["header", "nav", "main", "footer", "aside", "[role=main]", "[role=navigation]", "[role=banner]", "[role=contentinfo]"];
  const landmarks = landmarkSelectors.filter(s => document.querySelector(s));

  return {
    title: document.title || "",
    headings, links, buttons, inputs, forms, images, landmarks,
    text_excerpt: trim(document.body ? document.body.innerText : "").slice(0, 2500),
  };
}
"""


def _same_origin(a: str, b: str) -> bool:
    pa, pb = urlparse(a), urlparse(b)
    return (pa.scheme, pa.netloc) == (pb.scheme, pb.netloc)


class Crawler:
    def __init__(self, page, config: AgentConfig):
        self.page = page
        self.config = config

    def crawl(self) -> List[PageSnapshot]:
        snapshots: List[PageSnapshot] = []
        seen: Set[str] = set()
        # queue holds (url, depth)
        queue: deque[Tuple[str, int]] = deque([(self.config.url, 0)])

        while queue and len(snapshots) < self.config.max_pages:
            url, depth = queue.popleft()
            norm = url.split("#")[0]
            if norm in seen:
                continue
            seen.add(norm)

            snap, discovered = self._snapshot_page(url)
            if snap is None:
                continue
            snapshots.append(snap)

            if depth < self.config.crawl_depth:
                for link in discovered:
                    target = link.split("#")[0]
                    if target in seen:
                        continue
                    if self.config.same_origin_only and not _same_origin(self.config.url, target):
                        continue
                    if not target.startswith(("http://", "https://")):
                        continue
                    queue.append((target, depth + 1))

        return snapshots

    def _snapshot_page(self, url: str) -> Tuple[PageSnapshot, List[str]]:
        status_code = None
        try:
            resp = self.page.goto(url, wait_until="load", timeout=self.config.nav_timeout_ms)
            if resp is not None:
                status_code = resp.status
            # Give client-rendered apps a moment to settle.
            try:
                self.page.wait_for_load_state("networkidle", timeout=5_000)
            except Exception:
                pass
            data = self.page.evaluate(_EXTRACT_JS)
        except Exception as exc:  # noqa: BLE001
            snap = PageSnapshot(url=url, status_code=status_code, text_excerpt=f"[crawl error] {exc}")
            return snap, []

        snap = PageSnapshot(
            url=url,
            title=data.get("title", ""),
            status_code=status_code,
            headings=data.get("headings", []),
            links=data.get("links", []),
            buttons=data.get("buttons", []),
            inputs=data.get("inputs", []),
            forms=data.get("forms", []),
            images=data.get("images", []),
            landmarks=data.get("landmarks", []),
            text_excerpt=data.get("text_excerpt", ""),
        )
        discovered = [urljoin(url, l["href"]) for l in snap.links if l.get("href")]
        return snap, discovered
