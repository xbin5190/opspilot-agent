from dataclasses import dataclass
from pathlib import Path
import re


@dataclass(frozen=True)
class Chunk:
    """知识库切片结构：每个切片都带有可溯源的稳定 ID（doc_id#cXX）与平台隔离元数据。"""

    chunk_id: str
    doc_id: str
    doc_title: str
    section_title: str
    content: str
    platform: str = "common"
    source_url: str = ""
    verified_at: str = ""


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


def chunk_markdown_file(file_path: Path, max_chars: int = 450, overlap: int = 60) -> list[Chunk]:
    """按 Markdown 二级标题（##）做结构化切块，超长段落自动滑动切分。"""
    raw = file_path.read_text(encoding="utf-8").strip()
    doc_id = file_path.stem

    lines = raw.splitlines()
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
                )
            )
            idx += 1

    return chunks


def load_kb_chunks(kb_dir: Path) -> list[Chunk]:
    """扫描知识库目录中全部 Markdown 文档并生成有序切片列表。"""
    chunks: list[Chunk] = []
    for md_file in sorted(kb_dir.glob("*.md")):
        chunks.extend(chunk_markdown_file(md_file))
    return chunks
