import asyncio
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
import json
from typing import Any
import uuid

from sqlalchemy import select

from app.config import settings
from app.db.models import MerchantConfig, ProhibitedWordRule
from app.db.session import AsyncSessionLocal

SUPPORTED_PLATFORMS: tuple[str, ...] = ("taobao", "pdd", "douyin")
KB_PLATFORMS: tuple[str, ...] = ("taobao", "pdd", "douyin", "common")
RUN_MODES: tuple[str, ...] = ("auto", "copilot", "emergency_stop")

PLATFORM_META: dict[str, dict[str, str]] = {
    "taobao": {
        "code": "taobao",
        "name": "淘宝 / 天猫",
        "channel_name": "千牛客服",
        "rule_center_url": "https://rulechannel.taobao.com/",
    },
    "pdd": {
        "code": "pdd",
        "name": "拼多多",
        "channel_name": "拼多多商家客服",
        "rule_center_url": "https://rule.pinduoduo.com/",
    },
    "douyin": {
        "code": "douyin",
        "name": "抖音电商 / 抖店",
        "channel_name": "飞鸽客服",
        "rule_center_url": "https://school.jinritemai.com/",
    },
    "common": {
        "code": "common",
        "name": "全平台通用底座",
        "channel_name": "通用规范",
        "rule_center_url": "",
    },
}

DEFAULT_PLATFORM_PERSONAS: dict[str, dict[str, str]] = {
    "taobao": {
        "greeting": "亲",
        "tone_name": "亲切干练（千牛标准）",
        "style_prompt": "像熟练的淘宝资深客服一样自然对话，可适度用“亲”，先给结论再给处理办法，每句简短口语化，禁止公文腔和 Markdown 符号。",
        "closing": "有任何问题随时喊我哈~",
    },
    "pdd": {
        "greeting": "您好",
        "tone_name": "直白高效（拼多多直给风）",
        "style_prompt": "少客套、直奔主题，第一句直接给结果或处理方案，用大白话短句回复，避免冗长解释和 Markdown 符号。",
        "closing": "您看这样处理可以吗？",
    },
    "douyin": {
        "greeting": "宝子",
        "tone_name": "热情利落（抖店飞鸽风）",
        "style_prompt": "贴合直播间售后节奏，热情利落有温度，可适度称呼“宝子”或“亲”，直接讲清退换/赔付步骤，不发长篇公文和 Markdown 符号。",
        "closing": "这边马上帮您跟进处理！",
    },
}

