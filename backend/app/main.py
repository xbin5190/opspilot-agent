from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from app.config import settings
from app.rag.qa import RAGQAService
from app.rag.retriever import HybridRetriever

app = FastAPI(title="OpsPilot API (Milestone 1)", version="0.1.0")

retriever = HybridRetriever(kb_dir=settings.kb_dir)
qa_service = RAGQAService(retriever=retriever)


class RAGQueryRequest(BaseModel):
    query: str = Field(..., min_length=1, description="用户查询问题")
    top_k: int = Field(default=3, ge=1, le=8, description="召回片段数量")
    mode: str = Field(default="hybrid", pattern="^(bm25|vector|hybrid)$", description="检索模式")


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "milestone": "M1",
        "kb_chunks": len(retriever.chunks),
        "embedding_provider": settings.embedding_provider,
        "fast_llm_model": settings.fast_llm_model,
    }


@app.post("/api/rag/query")
async def rag_query(req: RAGQueryRequest):
    try:
        res = await qa_service.answer(query=req.query, top_k=req.top_k, mode=req.mode)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return {
        "query": res.query,
        "answer": res.answer,
        "refused": res.refused,
        "citations": res.citations,
        "invalid_citations": res.invalid_citations,
        "model": res.model,
        "latency_ms": res.latency_ms,
        "retrieved_chunks": [
            {
                "chunk_id": item.chunk.chunk_id,
                "section_title": item.chunk.section_title,
                "score": round(item.score, 4),
                "bm25_score": round(item.bm25_score, 4),
                "vector_score": round(item.vector_score, 4),
            }
            for item in res.retrieved
        ],
    }
