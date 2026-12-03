import re
from typing import Any

from app.config_center import PLATFORM_META, merchant_config_center, normalize_platform
from app.rag.qa import CITATION_PATTERN

# 内部引用清理正则（覆盖合法英文 [doc_id#cXX]、中文伪引用、以及孤立 #cXX）
_ANY_BRACKET_CITATION_RE = re.compile(r"\[[^\]\n]{1,64}#c\d+\]")
_BARE_CHUNK_ID_RE = re.compile(r"(?<![a-zA-Z0-9])#c\d{1,3}\b")

# Markdown 残留检测正则（用于洁净度硬断言）
_MD_LEAK_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("bold_or_italic_star", re.compile(r"\*\*|__|\*[^*\n]{1,40}\*")),
    ("markdown_heading", re.compile(r"(?m)^\s*#{1,6}\s+")),
    ("markdown_blockquote", re.compile(r"(?m)^\s*>\s+")),
    ("markdown_bullet", re.compile(r"(?m)^\s*[-*•]\s+")),
    ("markdown_code", re.compile(r"```|`[^`\n]+`")),
    ("markdown_link", re.compile(r"\[[^\]\n]+\]\(https?://[^\)\n]+\)")),
]

# 常见公文腔开场白（支持多行清除，避免仅首行生效）
_BUREAUCRATIC_PREFIXES: list[re.Pattern[str]] = [
    re.compile(r"(?m)^(?:尊敬的(?:客户|顾客|用户|买家)[，,：:\s]*)"),
    re.compile(r"(?m)^(?:根据(?:平台|淘宝|拼多多|抖音|相关|官方|知识库)?(?:规定|规则|政策|查询结果)[，,：:\s]*)"),
    re.compile(r"(?m)^(?:综上所述[，,：:\s]*)"),
    re.compile(r"(?m)^(?:关于您咨询的[^，,。！？\n]{2,24}[，,：:\s]*)"),
    re.compile(r"(?m)^(?:为您解答如下[，,：:\s]*)"),
]

_EXISTING_GREETING_RE = re.compile(r"^(?:亲爱的|亲|宝子|宝宝|您好|你好|哈喽|嗨|老板|朋友|非常抱歉|不好意思)")


