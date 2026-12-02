import asyncio
import json

from app.config import PROJECT_ROOT, settings
from app.rag.retriever import HybridRetriever

HARD_SET_FILE = PROJECT_ROOT / "data" / "eval" / "rag_v2_hard_set.json"


async def run_v2_retrieval_benchmark() -> None:
    retriever = HybridRetriever(kb_dir=settings.kb_dir)
    synced = await retriever.sync_to_pgvector()
    dataset = json.loads(HARD_SET_FILE.read_text(encoding="utf-8"))

    print(
        f"=== Step 4.3 四路检索对比评测（PostgreSQL pgvector HNSW | 总切片: {len(retriever.chunks)} | 难样本: {len(dataset)}）==="
    )
    print(f"已同步至 PostgreSQL kb_chunks_vec (HNSW): {synced} 条 | Embedding: {settings.embedding_provider}\n")
    print(f"{'检索模式':<16} | {'Chunk@1':<15} | {'Chunk@3':<15} | {'Chunk@5':<15} | {'MRR@5':<8}")
    print("-" * 78)

    modes = [
        ("bm25", "BM25"),
        ("vector", "pgvector(HNSW)"),
        ("hybrid", "Hybrid(RRF)"),
        ("hybrid_rerank", "Hybrid+Rerank"),
    ]

    for mode_key, label in modes:
        hit1 = 0
        hit3 = 0
        hit5 = 0
        rr_sum = 0.0

        for row in dataset:
            hits = await retriever.search_with_pgvector(row["query"], top_k=5, mode=mode_key)
            hit_ids = [h.chunk.chunk_id for h in hits]
            expected = row["expected_chunk"]

            if hit_ids[:1] and hit_ids[0] == expected:
                hit1 += 1
            if expected in hit_ids[:3]:
                hit3 += 1
            if expected in hit_ids[:5]:
                hit5 += 1
                rank = hit_ids[:5].index(expected) + 1
                rr_sum += 1.0 / rank

        n = len(dataset)
        print(
            f"{label:<16} | "
            f"{hit1:2d}/{n} ({hit1/n*100:5.1f}%)   | "
            f"{hit3:2d}/{n} ({hit3/n*100:5.1f}%)   | "
            f"{hit5:2d}/{n} ({hit5/n*100:5.1f}%)   | "
            f"{rr_sum/n:.4f}"
        )


if __name__ == "__main__":
    asyncio.run(run_v2_retrieval_benchmark())
