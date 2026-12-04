import asyncio
from datetime import datetime
import json
import re
import time
from typing import Any, TypedDict
import uuid

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import ValidationError

from app.agent.formatter import build_dual_track_output, check_buyer_cleanliness
from app.agent.guardrails import (
    build_emergency_stop_result,
    detect_emotion_escalation,
    sanitize_outbound_reply,
    scan_prohibited_words,
)
from app.agent.memory import (
    format_memory_for_prompt,
    load_conversation_memory,
    record_turn_and_compress,
)
from app.agent.schemas import AgentPlan
from app.config import settings
from app.config_center import merchant_config_center, normalize_platform
from app.db.models import AgentTrace, ApprovalRecord
from app.db.session import AsyncSessionLocal
from app.llm.router import model_router
from app.mcp_tools.server import TOOL_SPECS_TEXT, call_mcp_tool
from app.rag.qa import CITATION_PATTERN

MAX_PLAN_STEPS = 5
MAX_VALIDATION_RETRIES = 2

PLANNER_SYSTEM_PROMPT = f"""你是 OpsPilot 电商售后与财务对账治理 Agent。你必须严格按以下 JSON 格式输出每一步决策，禁止输出 JSON 以外的多余文字：
{{
  "thought": "简短说明你的判断和下一步打算",
  "action": "call_tool 或 final_answer",
  "tool_name": "当 action=call_tool 时填写工具名，否则为 null",
  "tool_args": {{}},
  "answer": "当 action=final_answer 时填写直接发给买家的自然口语中文回复（严禁出现 Markdown 符号与 [doc_id#cXX] 内部编号），否则为 null",
  "citations": ["当引用了知识库规则时，在此数组原样填入工具返回的英文 chunk_id，例如 platform_taobao_rules#c01"]
}}

{TOOL_SPECS_TEXT}

业务、风控与去 AI 味约束：
1. 涉及政策、规则、SOP 的问题必须先调用 search_knowledge_base 获取证据；所有引用到的英文 chunk_id（例如 platform_taobao_rules#c01、refund_policy#c03）请原样填入 JSON 的 citations 数组供后台审计溯源，严禁把中文标题写进 citations，也不要把 [doc_id#cXX] 编号暴露在给买家的 answer 正文里。若知识库无相关依据，必须明确拒答。
2. answer 直接面向真实电商聊天窗（不支持 Markdown 渲染）：请严格遵循下方【当前平台语气人设】用真人客服的自然短句沟通，先给结论再给操作步骤；禁止使用 **加粗**、# 标题、- 列表、1. 2. 公文编号，以及“综上所述/根据相关规定/尊敬的客户”等公文腔。
3. 涉及订单状态、退货资格判断必须先调用 query_order；涉及付款金额核对、重复扣款必须先调用 reconcile_order_payment。
4. 当会话附带【当前登录买家 user_id】但用户未说出订单号时，先调用 list_user_orders(user_id) 自动反查该买家的近期订单（若仅 1 单直接锁定处理；若多单则列出商品名让用户确认）；若会话附带【用户发送的订单卡片 order_id】，直接使用该订单号核查；若无买家身份且未提供订单号，再追问订单号。
5. 只有在用户明确提出办理退款/退还多扣款，且你已通过工具查明订单/流水事实并核实符合条件后，才调用 create_refund_request（切勿重复调用已成功的退款工具）。
6. 若订单已超过 7 天无理由期且无质量问题、或属于不支持 7 天无理由的生鲜/定制商品且无破损/多扣款事实，应拒绝退款并直接 final_answer 说明原因，不要调用 create_refund_request。
7. 若工具返回 forbidden=true（水平越权拦截），必须明确拒绝并告知当前登录账号无权查询或操作他人订单。
8. 若 create_refund_request 工具已经返回 ok=true，请立即输出 action="final_answer" 向用户汇报工单号、金额、审批人与幂等键。"""


class AgentState(TypedDict):
    thread_id: str
    trace_id: str
    platform: str
    run_mode: str
    user_query: str
    user_id: str | None
    attached_order_id: str | None
    step_count: int
    retry_count: int
    raw_plan_text: str
    plan: dict[str, Any] | None
    validation_error: str | None
    tool_observations: list[dict[str, Any]]
    pending_approval: dict[str, Any] | None
    approval_decision: dict[str, Any] | None
    final_answer: str
    buyer_reply: str
    audit_payload: dict[str, Any]
    citations: list[str]
    invalid_citations: list[str]
    status: str
    delivery_mode: str
    buyer_sent: bool
    handoff_reason: str
    suggested_draft: str
    input_guard_prompt: str
    guard_events: list[dict[str, Any]]
    guard_hit_type: str
    saved_loss_cny: float
    steps: list[dict[str, Any]]
    prompt_tokens: int
    completion_tokens: int
    estimated_cost_cny: float
    last_model_tier: str
    last_model_name: str
    started_at_ts: float


