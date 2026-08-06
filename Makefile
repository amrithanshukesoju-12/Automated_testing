# Automated Testing Agent — common tasks.
#
#   make setup            create venv + install deps + install Chromium
#   make run URL=...       run the agent against a URL (FEATURE="..." optional)
#   make test              run the full suite (unit + integration)
#   make test-unit         run fast unit tests only (no browser)
#   make clean             remove venv, reports, caches

VENV := .venv
PY := $(VENV)/bin/python
PIP := $(VENV)/bin/pip
# Use a workspace-local browser dir so runs are self-contained.
export PLAYWRIGHT_BROWSERS_PATH := $(CURDIR)/.pw-browsers
# Keep compiled bytecode inside the workspace (some systems default to a
# read-only/global cache prefix).
export PYTHONPYCACHEPREFIX := $(CURDIR)/.pycache

# Optional args for `make run`
URL ?=
FEATURE ?=
CONTEXT ?=
ARGS ?=

.DEFAULT_GOAL := help

.PHONY: help
help:
	@echo "Targets:"
	@echo "  make setup                 Create venv, install deps, install Chromium"
	@echo "  make run URL=<url>         Run the agent (FEATURE=\"...\" CONTEXT=\"...\" ARGS=\"...\")"
	@echo "  make test                  Run full test suite"
	@echo "  make test-unit             Run fast unit tests only"
	@echo "  make lint                  Byte-compile check all modules"
	@echo "  make clean                 Remove venv, reports, caches"

$(VENV):
	python3 -m venv $(VENV)

.PHONY: setup
setup: $(VENV)
	$(PIP) install --upgrade pip
	$(PIP) install -r requirements-dev.txt
	$(VENV)/bin/playwright install chromium
	@echo "Setup complete."

.PHONY: run
run:
	@if [ -z "$(URL)" ]; then echo "Usage: make run URL=https://your-site.com [FEATURE=\"...\"]"; exit 2; fi
	$(PY) -m qa_agent "$(URL)" $(if $(FEATURE),--feature "$(FEATURE)") $(if $(CONTEXT),--context "$(CONTEXT)") $(ARGS)

.PHONY: test
test:
	$(PY) -m pytest

.PHONY: test-unit
test-unit:
	$(PY) -m pytest tests/test_unit.py

.PHONY: lint
lint:
	$(PY) -m compileall -q qa_agent tests

.PHONY: clean
clean:
	rm -rf $(VENV) reports .pytest_cache
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	@echo "Cleaned (kept .pw-browsers; remove manually to re-download browsers)."
