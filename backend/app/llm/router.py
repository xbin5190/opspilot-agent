from dataclasses import dataclass
import math
import time
import httpx

from app.config import settings

# 参考估算单价（人民币 / 100 万 Token，用于成本可观测性演示；实际以账单为准）
TIER_PRICING_CNY_PER_1M: dict[str, tuple[float, float]] = {
    "fast": (1.0, 2.0),     # (input_price, output_price)
    "strong": (10.0, 30.0),
}


@dataclass
class LLMCallResult:
    content: str
    requested_tier: str
    effective_tier: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    estimated_cost_cny: float
    latency_ms: int
    fallback_used: bool


def _is_usable_api_key(key: str) -> bool:
    cleaned = (key or "").strip()
    return bool(cleaned) and not cleaned.startswith("your_") and "api_key_here" not in cleaned


def estimate_cost_cny(tier_key: str, prompt_tokens: int, completion_tokens: int) -> float:
    in_price, out_price = TIER_PRICING_CNY_PER_1M.get(tier_key, TIER_PRICING_CNY_PER_1M["fast"])
    cost = (prompt_tokens * in_price + completion_tokens * out_price) / 1_000_000.0
    return round(cost, 6)


class ModelRouter:
    """
    双模型分层路由器：
    - fast 档：日常意图规划、工具选择、低成本高频调用
    - strong 档：结构化校验失败后的疑难自纠错兜底、复杂推理
    若 .env 尚未配置独立 STRONG_LLM_API_KEY，自动平滑回退复用 FAST_LLM_* 并记录 fallback_used=True。
    """

    def resolve_endpoint(self, tier: str = "fast") -> tuple[str, str, str, str, bool]:
        requested = "strong" if tier == "strong" else "fast"
        if requested == "strong":
            if _is_usable_api_key(settings.strong_llm_api_key):
                return (
                    settings.strong_llm_base_url.rstrip("/"),
                    settings.strong_llm_api_key,
                    settings.strong_llm_model,
                    "strong",
                    False,
                )
            # 未配独立 strong key 时降级复用 fast 档，保证本地零阻塞跑通
            if _is_usable_api_key(settings.fast_llm_api_key):
                return (
                    settings.fast_llm_base_url.rstrip("/"),
                    settings.fast_llm_api_key,
                    settings.fast_llm_model,
                    "fast(fallback)",
                    True,
                )
            raise RuntimeError("未检测到可用的 STRONG_LLM_API_KEY 或 FAST_LLM_API_KEY。")

        if _is_usable_api_key(settings.fast_llm_api_key):
            return (
                settings.fast_llm_base_url.rstrip("/"),
                settings.fast_llm_api_key,
                settings.fast_llm_model,
                "fast",
                False,
            )
        raise RuntimeError("未检测到可用的 FAST_LLM_API_KEY，请检查本地 .env。")

    async def chat(
        self,
        messages: list[dict[str, str]],
        tier: str = "fast",
        temperature: float = 0.1,
        timeout: float = 45.0,
    ) -> LLMCallResult:
        base_url, api_key, model, effective_tier, fallback_used = self.resolve_endpoint(tier)
        url = f"{base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": model,
            "temperature": temperature,
            "messages": messages,
        }

        t0 = time.perf_counter()
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code >= 400:
                raise RuntimeError(f"LLM({effective_tier}) HTTP {resp.status_code}: {resp.text[:300]}")
            data = resp.json()
        latency_ms = int((time.perf_counter() - t0) * 1000)

        content = (data["choices"][0]["message"]["content"] or "").strip()
        model_used = data.get("model") or model
        usage = data.get("usage") or {}

        # 若上游未返回 usage，按字符数做兜底估算
        prompt_tokens = int(usage.get("prompt_tokens") or math.ceil(sum(len(m["content"]) for m in messages) / 2))
        completion_tokens = int(usage.get("completion_tokens") or math.ceil(len(content) / 2))
        pricing_tier = "strong" if effective_tier == "strong" else "fast"

        return LLMCallResult(
            content=content,
            requested_tier="strong" if tier == "strong" else "fast",
            effective_tier=effective_tier,
            model=model_used,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            estimated_cost_cny=estimate_cost_cny(pricing_tier, prompt_tokens, completion_tokens),
            latency_ms=latency_ms,
            fallback_used=fallback_used,
        )


model_router = ModelRouter()
