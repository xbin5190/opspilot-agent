from dataclasses import dataclass
import math
import time
import httpx

from app.config import settings
from app.config_center import merchant_config_center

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
    circuit_breaker_tripped: bool = False


def _is_usable_api_key(key: str) -> bool:
    cleaned = (key or "").strip()
    return bool(cleaned) and not cleaned.startswith("your_") and "api_key_here" not in cleaned


def estimate_cost_cny(tier_key: str, prompt_tokens: int, completion_tokens: int) -> float:
    in_price, out_price = TIER_PRICING_CNY_PER_1M.get(tier_key, TIER_PRICING_CNY_PER_1M["fast"])
    cost = (prompt_tokens * in_price + completion_tokens * out_price) / 1_000_000.0
    return round(cost, 6)


class ModelRouter:
    """
    v2 双模型分层路由器 + 轻量熔断降级（Circuit Breaker）：
    - fast 档：日常意图规划、工具选择、低成本高频调用
    - strong 档：结构化校验失败后的疑难自纠错兜底、复杂推理
    - 熔断机制：若某档位连续失败达到阈值（默认 2 次），打开 30s 熔断窗口，自动毫秒级切备用档位。
    """

    def __init__(self, failure_threshold: int = 2, cooldown_sec: float = 30.0) -> None:
        self.failure_threshold = failure_threshold
        self.cooldown_sec = cooldown_sec
        self._failures: dict[str, int] = {"fast": 0, "strong": 0}
        self._open_until: dict[str, float] = {"fast": 0.0, "strong": 0.0}

    def get_circuit_status(self) -> dict[str, dict[str, object]]:
        now = time.monotonic()
        return {
            tier: {
                "state": "OPEN" if now < self._open_until[tier] else "CLOSED",
                "consecutive_failures": self._failures[tier],
                "cooldown_remaining_sec": round(max(0.0, self._open_until[tier] - now), 1),
            }
            for tier in ("fast", "strong")
        }

    def reset_circuit(self) -> None:
        self._failures = {"fast": 0, "strong": 0}
        self._open_until = {"fast": 0.0, "strong": 0.0}

    def _is_circuit_open(self, tier: str) -> bool:
        return time.monotonic() < self._open_until.get(tier, 0.0)

    def _record_success(self, tier: str) -> None:
        self._failures[tier] = 0
        self._open_until[tier] = 0.0

    def _record_failure(self, tier: str) -> bool:
        self._failures[tier] = self._failures.get(tier, 0) + 1
        if self._failures[tier] >= self.failure_threshold:
            self._open_until[tier] = time.monotonic() + self.cooldown_sec
            return True
        return False

    def _raw_endpoint(self, tier: str) -> tuple[str, str, str] | None:
        override = merchant_config_center.get_llm_override(tier)
        if tier == "strong":
            api_key = override.get("api_key") or settings.strong_llm_api_key
            base_url = override.get("base_url") or settings.strong_llm_base_url
            model = override.get("model") or settings.strong_llm_model
            if _is_usable_api_key(api_key):
                return (base_url.rstrip("/"), api_key, model)
            return None
        if tier == "fast":
            api_key = override.get("api_key") or settings.fast_llm_api_key
            base_url = override.get("base_url") or settings.fast_llm_base_url
            model = override.get("model") or settings.fast_llm_model
            if _is_usable_api_key(api_key):
                return (base_url.rstrip("/"), api_key, model)
        return None

    def resolve_endpoint(self, tier: str = "fast") -> tuple[str, str, str, str, bool, bool]:
        requested = "strong" if tier == "strong" else "fast"
        alternate = "fast" if requested == "strong" else "strong"

        primary_ep = self._raw_endpoint(requested)
        alt_ep = self._raw_endpoint(alternate)

        # 1. 若主档位处于熔断打开状态，优先切换可用备用档位
        if self._is_circuit_open(requested) and alt_ep is not None:
            return (*alt_ep, f"{alternate}(circuit_fallback)", True, True)

        # 2. 主档位可用
        if primary_ep is not None:
            return (*primary_ep, requested, False, False)

        # 3. 主档位未配置 Key 时平滑回退备用档位
        if alt_ep is not None:
            return (*alt_ep, f"{alternate}(fallback)", True, False)

        raise RuntimeError("未检测到可用的 FAST_LLM_API_KEY 或 STRONG_LLM_API_KEY，请检查本地 .env。")

    async def _post_completion(
        self,
        base_url: str,
        api_key: str,
        model: str,
        messages: list[dict[str, str]],
        temperature: float,
        timeout: float,
    ) -> tuple[dict, int]:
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
                raise RuntimeError(f"LLM HTTP {resp.status_code}: {resp.text[:240]}")
            data = resp.json()
        latency_ms = int((time.perf_counter() - t0) * 1000)
        return data, latency_ms

    async def chat(
        self,
        messages: list[dict[str, str]],
        tier: str = "fast",
        temperature: float = 0.1,
        timeout: float = 45.0,
    ) -> LLMCallResult:
        requested = "strong" if tier == "strong" else "fast"
        base_url, api_key, model, effective_tier, fallback_used, circuit_tripped = self.resolve_endpoint(requested)

        try:
            data, latency_ms = await self._post_completion(base_url, api_key, model, messages, temperature, timeout)
            base_tier_key = "strong" if effective_tier.startswith("strong") else "fast"
            self._record_success(base_tier_key)
        except Exception as primary_exc:
            base_tier_key = "strong" if effective_tier.startswith("strong") else "fast"
            tripped_now = self._record_failure(base_tier_key)
            alt_tier = "fast" if base_tier_key == "strong" else "strong"
            alt_ep = self._raw_endpoint(alt_tier)
            if alt_ep is None:
                raise primary_exc
            # 主端点故障时立即单次切换备用端点兜底，保障请求不中断
            data, latency_ms = await self._post_completion(*alt_ep, messages, temperature, timeout)
            model = alt_ep[2]
            effective_tier = f"{alt_tier}(failover)"
            fallback_used = True
            circuit_tripped = tripped_now or circuit_tripped

        content = (data["choices"][0]["message"]["content"] or "").strip()
        model_used = data.get("model") or model
        usage = data.get("usage") or {}

        prompt_tokens = int(usage.get("prompt_tokens") or math.ceil(sum(len(m["content"]) for m in messages) / 2))
        completion_tokens = int(usage.get("completion_tokens") or math.ceil(len(content) / 2))
        pricing_tier = "strong" if effective_tier.startswith("strong") else "fast"

        return LLMCallResult(
            content=content,
            requested_tier=requested,
            effective_tier=effective_tier,
            model=model_used,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            estimated_cost_cny=estimate_cost_cny(pricing_tier, prompt_tokens, completion_tokens),
            latency_ms=latency_ms,
            fallback_used=fallback_used,
            circuit_breaker_tripped=circuit_tripped,
        )


model_router = ModelRouter()
