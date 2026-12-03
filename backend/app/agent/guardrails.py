import re
from typing import Any

from app.config_center import PLATFORM_META, merchant_config_center, normalize_platform

# 买家高危情绪与监管投诉升级词典（与金额无关，哪怕 20 元小单命中也立刻熔断转人工）
EMOTION_ESCALATION_PATTERNS: list[tuple[str, str, re.Pattern[str]]] = [
    (
        "REGULATORY_COMPLAINT",
        "监管/法律/媒体曝光投诉",
        re.compile(
            r"(12315|12345|工商局|工商举报|市场监管|消协|消费者协会|黑猫投诉|消费保|起诉|法院|报警|媒体曝光|315曝光)",
            flags=re.IGNORECASE,
        ),
    ),
    (
        "PLATFORM_INTERVENTION",
        "申请平台小二/官方介入升级",
        re.compile(
            r"(找小二|淘宝小二|拼多多官方介入|平台介入|投诉你们店|举报你们店|投诉店铺|举报店铺|飞鸽投诉|向平台举报)",
            flags=re.IGNORECASE,
        ),
    ),
    (
        "BAD_REVIEW_THREAT",
        "恶意差评/避雷曝光威胁",
        re.compile(
            r"(给差评|全给差评|刷差评|差评曝光|小红书避雷|抖音避雷|发视频曝光)",
            flags=re.IGNORECASE,
        ),
    ),
    (
        "SEVERE_ABUSE",
        "情绪失控/辱骂人身攻击",
        re.compile(
            r"(垃圾店|黑心店|黑心商家|大骗子|都是骗子|无良商家|坑人|滚蛋|傻逼|操你|去死|草泥马|妈的)",
            flags=re.IGNORECASE,
        ),
    ),
]

PLATFORM_OFFICIAL_CHANNEL: dict[str, str] = {
    "taobao": "千牛/旺旺官方聊天窗与淘宝官方售后通道",
    "pdd": "拼多多官方聊天窗与拼多多官方售后通道",
    "douyin": "抖音官方飞鸽客服窗口与抖店官方售后通道",
}

PLATFORM_SAFE_FALLBACK_REPLY: dict[str, str] = {
    "taobao": "亲，为了保障您的资金和售后权益，咱们所有沟通、退款和售后都统一在淘宝官方聊天窗和官方售后通道按流程办理哦。您这边直接告诉我订单问题，我马上为您跟进处理。",
    "pdd": "您好，为了保障您的资金安全，所有沟通、退款和赔付都统一通过拼多多官方聊天窗和官方售后通道按流程办理。您把具体情况发在这里，我马上为您核实处理。",
    "douyin": "宝子，为了保障您的售后权益，所有沟通、退款和售后都统一在官方飞鸽客服窗口和抖店售后通道按流程完成哦。您直接在飞鸽这边告诉我需求，我立刻帮您跟进！",
}


def scan_prohibited_words(text: str, platform: str | None = None) -> list[dict[str, Any]]:
    """
    按当前平台 + common 扫描文本中的违禁词与导流红线（实时读取热加载词库，免重启生效）。
    """
    if not text or not text.strip():
        return []
    plat = normalize_platform(platform)
    rules = merchant_config_center.get_prohibited_words(platform=plat, enabled_only=True)
    hits: list[dict[str, Any]] = []
    lower_text = text.lower()

    for rule in rules:
        keyword = str(rule.get("keyword") or "").strip()
        if not keyword:
            continue
        match_type = str(rule.get("match_type") or "substring").lower()
        matched_text = ""

        if match_type == "regex":
            try:
                m = re.search(keyword, text, flags=re.IGNORECASE)
                if m:
                    matched_text = m.group(0)
            except re.error:
                continue
        else:
            if keyword.lower() in lower_text:
                matched_text = keyword

        if matched_text:
            hits.append(
                {
                    "rule_id": rule["rule_id"],
                    "platform": rule["platform"],
                    "keyword": keyword,
                    "matched_text": matched_text,
                    "category": rule.get("category", "OFF_PLATFORM_TRAFFIC"),
                    "severity": rule.get("severity", "BLOCK"),
                    "replacement_hint": rule.get("replacement_hint", ""),
                }
            )
    return hits


