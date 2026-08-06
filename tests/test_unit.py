"""Fast unit tests for pure logic (no browser required)."""
from __future__ import annotations

from qa_agent.config import AgentConfig
from qa_agent.executor import Executor
from qa_agent.llm import LLMClient
from qa_agent.models import (
    Category,
    Report,
    Severity,
    Status,
    TestCase,
    TestResult,
)


def _case(sev: Severity = Severity.MEDIUM, cat: Category = Category.FUNCTIONAL) -> TestCase:
    return TestCase(id="t", title="t", category=cat, severity=sev)


def _report_with(*results: TestResult) -> Report:
    r = Report(config={"url": "http://x"})
    r.results = list(results)
    return r


class TestVerdict:
    def test_all_pass_is_pass(self):
        rep = _report_with(TestResult(_case(), Status.PASSED))
        assert rep.verdict() == "PASS"

    def test_warning_only_is_pass_with_warnings(self):
        rep = _report_with(TestResult(_case(Severity.LOW), Status.WARNING))
        assert rep.verdict() == "PASS WITH WARNINGS"

    def test_high_failure_needs_attention(self):
        rep = _report_with(TestResult(_case(Severity.HIGH), Status.FAILED))
        assert rep.verdict() == "NEEDS ATTENTION"

    def test_critical_failure_blocks(self):
        rep = _report_with(TestResult(_case(Severity.CRITICAL), Status.FAILED))
        assert rep.verdict() == "BLOCK"

    def test_error_blocks(self):
        rep = _report_with(TestResult(_case(Severity.LOW), Status.ERROR))
        assert rep.verdict() == "BLOCK"

    def test_critical_warning_blocks(self):
        # A critical-severity check that only warns still blocks.
        rep = _report_with(TestResult(_case(Severity.CRITICAL), Status.WARNING))
        assert rep.verdict() == "BLOCK"


class TestCounts:
    def test_counts_and_severity_counts(self):
        rep = _report_with(
            TestResult(_case(Severity.HIGH), Status.FAILED),
            TestResult(_case(Severity.CRITICAL), Status.PASSED),
            TestResult(_case(Severity.LOW), Status.WARNING),
        )
        counts = rep.counts()
        assert counts["failed"] == 1 and counts["passed"] == 1 and counts["warning"] == 1
        sev = rep.severity_counts()
        # Only failing/warning results contribute to severity counts.
        assert sev["high"] == 1 and sev["low"] == 1 and sev["critical"] == 0

    def test_report_serializes(self):
        rep = _report_with(TestResult(_case(), Status.PASSED))
        d = rep.to_dict()
        assert d["verdict"] == "PASS"
        assert d["results"][0]["case"]["category"] == "functional"

    def test_flaky_count(self):
        fr = TestResult(_case(), Status.PASSED)
        fr.flaky = True
        rep = _report_with(fr, TestResult(_case(), Status.PASSED))
        assert rep.flaky_count() == 1
        assert rep.to_dict()["flaky_count"] == 1


