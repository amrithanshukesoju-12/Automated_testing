"""The QA Lead: the master agent that assembles and orchestrates the team."""
from __future__ import annotations

import os
import time
from datetime import datetime
from typing import List, Optional

from playwright.sync_api import sync_playwright

from ..config import AgentConfig
from ..executor import Executor
from ..llm import LLMClient
from ..models import Report, TestResult
from .base import BaseAgent, ProgressFn, TeamContext
from .specialists import (
    AccessibilitySpecialistAgent,
    AutomationEngineerAgent,
    ExploratoryTesterAgent,
    PerformanceEngineerAgent,
    ProductAnalystAgent,
    ReleaseManagerAgent,
    ReliabilityEngineerAgent,
    StressEngineerAgent,
    TestAnalystAgent,
)


class QALeadAgent(BaseAgent):
    """Master agent. Plans the engagement, delegates to specialists, and signs off.

    Workflow: explore -> design -> delegate execution across the team -> release.
    The QA Lead owns the browser lifecycle and the shared executor so every
    specialist works against one consistent browser session.
    """

    name = "Alex (QA Lead)"
    role = "QA Lead / Test Manager (Orchestrator)"
    responsibilities = [
        "Assemble the QA team and set the strategy for the run",
        "Delegate exploration, design, and execution to the right specialist",
        "Route each planned check to the specialist who owns its category",
        "Aggregate results and own the final release verdict",
    ]

    def __init__(self, config: AgentConfig, llm: Optional[LLMClient] = None,
                 progress: Optional[ProgressFn] = None):
        super().__init__(progress)
        self.config = config
        self.llm = llm or LLMClient(config)

        # Assemble the team.
        self.explorer = ExploratoryTesterAgent(progress)
        self.analyst = TestAnalystAgent(config, self.llm, progress)
        self.execution_team = [
            AutomationEngineerAgent(progress),
            PerformanceEngineerAgent(progress),
            AccessibilitySpecialistAgent(progress),
            ReliabilityEngineerAgent(progress),
            StressEngineerAgent(progress),
        ]
        self.product_analyst = ProductAnalystAgent(config, self.llm, progress)
        self.release_manager = ReleaseManagerAgent(self.llm, progress)

    # -- roster ---------------------------------------------------------- #
    def team(self) -> List[BaseAgent]:
        return [self.explorer, self.analyst, *self.execution_team,
                self.product_analyst, self.release_manager]

    def roster(self) -> List[dict]:
        """Full team roster including the QA Lead, for --show-team."""
        return [self.describe()] + [a.describe() for a in self.team()]

    # -- orchestration --------------------------------------------------- #
    def run(self) -> Report:
        cfg = self.config
        run_dir = os.path.join(cfg.output_dir, datetime.now().strftime("%Y%m%d-%H%M%S"))
        os.makedirs(run_dir, exist_ok=True)

        report = Report(config={
            "url": cfg.url,
            "feature": cfg.feature,
            "context": cfg.context,
            "ai_enabled": cfg.ai_enabled,
            "model": cfg.model if cfg.ai_enabled else None,
            "viewports": cfg.viewports,
            "team": [a.name for a in [self, *self.team()]],
        })

        roster_names = ", ".join(a.name.split(" (")[0] for a in self.team())
        self.say(f"assembling team: {roster_names}")
        self.say("AI planning " + ("enabled (" + cfg.model + ")" if cfg.ai_enabled
                                    else "disabled (heuristic mode)"))

        ctx = TeamContext(config=cfg, run_dir=run_dir, report=report)

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=cfg.headless)
            context = browser.new_context(
                viewport=_first_viewport(cfg),
                ignore_https_errors=True,
                user_agent="Mozilla/5.0 (compatible; QA-Testing-Agent/1.0)",
            )
            context.set_default_timeout(cfg.action_timeout_ms)
            try:
                shot_dir = os.path.join(run_dir, "screenshots")
                ctx.executor = Executor(context, cfg, [], shot_dir)

                # 1) Explore
                self.explorer.explore(ctx)
                # Executor needs the discovered pages for page-bound checks.
                ctx.executor.pages = ctx.snapshots
                ctx.executor._slug_map = {f"p{i}": p for i, p in enumerate(ctx.snapshots)}

                # 2) Design
                self.analyst.design(ctx)

                # 3) Delegate execution across the team.
                self.say(f"delegating {len(ctx.cases)} check(s) across "
                         f"{len(self.execution_team)} specialist(s)")
                for agent in self.execution_team:
                    report.results.extend(agent.execute(ctx))

                # Safety net: run any check no specialist claimed.
                report.results.extend(self._run_unassigned(ctx))

                # 4) Product review — advisory feature suggestions.
                self.product_analyst.suggest(ctx)
            finally:
                context.close()
                browser.close()

        # 5) Release
        report.finished_at = time.time()
        self.release_manager.compile(ctx)
        return report

    def _run_unassigned(self, ctx: TeamContext) -> List[TestResult]:
        owned = set().union(*[a.categories for a in self.execution_team])
        orphans = [c for c in ctx.cases if c.category not in owned]
        if not orphans:
            return []
        self.say(f"handling {len(orphans)} unassigned check(s) directly")
        results: List[TestResult] = []
        for case in orphans:
            results.extend(ctx.executor.run([case]))  # type: ignore[union-attr]
        return results


def _first_viewport(cfg: AgentConfig):
    for _, spec in cfg.viewport_specs():
        return spec
    return {"width": 1440, "height": 900}
