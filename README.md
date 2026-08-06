# Automated Testing Agent

An AI-powered QA agent that tests a **newly deployed website feature** end-to-end and produces a
detailed report. Point it at a URL (optionally with a description of what changed), and it will:

1. **Crawl** the live page(s) and extract a structured snapshot of interactive elements.
2. **Plan** a test suite — heuristic checks always run; an LLM adds feature-specific
   functional end-to-end tests when an API key is available.
3. **Execute** the tests in a real Chromium browser (Playwright).
4. **Report** results as a polished HTML report + machine-readable JSON, with an AI
   executive summary and a release verdict.

## Prerequisites

- **Python 3.9+**
- **Git** (to clone the repo)
- **Google Chrome** — only for *live companion* mode (you drive Chrome; the agent observes)
- ~500 MB free disk for the bundled Chromium that Playwright downloads
- *(optional)* an `OPENAI_API_KEY` to enable AI-planned tests — everything else runs without it

## Get started in 3 steps

```bash
# 1. Clone
git clone https://github.com/<your-org-or-user>/Automated_testing.git
cd Automated_testing

# 2. One-command setup (venv + deps + Chromium)
./scripts/bootstrap.sh        # macOS / Linux / WSL
#   ...or: make setup

# 3. Run it
./qa https://your-site.com     # crawl + report
./qa --live                    # live companion (attach to your Chrome)
./qa --help                    # all options
```

