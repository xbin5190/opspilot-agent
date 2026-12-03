#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [[ -z "${PYTHON_BIN:-}" ]]; then
  if [[ -x "$ROOT_DIR/.venv/bin/python" ]]; then PYTHON_BIN="$ROOT_DIR/.venv/bin/python"
  elif [[ -x "$HOME/.venvs/opspilot-agent/bin/python" ]]; then PYTHON_BIN="$HOME/.venvs/opspilot-agent/bin/python"
  else PYTHON_BIN="python3"; fi
fi

cd "$ROOT_DIR"

echo "=== [1/2] 运行 OpsPilot M4.5 专项回归评测门禁 ==="
PYTHONPATH=backend "$PYTHON_BIN" -W ignore::SyntaxWarning -m app.eval.run_m45_regression

echo ""
echo "=== [2/2] 运行 M4 复杂语料四路检索基线回归（防退化） ==="
PYTHONPATH=backend "$PYTHON_BIN" -W ignore::SyntaxWarning -m app.eval.eval_rag_v2

if [[ "${1:-}" == "--with-golden30" ]]; then
  echo ""
  echo "=== [附加] 复跑原 30 条核心治理基线（防退化） ==="
  PYTHONPATH=backend "$PYTHON_BIN" -W ignore::SyntaxWarning -m app.eval.run_benchmark \
    --opspilot-only --disable-emotion-escalation --output data/eval/m45_golden30_regression.json
fi
