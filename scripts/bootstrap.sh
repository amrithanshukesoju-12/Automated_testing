#!/usr/bin/env bash
# One-command setup for the Automated Testing Agent (macOS / Linux / WSL).
#
#   ./scripts/bootstrap.sh
#
# Creates a project-local virtual environment, installs dependencies, and
# downloads the Chromium browser Playwright needs. Safe to re-run.
set -euo pipefail

# Always operate from the repo root, regardless of where this is invoked from.
cd "$(dirname "$0")/.."

# Keep the browser download inside the project so runs are self-contained.
export PLAYWRIGHT_BROWSERS_PATH="$PWD/.pw-browsers"

PYTHON="${PYTHON:-python3}"

if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "Error: '$PYTHON' not found. Install Python 3.9+ or set PYTHON=/path/to/python3." >&2
  exit 1
fi

# Require Python 3.9+.
if ! "$PYTHON" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)'; then
  echo "Error: Python 3.9+ is required. Found: $("$PYTHON" --version 2>&1)" >&2
  exit 1
fi

echo "==> Creating virtual environment (.venv)"
"$PYTHON" -m venv .venv

echo "==> Upgrading pip and installing dependencies"
./.venv/bin/pip install --upgrade pip
./.venv/bin/pip install -r requirements-dev.txt

echo "==> Installing Chromium for Playwright (this may take a minute)"
./.venv/bin/playwright install chromium

if [ ! -f .env ] && [ -f .env.example ]; then
  cp .env.example .env
  echo "==> Created .env from .env.example (add OPENAI_API_KEY to enable AI tests)"
fi

cat <<'EOF'

Setup complete.

Try it:
  ./qa https://your-site.com     # crawl a site and write a report (heuristic mode)
  ./qa --live                    # live companion: attach to a Chrome you drive
  ./qa --help                    # all options

Optional: edit .env and set OPENAI_API_KEY to enable AI-planned tests.
EOF