> **Windows:** run the setup commands from [Install (manual)](#install-manual) in PowerShell,
> then use the included **`qa.bat`** wrapper (e.g. `qa https://your-site.com`). Or use **WSL**
> and follow the macOS/Linux steps above.

## The simple workflow

Give it a link, get a report with four sections:

```bash
python -m qa_agent "https://your-site.com"
```

1. **Bugs by type** — every failing/warning check grouped by category (availability, console,
   network, accessibility, forms, …).
2. **Feature testing** — functional + multi-step workflow + form + button checks that actively
   exercise the feature (AI-generated when a key is set, heuristic otherwise).
3. **Stress testing** — fires concurrent traffic at the URL and grades p95 latency, throughput,
   and error rate against a budget (`--stress-requests`, `--stress-concurrency`).
4. **Suggested new features** — a product-analyst pass proposes high-value additions the site
   appears to be missing (AI-grounded, heuristic fallback).

All four appear in both the terminal summary and the HTML/JSON report. Disable any with
`--no-stress` / `--no-suggestions` / `--no-...`.

## What it tests

| Category | What it checks |
|---|---|
| **Availability** | HTTP status, page renders, navigation errors |
| **Console** | JavaScript console errors & uncaught exceptions |
| **Network** | Failed resource requests (4xx/5xx/aborted) |
| **Logging** | Consolidated browser-side log audit — errors + uncaught exceptions + failed requests (fail) and console warnings (warn) |
| **Button** | Clicks every discovered button in isolation and flags any JS/page error on click |
| **Functional (AI)** | Feature-specific single-interaction checks with assertions |
| **Workflow (AI)** | Multi-step end-to-end user journeys (navigate → fill → click → expect) |
| **Stability** | Replays a flow/page load `--repeat-runs` times and flags pass/fail variance (flakiness) |
| **Consistency** | Replays a flow/page load `--repeat-runs` times and flags run-to-run output drift (non-determinism) |
| **Forms** | Empty-submit validation + valid submission without JS errors |
| **Accessibility** | `axe-core` WCAG scan (falls back to structural heuristics) |
| **Performance** | Navigation Timing / FCP against a budget |
| **Links** | Broken same-origin links |
| **Stress** | Concurrent-load test: p95 latency, throughput, and error rate vs. budget |

> **Stability vs. consistency:** *stability* measures whether repeated runs keep passing
> (variance in pass/fail — flakiness/crashes), while *consistency* measures whether repeated
> runs produce the **same observable output** (final URL + normalized visible-text hash +
> element counts). A page that renders a timestamp or random token will pass stability but
> fail consistency, so point consistency at flows you expect to be deterministic.

## Quickstart (Make)

The `Makefile` wraps setup, the browser path, and common tasks:

```bash
make setup                              # venv + deps + Chromium
make run URL=https://your-site.com FEATURE="New checkout flow"
make test                               # full suite (unit + integration)
make test-unit                          # fast unit tests only
make help                               # list all targets
```

## Install (manual)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

## Configure (optional, enables AI)

```bash
cp .env.example .env
# edit .env and set OPENAI_API_KEY
```

Without a key the agent still runs fully in **heuristic mode** (all non-AI checks).

## Usage

```bash
# Basic
python -m qa_agent https://your-site.com/new-feature

# With a feature description (dramatically improves AI test quality)
python -m qa_agent https://your-site.com/checkout \
  --feature "New one-page checkout with promo code field and Apple Pay button" \
  --context "PR #482: replaced multi-step checkout; promo codes call /api/promo"

# Crawl more of the site
python -m qa_agent https://your-site.com --max-pages 8 --depth 2

# Watch it run in a visible browser
python -m qa_agent https://your-site.com --headed
```

### Common flags

| Flag | Description |
|---|---|
| `-f, --feature` | Natural-language description of the deployed feature |
| `-c, --context` | Extra context (PR summary, ticket, diff notes) |
| `--max-pages` | Max pages to crawl (default 5) |
| `--depth` | Crawl depth (default 1) |
| `--headed` | Show the browser window |
| `--no-ai` | Force heuristic-only mode |
| `--repeat-runs` | Runs used by stability/consistency to measure variance (default 3) |
| `--max-buttons` | Max buttons to click in the button sweep (default 25) |
| `--no-accessibility` / `--no-performance` / `--no-links` / `--no-forms` | Disable a category |
| `--no-logging` / `--no-buttons` / `--no-stability` / `--no-consistency` | Disable a new pillar |
| `-o, --output` | Output directory (default `./reports`) |

## Live companion mode (co-testing authenticated apps)

Attach the QA team to a Chrome **you** drive and have it audit **passively** as you
walk through the site. Because it rides on your real session, this is the way to test
pages behind a login — you log in, the agents observe. They never click or navigate on
their own.

```bash
# 1) Launch Chrome with a remote-debugging port (a separate, throwaway profile):
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --remote-debugging-port=9222 --user-data-dir="$HOME/.qa-chrome"

# 2) In another terminal, attach the companion:
python -m qa_agent --live            # defaults to http://127.0.0.1:9222
# or point at a custom endpoint:
python -m qa_agent --live --cdp-url http://127.0.0.1:9222
```

When it connects it prints (and auto-opens) a **live dashboard** URL, e.g.
`http://127.0.0.1:<port>/live_dashboard.html`, showing pages visited, actions that passed,
and a real-time bug feed. Keep it open beside the browser as you test.

Now log in and browse. On every page (and every click) the specialists stream
attributed findings in real time, e.g.:

```
Ellie (Exploratory): navigated -> /edge_devices
Ravi (Reliability):  log audit @ /edge_devices :: clean logs
Marco (SDET):        request failed: POST /edge_devices -> 500
Sam (Accessibility): a11y @ /edge_devices :: html-has-lang, landmark-one-main
```

Press `Ctrl-C` to stop; a normal HTML + JSON report of everything observed is written to
`reports/<timestamp>/`. Live mode is read-only (log audit, structural a11y, performance,
console/network flags) — it does not run the button sweep or fill forms, so it won't
disturb your session.

## Output

Each run writes to `reports/<timestamp>/`:

- `report.html` — human-friendly report (open in a browser)
- `report.json` — full structured results for CI / dashboards
- `screenshots/` — evidence captured during functional & form tests

The process **exit code** is CI-friendly: `0` = pass / pass-with-warnings, `1` = failures,
`2` = the run itself crashed.

## Use in CI (example)

```yaml
- run: pip install -r requirements.txt && playwright install --with-deps chromium
- run: python -m qa_agent "$DEPLOY_URL" --feature "$PR_TITLE" --context "$PR_BODY"
  env:
    OPENAI_API_KEY: ${{ secrets.OPENAI_API_KEY }}
```

## Development & tests

The repo ships with a self-contained test suite that validates the agent against a **local
fixture site** seeded with known defects (broken link, 404 asset, JS console error, and
accessibility violations) — no external network required.

```bash
pip install -r requirements-dev.txt
playwright install chromium

pytest                 # full suite (unit + browser integration)
pytest tests/test_unit.py   # fast, no browser
```

- `tests/fixtures/site/` — the seeded fixture site
- `tests/fixtures/server.py` — throwaway HTTP server (returns 404s for seeded paths)
- `tests/test_unit.py` — pure-logic tests (verdict/severity/config/test-data)
- `tests/test_integration.py` — runs the agent end-to-end and asserts each defect is caught

> If you installed browsers to a workspace-local dir, the test suite auto-detects
> `./.pw-browsers`; otherwise set `PLAYWRIGHT_BROWSERS_PATH` yourself.

## Architecture

```
qa_agent/
  config.py      # run configuration
  models.py      # TestCase / TestResult / Report data models
  crawler.py     # Playwright crawler -> structured PageSnapshots
  llm.py         # OpenAI wrapper (degrades gracefully with no key)
  analyzer.py    # heuristic + AI test-plan generation
  executor.py    # runs each test category in a real browser
  reporter.py    # HTML + JSON reports + AI executive summary
  agent.py       # TestingAgent facade -> delegates to the QA Lead
  cli.py         # command-line interface
  agents/        # the QA agent team
    base.py        # BaseAgent + shared TeamContext (blackboard)
    specialists.py # role agents (Explorer, Analyst, SDET, Perf, A11y, Reliability, Release)
    master.py      # QALeadAgent -> assembles + orchestrates the team
```

### The QA agent team

Instead of one monolithic runner, the work is modeled as a **team of role-based
agents** coordinated by a master **QA Lead**. Run `python -m qa_agent --show-team`
to print the roster.

| Agent | QA role | Owns |
|---|---|---|
| **QA Lead** (master) | Test Manager / Orchestrator | Strategy, delegation, category routing, final verdict |
| **Exploratory Tester** | Manual/Exploratory Tester | Crawl + snapshot the feature |
| **Test Analyst** | Test Designer | Turn the feature + snapshot into a test plan |
| **Automation Engineer (SDET)** | Automation | Availability, functional, workflow, forms, buttons, links |
| **Performance Engineer** | Performance Tester | Performance budgets |
| **Accessibility Specialist** | Accessibility Tester | axe-core / WCAG |
| **Reliability Engineer** | Non-functional Tester | Stability, consistency, logging, console, network |
| **Release Manager** | Reporting / Release | Aggregate results, executive summary, verdict |

The QA Lead owns the browser session and a shared executor, then routes each
planned check to the specialist who owns its category — so the team split is
organizational and never fragments the browser session.

## How the AI is used

- **Planning**: the crawled snapshot + your feature description are sent to the model, which
  returns executable test cases (a small JSON action DSL: `navigate`, `click`, `fill`, `press`,
  `expect_visible`, `expect_text`, `expect_not_text`, `expect_url_contains`, `wait`).
- **Reporting**: results are summarized into a release-readiness verdict and top findings.

The model never touches your site directly — it only proposes actions, which the executor runs
against selectors that were actually present on the page.
