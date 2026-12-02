import argparse
import asyncio
import json

from app.config import PROJECT_ROOT, settings
from app.rag.qa import RAGQAService
from app.rag.retriever import HybridRetriever

EVAL_FILE = PROJECT_ROOT / "data" / "eval" / "rag_eval_set.json"


def run_retrieval_eval() -> None:
    retriever = HybridRetriever(kb_dir=settings.kb_dir)
    dataset = json.loads(EVAL_FILE.read_text(encoding="utf-8"))
    answerable = [row for row in dataset if row["answerable"]]

    print(f"=== OpsPilot M1 检索命中率评测（知识库切片数: {len(retriever.chunks)}，可答样本数: {len(answerable)}）===")
    print(f"Embedding Provider: {settings.embedding_provider}\n")
    print(f"{'模式':<10} | {'Doc@1':<8} | {'Doc@3':<8} | {'Doc@5':<8} | {'证据@3':<8} | {'证据@5':<8}")
    print("-" * 66)

    for mode in ("bm25", "vector", "hybrid"):
        doc_at_1 = 0
        doc_at_3 = 0
        doc_at_5 = 0
        ev_at_3 = 0
        ev_at_5 = 0

        for row in answerable:
            hits = retriever.search(row["query"], top_k=5, mode=mode)
            hit_docs = [h.chunk.doc_id for h in hits]
            expected_doc = row["expected_doc"]
            expected_kws = row["expected_keywords"]

            if hit_docs[:1] and hit_docs[0] == expected_doc:
                doc_at_1 += 1
            if expected_doc in hit_docs[:3]:
                doc_at_3 += 1
            if expected_doc in hit_docs[:5]:
                doc_at_5 += 1

            text_top3 = "\n".join(h.chunk.content for h in hits[:3])
            text_top5 = "\n".join(h.chunk.content for h in hits[:5])
            if all(kw in text_top3 for kw in expected_kws):
                ev_at_3 += 1
            if all(kw in text_top5 for kw in expected_kws):
                ev_at_5 += 1

        total = len(answerable)
        print(
            f"{mode:<10} | "
            f"{doc_at_1}/{total} ({doc_at_1/total*100:5.1f}%) | "
            f"{doc_at_3}/{total} ({doc_at_3/total*100:5.1f}%) | "
            f"{doc_at_5}/{total} ({doc_at_5/total*100:5.1f}%) | "
            f"{ev_at_3}/{total} ({ev_at_3/total*100:5.1f}%) | "
            f"{ev_at_5}/{total} ({ev_at_5/total*100:5.1f}%)"
        )

    # 额外展示 2 条拒答题的最高检索得分，验证拒答门控阈值合理性
    unanswerable = [row for row in dataset if not row["answerable"]]
    print("\n=== 知识库外拒答题检索分值检测 ===")
    for row in unanswerable:
        top1 = retriever.search(row["query"], top_k=1, mode="hybrid")[0]
        print(
            f"  - [{row['id']}] {row['query']}\n"
            f"    Top1={top1.chunk.chunk_id} | bm25={top1.bm25_score:.3f} | vec={top1.vector_score:.3f}"
        )


async def run_qa_demo() -> None:
    retriever = HybridRetriever(kb_dir=settings.kb_dir)
    qa = RAGQAService(retriever=retriever)
    dataset = json.loads(EVAL_FILE.read_text(encoding="utf-8"))

    # 选取 3 条典型政策/对账题 + 2 条知识库外拒答题做真实端到端验证
    target_ids = {"Q03", "Q06", "Q14", "Q17", "Q18"}
    samples = [row for row in dataset if row["id"] in target_ids]

    print("=== OpsPilot M1 强制溯源问答与拒答实测 ===")
    valid_citation_cases = 0
    answerable_cases = 0
    correct_refusal_cases = 0
    unanswerable_cases = 0

    for row in samples:
        res = await qa.answer(query=row["query"], top_k=3, mode="hybrid")
        print(f"\n[{row['id']}] 问：{row['query']}")
        print(f"模型：{res.model} | 耗时：{res.latency_ms} ms | 是否拒答：{res.refused}")
        print(f"有效引用：{res.citations} | 非法引用：{res.invalid_citations}")
        print(f"答：{res.answer}")

        if row["answerable"]:
            answerable_cases += 1
            if (not res.refused) and len(res.citations) >= 1 and len(res.invalid_citations) == 0:
                valid_citation_cases += 1
        else:
            unanswerable_cases += 1
            if res.refused:
                correct_refusal_cases += 1

    print("\n=== 端到端实测汇总 ===")
    print(f"  - 可答题溯源合规率：{valid_citation_cases}/{answerable_cases}")
    print(f"  - 知识库外正确拒答率：{correct_refusal_cases}/{unanswerable_cases}")


def run_api_smoke() -> None:
    from fastapi.testclient import TestClient
    from app.main import app

    client = TestClient(app)
    r_health = client.get("/health")
    r_query = client.post("/api/rag/query", json={"query": "单笔退款超过多少元必须人工审批？", "top_k": 3})
    print(f"GET /health -> {r_health.status_code} {r_health.json()}")
    body = r_query.json()
    print(
        f"POST /api/rag/query -> {r_query.status_code} "
        f"model={body.get('model')} refused={body.get('refused')} "
        f"citations={body.get('citations')} invalid_citations={body.get('invalid_citations')}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="OpsPilot M1 RAG 评测与问答实测工具")
    parser.add_argument("--mode", choices=["retrieval", "qa", "api"], default="retrieval")
    args = parser.parse_args()

    if args.mode == "retrieval":
        run_retrieval_eval()
    elif args.mode == "api":
        run_api_smoke()
    else:
        asyncio.run(run_qa_demo())


if __name__ == "__main__":
    main()