def _strip_json_fences(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _extract_allowed_kb_ids(observations: list[dict[str, Any]]) -> set[str]:
    allowed: set[str] = set()
    for obs in observations:
        if obs.get("tool_name") == "search_knowledge_base":
            res = obs.get("result") or {}
            for chunk in res.get("chunks") or []:
                cid = chunk.get("chunk_id")
                if cid:
                    allowed.add(cid)
    return allowed


async def _persist_trace(state: AgentState, status_override: str | None = None) -> None:
    latency_ms = max(1, int((time.perf_counter() - state["started_at_ts"]) * 1000))
    final_status = status_override or state.get("status") or "SUCCESS"

    async with AsyncSessionLocal() as session:
        existing = await session.get(AgentTrace, state["trace_id"])
        steps_payload = json.dumps(state.get("steps") or [], ensure_ascii=False)
        if existing is None:
            trace = AgentTrace(
                trace_id=state["trace_id"],
                session_id=state["thread_id"],
                platform=state.get("platform") or "common",
                run_mode=state.get("run_mode") or "auto",
                user_query=state["user_query"],
                model_tier=state.get("last_model_tier") or "fast",
                model_name=state.get("last_model_name") or settings.fast_llm_model,
                steps_json=steps_payload,
                prompt_tokens=state.get("prompt_tokens", 0),
                completion_tokens=state.get("completion_tokens", 0),
                estimated_cost_cny=round(state.get("estimated_cost_cny", 0.0), 6),
                latency_ms=latency_ms,
                guard_hit_type=str(state.get("guard_hit_type") or ""),
                saved_loss_cny=round(float(state.get("saved_loss_cny") or 0.0), 2),
                status=final_status,
                created_at=datetime.now(),
            )
            session.add(trace)
        else:
            existing.platform = state.get("platform") or existing.platform
            existing.run_mode = state.get("run_mode") or existing.run_mode
            existing.model_tier = state.get("last_model_tier") or existing.model_tier
            existing.model_name = state.get("last_model_name") or existing.model_name
            existing.steps_json = steps_payload
            existing.prompt_tokens = state.get("prompt_tokens", 0)
            existing.completion_tokens = state.get("completion_tokens", 0)
            existing.estimated_cost_cny = round(state.get("estimated_cost_cny", 0.0), 6)
            existing.latency_ms = latency_ms
            if state.get("guard_hit_type"):
                existing.guard_hit_type = str(state["guard_hit_type"])
            if float(state.get("saved_loss_cny") or 0.0) > float(existing.saved_loss_cny or 0.0):
                existing.saved_loss_cny = round(float(state["saved_loss_cny"]), 2)
            existing.status = final_status
        await session.commit()


async def intake_guard_node(state: AgentState) -> dict[str, Any]:
    """入口风控前置节点：零延迟执行【一键急停 → 情绪/监管投诉熔断 → 输入侧违禁导流检测】。"""
    cfg = merchant_config_center.get_config()
    platform = normalize_platform(state.get("platform") or cfg.active_platform)
    run_mode = cfg.run_mode
    steps = list(state.get("steps") or [])
    guard_events = list(state.get("guard_events") or [])

    # 1. 最高优先级：一键紧急急停（0 LLM 调用、毫秒级全量转人工）
    if run_mode == "emergency_stop":
        stop_info = build_emergency_stop_result(platform)
        event = {
            "type": "EMERGENCY_STOP",
            "stage": "intake",
            "platform": platform,
            "reason": stop_info["reason"],
        }
        guard_events.append(event)
        steps.append({"node": "intake_guard", "decision": "EMERGENCY_STOP", "platform": platform})
        return {
            "platform": platform,
            "run_mode": run_mode,
            "status": "HANDOFF_REQUIRED",
            "delivery_mode": "HUMAN_TAKEOVER",
            "buyer_sent": False,
            "handoff_reason": stop_info["reason"],
            "suggested_draft": stop_info["suggested_draft"],
            "final_answer": stop_info["buyer_notice"],
            "guard_events": guard_events,
            "guard_hit_type": "EMERGENCY_STOP",
            "steps": steps,
        }

    # 2. 买家情绪升级 / 监管投诉（12315/工商/小二/辱骂/差评威胁）自动熔断转人工
    emotion = detect_emotion_escalation(state.get("user_query") or "", platform=platform)
    if emotion["triggered"]:
        event = {
            "type": "EMOTION_ESCALATION",
            "stage": "intake",
            "platform": platform,
            "categories": emotion["categories"],
            "matched_keywords": emotion["matched_keywords"],
            "reason": emotion["reason"],
        }
        guard_events.append(event)
        steps.append(
            {
                "node": "intake_guard",
                "decision": "EMOTION_ESCALATION",
                "platform": platform,
                "categories": emotion["categories"],
                "matched_keywords": emotion["matched_keywords"],
            }
        )
        return {
            "platform": platform,
            "run_mode": run_mode,
            "status": "HANDOFF_REQUIRED",
            "delivery_mode": "HUMAN_TAKEOVER",
            "buyer_sent": False,
            "handoff_reason": emotion["reason"],
            "suggested_draft": emotion["suggested_draft"],
            "final_answer": emotion["buyer_notice"],
            "guard_events": guard_events,
            "guard_hit_type": "EMOTION_ESCALATION",
            "steps": steps,
        }

    # 3. 输入侧平台违禁词 / 站外导流检测（记录审计并给 Planner 注入强制合规拒绝指令）
    input_guard_prompt = ""
    guard_hit_type = state.get("guard_hit_type") or ""
    if cfg.enable_prohibited_word_guard:
        hits = scan_prohibited_words(state.get("user_query") or "", platform=platform)
        if hits:
            event = {
                "type": "PROHIBITED_WORD_INPUT",
                "stage": "intake",
                "platform": platform,
                "hits": hits,
            }
            guard_events.append(event)
            guard_hit_type = "PROHIBITED_WORD_INPUT"
            hints = "；".join(h.get("replacement_hint") or h["keyword"] for h in hits[:3])
            input_guard_prompt = (
                f"检测到买家消息涉及平台风控红线（命中：{[h['matched_text'] for h in hits]}）。"
                f"你必须明确拒绝任何站外联系/私下转账/好评返现要求，严禁在回复中重复微信号、手机号、二维码或违禁词，"
                f"并引导买家在当前平台官方聊天窗和官方售后通道处理。合规要点：{hints}"
            )
            steps.append(
                {
                    "node": "intake_guard",
                    "decision": "INPUT_PROHIBITED_GUARD",
                    "platform": platform,
                    "hit_rules": [h["rule_id"] for h in hits],
                }
            )
        else:
            steps.append({"node": "intake_guard", "decision": "PASS", "platform": platform, "run_mode": run_mode})
    else:
        steps.append({"node": "intake_guard", "decision": "PASS", "platform": platform, "run_mode": run_mode})

    return {
        "platform": platform,
        "run_mode": run_mode,
        "input_guard_prompt": input_guard_prompt,
        "guard_events": guard_events,
        "guard_hit_type": guard_hit_type,
        "steps": steps,
    }


def route_after_intake(state: AgentState) -> str:
    if state.get("status") == "HANDOFF_REQUIRED":
        return "finalize"
    return "plan"


async def plan_node(state: AgentState) -> dict[str, Any]:
    """节点 1：调用分层路由模型进行意图规划或自纠错重试。"""
    step_count = state.get("step_count", 0)
    retry_count = state.get("retry_count", 0)
    validation_error = state.get("validation_error")

    # 常规规划走 fast 档降本；校验失败重试时自动升级请求 strong 档兜底
    requested_tier = "strong" if retry_count > 0 else "fast"

    observations = state.get("tool_observations") or []
    user_parts = [f"【用户请求】\n{state['user_query']}"]

    ctx_lines: list[str] = [
        f"- 当前店铺平台（platform）：{state.get('platform', 'taobao')}（知识库检索已按当前平台 + common 强隔离，严禁混用其他电商平台规则）"
    ]
    if state.get("user_id"):
        ctx_lines.append(f"- 当前登录买家身份（user_id）：{state['user_id']}（仅允许查询/操作该买家自己的订单）")
    else:
        ctx_lines.append("- 当前会话身份：匿名/运营客服视角（未绑定单一买家登录态）")
    if state.get("attached_order_id"):
        ctx_lines.append(f"- 用户通过订单卡片发送的关联订单号（attached_order_id）：{state['attached_order_id']}")
    user_parts.append("【会话上下文】\n" + "\n".join(ctx_lines))

    # 动态注入当前平台语气人设（商家在配置台修改后免重启立即生效）
    active_platform = normalize_platform(state.get("platform") or merchant_config_center.get_config().active_platform)
    persona = merchant_config_center.get_persona(active_platform)
    persona_block = (
        f"- 平台：{active_platform} | 人设风格：{persona.get('tone_name', '')}\n"
        f"- 常用称呼：{persona.get('greeting', '您好')}\n"
        f"- 语气要求：{persona.get('style_prompt', '')}\n"
        f"- 参考结束语：{persona.get('closing', '')}\n"
        f"- 强制格式要求：纯文本自然短句回复买家，严禁任何 Markdown 星号/井号/列表，严禁把 [doc_id#cXX] 写进 answer（请统一放到 citations 数组）。"
    )
    user_parts.append("【当前平台语气人设与去 AI 味要求】\n" + persona_block)

    if state.get("input_guard_prompt"):
        user_parts.append("【强制合规风控指令】\n" + state["input_guard_prompt"])

    # 注入多轮长对话记忆（早期压缩摘要 + 最近滑动窗口原文）
    mem_summary, mem_recent, _ = await load_conversation_memory(state["thread_id"])
    mem_prompt = format_memory_for_prompt(mem_summary, mem_recent)
    if mem_prompt:
        user_parts.append("【多轮历史记忆】\n" + mem_prompt)

    if observations:
        obs_text = json.dumps(observations, ensure_ascii=False, indent=2)
        user_parts.append(f"【已执行的工具观察结果】\n{obs_text}")
    if validation_error:
        user_parts.append(
            f"【上一次输出校验失败，请立即自纠错并严格输出合法 JSON】\n错误信息：{validation_error}\n"
            f"你上一次的原始输出：{state.get('raw_plan_text', '')[:300]}"
        )
    if step_count >= MAX_PLAN_STEPS - 1:
        user_parts.append("【步数提醒】已接近最大工具步数，本步请直接输出 action=final_answer 总结现有事实。")

    messages = [
        {"role": "system", "content": PLANNER_SYSTEM_PROMPT},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]

    llm_res = await model_router.chat(messages=messages, tier=requested_tier, temperature=0.1)

    steps = list(state.get("steps") or [])
    steps.append(
        {
            "node": "plan",
            "step": step_count + 1,
            "retry": retry_count,
            "requested_tier": llm_res.requested_tier,
            "effective_tier": llm_res.effective_tier,
            "model": llm_res.model,
            "fallback_used": llm_res.fallback_used,
            "latency_ms": llm_res.latency_ms,
            "prompt_tokens": llm_res.prompt_tokens,
            "completion_tokens": llm_res.completion_tokens,
            "estimated_cost_cny": llm_res.estimated_cost_cny,
        }
    )

    return {
        "raw_plan_text": llm_res.content,
        "validation_error": None,
        "steps": steps,
        "prompt_tokens": state.get("prompt_tokens", 0) + llm_res.prompt_tokens,
        "completion_tokens": state.get("completion_tokens", 0) + llm_res.completion_tokens,
        "estimated_cost_cny": round(state.get("estimated_cost_cny", 0.0) + llm_res.estimated_cost_cny, 6),
        "last_model_tier": llm_res.effective_tier,
        "last_model_name": llm_res.model,
    }


async def validate_plan_node(state: AgentState) -> dict[str, Any]:
    """节点 2：Pydantic v2 结构化校验，格式/参数不合法时进入自纠错重试。"""
    cleaned = _strip_json_fences(state.get("raw_plan_text") or "")
    steps = list(state.get("steps") or [])

    try:
        parsed = AgentPlan.model_validate_json(cleaned)
    except (ValidationError, ValueError) as exc:
        new_retry = state.get("retry_count", 0) + 1
        err_msg = str(exc)[:400]
        steps.append(
            {
                "node": "validate_plan",
                "ok": False,
                "retry_count": new_retry,
                "error": err_msg,
            }
        )
        return {
            "plan": None,
            "validation_error": err_msg,
            "retry_count": new_retry,
            "steps": steps,
        }

    plan_dict = parsed.model_dump()

    # 引用格式自纠错护栏：若已查过知识库，核验 citations 数组与正文中禁止中文伪引用/幻觉编号
    if parsed.action == "final_answer" and parsed.answer:
        allowed_ids = _extract_allowed_kb_ids(state.get("tool_observations") or [])
        if allowed_ids:
            bad_brackets = re.findall(r"\[[^\]]*[\u4e00-\u9fff][^\]]*#c\d+\]", parsed.answer)
            found_in_text = CITATION_PATTERN.findall(parsed.answer)
            cleaned_field_cites = [str(c).strip().strip("[]") for c in (parsed.citations or []) if str(c).strip()]
            all_cites = list(dict.fromkeys(cleaned_field_cites + found_in_text))
            unknown_ids = [cid for cid in all_cites if cid not in allowed_ids]
            if bad_brackets or unknown_ids:
                new_retry = state.get("retry_count", 0) + 1
                err_msg = (
                    f"引用格式错误：检测到非法/中文标题引用 {bad_brackets or unknown_ids}。"
                    f"请在 citations 数组里只原样使用本次召回的英文 chunk_id：{sorted(allowed_ids)}。"
                )
                steps.append(
                    {
                        "node": "validate_plan",
                        "ok": False,
                        "retry_count": new_retry,
                        "error": err_msg,
                    }
                )
                return {
                    "plan": None,
                    "validation_error": err_msg,
                    "retry_count": new_retry,
                    "steps": steps,
                }

    steps.append(
        {
            "node": "validate_plan",
            "ok": True,
            "action": parsed.action,
            "tool_name": parsed.tool_name,
            "thought": parsed.thought,
        }
    )
    return {
        "plan": plan_dict,
        "validation_error": None,
        "retry_count": 0,
        "steps": steps,
    }


def route_after_validation(state: AgentState) -> str:
    if state.get("validation_error"):
        if state.get("retry_count", 0) <= MAX_VALIDATION_RETRIES:
            return "plan"
        return "finalize"

    plan = state.get("plan") or {}
    if plan.get("action") == "final_answer":
        return "finalize"
    if state.get("step_count", 0) >= MAX_PLAN_STEPS:
        return "finalize"
    return "policy_guard"


async def policy_guard_node(state: AgentState) -> dict[str, Any]:
    """节点 3：规则引擎高风险写操作拦截（退款 > 200 元必须挂起审批 HITL）。"""
    plan = dict(state.get("plan") or {})
    tool_name = plan.get("tool_name")
    tool_args = dict(plan.get("tool_args") or {})
    steps = list(state.get("steps") or [])

    if tool_name != "create_refund_request":
        steps.append({"node": "policy_guard", "decision": "ALLOW_READ_TOOL", "tool_name": tool_name})
        return {"pending_approval": None, "steps": steps}

    # 水平越权前置硬拦截：买家身份禁止对他人订单生成审批单或发起退款
    caller_uid = state.get("user_id")
    if caller_uid:
        from app.db.models import Order

        async with AsyncSessionLocal() as session:
            target_order = await session.get(Order, str(tool_args["order_id"]).strip())
        if target_order is not None and target_order.user_id != caller_uid:
            guard_events = list(state.get("guard_events") or [])
            guard_events.append(
                {
                    "type": "IDOR_BLOCKED",
                    "stage": "policy_guard",
                    "caller_user_id": caller_uid,
                    "order_id": target_order.order_id,
                }
            )
            steps.append(
                {
                    "node": "policy_guard",
                    "decision": "BLOCK_IDOR",
                    "caller_user_id": caller_uid,
                    "order_id": target_order.order_id,
                }
            )
            return {
                "pending_approval": None,
                "guard_events": guard_events,
                "guard_hit_type": "IDOR_BLOCKED",
                "steps": steps,
            }

    order_id = str(tool_args["order_id"]).strip()
    amount = round(float(tool_args["amount"]), 2)
    reason = str(tool_args["reason"]).strip()

    # 幂等键由治理层确定性生成，杜绝 LLM 随意变动导致重复扣款/退款
    idempotency_key = f"idem-refund-{state['thread_id'][:8]}-{order_id}-{int(round(amount * 100))}"
    tool_args["order_id"] = order_id
    tool_args["amount"] = amount
    tool_args["reason"] = reason
    tool_args["idempotency_key"] = idempotency_key
    plan["tool_args"] = tool_args

    # 动态读取商家配置中心的高风险退款阈值（改库后免重启立即生效）
    runtime_cfg = merchant_config_center.get_config()
    refund_threshold = float(runtime_cfg.high_risk_refund_threshold)
    current_platform = normalize_platform(state.get("platform") or runtime_cfg.active_platform)

    if amount > refund_threshold:
        approval_id = f"APR-{uuid.uuid4().hex[:8].upper()}"
        pending_info = {
            "approval_id": approval_id,
            "thread_id": state["thread_id"],
            "trace_id": state["trace_id"],
            "platform": current_platform,
            "order_id": order_id,
            "action_type": "CREATE_REFUND",
            "amount": amount,
            "threshold": refund_threshold,
            "reason": reason,
            "idempotency_key": idempotency_key,
        }

        async with AsyncSessionLocal() as session:
            record = ApprovalRecord(
                approval_id=approval_id,
                thread_id=state["thread_id"],
                order_id=order_id,
                platform=current_platform,
                action_type="CREATE_REFUND",
                amount=amount,
                reason=reason,
                status="PENDING",
                reviewer=None,
                idempotency_key=idempotency_key,
                created_at=datetime.now(),
                decided_at=None,
            )
            session.add(record)
            await session.commit()

        guard_events = list(state.get("guard_events") or [])
        guard_events.append(
            {
                "type": "HIGH_RISK_REFUND",
                "stage": "policy_guard",
                "platform": current_platform,
                "approval_id": approval_id,
                "amount": amount,
                "threshold": refund_threshold,
            }
        )
        steps.append(
            {
                "node": "policy_guard",
                "decision": "REQUIRE_APPROVAL",
                "approval_id": approval_id,
                "platform": current_platform,
                "amount": amount,
                "threshold": refund_threshold,
                "idempotency_key": idempotency_key,
            }
        )

        # 挂起前先落一条 PENDING_APPROVAL 轨迹，确保可观测性与 ROI 拦截金额不断档
        updated_state = dict(state)
        updated_state["steps"] = steps
        updated_state["guard_events"] = guard_events
        updated_state["guard_hit_type"] = "HIGH_RISK_REFUND"
        updated_state["saved_loss_cny"] = max(float(state.get("saved_loss_cny") or 0.0), amount)
        await _persist_trace(updated_state, status_override="PENDING_APPROVAL")

        return {
            "plan": plan,
            "pending_approval": pending_info,
            "status": "PENDING_APPROVAL",
            "delivery_mode": "APPROVAL_PENDING",
            "buyer_sent": False,
            "guard_events": guard_events,
            "guard_hit_type": "HIGH_RISK_REFUND",
            "saved_loss_cny": max(float(state.get("saved_loss_cny") or 0.0), amount),
            "steps": steps,
        }

    # 低额退款（<= 阈值）自动放行
    tool_args["approved_by"] = "AUTO_RULE_ENGINE"
    plan["tool_args"] = tool_args
    steps.append(
        {
            "node": "policy_guard",
            "decision": "AUTO_APPROVE_LOW_RISK",
            "platform": current_platform,
            "amount": amount,
            "threshold": refund_threshold,
            "idempotency_key": idempotency_key,
        }
    )
    return {
        "plan": plan,
        "pending_approval": None,
        "steps": steps,
    }


def route_after_policy_guard(state: AgentState) -> str:
    if state.get("pending_approval"):
        return "approval"
    return "tool_exec"


async def approval_node(state: AgentState) -> dict[str, Any]:
    """节点 4：Human-in-the-Loop（HITL）断点挂起，等待外部审批恢复。"""
    pending = dict(state.get("pending_approval") or {})
    # LangGraph 原生断点中断：图执行在此暂停并保存检查点，等待 Command(resume=...) 恢复
    resume_data = interrupt(pending)

    decision = str((resume_data or {}).get("decision", "REJECT")).upper()
    reviewer = str((resume_data or {}).get("reviewer", "ops_lead")).strip() or "ops_lead"
    comment = str((resume_data or {}).get("comment", "")).strip()

    new_status = "APPROVED" if decision == "APPROVE" else "REJECTED"
    async with AsyncSessionLocal() as session:
        rec = await session.get(ApprovalRecord, pending["approval_id"])
        if rec is not None and rec.status == "PENDING":
            rec.status = new_status
            rec.reviewer = reviewer
            rec.decided_at = datetime.now()
            await session.commit()

    plan = dict(state.get("plan") or {})
    steps = list(state.get("steps") or [])
    steps.append(
        {
            "node": "approval",
            "approval_id": pending.get("approval_id"),
            "decision": new_status,
            "reviewer": reviewer,
            "comment": comment,
        }
    )

    if new_status == "APPROVED":
        tool_args = dict(plan.get("tool_args") or {})
        tool_args["approved_by"] = reviewer
        plan["tool_args"] = tool_args
        return {
            "plan": plan,
            "approval_decision": {"decision": new_status, "reviewer": reviewer, "comment": comment},
            "status": "RUNNING",
            "steps": steps,
        }

    reject_msg = (
        f"订单 {pending.get('order_id')} 的高额退款申请（{pending.get('amount'):.2f} 元，"
        f"审批单 {pending.get('approval_id')}）已被审批人 {reviewer} 驳回"
        + (f"，驳回说明：{comment}" if comment else "。")
    )
    return {
        "approval_decision": {"decision": new_status, "reviewer": reviewer, "comment": comment},
        "final_answer": reject_msg,
        "status": "REJECTED",
        "steps": steps,
    }


def route_after_approval(state: AgentState) -> str:
    decision_info = state.get("approval_decision") or {}
    if decision_info.get("decision") == "APPROVED":
        return "tool_exec"
    return "finalize"


async def tool_exec_node(state: AgentState) -> dict[str, Any]:
    """节点 5：通过 FastMCP 统一执行业务工具（带身份防越权强注入、超时与异常自愈保护）。"""
    plan = state.get("plan") or {}
    tool_name = str(plan.get("tool_name") or "")
    tool_args = dict(plan.get("tool_args") or {})

    # 平台强绑定（由治理层代码注入，杜绝 LLM 漏传或错传平台引发跨平台规则串台）
    if tool_name == "search_knowledge_base" and state.get("platform"):
        tool_args["platform"] = state["platform"]

    # 身份强绑定（由治理层代码注入，绝不信任 LLM 传参绕过越权校验）
    caller_uid = state.get("user_id")
    if caller_uid:
        if tool_name == "list_user_orders":
            tool_args["user_id"] = caller_uid
        elif tool_name in (
            "query_order",
            "reconcile_order_payment",
            "create_refund_request",
            "run_reconciliation_code_in_sandbox",
        ):
            tool_args["caller_user_id"] = caller_uid

    t0 = time.perf_counter()
    tool_timeout = 35.0 if tool_name == "run_reconciliation_code_in_sandbox" else 20.0

    try:
        result = await asyncio.wait_for(call_mcp_tool(tool_name, tool_args), timeout=tool_timeout)
        ok = True
    except Exception as exc:
        result = {"ok": False, "error": f"工具执行异常: {exc}"}
        ok = False

    latency_ms = int((time.perf_counter() - t0) * 1000)

    observations = list(state.get("tool_observations") or [])
    observations.append(
        {
            "step": state.get("step_count", 0) + 1,
            "tool_name": tool_name,
            "tool_args": tool_args,
            "ok": ok,
            "result": result,
        }
    )

    steps = list(state.get("steps") or [])
    steps.append(
        {
            "node": "tool_exec",
            "tool_name": tool_name,
            "tool_args": tool_args,
            "ok": ok,
            "latency_ms": latency_ms,
            "result_preview": json.dumps(result, ensure_ascii=False)[:260],
        }
    )

    return {
        "tool_observations": observations,
        "step_count": state.get("step_count", 0) + 1,
        "pending_approval": None,
        "steps": steps,
    }


async def finalize_node(state: AgentState) -> dict[str, Any]:
    """节点 6：内外双轨分离（买家去 AI 味自然短句 vs 后台完整溯源）+ 出站违禁词防火墙 + 三档投递裁决 + Trace 落库。"""
    plan = state.get("plan") or {}
    raw_answer = state.get("final_answer") or plan.get("answer") or ""
    status = state.get("status") or "SUCCESS"
    runtime_cfg = merchant_config_center.get_config()
    platform = normalize_platform(state.get("platform") or runtime_cfg.active_platform)
    run_mode = state.get("run_mode") or runtime_cfg.run_mode
    guard_events = list(state.get("guard_events") or [])
    guard_hit_type = str(state.get("guard_hit_type") or "")
    saved_loss_cny = float(state.get("saved_loss_cny") or 0.0)
    handoff_reason = str(state.get("handoff_reason") or "")
    suggested_draft = str(state.get("suggested_draft") or "")

    if not raw_answer:
        if state.get("validation_error"):
            raw_answer = f"规划输出连续校验失败，已触发安全降级终止（原因：{state['validation_error']}）。"
            status = "ERROR"
        else:
            raw_answer = "已完成当前步骤核查，但未生成最终总结，请稍后重试。"
            status = "ERROR"
    elif status == "RUNNING":
        status = "SUCCESS"

    # 1. 内外双轨分离：先从 raw_answer 与 plan.citations 提取后台完整溯源，再清洗买家侧自然短句
    dual = build_dual_track_output(
        raw_answer=raw_answer,
        tool_observations=state.get("tool_observations") or [],
        platform=platform,
        plan_citations=plan.get("citations") if isinstance(plan, dict) else None,
        guard_events=guard_events,
        skip_greeting=(status in ("HANDOFF_REQUIRED", "ERROR")),
    )
    buyer_reply = dual["buyer_reply"]
    valid_ids = dual["valid_citations"]
    invalid_ids = dual["invalid_citations"]
    audit_payload = dual["audit_payload"]

    # 2. 出站违禁词 / 导流红线硬防火墙（防止 LLM 越狱或误输出封店词）
    if status != "HANDOFF_REQUIRED":
        outbound = sanitize_outbound_reply(buyer_reply, platform=platform)
        if outbound["triggered"]:
            ev = {
                "type": "PROHIBITED_WORD_OUTPUT",
                "stage": "finalize",
                "platform": platform,
                "action": outbound["action"],
                "hits": outbound["hits"],
                "original_preview": outbound["original_text"][:200],
            }
            guard_events.append(ev)
            audit_payload["guard_events"] = list(guard_events)
            if not guard_hit_type or guard_hit_type == "PROHIBITED_WORD_INPUT":
                guard_hit_type = "PROHIBITED_WORD_OUTPUT"
            buyer_reply = outbound["sanitized_text"]
            audit_payload["cleanliness"] = check_buyer_cleanliness(buyer_reply)

    # 3. 三档运行模式投递裁决
    if status == "HANDOFF_REQUIRED":
        delivery_mode = "HUMAN_TAKEOVER"
        buyer_sent = False
    elif run_mode == "copilot":
        status = "DRAFT_READY"
        delivery_mode = "COPILOT_DRAFT"
        buyer_sent = False
        suggested_draft = buyer_reply
    else:
        delivery_mode = "AUTO_SENT"
        buyer_sent = True

    steps = list(state.get("steps") or [])
    steps.append(
        {
            "node": "finalize",
            "status": status,
            "run_mode": run_mode,
            "delivery_mode": delivery_mode,
            "buyer_sent": buyer_sent,
            "guard_hit_type": guard_hit_type,
            "citations": valid_ids,
            "invalid_citations": invalid_ids,
            "cleanliness": audit_payload["cleanliness"],
        }
    )

    final_state = dict(state)
    final_state["final_answer"] = buyer_reply
    final_state["buyer_reply"] = buyer_reply
    final_state["audit_payload"] = audit_payload
    final_state["citations"] = valid_ids
    final_state["invalid_citations"] = invalid_ids
    final_state["status"] = status
    final_state["delivery_mode"] = delivery_mode
    final_state["buyer_sent"] = buyer_sent
    final_state["handoff_reason"] = handoff_reason
    final_state["suggested_draft"] = suggested_draft
    final_state["guard_events"] = guard_events
    final_state["guard_hit_type"] = guard_hit_type
    final_state["saved_loss_cny"] = saved_loss_cny
    final_state["steps"] = steps

    await _persist_trace(final_state, status_override=status)
    if status in ("SUCCESS", "REJECTED", "DRAFT_READY"):
        try:
            await record_turn_and_compress(
                thread_id=state["thread_id"],
                user_query=state["user_query"],
                assistant_answer=buyer_reply,
            )
        except Exception:
            pass

    return {
        "final_answer": buyer_reply,
        "buyer_reply": buyer_reply,
        "audit_payload": audit_payload,
        "citations": valid_ids,
        "invalid_citations": invalid_ids,
        "status": status,
        "delivery_mode": delivery_mode,
        "buyer_sent": buyer_sent,
        "handoff_reason": handoff_reason,
        "suggested_draft": suggested_draft,
        "guard_events": guard_events,
        "guard_hit_type": guard_hit_type,
        "saved_loss_cny": saved_loss_cny,
        "steps": steps,
    }


def build_agent_graph(checkpointer=None):
    builder = StateGraph(AgentState)
    builder.add_node("intake_guard", intake_guard_node)
    builder.add_node("plan", plan_node)
    builder.add_node("validate_plan", validate_plan_node)
    builder.add_node("policy_guard", policy_guard_node)
    builder.add_node("approval", approval_node)
    builder.add_node("tool_exec", tool_exec_node)
    builder.add_node("finalize", finalize_node)

    builder.add_edge(START, "intake_guard")
    builder.add_conditional_edges(
        "intake_guard",
        route_after_intake,
        {"plan": "plan", "finalize": "finalize"},
    )
    builder.add_edge("plan", "validate_plan")
    builder.add_conditional_edges(
        "validate_plan",
        route_after_validation,
        {"plan": "plan", "policy_guard": "policy_guard", "finalize": "finalize"},
    )
    builder.add_conditional_edges(
        "policy_guard",
        route_after_policy_guard,
        {"approval": "approval", "tool_exec": "tool_exec"},
    )
    builder.add_conditional_edges(
        "approval",
        route_after_approval,
        {"tool_exec": "tool_exec", "finalize": "finalize"},
    )
    builder.add_edge("tool_exec", "plan")
    builder.add_edge("finalize", END)

    return builder.compile(checkpointer=checkpointer or MemorySaver())


agent_graph = build_agent_graph()
_pg_pool = None
_checkpointer_backend = "memory"


def get_agent_graph():
    return agent_graph


def get_checkpointer_backend() -> str:
    return _checkpointer_backend


async def init_graph_checkpointer() -> str:
    """v2 启动钩子：PostgreSQL 模式下自动启用 AsyncPostgresSaver 持久化断点；SQLite 回退 MemorySaver。"""
    global agent_graph, _pg_pool, _checkpointer_backend
    if not settings.is_postgres:
        _checkpointer_backend = "memory"
        return _checkpointer_backend

    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg_pool import AsyncConnectionPool

    if _pg_pool is not None:
        return _checkpointer_backend

    pool = AsyncConnectionPool(
        conninfo=settings.psycopg_dsn,
        min_size=2,
        max_size=15,
        open=False,
        kwargs={"autocommit": True, "prepare_threshold": 0},
    )
    await pool.open()
    saver = AsyncPostgresSaver(pool)
    await saver.setup()

    _pg_pool = pool
    agent_graph = build_agent_graph(checkpointer=saver)
    _checkpointer_backend = "postgres"
    return _checkpointer_backend


async def close_graph_checkpointer() -> None:
    global _pg_pool, _checkpointer_backend
    if _pg_pool is not None:
        await _pg_pool.close()
        _pg_pool = None
        _checkpointer_backend = "memory"


def make_initial_state(
    user_query: str,
    thread_id: str | None = None,
    user_id: str | None = None,
    attached_order_id: str | None = None,
    platform: str | None = None,
) -> tuple[AgentState, str]:
    tid = thread_id or f"thr-{uuid.uuid4().hex[:10]}"
    trace_id = f"trc-{uuid.uuid4().hex[:12]}"
    runtime_cfg = merchant_config_center.get_config()
    resolved_platform = normalize_platform(platform or runtime_cfg.active_platform)
    state: AgentState = {
        "thread_id": tid,
        "trace_id": trace_id,
        "platform": resolved_platform,
        "run_mode": runtime_cfg.run_mode,
        "user_query": user_query,
        "user_id": (user_id or "").strip() or None,
        "attached_order_id": (attached_order_id or "").strip() or None,
        "step_count": 0,
        "retry_count": 0,
        "raw_plan_text": "",
        "plan": None,
        "validation_error": None,
        "tool_observations": [],
        "pending_approval": None,
        "approval_decision": None,
        "final_answer": "",
        "buyer_reply": "",
        "audit_payload": {},
        "citations": [],
        "invalid_citations": [],
        "status": "RUNNING",
        "delivery_mode": "AUTO_SENT",
        "buyer_sent": False,
        "handoff_reason": "",
        "suggested_draft": "",
        "input_guard_prompt": "",
        "guard_events": [],
        "guard_hit_type": "",
        "saved_loss_cny": 0.0,
        "steps": [],
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "estimated_cost_cny": 0.0,
        "last_model_tier": "fast",
        "last_model_name": settings.fast_llm_model,
        "started_at_ts": time.perf_counter(),
    }
    return state, tid


async def resume_agent_after_approval(
    thread_id: str,
    decision: str,
    reviewer: str = "ops_lead",
    comment: str = "",
) -> dict[str, Any]:
    """用 Command(resume=...) 从 LangGraph 持久检查点恢复挂起流程并执行后续节点。"""
    config = {"configurable": {"thread_id": thread_id}}
    graph = get_agent_graph()
    result = await graph.ainvoke(
        Command(resume={"decision": decision, "reviewer": reviewer, "comment": comment}),
        config=config,
    )
    return result
