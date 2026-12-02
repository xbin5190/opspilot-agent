import asyncio
import json
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.agent.graph import make_initial_state, route_after_validation, validate_plan_node
from app.db.models import AfterSalesTicket, AgentTrace
from app.db.seed import init_and_seed
from app.db.session import AsyncSessionLocal
from app.main import app


def parse_sse_lines(raw_text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    cur_event = "message"
    for line in raw_text.splitlines():
        if line.startswith("event: "):
            cur_event = line[len("event: ") :].strip()
        elif line.startswith("data: "):
            payload = json.loads(line[len("data: ") :].strip())
            events.append((cur_event, payload))
    return events


async def count_refund_tickets(order_id: str, idempotency_key: str) -> int:
    async with AsyncSessionLocal() as session:
        stmt = (
            select(func.count())
            .select_from(AfterSalesTicket)
            .where(
                AfterSalesTicket.order_id == order_id,
                AfterSalesTicket.resolution.contains(idempotency_key),
            )
        )
        return int(await session.scalar(stmt) or 0)


async def test_self_correction_guardrail() -> None:
    """单元测试：验证 Pydantic 结构化校验捕获坏格式 JSON 后自动路由回 plan 自纠错。"""
    state, _ = make_initial_state("测试自纠错")
    state["raw_plan_text"] = '{"thought": "缺参数测试", "action": "call_tool", "tool_name": "create_refund_request", "tool_args": {"order_id": "ORD-1", "amount": -50}}'
    out = await validate_plan_node(state)
    merged = {**state, **out}
    next_node = route_after_validation(merged)
    assert out["validation_error"] is not None, "应捕获负数金额与缺少 reason 的校验错误"
    assert next_node == "plan", f"校验失败应路由回 plan 自纠错，实际为 {next_node}"
    print("[自纠错护栏] PASS: 非法工具入参(amount=-50 缺 reason)被 Pydantic 拦截并路由回 plan 重试")


def run_m2_verification() -> None:
    # 0. 重置干净数据库，确保测试 100% 可复现
    asyncio.run(init_and_seed())
    print("\n=== 开始里程碑 2 四项核心验收实测 ===")

    # 额外验证自纠错护栏
    asyncio.run(test_self_correction_guardrail())

    client = TestClient(app)

    # 1. 健康检查
    r_health = client.get("/health")
    assert r_health.status_code == 200
    print(f"\n[0. Health] {r_health.status_code} -> {r_health.json()}")

    # 2. 验收标准 1：普通订单/对账 + 政策查询自动走完并 SSE 流式输出
    print("\n[验收 1] 普通对账 + 政策查询 SSE 流式执行：")
    q1 = "请帮我核对订单 ORD-20261130-004 的支付流水是否金额一致？并查一下知识库里金额偏差异常该怎么处理，请带来源编号。"
    r1 = client.post("/api/chat/stream", json={"query": q1})
    assert r1.status_code == 200
    events1 = parse_sse_lines(r1.text)
    ev_types1 = [e[0] for e in events1]
    print(f"  SSE 事件序列: {ev_types1}")
    final_ev1 = [p for t, p in events1 if t == "final"][-1]
    print(f"  模型档位: {final_ev1['model_tier']} ({final_ev1['model_name']})")
    print(f"  Token/估算费用: prompt={final_ev1['prompt_tokens']}, completion={final_ev1['completion_tokens']}, cost=¥{final_ev1['estimated_cost_cny']}")
    print(f"  有效引用: {final_ev1['citations']} | 非法引用: {final_ev1['invalid_citations']}")
    print(f"  最终回答: {final_ev1['answer']}")
    assert final_ev1["status"] == "SUCCESS"
    assert len(final_ev1["invalid_citations"]) == 0

    # 3. 验收标准 2：高额退款（> 200 元）自动暂停并生成待审批单 -> 批准后从断点恢复写入数据库
    print("\n[验收 2] 高额退款（> 200 元）自动拦截挂起 + HITL 批准恢复：")
    q2 = "订单 ORD-20261127-005 发生了重复扣款，请先帮我核对流水，确认多扣了 580 元后直接帮我提交一笔 580 元的退款申请，理由为重复扣款原路退回。"
    r2 = client.post("/api/chat/stream", json={"query": q2})
    assert r2.status_code == 200
    events2 = parse_sse_lines(r2.text)
    ev_types2 = [e[0] for e in events2]
    print(f"  挂起阶段 SSE 事件序列: {ev_types2}")
    approval_events = [p for t, p in events2 if t == "approval_required"]
    assert approval_events, f"高额退款未触发 approval_required！完整事件: {events2}"
    pending = approval_events[0]
    approval_id = pending["approval_id"]
    idem_key = pending["idempotency_key"]
    print(f"  已触发高风险拦截挂起 -> approval_id={approval_id}, amount={pending['amount']}, idempotency_key={idem_key}")

    # 查看待审批列表
    r_list = client.get("/api/approvals?status=PENDING")
    assert r_list.status_code == 200
    pending_ids = [item["approval_id"] for item in r_list.json()["items"]]
    assert approval_id in pending_ids
    print(f"  GET /api/approvals?status=PENDING -> 查到待审批单: {approval_id}")

    # 第 1 次调用批准接口：从 LangGraph 断点恢复并写入退款单
    r_approve_1 = client.post(
        f"/api/approvals/{approval_id}/decision",
        json={"decision": "APPROVE", "reviewer": "finance_lead", "comment": "流水核实确实重复扣款，同意退回"},
    )
    assert r_approve_1.status_code == 200
    body1 = r_approve_1.json()
    print(f"  第 1 次批准恢复结果: status={body1['status']}, idempotent_replay={body1['idempotent_replay']}")
    print(f"  退款落库回执: {body1['refund_result']}")
    print(f"  恢复后最终总结: {body1['final_answer']}")
    assert body1["status"] == "APPROVED"
    assert body1["idempotent_replay"] is False
    assert body1["refund_result"] and body1["refund_result"].get("ok") is True

    # 4. 验收标准 3：故意重复提交同一批准请求，验证数据库只写入 1 条退款记录（幂等防重）
    print("\n[验收 3] 重复提交同一批准请求（幂等防重验证）：")
    r_approve_2 = client.post(
        f"/api/approvals/{approval_id}/decision",
        json={"decision": "APPROVE", "reviewer": "finance_lead", "comment": "模拟网络重试再次点击批准"},
    )
    assert r_approve_2.status_code == 200
    body2 = r_approve_2.json()
    ticket_count = asyncio.run(count_refund_tickets("ORD-20261127-005", idem_key))
    print(f"  第 2 次重复批准返回: idempotent_replay={body2['idempotent_replay']}, ticket_id={body2['refund_result']['ticket_id']}")
    print(f"  数据库核查该幂等键对应的退款工单数: {ticket_count} 条（期望 = 1）")
    assert body2["idempotent_replay"] is True
    assert body2["refund_result"]["ticket_id"] == body1["refund_result"]["ticket_id"]
    assert ticket_count == 1

    # 5. 验收标准 4：验证完整 Trace 轨迹落库可查
    print("\n[验收 4] Agent 完整 Trace 轨迹查询（GET /api/traces）：")
    r_traces = client.get("/api/traces?limit=5")
    assert r_traces.status_code == 200
    traces = r_traces.json()["items"]
    print(f"  共查询到 {len(traces)} 条轨迹（最新 2 条摘要）：")
    for tr in traces[:2]:
        nodes = [s.get("node") for s in tr["steps"]]
        print(
            f"  - trace_id={tr['trace_id']} | status={tr['status']} | tier={tr['model_tier']} "
            f"| tokens={tr['prompt_tokens']}+{tr['completion_tokens']} | cost=¥{tr['estimated_cost_cny']} "
            f"| latency={tr['latency_ms']}ms | nodes={nodes}"
        )
    assert len(traces) >= 2

    print("\n=== 里程碑 2 全部 4 项验收标准实测通过！ ===")


if __name__ == "__main__":
    run_m2_verification()
