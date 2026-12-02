from abc import ABC, abstractmethod
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.rag.retriever import RetrievedChunk


class BaseReranker(ABC):
    """精排 Reranker 抽象接口（可无缝切换至外部 Cross-Encoder API，如 BGE-Reranker / Cohere）。"""

    @abstractmethod
    def rerank(
        self,
        query: str,
        candidates: list["RetrievedChunk"],
        query_tokens: list[str],
        top_k: int,
    ) -> list["RetrievedChunk"]:
        raise NotImplementedError


class MultiFeatureReranker(BaseReranker):
    """
    轻量多特征交叉精排器（纯 Python 零额外推理延迟，专门消除长知识库中的 Hard Negatives）：
    综合 4 维细粒度交互信号：
    1. 章节标题对齐分（Query 核心词精准命中 section_title，过滤仅正文顺带提及的干扰条款）
    2. 实体/数值精确匹配分（如 48 小时、15 美元、35 元、T+14、1000 元、Chargeback）
    3. 词元覆盖率与中文 2-gram 短语共现分（刻画局部语义紧凑度）
    4. 粗排 RRF 融合先验分
    """

    def _extract_entities(self, text: str) -> set[str]:
        low = text.lower()
        nums = set(re.findall(r"\d+(?:\.\d+)?%?", low))
        eng = set(re.findall(r"[a-z][a-z0-9_+\-]{1,}", low))
        return nums | eng

    def _char_bigrams(self, text: str) -> set[str]:
        zh = "".join(re.findall(r"[\u4e00-\u9fff]", text))
        if len(zh) < 2:
            return set()
        return {zh[i : i + 2] for i in range(len(zh) - 1)}

    def rerank(
        self,
        query: str,
        candidates: list["RetrievedChunk"],
        query_tokens: list[str],
        top_k: int,
    ) -> list["RetrievedChunk"]:
        if not candidates:
            return []

        q_tok_set = set(query_tokens)
        q_entities = self._extract_entities(query)
        q_bigrams = self._char_bigrams(query)

        max_rrf = max((c.score for c in candidates), default=1.0) or 1.0
        rescored: list[tuple[float, "RetrievedChunk"]] = []

        for cand in candidates:
            sec_title = cand.chunk.section_title.lower()
            content_low = cand.chunk.content.lower()

            # 1. 章节标题命中覆盖率（高区分度）
            title_hits = sum(1 for t in q_tok_set if t in sec_title)
            title_score = (title_hits / max(1, len(q_tok_set)))

            # 2. 精确数字与专有英文实体对齐
            if q_entities:
                ent_hits = sum(1 for e in q_entities if e in content_low)
                entity_score = ent_hits / len(q_entities)
            else:
                entity_score = 0.0

            # 3. 词元覆盖率 + 中文短语 2-gram 共现
            tok_cov = sum(1 for t in q_tok_set if t in content_low) / max(1, len(q_tok_set))
            c_bigrams = self._char_bigrams(cand.chunk.content)
            bigram_cov = (len(q_bigrams & c_bigrams) / max(1, len(q_bigrams))) if q_bigrams else 0.0

            # 4. 归一化粗排 RRF 分
            rrf_norm = cand.score / max_rrf

            final_score = (
                0.35 * title_score
                + 0.20 * entity_score
                + 0.20 * tok_cov
                + 0.15 * bigram_cov
                + 0.10 * rrf_norm
            )
            cand.score = round(final_score, 6)
            rescored.append((final_score, cand))

        rescored.sort(key=lambda pair: pair[0], reverse=True)
        return [pair[1] for pair in rescored[:top_k]]
