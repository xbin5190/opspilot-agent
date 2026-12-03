import asyncio
import json

import httpx
from sqlalchemy import text

from app.agent.graph import make_initial_state, tool_exec_node
from app.config import settings
from app.db.migrate import ensure_m45_schema
from app.db.session import engine
from app.main import app, lifespan, retriever

CROSS_PLATFORM_QUERIES = [
    "飞鸽客服机器人自动接管和诱导第三方怎么处罚",
    "千牛旺旺好评返现和引导线下交易会怎么扣分",
    "拼多多客服只回正在查询会被判延迟回复吗",
    "站外导流加微信私下转账怎么处罚",
    "七天无理由退货运费谁承担，确认收货后售后窗口几天",
    "延迟发货缺货虚假发货赔付比例多少，未发货2小时秒退",
    "运费险未理赔24小时保障和7天违规申诉30天限制下单",
    "超过200元高额退款需要审批吗",
]


async def run_verify() -> None:
    print("=== [1/5] 迁移并同步多平台知识库至 PostgreSQL (kb_documents + pgvector HNSW) ===")
    mig_report = await ensure_m45_schema()
    print(json.dumps(mig_report["defaults"], ensure_ascii=False))

    synced = await retriever.sync_to_pgvector()
    print(f"[PASS] 已加载切片总数: {len(retriever.chunks)} | 同步 pgvector 条数: {synced}")

    if settings.is_postgres:
        async with engine.connect() as conn:
            dist = (
                await conn.execute(
                    text("SELECT platform, COUNT(*) FROM kb_chunks_vec GROUP BY platform ORDER BY platform")
                )
            ).all()
            dist_map = {row[0]: int(row[1]) for row in dist}
            print(f"[PASS] PostgreSQL kb_chunks_vec 平台分布: {dist_map}")
            for p, min_cnt in (("taobao", 6), ("pdd", 6), ("douyin", 6), ("common", 31)):
                assert dist_map.get(p, 0) >= min_cnt, f"平台 {p} 向量切片不足（期望>={min_cnt}）: {dist_map}"

    print("\n=== [2/5] 跨平台 0 串台硬验证（BM25 / 内存 Hybrid+Rerank / PostgreSQL pgvector HNSW）===")
    total_checks = 0
    cross_leaks = 0
    for plat in ("taobao", "pdd", "douyin"):
        allowed = {plat, "common"}
        for q in CROSS_PLATFORM_QUERIES:
            for mode in ("bm25", "hybrid_rerank"):
                hits_mem = retriever.search(query=q, top_k=5, mode=mode, platform=plat)
                total_checks += 1
                for h in hits_mem:
                    if h.chunk.platform not in allowed:
                        cross_leaks += 1
                        raise AssertionError(f"内存通道串台! platform={plat}, mode={mode}, got={h.chunk.chunk_id}({h.chunk.platform})")
            if settings.is_postgres:
                hits_pg = await retriever.search_with_pgvector(query=q, top_k=5, mode="hybrid_rerank", platform=plat)
                total_checks += 1
                for h in hits_pg:
                    if h.chunk.platform not in allowed:
                        cross_leaks += 1
                        raise AssertionError(f"pgvector通道串台! platform={plat}, got={h.chunk.chunk_id}({h.chunk.platform})")

    print(f"[PASS] 共执行 {total_checks} 轮跨平台隔离检索，跨平台串台次数 = {cross_leaks}（串台率 0.0%）")

    print("\n=== [3/5] 平台专属规则 Top-1 正面命中 + 反向串台压测 ===")
    top_tb_1 = await retriever.search_with_pgvector("千牛好评返现诱导评价处罚", top_k=3, platform="taobao")
    top_tb_2 = await retriever.search_with_pgvector("延迟发货1% 缺货72小时 虚假发货30%赔付", top_k=3, platform="taobao")
    top_pdd_1 = await retriever.search_with_pgvector("只回正在查询延迟回复考核", top_k=3, platform="pdd")
    top_pdd_2 = await retriever.search_with_pgvector("正品保障假一赔十售假扣除保证金", top_k=3, platform="pdd")
    top_dy_1 = await retriever.search_with_pgvector("飞鸽机器人客服自动接管规范", top_k=3, platform="douyin")
    top_dy_2 = await retriever.search_with_pgvector("运费险未理赔24小时保障与7天罚单申诉30天限制下单", top_k=3, platform="douyin")
    assert top_tb_1[0].chunk.doc_id == "platform_taobao_rules", f"淘宝未命中 Top-1: {top_tb_1[0].chunk.chunk_id}"
    assert top_tb_2[0].chunk.doc_id == "platform_taobao_rules", f"淘宝发货赔付未命中 Top-1: {top_tb_2[0].chunk.chunk_id}"
    assert top_pdd_1[0].chunk.doc_id == "platform_pdd_rules", f"拼多多未命中 Top-1: {top_pdd_1[0].chunk.chunk_id}"
    assert top_pdd_2[0].chunk.doc_id == "platform_pdd_rules", f"拼多多假一赔十未命中 Top-1: {top_pdd_2[0].chunk.chunk_id}"
    assert top_dy_1[0].chunk.doc_id == "platform_douyin_rules", f"抖店未命中 Top-1: {top_dy_1[0].chunk.chunk_id}"
    assert top_dy_2[0].chunk.doc_id == "platform_douyin_rules", f"抖店申诉/运费险未命中 Top-1: {top_dy_2[0].chunk.chunk_id}"
    print(f"  - taobao Top-1: {top_tb_1[0].chunk.chunk_id}, {top_tb_2[0].chunk.chunk_id} ({top_tb_1[0].chunk.source_url})")
    print(f"  - pdd    Top-1: {top_pdd_1[0].chunk.chunk_id}, {top_pdd_2[0].chunk.chunk_id} ({top_pdd_1[0].chunk.source_url})")
    print(f"  - douyin Top-1: {top_dy_1[0].chunk.chunk_id}, {top_dy_2[0].chunk.chunk_id} ({top_dy_1[0].chunk.source_url})")

    # 反向压测：在拼多多环境下搜淘宝“2小时秒退/延迟发货1%”或抖店“飞鸽机器人接管”，绝不能串台
    for probe_q in ("飞鸽机器人接管", "未发货2小时秒退 延迟发货赔付1%"):
        cross_probe = await retriever.search_with_pgvector(probe_q, top_k=5, platform="pdd")
        assert all(h.chunk.platform in {"pdd", "common"} for h in cross_probe)
    print(f"[PASS] 拼多多会话反搜淘宝/抖店专有条款：返回平台集合 = {sorted({h.chunk.platform for h in cross_probe})}（0 串台）")

    print("\n=== [4/5] 治理层代码级平台强绑定验证（防 LLM 越权传错 platform）===")
    state_pdd, _ = make_initial_state(user_query="查一下飞鸽客服规则", platform="pdd")
    # 模拟 LLM 恶意/误传 platform="douyin"
    state_pdd["plan"] = {
        "action": "call_tool",
        "tool_name": "search_knowledge_base",
        "tool_args": {"query": "飞鸽机器人客服接管", "top_k": 3, "platform": "douyin"},
    }
    exec_out = await tool_exec_node(state_pdd)
    latest_obs = exec_out["tool_observations"][-1]
    assert latest_obs["tool_args"]["platform"] == "pdd", f"平台强绑定失效: {latest_obs['tool_args']}"
    chunks_ret = latest_obs["result"]["chunks"]
    assert all(c["platform"] in {"pdd", "common"} for c in chunks_ret), chunks_ret
    print(f"[PASS] LLM 误传 platform=douyin 被治理层强制覆盖为 platform=pdd，返回切片平台 = {[c['platform'] for c in chunks_ret]}")

    print("\n=== [5/5] API 官方出处溯源 & 90 天过期黄标提醒验证 ===")
    async with lifespan(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            r_chunk = await client.get("/api/kb/chunk", params={"chunk_id": "platform_taobao_rules#c01"})
            assert r_chunk.status_code == 200, r_chunk.text
            c_data = r_chunk.json()
            assert c_data["platform"] == "taobao"
            assert c_data["source_url"] == "https://rulechannel.taobao.com/"
            assert c_data["verified_at"] == "2026-12-03"
            assert c_data["review_badge"] == "VALID"
            print(
                f"[PASS] /api/kb/chunk 核验通过: {c_data['chunk_id']} | "
                f"url={c_data['source_url']} | verified_at={c_data['verified_at']} | badge={c_data['review_badge']}"
            )

            r_docs_now = (await client.get("/api/kb/documents", params={"reference_date": "2026-12-03"})).json()
            r_docs_exp = (await client.get("/api/kb/documents", params={"reference_date": "2027-03-10"})).json()
            assert r_docs_now["count"] >= 11, r_docs_now
            assert r_docs_now["expired_count"] == 0, f"当日不应过期: {r_docs_now}"
            assert r_docs_exp["expired_count"] >= 3, f"超 90 天应触发过期黄标: {r_docs_exp}"
            print(
                f"[PASS] 规则过期提醒核验通过: 总文档 {r_docs_now['count']} 份 | "
                f"2026-12-03 过期数={r_docs_now['expired_count']} | "
                f"2027-03-10(+97天) 过期数={r_docs_exp['expired_count']}"
            )

    await engine.dispose()
    print("\n=== Step 4.5.2 全部验收项通过 ===")


if __name__ == "__main__":
    asyncio.run(run_verify())
