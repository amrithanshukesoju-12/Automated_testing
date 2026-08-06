"""Suggests new features for the tested website.

Uses the LLM when available (grounded in the crawled snapshot); otherwise falls
back to a heuristic that proposes ideas based on what the site does/doesn't have.
Suggestions are advisory only — they never affect the pass/fail verdict.
"""
from __future__ import annotations

import json
from typing import Dict, List

from .config import AgentConfig
from .llm import LLMClient
from .models import PageSnapshot

_SUGGEST_SYSTEM = """You are a senior product manager reviewing a website. Given a structured \
snapshot of its pages (headings, buttons, forms, inputs, links, text excerpts), propose \
high-value NEW features that would improve the product. Ground every idea in what the site \
actually is — do not propose things it already has.

Return STRICT JSON:
{
  "suggestions": [
    {
      "title": "short feature name",
      "rationale": "why it helps this specific site and its users",
      "impact": "high|medium|low",
      "effort": "high|medium|low"
    }
  ]
}
Order by impact (highest first). Be concrete and specific to this site."""


class FeatureSuggester:
    def __init__(self, config: AgentConfig, llm: LLMClient):
        self.config = config
        self.llm = llm

    def suggest(self, pages: List[PageSnapshot]) -> List[Dict]:
        if self.llm.available:
            ai = self._ai_suggest(pages)
            if ai:
                return ai[: self.config.max_feature_suggestions]
        return self._heuristic_suggest(pages)[: self.config.max_feature_suggestions]

    # ------------------------------------------------------------------ #
    def _ai_suggest(self, pages: List[PageSnapshot]) -> List[Dict]:
        payload = {
            "feature_under_test": self.config.feature,
            "pages": [
                {
                    "url": p.url,
                    "title": p.title,
                    "headings": [h.get("text") for h in p.headings[:12]],
                    "buttons": [b.get("text") for b in p.buttons[:20]],
                    "forms": len(p.forms),
                    "inputs": [i.get("type") for i in p.inputs[:20]],
                    "text_excerpt": p.text_excerpt[:1000],
                }
                for p in pages
            ],
        }
        data = self.llm.complete_json(
            _SUGGEST_SYSTEM,
            "Propose new features.\n\nSNAPSHOT:\n" + json.dumps(payload, ensure_ascii=False)[:13000],
            max_tokens=1200,
        )
        if not data or "suggestions" not in data:
            return []
        out: List[Dict] = []
        for s in data.get("suggestions", []):
            if not isinstance(s, dict) or not s.get("title"):
                continue
            out.append({
                "title": str(s.get("title"))[:120],
                "rationale": str(s.get("rationale", ""))[:400],
                "impact": str(s.get("impact", "medium")).lower(),
                "effort": str(s.get("effort", "medium")).lower(),
                "source": "ai",
            })
        return out

    # ------------------------------------------------------------------ #
    def _heuristic_suggest(self, pages: List[PageSnapshot]) -> List[Dict]:
        """Grounded rules: propose features the site appears to be missing."""
        def has_input(kinds) -> bool:
            return any(
                (i.get("type") or "").lower() in kinds or kinds & {(i.get("name") or "").lower()}
                for p in pages for i in p.inputs
            )

        all_text = " ".join(p.text_excerpt.lower() for p in pages)
        has_form = any(p.forms for p in pages)
        has_search = has_input({"search"}) or "search" in all_text
        has_login = has_input({"password"}) or any(
            k in all_text for k in ("log in", "login", "sign in", "sign up")
        )
        has_newsletter = "newsletter" in all_text or "subscribe" in all_text
        total_links = sum(len(p.links) for p in pages)

        catalog: List[Dict] = []

        if not has_search:
            catalog.append({
                "title": "Site-wide search",
                "rationale": "No search input was found; a search box helps users find content fast, "
                             "especially as the number of pages grows.",
                "impact": "high", "effort": "medium",
            })
        if not has_login:
            catalog.append({
                "title": "User accounts & authentication",
                "rationale": "No sign-in/sign-up was detected. Accounts enable personalization, saved "
                             "state, and gated content.",
                "impact": "high", "effort": "high",
            })
        if not has_newsletter:
            catalog.append({
                "title": "Email capture / newsletter signup",
                "rationale": "No newsletter or subscribe flow detected — a low-friction email capture "
                             "grows your audience and retention.",
                "impact": "medium", "effort": "low",
            })
        if not has_form:
            catalog.append({
                "title": "Contact / feedback form",
                "rationale": "No forms were found; a contact or feedback form gives visitors a direct "
                             "channel and captures leads.",
                "impact": "medium", "effort": "low",
            })
        if total_links > 25:
            catalog.append({
                "title": "Breadcrumb navigation & clearer IA",
                "rationale": f"The site exposes {total_links}+ links; breadcrumbs and grouped navigation "
                             "reduce the cognitive load of a large information architecture.",
                "impact": "medium", "effort": "low",
            })

        # Always-useful, broadly applicable ideas to round out the list.
        catalog.extend([
            {"title": "Dark mode / theme toggle",
             "rationale": "A theme toggle is a low-effort UX win users increasingly expect.",
             "impact": "low", "effort": "low"},
            {"title": "Cookie consent & privacy controls",
             "rationale": "Explicit consent and privacy controls improve compliance and trust.",
             "impact": "medium", "effort": "medium"},
            {"title": "Analytics-driven personalization",
             "rationale": "Recommend content/products based on behavior to lift engagement and conversion.",
             "impact": "high", "effort": "high"},
        ])

        for c in catalog:
            c["source"] = "heuristic"
        return catalog
