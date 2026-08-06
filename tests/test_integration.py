"""End-to-end tests: run the agent against the seeded fixture site and assert
that each planted defect is detected at the expected category/status.

These require the Playwright Chromium browser to be installed.
"""
from __future__ import annotations

import tempfile
from typing import List

import pytest

from qa_agent.agent import TestingAgent
from qa_agent.config import AgentConfig
from qa_agent.models import Category, Report, Status, TestResult


@pytest.fixture(scope="module")
def report(site_url) -> Report:
    with tempfile.TemporaryDirectory() as out:
        cfg = AgentConfig(
            url=f"{site_url}/index.html",
            feature="Fixture site smoke test",
            openai_api_key="",           # force heuristic mode (deterministic)
            run_ai_functional=False,
            max_pages=10,
            crawl_depth=1,
            repeat_runs=2,               # keep the repeat pillars fast in CI
            max_repeat_pages=10,         # cover the seeded random/warning/button pages
            output_dir=out,
        )
        return TestingAgent(cfg).run()


def _by_category(report: Report, category: Category) -> List[TestResult]:
    return [r for r in report.results if r.case.category == category]


def _statuses(results: List[TestResult]):
    return {r.status for r in results}


class TestDefectDetection:
    def test_crawled_multiple_pages(self, report):
        assert len(report.pages) >= 4

    def test_home_page_available(self, report):
        avail = _by_category(report, Category.AVAILABILITY)
        assert any(r.status == Status.PASSED for r in avail), "home page should load"

    def test_broken_internal_link_detected(self, report):
        links = _by_category(report, Category.LINKS)
        assert links, "a links check should have been planned"
        assert any(r.status == Status.FAILED for r in links), "broken /missing link not caught"
        broken = [b for r in links for b in r.details.get("broken", [])]
        assert any("/missing" in str(b.get("url", "")) for b in broken)

    def test_console_error_detected(self, report):
        console = _by_category(report, Category.CONSOLE)
        assert Status.FAILED in _statuses(console), "console error page not flagged"

    def test_network_failure_detected(self, report):
        network = _by_category(report, Category.NETWORK)
        assert Status.FAILED in _statuses(network), "404 asset not flagged"

    def test_accessibility_issues_detected(self, report):
        a11y = _by_category(report, Category.ACCESSIBILITY)
        # axe (if reachable) fails; offline heuristic warns. Either is acceptable.
        assert a11y, "a11y checks should have been planned"
        assert (Status.FAILED in _statuses(a11y)) or (Status.WARNING in _statuses(a11y)), \
            "seeded a11y issues (missing alt/label/h1/lang) not detected"

    def test_good_form_passes(self, report):
        forms = _by_category(report, Category.FORMS)
        assert forms, "the contact form should have produced a form check"
        assert Status.PASSED in _statuses(forms), "well-formed contact form should pass"

    def test_logging_warning_detected(self, report):
        logging = _by_category(report, Category.LOGGING)
        assert logging, "log audit checks should have been planned"
        # warnings.html logs console warnings (no errors) -> at least one WARNING.
        assert Status.WARNING in _statuses(logging), "console warnings not surfaced by log audit"
        # console_error.html has real errors -> at least one FAILED.
        assert Status.FAILED in _statuses(logging), "log audit missed the error page"

    def test_button_error_detected(self, report):
        buttons = _by_category(report, Category.BUTTON)
        assert buttons, "button sweep should have been planned for buttons.html"
        assert Status.FAILED in _statuses(buttons), "throwing button not caught by sweep"
        errs = [f for r in buttons for f in r.details.get("failures", [])]
        assert errs, "failing button should be reported with details"

    def test_consistency_flags_nondeterministic_page(self, report):
        consistency = _by_category(report, Category.CONSISTENCY)
        assert consistency, "consistency checks should have been planned"
        # random.html changes output each load -> FAILED; static pages -> PASSED.
        assert Status.FAILED in _statuses(consistency), "non-deterministic page not flagged"
        assert Status.PASSED in _statuses(consistency), "static pages should be consistent"

    def test_stability_passes_on_static_pages(self, report):
        stability = _by_category(report, Category.STABILITY)
        assert stability, "stability checks should have been planned"
        assert Status.PASSED in _statuses(stability), "a static page should load stably"

    def test_overall_verdict_is_not_clean(self, report):
        # With planted defects, the run must not be a clean PASS.
        assert report.verdict() in ("NEEDS ATTENTION", "BLOCK")
