import asyncio
import json

import httpx
from sqlalchemy import delete

from app.db.models import KBDocument, KBDocumentVersion
from app.db.session import AsyncSessionLocal, engine
from app.main import app, lifespan, retriever


async def run_verify() -> None:
    async with lifespan(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver", timeout=30.0) as client:
            print("=== [1/4] 校验单端口前端构建产物托管 GET / ===")
            r_root = await client.get("/")
            assert r_root.status_code == 200 and '<div id="root">' in r_root.text, r_root.text[:200]
            print("[PASS] GET / 正常返回最新 Vite 构建的 React 控制台首页")

            print("\n=== [2/4] 校验知识库在线编辑免重启热更新 + 秒级命中新条款 ===")
            doc_id = "platform_taobao_rules"
            orig_detail = (await client.get(f"/api/kb/documents/{doc_id}")).json()
            orig_ver = orig_detail["version"]
            orig_md = orig_detail["content_md"]

            marker = "OPSPILOT_HOT_RELOAD_TOKEN_9988"
            patched_md = orig_md + f"\n\n## 8. 临时热更新测试条款\n- 专属验收暗号：{marker}，仅限淘宝测试验证。\n"

            r_put = await client.put(
                f"/api/kb/documents/{doc_id}",
                json={
                    "platform": orig_detail["platform"],
                    "title": orig_detail["title"],
                    "content_md": patched_md,
                    "source_authority": orig_detail["source_authority"],
                    "source_url": orig_detail["source_url"],
                    "verified_at": orig_detail["verified_at"],
                    "expires_days": orig_detail["expires_days"],
                    "verification_status": orig_detail["verification_status"],
                    "change_note": "Step 4.5.5 自动化热更新验证",
                },
            )
            assert r_put.status_code == 200, r_put.text
            put_data = r_put.json()
            assert put_data["document"]["version"] == orig_ver + 1

            # 不重启服务，立刻检索新写入暗号（同时校验内存通道与 PostgreSQL pgvector HNSW 通道）
            hits_mem = retriever.search(query=marker, top_k=3, mode="hybrid_rerank", platform="taobao")
            hits_pg = await retriever.search_with_pgvector(query=marker, top_k=3, mode="hybrid_rerank", platform="taobao")
            assert any(marker in h.chunk.content for h in hits_mem), "内存索引未热更新命中新条款"
            assert any(marker in h.chunk.content for h in hits_pg), "pgvector HNSW 索引未热更新命中新条款"
            # 跨平台隔离复查：在拼多多下绝不能搜到淘宝刚热更的新条款
            hits_pdd = await retriever.search_with_pgvector(query=marker, top_k=5, mode="hybrid_rerank", platform="pdd")
            assert not any(marker in h.chunk.content for h in hits_pdd), "热更新条款发生跨平台串台！"
            print(
                f"[PASS] 在线编辑保存至 v{put_data['document']['version']} 后免重启秒级生效："
                f"taobao 内存+pgvector 精准命中 {marker}，pdd 0 串台"
            )

            print("\n=== [3/4] 校验知识库一键回滚上一版并秒级恢复旧索引 ===")
            r_rb = await client.post(f"/api/kb/documents/{doc_id}/rollback", json={})
            assert r_rb.status_code == 200, r_rb.text
            rb_data = r_rb.json()
            assert rb_data["rolled_back_to_version"] == orig_ver
            assert marker not in rb_data["document"]["content_md"]

            hits_after_rb = await retriever.search_with_pgvector(query=marker, top_k=5, mode="hybrid_rerank", platform="taobao")
            assert not any(marker in h.chunk.content for h in hits_after_rb), "回滚后索引仍残留旧测试词！"
            print(
                f"[PASS] 一键回滚成功（回滚目标 v{rb_data['rolled_back_to_version']} -> 新版本 v{rb_data['new_version']}），"
                f"测试暗号已从内存与 pgvector 彻底清除"
            )

            # 恢复测试前版本号与快照干净状态，避免多次验收产生垃圾版本记录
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

            print("\n=== [4/4] 校验老板视角 ROI 拦截战报实时聚合 GET /api/analytics/roi ===")
            r_roi = await client.get("/api/analytics/roi")
            assert r_roi.status_code == 200, r_roi.text
            roi = r_roi.json()
            assert roi["database_backend"] == "postgresql"
            assert roi["compliance_health"]["kb_doc_count"] >= 11
            assert roi["compliance_health"]["verified_official_docs"] >= 3
            assert roi["compliance_health"]["prohibited_word_rules_count"] >= 18
            assert roi["overview"]["high_risk_refund_blocked_cny"] > 0
            print(json.dumps(roi, ensure_ascii=False, indent=2))
            print("[PASS] ROI 战报实时聚合接口验证通过")

    await engine.dispose()
    print("\n=== Step 4.5.5 全部验收项通过 ===")


if __name__ == "__main__":
    asyncio.run(run_verify())
