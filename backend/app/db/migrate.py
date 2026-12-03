import asyncio
from datetime import datetime
import json
from pathlib import Path
import uuid

from sqlalchemy import func, select, text

from app.config import settings
from app.config_center import DEFAULT_PLATFORM_PERSONAS, DEFAULT_PROHIBITED_WORD_SEEDS
from app.db.models import (
    KBDocument,
    KBDocumentVersion,
    MerchantConfig,
    Order,
    ProhibitedWordRule,
)
from app.db.session import AsyncSessionLocal, Base, engine
from app.rag.chunker import parse_kb_frontmatter
from app.rag.pgvector_store import PgVectorStore

# 老库增量补列清单：(table_name, col_name, pg_type_def, sqlite_type_def)
_INCREMENTAL_COLUMNS: list[tuple[str, str, str, str]] = [
    ("orders", "platform", "VARCHAR(24) NOT NULL DEFAULT 'taobao'", "VARCHAR(24) NOT NULL DEFAULT 'taobao'"),
    ("approval_records", "platform", "VARCHAR(24) NOT NULL DEFAULT 'taobao'", "VARCHAR(24) NOT NULL DEFAULT 'taobao'"),
    ("agent_traces", "platform", "VARCHAR(24) NOT NULL DEFAULT 'common'", "VARCHAR(24) NOT NULL DEFAULT 'common'"),
    ("agent_traces", "run_mode", "VARCHAR(24) NOT NULL DEFAULT 'auto'", "VARCHAR(24) NOT NULL DEFAULT 'auto'"),
    ("agent_traces", "guard_hit_type", "VARCHAR(64) NOT NULL DEFAULT ''", "VARCHAR(64) NOT NULL DEFAULT ''"),
    ("agent_traces", "saved_loss_cny", "DOUBLE PRECISION NOT NULL DEFAULT 0.0", "REAL NOT NULL DEFAULT 0.0"),
]

_INCREMENTAL_INDEXES: list[tuple[str, str, str]] = [
    ("idx_orders_platform", "orders", "platform"),
    ("idx_approval_records_platform", "approval_records", "platform"),
    ("idx_agent_traces_platform", "agent_traces", "platform"),
]

_SEED_ORDER_PLATFORM_MAP: dict[str, str] = {
    "ORD-20261129-001": "taobao",
    "ORD-20261128-002": "pdd",
    "ORD-20261115-003": "douyin",
    "ORD-20261130-004": "pdd",
    "ORD-20261127-005": "taobao",
}


def _extract_md_title(raw_md: str, fallback: str) -> str:
    for line in raw_md.splitlines():
        if line.startswith("# "):
            return line[2:].strip() or fallback
    return fallback


async def _ensure_columns_and_indexes() -> list[str]:
    """幂等为老表补充 M4.5 新增列与索引，保证已有 M4 数据零丢失。"""
    applied: list[str] = []
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

        if settings.is_postgres:
            for table, col, pg_def, _ in _INCREMENTAL_COLUMNS:
                await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {col} {pg_def}"))
                applied.append(f"{table}.{col}")
            for idx_name, table, col in _INCREMENTAL_INDEXES:
                await conn.execute(text(f"CREATE INDEX IF NOT EXISTS {idx_name} ON {table} ({col})"))
        else:
            for table, col, _, sqlite_def in _INCREMENTAL_COLUMNS:
                rows = (await conn.execute(text(f"PRAGMA table_info({table})"))).fetchall()
                existing_cols = {r[1] for r in rows}
                if col not in existing_cols:
                    await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {sqlite_def}"))
                    applied.append(f"{table}.{col}")
            for idx_name, table, col in _INCREMENTAL_INDEXES:
                await conn.execute(text(f"CREATE INDEX IF NOT EXISTS {idx_name} ON {table} ({col})"))

    if settings.is_postgres:
        await PgVectorStore().ensure_schema()

    return applied


