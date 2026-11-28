#!/usr/bin/env bash
# Finora setup for Linux or WSL. Safe to re-run.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if ! command -v python3 >/dev/null 2>&1; then
    echo "python3 is required." >&2
    exit 1
fi

if [ ! -d .venv ]; then
    python3 -m venv .venv
fi

./.venv/bin/python -m pip install --upgrade pip --quiet
./.venv/bin/python -m pip install -r requirements.txt --quiet
./.venv/bin/python main.py --init

if [ ! -f .env ]; then
    cp .env.example .env
    echo "Created .env. Add your Telegram token, user ID and DeepSeek key."
fi

echo "Finora is installed. Edit .env, then run:"
echo "  ./.venv/bin/python main.py --check"
echo "  ./.venv/bin/python main.py"
