"""Foundations for the QA agent team: a base agent and the shared context.

The team follows a simple *blackboard* pattern: every agent reads from and writes
to a shared :class:`TeamContext`, and the master (QA Lead) decides who acts when.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, List, Optional, Set

from ..config import AgentConfig
from ..models import Category, PageSnapshot, Report, TestCase, TestResult

ProgressFn = Callable[[str], None]


def _noop(_: str) -> None:  # pragma: no cover
    pass


@dataclass
class TeamContext:
    """Shared blackboard passed between every agent during a run."""

    config: AgentConfig
    run_dir: str
    report: Report
    executor: Optional[object] = None  # Executor (avoid import cycle)
    snapshots: List[PageSnapshot] = field(default_factory=list)
    cases: List[TestCase] = field(default_factory=list)


class BaseAgent:
    """A named team member with a role and a set of responsibilities."""

    #: Human-facing name, e.g. "Priya (Test Analyst)".
    name: str = "Agent"
    #: Short role title used in the roster.
    role: str = "Generic QA Agent"
    #: What this agent is accountable for (shown in --show-team).
    responsibilities: List[str] = []

    def __init__(self, progress: Optional[ProgressFn] = None):
        self.progress: ProgressFn = progress or _noop

    def say(self, message: str) -> None:
        """Emit a progress line attributed to this agent."""
        self.progress(f"{self.name}: {message}")

    def describe(self) -> dict:
        return {"name": self.name, "role": self.role, "responsibilities": list(self.responsibilities)}


class ExecutionAgent(BaseAgent):
    """A specialist that owns and executes a subset of test categories.

    All execution agents share the same :class:`~qa_agent.executor.Executor`
    instance (and therefore the same browser context + capture cache), so the
    "team" split is organizational — it never fragments the browser session.
    """

    #: Categories this agent is responsible for executing.
    categories: Set[Category] = set()

    def owns(self, case: TestCase) -> bool:
        return case.category in self.categories

    def execute(self, ctx: TeamContext) -> List[TestResult]:
        mine = [c for c in ctx.cases if self.owns(c)]
        if not mine:
            return []
        self.say(f"executing {len(mine)} check(s): "
                 + ", ".join(sorted({c.category.value for c in mine})))
        results: List[TestResult] = []
        for case in mine:
            results.extend(ctx.executor.run([case]))  # type: ignore[union-attr]
        return results
