"""Runtime configuration for the QA agent."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import List

from dotenv import load_dotenv

load_dotenv()

# Viewports used for responsive checks and screenshots.
DEFAULT_VIEWPORTS = {
    "desktop": {"width": 1440, "height": 900},
    "tablet": {"width": 834, "height": 1112},
    "mobile": {"width": 390, "height": 844},
}


@dataclass
class AgentConfig:
    """All knobs that control a single test run."""

    url: str
    feature: str = ""
    context: str = ""  # extra context: PR description, diff summary, ticket, etc.

    # Crawling
    max_pages: int = 5
    same_origin_only: bool = True
    crawl_depth: int = 1

    # Execution
    headless: bool = True
    nav_timeout_ms: int = 30_000
    action_timeout_ms: int = 10_000
    viewports: List[str] = field(default_factory=lambda: ["desktop", "mobile"])

    # Feature toggles for test categories.
    run_accessibility: bool = True
    run_performance: bool = True
    run_links: bool = True
    run_forms: bool = True
    run_console_checks: bool = True
    run_ai_functional: bool = True
    # New feature-testing pillars.
    run_logging: bool = True
    run_button_sweep: bool = True
    run_stability: bool = True
    run_consistency: bool = True
    run_stress: bool = True
    run_feature_suggestions: bool = True

    # Limits to keep runs bounded.
    max_links_checked: int = 40
    max_ai_tests: int = 12
    max_buttons_checked: int = 25
    # How many times stability/consistency replay a flow to measure variance.
    repeat_runs: int = 3
    # Cap how many crawled pages get the (heavier) repeat pillars.
    max_repeat_pages: int = 3

    # Reliability: extra attempts for non-deterministic (functional/form) tests.
    # A test that fails then passes within these attempts is flagged "flaky".
    functional_retries: int = 2

    # Stress testing: fire `stress_requests` total requests, `stress_concurrency`
    # at a time, and grade against latency + error-rate budgets.
    stress_requests: int = 40
    stress_concurrency: int = 10
    stress_p95_budget_ms: int = 3000
    stress_error_rate_budget: float = 0.05  # 5% failed requests is a fail
    # Max distinct ideas returned by the feature-suggestion engine.
    max_feature_suggestions: int = 6

    # LLM
    model: str = field(default_factory=lambda: os.getenv("QA_AGENT_MODEL", "gpt-4o-mini"))
    openai_api_key: str = field(default_factory=lambda: os.getenv("OPENAI_API_KEY", ""))
    openai_base_url: str = field(default_factory=lambda: os.getenv("OPENAI_BASE_URL", "") or "")

    # Output
    output_dir: str = "reports"

    @property
    def ai_enabled(self) -> bool:
        return bool(self.openai_api_key)

    def viewport_specs(self):
        for name in self.viewports:
            if name in DEFAULT_VIEWPORTS:
                yield name, DEFAULT_VIEWPORTS[name]