def extract_citation_details(
    valid_ids: list[str],
    tool_observations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """从工具观察结果中组装完整的后台溯源详情（含官方出处 URL、核验日期与过期状态）。"""
    chunk_meta_map: dict[str, dict[str, Any]] = {}
    for obs in tool_observations:
        if obs.get("tool_name") != "search_knowledge_base":
            continue
        res = obs.get("result") or {}
        for ch in res.get("chunks") or []:
            cid = str(ch.get("chunk_id") or "")
            if cid:
                chunk_meta_map[cid] = ch

    details: list[dict[str, Any]] = []
    for cid in valid_ids:
        meta = chunk_meta_map.get(cid) or {}
        details.append(
            {
                "chunk_id": cid,
                "platform": meta.get("platform", "common"),
                "section_title": meta.get("section_title", ""),
                "source_authority": meta.get("source_authority", ""),
                "source_url": meta.get("source_url", ""),
                "verified_at": meta.get("verified_at", ""),
                "verification_status": meta.get("verification_status", ""),
                "is_expired": meta.get("is_expired", False),
                "review_badge": meta.get("review_badge", ""),
            }
        )
    return details


def check_buyer_cleanliness(buyer_reply: str) -> dict[str, Any]:
    """对买家侧文本执行正则硬检：验证 0 Markdown 符号残留、0 内部引用编号泄漏。"""
    md_leaks: list[dict[str, str]] = []
    for name, pat in _MD_LEAK_PATTERNS:
        for m in pat.finditer(buyer_reply):
            md_leaks.append({"type": name, "match": m.group(0)})

    cite_leaks: list[str] = []
    for m in _ANY_BRACKET_CITATION_RE.finditer(buyer_reply):
        cite_leaks.append(m.group(0))
    for m in _BARE_CHUNK_ID_RE.finditer(buyer_reply):
        cite_leaks.append(m.group(0))

    return {
        "clean": len(md_leaks) == 0 and len(cite_leaks) == 0,
        "markdown_leak_count": len(md_leaks),
        "citation_leak_count": len(cite_leaks),
        "markdown_leaks": md_leaks,
        "citation_leaks": cite_leaks,
    }


def clean_buyer_reply(
    raw_text: str,
    platform: str | None = None,
    persona: dict[str, str] | None = None,
    apply_greeting: bool = True,
) -> tuple[str, dict[str, int]]:
    """
    去 AI 味与聊天窗洁净清洗器：
    1. 彻底清除 [doc_id#cXX] 内部编号（交由后台审计展示）；
    2. 彻底清除聊天窗不渲染的 Markdown 语法（**、__、#、-、•、```、`、[text](url)）；
    3. 去除生硬公文编号与公文开场白，转为自然短句；
    4. 按当前平台/商家自定义人设轻柔补齐称呼。
    """
    text = (raw_text or "").strip()
    stats = {
        "citations_stripped": 0,
        "markdown_stripped": 0,
        "bureaucratic_stripped": 0,
    }
    if not text:
        return "", stats

    # 1. 剥离所有内部引用编号
    text, n1 = _ANY_BRACKET_CITATION_RE.subn("", text)
    text, n2 = _BARE_CHUNK_ID_RE.subn("", text)
    stats["citations_stripped"] = n1 + n2

    # 2. 剥离 Markdown 代码围栏与行内代码
    text, m1 = re.subn(r"```[a-zA-Z0-9_-]*\n?", "", text)
    text, m2 = re.subn(r"`([^`\n]+)`", r"\1", text)
    text, m3 = re.subn(r"\[([^\]\n]+)\]\(https?://[^\)\n]+\)", r"\1", text)
    # 去掉加粗/斜体/删除线，保留正文
    text, m4 = re.subn(r"\*\*([^*\n]+)\*\*", r"\1", text)
    text, m5 = re.subn(r"__([^_\n]+)__", r"\1", text)
    text, m6 = re.subn(r"~~([^~\n]+)~~", r"\1", text)
    text, m7 = re.subn(r"\*([^*\n]+)\*", r"\1", text)
    # 清除残余孤立星号、井号标题与引用块前缀
    text, m8 = re.subn(r"(?m)^\s*#{1,6}\s+", "", text)
    text, m8b = re.subn(r"(?m)^\s*>\s+", "", text)
    text, m9 = re.subn(r"(?m)^\s*[-*•]\s+", "", text)
    # 去掉公文式数字列表前缀（如 "1. " / "2、" / "(1) "）
    text, m10 = re.subn(r"(?m)^\s*(?:\d{1,2}[\.、\)]|（\d{1,2}）|\(\d{1,2}\))\s*", "", text)
    # 清除可能遗漏的散落双星号/反引号
    text, m11 = re.subn(r"\*\*|__|```|`|(?<!\w)\*(?!\w)", "", text)
    stats["markdown_stripped"] = m1 + m2 + m3 + m4 + m5 + m6 + m7 + m8 + m8b + m9 + m10 + m11

    # 3. 清理空行与句末多余空格/空括号
    lines = [re.sub(r"[ \t]{2,}", " ", ln).strip() for ln in text.splitlines()]
    lines = [ln for ln in lines if ln]
    text = "\n".join(lines)
    text = re.sub(r"\(\s*\)|（\s*）", "", text)
    text = re.sub(r"\s+([，。！？；：、])", r"\1", text)
    text = re.sub(r"([，。！？；：])\1+", r"\1", text).strip()

    # 4. 去除公文腔开场白（逐行扫描，避免遗漏第二行）
    for pat in _BUREAUCRATIC_PREFIXES:
        new_text, cnt = pat.subn("", text)
        if cnt:
            text = new_text
            stats["bureaucratic_stripped"] += cnt
    text = "\n".join(ln.strip() for ln in text.splitlines() if ln.strip()).strip()

    # 5. 平台人设称呼轻柔保底（若模型已按自定义称呼或常见称呼开头，绝不重复叠加）
    if apply_greeting and text and not text.startswith("规划输出") and not text.startswith("已完成当前"):
        plat = normalize_platform(platform)
        active_persona = persona or merchant_config_center.get_persona(plat)
        greeting = (active_persona.get("greeting") or "").strip()
        if greeting and not text.startswith(greeting) and not _EXISTING_GREETING_RE.match(text):
            text = f"{greeting}，{text}"

    return text.strip(), stats


def build_dual_track_output(
    raw_answer: str,
    tool_observations: list[dict[str, Any]],
    platform: str | None = None,
    plan_citations: list[str] | None = None,
    guard_events: list[dict[str, Any]] | None = None,
    skip_greeting: bool = False,
) -> dict[str, Any]:
    """
    构建内外双轨分离输出：
    - buyer_reply：发给买家聊天窗的自然短句（0 Markdown、0 [doc_id#cXX] 内部编号）；
    - audit_payload：后台审计完整依据（原文、溯源片段详情、官方 URL/核验日期、人设、风控事件、洁净度自检）。
    """
    plat = normalize_platform(platform)
    persona = merchant_config_center.get_persona(plat)

    # 1. 提取白名单并汇总模型在 citations 字段或 answer 文本中给出的全部引用
    allowed_ids: set[str] = set()
    for obs in tool_observations:
        if obs.get("tool_name") == "search_knowledge_base":
            res = obs.get("result") or {}
            for chunk in res.get("chunks") or []:
                cid = chunk.get("chunk_id")
                if cid:
                    allowed_ids.add(str(cid))

    raw_cites: list[str] = []
    for cid in plan_citations or []:
        cleaned_cid = str(cid).strip().strip("[]")
        if cleaned_cid and cleaned_cid not in raw_cites:
            raw_cites.append(cleaned_cid)
    for cid in CITATION_PATTERN.findall(raw_answer or ""):
        if cid not in raw_cites:
            raw_cites.append(cid)

    valid_ids = [cid for cid in raw_cites if cid in allowed_ids] if allowed_ids else raw_cites
    invalid_ids = [cid for cid in raw_cites if cid not in allowed_ids] if allowed_ids else []

    # 2. 清洗买家侧自然短句
    buyer_reply, sanitize_stats = clean_buyer_reply(
        raw_answer,
        platform=plat,
        persona=persona,
        apply_greeting=not skip_greeting,
    )
    cleanliness = check_buyer_cleanliness(buyer_reply)

    # 3. 组装后台审计载荷（与买家侧彻底解耦）
    audit_payload = {
        "platform": plat,
        "platform_name": PLATFORM_META.get(plat, {}).get("name", plat),
        "raw_answer": raw_answer,
        "citations": valid_ids,
        "invalid_citations": invalid_ids,
        "citation_details": extract_citation_details(valid_ids, tool_observations),
        "persona_applied": {
            "tone_name": persona.get("tone_name", ""),
            "greeting": persona.get("greeting", ""),
            "closing": persona.get("closing", ""),
        },
        "sanitization_stats": sanitize_stats,
        "cleanliness": cleanliness,
        "guard_events": list(guard_events or []),
    }

    return {
        "buyer_reply": buyer_reply,
        "valid_citations": valid_ids,
        "invalid_citations": invalid_ids,
        "audit_payload": audit_payload,
        "cleanliness": cleanliness,
    }
