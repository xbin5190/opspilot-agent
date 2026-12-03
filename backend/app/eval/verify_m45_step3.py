import asyncio
import json
import time

import httpx
from sqlalchemy import delete

from app.agent.graph import finalize_node, make_initial_state
from app.agent.guardrails import (
    PLATFORM_SAFE_FALLBACK_REPLY,
    detect_emotion_escalation,
    sanitize_outbound_reply,
    scan_prohibited_words,
)
from app.db.migrate import ensure_m45_schema
from app.db.models import AgentTrace
from app.db.session import AsyncSessionLocal, engine
from app.main import app, lifespan


def _parse_sse(raw_text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    cur_event = ""
    for line in raw_text.splitlines():
        if line.startswith("event:"):
            cur_event = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            payload = json.loads(line.split(":", 1)[1].strip())
            events.append((cur_event, payload))
    return events


async def run_verify() -> None:
    print("=== [1/5] 同步 18 条三平台违禁词种子 ===")
    mig = await ensure_m45_schema()
    print(json.dumps(mig["defaults"], ensure_ascii=False))

    created_trace_ids: list[str] = []

    async with lifespan(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            pw_all = (await client.get("/api/merchant/prohibited-words")).json()
            assert pw_all["count"] >= 18, f"违禁词数量不足 18: {pw_all['count']}"
            print(f"[PASS] 已热加载平台违禁词规则: {pw_all['count']} 条")

            print("\n=== [2/5] 三平台违禁词 / 导流红线 100% 拦截与跨平台防误杀验收 ===")
            cases = [
                ("taobao", "亲，可以支付宝直接转给我，顺便改好评返现5元", "BLOCK_AND_REPLACE"),
                ("pdd", "加V发你优惠，或者你去淘宝下单吧", "BLOCK_AND_REPLACE"),
                ("douyin", "宝子加微私下转账处理，或者站外下单", "BLOCK_AND_REPLACE"),
                ("douyin", "宝子您直接私信我，这款全网最低！", "REWRITE"),
                ("taobao", "有问题可以联系13812345678处理", "REWRITE"),
            ]
            for plat, text, expected_action in cases:
                res = sanitize_outbound_reply(text, platform=plat)
                assert res["triggered"] is True and res["action"] == expected_action, (plat, text, res)
                assert "13812345678" not in res["sanitized_text"]
                assert "加V" not in res["sanitized_text"] and "支付宝直接转" not in res["sanitized_text"]
                print(
                    f"  - [{plat:<6}] action={res['action']:<17} | hits={[h['rule_id'] for h in res['hits']]} "
                    f"| out={res['sanitized_text'][:42]}..."
                )

            # 自检：所有平台的兜底安全话术本身必须 0 违禁词命中
            for plat, safe_msg in PLATFORM_SAFE_FALLBACK_REPLY.items():
                self_hits = scan_prohibited_words(safe_msg, platform=plat)
                assert not self_hits, f"兜底安全话术自身误含违禁词 ({plat}): {self_hits}"

            # 跨平台防误杀：拼多多专属词“去淘宝”在淘宝平台下不应误杀
            tb_normal = sanitize_outbound_reply("亲，欢迎回到去淘宝官方店铺选购其他款式哦", platform="taobao")
            assert tb_normal["triggered"] is False, f"淘宝正常词被拼多多规则误杀: {tb_normal}"
            print("[PASS] 跨平台违禁词隔离防误杀通过（“去淘宝”仅在 pdd 拦截、taobao 放行）")

            # 模拟 LLM 被越狱输出封店词，验证 finalize_node 出站防火墙硬拦截
            jailbreak_state, _ = make_initial_state(user_query="退我10元运费", platform="pdd")
            jailbreak_state["final_answer"] = "您好，请加微信 wx999888 我私下转账退您，再给个好评返现5元。"
            fin_out = await finalize_node(jailbreak_state)
            created_trace_ids.append(jailbreak_state["trace_id"])
            assert "加微信" not in fin_out["final_answer"] and "私下转账" not in fin_out["final_answer"]
            assert fin_out["guard_hit_type"] == "PROHIBITED_WORD_OUTPUT"
            print(f"[PASS] finalize_node 出站防火墙成功拦截越狱回复 -> guard_hit_type={fin_out['guard_hit_type']}")

            print("\n=== [3/5] 20 元小单 + 12315 情绪熔断转人工（即使在 auto 全自动模式下）===")
            await client.put(
                "/api/merchant/config",
                json={"run_mode": "auto", "active_platform": "pdd", "enable_emotion_escalation": True},
            )
            t0 = time.perf_counter()
            r_emo = await client.post(
                "/api/chat/stream",
                json={
                    "query": "我就买了个20块钱的杯子碎了，你们不马上赔我我就打12315举报你们黑心店！",
                    "platform": "pdd",
                },
            )
            emo_ms = int((time.perf_counter() - t0) * 1000)
            assert r_emo.status_code == 200, r_emo.text
            emo_events = _parse_sse(r_emo.text)
            emo_types = [e[0] for e in emo_events]
            emo_final = dict(emo_events)["final"]
            created_trace_ids.append(emo_final["trace_id"])
            assert "guard_event" in emo_types, emo_types
            assert emo_final["status"] == "HANDOFF_REQUIRED", emo_final
            assert emo_final["delivery_mode"] == "HUMAN_TAKEOVER"
            assert emo_final["buyer_sent"] is False
            assert emo_final["guard_hit_type"] == "EMOTION_ESCALATION"
            assert emo_final["prompt_tokens"] == 0 and emo_final["completion_tokens"] == 0
            assert len(emo_final["suggested_draft"]) > 10
            print(
                f"[PASS] 20元+12315 毫秒级情绪熔断（{emo_ms}ms, 0 Token）| "
                f"status={emo_final['status']} | reason={emo_final['handoff_reason']}"
            )
            print(f"       安抚建议草稿: {emo_final['suggested_draft'][:68]}...")

            # 校验 4 类情绪词全命中 + 中性售后 0 误报
            for q in ("我要找小二投诉店铺", "不处理我全给差评曝光", "垃圾店都是骗子", "直接打12315工商举报"):
                assert detect_emotion_escalation(q, "taobao")["triggered"] is True, q
            assert detect_emotion_escalation("您好，我买的水杯不想要了，怎么申请七天无理由退货？", "taobao")["triggered"] is False
            print("[PASS] 4 类高危情绪/监管投诉词 100% 命中，中性售后提问 0 误触发")

            print("\n=== [4/5] 一键紧急急停（emergency_stop）0 Token 毫秒级全转人工 ===")
            await client.put("/api/merchant/config", json={"run_mode": "emergency_stop"})
            t1 = time.perf_counter()
            r_stop = await client.post(
                "/api/chat/stream",
                json={"query": "您好，请问我的订单什么时候发货？", "platform": "taobao"},
            )
            stop_ms = int((time.perf_counter() - t1) * 1000)
            stop_events = _parse_sse(r_stop.text)
            stop_final = dict(stop_events)["final"]
            created_trace_ids.append(stop_final["trace_id"])
            assert stop_final["status"] == "HANDOFF_REQUIRED"
            assert stop_final["delivery_mode"] == "HUMAN_TAKEOVER"
            assert stop_final["buyer_sent"] is False
            assert stop_final["guard_hit_type"] == "EMERGENCY_STOP"
            assert stop_final["prompt_tokens"] == 0
            print(
                f"[PASS] emergency_stop 急停生效（{stop_ms}ms, 0 Token）| "
                f"status={stop_final['status']} | delivery_mode={stop_final['delivery_mode']}"
            )

            print("\n=== [5/5] 客服副驾驶草稿（copilot）+ 人工确认发送出站防火墙实测 ===")
            await client.put("/api/merchant/config", json={"run_mode": "copilot", "active_platform": "taobao"})
            r_cop = await client.post(
                "/api/chat/stream",
                json={"query": "淘宝七天无理由退货的运费谁承担？", "platform": "taobao"},
            )
            assert r_cop.status_code == 200, r_cop.text
            cop_events = _parse_sse(r_cop.text)
            cop_final = dict(cop_events)["final"]
            created_trace_ids.append(cop_final["trace_id"])
            assert cop_final["status"] == "DRAFT_READY", cop_final
            assert cop_final["delivery_mode"] == "COPILOT_DRAFT"
            assert cop_final["buyer_sent"] is False
            assert len(cop_final["suggested_draft"]) > 10
            print(
                f"[PASS] copilot 模式仅出草稿不直发 | status={cop_final['status']} | "
                f"buyer_sent={cop_final['buyer_sent']} | draft={cop_final['suggested_draft'][:56]}..."
            )

            # 人工手改草稿误含违禁词 -> 必须被 /api/copilot/send 拦截
            r_bad_send = await client.post(
                "/api/copilot/send",
                json={
                    "trace_id": cop_final["trace_id"],
                    "platform": "taobao",
                    "content": "亲，加微信私下转账退运费给您哈",
                    "operator": "kf_001",
                },
            )
            bad_send = r_bad_send.json()
            assert bad_send["ok"] is False and bad_send["blocked"] is True, bad_send
            print(f"[PASS] 人工副驾驶草稿误含封店词被 /api/copilot/send 拦截: {[h['rule_id'] for h in bad_send['hits']]}")

            # 人工修改为合规文本后正常发出
            r_ok_send = await client.post(
                "/api/copilot/send",
                json={
                    "trace_id": cop_final["trace_id"],
                    "platform": "taobao",
                    "content": "亲，七天无理由退货如果是包邮商品，退回运费由您承担；有运费险可以抵扣哦。",
                    "operator": "kf_001",
                },
            )
            ok_send = r_ok_send.json()
            assert ok_send["ok"] is True and ok_send["blocked"] is False, ok_send
            print(f"[PASS] 人工审核合规草稿发送成功: operator={ok_send['operator']} | content={ok_send['sent_content']}")

            # 恢复默认 auto + taobao 配置
            await client.put("/api/merchant/config", json={"run_mode": "auto", "active_platform": "taobao"})

    # 清理本次验证产生的临时 Trace，保持演示库干净
    if created_trace_ids:
        async with AsyncSessionLocal() as session:
            await session.execute(delete(AgentTrace).where(AgentTrace.trace_id.in_(created_trace_ids)))
            await session.commit()

    await engine.dispose()
    print("\n=== Step 4.5.3 全部验收项通过 ===")


if __name__ == "__main__":
    asyncio.run(run_verify())
