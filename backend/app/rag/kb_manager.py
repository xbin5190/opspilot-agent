from datetime import datetime
from typing import Any
import uuid

from sqlalchemy import desc, select

from app.config import settings
from app.config_center import KB_PLATFORMS
from app.db.models import KBDocument, KBDocumentVersion
from app.db.session import AsyncSessionLocal
from app.rag.chunker import Chunk, chunk_markdown_text, compute_expiry_info
from app.rag.retriever import HybridRetriever


async def reload_kb_index_from_db(retriever: HybridRetriever) -> dict[str, int]:
    """从数据库 kb_documents 全量重新切块、原子重建内存 BM25/向量索引，并同步 PostgreSQL pgvector。"""
    async with AsyncSessionLocal() as session:
        docs = (
            await session.execute(
                select(KBDocument).order_by(KBDocument.platform.asc(), KBDocument.doc_id.asc())
            )
        ).scalars().all()

    if not docs:
        return {"doc_count": 0, "chunk_count": len(retriever.chunks), "pgvector_synced": 0}

    all_chunks: list[Chunk] = []
    for doc in docs:
        verified_str = doc.verified_at.strftime("%Y-%m-%d") if doc.verified_at else ""
        doc_chunks = chunk_markdown_text(
            doc_id=doc.doc_id,
            raw_md=doc.content_md,
            platform_override=doc.platform,
            source_authority_override=doc.source_authority,
            source_url_override=doc.source_url,
            verified_at_override=verified_str,
            expires_days_override=doc.expires_days,
            verification_status_override=doc.verification_status,
        )
        all_chunks.extend(doc_chunks)

    chunk_count = retriever.reload_from_chunks(all_chunks)
    pg_synced = 0
    if settings.is_postgres:
        pg_synced = await retriever.sync_to_pgvector()

    return {
        "doc_count": len(docs),
        "chunk_count": chunk_count,
        "pgvector_synced": pg_synced,
    }


async def get_kb_document_detail(doc_id: str) -> dict[str, Any] | None:
    """获取单篇知识库文档正文、元数据、过期状态及历史版本快照列表。"""
    async with AsyncSessionLocal() as session:
        doc = await session.get(KBDocument, doc_id)
        if doc is None:
            return None
        versions = (
            await session.execute(
                select(KBDocumentVersion)
                .where(KBDocumentVersion.doc_id == doc_id)
                .order_by(desc(KBDocumentVersion.version))
                .limit(20)
            )
        ).scalars().all()

    exp = compute_expiry_info(doc.verified_at, doc.expires_days)
    return {
        "doc_id": doc.doc_id,
        "platform": doc.platform,
        "title": doc.title,
        "content_md": doc.content_md,
        "source_authority": doc.source_authority,
        "source_url": doc.source_url,
        "verified_at": doc.verified_at.strftime("%Y-%m-%d") if doc.verified_at else "",
        "expires_days": doc.expires_days,
        "verification_status": doc.verification_status,
        "version": doc.version,
        "updated_by": doc.updated_by,
        "updated_at": doc.updated_at.isoformat(sep=" ", timespec="seconds"),
        **exp,
        "versions": [
            {
                "snapshot_id": v.snapshot_id,
                "version": v.version,
                "platform": v.platform,
                "title": v.title,
                "source_url": v.source_url,
                "verified_at": v.verified_at.strftime("%Y-%m-%d") if v.verified_at else "",
                "change_note": v.change_note,
                "created_by": v.created_by,
                "created_at": v.created_at.isoformat(sep=" ", timespec="seconds"),
                "content_preview": v.content_md[:180],
            }
            for v in versions
        ],
    }


