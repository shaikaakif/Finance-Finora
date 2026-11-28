#!/usr/bin/env bash
# Start Finora on Linux or WSL after deploy/deploy.sh.
set -euo pipefail
cd "$(dirname "$0")"
exec ./.venv/bin/python main.py
