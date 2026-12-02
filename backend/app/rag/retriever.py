from collections import Counter
from dataclasses import dataclass
import logging
import math
from pathlib import Path
import re

import jieba

from app.rag.chunker import Chunk, load_kb_chunks
from app.rag.embeddings import EmbeddingProvider, build_embedding_provider
from app.rag.pgvector_store import PgVectorStore
from app.rag.reranker import BaseReranker, MultiFeatureReranker

# 静默 jieba 启动加载词典日志，保持终端输出整洁
jieba.setLogLevel(logging.WARNING)

STOPWORDS = {
    "的", "了", "是", "在", "和", "与", "或", "及", "对", "为", "由", "按", "将", "若",
    "等", "可", "应", "需", "有", "无", "不", "也", "都", "就", "吗", "呢", "啊", "怎么",
    "什么", "多少", "可以", "是否", "请问", "如何", "哪些", "哪", "一", "个", "种",
}


def tokenize(text: str) -> list[str]:
    """中英文混合分词：中文用 jieba 搜索引擎模式，英文/数字/字段名整体保留。"""
    text_lower = text.lower()
    tokens: list[str] = []

    # 1. 提取英文、数字、字段名（如 payable_amount、200.00、svip）
    for tok in re.findall(r"[a-z0-9_]+(?:\.[0-9]+)?", text_lower):
        if len(tok) >= 2 or tok.isdigit():
            tokens.append(tok)

    # 2. 提取中文段并用 jieba 切词
    for zh_seg in re.findall(r"[\u4e00-\u9fff]+", text_lower):
        for w in jieba.lcut_for_search(zh_seg):
            w = w.strip()
            if len(w) >= 2 and w not in STOPWORDS:
                tokens.append(w)

    return tokens


