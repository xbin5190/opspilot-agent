from datetime import datetime
import json
from typing import Any

from app.config import settings
from app.db.models import ConversationMemory
from app.db.session import AsyncSessionLocal
from app.llm.router import model_router


async def load_conversation_memory(thread_id: str) -> tuple[str, list[dict[str, str]], int]:
    """加载指定会话的历史压缩摘要与最近滑动窗口轮次。"""
    async with AsyncSessionLocal() as session:
        row = await session.get(ConversationMemory, thread_id)
        if row is None:
            return "", [], 0
        try:
            recent = json.loads(row.recent_turns_json)
        except Exception:
            recent = []
        return row.summary or "", recent, row.turn_count


def format_memory_for_prompt(summary: str, recent_turns: list[dict[str, str]]) -> str:
    parts: list[str] = []
    if summary.strip():
        parts.append(f"- 早期历史摘要（已压缩）：{summary.strip()}")
    if recent_turns:
        lines = []
        for idx, t in enumerate(recent_turns, start=1):
            u = (t.get("user") or "").replace("\n", " ")[:180]
            a = (t.get("assistant") or "").replace("\n", " ")[:220]
            lines.append(f"  第{idx}轮 | 用户: {u} -> 助手: {a}")
        parts.append("- 最近窗口原文：\n" + "\n".join(lines))
    return "\n".join(parts)


async def _compress_overflow_turns(
    old_summary: str,
    overflow_turns: list[dict[str, str]],
) -> str:
    """将滑出窗口的早期对话与旧摘要压缩为 <=200 字结构化摘要，防止长对话撑爆 Context。"""
    overflow_text = "\n".join(
        f"用户：{t.get('user', '')}\n助手：{t.get('assistant', '')[:260]}"
        for t in overflow_turns
    )
    prompt = (
        "请将以下电商客服/对账历史对话压缩成 150 字以内的中文关键事实摘要，"
        "务必保留出现过的订单号、金额、异常类型、审批单号、退款结论，去掉寒暄。\n"
        f"【已有摘要】\n{old_summary or '无'}\n\n"
        f"【新增需压缩轮次】\n{overflow_text}"
    )
    try:
        res = await model_router.chat(
            messages=[
                {"role": "system", "content": "你是精准的对话记忆压缩器，只输出简洁事实摘要。"},
                {"role": "user", "content": prompt},
            ],
            tier="fast",
            temperature=0.0,
            timeout=20.0,
        )
        return res.content.strip()[:360]
    except Exception:
        # 模型不可用时的确定性规则摘要兜底
        fallback_items = [
            f"{(t.get('user') or '')[:45]}=>{(t.get('assistant') or '')[:55]}"
            for t in overflow_turns
        ]
        merged = f"{old_summary}；" if old_summary else ""
        return (merged + "；".join(fallback_items))[:360]


async def record_turn_and_compress(
    thread_id: str,
    user_query: str,
    assistant_answer: str,
) -> dict[str, Any]:
    """追加本轮对话；若轮次超过滑动窗口上限，自动压缩滑出的早期轮次并持久化。"""
    window = max(2, settings.conversation_window_turns)
    summary, recent, turn_count = await load_conversation_memory(thread_id)
    recent.append({"user": user_query.strip(), "assistant": assistant_answer.strip()[:500]})
    turn_count += 1

    compressed = False
    if len(recent) > window:
        overflow = recent[:-window]
        recent = recent[-window:]
        summary = await _compress_overflow_turns(summary, overflow)
        compressed = True

    async with AsyncSessionLocal() as session:
        row = await session.get(ConversationMemory, thread_id)
        now = datetime.now()
        if row is None:
            row = ConversationMemory(
                thread_id=thread_id,
                summary=summary,
                recent_turns_json=json.dumps(recent, ensure_ascii=False),
                turn_count=turn_count,
                updated_at=now,
            )
            session.add(row)
        else:
            row.summary = summary
            row.recent_turns_json = json.dumps(recent, ensure_ascii=False)
            row.turn_count = turn_count
            row.updated_at = now
        await session.commit()

    return {
        "thread_id": thread_id,
        "turn_count": turn_count,
        "window_size": len(recent),
        "compressed": compressed,
        "summary_len": len(summary),
    }
