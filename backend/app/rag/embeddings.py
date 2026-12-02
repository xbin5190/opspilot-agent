from abc import ABC, abstractmethod
import hashlib
import math
import re
import httpx

from app.config import settings


class EmbeddingProvider(ABC):
    """向量模型抽象层：默认本地零费用实现，可零代码改动切换至外部 Embedding API。"""

    @abstractmethod
    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        raise NotImplementedError

    def embed_query(self, text: str) -> list[float]:
        return self.embed_texts([text])[0]


class LocalHashEmbedding(EmbeddingProvider):
    """
    轻量本地特征哈希向量（0 API 费用、纯 Python、无 C 扩展依赖）。
    融合字符 2-gram/3-gram 与英文数字词元，捕获子串与短语重叠特征，作为混合检索的本地向量基线。
    """

    def __init__(self, dim: int = 384) -> None:
        self.dim = dim

    def _extract_features(self, text: str) -> list[str]:
        normalized = re.sub(r"\s+", " ", text.lower()).strip()
        feats: list[str] = []

        # 1. 英文/数字/下划线标识符（保留字段名、金额、型号等）
        feats.extend(re.findall(r"[a-z0-9_]+(?:\.[0-9]+)?", normalized))

        # 2. 中文字符 2-gram 与 3-gram（无需依赖外部词典，对口语改写更鲁棒）
        zh_only = "".join(re.findall(r"[\u4e00-\u9fff]", normalized))
        for n in (2, 3):
            if len(zh_only) >= n:
                feats.extend(zh_only[i : i + n] for i in range(len(zh_only) - n + 1))

        return feats

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            vec = [0.0] * self.dim
            for feat in self._extract_features(text):
                digest = hashlib.md5(feat.encode("utf-8")).digest()
                bucket = int.from_bytes(digest[:4], "little") % self.dim
                sign = 1.0 if (digest[4] & 1) == 0 else -1.0
                vec[bucket] += sign

            norm = math.sqrt(sum(v * v for v in vec))
            if norm > 0:
                vec = [v / norm for v in vec]
            vectors.append(vec)
        return vectors


class OpenAICompatibleEmbedding(EmbeddingProvider):
    """兼容 OpenAI / Gemini OpenAI 兼容端点的远程 Embedding 实现。"""

    def __init__(self, base_url: str, api_key: str, model: str, timeout: float = 30.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if not self.api_key:
            raise ValueError("EMBEDDING_PROVIDER=openai_compatible 时必须配置 EMBEDDING_API_KEY")
        url = f"{self.base_url}/embeddings"
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        payload = {"model": self.model, "input": texts}
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()["data"]
        data.sort(key=lambda item: item["index"])
        return [item["embedding"] for item in data]


def build_embedding_provider() -> EmbeddingProvider:
    if settings.embedding_provider.lower() == "openai_compatible":
        return OpenAICompatibleEmbedding(
            base_url=settings.embedding_base_url,
            api_key=settings.embedding_api_key,
            model=settings.embedding_model,
        )
    return LocalHashEmbedding(dim=384)
