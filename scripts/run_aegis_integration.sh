#!/usr/bin/env bash
set -euo pipefail

OPSPILOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
AEGIS_DIR="${AEGIS_DIR:-$OPSPILOT_DIR/../aegis-sandbox}"
GO_BIN="${GO_BIN:-$(command -v go || echo "$HOME/.local/go/bin/go")}"
if [[ -z "${PYTHON_BIN:-}" ]]; then
  if [[ -x "$OPSPILOT_DIR/.venv/bin/python" ]]; then PYTHON_BIN="$OPSPILOT_DIR/.venv/bin/python"
  elif [[ -x "$HOME/.venvs/opspilot-agent/bin/python" ]]; then PYTHON_BIN="$HOME/.venvs/opspilot-agent/bin/python"
  else PYTHON_BIN="python3"; fi
fi

export DATABASE_URL="${DATABASE_URL:-postgresql+asyncpg://opspilot:opspilot_dev@127.0.0.1:5432/opspilot}"
export REDIS_URL="${REDIS_URL:-redis://127.0.0.1:6379/0}"
export AEGIS_MCP_URL="${AEGIS_MCP_URL:-http://127.0.0.1:8090/mcp}"

AEGIS_PID=""
cleanup() {
  if [[ -n "$AEGIS_PID" ]]; then
    kill -TERM "$AEGIS_PID" 2>/dev/null || true
    wait "$AEGIS_PID" 2>/dev/null || true
  fi
  echo ""
  echo "=== aegisd 生命周期日志（启动预热 -> 优雅关闭回收）==="
  cat /tmp/aegisd_m42.log || true
}
trap cleanup EXIT

echo "=== [0/4] 编译并拉起 aegis-sandbox 控制面 (http://127.0.0.1:8090/mcp) ==="
(cd "$AEGIS_DIR" && "$GO_BIN" build -o /tmp/aegisd_bin ./cmd/aegisd)
/tmp/aegisd_bin > /tmp/aegisd_m42.log 2>&1 &
AEGIS_PID=$!

READY=0
for i in $(seq 1 40); do
  if curl -fsS "$AEGIS_MCP_URL" >/dev/null 2>&1; then
    echo "[READY] aegisd MCP 端点已就绪（耗时约 $((i * 500))ms）"
    READY=1
    break
  fi
  sleep 0.5
done

if [[ "$READY" -ne 1 ]]; then
  echo "[ERROR] 等待 aegisd 启动超时"
  exit 1
fi

cd "$OPSPILOT_DIR"
PYTHONPATH=backend "$PYTHON_BIN" -W ignore::SyntaxWarning -m app.eval.verify_aegis_integration
