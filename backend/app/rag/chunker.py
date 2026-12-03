from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import re
from typing import Any


@dataclass(frozen=True)
class Chunk:
    """知识库切片结构：每个切片都带有可溯源的稳定 ID（doc_id#cXX）与平台隔离/核验元数据。"""

    chunk_id: str
    doc_id: str
    doc_title: str
    section_title: str
    content: str
    platform: str = "common"
    source_authority: str = "商家内部SOP"
    source_url: str = ""
    verified_at: str = ""
    expires_days: int = 90
    verification_status: str = "INTERNAL_SOP"


def parse_kb_frontmatter(raw: str) -> tuple[dict[str, str], str]:
    """解析知识库 Markdown 顶部的简易 YAML Frontmatter（--- ... ---），返回 (元数据字典, 正文)。"""
    text = raw.lstrip("\ufeff")
    if not text.startswith("---"):
        return {}, text.strip()
    lines = text.splitlines()
    end_idx = None
    for idx in range(1, min(len(lines), 30)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return {}, text.strip()

    meta: dict[str, str] = {}
    for line in lines[1:end_idx]:
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        key = k.strip().lower()
        val = v.strip().strip('"').strip("'")
        if key:
            meta[key] = val
    body = "\n".join(lines[end_idx + 1 :]).strip()
    return meta, body


def compute_expiry_info(
    verified_at: str | datetime | None,
    expires_days: int = 90,
    now: datetime | None = None,
) -> dict[str, Any]:
    """根据核验日期与复核周期（默认 90 天）计算规则是否过期，供配置台黄标提示“待复核”。"""
    ref_now = now or datetime.now()
    if verified_at is None or str(verified_at).strip() == "":
        return {
            "is_expired": True,
            "days_since_verified": None,
            "days_remaining": -1,
            "review_badge": "UNVERIFIED",
        }
    if isinstance(verified_at, datetime):
        v_dt = verified_at
    else:
        raw_s = str(verified_at).strip()
        v_dt = None
        for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d"):
            try:
                v_dt = datetime.strptime(raw_s[:19], fmt)
                break
            except ValueError:
                continue
        if v_dt is None:
            try:
                v_dt = datetime.fromisoformat(raw_s)
            except ValueError:
                return {
                    "is_expired": True,
                    "days_since_verified": None,
                    "days_remaining": -1,
                    "review_badge": "UNVERIFIED",
                }

    days_elapsed = max(0, (ref_now.date() - v_dt.date()).days)
    cycle = max(1, int(expires_days or 90))
    days_remaining = cycle - days_elapsed
    is_expired = days_elapsed > cycle
    if is_expired:
        badge = "EXPIRED"
    elif days_remaining <= 14:
        badge = "EXPIRING_SOON"
    else:
        badge = "VALID"
    return {
        "is_expired": is_expired,
        "days_since_verified": days_elapsed,
        "days_remaining": days_remaining,
        "review_badge": badge,
    }


def _split_long_text(text: str, max_chars: int = 450, overlap: int = 60) -> list[str]:
    text = text.strip()
    if len(text) <= max_chars:
        return [text] if text else []

    parts: list[str] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + max_chars)
        parts.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(0, end - overlap)
    return [p for p in parts if p]


def chunk_markdown_text(
    doc_id: str,
    raw_md: str,
    max_chars: int = 450,
    overlap: int = 60,
    platform_override: str | None = None,
    source_authority_override: str | None = None,
    source_url_override: str | None = None,
    verified_at_override: str | None = None,
    expires_days_override: int | None = None,
    verification_status_override: str | None = None,
) -> list[Chunk]:
    """从 Markdown 文本切块（自动剥离并解析 Frontmatter 元数据，同时支持数据库热更传参覆盖）。"""
    meta, body_raw = parse_kb_frontmatter(raw_md)
    platform = (platform_override or meta.get("platform") or "common").strip().lower()
    source_authority = (source_authority_override or meta.get("source_authority") or "商家内部SOP").strip()
    source_url = (source_url_override if source_url_override is not None else meta.get("source_url", "")).strip()
    verified_at = (verified_at_override if verified_at_override is not None else meta.get("verified_at", "")).strip()
    verification_status = (
        verification_status_override or meta.get("verification_status") or ("VERIFIED" if source_url else "INTERNAL_SOP")
    ).strip()
    try:
        expires_days = int(expires_days_override or meta.get("expires_days") or 90)
    except ValueError:
        expires_days = 90

    lines = body_raw.splitlines()
    doc_title = doc_id
    sections: list[tuple[str, list[str]]] = []
    current_section = "总览"
    current_lines: list[str] = []

    for line in lines:
        if line.startswith("# ") and doc_title == doc_id:
            doc_title = line[2:].strip()
            continue
        if line.startswith("## "):
            if current_lines:
                sections.append((current_section, current_lines))
            current_section = line[3:].strip()
            current_lines = []
        else:
            current_lines.append(line)

    if current_lines:
        sections.append((current_section, current_lines))

    chunks: list[Chunk] = []
    idx = 1
    for sec_title, sec_lines in sections:
        body = "\n".join(sec_lines).strip()
        if not body:
            continue
        for piece in _split_long_text(body, max_chars=max_chars, overlap=overlap):
            clean_piece = re.sub(r"\n{3,}", "\n\n", piece)
            full_content = f"【{doc_title} / {sec_title}】\n{clean_piece}"
            chunks.append(
                Chunk(
                    chunk_id=f"{doc_id}#c{idx:02d}",
                    doc_id=doc_id,
                    doc_title=doc_title,
                    section_title=sec_title,
                    content=full_content,
                    platform=platform,
                    source_authority=source_authority,
                    source_url=source_url,
                    verified_at=verified_at,
                    expires_days=expires_days,
                    verification_status=verification_status,
                )
            )
            idx += 1

    return chunks


def chunk_markdown_file(file_path: Path, max_chars: int = 450, overlap: int = 60) -> list[Chunk]:
    """按 Markdown 二级标题（##）做结构化切块，超长段落自动滑动切分。"""
    raw = file_path.read_text(encoding="utf-8").strip()
    return chunk_markdown_text(doc_id=file_path.stem, raw_md=raw, max_chars=max_chars, overlap=overlap)


def load_kb_chunks(kb_dir: Path) -> list[Chunk]:
    """扫描知识库目录中全部 Markdown 文档并生成有序切片列表。"""
    chunks: list[Chunk] = []
    for md_file in sorted(kb_dir.glob("*.md")):
        chunks.extend(chunk_markdown_file(md_file))
    return chunks
