#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [[ -z "${PYTHON_BIN:-}" ]]; then
  if [[ -x "$ROOT_DIR/.venv/bin/python" ]]; then PYTHON_BIN="$ROOT_DIR/.venv/bin/python"
  elif [[ -x "$HOME/.venvs/opspilot-agent/bin/python" ]]; then PYTHON_BIN="$HOME/.venvs/opspilot-agent/bin/python"
  else PYTHON_BIN="python3"; fi
fi

cd "$ROOT_DIR"
PYTHONPATH="$ROOT_DIR/backend" "$PYTHON_BIN" -W ignore::SyntaxWarning -m app.eval.eval_rag --mode retrieval
