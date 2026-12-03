from typing import Any
from sqlalchemy import text

from app.config import settings
from app.db.session import engine
from app.rag.chunker import Chunk


def _vec_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{v:.6f}" for v in vec) + "]"


class PgVectorStore:
    """
    PostgreSQL + pgvector 生产级向量索引存储：
    - 使用原生 vector(dim) 列与 HNSW 余弦距离索引（vector_cosine_ops）
    - 支持实时 upsert 知识库切片与毫秒级数据库侧 <=> 相似度检索
    """

    def __init__(self, dim: int = 384) -> None:
        self.dim = dim

    async def ensure_schema(self) -> None:
        if not settings.is_postgres:
            return
        async with engine.begin() as conn:
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            await conn.execute(
                text(
                    f"""
                    CREATE TABLE IF NOT EXISTS kb_chunks_vec (
                        chunk_id TEXT PRIMARY KEY,
                        doc_id TEXT NOT NULL,
                        platform TEXT NOT NULL DEFAULT 'common',
                        doc_title TEXT NOT NULL,
                        section_title TEXT NOT NULL,
                        content TEXT NOT NULL,
                        embedding vector({self.dim}) NOT NULL
                    )
                    """
                )
            )
            await conn.execute(
                text(
                    """
                    ALTER TABLE kb_chunks_vec
                    ADD COLUMN IF NOT EXISTS platform TEXT NOT NULL DEFAULT 'common'
                    """
                )
            )
            await conn.execute(
                text(
                    """
                    CREATE INDEX IF NOT EXISTS idx_kb_chunks_vec_platform
                    ON kb_chunks_vec (platform)
                    """
                )
            )
            await conn.execute(
                text(
                    """
                    CREATE INDEX IF NOT EXISTS idx_kb_chunks_vec_hnsw
                    ON kb_chunks_vec USING hnsw (embedding vector_cosine_ops)
                    """
                )
            )

    async def sync_chunks(self, chunks: list[Chunk], vectors: list[list[float]]) -> int:
        if not settings.is_postgres:
            return 0
        await self.ensure_schema()
        async with engine.begin() as conn:
            await conn.execute(text("TRUNCATE TABLE kb_chunks_vec"))
            stmt = text(
                """
                INSERT INTO kb_chunks_vec (chunk_id, doc_id, platform, doc_title, section_title, content, embedding)
                VALUES (:chunk_id, :doc_id, :platform, :doc_title, :section_title, :content, CAST(:embedding AS vector))
                """
            )
            for chunk, vec in zip(chunks, vectors):
                await conn.execute(
                    stmt,
                    {
                        "chunk_id": chunk.chunk_id,
                        "doc_id": chunk.doc_id,
                        "platform": chunk.platform or "common",
                        "doc_title": chunk.doc_title,
                        "section_title": chunk.section_title,
                        "content": chunk.content,
                        "embedding": _vec_literal(vec),
                    },
                )
        return len(chunks)

    async def vector_search(
        self,
        query_vec: list[float],
        top_k: int = 12,
        platforms: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """在 PostgreSQL 侧利用 HNSW 索引执行原生余弦相似度检索（支持按 platform 强过滤）。"""
        if not settings.is_postgres:
            return []
        if platforms:
            stmt = text(
                """
                SELECT chunk_id, doc_id, platform, doc_title, section_title, content,
                       1 - (embedding <=> CAST(:qvec AS vector)) AS cosine_sim
                FROM kb_chunks_vec
                WHERE platform = ANY(:platforms)
                ORDER BY embedding <=> CAST(:qvec AS vector)
                LIMIT :top_k
                """
            )
            params: dict[str, Any] = {
                "qvec": _vec_literal(query_vec),
                "top_k": top_k,
                "platforms": list(platforms),
            }
        else:
            stmt = text(
                """
                SELECT chunk_id, doc_id, platform, doc_title, section_title, content,
                       1 - (embedding <=> CAST(:qvec AS vector)) AS cosine_sim
                FROM kb_chunks_vec
                ORDER BY embedding <=> CAST(:qvec AS vector)
                LIMIT :top_k
                """
            )
            params = {"qvec": _vec_literal(query_vec), "top_k": top_k}
        async with engine.connect() as conn:
            rows = (await conn.execute(stmt, params)).mappings().all()
        return [dict(r) for r in rows]
