"""Turns crawled pages + a feature description into a concrete test plan."""
from __future__ import annotations

import json
from typing import List

from .config import AgentConfig
from .llm import LLMClient
from .models import Category, PageSnapshot, Severity, TestCase

_PLANNER_SYSTEM = """You are a senior QA automation engineer. Given a description of a \
newly deployed website feature and a structured snapshot of the live pages (interactive \
elements with CSS selectors), produce concrete, executable end-to-end functional test cases \
that specifically exercise the NEW feature and its critical user flows.

Return STRICT JSON with this shape:
{
  "tests": [
    {
      "title": "short imperative title",
      "description": "what this verifies and why it matters",
      "severity": "critical|high|medium|low",
      "steps": ["human readable step", ...],
      "actions": [
        {"type": "navigate", "value": "https://..."},
        {"type": "click", "selector": "CSS selector"},
        {"type": "fill", "selector": "CSS selector", "value": "text to type"},
        {"type": "press", "value": "Enter"},
        {"type": "expect_visible", "selector": "CSS selector"},
        {"type": "expect_text", "value": "text that should appear"},
        {"type": "expect_not_text", "value": "text that should NOT appear (e.g. error)"},
        {"type": "expect_url_contains", "value": "substring"},
        {"type": "wait", "value": 500}
      ]
    }
  ]
}

Rules:
- ONLY use selectors that appear in the provided snapshot.
- Prefer stable selectors (ids) when available.
- Every test MUST end with at least one expect_* assertion.
- Keep each test focused (3-8 actions). Cover happy path AND at least one edge/negative case.
- Include at least one multi-step end-to-end WORKFLOW that chains several interactions
  (e.g. navigate -> fill -> click -> expect) to exercise a complete user journey.
- Do not invent URLs; reuse ones from the snapshot.
"""

# Action types that represent a real user interaction (vs. a pure assertion/wait).
_INTERACTION_ACTIONS = {"navigate", "click", "fill", "press"}


