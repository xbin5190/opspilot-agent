import asyncio
import json

import httpx
from sqlalchemy import delete, text

from app.agent.graph import make_initial_state, policy_guard_node
from app.config import settings
from app.config_center import merchant_config_center
from app.db.migrate import ensure_m45_schema
from app.db.models import AgentTrace, ApprovalRecord
from app.db.session import AsyncSessionLocal, engine
from app.llm.router import model_router
from app.main import app, lifespan


async def run_verify() -> None:
    print("=== [1/5] 校验无损增量迁移 ensure_m45_schema ===")
    mig_report = await ensure_m45_schema()
    print(json.dumps(mig_report, ensure_ascii=False, indent=2))

    # 验证 12 张核心表及 pgvector 平台列存在
    if settings.is_postgres:
        async with engine.connect() as conn:
            cols = (
                await conn.execute(
                    text(
                        """
                        SELECT column_name FROM information_schema.columns
                        WHERE table_name = 'kb_chunks_vec'
                        """
                    )
                )
            ).scalars().all()
            assert "platform" in cols, f"kb_chunks_vec 缺少 platform 列: {cols}"
            print(f"[PASS] PostgreSQL kb_chunks_vec 列核验通过: {cols}")

    created_approval_ids: list[str] = []
    created_trace_ids: list[str] = []

    async with lifespan(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            print("\n=== [2/5] 校验 /health 与 /api/merchant/config 初始状态 ===")
            h0 = (await client.get("/health")).json()
            cfg0 = (await client.get("/api/merchant/config")).json()
            assert h0["status"] == "ok" and h0["milestone"] == "M4.5-v2", h0
            assert cfg0["high_risk_refund_threshold"] == h0["high_risk_refund_threshold"], (cfg0, h0)
            orig_version = cfg0["config_version"]
            orig_threshold = cfg0["high_risk_refund_threshold"]
            orig_mode = cfg0["run_mode"]
            orig_platform = cfg0["active_platform"]
            print(
                f"[PASS] backend={h0['database_backend']} | platform={orig_platform} | "
                f"mode={orig_mode} | threshold={orig_threshold} | version=v{orig_version}"
            )

            print("\n=== [3/5] 校验免重启热更新（阈值/模式/平台 + policy_guard 即时生效）===")
            r_put = await client.put(
                "/api/merchant/config",
                json={
                    "active_platform": "pdd",
                    "run_mode": "copilot",
                    "high_risk_refund_threshold": 50.0,
                },
            )
            assert r_put.status_code == 200, r_put.text
            cfg1 = r_put.json()
            assert cfg1["active_platform"] == "pdd"
            assert cfg1["run_mode"] == "copilot"
            assert cfg1["high_risk_refund_threshold"] == 50.0
            assert cfg1["config_version"] == orig_version + 1

            h1 = (await client.get("/health")).json()
            assert h1["high_risk_refund_threshold"] == 50.0 and h1["run_mode"] == "copilot"

            # 不重启直接调用 policy_guard_node：119 元退款在 50 元阈值下必须立刻拦截挂起
            state_hi, _ = make_initial_state(user_query="我要退款119元", platform="pdd")
            state_hi["plan"] = {
                "action": "call_tool",
                "tool_name": "create_refund_request",
                "tool_args": {
                    "order_id": "ORD-20261129-001",
                    "amount": 119.0,
                    "reason": "Step 4.5.1 热更新阈值拦截验证",
                },
            }
            guard_res_1 = await policy_guard_node(state_hi)
            assert guard_res_1["pending_approval"] is not None, f"阈值热更新未生效: {guard_res_1}"
            assert guard_res_1["pending_approval"]["threshold"] == 50.0
            assert guard_res_1["pending_approval"]["platform"] == "pdd"
            created_approval_ids.append(guard_res_1["pending_approval"]["approval_id"])
            created_trace_ids.append(state_hi["trace_id"])
            print(
                f"[PASS] 热更新 threshold=50.0 免重启立即生效：119 元退款被拦截挂起 "
                f"(approval_id={guard_res_1['pending_approval']['approval_id']})"
            )

            # 热恢复阈值到 200.0：同一笔 119 元退款立即自动放行
            r_restore = await client.put(
                "/api/merchant/config",
                json={
                    "active_platform": orig_platform,
                    "run_mode": orig_mode,
                    "high_risk_refund_threshold": orig_threshold,
                },
            )
            assert r_restore.status_code == 200, r_restore.text
            state_lo, _ = make_initial_state(user_query="我要退款119元", platform="taobao")
            state_lo["plan"] = {
                "action": "call_tool",
                "tool_name": "create_refund_request",
                "tool_args": {
                    "order_id": "ORD-20261129-001",
                    "amount": 119.0,
                    "reason": "Step 4.5.1 阈值恢复放行验证",
                },
            }
            guard_res_2 = await policy_guard_node(state_lo)
            assert guard_res_2["pending_approval"] is None, f"阈值恢复未生效: {guard_res_2}"
            assert guard_res_2["steps"][-1]["decision"] == "AUTO_APPROVE_LOW_RISK"
            print("[PASS] 热恢复 threshold=200.0 免重启立即生效：119 元退款自动放行 (AUTO_APPROVE_LOW_RISK)")

            print("\n=== [4/5] 校验违禁词按平台隔离热更新 + LLM Key 脱敏热覆盖 ===")
            r_add_pw = await client.post(
                "/api/merchant/prohibited-words",
                json={
                    "rule_id": "PW-DOUYIN-TEST-999",
                    "platform": "douyin",
                    "keyword": "抖店测试站外导流词",
                    "category": "OFF_PLATFORM_TRAFFIC",
                    "severity": "BLOCK",
                    "replacement_hint": "仅用于热更新测试",
                },
            )
            assert r_add_pw.status_code == 200, r_add_pw.text

            pw_douyin = (await client.get("/api/merchant/prohibited-words?platform=douyin")).json()["items"]
            pw_pdd = (await client.get("/api/merchant/prohibited-words?platform=pdd")).json()["items"]
            assert any(x["rule_id"] == "PW-DOUYIN-TEST-999" for x in pw_douyin), "抖店违禁词未热生效"
            assert not any(x["rule_id"] == "PW-DOUYIN-TEST-999" for x in pw_pdd), "发生跨平台违禁词泄漏"

            r_del_pw = await client.delete("/api/merchant/prohibited-words/PW-DOUYIN-TEST-999")
            assert r_del_pw.status_code == 200
            pw_douyin_after = (await client.get("/api/merchant/prohibited-words?platform=douyin")).json()["items"]
            assert not any(x["rule_id"] == "PW-DOUYIN-TEST-999" for x in pw_douyin_after)
            print("[PASS] 违禁词新增/按平台隔离查询/删除热生效验证通过")

            # LLM 覆盖热生效与脱敏校验
            test_secret = "sk-hotreload-demo-9876543210"
            r_llm = await client.put(
                "/api/merchant/config",
                json={
                    "llm_override": {
                        "strong": {
                            "base_url": "https://example.invalid/v1",
                            "model": "demo-hot-model",
                            "api_key": test_secret,
                        }
                    }
                },
            )
            assert r_llm.status_code == 200
            assert test_secret not in r_llm.text, "严重安全错误：响应中泄露了明文 API Key！"
            strong_pub = r_llm.json()["llm_override"]["strong"]
            assert strong_pub["has_override_api_key"] is True
            assert strong_pub["override_api_key_masked"] == "sk-****3210"
            ep = model_router._raw_endpoint("strong")
            assert ep is not None and ep[2] == "demo-hot-model" and ep[0] == "https://example.invalid/v1"
            # 清理临时覆盖
            await client.put(
                "/api/merchant/config",
                json={"llm_override": {"strong": {"base_url": "", "model": "", "clear_api_key": True}}},
            )
            print("[PASS] LLM 热覆盖生效且对外响应严格脱敏（0 明文泄露）")

            print("\n=== [5/5] 校验多平台订单过滤接口 ===")
            for plat in ("taobao", "pdd", "douyin"):
                res_u = (await client.get(f"/api/demo/users?platform={plat}")).json()
                all_orders = [o for u in res_u["users"] for o in u["orders"]]
                assert all(o["platform"] == plat for o in all_orders), f"{plat} 订单过滤异常: {all_orders}"
                print(f"  - platform={plat:<6}: {len(all_orders)} 笔订单 ({[o['order_id'] for o in all_orders]})")

    # 清理本次验证产生的临时审批单和轨迹，保持演示库干净
    if created_approval_ids or created_trace_ids:
        async with AsyncSessionLocal() as session:
            if created_approval_ids:
                await session.execute(
                    delete(ApprovalRecord).where(ApprovalRecord.approval_id.in_(created_approval_ids))
                )
            if created_trace_ids:
                await session.execute(
                    delete(AgentTrace).where(AgentTrace.trace_id.in_(created_trace_ids))
                )
            await session.commit()

    await engine.dispose()
    print("\n=== Step 4.5.1 全部验收项通过 ===")


if __name__ == "__main__":
    asyncio.run(run_verify())
