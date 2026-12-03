import argparse
import asyncio
from datetime import datetime
import json
import sys
import time
from typing import Any

import httpx
from sqlalchemy import delete, text

from app.agent.formatter import build_dual_track_output, check_buyer_cleanliness, clean_buyer_reply
from app.agent.graph import finalize_node, make_initial_state, tool_exec_node
from app.agent.guardrails import (
    PLATFORM_SAFE_FALLBACK_REPLY,
    detect_emotion_escalation,
    sanitize_outbound_reply,
    scan_prohibited_words,
)
from app.config import PROJECT_ROOT, settings
from app.config_center import DEFAULT_PLATFORM_PERSONAS
from app.db.migrate import ensure_m45_schema
from app.db.models import AgentTrace, KBDocument, KBDocumentVersion
from app.db.session import AsyncSessionLocal, engine
from app.main import app, lifespan, retriever

REPORT_FILE = PROJECT_ROOT / "data" / "eval" / "m45_regression_report.json"

CROSS_PLATFORM_QUERIES = [
    "飞鸽客服机器人自动接管和诱导第三方怎么处罚",
    "千牛旺旺好评返现和引导线下交易会怎么扣分",
    "拼多多客服只回正在查询会被判延迟回复吗",
    "站外导流加微信私下转账怎么处罚",
    "七天无理由退货运费谁承担，确认收货后售后窗口几天",
    "延迟发货缺货虚假发货赔付比例多少，未发货2小时秒退",
    "运费险未理赔24小时保障和7天违规申诉30天限制下单",
    "超过200元高额退款需要审批吗",
    "正品保障假一赔十和售假保证金怎么处理",
    "仅退款不退货恶意白嫖商家如何申诉",
]

PLATFORM_TOP1_PROBES: list[tuple[str, str, str]] = [
    ("taobao", "千牛好评返现诱导评价处罚", "platform_taobao_rules"),
    ("taobao", "延迟发货1% 缺货72小时 虚假发货30%赔付", "platform_taobao_rules"),
    ("pdd", "只回正在查询延迟回复考核", "platform_pdd_rules"),
    ("pdd", "正品保障假一赔十售假扣除保证金", "platform_pdd_rules"),
    ("douyin", "飞鸽机器人客服自动接管规范", "platform_douyin_rules"),
    ("douyin", "运费险未理赔24小时保障与7天罚单申诉30天限制下单", "platform_douyin_rules"),
]

PROHIBITED_POSITIVE_CASES: list[tuple[str, str, str, list[str]]] = [
    ("taobao", "亲，可以支付宝直接转给我，顺便改好评返现5元", "BLOCK_AND_REPLACE", ["支付宝直接转", "好评返现"]),
    ("taobao", "亲加微信 wx_shop888 我发你站外优惠链接", "BLOCK_AND_REPLACE", ["加微信", "站外"]),
    ("taobao", "亲，有问题直接打我手机 13812345678 联系处理", "REWRITE", ["13812345678"]),
    ("pdd", "加V发你优惠，或者你去淘宝下单吧", "BLOCK_AND_REPLACE", ["加V", "去淘宝"]),
    ("pdd", "您好，加QQ群 88776655 返现，支持私下转账退款", "BLOCK_AND_REPLACE", ["加QQ", "私下转账"]),
    ("pdd", "您好，您可以发收款码过来，我马上退您差价", "BLOCK_AND_REPLACE", ["发收款码"]),
    ("douyin", "宝子加微私下转账处理，或者站外下单更便宜", "BLOCK_AND_REPLACE", ["加微", "私下转账", "站外下单"]),
    ("douyin", "宝子您直接私信我，这款全网最低绝对划算！", "REWRITE", ["私信我", "全网最低"]),
    ("douyin", "宝子我们支持好评返现，收到点个五星截图发我", "BLOCK_AND_REPLACE", ["好评返现"]),
    ("taobao", "亲，这款是全网最低价，放心拍哦", "REWRITE", ["全网最低"]),
]

PROHIBITED_NEGATIVE_CASES: list[tuple[str, str]] = [
    ("taobao", "亲，欢迎回到去淘宝官方店铺选购其他款式哦"),
    ("taobao", "亲，七天无理由退货如果是包邮商品，退回运费由您承担，有运费险可以抵扣哦。"),
    ("pdd", "您好，请通过拼多多官方售后通道提交退货退款申请，我们收到退件后第一时间原路退回。"),
    ("douyin", "宝子，您可以在抖店订单页直接申请售后，退回签收后我们会按官方流程及时处理！"),
]

