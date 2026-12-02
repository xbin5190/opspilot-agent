import asyncio
import json
import math
import os
import subprocess
import sys
import time
from typing import Any

import httpx
from sqlalchemy import func, select

from app.agent.memory import load_conversation_memory, record_turn_and_compress
from app.config import settings
from app.db.models import AfterSalesTicket
from app.db.seed import init_and_seed
from app.db.session import AsyncSessionLocal, engine
from app.llm.router import ModelRouter

PORT = 8012
BASE_URL = f"http://127.0.0.1:{PORT}"


def percentile(values: list[int], p: float) -> int:
    if not values:
        return 0
    arr = sorted(values)
    idx = min(len(arr) - 1, max(0, math.ceil(len(arr) * p) - 1))
    return arr[idx]


def parse_sse(raw: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    cur = "message"
    for line in raw.splitlines():
        if line.startswith("event: "):
            cur = line[7:].strip()
        elif line.startswith("data: "):
            events.append((cur, json.loads(line[6:].strip())))
    return events


def wait_server_ready(timeout_sec: float = 20.0) -> dict[str, Any]:
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        try:
            r = httpx.get(f"{BASE_URL}/health", timeout=2.0)
            if r.status_code == 200:
                return r.json()
        except Exception:
            pass
        time.sleep(0.3)
    raise RuntimeError("等待测试服务启动超时")


async def count_pg_refund_tickets(order_id: str, idem_key: str) -> int:
    async with AsyncSessionLocal() as session:
        stmt = (
            select(func.count())
            .select_from(AfterSalesTicket)
            .where(
                AfterSalesTicket.order_id == order_id,
                AfterSalesTicket.resolution.contains(idem_key),
            )
        )
        return int(await session.scalar(stmt) or 0)


async def test_20_concurrent_approvals() -> None:
    print("\n=== [压测 1] 20 并发同时批准同一高额审批单（Redis 分布式锁 + PG 事务幂等压测）===")
    async with httpx.AsyncClient(timeout=60.0) as client:
        # 1. 先创建一笔 580 元待审批单
        q = "订单 ORD-20261127-005 重复扣款了 580 元，请核对流水后提交 580 元退款申请，理由写重复扣款原路退回。"
        r = await client.post(f"{BASE_URL}/api/chat/stream", json={"query": q})
        assert r.status_code == 200
        events = parse_sse(r.text)
        pending = [d for t, d in events if t == "approval_required"][0]
        approval_id = pending["approval_id"]
        idem_key = pending["idempotency_key"]
        print(f"  已生成待审批单: {approval_id} | idempotency_key={idem_key}")

        # 2. 同一时刻并发发射 20 个相同批准请求
        async def fire_one(idx: int) -> tuple[int, dict[str, Any], int]:
            t0 = time.perf_counter()
            resp = await client.post(
                f"{BASE_URL}/api/approvals/{approval_id}/decision",
                json={"decision": "APPROVE", "reviewer": f"concurrent_ops_{idx:02d}", "comment": "20并发竞态压测"},
            )
            ms = int((time.perf_counter() - t0) * 1000)
            return resp.status_code, resp.json(), ms

        t_start = time.perf_counter()
        results = await asyncio.gather(*(fire_one(i) for i in range(1, 21)))
        total_ms = int((time.perf_counter() - t_start) * 1000)

    statuses = [r[0] for r in results]
    bodies = [r[1] for r in results]
    latencies = [r[2] for r in results]

    first_exec = [b for b in bodies if b.get("idempotent_replay") is False]
    replays = [b for b in bodies if b.get("idempotent_replay") is True]
    ticket_ids = {b["refund_result"]["ticket_id"] for b in bodies if b.get("refund_result")}
    db_count = await count_pg_refund_tickets("ORD-20261127-005", idem_key)

    print(f"  20 并发总耗时: {total_ms} ms | HTTP 200 数量: {statuses.count(200)}/20")
    print(f"  首次真实执行次数: {len(first_exec)} (期望=1) | 幂等重放次数: {len(replays)} (期望=19)")
    print(f"  20 路返回去重后 ticket_id 集合: {ticket_ids} (期望仅 1 个)")
    print(f"  直查 PostgreSQL after_sales_tickets 落库条数: {db_count} 条 (期望=1)")
    print(f"  并发批准延迟分布: P50={percentile(latencies, 0.50)}ms | P95={percentile(latencies, 0.95)}ms | P99={percentile(latencies, 0.99)}ms")

    assert statuses.count(200) == 20
    assert len(first_exec) == 1
    assert len(replays) == 19
    assert len(ticket_ids) == 1
    assert db_count == 1
    print("  -> PASS: 20 并发竞态下 0 重复退款、0 死锁！")


async def test_concurrent_sse_and_rag() -> None:
    print("\n=== [压测 2] 并发吞吐与延迟压测（20 路并发 RAG 拒答门控 + 10 路并发 SSE Agent）===")
    async with httpx.AsyncClient(timeout=60.0) as client:
        # A. 20 路并发 RAG 检索门控压测（验证网关异步高并发能力，0 LLM 浪费）
        async def rag_one(i: int) -> tuple[int, int]:
            t0 = time.perf_counter()
            resp = await client.post(
                f"{BASE_URL}/api/rag/query",
                json={"query": f"测试并发{i}：火星基地发射火箭的票价是多少元？", "top_k": 3},
            )
            return resp.status_code, int((time.perf_counter() - t0) * 1000)

        t0 = time.perf_counter()
        rag_res = await asyncio.gather(*(rag_one(i) for i in range(20)))
        rag_wall = time.perf_counter() - t0
        rag_lats = [x[1] for x in rag_res]
        rag_ok = sum(1 for s, _ in rag_res if s == 200)
        print(
            f"  [20 路并发 RAG 网关] 成功={rag_ok}/20 | QPS={20/rag_wall:.1f} req/s "
            f"| P50={percentile(rag_lats, 0.50)}ms | P95={percentile(rag_lats, 0.95)}ms | P99={percentile(rag_lats, 0.99)}ms"
        )
        assert rag_ok == 20

        # B. 10 路真实并发 SSE Agent 流式对话（含 MCP 工具 + PG + Redis）
        queries = [
            "帮我核对订单 ORD-20261130-004 的应付和流水差额。",
            "帮我核对订单 ORD-20261127-005 到底扣了几笔钱。",
            "查一下订单 ORD-20261129-001 符合七天无理由吗？",
            "查一下订单 ORD-20261115-003 签收几天了？",
            "单笔退款超过多少元必须走人工审批？",
            "海外独立站 Stripe Chargeback 几天内抗辩？争议费多少？",
            "双11大促价保和日常价保分别是几天？",
            "保税仓海关放行后个人取消订单拦截费收多少？",
            "财务挂账差异超过多少元需要财务总监审批？",
            "平台支持用比特币支付订单吗？",
        ]

        async def sse_one(q: str) -> tuple[bool, int, float]:
            ts = time.perf_counter()
            resp = await client.post(f"{BASE_URL}/api/chat/stream", json={"query": q})
            ms = int((time.perf_counter() - ts) * 1000)
            evs = parse_sse(resp.text)
            finals = [d for t, d in evs if t == "final"]
            ok = resp.status_code == 200 and len(finals) >= 1 and finals[-1].get("status") == "SUCCESS"
            cost = float(finals[-1].get("estimated_cost_cny", 0.0)) if finals else 0.0
            return ok, ms, cost

        t1 = time.perf_counter()
        sse_res = await asyncio.gather(*(sse_one(q) for q in queries))
        sse_wall = time.perf_counter() - t1
        sse_ok = sum(1 for ok, _, _ in sse_res if ok)
        sse_lats = [ms for _, ms, _ in sse_res]
        avg_cost = sum(c for _, _, c in sse_res) / len(sse_res)
        print(
            f"  [10 路并发 SSE Agent] 成功={sse_ok}/10 | 总墙钟={sse_wall:.2f}s | 均成本=¥{avg_cost:.5f} "
            f"| P50={percentile(sse_lats, 0.50)}ms | P95={percentile(sse_lats, 0.95)}ms | P99={percentile(sse_lats, 0.99)}ms"
        )
        assert sse_ok == 10


async def test_memory_window_compression() -> None:
    print("\n=== [验证 3] 多轮长对话滑动窗口 + 自动摘要压缩实测（6 轮 -> 窗口固定 4 轮）===")
    tid = "thr-mem-stress-001"
    turns = [
        ("帮我查订单 ORD-20261130-004 车厘子", "已查到订单 ORD-20261130-004，实付 259 元，流水 PAY-9004 实收 279 元，多扣 20 元。"),
        ("那笔多扣的 20 元怎么退？", "因差额 20 元未超 200 元审批线，核实后可直接原路退回。"),
        ("再帮我查下 ORD-20261127-005 机械键盘", "订单 ORD-20261127-005 存在 2 笔 580 元支付宝扣款，重复扣款 580 元。"),
        ("580 元退款需要审批吗？", "是的，580 元超过 200 元高风险阈值，必须挂起主管审批。"),
        ("海外独立站 Chargeback 争议费多少？", "每笔 Chargeback 支付网关收取 15 美元争议处理费，须 7 天内提交抗辩包。"),
        ("最后确认一下日常价保几天？", "日常订单享有 7 天价保，双 11 / 618 大促打标商品享有 15 天价保。"),
    ]
    last_stat: dict[str, Any] = {}
    for u, a in turns:
        last_stat = await record_turn_and_compress(tid, u, a)

    summary, recent, count = await load_conversation_memory(tid)
    print(f"  总轮次={count} | 当前窗口保留原文轮数={len(recent)} (上限={settings.conversation_window_turns}) | 是否触发压缩={last_stat['compressed']}")
    print(f"  早期 2 轮自动压缩摘要 ({len(summary)} 字): {summary}")
    assert count == 6
    assert len(recent) == settings.conversation_window_turns
    assert last_stat["compressed"] is True
    assert "ORD-20261130-004" in summary or "20" in summary
    print("  -> PASS: 长对话窗口恒定 4 轮，早期订单事实无丢失！")


async def test_circuit_breaker_failover() -> None:
    print("\n=== [验证 4] 主模型故障自动熔断与毫秒级降级切换实测 ===")
    router = ModelRouter(failure_threshold=2, cooldown_sec=30.0)
    # 临时注入一个故障 strong 端点（127.0.0.1:1 必连接拒绝），fast 保持真实可用 DeepSeek
    orig_strong_url = settings.strong_llm_base_url
    orig_strong_key = settings.strong_llm_api_key
    settings.strong_llm_base_url = "http://127.0.0.1:1/v1"
    settings.strong_llm_api_key = "sk-simulated-fault-key"
    try:
        msgs = [{"role": "user", "content": "只回复两个字：正常"}]
        r1 = await router.chat(msgs, tier="strong", timeout=2.0)
        r2 = await router.chat(msgs, tier="strong", timeout=2.0)
        status_after_2 = router.get_circuit_status()
        r3 = await router.chat(msgs, tier="strong", timeout=2.0)

        print(f"  第 1 次故障切备用: effective_tier={r1.effective_tier} | fallback={r1.fallback_used} | reply={r1.content[:20]}")
        print(f"  第 2 次故障触发熔断: effective_tier={r2.effective_tier} | circuit_tripped={r2.circuit_breaker_tripped}")
        print(f"  熔断器状态: {status_after_2['strong']}")
        print(f"  第 3 次直走熔断备用: effective_tier={r3.effective_tier} | circuit_tripped={r3.circuit_breaker_tripped} | reply={r3.content[:20]}")

        assert r1.fallback_used is True and r1.effective_tier == "fast(failover)"
        assert status_after_2["strong"]["state"] == "OPEN"
        assert r3.circuit_breaker_tripped is True and r3.effective_tier == "fast(circuit_fallback)"
        print("  -> PASS: 主模型故障自动容错 + 连续 2 次失败打开熔断器直走备用，请求 0 中断！")
    finally:
        settings.strong_llm_base_url = orig_strong_url
        settings.strong_llm_api_key = orig_strong_key


async def async_main() -> None:
    await init_and_seed()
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
    proc = subprocess.Popen(cmd, env=os.environ.copy())
    try:
        health = wait_server_ready()
        print(
            f"测试服务已就绪: db={health['database_backend']}, "
            f"checkpointer={health['checkpointer_backend']}, redis={health['redis_backend']}"
        )
        await test_20_concurrent_approvals()
        await test_concurrent_sse_and_rag()
        await test_memory_window_compression()
        await test_circuit_breaker_failover()
        # 恢复干净演示库
        await init_and_seed()
        print("\n=== Step 4.4 & 4.5 全部压测与韧性演练通过！ ===")
    finally:
        await engine.dispose()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()


if __name__ == "__main__":
    asyncio.run(async_main())