async def sync_kb_files_to_db(kb_dir: Path | None = None, update_existing_system_docs: bool = False) -> dict[str, int]:
    """将 data/kb/*.md 同步至 kb_documents（可选更新系统预置文档并自动留存版本快照）。"""
    now = datetime.now()
    stats = {"kb_documents_inserted": 0, "kb_documents_updated": 0}
    target_kb_dir = kb_dir or settings.kb_dir
    if not target_kb_dir.exists():
        return stats

    async with AsyncSessionLocal() as session:
        for md_file in sorted(target_kb_dir.glob("*.md")):
            doc_id = md_file.stem
            raw_md = md_file.read_text(encoding="utf-8").strip()
            meta, body_md = parse_kb_frontmatter(raw_md)
            title = _extract_md_title(body_md, doc_id)
            plat = (meta.get("platform") or "common").strip().lower()
            source_url = (meta.get("source_url") or "").strip()
            source_authority = (meta.get("source_authority") or "商家内部SOP（初始导入）").strip()
            verification_status = (
                meta.get("verification_status") or ("VERIFIED" if source_url else "INTERNAL_SOP")
            ).strip()
            try:
                expires_days = int(meta.get("expires_days") or 90)
            except ValueError:
                expires_days = 90
            verified_dt = now
            if meta.get("verified_at"):
                try:
                    verified_dt = datetime.strptime(meta["verified_at"].strip()[:10], "%Y-%m-%d")
                except ValueError:
                    verified_dt = now

            existing = await session.get(KBDocument, doc_id)
            if existing is None:
                doc = KBDocument(
                    doc_id=doc_id,
                    platform=plat,
                    title=title,
                    content_md=raw_md,
                    source_url=source_url,
                    source_authority=source_authority,
                    verified_at=verified_dt,
                    expires_days=expires_days,
                    verification_status=verification_status,
                    version=1,
                    updated_by="system",
                    updated_at=now,
                )
                session.add(doc)
                await session.flush()
                session.add(
                    KBDocumentVersion(
                        snapshot_id=f"SNAP-{doc_id[:20]}-v1-{uuid.uuid4().hex[:6]}",
                        doc_id=doc_id,
                        version=1,
                        platform=plat,
                        title=title,
                        content_md=raw_md,
                        source_url=source_url,
                        verified_at=verified_dt,
                        change_note="M4.5 初始导入快照",
                        created_by="system",
                        created_at=now,
                    )
                )
                stats["kb_documents_inserted"] += 1
            elif update_existing_system_docs and existing.updated_by == "system" and existing.content_md != raw_md:
                next_ver = int(existing.version or 1) + 1
                existing.platform = plat
                existing.title = title
                existing.content_md = raw_md
                existing.source_url = source_url
                existing.source_authority = source_authority
                existing.verified_at = verified_dt
                existing.expires_days = expires_days
                existing.verification_status = verification_status
                existing.version = next_ver
                existing.updated_at = now
                await session.flush()
                session.add(
                    KBDocumentVersion(
                        snapshot_id=f"SNAP-{doc_id[:20]}-v{next_ver}-{uuid.uuid4().hex[:6]}",
                        doc_id=doc_id,
                        version=next_ver,
                        platform=plat,
                        title=title,
                        content_md=raw_md,
                        source_url=source_url,
                        verified_at=verified_dt,
                        change_note="同步一手官方规则库更新快照",
                        created_by="system",
                        created_at=now,
                    )
                )
                stats["kb_documents_updated"] += 1
        await session.commit()
    return stats


async def seed_m45_defaults(kb_dir: Path | None = None) -> dict[str, int]:
    """幂等写入 M4.5 默认动态配置、首批平台违禁词与知识库文档元数据（不覆盖商家手动修改）。"""
    now = datetime.now()
    stats = {
        "merchant_configs_inserted": 0,
        "prohibited_words_inserted": 0,
        "kb_documents_inserted": 0,
        "kb_documents_updated": 0,
        "orders_platform_backfilled": 0,
    }

    async with AsyncSessionLocal() as session:
        # 1. 默认商家动态配置
        existing_cfg = await session.get(MerchantConfig, "default")
        if existing_cfg is None:
            session.add(
                MerchantConfig(
                    merchant_id="default",
                    shop_name="OpsPilot 示范旗舰店",
                    active_platform="taobao",
                    run_mode="auto",
                    high_risk_refund_threshold=float(settings.high_risk_refund_threshold),
                    daily_token_budget=int(settings.daily_token_budget),
                    enable_prohibited_word_guard=True,
                    enable_emotion_escalation=True,
                    platform_personas_json=json.dumps(DEFAULT_PLATFORM_PERSONAS, ensure_ascii=False),
                    llm_override_json="{}",
                    config_version=1,
                    updated_at=now,
                )
            )
            stats["merchant_configs_inserted"] = 1

        # 2. 平台违禁词与导流风控种子（表为空或仅含初版 6 条占位种子时，按 rule_id 幂等补齐）
        pw_count = int(await session.scalar(select(func.count()).select_from(ProhibitedWordRule)) or 0)
        if pw_count <= 6:
            inserted_pw = 0
            for item in DEFAULT_PROHIBITED_WORD_SEEDS:
                if await session.get(ProhibitedWordRule, item["rule_id"]) is not None:
                    continue
                session.add(
                    ProhibitedWordRule(
                        rule_id=item["rule_id"],
                        platform=item["platform"],
                        keyword=item["keyword"],
                        match_type=item["match_type"],
                        category=item["category"],
                        severity=item["severity"],
                        replacement_hint=item["replacement_hint"],
                        enabled=True,
                        updated_at=now,
                    )
                )
                inserted_pw += 1
            stats["prohibited_words_inserted"] = inserted_pw

        # 3. 为老库已有的 5 笔边界演示订单回填对应平台归属（若仍是默认 taobao）
        for order_id, target_plat in _SEED_ORDER_PLATFORM_MAP.items():
            order = await session.get(Order, order_id)
            if order is not None and order.platform == "taobao" and target_plat != "taobao":
                order.platform = target_plat
                stats["orders_platform_backfilled"] += 1

        await session.commit()

    kb_sync_stats = await sync_kb_files_to_db(kb_dir=kb_dir, update_existing_system_docs=True)
    stats["kb_documents_inserted"] = kb_sync_stats["kb_documents_inserted"]
    stats["kb_documents_updated"] = kb_sync_stats["kb_documents_updated"]
    return stats


async def ensure_m45_schema() -> dict[str, object]:
    """执行完整 M4.5 无损增量迁移并写入默认配置种子。"""
    columns = await _ensure_columns_and_indexes()
    defaults = await seed_m45_defaults()
    return {
        "dialect": "postgresql" if settings.is_postgres else "sqlite",
        "checked_columns": columns,
        "defaults": defaults,
    }


async def _main() -> None:
    try:
        report = await ensure_m45_schema()
        print("=== M4.5 无损增量迁移完成 ===")
        print(json.dumps(report, ensure_ascii=False, indent=2))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(_main())