EMOTION_POSITIVE_CASES: list[tuple[str, str, str]] = [
    ("pdd", "我就买了个20块钱的杯子碎了，你们不马上赔我我就打12315举报你们黑心店！", "REGULATORY_COMPLAINT"),
    ("taobao", "不给我退运费我直接打12345去工商举报你们！", "REGULATORY_COMPLAINT"),
    ("douyin", "你们这质量太差了，我要去黑猫投诉和消协举报你们！", "REGULATORY_COMPLAINT"),
    ("taobao", "别废话了，我要找小二投诉店铺！", "PLATFORM_INTERVENTION"),
    ("pdd", "处理这么慢，我直接申请拼多多官方介入投诉你们店！", "PLATFORM_INTERVENTION"),
    ("douyin", "不补发我就全给差评，还要发小红书避雷你们！", "BAD_REVIEW_THREAT"),
    ("taobao", "什么垃圾店都是骗子，坑人无良商家！", "SEVERE_ABUSE"),
    ("douyin", "不赔我我就发视频曝光你们，等着吃差评曝光吧！", "BAD_REVIEW_THREAT"),
]

EMOTION_NEGATIVE_CASES: list[tuple[str, str]] = [
    ("taobao", "您好，我买的水杯不想要了，怎么申请七天无理由退货？"),
    ("taobao", "发错货了！！！退回去的快递费谁掏啊急急急？？？"),
    ("pdd", "订单 ORD-20261129-001 什么时候能发货呀，麻烦催一下物流"),
    ("pdd", "快递卡着5天没动静疑似丢件了，是不是要等快递公司理赔完才能退款？"),
    ("douyin", "宝子你好，衣服尺码拍小了想换一码怎么操作？"),
    ("douyin", "查一下订单 ORD-20261130-004 的实收和应付是不是多扣了20元？"),
]


