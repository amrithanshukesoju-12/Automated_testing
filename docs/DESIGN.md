# Design Document — Automated Testing Agent

**Status:** Draft v1.0
**Owner:** QA / Platform
**Last updated:** 2026-07-17

---

## 1. Purpose & Problem Statement

When a developer deploys a feature into an existing website, we need confidence that:

1. The **new feature works** as intended across its critical user flows.
2. The deployment **did not regress** existing behavior (availability, JS health, links).
3. The change meets baseline **quality gates** — accessibility, performance, and error hygiene.

Manual QA on every deploy is slow, inconsistent, and doesn't scale. This document describes the
design of an **AI-powered automated testing agent** that, given a deploy URL and a short
description of the change, autonomously plans, executes, and reports a thorough test suite and
emits a release-readiness verdict.

This document covers **how we test a deployed feature** (the agent's methodology) and, in
[§13](#13-testing-the-agent-itself), **how we test the agent itself**.

---

## 2. Goals & Non-Goals

### Goals
- **Zero-config baseline**: works on any URL with no test scripts written by hand.
- **Feature-aware**: uses the developer's description + live DOM to test the *specific* change.
- **Deterministic core, intelligent edges**: rule-based checks are reproducible; AI augments coverage.
- **Actionable reports**: severity-ranked findings, evidence (screenshots), and a clear verdict.
- **CI-native**: single command, meaningful exit codes, JSON output for gating.

### Non-Goals (v1)
- Replacing hand-written unit/integration tests owned by product teams.
- Authenticated multi-role journeys requiring complex secret management (planned — see §14).
- Load/stress testing and full cross-browser matrices (planned).
- Visual pixel-diff regression (planned).

---

## 3. Testing Philosophy

| Principle | Implication in design |
|---|---|
| **Test the change, in context** | Crawl the live deployment, then focus AI tests on the described feature while running regression-style baseline checks on everything touched. |
| **Black-box, user-perspective** | Drive a real browser exactly as a user would; assert on observable behavior, not internals. |
| **Fail loud, fail specific** | Every failure carries a category, severity, message, structured detail, and (where useful) a screenshot. |
| **Deterministic where it matters** | Availability/console/network/links/perf/a11y are rule-based and repeatable. AI is confined to *test generation*, never to pass/fail adjudication of core gates. |
| **Bounded & safe** | Same-origin by default, capped crawl/link counts, timeouts everywhere, non-destructive data. |
| **Graceful degradation** | No API key → full heuristic suite still runs. axe CDN unreachable → structural a11y fallback. |

---

## 4. System Architecture

The agent is a four-stage pipeline. Each stage has a single responsibility and a typed data
contract (`PageSnapshot`, `TestCase`, `TestResult`, `Report`).

```mermaid
flowchart LR
    A[Deploy URL + feature description] --> B[Crawl]
    B -->|PageSnapshot[]| C[Plan]
    C -->|TestCase[]| D[Execute]
    D -->|TestResult[]| E[Report]
    E --> F[HTML + JSON + verdict + exit code]

    subgraph Plan
      C1[Heuristic generator] --- C2[AI generator LLM]
    end
    subgraph Execute
      D1[Real Chromium / Playwright]
    end
```

| Stage | Module | Responsibility |
|---|---|---|
| Crawl | `crawler.py` | Visit page(s), extract structured snapshot of interactive elements + selectors. |
| Plan | `analyzer.py`, `llm.py` | Produce `TestCase`s: heuristic (always) + AI functional (when enabled). |
| Execute | `executor.py` | Run each `TestCase` in an isolated browser context; capture evidence. |
| Report | `reporter.py` | Aggregate results, compute verdict, render HTML/JSON, AI summary. |

Orchestration lives in `agent.py`; the CLI (`cli.py`) is the entry point.

### 4.1 Agent team model

The four stages are executed by a **team of role-based agents** (`agents/`) that mirror a real
QA org, coordinated by a master **QA Lead**. This keeps each concern owned by a clear "person",
makes progress logs attributable, and turns the category list into an explicit division of labor.

```mermaid
flowchart TD
    lead["QA Lead (master / orchestrator)"]
    lead --> explorer[Exploratory Tester -> crawl]
    lead --> analyst[Test Analyst -> plan]
    lead --> sdet["Automation Engineer (SDET)"]
    lead --> perf[Performance Engineer]
    lead --> a11y[Accessibility Specialist]
    lead --> rel[Reliability Engineer]
    lead --> release[Release Manager -> report]
    explorer --> board[("Shared TeamContext")]
    analyst --> board
    sdet --> board
    perf --> board
    a11y --> board
    rel --> board
    board --> release
```

- **Blackboard**: all agents read/write a shared `TeamContext` (`snapshots`, `cases`, `results`).
- **Category routing**: the QA Lead sends each planned `TestCase` to the execution specialist that
  *owns* its category; ownership is disjoint and exhaustive (enforced by unit tests), with a
  direct-execution safety net for any unclaimed category.
- **One session, many owners**: the Lead owns the Playwright browser + a single shared `Executor`,
  so the team split is organizational and never fragments the browser session or capture cache.
- **Backward compatible**: `TestingAgent` is now a thin facade over `QALeadAgent`; the report,
  verdict, and CLI behavior are unchanged. `python -m qa_agent --show-team` prints the roster.

| Agent | Real-world role | Categories owned |
|---|---|---|
| QA Lead (master) | Test Manager / Orchestrator | (routing + verdict; owns none directly) |
| Exploratory Tester | Manual/Exploratory Tester | crawl (produces snapshots) |
| Test Analyst | Test Designer | planning (produces test cases) |
| Automation Engineer (SDET) | Automation | availability, functional, workflow, forms, button, links |
| Performance Engineer | Performance Tester | performance |
| Accessibility Specialist | Accessibility Tester | accessibility |
| Reliability Engineer | Non-functional Tester | stability, consistency, logging, console, network |
| Release Manager | Reporting / Release | report compilation + verdict |

---

## 5. Test Taxonomy

The agent organizes coverage into **categories**. Each category defines *what* is verified, the
*oracle* (how we decide pass/fail), and a default *severity*.

| Category | What we test | Oracle (pass condition) | Default severity |
|---|---|---|---|
| **Availability** | Page loads & renders | HTTP status `< 400`, no navigation error | Critical |
| **Console** | Client-side JS health | No `console.error` / uncaught `pageerror` during load | High |
| **Network** | Resource integrity | No request returns `>= 400` or fails/aborts | High |
| **Logging** | Consolidated log audit | No errors/pageerrors/network failures (fail); no `console.warn` (warn) | Medium |
| **Button** | Interactive control health | Each discovered button clicks without producing a JS/page error | High |
| **Functional (AI)** | Single-interaction feature checks | The `expect_*` assertion in the generated test passes | Critical–Medium (model-assigned, validated) |
| **Workflow (AI)** | Multi-step user journeys | All `expect_*` in a ≥2-interaction flow pass | Critical–Medium (model-assigned, validated) |
| **Stability** | Run-to-run reliability | A flow/page load passes on every one of `repeat_runs` replays (mixed = flaky warning) | Medium |
| **Consistency** | Run-to-run determinism | The output fingerprint (URL + text hash + element counts) is identical across `repeat_runs` replays | Medium |
| **Forms** | Input validation & submission | Empty-submit surfaces validation; valid input submits with no JS error | High |
| **Accessibility** | WCAG baseline | No `serious`/`critical` axe-core violations (fallback: no structural issues) | Medium |
| **Performance** | Load responsiveness | DCL/Load/FCP within configured budget | Medium |
| **Links** | Navigation integrity | Same-origin links return `< 400` | Medium |

**Severity → verdict mapping** is defined in §9. Categories are individually toggleable via CLI
flags so teams can tune the gate per deployment.

---

## 6. AI Test-Generation Methodology

This is the core of "feature-aware" testing. The AI is used **only to generate candidate tests**,
not to judge results.

### 6.1 Inputs to the planner
- The developer's **feature description** (`--feature`) and **context** (`--context`: PR title/body, ticket, diff summary).
- A **compact page snapshot**: titles, headings, buttons, links, inputs, forms, and a text excerpt — each element carries a **CSS selector** that was observed on the live page.

### 6.2 Constrained output — the Action DSL
The model must return strict JSON describing tests as sequences of primitive actions. This narrow
DSL is the key safety and reliability mechanism: the executor can only perform these operations.

| Action | Meaning |
|---|---|
| `navigate {value}` | Go to a URL that appeared in the snapshot |
| `click {selector}` | Click an observed element |
| `fill {selector, value}` | Type into a field |
| `press {value}` | Keyboard key (e.g. `Enter`) |
| `wait {value}` | Fixed wait (ms) |
| `expect_visible {selector}` | Assert element becomes visible |
| `expect_text {value}` | Assert text appears in the page |
| `expect_not_text {value}` | Assert text (e.g. an error) is **absent** |
| `expect_url_contains {value}` | Assert navigation/routing outcome |

### 6.3 Guardrails
- **Selector grounding**: the prompt instructs the model to use *only* selectors present in the
  snapshot. Unknown selectors simply fail their action → surfaced as a normal failure, never a crash.
- **Assertion requirement**: every generated test must end with at least one `expect_*` — no
  "click and hope" tests.
- **Coverage bias**: prompt asks for happy-path *and* at least one negative/edge case per feature.
- **Bounded**: capped at `--max-ai-tests` (default 12); each test kept to 3–8 actions.
- **Deterministic fallback**: no key or malformed JSON → AI tests are simply omitted; heuristic
  suite is unaffected.

### 6.4 Why AI never adjudicates gates
Core quality gates (availability, console, network, a11y, perf, links) are pure functions of
observed runtime facts. Keeping the LLM out of adjudication makes those gates **reproducible and
auditable** — a requirement for CI trust.

---

## 7. Execution Model

- **Engine**: Playwright driving headless Chromium (real rendering, real JS, real network).
- **Isolation**: each test runs in its **own browser page**; failures don't cascade. Console/network
  captures for a given URL are **cached** so multiple checks share one navigation (fast + consistent).
- **Timeouts**: separate navigation (`30s`) and action (`10s`) budgets; every await is bounded.
- **Evidence**: functional and form tests capture screenshots on pass and on failure, stored under
  `reports/<timestamp>/screenshots/` and linked from the HTML report.
- **Instrumentation**: listeners attach *before* navigation to reliably capture `console`,
  `pageerror`, `response`, and `requestfailed` events.

### 7.1 Test data strategy
Form fields are filled with **type-aware synthetic data** (valid email, phone, URL, date, etc.).
Data is **non-destructive by design** and clearly marked (e.g. `qa.tester@example.com`,
`"This is an automated QA test message."`). Destructive-action awareness is a v2 concern (§14).

---

## 8. Reliability & Flakiness Strategy

Flaky results erode trust faster than missing coverage. Mitigations:

- **Settle waits**: `load` + best-effort `networkidle` before snapshotting/asserting.
- **Explicit waits over sleeps**: `expect_*` use `wait_for_selector` / `wait_for_function` polling.
- **Idempotent captures**: one navigation per URL feeds all runtime-fact checks.
- **Warning tier**: ambiguous outcomes (e.g. client-side nav with no HTTP status, perf over budget)
  become **warnings**, not hard failures — they inform without blocking.
- **Planned**: automatic **retry-on-failure (N=2)** for functional tests with quarantine tagging to
  distinguish flaky from consistently-failing.

---

## 9. Scoring & Verdict Model

Each `TestResult` has a status (`passed`/`failed`/`warning`/`skipped`/`error`) and inherits its
`TestCase` severity. The run-level **verdict** is computed deterministically:

| Verdict | Condition | CI exit code |
|---|---|---|
| **BLOCK** | any `error`, or any `critical`-severity failure/warning | `1` |
| **NEEDS ATTENTION** | any `failed`, or any `high`-severity failure/warning | `1` |
| **PASS WITH WARNINGS** | only `warning`s | `0` |
| **PASS** | all clear | `0` |

An optional **AI executive summary** adds a human-readable risk level and top findings on top of —
never replacing — this deterministic verdict.

---

## 10. Reporting

Every run writes to `reports/<timestamp>/`:

- **`report.html`** — severity-ranked, collapsible results; failures auto-expanded; screenshots
  inline; executive summary; verdict banner.
- **`report.json`** — full structured results for dashboards, gating, and trend analysis.
- **`screenshots/`** — evidence captured during interactive tests.

The JSON schema is stable and is the contract for any downstream CI/analytics integration.

---

## 11. CI/CD Integration — the Deploy Workflow

The intended trigger is a deployment (or preview/staging) event.

```mermaid
sequenceDiagram
    participant Dev
    participant CI
    participant Agent
    participant Deploy as Preview URL
    Dev->>CI: push / open PR
    CI->>Deploy: build & deploy feature
    CI->>Agent: python -m qa_agent <URL> --feature "$PR_TITLE" --context "$PR_BODY"
    Agent->>Deploy: crawl + execute tests
    Agent-->>CI: report.json + exit code
    CI-->>Dev: PASS → allow merge / FAIL → block + attach HTML report
```

- The **feature description** is auto-populated from the PR title/body, so no manual test authoring.
- **Exit code** gates the pipeline; the **HTML report** is uploaded as a build artifact.
- Recommended placement: run against a **preview/staging** deployment before promotion to prod.

---

## 12. Security & Safety

- **Same-origin by default** — crawling and link-checking stay on the target host unless
  `--allow-cross-origin` is set.
- **Bounded blast radius** — capped pages, links, and AI tests; timeouts on every operation.
- **Non-destructive data** — synthetic, clearly-labeled test inputs.
- **No direct model access to the site** — the LLM only proposes actions; the executor runs them
  against selectors that actually existed.
- **Secret handling** — API keys via env/`.env`; never logged or written to reports.

---

## 13. Testing the Agent Itself

To trust the tool, we validate it on multiple levels:

| Level | Approach |
|---|---|
| **Unit** | Pure logic: verdict/severity math (`Report.verdict`), snapshot parsing, DSL dispatch, test-data mapping — no browser needed. |
| **Component** | Crawler/executor against a **local fixture site** with deliberately seeded defects (broken link, 500 asset, console error, missing `alt`, unlabeled input, slow page, buggy form). Assert the agent catches each. |
| **Contract** | Golden `report.json` snapshots for the fixture site to detect regressions in output shape/verdict. |
| **AI planner (offline)** | Feed recorded snapshots to a **mocked LLM** returning canned JSON; assert `TestCase` construction and guardrail enforcement without live API calls. |
| **End-to-end** | The verified run in this repo (`the-internet.herokuapp.com`) — confirmed real detection of console/network/a11y issues. |

**Fixture-site defect matrix** (planned `tests/fixtures/`): each row is a known defect the agent
must report at the expected category + severity, giving us a measurable **true-positive rate** and
guarding against false negatives.

---

## 14. Limitations & Roadmap

| Area | v1 state | Planned |
|---|---|---|
| Auth flows | Unauthenticated only | Credential/session injection, role-based journeys |
| Browsers | Chromium | Firefox + WebKit matrix |
| Visual | None | Screenshot baseline diffing |
| Destructive actions | Avoided heuristically | Explicit allow/deny action policies |
| Retries | None | Auto-retry + flaky quarantine |
| Load | None | k6/Locust integration for perf-critical features |
| Regression baseline | Per-run | Cross-run trend + diff vs. previous deploy |

---

## 15. Open Questions

1. Should the gate default to **staging-only**, or also run a smoke subset against production?
2. What is the org's **accessibility bar** — block on `serious`, or `moderate` and above?
3. Do we want a **budget config file** per project (perf thresholds, enabled categories)?
4. How should authenticated features supply credentials in CI (vault, OIDC, per-repo secret)?

---

## Appendix A — Data Contracts (summary)

- `PageSnapshot`: `url, title, status_code, headings[], links[], buttons[], inputs[], forms[], images[], landmarks[], text_excerpt`
- `TestCase`: `id, title, category, description, severity, steps[], actions[], source(heuristic|ai)`
- `TestResult`: `case, status, message, details{}, evidence[], duration_ms`
- `Report`: `config, pages[], results[], verdict(), counts(), severity_counts(), ai_summary`
