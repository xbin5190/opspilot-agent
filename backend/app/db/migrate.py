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


async def seed_m45_defaults(kb_dir: Path | None = None) -> dict[str, int]:
    """幂等写入 M4.5 默认动态配置、首批平台违禁词与知识库文档元数据（不覆盖已存在的商家修改）。"""
    now = datetime.now()
    stats = {
        "merchant_configs_inserted": 0,
        "prohibited_words_inserted": 0,
        "kb_documents_inserted": 0,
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

        # 2. 首批违禁词与导流风控种子（表为空时写入）
        pw_count = int(await session.scalar(select(func.count()).select_from(ProhibitedWordRule)) or 0)
        if pw_count == 0:
            for item in DEFAULT_PROHIBITED_WORD_SEEDS:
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
            stats["prohibited_words_inserted"] = len(DEFAULT_PROHIBITED_WORD_SEEDS)

        # 3. 知识库文档主表初始化（扫描 data/kb/*.md，已有文档则跳过）
        target_kb_dir = kb_dir or settings.kb_dir
        if target_kb_dir.exists():
            for md_file in sorted(target_kb_dir.glob("*.md")):
                doc_id = md_file.stem
                if await session.get(KBDocument, doc_id) is not None:
                    continue
                raw_md = md_file.read_text(encoding="utf-8").strip()
                title = _extract_md_title(raw_md, doc_id)
                doc = KBDocument(
                    doc_id=doc_id,
                    platform="common",
                    title=title,
                    content_md=raw_md,
                    source_url="",
                    source_authority="商家内部SOP（初始导入）",
                    verified_at=now,
                    expires_days=90,
                    verification_status="INTERNAL_SOP",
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
                        platform="common",
                        title=title,
                        content_md=raw_md,
                        source_url="",
                        verified_at=now,
                        change_note="M4.5 初始导入快照",
                        created_by="system",
                        created_at=now,
                    )
                )
                stats["kb_documents_inserted"] += 1

        # 4. 为老库已有的 5 笔边界演示订单回填对应平台归属（若仍是默认 taobao）
        for order_id, target_plat in _SEED_ORDER_PLATFORM_MAP.items():
            order = await session.get(Order, order_id)
            if order is not None and order.platform == "taobao" and target_plat != "taobao":
                order.platform = target_plat
                stats["orders_platform_backfilled"] += 1

        await session.commit()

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