class TestRetryLogic:
    """Retry + quarantine behavior, exercised with a scripted dispatch (no browser)."""

    def _executor(self, tmp_path, retries=2):
        cfg = AgentConfig(url="http://x", functional_retries=retries)
        return Executor(context=None, config=cfg, pages=[], screenshot_dir=str(tmp_path))

    @staticmethod
    def _script(ex, statuses):
        seq = iter(statuses)
        ex._dispatch = lambda case: TestResult(case, next(seq), "msg")

    def test_flaky_passes_on_retry(self, tmp_path):
        ex = self._executor(tmp_path)
        self._script(ex, [Status.FAILED, Status.PASSED])
        res = ex._run_case(_case(cat=Category.FUNCTIONAL))
        assert res.status == Status.PASSED
        assert res.flaky is True
        assert res.attempts == 2
        assert "FLAKY" in res.message

    def test_consistent_failure_is_not_flaky(self, tmp_path):
        ex = self._executor(tmp_path, retries=2)
        self._script(ex, [Status.FAILED, Status.FAILED, Status.FAILED])
        res = ex._run_case(_case(cat=Category.FUNCTIONAL))
        assert res.status == Status.FAILED
        assert res.flaky is False
        assert res.attempts == 3  # 1 initial + 2 retries

    def test_non_retryable_category_not_retried(self, tmp_path):
        ex = self._executor(tmp_path)
        # Second attempt would pass, but availability must not be retried.
        self._script(ex, [Status.FAILED, Status.PASSED])
        res = ex._run_case(_case(cat=Category.AVAILABILITY))
        assert res.status == Status.FAILED
        assert res.attempts == 1
        assert res.flaky is False

    def test_retries_zero_disables(self, tmp_path):
        ex = self._executor(tmp_path, retries=0)
        self._script(ex, [Status.FAILED, Status.PASSED])
        res = ex._run_case(_case(cat=Category.FORMS))
        assert res.status == Status.FAILED
        assert res.attempts == 1

    def test_pass_first_try(self, tmp_path):
        ex = self._executor(tmp_path)
        self._script(ex, [Status.PASSED])
        res = ex._run_case(_case(cat=Category.FORMS))
        assert res.status == Status.PASSED
        assert res.attempts == 1
        assert res.flaky is False


class TestStabilityVerdict:
    def test_all_pass_is_stable(self):
        st, msg = Executor._stability_verdict([Status.PASSED, Status.PASSED, Status.PASSED])
        assert st == Status.PASSED and "3/3" in msg

    def test_all_fail_is_consistently_failing(self):
        st, _ = Executor._stability_verdict([Status.FAILED, Status.FAILED])
        assert st == Status.FAILED

    def test_mixed_is_unstable_warning(self):
        st, msg = Executor._stability_verdict([Status.PASSED, Status.FAILED, Status.PASSED])
        assert st == Status.WARNING and "2/3" in msg


class TestConsistencyVerdict:
    def _sig(self, token="a"):
        return {"url": "/p", "text_hash": token, "elements": 10, "interactive": 3}

    def test_identical_signatures_pass(self):
        sigs = [self._sig(), self._sig(), self._sig()]
        st, _, diverged = Executor._consistency_verdict(sigs)
        assert st == Status.PASSED and diverged is False

    def test_differing_signature_fails(self):
        sigs = [self._sig("a"), self._sig("b"), self._sig("a")]
        st, msg, diverged = Executor._consistency_verdict(sigs)
        assert st == Status.FAILED and diverged is True and "differed" in msg

    def test_empty_is_skipped(self):
        st, _, _ = Executor._consistency_verdict([])
        assert st == Status.SKIPPED


class TestConfig:
    def test_ai_disabled_without_key(self):
        cfg = AgentConfig(url="http://x", openai_api_key="")
        assert cfg.ai_enabled is False

    def test_ai_enabled_with_key(self):
        cfg = AgentConfig(url="http://x", openai_api_key="sk-test")
        assert cfg.ai_enabled is True

    def test_viewport_specs(self):
        cfg = AgentConfig(url="http://x", viewports=["desktop", "mobile", "bogus"])
        names = [n for n, _ in cfg.viewport_specs()]
        assert names == ["desktop", "mobile"]  # unknown viewport ignored


