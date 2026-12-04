import asyncio
from datetime import datetime
import json
import time
from typing import Any

import httpx
from sqlalchemy import delete

from app.config import PROJECT_ROOT, settings
from app.db.migrate import ensure_m45_schema
from app.db.models import AgentTrace
from app.db.session import AsyncSessionLocal, engine
from app.main import app, lifespan
from app.mcp_tools.server import call_mcp_tool

REPORT_FILE = PROJECT_ROOT / "data" / "eval" / "aegis_integration_report.json"


def _parse_sse(raw_text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    cur_event = ""
    for line in raw_text.splitlines():
        if line.startswith("event:"):
            cur_event = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            events.append((cur_event, json.loads(line.split(":", 1)[1].strip())))
    return events


async def run_verify() -> dict[str, Any]:
    t_all = time.perf_counter()
    await ensure_m45_schema()
    created_trace_ids: list[str] = []

    print("=== [1/4] 直连校验 OpsPilot MCP Tool -> aegis-sandbox (PostgreSQL CSV -> Pandas -> Stateful Matplotlib) ===", flush=True)
    t1 = time.perf_counter()
    direct_res = await call_mcp_tool(
        "run_reconciliation_code_in_sandbox",
        {"analysis_goal": "全量多平台订单与支付流水精确财务对账并生成差异图表"},
    )
    direct_ms = int((time.perf_counter() - t1) * 1000)
    assert direct_res.get("ok") is True, f"直连沙箱对账失败: {direct_res}"

    summary = direct_res["reconciliation_summary"]
    assert summary["total_orders"] == 6, summary
    assert summary["anomaly_orders"] == 2, summary
    assert abs(summary["total_payable_cny"] - 1875.0) < 1e-6, summary
    assert abs(summary["total_paid_cny"] - 2475.0) < 1e-6, summary
    assert abs(summary["total_diff_cny"] - 600.0) < 1e-6, summary

    anom_map = {a["order_id"]: a for a in summary["anomaly_details"]}
    assert "ORD-20261130-004" in anom_map and abs(anom_map["ORD-20261130-004"]["diff_amount"] - 20.0) < 1e-6
    assert "ORD-20261127-005" in anom_map and abs(anom_map["ORD-20261127-005"]["diff_amount"] - 580.0) < 1e-6

    artifacts = direct_res.get("artifacts") or []
    assert len(artifacts) >= 1 and artifacts[0]["is_valid_png"] is True and artifacts[0]["size_bytes"] > 5000, artifacts
    metrics = direct_res["sandbox_metrics"]
    assert metrics["stateful_memory_reused"] is True, metrics

    print(
        f"[PASS] 直连双轮 Stateful 沙箱对账成功 ({direct_ms}ms) | "
        f"订单={summary['total_orders']} 异常={summary['anomaly_orders']} "
        f"应付=¥{summary['total_payable_cny']:.2f} 实收=¥{summary['total_paid_cny']:.2f} 差额=+¥{summary['total_diff_cny']:.2f}",
        flush=True,
    )
    print(
        f"       MCP Server={direct_res['mcp_server']} | session={direct_res['session_id']} | "
        f"metrics={metrics}",
        flush=True,
    )
    print(
        f"       真实 PNG 产物: {artifacts[0]['local_path']} ({artifacts[0]['size_bytes']} bytes, valid_png={artifacts[0]['is_valid_png']})",
        flush=True,
    )

    print("\n=== [2/4] 校验买家身份 IDOR 权限硬拦截（严禁买家越权运行全店批量财务沙箱）===", flush=True)
    idor_res = await call_mcp_tool(
        "run_reconciliation_code_in_sandbox",
        {"caller_user_id": "U-1001"},
    )
    assert idor_res.get("ok") is False and idor_res.get("forbidden") is True, idor_res
    print(f"[PASS] 买家账号 U-1001 越权调用被硬拦截: {idor_res['error']}", flush=True)

    print("\n=== [3/4] 端到端真实 LLM Agent SSE 联动（OpsPilot LangGraph -> Aegis-Sandbox MCP -> 产物路由下载）===", flush=True)
    async with lifespan(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver", timeout=90.0) as client:
            await client.put("/api/merchant/config", json={"run_mode": "auto", "active_platform": "taobao"})

            t2 = time.perf_counter()
            r_sse = await client.post(
                "/api/chat/stream",
                json={
                    "query": "请用安全沙箱跑 Python Pandas 代码，对全平台所有订单和支付流水做一次批量财务对账汇总，找出多扣款和重复扣款的订单及精确差额，并生成财务差异图表。",
                    "platform": "taobao",
                },
            )
            e2e_ms = int((time.perf_counter() - t2) * 1000)
            assert r_sse.status_code == 200, r_sse.text
            events = _parse_sse(r_sse.text)
            tool_calls = [p for ev, p in events if ev == "tool_call"]
            final = dict(events)["final"]
            created_trace_ids.append(final["trace_id"])

            called_names = [tc.get("tool_name") for tc in tool_calls]
            assert "run_reconciliation_code_in_sandbox" in called_names, f"LLM 未调用沙箱工具: {called_names}"
            reply_text = final["buyer_reply"]
            assert "600" in reply_text and "580" in reply_text and "20" in reply_text, f"回复缺少精确对账数字: {reply_text}"

            print(
                f"[PASS] 真实 LLM 端到端联动成功 ({e2e_ms}ms) | tools={called_names} | status={final['status']}",
                flush=True,
            )
            print(f"       OpsPilot 总结输出: {reply_text.replace(chr(10), ' ')[:220]}", flush=True)

            print("\n=== [4/4] 校验 OpsPilot 静态路由下载沙箱生成的真实 PNG 图表 ===", flush=True)
            preview_url = artifacts[0]["opspilot_preview_url"]
            r_img = await client.get(preview_url)
            assert r_img.status_code == 200 and r_img.content.startswith(b"\x89PNG\r\n\x1a\n"), r_img.status_code
            print(f"[PASS] GET {preview_url} 返回 200 且为有效 PNG（{len(r_img.content)} bytes）", flush=True)

    # 校验 aegis-sandbox 统计（确认租约已归还、无泄漏）
    aegis_stats: dict[str, Any] = {}
    try:
        base_url = settings.aegis_mcp_url[:-4] if settings.aegis_mcp_url.endswith("/mcp") else settings.aegis_mcp_url
        async with httpx.AsyncClient(timeout=5.0) as c:
            r_st = await c.get(f"{base_url}/api/v1/stats")
            if r_st.status_code == 200:
                aegis_stats = r_st.json()
    except Exception:
        pass

    if created_trace_ids:
        async with AsyncSessionLocal() as session:
            await session.execute(delete(AgentTrace).where(AgentTrace.trace_id.in_(created_trace_ids)))
            await session.commit()
    await engine.dispose()

    report = {
        "generated_at": datetime.now().isoformat(sep=" ", timespec="seconds"),
        "aegis_mcp_url": settings.aegis_mcp_url,
        "direct_mcp_ms": direct_ms,
        "e2e_langgraph_ms": e2e_ms,
        "total_elapsed_sec": round(time.perf_counter() - t_all, 2),
        "reconciliation_summary": summary,
        "sandbox_metrics": metrics,
        "artifacts": artifacts,
        "e2e_tools_called": called_names,
        "e2e_reply_preview": reply_text[:300],
        "aegis_pool_stats_after": aegis_stats,
        "all_passed": True,
    }
    REPORT_FILE.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n=== 双项目真联动（OpsPilot x Aegis-Sandbox）全部 4 项验收通过 | 报告: {REPORT_FILE} ===")
    return report


if __name__ == "__main__":
    asyncio.run(run_verify())
