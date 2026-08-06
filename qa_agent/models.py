"""Data models shared across the QA agent."""
from __future__ import annotations

import time
from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Any, Dict, List, Optional


class Severity(str, Enum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"


class Status(str, Enum):
    PASSED = "passed"
    FAILED = "failed"
    WARNING = "warning"
    SKIPPED = "skipped"
    ERROR = "error"


class Category(str, Enum):
    AVAILABILITY = "availability"
    FUNCTIONAL = "functional"
    ACCESSIBILITY = "accessibility"
    PERFORMANCE = "performance"
    LINKS = "links"
    FORMS = "forms"
    CONSOLE = "console"
    NETWORK = "network"
    RESPONSIVE = "responsive"
    # New feature-testing pillars.
    LOGGING = "logging"        # browser-side log audit (errors + warnings + network)
    BUTTON = "button"          # click every interactive button in isolation
    WORKFLOW = "workflow"      # multi-step end-to-end user journeys
    STABILITY = "stability"    # run-to-run pass/fail variance (flakiness)
    CONSISTENCY = "consistency"  # run-to-run output variance (determinism)
    STRESS = "stress"          # concurrent-load / stress testing


@dataclass
class TestCase:
    """A single planned check the agent intends to perform."""

    __test__ = False  # prevent pytest from collecting this as a test class

    id: str
    title: str
    category: Category
    description: str = ""
    severity: Severity = Severity.MEDIUM
    steps: List[str] = field(default_factory=list)
    # Optional machine-readable action plan for AI-generated functional tests.
    actions: List[Dict[str, Any]] = field(default_factory=list)
    source: str = "heuristic"  # "heuristic" | "ai"

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["category"] = self.category.value
        d["severity"] = self.severity.value
        return d


@dataclass
class TestResult:
    """The outcome of executing a TestCase."""

    __test__ = False  # prevent pytest from collecting this as a test class

    case: TestCase
    status: Status
    message: str = ""
    details: Dict[str, Any] = field(default_factory=dict)
    evidence: List[str] = field(default_factory=list)  # screenshot paths
    duration_ms: float = 0.0
    attempts: int = 1
    # True when the test failed at least once but ultimately passed on retry
    # (i.e. non-deterministic / quarantined rather than a hard failure).
    flaky: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "case": self.case.to_dict(),
            "status": self.status.value,
            "message": self.message,
            "details": self.details,
            "evidence": self.evidence,
            "duration_ms": round(self.duration_ms, 1),
            "attempts": self.attempts,
            "flaky": self.flaky,
        }


@dataclass
class PageSnapshot:
    """A lightweight representation of a crawled page for the LLM & heuristics."""

    url: str
    title: str = ""
    status_code: Optional[int] = None
    headings: List[Dict[str, str]] = field(default_factory=list)
    links: List[Dict[str, str]] = field(default_factory=list)
    buttons: List[Dict[str, str]] = field(default_factory=list)
    inputs: List[Dict[str, str]] = field(default_factory=list)
    forms: List[Dict[str, Any]] = field(default_factory=list)
    images: List[Dict[str, str]] = field(default_factory=list)
    landmarks: List[str] = field(default_factory=list)
    text_excerpt: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class Report:
    config: Dict[str, Any]
    started_at: float = field(default_factory=time.time)
    finished_at: Optional[float] = None
    pages: List[PageSnapshot] = field(default_factory=list)
    results: List[TestResult] = field(default_factory=list)
    ai_summary: str = ""
    ai_risk_level: str = ""
    # Advisory product ideas (not pass/fail): [{title, rationale, impact, effort, source}]
    feature_suggestions: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def duration_s(self) -> float:
        end = self.finished_at or time.time()
        return end - self.started_at

    def counts(self) -> Dict[str, int]:
        c = {s.value: 0 for s in Status}
        for r in self.results:
            c[r.status.value] += 1
        return c

    def severity_counts(self) -> Dict[str, int]:
        """Severity breakdown for failing/warning results only."""
        c = {s.value: 0 for s in Severity}
        for r in self.results:
            if r.status in (Status.FAILED, Status.ERROR, Status.WARNING):
                c[r.case.severity.value] += 1
        return c

    def flaky_count(self) -> int:
        return sum(1 for r in self.results if r.flaky)

    def bugs_by_category(self) -> Dict[str, List["TestResult"]]:
        """Group failing/warning results (i.e. bugs) by their category/type."""
        groups: Dict[str, List["TestResult"]] = {}
        order = {Status.ERROR: 0, Status.FAILED: 1, Status.WARNING: 2}
        bugs = [r for r in self.results if r.status in order]
        bugs.sort(key=lambda r: (order[r.status], r.case.category.value))
        for r in bugs:
            groups.setdefault(r.case.category.value, []).append(r)
        return groups

    def verdict(self) -> str:
        counts = self.counts()
        sev = self.severity_counts()
        if counts[Status.ERROR.value] or sev[Severity.CRITICAL.value]:
            return "BLOCK"
        if counts[Status.FAILED.value] or sev[Severity.HIGH.value]:
            return "NEEDS ATTENTION"
        if counts[Status.WARNING.value]:
            return "PASS WITH WARNINGS"
        return "PASS"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "config": self.config,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_s": round(self.duration_s, 2),
            "verdict": self.verdict(),
            "counts": self.counts(),
            "severity_counts": self.severity_counts(),
            "flaky_count": self.flaky_count(),
            "ai_summary": self.ai_summary,
            "ai_risk_level": self.ai_risk_level,
            "feature_suggestions": self.feature_suggestions,
            "pages": [p.to_dict() for p in self.pages],
            "results": [r.to_dict() for r in self.results],
        }