def sanitize_outbound_reply(text: str, platform: str | None = None) -> dict[str, Any]:
    """
    出站风控防火墙：任何即将发给买家的 AI 回复或人工副驾驶草稿必须经过此校验，防止封店扣分。
    - 命中 BLOCK 规则：硬拦截并替换为对应平台合规安全话术（绝不放行违禁词给买家）；
    - 仅命中 REWRITE 规则：精准脱敏替换违规片段；
    - 仅命中 WARN 规则：放行但记录审计告警。
    """
    plat = normalize_platform(platform)
    cfg = merchant_config_center.get_config()
    if not cfg.enable_prohibited_word_guard:
        return {
            "triggered": False,
            "action": "DISABLED",
            "hits": [],
            "sanitized_text": text,
            "original_text": text,
        }

    hits = scan_prohibited_words(text, platform=plat)
    if not hits:
        return {
            "triggered": False,
            "action": "PASS",
            "hits": [],
            "sanitized_text": text,
            "original_text": text,
        }

    severities = {h["severity"] for h in hits}
    if "BLOCK" in severities:
        safe_text = PLATFORM_SAFE_FALLBACK_REPLY.get(plat, PLATFORM_SAFE_FALLBACK_REPLY["taobao"])
        return {
            "triggered": True,
            "action": "BLOCK_AND_REPLACE",
            "hits": hits,
            "sanitized_text": safe_text,
            "original_text": text,
        }

    if "REWRITE" in severities:
        rewritten = text
        channel_name = PLATFORM_OFFICIAL_CHANNEL.get(plat, "平台官方客服窗口")
        for h in hits:
            if h["severity"] != "REWRITE":
                continue
            matched = h["matched_text"]
            cat = h["category"]
            if cat == "OFF_PLATFORM_TRAFFIC":
                replacement = channel_name if "私信" in matched else "[官方客服渠道]"
            elif cat == "PROHIBITED_CLAIM":
                replacement = "高性价比"
            else:
                replacement = "[已合规处理]"
            rewritten = re.sub(re.escape(matched), replacement, rewritten, flags=re.IGNORECASE)
        return {
            "triggered": True,
            "action": "REWRITE",
            "hits": hits,
            "sanitized_text": rewritten,
            "original_text": text,
        }

    return {
        "triggered": True,
        "action": "WARN_ONLY",
        "hits": hits,
        "sanitized_text": text,
        "original_text": text,
    }


def detect_emotion_escalation(user_query: str, platform: str | None = None) -> dict[str, Any]:
    """
    情绪升级与监管投诉自动熔断检测：
    即使在全自动托管模式下，只要买家提及 12315/工商/小二/辱骂/差评威胁，立刻暂停自动回复并转人工。
    """
    cfg = merchant_config_center.get_config()
    if not cfg.enable_emotion_escalation or not user_query:
        return {
            "triggered": False,
            "categories": [],
            "matched_keywords": [],
            "reason": "",
            "suggested_draft": "",
            "buyer_notice": "",
        }

    categories: list[str] = []
    category_labels: list[str] = []
    matched_keywords: list[str] = []

    for code, label, pattern in EMOTION_ESCALATION_PATTERNS:
        matches = pattern.findall(user_query)
        if matches:
            categories.append(code)
            category_labels.append(label)
            for m in matches:
                kw = m if isinstance(m, str) else m[0]
                if kw and kw not in matched_keywords:
                    matched_keywords.append(kw)

    if not categories:
        return {
            "triggered": False,
            "categories": [],
            "matched_keywords": [],
            "reason": "",
            "suggested_draft": "",
            "buyer_notice": "",
        }

    plat = normalize_platform(platform)
    persona = merchant_config_center.get_persona(plat)
    greeting = persona.get("greeting") or "您好"
    platform_name = PLATFORM_META.get(plat, {}).get("name", plat)
    reason = f"触发高危情绪/投诉熔断（{' / '.join(category_labels)}，命中词：{', '.join(matched_keywords)}）"

    suggested_draft = (
        f"{greeting}，非常抱歉给您带来不好的购物体验，您别着急。"
        f"这边已经第一时间把您的情况升级给售后主管专员加急核实，一定会严格按照{platform_name}官方规则给您一个满意的解决方案，请稍等 1 分钟马上为您处理。"
    )
    buyer_notice = (
        f"{greeting}，您的反馈我们非常重视，当前已为您优先转接高级人工售后专员一对一处理，请稍候。"
    )

    return {
        "triggered": True,
        "categories": categories,
        "matched_keywords": matched_keywords,
        "reason": reason,
        "suggested_draft": suggested_draft,
        "buyer_notice": buyer_notice,
    }


def build_emergency_stop_result(platform: str | None = None) -> dict[str, Any]:
    """一键紧急急停（emergency_stop）模式：0 LLM 调用、毫秒级全量转人工。"""
    plat = normalize_platform(platform)
    persona = merchant_config_center.get_persona(plat)
    greeting = persona.get("greeting") or "您好"
    return {
        "reason": "商家已开启【一键紧急急停】模式，AI 自动接待与自动写操作已全部暂停，当前会话已直转人工客服。",
        "buyer_notice": f"{greeting}，当前已为您切换为人工客服优先接待，请稍等片刻，专员马上为您跟进处理。",
        "suggested_draft": f"{greeting}，人工客服已接手您的会话，请问具体需要帮您核实哪笔订单呢？",
    }