async def upsert_kb_document_and_reload(
    retriever: HybridRetriever,
    doc_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """在线新增/编辑知识库文档，自动留存历史快照并触发免重启实时重索引。"""
    clean_id = doc_id.strip()
    if not clean_id:
        raise ValueError("doc_id 不能为空")

    plat = str(payload.get("platform") or "common").strip().lower()
    if plat not in KB_PLATFORMS:
        raise ValueError(f"不支持的平台: {plat}，仅支持 {KB_PLATFORMS}")

    content_md = str(payload.get("content_md") or "").strip()
    if not content_md:
        raise ValueError("知识库正文 content_md 不能为空")

    title = str(payload.get("title") or "").strip()
    if not title:
        for line in content_md.splitlines():
            if line.startswith("# "):
                title = line[2:].strip()
                break
        title = title or clean_id

    now = datetime.now()
    verified_dt = now
    raw_verified = str(payload.get("verified_at") or "").strip()
    if raw_verified:
        try:
            verified_dt = datetime.strptime(raw_verified[:10], "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError("verified_at 格式须为 YYYY-MM-DD") from exc

    source_url = str(payload.get("source_url") or "").strip()
    source_authority = str(payload.get("source_authority") or "商家在线维护").strip() or "商家在线维护"
    expires_days = max(1, int(payload.get("expires_days") or 90))
    verification_status = str(
        payload.get("verification_status") or ("VERIFIED" if source_url else "INTERNAL_SOP")
    ).strip()
    operator = str(payload.get("updated_by") or "merchant_admin").strip() or "merchant_admin"
    change_note = str(payload.get("change_note") or "在线编辑热更新").strip() or "在线编辑热更新"

    async with AsyncSessionLocal() as session:
        doc = await session.get(KBDocument, clean_id)
        if doc is None:
            next_ver = 1
            doc = KBDocument(
                doc_id=clean_id,
                platform=plat,
                title=title,
                content_md=content_md,
                source_url=source_url,
                source_authority=source_authority,
                verified_at=verified_dt,
                expires_days=expires_days,
                verification_status=verification_status,
                version=next_ver,
                updated_by=operator,
                updated_at=now,
            )
            session.add(doc)
            await session.flush()
        else:
            next_ver = int(doc.version or 1) + 1
            doc.platform = plat
            doc.title = title
            doc.content_md = content_md
            doc.source_url = source_url
            doc.source_authority = source_authority
            doc.verified_at = verified_dt
            doc.expires_days = expires_days
            doc.verification_status = verification_status
            doc.version = next_ver
            doc.updated_by = operator
            doc.updated_at = now
            await session.flush()

        session.add(
            KBDocumentVersion(
                snapshot_id=f"SNAP-{clean_id[:18]}-v{next_ver}-{uuid.uuid4().hex[:6]}",
                doc_id=clean_id,
                version=next_ver,
                platform=plat,
                title=title,
                content_md=content_md,
                source_url=source_url,
                verified_at=verified_dt,
                change_note=change_note,
                created_by=operator,
                created_at=now,
            )
        )
        await session.commit()

    reload_stats = await reload_kb_index_from_db(retriever)
    detail = await get_kb_document_detail(clean_id)
    return {"ok": True, "document": detail, "reload": reload_stats}


async def rollback_kb_document_and_reload(
    retriever: HybridRetriever,
    doc_id: str,
    target_version: int | None = None,
    operator: str = "merchant_admin",
) -> dict[str, Any]:
    """一键回滚知识库文档至上一版本（或指定历史版本）并立即热重载生效。"""
    clean_id = doc_id.strip()
    now = datetime.now()

    async with AsyncSessionLocal() as session:
        doc = await session.get(KBDocument, clean_id)
        if doc is None:
            raise KeyError(f"未找到知识库文档 {clean_id}")

        if target_version is not None:
            stmt = (
                select(KBDocumentVersion)
                .where(
                    KBDocumentVersion.doc_id == clean_id,
                    KBDocumentVersion.version == int(target_version),
                )
                .limit(1)
            )
        else:
            stmt = (
                select(KBDocumentVersion)
                .where(
                    KBDocumentVersion.doc_id == clean_id,
                    KBDocumentVersion.version < doc.version,
                )
                .order_by(desc(KBDocumentVersion.version))
                .limit(1)
            )
        snap = (await session.execute(stmt)).scalar_one_or_none()
        if snap is None:
            raise ValueError(f"文档 {clean_id} 当前已是最初版本或未找到可回滚的历史快照")

        next_ver = int(doc.version or 1) + 1
        doc.platform = snap.platform
        doc.title = snap.title
        doc.content_md = snap.content_md
        doc.source_url = snap.source_url
        doc.verified_at = snap.verified_at
        doc.version = next_ver
        doc.updated_by = operator
        doc.updated_at = now
        await session.flush()

        session.add(
            KBDocumentVersion(
                snapshot_id=f"SNAP-{clean_id[:18]}-v{next_ver}-{uuid.uuid4().hex[:6]}",
                doc_id=clean_id,
                version=next_ver,
                platform=snap.platform,
                title=snap.title,
                content_md=snap.content_md,
                source_url=snap.source_url,
                verified_at=snap.verified_at,
                change_note=f"一键回滚至 v{snap.version}",
                created_by=operator,
                created_at=now,
            )
        )
        await session.commit()
        rolled_from = snap.version

    reload_stats = await reload_kb_index_from_db(retriever)
    detail = await get_kb_document_detail(clean_id)
    return {
        "ok": True,
        "rolled_back_to_version": rolled_from,
        "new_version": detail["version"] if detail else next_ver,
        "document": detail,
        "reload": reload_stats,
    }
