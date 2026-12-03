from dataclasses import dataclass
import re
import time
import httpx

from app.config import settings
from app.rag.retriever import HybridRetriever, RetrievedChunk

REFUSAL_TEXT = "知识库中未找到相关依据，无法回答该问题。"
CITATION_PATTERN = re.compile(r"\[([a-zA-Z0-9_\-]+#c\d+)\]")

SYSTEM_PROMPT = """你是 OpsPilot 电商客服与财务对账助手，必须严格遵守以下规则：
1. 只能依据下方【知识库证据】回答问题，绝对禁止使用外部常识编造规则或数字。
2. 你的每一条关键结论末尾都必须用方括号准确标注来源片段 ID，格式严格为 [文档名#片段ID]，例如 [refund_policy#c03]。
3. 只能引用下方证据中真实存在的片段 ID，不得自造 ID。
4. 如果下方证据无法直接回答用户的问题，必须只回复：知识库中未找到相关依据，无法回答该问题。
5. 回答保持简洁、条理清晰、全程中文。"""


@dataclass
class QAResponse:
    query: str
    answer: str
    refused: bool
    citations: list[str]
    invalid_citations: list[str]
    retrieved: list[RetrievedChunk]
    model: str
    latency_ms: int


class RAGQAService:
    """带强制 [来源#片段] 溯源校验与证据不足拒答护栏的问答服务。"""

    def __init__(
        self,
        retriever: HybridRetriever,
        min_bm25_score: float = 1.2,
        min_vector_score: float = 0.22,
    ) -> None:
        self.retriever = retriever
        self.min_bm25_score = min_bm25_score
        self.min_vector_score = min_vector_score

    def _has_sufficient_evidence(self, retrieved: list[RetrievedChunk]) -> bool:
        if not retrieved:
            return False
        best_bm25 = max(r.bm25_score for r in retrieved)
        best_vec = max(r.vector_score for r in retrieved)
        return best_bm25 >= self.min_bm25_score or best_vec >= self.min_vector_score

    async def _call_llm(self, query: str, retrieved: list[RetrievedChunk]) -> tuple[str, str]:
        if not settings.fast_llm_api_key:
            raise RuntimeError("未检测到 FAST_LLM_API_KEY，请检查本地 .env 配置。")

        evidence_blocks = [
            f"[{item.chunk.chunk_id}]\n{item.chunk.content}"
            for item in retrieved
        ]
        user_prompt = (
            "【知识库证据】\n"
            + "\n\n".join(evidence_blocks)
            + f"\n\n【用户问题】\n{query}\n\n请基于上述证据给出带 [来源#片段] 溯源的回答："
        )

        url = f"{settings.fast_llm_base_url.rstrip('/')}/chat/completions"
        headers = {
            "Authorization": f"Bearer {settings.fast_llm_api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": settings.fast_llm_model,
            "temperature": 0.1,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
        }

        async with httpx.AsyncClient(timeout=45.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code >= 400:
                raise RuntimeError(f"LLM 接口返回 HTTP {resp.status_code}: {resp.text[:300]}")
            data = resp.json()

        content = data["choices"][0]["message"]["content"].strip()
        model_used = data.get("model") or settings.fast_llm_model
        return content, model_used

    async def answer(
        self,
        query: str,
        top_k: int = 3,
        mode: str = "hybrid",
        platform: str | None = None,
    ) -> QAResponse:
        t0 = time.perf_counter()
        retrieved = self.retriever.search(query=query, top_k=top_k, mode=mode, platform=platform)

        # 第一道护栏：检索置信度过低时直接确定性拒答，省 Token 且杜绝幻觉
        if not self._has_sufficient_evidence(retrieved):
            latency_ms = int((time.perf_counter() - t0) * 1000)
            return QAResponse(
                query=query,
                answer=REFUSAL_TEXT,
                refused=True,
                citations=[],
                invalid_citations=[],
                retrieved=retrieved,
                model="guardrail:low_retrieval_score",
                latency_ms=latency_ms,
            )

        answer_text, model_used = await self._call_llm(query=query, retrieved=retrieved)
        latency_ms = int((time.perf_counter() - t0) * 1000)

        allowed_ids = {item.chunk.chunk_id for item in retrieved}
        found_ids = list(dict.fromkeys(CITATION_PATTERN.findall(answer_text)))
        valid_ids = [cid for cid in found_ids if cid in allowed_ids]
        invalid_ids = [cid for cid in found_ids if cid not in allowed_ids]

        refused = REFUSAL_TEXT in answer_text or ("未找到相关依据" in answer_text and not valid_ids)

        return QAResponse(
            query=query,
            answer=answer_text,
            refused=refused,
            citations=valid_ids,
            invalid_citations=invalid_ids,
            retrieved=retrieved,
            model=model_used,
            latency_ms=latency_ms,
        )