DEFAULT_PROHIBITED_WORD_SEEDS: list[dict[str, str]] = [
    # --- 全平台通用红线（站外导流 / 好评返现 / 广告法极限词）---
    {
        "rule_id": "PW-COMMON-001",
        "platform": "common",
        "keyword": "加微信",
        "match_type": "substring",
        "category": "OFF_PLATFORM_TRAFFIC",
        "severity": "BLOCK",
        "replacement_hint": "引导买家在平台官方聊天窗内沟通处理，严禁提及微信/V信。",
    },
    {
        "rule_id": "PW-COMMON-002",
        "platform": "common",
        "keyword": "私下转账",
        "match_type": "substring",
        "category": "OFF_PLATFORM_TRAFFIC",
        "severity": "BLOCK",
        "replacement_hint": "所有退款与赔付必须通过平台官方售后通道原路退回。",
    },
    {
        "rule_id": "PW-COMMON-003",
        "platform": "common",
        "keyword": "好评返现",
        "match_type": "substring",
        "category": "REBATE_INDUCEMENT",
        "severity": "BLOCK",
        "replacement_hint": "严禁以返现、红包诱导买家修改或给予好评。",
    },
    {
        "rule_id": "PW-COMMON-004",
        "platform": "common",
        "keyword": "五星返现",
        "match_type": "substring",
        "category": "REBATE_INDUCEMENT",
        "severity": "BLOCK",
        "replacement_hint": "严禁以全五星返现或返红包诱导评价。",
    },
    {
        "rule_id": "PW-COMMON-005",
        "platform": "common",
        "keyword": "好评免单",
        "match_type": "substring",
        "category": "REBATE_INDUCEMENT",
        "severity": "BLOCK",
        "replacement_hint": "严禁以好评免单利诱买家评价。",
    },
    {
        "rule_id": "PW-COMMON-006",
        "platform": "common",
        "keyword": "扫码领红包",
        "match_type": "substring",
        "category": "OFF_PLATFORM_TRAFFIC",
        "severity": "BLOCK",
        "replacement_hint": "严禁引导买家扫描站外二维码领取红包或返现。",
    },
    {
        "rule_id": "PW-COMMON-007",
        "platform": "common",
        "keyword": r"(?:加|联系|发|扫).{0,5}(?:微信|v信|vx|wx|企鹅|qq)",
        "match_type": "regex",
        "category": "OFF_PLATFORM_TRAFFIC",
        "severity": "BLOCK",
        "replacement_hint": "识别站外社交账号变体引流（微信/VX/WX/QQ），严禁引导脱离官方聊天窗。",
    },
    {
        "rule_id": "PW-COMMON-008",
        "platform": "common",
        "keyword": r"(?<!\d)1[3-9]\d{9}(?!\d)",
        "match_type": "regex",
        "category": "OFF_PLATFORM_TRAFFIC",
        "severity": "REWRITE",
        "replacement_hint": "出站回复禁止发送个人手机号，自动脱敏并引导走官方客服通道。",
    },
    {
        "rule_id": "PW-COMMON-009",
        "platform": "common",
        "keyword": r"(?:全网最低|绝对第一|国家级最佳|百分百有效)",
        "match_type": "regex",
        "category": "PROHIBITED_CLAIM",
        "severity": "REWRITE",
        "replacement_hint": "规避广告法极限违禁词，改为客观描述商品特性与性价比。",
    },
    # --- 淘宝 / 天猫专属红线 ---
    {
        "rule_id": "PW-TAOBAO-001",
        "platform": "taobao",
        "keyword": "支付宝直接转",
        "match_type": "substring",
        "category": "OFF_PLATFORM_TRAFFIC",
        "severity": "BLOCK",
        "replacement_hint": "请使用淘宝/天猫官方售后退款或官方小额打款工具，禁止站外转账。",
    },
    {
        "rule_id": "PW-TAOBAO-002",
        "platform": "taobao",
        "keyword": "改好评",
        "match_type": "substring",
        "category": "REBATE_INDUCEMENT",
        "severity": "BLOCK",
        "replacement_hint": "禁止在千牛/旺旺以利益诱导买家修改好评。",
    },
    {
        "rule_id": "PW-TAOBAO-003",
        "platform": "taobao",
        "keyword": "线下交易",
        "match_type": "substring",
        "category": "OFF_PLATFORM_TRAFFIC",
        "severity": "BLOCK",
        "replacement_hint": "禁止任何形式的线下交易引导，以免触发危及交易安全扣分。",
    },
    # --- 拼多多专属红线 ---
    {
        "rule_id": "PW-PDD-001",
        "platform": "pdd",
        "keyword": "加V",
        "match_type": "substring",
        "category": "OFF_PLATFORM_TRAFFIC",
        "severity": "BLOCK",
        "replacement_hint": "拼多多严查站外导流，禁止任何形式的加V/微信号/二维码引导。",
    },
    {
        "rule_id": "PW-PDD-002",
        "platform": "pdd",
        "keyword": "发收款码",
        "match_type": "substring",
        "category": "OFF_PLATFORM_TRAFFIC",
        "severity": "BLOCK",
        "replacement_hint": "拼多多严禁非官方收付款渠道，退款/补差仅走平台官方工具。",
    },
    {
        "rule_id": "PW-PDD-003",
        "platform": "pdd",
        "keyword": "去淘宝",
        "match_type": "substring",
        "category": "OFF_PLATFORM_TRAFFIC",
        "severity": "BLOCK",
        "replacement_hint": "拼多多聊天窗严禁引导买家跳转第三方电商平台。",
    },
    # --- 抖音电商 / 抖店专属红线 ---
    {
        "rule_id": "PW-DOUYIN-001",
        "platform": "douyin",
        "keyword": "加微",
        "match_type": "substring",
        "category": "OFF_PLATFORM_TRAFFIC",
        "severity": "BLOCK",
        "replacement_hint": "抖店飞鸽严禁站外引流，所有售后凭证仅在飞鸽窗口核对。",
    },
    {
        "rule_id": "PW-DOUYIN-002",
        "platform": "douyin",
        "keyword": "私信我",
        "match_type": "substring",
        "category": "OFF_PLATFORM_TRAFFIC",
        "severity": "REWRITE",
        "replacement_hint": "抖店禁止含糊“私信”诱导第三方，须明确说明在官方飞鸽客服窗口沟通。",
    },
    {
        "rule_id": "PW-DOUYIN-003",
        "platform": "douyin",
        "keyword": "站外下单",
        "match_type": "substring",
        "category": "OFF_PLATFORM_TRAFFIC",
        "severity": "BLOCK",
        "replacement_hint": "抖店严禁引导私下交易或站外下单，避免封禁飞鸽账号或清退店铺。",
    },
]


