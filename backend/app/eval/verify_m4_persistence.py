import asyncio
import json
import os
import signal
import subprocess
import sys
import time
import httpx

from app.db.seed import init_and_seed

PORT = 8011
BASE_URL = f"http://127.0.0.1:{PORT}"


def wait_server_ready(timeout_sec: float = 20.0) -> dict:
    deadline = time.time() + timeout_sec
    last_err = None
    while time.time() < deadline:
        try:
            r = httpx.get(f"{BASE_URL}/health", timeout=2.0)
            if r.status_code == 200:
                return r.json()
        except Exception as exc:
            last_err = exc
        time.sleep(0.3)
    raise RuntimeError(f"等待 Uvicorn 就绪超时: {last_err}")


def start_uvicorn_proc() -> subprocess.Popen:
    env = os.environ.copy()
    cmd = [
        sys.executable,
        "-W",
        "ignore::SyntaxWarning",
        "-m",
        "uvicorn",
        "app.main:app",
        "--host",
        "127.0.0.1",
        "--port",
        str(PORT),
        "--log-level",
        "warning",
    ]
    return subprocess.Popen(cmd, env=env)


def parse_sse(raw: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    cur = "message"
    for line in raw.splitlines():
        if line.startswith("event: "):
            cur = line[7:].strip()
        elif line.startswith("data: "):
            events.append((cur, json.loads(line[6:].strip())))
    return events


def main() -> None:
    print("=== Step 4.1 & 4.2 硬核验收：PostgreSQL + AsyncPostgresSaver 跨进程重启断点恢复 ===")
    asyncio.run(init_and_seed())

    proc1 = start_uvicorn_proc()
    proc2 = None
    try:
        health1 = wait_server_ready()
        print(
            f"\n[进程 #1 PID={proc1.pid}] 已就绪 -> "
            f"db={health1['database_backend']}, checkpointer={health1['checkpointer_backend']}, redis={health1['redis_backend']}"
        )
        assert health1["database_backend"] == "postgresql"
        assert health1["checkpointer_backend"] == "postgres"
        assert health1["redis_backend"] == "redis"

        # 1. 在进程 #1 发起 580 元高额退款请求，触发 HITL 挂起并把检查点写入 PostgreSQL
        q = "订单 ORD-20261127-005 重复扣款了 580 元，请核对流水后直接帮我提交 580 元退款申请，理由为重复扣款原路退回。"
        resp = httpx.post(f"{BASE_URL}/api/chat/stream", json={"query": q}, timeout=60.0)
        assert resp.status_code == 200
        events = parse_sse(resp.text)
        approvals = [d for t, d in events if t == "approval_required"]
        assert approvals, f"未触发 approval_required！实际事件: {[t for t, _ in events]}"
        pending = approvals[0]
        approval_id = pending["approval_id"]
        thread_id = pending["thread_id"]
        idem_key = pending["idempotency_key"]
        print(f"[进程 #1] 高额退款已挂起并落库 PG Checkpointer -> approval_id={approval_id}, thread_id={thread_id}")

        # 2. 强杀进程 #1（SIGKILL = kill -9），彻底清空所有进程内存！
        os.kill(proc1.pid, signal.SIGKILL)
        proc1.wait(timeout=5)
        print(f"[故障注入] 已对进程 #1 (PID={proc1.pid}) 执行 SIGKILL (kill -9)，进程内存全部销毁！")
        time.sleep(0.5)

        # 3. 启动全新进程 #2，内存完全为空
        proc2 = start_uvicorn_proc()
        health2 = wait_server_ready()
        print(
            f"[进程 #2 PID={proc2.pid}] 已重启就绪 -> "
            f"db={health2['database_backend']}, checkpointer={health2['checkpointer_backend']}, redis={health2['redis_backend']}"
        )

        # 4. 向全新进程 #2 提交批准，验证从 PostgreSQL Checkpointer 精确恢复断点！
        approve_resp = httpx.post(
            f"{BASE_URL}/api/approvals/{approval_id}/decision",
            json={"decision": "APPROVE", "reviewer": "pg_restart_tester", "comment": "跨进程重启恢复测试"},
            timeout=60.0,
        )
        assert approve_resp.status_code == 200, approve_resp.text
        body = approve_resp.json()
        print(
            f"[进程 #2 恢复结果] status={body['status']} | resumed_from_checkpoint={body.get('resumed_from_checkpoint')} "
            f"| lock_backend={body.get('lock_backend')} | idempotent_replay={body.get('idempotent_replay')}"
        )
        print(f"[进程 #2 退款回执] {body.get('refund_result')}")
        print(f"[进程 #2 最终回答] {(body.get('final_answer') or '')[:220].replace(chr(10), ' ')}")

        assert body["status"] == "APPROVED"
        assert body.get("resumed_from_checkpoint") is True, "必须真正从 PG AsyncPostgresSaver 断点恢复！"
        assert body.get("lock_backend") == "redis"
        assert body["refund_result"] and body["refund_result"]["ok"] is True
        assert body["refund_result"]["idempotency_key"] == idem_key

        print("\n=== Step 4.1 & 4.2 实测通过：kill -9 重启后成功从 PostgreSQL 断点恢复执行并落库！===")
    finally:
        for p in (proc1, proc2):
            if p is not None and p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=5)
                except Exception:
                    p.kill()


if __name__ == "__main__":
    main()