class TestTeam:
    """The QA agent team: roster + category routing guarantees."""

    def _lead(self):
        from qa_agent.agents.master import QALeadAgent
        return QALeadAgent(AgentConfig(url="http://x", openai_api_key=""))

    def test_roster_has_lead_plus_specialists(self):
        lead = self._lead()
        roster = lead.roster()
        # QA Lead + explorer + analyst + 5 execution + product analyst + release manager = 10.
        assert len(roster) == 10
        assert roster[0]["role"].startswith("QA Lead")
        names = {m["name"] for m in roster}
        assert any("Automation Engineer" in n for n in names)
        assert any("Reliability Engineer" in n for n in names)
        assert any("Stress" in n for n in names)
        assert any("Product Analyst" in n for n in names)

    def test_execution_categories_are_disjoint(self):
        lead = self._lead()
        seen = set()
        for agent in lead.execution_team:
            overlap = seen & agent.categories
            assert not overlap, f"category owned by two agents: {overlap}"
            seen |= agent.categories

    def test_every_executable_category_is_owned(self):
        lead = self._lead()
        owned = set().union(*[a.categories for a in lead.execution_team])
        executable = {
            Category.AVAILABILITY, Category.CONSOLE, Category.NETWORK,
            Category.ACCESSIBILITY, Category.PERFORMANCE, Category.LINKS,
            Category.FORMS, Category.FUNCTIONAL, Category.WORKFLOW,
            Category.LOGGING, Category.BUTTON, Category.STABILITY, Category.CONSISTENCY,
            Category.STRESS,
        }
        assert executable <= owned, f"unowned categories: {executable - owned}"


class TestFeatureSuggester:
    def _pages(self):
        from qa_agent.models import PageSnapshot
        # A minimal site: no search, no login, no forms.
        return [PageSnapshot(url="http://x", title="Home", text_excerpt="welcome to the shop")]

    def test_heuristic_suggests_missing_features(self):
        from qa_agent.suggestions import FeatureSuggester
        cfg = AgentConfig(url="http://x", openai_api_key="")  # AI disabled -> heuristic
        suggestions = FeatureSuggester(cfg, LLMClient(cfg)).suggest(self._pages())
        assert suggestions, "should produce suggestions"
        titles = " ".join(s["title"].lower() for s in suggestions)
        assert "search" in titles  # no search input present -> suggested
        assert all({"title", "rationale", "impact", "effort", "source"} <= set(s) for s in suggestions)

    def test_respects_max(self):
        from qa_agent.suggestions import FeatureSuggester
        cfg = AgentConfig(url="http://x", openai_api_key="", max_feature_suggestions=2)
        suggestions = FeatureSuggester(cfg, LLMClient(cfg)).suggest(self._pages())
        assert len(suggestions) <= 2


class TestStress:
    def test_stress_grades_results(self, tmp_path, monkeypatch):
        import qa_agent.executor as ex_mod
        cfg = AgentConfig(url="http://x", stress_requests=6, stress_concurrency=3,
                          stress_error_rate_budget=0.05, stress_p95_budget_ms=1000)
        ex = Executor(context=None, config=cfg, pages=[], screenshot_dir=str(tmp_path))

        # All requests succeed quickly -> PASS.
        monkeypatch.setattr(ex_mod.urllib.request, "urlopen",
                            lambda *a, **k: _FakeResp(200))
        res = ex._run_stress(_case(cat=Category.STRESS))
        assert res.status == Status.PASSED
        assert res.details["metrics"]["ok"] == 6
        assert res.details["metrics"]["failed"] == 0

    def test_stress_fails_on_high_error_rate(self, tmp_path, monkeypatch):
        import qa_agent.executor as ex_mod
        cfg = AgentConfig(url="http://x", stress_requests=6, stress_concurrency=3)
        ex = Executor(context=None, config=cfg, pages=[], screenshot_dir=str(tmp_path))

        def _boom(*a, **k):
            raise RuntimeError("connection refused")

        monkeypatch.setattr(ex_mod.urllib.request, "urlopen", _boom)
        res = ex._run_stress(_case(cat=Category.STRESS))
        assert res.status == Status.FAILED
        assert res.details["metrics"]["failed"] == 6


class _FakeResp:
    def __init__(self, status):
        self.status = status

    def read(self):
        return b"ok"

    def getcode(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class TestSampleValue:
    def test_email_and_defaults(self):
        assert "@" in Executor._sample_value({"type": "email"})
        assert Executor._sample_value({"type": "text"}) == "QA Test Value"

    def test_skips_non_fillable(self):
        for t in ("hidden", "submit", "button", "checkbox", "radio", "file", "select"):
            assert Executor._sample_value({"type": t}) is None
