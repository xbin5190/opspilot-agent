#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [[ -z "${PYTHON_BIN:-}" ]]; then
  if [[ -x "$ROOT_DIR/.venv/bin/python" ]]; then PYTHON_BIN="$ROOT_DIR/.venv/bin/python"
  elif [[ -x "$HOME/.venvs/opspilot-agent/bin/python" ]]; then PYTHON_BIN="$HOME/.venvs/opspilot-agent/bin/python"
  else PYTHON_BIN="python3"; fi
fi

cd "$ROOT_DIR"
if [[ -z "${DATABASE_URL:-}" && ! -f "$ROOT_DIR/opspilot.db" ]]; then
  PYTHONPATH="$ROOT_DIR/backend" "$PYTHON_BIN" -W ignore::SyntaxWarning -m app.db.seed
fi

echo "=== OpsPilot 全栈控制台启动中: http://127.0.0.1:8000 ==="
PYTHONPATH="$ROOT_DIR/backend" "$PYTHON_BIN" -m uvicorn app.main:app --host 0.0.0.0 --port 8000