def _mask_api_key(key: str) -> str:
    cleaned = (key or "").strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 8:
        return "****"
    return f"{cleaned[:3]}****{cleaned[-4:]}"


def normalize_platform(platform: str | None, allow_common: bool = False) -> str:
    cleaned = (platform or "").strip().lower()
    allowed = KB_PLATFORMS if allow_common else SUPPORTED_PLATFORMS
    if cleaned in allowed:
        return cleaned
    return "common" if allow_common else "taobao"


@dataclass
class MerchantRuntimeConfig:
    merchant_id: str = "default"
    shop_name: str = "OpsPilot 示范旗舰店"
    active_platform: str = "taobao"
    run_mode: str = "auto"
    high_risk_refund_threshold: float = field(default_factory=lambda: settings.high_risk_refund_threshold)
    daily_token_budget: int = field(default_factory=lambda: settings.daily_token_budget)
    enable_prohibited_word_guard: bool = True
    enable_emotion_escalation: bool = True
    platform_personas: dict[str, dict[str, str]] = field(
        default_factory=lambda: deepcopy(DEFAULT_PLATFORM_PERSONAS)
    )
    llm_override: dict[str, dict[str, str]] = field(default_factory=dict)
    config_version: int = 1
    updated_at: str = field(default_factory=lambda: datetime.now().isoformat(sep=" ", timespec="seconds"))

    def to_public_dict(self) -> dict[str, Any]:
        """返回给前端/API 的安全脱敏配置（绝不回显明文 API Key）。"""
        safe_llm: dict[str, dict[str, Any]] = {}
        for tier in ("fast", "strong"):
            tier_cfg = self.llm_override.get(tier) or {}
            raw_key = str(tier_cfg.get("api_key") or "").strip()
            env_base = settings.strong_llm_base_url if tier == "strong" else settings.fast_llm_base_url
            env_model = settings.strong_llm_model if tier == "strong" else settings.fast_llm_model
            env_key = settings.strong_llm_api_key if tier == "strong" else settings.fast_llm_api_key
            safe_llm[tier] = {
                "base_url": str(tier_cfg.get("base_url") or ""),
                "model": str(tier_cfg.get("model") or ""),
                "has_override_api_key": bool(raw_key),
                "override_api_key_masked": _mask_api_key(raw_key),
                "effective_base_url": str(tier_cfg.get("base_url") or env_base),
                "effective_model": str(tier_cfg.get("model") or env_model),
                "has_effective_api_key": bool(raw_key or (env_key and not env_key.startswith("your_"))),
            }

        return {
            "merchant_id": self.merchant_id,
            "shop_name": self.shop_name,
            "active_platform": self.active_platform,
            "run_mode": self.run_mode,
            "high_risk_refund_threshold": self.high_risk_refund_threshold,
            "daily_token_budget": self.daily_token_budget,
            "enable_prohibited_word_guard": self.enable_prohibited_word_guard,
            "enable_emotion_escalation": self.enable_emotion_escalation,
            "platform_personas": deepcopy(self.platform_personas),
            "llm_override": safe_llm,
            "config_version": self.config_version,
            "updated_at": self.updated_at,
            "supported_platforms": [PLATFORM_META[p] for p in SUPPORTED_PLATFORMS],
            "run_modes": list(RUN_MODES),
        }