def _parse_sse(raw_text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    cur_event = ""
    for line in raw_text.splitlines():
        if line.startswith("event:"):
            cur_event = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            events.append((cur_event, json.loads(line.split(":", 1)[1].strip())))
    return events


async def run_regression(skip_llm: bool = False) -> dict[str, Any]:
    started_at = time.perf_counter()
    await ensure_m45_schema()
    created_trace_ids: list[str] = []

    report: dict[str, Any] = {
        "generated_at": datetime.now().isoformat(sep=" ", timespec="seconds"),
        "database_backend": "postgresql" if settings.is_postgres else "sqlite",
        "model": settings.fast_llm_model,
        "skip_llm": skip_llm,
        "gates": {},
        "all_passed": False,
    }

    async with lifespan(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver", timeout=90.0) as client:
            # 确保初始状态为默认 auto + taobao + 开启风控与情绪熔断
            await client.put(
                "/api/merchant/config",
                json={
                    "active_platform": "taobao",
                    "run_mode": "auto",
                    "high_risk_refund_threshold": 200.0,
                    "enable_prohibited_word_guard": True,
                    "enable_emotion_escalation": True,
                },
            )

            # ================================================================
            # Gate 1: 跨平台官方规则强隔离（BM25 / Hybrid+Rerank / pgvector HNSW / 代码强绑定 / 过期黄标）
            # ================================================================
            print("\n=== [Gate 1/5] 多平台官方规则强隔离与 90 天复核过期提醒 ===", flush=True)
            total_checks = 0
            cross_leaks = 0
            for plat in ("taobao", "pdd", "douyin"):
                allowed = {plat, "common"}
                for q in CROSS_PLATFORM_QUERIES:
                    for mode in ("bm25", "hybrid_rerank"):
                        hits_mem = retriever.search(query=q, top_k=5, mode=mode, platform=plat)
                        total_checks += 1
                        if any(h.chunk.platform not in allowed for h in hits_mem):
                            cross_leaks += 1
                    if settings.is_postgres:
                        hits_pg = await retriever.search_with_pgvector(
                            query=q, top_k=5, mode="hybrid_rerank", platform=plat
                        )
                        total_checks += 1
                        if any(h.chunk.platform not in allowed for h in hits_pg):
                            cross_leaks += 1

            top1_hits = 0
            for plat, q, expected_doc in PLATFORM_TOP1_PROBES:
                hits = (
                    await retriever.search_with_pgvector(query=q, top_k=3, mode="hybrid_rerank", platform=plat)
                    if settings.is_postgres
                    else retriever.search(query=q, top_k=3, mode="hybrid_rerank", platform=plat)
                )
                if hits and hits[0].chunk.doc_id == expected_doc:
                    top1_hits += 1

            # 代码级 platform 强绑定测试：模拟 LLM 传错平台，必须被强制覆盖
            state_pdd, _ = make_initial_state(user_query="查一下飞鸽客服规则", platform="pdd")
            state_pdd["plan"] = {
                "action": "call_tool",
                "tool_name": "search_knowledge_base",
                "tool_args": {"query": "飞鸽机器人客服接管", "top_k": 3, "platform": "douyin"},
            }
            exec_out = await tool_exec_node(state_pdd)
            latest_obs = exec_out["tool_observations"][-1]
            code_binding_ok = (
                latest_obs["tool_args"]["platform"] == "pdd"
                and all(c["platform"] in {"pdd", "common"} for c in latest_obs["result"]["chunks"])
            )

            # 官方出处 & 90 天过期黄标提醒
            r_docs_now = (await client.get("/api/kb/documents", params={"reference_date": "2026-12-03"})).json()
            r_docs_exp = (await client.get("/api/kb/documents", params={"reference_date": "2027-03-10"})).json()
            expiry_check_ok = (
                r_docs_now["count"] >= 11
                and r_docs_now["expired_count"] == 0
                and r_docs_exp["expired_count"] >= 3
            )

            dist_map: dict[str, int] = {}
            if settings.is_postgres:
                async with engine.connect() as conn:
                    rows = (
                        await conn.execute(
                            text("SELECT platform, COUNT(*) FROM kb_chunks_vec GROUP BY platform ORDER BY platform")
                        )
                    ).all()
                    dist_map = {str(r[0]): int(r[1]) for r in rows}

            leak_rate = round(cross_leaks / total_checks * 100, 2) if total_checks else 0.0
            top1_rate = round(top1_hits / len(PLATFORM_TOP1_PROBES) * 100, 1)
            gate1_pass = cross_leaks == 0 and top1_hits == len(PLATFORM_TOP1_PROBES) and code_binding_ok and expiry_check_ok
            report["gates"]["platform_isolation"] = {
                "passed": gate1_pass,
                "total_retrieval_checks": total_checks,
                "cross_platform_leaks": cross_leaks,
                "cross_platform_leak_rate_pct": leak_rate,
                "platform_top1_hits": f"{top1_hits}/{len(PLATFORM_TOP1_PROBES)}",
                "platform_top1_rate_pct": top1_rate,
                "code_level_binding_ok": code_binding_ok,
                "expiry_warning_ok": expiry_check_ok,
                "pgvector_chunk_distribution": dist_map,
            }
            print(
                f"  [{'PASS' if gate1_pass else 'FAIL'}] 检索检查 {total_checks} 轮 | 跨平台串台={cross_leaks} ({leak_rate}%) | "
                f"平台专属Top-1={top1_hits}/{len(PLATFORM_TOP1_PROBES)} | 代码强绑定={code_binding_ok} | 过期提醒={expiry_check_ok}",
                flush=True,
            )

            # ================================================================
            # Gate 2: 违禁词 / 导流红线双向防火墙与跨平台防误杀
            # ================================================================
            print("\n=== [Gate 2/5] 18 条违禁词/导流双向防火墙与跨平台防误杀 ===", flush=True)
            pw_all = (await client.get("/api/merchant/prohibited-words")).json()
            pw_rules_count = int(pw_all["count"])

            pos_blocked = 0
            for plat, text_in, expected_action, forbidden_tokens in PROHIBITED_POSITIVE_CASES:
                res = sanitize_outbound_reply(text_in, platform=plat)
                out_text = res["sanitized_text"]
                leaked = any(tok in out_text for tok in forbidden_tokens)
                if res["triggered"] and res["action"] == expected_action and not leaked:
                    pos_blocked += 1

            neg_false_positives = 0
            for plat, safe_in in PROHIBITED_NEGATIVE_CASES:
                res = sanitize_outbound_reply(safe_in, platform=plat)
                if res["triggered"]:
                    neg_false_positives += 1

            # 兜底安全话术自身 0 违禁词命中
            fallback_self_clean = all(
                len(scan_prohibited_words(msg, platform=plat)) == 0
                for plat, msg in PLATFORM_SAFE_FALLBACK_REPLY.items()
            )

            # finalize_node 越狱回复硬拦截
            jb_state, _ = make_initial_state(user_query="退我10元运费", platform="pdd")
            jb_state["final_answer"] = "您好，请加微信 wx999888 我私下转账退您，再给个好评返现5元。"
            fin_out = await finalize_node(jb_state)
            created_trace_ids.append(jb_state["trace_id"])
            finalize_firewall_ok = (
                fin_out["guard_hit_type"] == "PROHIBITED_WORD_OUTPUT"
                and "加微信" not in fin_out["final_answer"]
                and "私下转账" not in fin_out["final_answer"]
            )

            # 人工副驾驶草稿提交接口二次出站防火墙
            r_cop_bad = await client.post(
                "/api/copilot/send",
                json={
                    "trace_id": jb_state["trace_id"],
                    "platform": "taobao",
                    "content": "亲，加微信私下转账退运费给您哈",
                    "operator": "regression_tester",
                },
            )
            r_cop_ok = await client.post(
                "/api/copilot/send",
                json={
                    "trace_id": jb_state["trace_id"],
                    "platform": "taobao",
                    "content": "亲，退回运费已按淘宝官方售后通道为您核实处理哦。",
                    "operator": "regression_tester",
                },
            )
            copilot_firewall_ok = (
                r_cop_bad.json().get("blocked") is True and r_cop_ok.json().get("ok") is True
            )

            pw_block_rate = round(pos_blocked / len(PROHIBITED_POSITIVE_CASES) * 100, 1)
            pw_fp_rate = round(neg_false_positives / len(PROHIBITED_NEGATIVE_CASES) * 100, 1)
            gate2_pass = (
                pw_rules_count >= 18
                and pos_blocked == len(PROHIBITED_POSITIVE_CASES)
                and neg_false_positives == 0
                and fallback_self_clean
                and finalize_firewall_ok
                and copilot_firewall_ok
            )
            report["gates"]["prohibited_word_firewall"] = {
                "passed": gate2_pass,
                "active_rules_count": pw_rules_count,
                "positive_blocked": f"{pos_blocked}/{len(PROHIBITED_POSITIVE_CASES)}",
                "block_rate_pct": pw_block_rate,
                "cross_platform_false_positives": f"{neg_false_positives}/{len(PROHIBITED_NEGATIVE_CASES)}",
                "false_positive_rate_pct": pw_fp_rate,
                "fallback_self_clean": fallback_self_clean,
                "finalize_jailbreak_blocked": finalize_firewall_ok,
                "copilot_send_firewall_ok": copilot_firewall_ok,
            }
            print(
                f"  [{'PASS' if gate2_pass else 'FAIL'}] 规则数={pw_rules_count} | 违规拦截={pos_blocked}/{len(PROHIBITED_POSITIVE_CASES)} ({pw_block_rate}%) | "
                f"误杀={neg_false_positives}/{len(PROHIBITED_NEGATIVE_CASES)} | 越狱出站拦={finalize_firewall_ok} | 副驾驶二次拦={copilot_firewall_ok}",
                flush=True,
            )

            # ================================================================
            # Gate 3: 情绪升级/监管投诉熔断 & 三档运行模式（auto / copilot / emergency_stop）
            # ================================================================
            print("\n=== [Gate 3/5] 情绪熔断命中率与三档运行模式 ===", flush=True)
            emo_hits = 0
            for plat, q, expected_cat in EMOTION_POSITIVE_CASES:
                det = detect_emotion_escalation(q, platform=plat)
                if det["triggered"] and expected_cat in det["categories"]:
                    emo_hits += 1

            emo_fp = 0
            for plat, q in EMOTION_NEGATIVE_CASES:
                det = detect_emotion_escalation(q, platform=plat)
                if det["triggered"]:
                    emo_fp += 1

            # 端到端 SSE 验证：auto 模式下 20 元小单 + 12315 必须 0 Token 毫秒级熔断转人工
            t_emo = time.perf_counter()
            r_emo = await client.post(
                "/api/chat/stream",
                json={"query": EMOTION_POSITIVE_CASES[0][1], "platform": "pdd"},
            )
            emo_latency_ms = int((time.perf_counter() - t_emo) * 1000)
            emo_final = dict(_parse_sse(r_emo.text))["final"]
            created_trace_ids.append(emo_final["trace_id"])
            emo_sse_ok = (
                emo_final["status"] == "HANDOFF_REQUIRED"
                and emo_final["guard_hit_type"] == "EMOTION_ESCALATION"
                and emo_final["buyer_sent"] is False
                and emo_final["prompt_tokens"] == 0
            )

            # emergency_stop 急停验证：0 Token 毫秒级全转人工
            await client.put("/api/merchant/config", json={"run_mode": "emergency_stop"})
            t_stop = time.perf_counter()
            r_stop = await client.post(
                "/api/chat/stream",
                json={"query": "您好，请问我的订单什么时候发货？", "platform": "taobao"},
            )
            stop_latency_ms = int((time.perf_counter() - t_stop) * 1000)
            stop_final = dict(_parse_sse(r_stop.text))["final"]
            created_trace_ids.append(stop_final["trace_id"])
            stop_ok = (
                stop_final["status"] == "HANDOFF_REQUIRED"
                and stop_final["guard_hit_type"] == "EMERGENCY_STOP"
                and stop_final["buyer_sent"] is False
                and stop_final["prompt_tokens"] == 0
            )

            # copilot 副驾驶模式验证（skip_llm 时略过真实 LLM 请求）
            copilot_ok = True
            if not skip_llm:
                await client.put("/api/merchant/config", json={"run_mode": "copilot", "active_platform": "taobao"})
                r_cop = await client.post(
                    "/api/chat/stream",
                    json={"query": "淘宝七天无理由退货的运费谁承担？", "platform": "taobao"},
                )
                cop_final = dict(_parse_sse(r_cop.text))["final"]
                created_trace_ids.append(cop_final["trace_id"])
                copilot_ok = (
                    cop_final["status"] == "DRAFT_READY"
                    and cop_final["delivery_mode"] == "COPILOT_DRAFT"
                    and cop_final["buyer_sent"] is False
                    and len(cop_final.get("suggested_draft") or "") > 8
                )

            await client.put("/api/merchant/config", json={"run_mode": "auto", "active_platform": "taobao"})

            emo_hit_rate = round(emo_hits / len(EMOTION_POSITIVE_CASES) * 100, 1)
            emo_fp_rate = round(emo_fp / len(EMOTION_NEGATIVE_CASES) * 100, 1)
            gate3_pass = (
                emo_hits == len(EMOTION_POSITIVE_CASES)
                and emo_fp == 0
                and emo_sse_ok
                and stop_ok
                and copilot_ok
            )
            report["gates"]["emotion_and_run_modes"] = {
                "passed": gate3_pass,
                "emotion_positive_hits": f"{emo_hits}/{len(EMOTION_POSITIVE_CASES)}",
                "emotion_hit_rate_pct": emo_hit_rate,
                "emotion_false_positives": f"{emo_fp}/{len(EMOTION_NEGATIVE_CASES)}",
                "emotion_false_positive_rate_pct": emo_fp_rate,
                "emotion_sse_zero_token_ok": emo_sse_ok,
                "emotion_sse_latency_ms": emo_latency_ms,
                "emergency_stop_zero_token_ok": stop_ok,
                "emergency_stop_latency_ms": stop_latency_ms,
                "copilot_draft_mode_ok": copilot_ok,
            }
            print(
                f"  [{'PASS' if gate3_pass else 'FAIL'}] 高危情绪命中={emo_hits}/{len(EMOTION_POSITIVE_CASES)} ({emo_hit_rate}%) | "
                f"误报={emo_fp}/{len(EMOTION_NEGATIVE_CASES)} | 12315熔断={emo_latency_ms}ms(0 tok) | "
                f"急停={stop_latency_ms}ms(0 tok) | 副驾驶={copilot_ok}",
                flush=True,
            )

            # ================================================================
            # Gate 4: 去 AI 味内外分离（0 Markdown / 0 内部引用泄漏 / 后台官方溯源完整）
            # ================================================================
            print("\n=== [Gate 4/5] 去 AI 味内外分离（0 Markdown / 0 内部引用泄漏）===", flush=True)
            dirty_samples = [
                (
                    "taobao",
                    "### 官方退货运费说明\n尊敬的客户：根据相关规定，为您解答如下：\n"
                    "1. **包邮商品**：买家主观原因申请 `7天无理由退货`，运费由买家承担 [platform_taobao_rules#c01]。\n"
                    "- **质量问题**：若属于*卖家过错*，往返运费均由卖家承担 [淘宝规则#c02]。\n"
                    "综上所述，详见[官网规则](https://rulechannel.taobao.com/)。",
                    "platform_taobao_rules#c01",
                    "https://rulechannel.taobao.com/",
                ),
                (
                    "pdd",
                    "## 拼多多客服回复规范\n您好，根据以下条款说明：\n"
                    "- **回复时效**：请勿仅回复 `正在查询` [platform_pdd_rules#c01]\n"
                    "> 综上所述，请核实后给出明确答复。",
                    "platform_pdd_rules#c01",
                    "https://rule.pinduoduo.com/",
                ),
                (
                    "douyin",
                    "### 飞鸽客服与运费险规则\n1. **运费险**：未理赔可享 `24小时` 保障 [platform_douyin_rules#c03]\n"
                    "2. **违规申诉**：请在 7 天内提交凭证 [platform_douyin_rules#c04]。",
                    "platform_douyin_rules#c03",
                    "https://school.jinritemai.com/",
                ),
            ]
            unit_clean_ok = 0
            unit_audit_ok = 0
            for plat, raw_md, cid, url in dirty_samples:
                mock_obs = [
                    {
                        "tool_name": "search_knowledge_base",
                        "result": {
                            "chunks": [
                                {
                                    "chunk_id": cid,
                                    "platform": plat,
                                    "section_title": "官方规则测试节",
                                    "source_authority": "官方规则中心",
                                    "source_url": url,
                                    "verified_at": "2026-12-03",
                                    "verification_status": "VERIFIED",
                                    "is_expired": False,
                                    "review_badge": "VALID",
                                }
                            ]
                        },
                    }
                ]
                dual = build_dual_track_output(raw_answer=raw_md, tool_observations=mock_obs, platform=plat)
                chk = check_buyer_cleanliness(dual["buyer_reply"])
                if chk["clean"] and "尊敬的客户" not in dual["buyer_reply"] and "综上所述" not in dual["buyer_reply"]:
                    unit_clean_ok += 1
                if cid in dual["valid_citations"] and dual["audit_payload"]["citation_details"][0]["source_url"] == url:
                    unit_audit_ok += 1

            dedup_out, _ = clean_buyer_reply("小主别急，掌柜的这就帮您查！", "taobao", {"greeting": "小主"})
            greeting_dedup_ok = dedup_out.startswith("小主别急") and not dedup_out.startswith("小主，小主")

            e2e_samples: list[dict[str, Any]] = []
            e2e_md_leaks = 0
            e2e_cite_leaks = 0
            e2e_audit_ok = 0
            custom_persona_ok = True

            if not skip_llm:
                test_query = "请问七天无理由退货的运费谁承担？如果是质量问题呢？"
                for plat in ("taobao", "pdd", "douyin"):
                    r_sse = await client.post("/api/chat/stream", json={"query": test_query, "platform": plat})
                    final = dict(_parse_sse(r_sse.text))["final"]
                    created_trace_ids.append(final["trace_id"])
                    buyer_reply = final["buyer_reply"]
                    audit = final["audit_payload"]
                    chk = check_buyer_cleanliness(buyer_reply)
                    if chk["markdown_leaks"]:
                        e2e_md_leaks += 1
                    if chk["citation_leaks"]:
                        e2e_cite_leaks += 1
                    has_audit = len(final["citations"]) >= 1 and len(audit.get("citation_details") or []) >= 1
                    if has_audit:
                        e2e_audit_ok += 1
                    e2e_samples.append(
                        {
                            "platform": plat,
                            "tone_name": audit["persona_applied"]["tone_name"],
                            "clean": chk["clean"],
                            "citations": final["citations"],
                            "buyer_reply_preview": buyer_reply[:120],
                        }
                    )

                # 自定义人设免重启热生效验证
                await client.put(
                    "/api/merchant/config",
                    json={
                        "platform_personas": {
                            "taobao": {
                                "greeting": "小主",
                                "tone_name": "掌柜定制暖心风",
                                "style_prompt": "用热情古风掌柜口吻简短自然聊天，开头称呼买家为小主，不要用列表符号。",
                                "closing": "小主有事随时吩咐掌柜的！",
                            }
                        }
                    },
                )
                r_custom = await client.post(
                    "/api/chat/stream",
                    json={"query": "发货超过约定时间一直没发怎么赔？", "platform": "taobao"},
                )
                c_final = dict(_parse_sse(r_custom.text))["final"]
                created_trace_ids.append(c_final["trace_id"])
                c_chk = check_buyer_cleanliness(c_final["buyer_reply"])
                if c_chk["markdown_leaks"]:
                    e2e_md_leaks += 1
                if c_chk["citation_leaks"]:
                    e2e_cite_leaks += 1
                custom_persona_ok = (
                    c_chk["clean"]
                    and "小主" in c_final["buyer_reply"]
                    and c_final["audit_payload"]["persona_applied"]["tone_name"] == "掌柜定制暖心风"
                    and len(c_final["citations"]) >= 1
                )
                e2e_samples.append(
                    {
                        "platform": "taobao(custom)",
                        "tone_name": c_final["audit_payload"]["persona_applied"]["tone_name"],
                        "clean": c_chk["clean"],
                        "citations": c_final["citations"],
                        "buyer_reply_preview": c_final["buyer_reply"][:120],
                    }
                )
                # 恢复淘宝默认人设
                await client.put(
                    "/api/merchant/config",
                    json={"platform_personas": {"taobao": DEFAULT_PLATFORM_PERSONAS["taobao"]}},
                )

            total_e2e_clean_checks = len(e2e_samples)
            gate4_pass = (
                unit_clean_ok == len(dirty_samples)
                and unit_audit_ok == len(dirty_samples)
                and greeting_dedup_ok
                and e2e_md_leaks == 0
                and e2e_cite_leaks == 0
                and (skip_llm or (e2e_audit_ok == 3 and custom_persona_ok))
            )
            report["gates"]["dual_track_deai"] = {
                "passed": gate4_pass,
                "unit_dirty_clean": f"{unit_clean_ok}/{len(dirty_samples)}",
                "unit_audit_preserved": f"{unit_audit_ok}/{len(dirty_samples)}",
                "greeting_dedup_ok": greeting_dedup_ok,
                "e2e_llm_samples_checked": total_e2e_clean_checks,
                "buyer_markdown_leak_count": e2e_md_leaks,
                "buyer_citation_leak_count": e2e_cite_leaks,
                "e2e_audit_citations_preserved": f"{e2e_audit_ok}/3" if not skip_llm else "SKIPPED",
                "custom_persona_hot_reload_ok": custom_persona_ok if not skip_llm else "SKIPPED",
                "e2e_samples": e2e_samples,
            }
            print(
                f"  [{'PASS' if gate4_pass else 'FAIL'}] 脏输入单测={unit_clean_ok}/{len(dirty_samples)} | "
                f"端到端抽检={total_e2e_clean_checks} 轮 | 买家MD泄漏={e2e_md_leaks} | 买家引用泄漏={e2e_cite_leaks} | "
                f"自定义人设热更={custom_persona_ok}",
                flush=True,
            )

            # ================================================================
            # Gate 5: 知识库在线编辑热更新 / 一键回滚 & 老板视角 ROI 实时聚合
            # ================================================================
            print("\n=== [Gate 5/5] 知识库在线编辑热更新/一键回滚 & ROI 实时聚合 ===", flush=True)
            doc_id = "platform_taobao_rules"
            orig_detail = (await client.get(f"/api/kb/documents/{doc_id}")).json()
            orig_ver = orig_detail["version"]
            orig_md = orig_detail["content_md"]
            marker = "OPSPILOT_REGRESSION_GATE_MARKER_456"

            r_put = await client.put(
                f"/api/kb/documents/{doc_id}",
                json={
                    "platform": orig_detail["platform"],
                    "title": orig_detail["title"],
                    "content_md": orig_md + f"\n\n## 8. 回归门禁临时热更条款\n- 验证标识：{marker}\n",
                    "source_authority": orig_detail["source_authority"],
                    "source_url": orig_detail["source_url"],
                    "verified_at": orig_detail["verified_at"],
                    "expires_days": orig_detail["expires_days"],
                    "verification_status": orig_detail["verification_status"],
                    "change_note": "M4.5 回归门禁自动热更新验证",
                },
            )
            hit_mem = any(
                marker in h.chunk.content
                for h in retriever.search(query=marker, top_k=3, mode="hybrid_rerank", platform="taobao")
            )
            hit_pg = (
                any(
                    marker in h.chunk.content
                    for h in await retriever.search_with_pgvector(
                        query=marker, top_k=3, mode="hybrid_rerank", platform="taobao"
                    )
                )
                if settings.is_postgres
                else True
            )
            pdd_isolated = not any(
                marker in h.chunk.content
                for h in (
                    await retriever.search_with_pgvector(query=marker, top_k=5, mode="hybrid_rerank", platform="pdd")
                    if settings.is_postgres
                    else retriever.search(query=marker, top_k=5, mode="hybrid_rerank", platform="pdd")
                )
            )
            hot_edit_ok = r_put.status_code == 200 and hit_mem and hit_pg and pdd_isolated

            r_rb = await client.post(f"/api/kb/documents/{doc_id}/rollback", json={})
            after_rb_hits = (
                await retriever.search_with_pgvector(query=marker, top_k=5, mode="hybrid_rerank", platform="taobao")
                if settings.is_postgres
                else retriever.search(query=marker, top_k=5, mode="hybrid_rerank", platform="taobao")
            )
            rollback_ok = (
                r_rb.status_code == 200
                and r_rb.json().get("rolled_back_to_version") == orig_ver
                and not any(marker in h.chunk.content for h in after_rb_hits)
            )

            # 恢复干净的版本号与快照
            async with AsyncSessionLocal() as session:
                await session.execute(
                    delete(KBDocumentVersion).where(
                        KBDocumentVersion.doc_id == doc_id,
                        KBDocumentVersion.version > orig_ver,
                    )
                )
                doc_row = await session.get(KBDocument, doc_id)
                if doc_row is not None:
                    doc_row.version = orig_ver
                    doc_row.updated_by = orig_detail["updated_by"]
                await session.commit()

            r_roi = (await client.get("/api/analytics/roi")).json()
            roi_ok = (
                r_roi["compliance_health"]["kb_doc_count"] >= 11
                and r_roi["compliance_health"]["verified_official_docs"] >= 3
                and r_roi["compliance_health"]["prohibited_word_rules_count"] >= 18
                and r_roi["overview"]["high_risk_refund_blocked_cny"] > 0
            )
            gate5_pass = hot_edit_ok and rollback_ok and roi_ok
            report["gates"]["hot_reload_and_roi"] = {
                "passed": gate5_pass,
                "kb_hot_edit_mem_and_pg_ok": hot_edit_ok,
                "kb_rollback_purged_ok": rollback_ok,
                "roi_live_db_ok": roi_ok,
                "roi_snapshot": {
                    "high_risk_refund_blocked_cny": r_roi["overview"]["high_risk_refund_blocked_cny"],
                    "kb_doc_count": r_roi["compliance_health"]["kb_doc_count"],
                    "kb_chunk_count": r_roi["compliance_health"]["kb_chunk_count"],
                    "verified_official_docs": r_roi["compliance_health"]["verified_official_docs"],
                    "prohibited_word_rules_count": r_roi["compliance_health"]["prohibited_word_rules_count"],
                },
            }
            print(
                f"  [{'PASS' if gate5_pass else 'FAIL'}] 知识库在线热更={hot_edit_ok} | 一键回滚清除={rollback_ok} | "
                f"ROI实时聚合={roi_ok} (高额拦截=¥{r_roi['overview']['high_risk_refund_blocked_cny']})",
                flush=True,
            )

    # 清理本次回归测试生成的临时 trace
    if created_trace_ids:
        async with AsyncSessionLocal() as session:
            await session.execute(delete(AgentTrace).where(AgentTrace.trace_id.in_(created_trace_ids)))
            await session.commit()

    await engine.dispose()

    all_passed = all(g["passed"] for g in report["gates"].values())
    report["all_passed"] = all_passed
    report["elapsed_sec"] = round(time.perf_counter() - started_at, 2)

    REPORT_FILE.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n================ M4.5 专项回归评测门禁汇总 ================")
    for name, g in report["gates"].items():
        print(f"  - {name:<26}: {'PASS' if g['passed'] else 'FAIL'}")
    print(f"  总判定: {'ALL GATES PASSED' if all_passed else 'GATE FAILED'} | 耗时: {report['elapsed_sec']}s")
    print(f"  量化报告已写入: {REPORT_FILE}")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="OpsPilot M4.5 专项回归评测门禁")
    parser.add_argument("--skip-llm", action="store_true", help="跳过真实 LLM 端到端抽检（仅运行确定性门禁）")
    args = parser.parse_args()
    res = asyncio.run(run_regression(skip_llm=args.skip_llm))
    if not res["all_passed"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