def cosine_similarity(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


class BM25Index:
    """标准 Okapi BM25 纯 Python 实现（k1=1.5, b=0.75），便于逐行理解与调参。"""

    def __init__(self, corpus_tokens: list[list[str]], k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = k1
        self.b = b
        self.doc_count = len(corpus_tokens)
        self.doc_lens = [len(doc) for doc in corpus_tokens]
        self.avg_dl = (sum(self.doc_lens) / self.doc_count) if self.doc_count else 1.0
        self.doc_freqs: list[Counter[str]] = [Counter(doc) for doc in corpus_tokens]

        df: Counter[str] = Counter()
        for freq in self.doc_freqs:
            for term in freq:
                df[term] += 1

        self.idf: dict[str, float] = {
            term: math.log((self.doc_count - count + 0.5) / (count + 0.5) + 1.0)
            for term, count in df.items()
        }

    def score_all(self, query_tokens: list[str]) -> list[float]:
        scores = [0.0] * self.doc_count
        if not query_tokens or self.doc_count == 0:
            return scores

        for idx, freq in enumerate(self.doc_freqs):
            dl = self.doc_lens[idx]
            score = 0.0
            for term in query_tokens:
                tf = freq.get(term, 0)
                if tf == 0:
                    continue
                idf = self.idf.get(term, 0.0)
                denom = tf + self.k1 * (1.0 - self.b + self.b * dl / self.avg_dl)
                score += idf * (tf * (self.k1 + 1.0) / denom)
            scores[idx] = score
        return scores


@dataclass
class RetrievedChunk:
    chunk: Chunk
    score: float
    bm25_score: float
    vector_score: float
    bm25_rank: int
    vector_rank: int


class HybridRetriever:
    """BM25 关键词检索 + 向量语义检索（内存 / pgvector HNSW）+ RRF 混合融合 + Rerank 精排。"""

    def __init__(
        self,
        kb_dir: Path,
        embedding_provider: EmbeddingProvider | None = None,
        reranker: BaseReranker | None = None,
    ) -> None:
        self.kb_dir = kb_dir
        self.chunks: list[Chunk] = load_kb_chunks(kb_dir)
        self.chunk_by_id: dict[str, Chunk] = {c.chunk_id: c for c in self.chunks}
        self.embedding_provider = embedding_provider or build_embedding_provider()
        self.reranker: BaseReranker = reranker or MultiFeatureReranker()

        corpus_tokens = [tokenize(c.content) for c in self.chunks]
        self.bm25 = BM25Index(corpus_tokens)
        self.vectors = self.embedding_provider.embed_texts([c.content for c in self.chunks])
        self.pgvector_store = PgVectorStore(dim=len(self.vectors[0]) if self.vectors else 384)

    async def sync_to_pgvector(self) -> int:
        """将全部切片与向量同步写入 PostgreSQL kb_chunks_vec（带 HNSW 索引）。"""
        return await self.pgvector_store.sync_chunks(self.chunks, self.vectors)

    def _fuse_and_rank(
        self,
        query: str,
        q_tokens: list[str],
        bm25_scores: list[float],
        vec_scores: list[float],
        top_k: int,
        mode: str,
        rrf_k: int,
    ) -> list[RetrievedChunk]:
        bm25_order = sorted(range(len(self.chunks)), key=lambda i: bm25_scores[i], reverse=True)
        vec_order = sorted(range(len(self.chunks)), key=lambda i: vec_scores[i], reverse=True)

        bm25_ranks = {idx: rank for rank, idx in enumerate(bm25_order, start=1)}
        vec_ranks = {idx: rank for rank, idx in enumerate(vec_order, start=1)}

        results: list[RetrievedChunk] = []
        for idx, chunk in enumerate(self.chunks):
            b_rank = bm25_ranks[idx]
            v_rank = vec_ranks[idx]
            if mode == "bm25":
                final_score = bm25_scores[idx]
            elif mode == "vector":
                final_score = vec_scores[idx]
            else:
                rrf_b = (1.0 / (rrf_k + b_rank)) if bm25_scores[idx] > 0 else 0.0
                rrf_v = (1.0 / (rrf_k + v_rank)) if vec_scores[idx] > 0 else 0.0
                final_score = rrf_b + rrf_v

            results.append(
                RetrievedChunk(
                    chunk=chunk,
                    score=final_score,
                    bm25_score=bm25_scores[idx],
                    vector_score=vec_scores[idx],
                    bm25_rank=b_rank,
                    vector_rank=v_rank,
                )
            )

        results.sort(key=lambda r: r.score, reverse=True)
        if mode == "hybrid_rerank":
            coarse_candidates = results[: max(top_k * 3, 10)]
            return self.reranker.rerank(query=query, candidates=coarse_candidates, query_tokens=q_tokens, top_k=top_k)
        return results[:top_k]

    def search(
        self,
        query: str,
        top_k: int = 3,
        mode: str = "hybrid_rerank",
        rrf_k: int = 60,
    ) -> list[RetrievedChunk]:
        if not self.chunks:
            return []

        q_tokens = tokenize(query)
        bm25_scores = self.bm25.score_all(q_tokens)
        q_vec = self.embedding_provider.embed_query(query)
        vec_scores = [cosine_similarity(q_vec, doc_vec) for doc_vec in self.vectors]
        return self._fuse_and_rank(query, q_tokens, bm25_scores, vec_scores, top_k, mode, rrf_k)

    async def search_with_pgvector(
        self,
        query: str,
        top_k: int = 5,
        mode: str = "hybrid_rerank",
        rrf_k: int = 60,
    ) -> list[RetrievedChunk]:
        """生产级检索：向量通道直接走 PostgreSQL pgvector HNSW (<=>) 索引，结合 BM25 + RRF + Rerank。"""
        if not self.chunks:
            return []

        q_tokens = tokenize(query)
        bm25_scores = self.bm25.score_all(q_tokens)
        q_vec = self.embedding_provider.embed_query(query)
        pg_rows = await self.pgvector_store.vector_search(q_vec, top_k=len(self.chunks))
        pg_sim_map = {row["chunk_id"]: float(row["cosine_sim"]) for row in pg_rows}
        vec_scores = [pg_sim_map.get(c.chunk_id, 0.0) for c in self.chunks]
        return self._fuse_and_rank(query, q_tokens, bm25_scores, vec_scores, top_k, mode, rrf_k)