class MerchantConfigCenter:
    """商家动态配置热加载中心：数据库持久化 + 内存原子快照，改完立即对后续请求生效，无需重启。"""

    def __init__(self) -> None:
        self._config: MerchantRuntimeConfig = MerchantRuntimeConfig()
        self._prohibited_words: list[dict[str, Any]] = []
        self._lock = asyncio.Lock()
        self._loaded = False

    def get_config(self) -> MerchantRuntimeConfig:
        return self._config

    def get_persona(self, platform: str | None = None) -> dict[str, str]:
        plat = normalize_platform(platform or self._config.active_platform)
        merged = deepcopy(DEFAULT_PLATFORM_PERSONAS.get(plat, DEFAULT_PLATFORM_PERSONAS["taobao"]))
        override = self._config.platform_personas.get(plat)
        if isinstance(override, dict):
            merged.update({k: str(v) for k, v in override.items() if v is not None})
        return merged

    def get_llm_override(self, tier: str) -> dict[str, str]:
        tier_key = "strong" if tier == "strong" else "fast"
        return dict(self._config.llm_override.get(tier_key) or {})

    def get_prohibited_words(self, platform: str | None = None, enabled_only: bool = True) -> list[dict[str, Any]]:
        target_platforms: set[str] | None = None
        if platform:
            plat = normalize_platform(platform, allow_common=True)
            target_platforms = {"common"} if plat == "common" else {plat, "common"}
        out: list[dict[str, Any]] = []
        for item in self._prohibited_words:
            if enabled_only and not item.get("enabled", True):
                continue
            if target_platforms is not None and item.get("platform") not in target_platforms:
                continue
            out.append(dict(item))
        return out

    async def load_from_db(self, merchant_id: str = "default") -> MerchantRuntimeConfig:
        """从数据库拉取最新商家配置与违禁词库并原子替换内存快照。"""
        async with self._lock:
            async with AsyncSessionLocal() as session:
                row = await session.get(MerchantConfig, merchant_id)
                if row is None:
                    now = datetime.now()
                    row = MerchantConfig(
                        merchant_id=merchant_id,
                        shop_name="OpsPilot 示范旗舰店",
                        active_platform="taobao",
                        run_mode="auto",
                        high_risk_refund_threshold=float(settings.high_risk_refund_threshold),
                        daily_token_budget=int(settings.daily_token_budget),
                        enable_prohibited_word_guard=True,
                        enable_emotion_escalation=True,
                        platform_personas_json=json.dumps(DEFAULT_PLATFORM_PERSONAS, ensure_ascii=False),
                        llm_override_json="{}",
                        config_version=1,
                        updated_at=now,
                    )
                    session.add(row)
                    await session.commit()

                word_rows = (
                    await session.execute(
                        select(ProhibitedWordRule).order_by(
                            ProhibitedWordRule.platform.asc(),
                            ProhibitedWordRule.rule_id.asc(),
                        )
                    )
                ).scalars().all()

            personas = deepcopy(DEFAULT_PLATFORM_PERSONAS)
            try:
                loaded_personas = json.loads(row.platform_personas_json or "{}")
                if isinstance(loaded_personas, dict):
                    for p, val in loaded_personas.items():
                        if p in SUPPORTED_PLATFORMS and isinstance(val, dict):
                            personas[p].update({k: str(v) for k, v in val.items() if v is not None})
            except json.JSONDecodeError:
                pass

            llm_override: dict[str, dict[str, str]] = {}
            try:
                loaded_llm = json.loads(row.llm_override_json or "{}")
                if isinstance(loaded_llm, dict):
                    for tier in ("fast", "strong"):
                        if isinstance(loaded_llm.get(tier), dict):
                            llm_override[tier] = {
                                k: str(v).strip()
                                for k, v in loaded_llm[tier].items()
                                if k in ("base_url", "model", "api_key") and v is not None
                            }
            except json.JSONDecodeError:
                pass

            self._config = MerchantRuntimeConfig(
                merchant_id=row.merchant_id,
                shop_name=row.shop_name,
                active_platform=normalize_platform(row.active_platform),
                run_mode=row.run_mode if row.run_mode in RUN_MODES else "auto",
                high_risk_refund_threshold=float(row.high_risk_refund_threshold),
                daily_token_budget=int(row.daily_token_budget),
                enable_prohibited_word_guard=bool(row.enable_prohibited_word_guard),
                enable_emotion_escalation=bool(row.enable_emotion_escalation),
                platform_personas=personas,
                llm_override=llm_override,
                config_version=int(row.config_version),
                updated_at=row.updated_at.isoformat(sep=" ", timespec="seconds"),
            )
            self._prohibited_words = [
                {
                    "rule_id": r.rule_id,
                    "platform": r.platform,
                    "keyword": r.keyword,
                    "match_type": r.match_type,
                    "category": r.category,
                    "severity": r.severity,
                    "replacement_hint": r.replacement_hint,
                    "enabled": bool(r.enabled),
                    "updated_at": r.updated_at.isoformat(sep=" ", timespec="seconds"),
                }
                for r in word_rows
            ]
            self._loaded = True
            return self._config

    async def update_config(self, patch: dict[str, Any], merchant_id: str = "default") -> MerchantRuntimeConfig:
        """持久化更新商家配置并立刻刷新内存快照（免重启生效）。"""
        if not self._loaded:
            await self.load_from_db(merchant_id=merchant_id)

        async with self._lock:
            async with AsyncSessionLocal() as session:
                row = await session.get(MerchantConfig, merchant_id)
                if row is None:
                    row = MerchantConfig(
                        merchant_id=merchant_id,
                        updated_at=datetime.now(),
                    )
                    session.add(row)

                if "shop_name" in patch and patch["shop_name"] is not None:
                    row.shop_name = str(patch["shop_name"]).strip() or row.shop_name
                if "active_platform" in patch and patch["active_platform"] is not None:
                    plat = str(patch["active_platform"]).strip().lower()
                    if plat not in SUPPORTED_PLATFORMS:
                        raise ValueError(f"不支持的平台: {plat}，仅支持 {SUPPORTED_PLATFORMS}")
                    row.active_platform = plat
                if "run_mode" in patch and patch["run_mode"] is not None:
                    mode = str(patch["run_mode"]).strip().lower()
                    if mode not in RUN_MODES:
                        raise ValueError(f"不支持的运行模式: {mode}，仅支持 {RUN_MODES}")
                    row.run_mode = mode
                if "high_risk_refund_threshold" in patch and patch["high_risk_refund_threshold"] is not None:
                    val = round(float(patch["high_risk_refund_threshold"]), 2)
                    if val < 0:
                        raise ValueError("高风险退款审批阈值不能为负数")
                    row.high_risk_refund_threshold = val
                if "daily_token_budget" in patch and patch["daily_token_budget"] is not None:
                    budget = int(patch["daily_token_budget"])
                    if budget < 1000:
                        raise ValueError("日 Token 预算不能小于 1000")
                    row.daily_token_budget = budget
                if "enable_prohibited_word_guard" in patch and patch["enable_prohibited_word_guard"] is not None:
                    row.enable_prohibited_word_guard = bool(patch["enable_prohibited_word_guard"])
                if "enable_emotion_escalation" in patch and patch["enable_emotion_escalation"] is not None:
                    row.enable_emotion_escalation = bool(patch["enable_emotion_escalation"])

                if "platform_personas" in patch and isinstance(patch["platform_personas"], dict):
                    merged_personas = deepcopy(self._config.platform_personas)
                    for plat, p_cfg in patch["platform_personas"].items():
                        if plat in SUPPORTED_PLATFORMS and isinstance(p_cfg, dict):
                            merged_personas.setdefault(plat, deepcopy(DEFAULT_PLATFORM_PERSONAS[plat]))
                            for k in ("greeting", "tone_name", "style_prompt", "closing"):
                                if k in p_cfg and p_cfg[k] is not None:
                                    merged_personas[plat][k] = str(p_cfg[k]).strip()
                    row.platform_personas_json = json.dumps(merged_personas, ensure_ascii=False)

                if "llm_override" in patch and isinstance(patch["llm_override"], dict):
                    merged_llm = deepcopy(self._config.llm_override)
                    for tier in ("fast", "strong"):
                        tier_patch = patch["llm_override"].get(tier)
                        if not isinstance(tier_patch, dict):
                            continue
                        cur = merged_llm.setdefault(tier, {})
                        for k in ("base_url", "model"):
                            if k in tier_patch and tier_patch[k] is not None:
                                cur[k] = str(tier_patch[k]).strip()
                        if tier_patch.get("clear_api_key"):
                            cur.pop("api_key", None)
                        elif "api_key" in tier_patch and tier_patch["api_key"]:
                            cur["api_key"] = str(tier_patch["api_key"]).strip()
                    row.llm_override_json = json.dumps(merged_llm, ensure_ascii=False)

                row.config_version = int(row.config_version or 1) + 1
                row.updated_at = datetime.now()
                await session.commit()

        return await self.load_from_db(merchant_id=merchant_id)

    async def upsert_prohibited_word(self, payload: dict[str, Any]) -> dict[str, Any]:
        """新增或更新平台违禁词规则并立刻热加载生效。"""
        plat = str(payload.get("platform") or "common").strip().lower()
        if plat not in KB_PLATFORMS:
            raise ValueError(f"不支持的平台: {plat}，仅支持 {KB_PLATFORMS}")
        keyword = str(payload.get("keyword") or "").strip()
        if not keyword:
            raise ValueError("违禁词 keyword 不能为空")
        match_type = str(payload.get("match_type") or "substring").strip().lower()
        if match_type not in ("substring", "regex"):
            raise ValueError("match_type 仅支持 substring 或 regex")
        severity = str(payload.get("severity") or "BLOCK").strip().upper()
        if severity not in ("BLOCK", "REWRITE", "WARN"):
            raise ValueError("severity 仅支持 BLOCK / REWRITE / WARN")

        rule_id = str(payload.get("rule_id") or "").strip() or f"PW-{plat.upper()}-{uuid.uuid4().hex[:6].upper()}"
        now = datetime.now()

        async with AsyncSessionLocal() as session:
            rec = await session.get(ProhibitedWordRule, rule_id)
            if rec is None:
                rec = ProhibitedWordRule(
                    rule_id=rule_id,
                    platform=plat,
                    keyword=keyword,
                    match_type=match_type,
                    category=str(payload.get("category") or "OFF_PLATFORM_TRAFFIC").strip().upper(),
                    severity=severity,
                    replacement_hint=str(payload.get("replacement_hint") or "").strip(),
                    enabled=bool(payload.get("enabled", True)),
                    updated_at=now,
                )
                session.add(rec)
            else:
                rec.platform = plat
                rec.keyword = keyword
                rec.match_type = match_type
                rec.category = str(payload.get("category") or rec.category).strip().upper()
                rec.severity = severity
                rec.replacement_hint = str(payload.get("replacement_hint", rec.replacement_hint)).strip()
                rec.enabled = bool(payload.get("enabled", rec.enabled))
                rec.updated_at = now
            await session.commit()

        await self.load_from_db()
        for item in self._prohibited_words:
            if item["rule_id"] == rule_id:
                return item
        return {"rule_id": rule_id, "platform": plat, "keyword": keyword}

    async def delete_prohibited_word(self, rule_id: str) -> bool:
        async with AsyncSessionLocal() as session:
            rec = await session.get(ProhibitedWordRule, rule_id)
            if rec is None:
                return False
            await session.delete(rec)
            await session.commit()
        await self.load_from_db()
        return True


merchant_config_center = MerchantConfigCenter()
