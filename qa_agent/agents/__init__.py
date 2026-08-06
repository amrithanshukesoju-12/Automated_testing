"""The QA agent team.

A master :class:`~qa_agent.agents.master.QALeadAgent` orchestrates a set of
role-based specialist agents that mirror a real QA team:

- Exploratory Tester  -> crawls and maps the feature
- Test Analyst        -> designs the test plan
- Automation Engineer -> runs the core E2E suite
- Performance Engineer-> performance budgets
- Accessibility Spec. -> WCAG / axe-core
- Reliability Engineer-> stability, consistency, logging
- Stress Engineer      -> concurrent-load / stress testing
- Product Analyst      -> advisory new-feature suggestions
- Release Manager     -> compiles the report + verdict
"""
from .base import BaseAgent, ExecutionAgent, TeamContext
from .master import QALeadAgent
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

__all__ = [
    "BaseAgent",
    "ExecutionAgent",
    "TeamContext",
    "QALeadAgent",
    "ExploratoryTesterAgent",
    "TestAnalystAgent",
    "AutomationEngineerAgent",
    "PerformanceEngineerAgent",
    "AccessibilitySpecialistAgent",
    "ReliabilityEngineerAgent",
    "StressEngineerAgent",
    "ProductAnalystAgent",
    "ReleaseManagerAgent",
]
