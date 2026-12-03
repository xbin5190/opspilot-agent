import asyncio
import json
import sys

import httpx
from sqlalchemy import delete

from app.agent.formatter import build_dual_track_output, check_buyer_cleanliness
from app.config_center import DEFAULT_PLATFORM_PERSONAS
from app.db.models import AgentTrace
from app.db.session import AsyncSessionLocal, engine
from app.main import app, lifespan


def _parse_sse(raw_text: str) -> dict[str, dict]:
    out: dict[str, dict] = {}
    cur_event = ""
    for line in raw_text.splitlines():
        if line.startswith("event:"):
            cur_event = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            out[cur_event] = json.loads(line.split(":", 1)[1].strip())
    return out


async def run_verify() -> None:
    print("=== [1/3] 后置硬清洗器极端公文/Markdown 轰炸单测 ===")
    dirty_raw = (
        "### 关于退货运费的官方说明\n"
        "尊敬的客户：根据相关规定，为您解答如下：\n"
        "1. **包邮商品**：买家主观原因申请 `7天无理由退货`，退货运费由买家承担 [platform_taobao_rules#c01]。\n"
        "- **质量问题**：若属于*卖家过错*，往返运费均由卖家承担 [淘宝规则#c02]。\n"
        "综上所述，请查看[官网规则](https://rulechannel.taobao.com/)。"
    )
    mock_obs = [
        {
            "tool_name": "search_knowledge_base",
            "result": {
                "chunks": [
                    {
                        "chunk_id": "platform_taobao_rules#c01",
                        "platform": "taobao",
                        "section_title": "1. 淘宝七天无理由退货、运费承担与法定不适用类目（已核验）",
                        "source_authority": "淘宝官方规则中心",
                        "source_url": "https://rulechannel.taobao.com/",
                        "verified_at": "2026-12-03",
                        "verification_status": "VERIFIED",
                        "is_expired": False,
                        "review_badge": "VALID",
                    }
                ]
            },
        }
    ]
    dual = build_dual_track_output(
        raw_answer=dirty_raw,
        tool_observations=mock_obs,
        platform="taobao",
    )
    clean_chk = check_buyer_cleanliness(dual["buyer_reply"])
    assert clean_chk["clean"] is True, f"买家侧仍有残留: {clean_chk} | {dual['buyer_reply']}"
    assert "尊敬的客户" not in dual["buyer_reply"] and "综上所述" not in dual["buyer_reply"], dual["buyer_reply"]
    assert dual["valid_citations"] == ["platform_taobao_rules#c01"], dual["valid_citations"]
    assert dual["audit_payload"]["citation_details"][0]["source_url"] == "https://rulechannel.taobao.com/"
    assert dual["audit_payload"]["sanitization_stats"]["markdown_stripped"] > 0
    assert dual["audit_payload"]["sanitization_stats"]["citations_stripped"] >= 2
    from app.agent.formatter import clean_buyer_reply
    dedup_out, _ = clean_buyer_reply("小主别急，掌柜的这就帮您查！", "taobao", {"greeting": "小主"})
    assert dedup_out.startswith("小主别急") and not dedup_out.startswith("小主，小主"), dedup_out
    print(f"[PASS] 极端脏输入清洗后 cleanliness={clean_chk['clean']} (md_leak=0, cite_leak=0, 自定义称呼0重复)")
    print(f"       清洗后买家侧短句: {dual['buyer_reply']}")
    print(f"       后台审计完整保留: citations={dual['valid_citations']} | url={dual['audit_payload']['citation_details'][0]['source_url']}")
    if "--unit-only" in sys.argv:
        await engine.dispose()
        return

    created_trace_ids: list[str] = []

    async with lifespan(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver", timeout=60.0) as client:
            await client.put("/api/merchant/config", json={"run_mode": "auto"})

            print("\n=== [2/3] 同一问题在淘宝 / 拼多多 / 抖店三平台真实 LLM SSE 内外分离对比 ===")
            test_query = "请问七天无理由退货的运费谁承担？如果是质量问题呢？"
            for plat in ("taobao", "pdd", "douyin"):
                resp = await client.post(
                    "/api/chat/stream",
                    json={"query": test_query, "platform": plat},
                )
                assert resp.status_code == 200, resp.text
                ev_map = _parse_sse(resp.text)
                final = ev_map["final"]
                created_trace_ids.append(final["trace_id"])

                buyer_reply = final["buyer_reply"]
                audit = final["audit_payload"]
                chk = check_buyer_cleanliness(buyer_reply)

                assert chk["clean"] is True, f"[{plat}] 买家侧检测到泄露: {chk} | reply={buyer_reply}"
                assert len(final["citations"]) >= 1, f"[{plat}] 后台溯源 citations 为空: {final}"
                assert len(audit.get("citation_details") or []) >= 1, f"[{plat}] 后台 citation_details 为空"
                assert audit["platform"] == plat

                cite_urls = [c["source_url"] for c in audit["citation_details"] if c.get("source_url")]
                print(f"\n  [{plat.upper()}] 人设={audit['persona_applied']['tone_name']}")
                print(f"    买家侧(0 MD / 0 编号): {buyer_reply.replace(chr(10), ' ')}")
                print(f"    后台审计溯源: citations={final['citations']} | urls={cite_urls}")

            print("\n=== [3/3] 商家自定义语气人设免重启热生效实测 ===")
            await client.put(
                "/api/merchant/config",
                json={
                    "platform_personas": {
                        "taobao": {
                            "greeting": "小主",
                            "tone_name": "掌柜定制暖心风",
                            "style_prompt": "用热情古风掌柜的口吻简短自然聊天，开头称呼买家为小主，先给结论，不要用列表符号。",
                            "closing": "小主有事随时吩咐掌柜的！",
                        }
                    }
                },
            )
            r_custom = await client.post(
                "/api/chat/stream",
                json={"query": "发货超过约定时间一直没发怎么赔？", "platform": "taobao"},
            )
            assert r_custom.status_code == 200, r_custom.text
            c_final = _parse_sse(r_custom.text)["final"]
            created_trace_ids.append(c_final["trace_id"])
            c_reply = c_final["buyer_reply"]
            c_chk = check_buyer_cleanliness(c_reply)
            assert c_chk["clean"] is True, c_chk
            assert "小主" in c_reply, f"自定义称呼未生效: {c_reply}"
            assert c_final["audit_payload"]["persona_applied"]["tone_name"] == "掌柜定制暖心风"
            print(f"[PASS] 自定义人设免重启生效 (tone=掌柜定制暖心风, md_leak=0, cite_leak=0)")
            print(f"       买家侧输出: {c_reply.replace(chr(10), ' ')}")
            print(f"       后台审计溯源: {c_final['citations']}")

            # 恢复默认淘宝人设
            await client.put(
                "/api/merchant/config",
                json={"platform_personas": {"taobao": DEFAULT_PLATFORM_PERSONAS["taobao"]}},
            )

    if created_trace_ids:
        async with AsyncSessionLocal() as session:
            await session.execute(delete(AgentTrace).where(AgentTrace.trace_id.in_(created_trace_ids)))
            await session.commit()

    await engine.dispose()
    print("\n=== Step 4.5.4 全部验收项通过 ===")


if __name__ == "__main__":
    asyncio.run(run_verify())