class Analyzer:
    def __init__(self, config: AgentConfig, llm: LLMClient):
        self.config = config
        self.llm = llm

    def build_plan(self, pages: List[PageSnapshot]) -> List[TestCase]:
        cases: List[TestCase] = []
        cases.extend(self._heuristic_cases(pages))
        if self.config.run_ai_functional and self.llm.available:
            cases.extend(self._ai_functional_cases(pages))
        return cases

    # ------------------------------------------------------------------ #
    # Heuristic (always-on) checks
    # ------------------------------------------------------------------ #
    def _heuristic_cases(self, pages: List[PageSnapshot]) -> List[TestCase]:
        cases: List[TestCase] = []
        for i, page in enumerate(pages):
            slug = f"p{i}"
            cases.append(TestCase(
                id=f"avail-{slug}",
                title=f"Page loads successfully: {page.url}",
                category=Category.AVAILABILITY,
                description="HTTP status is 2xx/3xx and the document renders.",
                severity=Severity.CRITICAL,
                steps=[f"Navigate to {page.url}", "Assert response status < 400"],
            ))
            if self.config.run_console_checks:
                cases.append(TestCase(
                    id=f"console-{slug}",
                    title=f"No JavaScript console errors: {page.url}",
                    category=Category.CONSOLE,
                    description="Page emits no console errors or uncaught exceptions during load.",
                    severity=Severity.HIGH,
                    steps=["Load page while capturing console + page errors"],
                ))
                cases.append(TestCase(
                    id=f"network-{slug}",
                    title=f"No failed network requests: {page.url}",
                    category=Category.NETWORK,
                    description="No resource requests fail (4xx/5xx or aborted).",
                    severity=Severity.HIGH,
                    steps=["Load page while monitoring network responses"],
                ))
            if self.config.run_logging:
                cases.append(TestCase(
                    id=f"logging-{slug}",
                    title=f"Log audit (errors + warnings + network): {page.url}",
                    category=Category.LOGGING,
                    description="Consolidated browser log audit — fails on errors/network failures, warns on console warnings.",
                    severity=Severity.MEDIUM,
                    steps=["Load page", "Collect console errors, warnings, and failed requests", "Grade the logs"],
                ))
            if self.config.run_button_sweep and page.buttons:
                cases.append(TestCase(
                    id=f"button-{slug}",
                    title=f"Buttons click without errors: {page.url}",
                    category=Category.BUTTON,
                    description=f"Clicks up to {self.config.max_buttons_checked} button(s) in isolation and checks for JS errors.",
                    severity=Severity.HIGH,
                    steps=["For each button: load a fresh page", "Click it", "Assert no console/page error"],
                ))
            # Repeat-based pillars are heavier (N reloads each), so cap the pages.
            if i < self.config.max_repeat_pages:
                if self.config.run_stability:
                    cases.append(TestCase(
                        id=f"stability-{slug}",
                        title=f"Page load is stable across {self.config.repeat_runs} runs: {page.url}",
                        category=Category.STABILITY,
                        description="Reloads the page repeatedly; flags pass/fail variance (flakiness).",
                        severity=Severity.MEDIUM,
                        steps=[f"Load the page {self.config.repeat_runs} times", "Compare pass/fail outcomes"],
                    ))
                if self.config.run_consistency:
                    cases.append(TestCase(
                        id=f"consistency-{slug}",
                        title=f"Page output is consistent across {self.config.repeat_runs} runs: {page.url}",
                        category=Category.CONSISTENCY,
                        description="Reloads the page repeatedly; flags run-to-run output drift (non-determinism).",
                        severity=Severity.MEDIUM,
                        steps=[f"Load the page {self.config.repeat_runs} times", "Fingerprint each render", "Compare fingerprints"],
                    ))
            if self.config.run_accessibility:
                cases.append(TestCase(
                    id=f"a11y-{slug}",
                    title=f"Accessibility baseline: {page.url}",
                    category=Category.ACCESSIBILITY,
                    description="axe-core scan (falls back to structural heuristics) for WCAG issues.",
                    severity=Severity.MEDIUM,
                    steps=["Inject axe-core", "Run scan", "Report violations by impact"],
                ))
            if self.config.run_performance:
                cases.append(TestCase(
                    id=f"perf-{slug}",
                    title=f"Load performance within budget: {page.url}",
                    category=Category.PERFORMANCE,
                    description="Navigation & paint timings are within the configured budget.",
                    severity=Severity.MEDIUM,
                    steps=["Read Navigation Timing + paint metrics", "Compare to budget"],
                ))
            if self.config.run_forms and page.forms:
                for fi, form in enumerate(page.forms):
                    cases.append(TestCase(
                        id=f"form-{slug}-{fi}",
                        title=f"Form validation & submission: {page.url} (form {fi + 1})",
                        category=Category.FORMS,
                        description="Empty-submit surfaces validation; valid input submits without JS errors.",
                        severity=Severity.HIGH,
                        steps=["Submit empty form", "Fill with test data", "Submit and observe"],
                        actions=[{"form_index": fi}],
                    ))
        if self.config.run_links and pages:
            cases.append(TestCase(
                id="links-all",
                title="Internal links are not broken",
                category=Category.LINKS,
                description=f"Up to {self.config.max_links_checked} same-origin links return < 400.",
                severity=Severity.MEDIUM,
                steps=["Collect links", "HEAD/GET each", "Flag >= 400 or unreachable"],
            ))
        if self.config.run_stress and pages:
            cases.append(TestCase(
                id="stress-p0",
                title=(f"Stress test: {self.config.stress_requests} requests "
                       f"@ {self.config.stress_concurrency} concurrent"),
                category=Category.STRESS,
                description="Fires concurrent requests at the entry URL and grades "
                            "p95 latency + error rate against budget.",
                severity=Severity.HIGH,
                steps=[f"Send {self.config.stress_requests} requests, "
                       f"{self.config.stress_concurrency} at a time",
                       "Measure latency percentiles, throughput, and error rate",
                       "Compare against latency + error-rate budgets"],
            ))
        return cases

    # ------------------------------------------------------------------ #
    # AI-generated functional tests
    # ------------------------------------------------------------------ #
    def _ai_functional_cases(self, pages: List[PageSnapshot]) -> List[TestCase]:
        snapshot_payload = {
            "feature": self.config.feature or "(not specified - infer from the pages)",
            "context": self.config.context,
            "pages": [
                {
                    "url": p.url,
                    "title": p.title,
                    "headings": p.headings[:15],
                    "buttons": p.buttons[:30],
                    "links": [{"text": l["text"], "href": l["href"], "selector": l["selector"]} for l in p.links[:30]],
                    "inputs": p.inputs[:30],
                    "forms": p.forms[:8],
                    "text_excerpt": p.text_excerpt[:1200],
                }
                for p in pages
            ],
        }
        user = (
            "Generate functional end-to-end tests for the deployed feature.\n"
            f"Max {self.config.max_ai_tests} tests.\n\n"
            f"SNAPSHOT:\n{json.dumps(snapshot_payload, ensure_ascii=False)[:14000]}"
        )
        data = self.llm.complete_json(_PLANNER_SYSTEM, user, max_tokens=3000)
        cases: List[TestCase] = []
        if not data or "tests" not in data:
            return cases
        for i, t in enumerate(data.get("tests", [])[: self.config.max_ai_tests]):
            try:
                sev = Severity(str(t.get("severity", "medium")).lower())
            except ValueError:
                sev = Severity.MEDIUM
            actions = [a for a in t.get("actions", []) if isinstance(a, dict)]
            # A test with >= 2 real interactions is an end-to-end workflow; otherwise
            # it's a focused single-interaction functional check.
            interactions = sum(1 for a in actions if a.get("type") in _INTERACTION_ACTIONS)
            is_workflow = interactions >= 2
            cat = Category.WORKFLOW if is_workflow else Category.FUNCTIONAL
            prefix = "ai-workflow" if is_workflow else "ai-func"
            cases.append(TestCase(
                id=f"{prefix}-{i}",
                title=str(t.get("title", f"AI test {i + 1}"))[:140],
                category=cat,
                description=str(t.get("description", "")),
                severity=sev,
                steps=[str(s) for s in t.get("steps", [])],
                actions=actions,
                source="ai",
            ))
        return cases
