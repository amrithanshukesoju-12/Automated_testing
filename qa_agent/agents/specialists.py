"""The specialist QA team members, each mapped to a real-world QA role."""
from __future__ import annotations

from typing import List, Optional

from ..analyzer import Analyzer
from ..config import AgentConfig
from ..crawler import Crawler
from ..llm import LLMClient
from ..models import Category, TestCase
from ..reporter import Reporter
from ..suggestions import FeatureSuggester
from .base import BaseAgent, ExecutionAgent, ProgressFn, TeamContext


class ExploratoryTesterAgent(BaseAgent):
    """Explores the deployed feature and maps out what exists to be tested."""

    name = "Ellie (Exploratory Tester)"
    role = "Exploratory / Manual Tester"
    responsibilities = [
        "Crawl the live feature and reachable pages",
        "Capture a structured snapshot of interactive elements",
        "Hand the map of the app to the Test Analyst",
    ]

    def explore(self, ctx: TeamContext) -> List:
        cfg = ctx.config
        self.say(f"crawling {cfg.url} (up to {cfg.max_pages} page(s), depth {cfg.crawl_depth})")
        page = ctx.executor.context.new_page()  # type: ignore[union-attr]
        try:
            snapshots = Crawler(page, cfg).crawl()
        finally:
            page.close()
        ctx.snapshots = snapshots
        ctx.report.pages = snapshots
        self.say(f"mapped {len(snapshots)} page(s)")
        return snapshots


class TestAnalystAgent(BaseAgent):
    """Designs the test plan from the feature description + the app map."""

    name = "Priya (Test Analyst)"
    role = "Test Analyst / Test Designer"
    responsibilities = [
        "Turn the feature description + snapshot into concrete test cases",
        "Always plan heuristic safety-net checks",
        "Use the LLM to design feature-specific functional/workflow tests",
    ]

    def __init__(self, config: AgentConfig, llm: LLMClient, progress: Optional[ProgressFn] = None):
        super().__init__(progress)
        self.config = config
        self.llm = llm

    def design(self, ctx: TeamContext) -> List[TestCase]:
        cases = Analyzer(self.config, self.llm).build_plan(ctx.snapshots)
        ctx.cases = cases
        ai_n = sum(1 for c in cases if c.source == "ai")
        self.say(f"designed {len(cases)} check(s) ({ai_n} AI-generated)")
        return cases


class AutomationEngineerAgent(ExecutionAgent):
    """The SDET: drives the core automated end-to-end suite in a real browser."""

    name = "Marco (Automation Engineer / SDET)"
    role = "Test Automation Engineer"
    responsibilities = [
        "Verify availability and core user flows",
        "Run functional + multi-step workflow tests",
        "Exercise forms, button sweeps, and internal links",
    ]
    categories = {
        Category.AVAILABILITY,
        Category.FUNCTIONAL,
        Category.WORKFLOW,
        Category.FORMS,
        Category.BUTTON,
        Category.LINKS,
    }


class PerformanceEngineerAgent(ExecutionAgent):
    """Owns load responsiveness against the performance budget."""

    name = "Dana (Performance Engineer)"
    role = "Performance Tester"
    responsibilities = [
        "Measure navigation + paint timings",
        "Flag pages that breach the performance budget",
    ]
    categories = {Category.PERFORMANCE}


class AccessibilitySpecialistAgent(ExecutionAgent):
    """Owns the WCAG/accessibility baseline."""

    name = "Sam (Accessibility Specialist)"
    role = "Accessibility Tester"
    responsibilities = [
        "Run axe-core (with structural heuristic fallback)",
        "Grade violations by impact",
    ]
    categories = {Category.ACCESSIBILITY}


class ReliabilityEngineerAgent(ExecutionAgent):
    """Owns run-to-run trustworthiness: stability, consistency, and logs."""

    name = "Ravi (Reliability Engineer)"
    role = "Reliability / Non-functional Tester"
    responsibilities = [
        "Detect flakiness via repeated runs (stability)",
        "Detect non-deterministic output (consistency)",
        "Audit browser logs: console errors/warnings + network failures",
    ]
    categories = {
        Category.STABILITY,
        Category.CONSISTENCY,
        Category.LOGGING,
        Category.CONSOLE,
        Category.NETWORK,
    }


class StressEngineerAgent(ExecutionAgent):
    """Owns load/stress testing: how the site behaves under concurrent traffic."""

    name = "Tariq (Stress / Load Engineer)"
    role = "Performance / Load Tester"
    responsibilities = [
        "Fire concurrent traffic at the deployed feature",
        "Measure latency percentiles, throughput, and error rate under load",
        "Flag when the site degrades or errors beyond budget",
    ]
    categories = {Category.STRESS}


class ProductAnalystAgent(BaseAgent):
    """Advisory role: proposes new features based on what the site is and lacks."""

    name = "Owen (Product Analyst)"
    role = "Product Analyst / UX Strategist"
    responsibilities = [
        "Review the crawled product surface",
        "Propose high-value new features (AI-grounded, heuristic fallback)",
        "Attach suggestions to the report as advisory (non-blocking) items",
    ]

    def __init__(self, config: AgentConfig, llm: LLMClient, progress: Optional[ProgressFn] = None):
        super().__init__(progress)
        self.config = config
        self.llm = llm

    def suggest(self, ctx: TeamContext) -> List[dict]:
        if not self.config.run_feature_suggestions:
            return []
        suggestions = FeatureSuggester(self.config, self.llm).suggest(ctx.snapshots)
        ctx.report.feature_suggestions = suggestions
        src = "AI" if (self.llm.available and any(s.get("source") == "ai" for s in suggestions)) else "heuristic"
        self.say(f"proposed {len(suggestions)} new feature idea(s) ({src})")
        return suggestions


class ReleaseManagerAgent(BaseAgent):
    """Compiles the results into a report and the release-readiness verdict."""

    name = "Nadia (Release Manager)"
    role = "QA Reporting / Release Manager"
    responsibilities = [
        "Aggregate every specialist's results",
        "Produce the AI executive summary + risk level",
        "Write the HTML + JSON reports and the final verdict",
    ]

    def __init__(self, llm: LLMClient, progress: Optional[ProgressFn] = None):
        super().__init__(progress)
        self.llm = llm

    def compile(self, ctx: TeamContext) -> dict:
        reporter = Reporter(self.llm)
        self.say("writing report + release verdict")
        reporter.enrich_with_ai(ctx.report)
        paths = reporter.write(ctx.report, ctx.run_dir)
        ctx.report.config["report_paths"] = paths
        self.say(f"verdict: {ctx.report.verdict()} -> {paths['html']}")
        return paths
