"""Top-level orchestration.

``TestingAgent`` is a thin backward-compatible facade over the QA agent *team*:
it delegates the whole crawl -> plan -> execute -> report workflow to the master
:class:`~qa_agent.agents.master.QALeadAgent`, which coordinates the specialists.
"""
from __future__ import annotations

from typing import Callable, Optional

from .agents.master import QALeadAgent
from .config import AgentConfig
from .llm import LLMClient
from .models import Report

ProgressFn = Callable[[str], None]


def _noop(_: str) -> None:  # pragma: no cover
    pass


class TestingAgent:
    __test__ = False  # prevent pytest from collecting this as a test class

    def __init__(self, config: AgentConfig, progress: Optional[ProgressFn] = None):
        self.config = config
        self.progress = progress or _noop
        self.llm = LLMClient(config)
        self.lead = QALeadAgent(config, self.llm, self.progress)

    def run(self) -> Report:
        return self.lead.run()
