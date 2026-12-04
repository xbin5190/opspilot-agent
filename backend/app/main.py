from contextlib import asynccontextmanager
from datetime import datetime
import json
from pathlib import Path
from typing import Any, AsyncGenerator

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.agent.graph import (
    close_graph_checkpointer,
    get_agent_graph,
    get_checkpointer_backend,
    init_graph_checkpointer,
    make_initial_state,
    resume_agent_after_approval,
)
from app.agent.guardrails import sanitize_outbound_reply
from app.agent.schemas import ApprovalDecisionRequest
from app.config import PROJECT_ROOT, settings
from app.config_center import (
    KB_PLATFORMS,
    RUN_MODES,
    SUPPORTED_PLATFORMS,
    merchant_config_center,
    normalize_platform,
)
from app.db.migrate import ensure_m45_schema
from app.db.models import AgentTrace, ApprovalRecord, KBDocument, Order, Product, ProhibitedWordRule
from app.db.session import AsyncSessionLocal
from app.infra.redis_guard import redis_guard
from app.llm.router import model_router
from app.mcp_tools.server import ALLOWED_TOOLS, call_mcp_tool, get_shared_retriever
from app.rag.chunker import compute_expiry_info
from app.rag.kb_manager import (
    get_kb_document_detail,
    reload_kb_index_from_db,
    rollback_kb_document_and_reload,
    upsert_kb_document_and_reload,
)
from app.rag.qa import RAGQAService


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await ensure_m45_schema()
    await merchant_config_center.load_from_db()
    await reload_kb_index_from_db(retriever)
    await init_graph_checkpointer()
    await redis_guard.init()
    try:
        yield
    finally:
        await redis_guard.close()
        await close_graph_checkpointer()


app = FastAPI(title="OpsPilot API (v2 Production Harness)", version="0.4.5", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

retriever = get_shared_retriever()
qa_service = RAGQAService(retriever=retriever)

RATE_LIMIT_WINDOW_SEC = 60
RATE_LIMIT_MAX_REQ = 60


async def _check_rate_limit(request: Request) -> None:
    client_ip = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip() or (
        request.client.host if request.client else "local"
    )
    allowed, _ = await redis_guard.check_rate_limit(
        client_ip=client_ip,
        limit=RATE_LIMIT_MAX_REQ,
        window_sec=RATE_LIMIT_WINDOW_SEC,
    )
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail=f"触发限流保护（单 IP 每分钟上限 {RATE_LIMIT_MAX_REQ} 次），请稍后再试。",
        )


async def _get_today_tokens_used() -> int:
    start_of_day = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    async with AsyncSessionLocal() as session:
        stmt = select(func.coalesce(func.sum(AgentTrace.prompt_tokens + AgentTrace.completion_tokens), 0)).where(
            AgentTrace.created_at >= start_of_day
        )
        return int(await session.scalar(stmt) or 0)


async def _check_daily_token_budget() -> None:
    used = await _get_today_tokens_used()
    budget = merchant_config_center.get_config().daily_token_budget
    if used >= budget:
        raise HTTPException(
            status_code=429,
            detail=f"已触发日 Token 预算保护（今日已用 {used} / 上限 {budget}）。",
        )


class RAGQueryRequest(BaseModel):
    query: str = Field(..., min_length=1, description="用户查询问题")
    top_k: int = Field(default=3, ge=1, le=8, description="召回片段数量")
    mode: str = Field(default="hybrid", pattern="^(bm25|vector|hybrid)$", description="检索模式")
    platform: str | None = Field(default=None, description="可选电商平台过滤（taobao/pdd/douyin）")


class ChatStreamRequest(BaseModel):
    query: str = Field(..., min_length=1, description="用户自然语言工单/对账/退款请求")
    thread_id: str | None = Field(default=None, description="可选会话线程 ID")
    user_id: str | None = Field(default=None, description="可选当前登录买家 ID（空表示运营客服视角）")
    attached_order_id: str | None = Field(default=None, description="可选通过订单卡片附带的订单号")
    platform: str | None = Field(default=None, description="可选当前电商平台（taobao/pdd/douyin）")


class MerchantConfigUpdateRequest(BaseModel):
    shop_name: str | None = Field(default=None, max_length=128)
    active_platform: str | None = Field(default=None, description="taobao / pdd / douyin")
    run_mode: str | None = Field(default=None, description="auto / copilot / emergency_stop")
    high_risk_refund_threshold: float | None = Field(default=None, ge=0.0)
    daily_token_budget: int | None = Field(default=None, ge=1000)
    enable_prohibited_word_guard: bool | None = None
    enable_emotion_escalation: bool | None = None
    platform_personas: dict[str, dict[str, str]] | None = None
    llm_override: dict[str, dict[str, Any]] | None = None


class ProhibitedWordUpsertRequest(BaseModel):
    rule_id: str | None = Field(default=None, max_length=64)
    platform: str = Field(default="common", description="taobao / pdd / douyin / common")
    keyword: str = Field(..., min_length=1, max_length=128)
    match_type: str = Field(default="substring", pattern="^(substring|regex)$")
    category: str = Field(default="OFF_PLATFORM_TRAFFIC", max_length=32)
    severity: str = Field(default="BLOCK", pattern="^(BLOCK|REWRITE|WARN)$")
    replacement_hint: str = Field(default="", max_length=256)
    enabled: bool = True


class CopilotSendRequest(BaseModel):
    trace_id: str | None = Field(default=None, description="关联的 AgentTrace ID")
    thread_id: str | None = Field(default=None, description="会话线程 ID")
    platform: str | None = Field(default=None, description="店铺平台（taobao/pdd/douyin）")
    content: str = Field(..., min_length=1, description="人工客服审核/修改后拟发给买家的文本")
    operator: str = Field(default="human_agent", max_length=64, description="审核发送人")


class KBDocumentSaveRequest(BaseModel):
    platform: str = Field(default="common", description="taobao / pdd / douyin / common")
    title: str | None = Field(default=None, max_length=200)
    content_md: str = Field(..., min_length=5, description="Markdown 规则正文")
    source_authority: str = Field(default="商家在线维护", max_length=128)
    source_url: str = Field(default="", max_length=512)
    verified_at: str | None = Field(default=None, description="YYYY-MM-DD")
    expires_days: int = Field(default=90, ge=1, le=3650)
    verification_status: str | None = Field(default=None, max_length=32)
    change_note: str = Field(default="在线编辑热更新", max_length=256)
    updated_by: str = Field(default="merchant_admin", max_length=64)


class KBDocumentRollbackRequest(BaseModel):
    target_version: int | None = Field(default=None, ge=1, description="指定目标版本号，留空则回滚至上一版")
    operator: str = Field(default="merchant_admin", max_length=64)


def _sse_event(event_type: str, data: dict[str, Any]) -> str:
    return f"event: {event_type}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@app.get("/health")
async def health():
    today_tokens = await _get_today_tokens_used()
    cfg = merchant_config_center.get_config()
    return {
        "status": "ok",
        "milestone": "M4.5-v2",
        "database_backend": "postgresql" if settings.is_postgres else "sqlite",
        "checkpointer_backend": get_checkpointer_backend(),
        "redis_backend": redis_guard.backend,
        "circuit_breaker": model_router.get_circuit_status(),
        "kb_chunks": len(retriever.chunks),
        "mcp_tools": sorted(ALLOWED_TOOLS),
        "active_platform": cfg.active_platform,
        "supported_platforms": list(SUPPORTED_PLATFORMS),
        "run_mode": cfg.run_mode,
        "config_version": cfg.config_version,
        "high_risk_refund_threshold": cfg.high_risk_refund_threshold,
        "embedding_provider": settings.embedding_provider,
        "fast_llm_model": cfg.llm_override.get("fast", {}).get("model") or settings.fast_llm_model,
        "today_tokens_used": today_tokens,
        "daily_token_budget": cfg.daily_token_budget,
    }


@app.get("/api/merchant/config")
async def get_merchant_config():
    """读取当前商家动态配置（脱敏返回，绝不回显明文 API Key）。"""
    return merchant_config_center.get_config().to_public_dict()


@app.put("/api/merchant/config")
async def update_merchant_config(req: MerchantConfigUpdateRequest):
    """零代码修改商家配置并热加载生效（免改 .env、免重启服务）。"""
    patch = req.model_dump(exclude_none=True)
    try:
        updated = await merchant_config_center.update_config(patch)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return updated.to_public_dict()


@app.get("/api/merchant/prohibited-words")
async def list_prohibited_words(
    platform: str | None = Query(default=None, description="按平台过滤（taobao/pdd/douyin/common）"),
    enabled_only: bool = Query(default=False, description="是否仅返回启用规则"),
):
    if platform and platform.strip().lower() not in KB_PLATFORMS:
        raise HTTPException(status_code=422, detail=f"不支持的平台: {platform}")
    items = merchant_config_center.get_prohibited_words(platform=platform, enabled_only=enabled_only)
    return {"count": len(items), "items": items}


@app.post("/api/merchant/prohibited-words")
async def upsert_prohibited_word(req: ProhibitedWordUpsertRequest):
    try:
        item = await merchant_config_center.upsert_prohibited_word(req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"ok": True, "item": item}


@app.delete("/api/merchant/prohibited-words/{rule_id}")
async def delete_prohibited_word(rule_id: str):
    deleted = await merchant_config_center.delete_prohibited_word(rule_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"未找到违禁词规则 {rule_id}")
    return {"ok": True, "rule_id": rule_id}


@app.get("/api/demo/users")
async def list_demo_users(
    platform: str | None = Query(default=None, description="按电商平台过滤买家与订单（taobao/pdd/douyin）"),
):
    """供控制台渲染买家身份切换器及订单上下文卡片（支持按 platform 过滤）。"""
    plat_filter = normalize_platform(platform) if platform else None
    async with AsyncSessionLocal() as session:
        stmt = select(Order).order_by(Order.user_id.asc(), Order.created_at.desc())
        if plat_filter:
            stmt = stmt.where(Order.platform == plat_filter)
        orders = (await session.execute(stmt)).scalars().all()
        products = {p.sku_id: p for p in (await session.execute(select(Product))).scalars().all()}

    users_map: dict[str, dict[str, Any]] = {}
    for o in orders:
        p = products.get(o.sku_id)
        entry = users_map.setdefault(
            o.user_id,
            {"user_id": o.user_id, "user_tier": o.user_tier, "orders": []},
        )
        entry["orders"].append(
            {
                "order_id": o.order_id,
                "platform": o.platform,
                "product_name": p.name if p else o.sku_id,
                "category": p.category if p else "",
                "payable_amount": o.payable_amount,
                "status": o.status,
                "supports_7d_return": p.supports_7d_return if p else True,
            }
        )
    return {"platform": plat_filter, "users": list(users_map.values())}


@app.get("/api/kb/chunk")
async def get_kb_chunk(chunk_id: str = Query(..., min_length=1, description="片段 ID，例如 refund_policy#c03")):
    """前端点击 [doc_id#cXX] 溯源徽章时返回对应知识库切片原文、官方出处与核验状态。"""
    chunk = retriever.chunk_by_id.get(chunk_id)
    if chunk is None:
        raise HTTPException(status_code=404, detail=f"未找到知识库片段 {chunk_id}")
    exp = compute_expiry_info(chunk.verified_at, chunk.expires_days)
    return {
        "chunk_id": chunk.chunk_id,
        "doc_id": chunk.doc_id,
        "platform": chunk.platform,
        "doc_title": chunk.doc_title,
        "section_title": chunk.section_title,
        "content": chunk.content,
        "source_authority": chunk.source_authority,
        "source_url": chunk.source_url,
        "verified_at": chunk.verified_at,
        "expires_days": chunk.expires_days,
        "verification_status": chunk.verification_status,
        **exp,
    }


@app.get("/api/kb/documents")
async def list_kb_documents(
    platform: str | None = Query(default=None, description="可选平台过滤（taobao/pdd/douyin/common）"),
    reference_date: str | None = Query(default=None, description="可选参考日期 YYYY-MM-DD（用于过期提醒核验）"),
):
    """查询多平台知识库文档列表、官方出处、核验日期与 90 天过期黄标提醒状态。"""
    ref_now = None
    if reference_date:
        try:
            ref_now = datetime.strptime(reference_date.strip()[:10], "%Y-%m-%d")
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="reference_date 格式须为 YYYY-MM-DD") from exc

    plat_filter = None
    if platform:
        cleaned = platform.strip().lower()
        if cleaned not in KB_PLATFORMS:
            raise HTTPException(status_code=422, detail=f"不支持的平台: {platform}")
        plat_filter = cleaned

    async with AsyncSessionLocal() as session:
        stmt = select(KBDocument).order_by(KBDocument.platform.asc(), KBDocument.doc_id.asc())
        if plat_filter:
            stmt = stmt.where(KBDocument.platform == plat_filter)
        rows = (await session.execute(stmt)).scalars().all()

    items = []
    expired_count = 0
    for r in rows:
        exp = compute_expiry_info(r.verified_at, r.expires_days, now=ref_now)
        if exp["is_expired"]:
            expired_count += 1
        items.append(
            {
                "doc_id": r.doc_id,
                "platform": r.platform,
                "title": r.title,
                "source_authority": r.source_authority,
                "source_url": r.source_url,
                "verified_at": r.verified_at.strftime("%Y-%m-%d") if r.verified_at else "",
                "expires_days": r.expires_days,
                "verification_status": r.verification_status,
                "version": r.version,
                "updated_by": r.updated_by,
                "updated_at": r.updated_at.isoformat(sep=" ", timespec="seconds"),
                **exp,
            }
        )
    return {
        "count": len(items),
        "expired_count": expired_count,
        "items": items,
    }


@app.get("/api/kb/documents/{doc_id}")
async def get_kb_document(doc_id: str):
    detail = await get_kb_document_detail(doc_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"未找到知识库文档 {doc_id}")
    return detail


@app.put("/api/kb/documents/{doc_id}")
async def save_kb_document(doc_id: str, req: KBDocumentSaveRequest):
    """在线编辑/新建知识库文档并自动留存版本快照 + 秒级重建 BM25/pgvector 检索索引（免重启生效）。"""
    try:
        return await upsert_kb_document_and_reload(retriever, doc_id=doc_id, payload=req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/kb/documents/{doc_id}/rollback")
async def rollback_kb_document(doc_id: str, req: KBDocumentRollbackRequest):
    """一键回滚知识库文档至上一版本（或指定快照版本）并热更新索引。"""
    try:
        return await rollback_kb_document_and_reload(
            retriever,
            doc_id=doc_id,
            target_version=req.target_version,
            operator=req.operator,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/analytics/roi")
async def get_roi_report():
    """老板视角 ROI 拦截战报：全部核心数字实时聚合自数据库真实记录（绝无静态假数据）。"""
    async with AsyncSessionLocal() as session:
        traces = (await session.execute(select(AgentTrace))).scalars().all()
        approvals = (await session.execute(select(ApprovalRecord))).scalars().all()
        kb_docs = (await session.execute(select(KBDocument))).scalars().all()
        pw_count = int(await session.scalar(select(func.count()).select_from(ProhibitedWordRule)) or 0)

    total_sessions = len(traces)
    auto_resolved = sum(1 for t in traces if t.status == "SUCCESS")
    copilot_assisted = sum(1 for t in traces if t.status in ("DRAFT_READY", "SENT_BY_COPILOT"))
    prohibited_blocks = sum(
        1 for t in traces if t.guard_hit_type in ("PROHIBITED_WORD_INPUT", "PROHIBITED_WORD_OUTPUT")
    )
    emotion_handoffs = sum(1 for t in traces if t.guard_hit_type == "EMOTION_ESCALATION")
    idor_blocks = sum(1 for t in traces if t.guard_hit_type == "IDOR_BLOCKED")
    emergency_stops = sum(1 for t in traces if t.guard_hit_type == "EMERGENCY_STOP")
    total_ai_cost = round(sum(float(t.estimated_cost_cny or 0.0) for t in traces), 4)
    avg_latency_ms = int(sum(int(t.latency_ms or 0) for t in traces) / total_sessions) if total_sessions else 0

    # 高危退款拦截资金明细（来自 approval_records 真实记录）
    high_risk_count = len(approvals)
    high_risk_total_amount = round(sum(float(a.amount or 0.0) for a in approvals), 2)
    high_risk_rejected_amount = round(
        sum(float(a.amount or 0.0) for a in approvals if a.status == "REJECTED"), 2
    )
    high_risk_pending_amount = round(
        sum(float(a.amount or 0.0) for a in approvals if a.status == "PENDING"), 2
    )
    high_risk_approved_amount = round(
        sum(float(a.amount or 0.0) for a in approvals if a.status == "APPROVED"), 2
    )

    # 人工工时节省透明估算：自动闭环按 4 分钟/单、副驾驶按 2 分钟/单，电商客服均薪 ¥30/小时（¥0.50/分钟）
    saved_minutes = auto_resolved * 4 + copilot_assisted * 2
    saved_hours = round(saved_minutes / 60.0, 2)
    estimated_labor_saved_cny = round(saved_minutes * 0.5, 2)
    auto_rate_pct = round((auto_resolved / total_sessions) * 100, 1) if total_sessions else 0.0

    # 分平台聚合
    by_platform: dict[str, dict[str, Any]] = {}
    for p in KB_PLATFORMS:
        p_traces = [t for t in traces if (t.platform or "common") == p]
        p_approvals = [a for a in approvals if (a.platform or "taobao") == p]
        by_platform[p] = {
            "platform": p,
            "sessions": len(p_traces),
            "auto_resolved": sum(1 for t in p_traces if t.status == "SUCCESS"),
            "guard_blocks": sum(1 for t in p_traces if bool(t.guard_hit_type)),
            "high_risk_amount_cny": round(sum(float(a.amount or 0.0) for a in p_approvals), 2),
        }

    # 知识库合规健康度
    verified_docs = sum(1 for d in kb_docs if d.verification_status == "VERIFIED")
    expired_docs = sum(1 for d in kb_docs if compute_expiry_info(d.verified_at, d.expires_days)["is_expired"])

    return {
        "generated_at": datetime.now().isoformat(sep=" ", timespec="seconds"),
        "database_backend": "postgresql" if settings.is_postgres else "sqlite",
        "overview": {
            "total_sessions": total_sessions,
            "auto_resolved_count": auto_resolved,
            "auto_resolve_rate_pct": auto_rate_pct,
            "copilot_assisted_count": copilot_assisted,
            "high_risk_refund_count": high_risk_count,
            "high_risk_refund_blocked_cny": high_risk_total_amount,
            "high_risk_rejected_saved_cny": high_risk_rejected_amount,
            "high_risk_pending_cny": high_risk_pending_amount,
            "high_risk_approved_cny": high_risk_approved_amount,
            "prohibited_word_blocks": prohibited_blocks,
            "emotion_escalation_handoffs": emotion_handoffs,
            "idor_blocks": idor_blocks,
            "emergency_stop_handoffs": emergency_stops,
            "total_risk_interceptions": high_risk_count + prohibited_blocks + emotion_handoffs + idor_blocks,
            "total_ai_cost_cny": total_ai_cost,
            "avg_latency_ms": avg_latency_ms,
            "estimated_saved_minutes": saved_minutes,
            "estimated_saved_hours": saved_hours,
            "estimated_labor_saved_cny": estimated_labor_saved_cny,
            "labor_formula_note": "自动闭环按 4 分钟/单、副驾驶按 2 分钟/单，按客服均薪 ¥30/小时（¥0.50/分钟）估算",
        },
        "by_platform": list(by_platform.values()),
        "compliance_health": {
            "kb_doc_count": len(kb_docs),
            "kb_chunk_count": len(retriever.chunks),
            "verified_official_docs": verified_docs,
            "expired_docs_count": expired_docs,
            "prohibited_word_rules_count": pw_count,
        },
    }


@app.post("/api/rag/query")
async def rag_query(req: RAGQueryRequest, request: Request):
    await _check_rate_limit(request)
    try:
        res = await qa_service.answer(
            query=req.query,
            top_k=req.top_k,
            mode=req.mode,
            platform=req.platform,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return {
        "query": res.query,
        "platform": req.platform or "all",
        "answer": res.answer,
        "refused": res.refused,
        "citations": res.citations,
        "invalid_citations": res.invalid_citations,
        "model": res.model,
        "latency_ms": res.latency_ms,
        "retrieved_chunks": [
            {
                "chunk_id": item.chunk.chunk_id,
                "platform": item.chunk.platform,
                "section_title": item.chunk.section_title,
                "source_authority": item.chunk.source_authority,
                "source_url": item.chunk.source_url,
                "verified_at": item.chunk.verified_at,
                **compute_expiry_info(item.chunk.verified_at, item.chunk.expires_days),
                "score": round(item.score, 4),
                "bm25_score": round(item.bm25_score, 4),
                "vector_score": round(item.vector_score, 4),
            }
            for item in res.retrieved
        ],
    }


@app.post("/api/chat/stream")
async def chat_stream(req: ChatStreamRequest, request: Request):
    """SSE 实时流式推送 Agent 规划思考、工具调用、RAG 溯源、高风险审批挂起与最终总结。"""
    await _check_rate_limit(request)
    await _check_daily_token_budget()

    graph = get_agent_graph()
    initial_state, thread_id = make_initial_state(
        user_query=req.query,
        thread_id=req.thread_id,
        user_id=req.user_id,
        attached_order_id=req.attached_order_id,
        platform=req.platform,
    )
    config = {"configurable": {"thread_id": thread_id}}

    async def event_generator() -> AsyncGenerator[str, None]:
        yield _sse_event(
            "session",
            {
                "thread_id": thread_id,
                "trace_id": initial_state["trace_id"],
                "platform": initial_state["platform"],
                "run_mode": initial_state["run_mode"],
                "query": req.query,
                "user_id": initial_state["user_id"],
                "attached_order_id": initial_state["attached_order_id"],
            },
        )
        try:
            async for update in graph.astream(initial_state, config=config, stream_mode="updates"):
                if "__interrupt__" in update:
                    interrupts = update["__interrupt__"]
                    first = interrupts[0] if interrupts else None
                    payload = getattr(first, "value", first)
                    yield _sse_event(
                        "approval_required",
                        payload if isinstance(payload, dict) else {"detail": str(payload)},
                    )
                    return

                for node_name, node_out in update.items():
                    if not isinstance(node_out, dict):
                        continue

                    if node_name == "intake_guard":
                        g_events = node_out.get("guard_events") or []
                        if g_events:
                            yield _sse_event(
                                "guard_event",
                                {
                                    "platform": node_out.get("platform"),
                                    "run_mode": node_out.get("run_mode"),
                                    "guard_hit_type": node_out.get("guard_hit_type"),
                                    "handoff_reason": node_out.get("handoff_reason", ""),
                                    "suggested_draft": node_out.get("suggested_draft", ""),
                                    "events": g_events,
                                },
                            )

                    elif node_name == "validate_plan":
                        if node_out.get("validation_error"):
                            yield _sse_event(
                                "thought",
                                {
                                    "node": "validate_plan",
                                    "ok": False,
                                    "retry_count": node_out.get("retry_count", 0),
                                    "error": node_out["validation_error"],
                                },
                            )
                        elif node_out.get("plan"):
                            plan = node_out["plan"]
                            yield _sse_event(
                                "thought",
                                {
                                    "node": "validate_plan",
                                    "ok": True,
                                    "thought": plan.get("thought"),
                                    "action": plan.get("action"),
                                    "tool_name": plan.get("tool_name"),
                                },
                            )
                            if plan.get("action") == "call_tool":
                                yield _sse_event(
                                    "tool_call",
                                    {
                                        "tool_name": plan.get("tool_name"),
                                        "tool_args": plan.get("tool_args"),
                                    },
                                )

                    elif node_name == "tool_exec":
                        obs_list = node_out.get("tool_observations") or []
                        if obs_list:
                            latest = obs_list[-1]
                            yield _sse_event(
                                "tool_result",
                                {
                                    "step": latest.get("step"),
                                    "tool_name": latest.get("tool_name"),
                                    "ok": latest.get("ok"),
                                    "result": latest.get("result"),
                                },
                            )

                    elif node_name == "finalize":
                        snapshot = await graph.aget_state(config)
                        vals = snapshot.values if snapshot else {}
                        yield _sse_event(
                            "final",
                            {
                                "thread_id": thread_id,
                                "trace_id": initial_state["trace_id"],
                                "platform": vals.get("platform", initial_state["platform"]),
                                "run_mode": vals.get("run_mode", initial_state["run_mode"]),
                                "status": node_out.get("status"),
                                "delivery_mode": node_out.get("delivery_mode", "AUTO_SENT"),
                                "buyer_sent": bool(node_out.get("buyer_sent", True)),
                                "handoff_reason": node_out.get("handoff_reason", ""),
                                "suggested_draft": node_out.get("suggested_draft", ""),
                                "guard_hit_type": node_out.get("guard_hit_type", ""),
                                "guard_events": node_out.get("guard_events", []),
                                "saved_loss_cny": node_out.get("saved_loss_cny", 0.0),
                                "answer": node_out.get("final_answer"),
                                "buyer_reply": node_out.get("buyer_reply") or node_out.get("final_answer"),
                                "audit_payload": node_out.get("audit_payload") or {},
                                "citations": node_out.get("citations", []),
                                "invalid_citations": node_out.get("invalid_citations", []),
                                "prompt_tokens": vals.get("prompt_tokens", 0),
                                "completion_tokens": vals.get("completion_tokens", 0),
                                "estimated_cost_cny": vals.get("estimated_cost_cny", 0.0),
                                "model_tier": vals.get("last_model_tier", "fast"),
                                "model_name": vals.get("last_model_name", settings.fast_llm_model),
                            },
                        )
        except Exception as exc:
            yield _sse_event("error", {"message": str(exc)})

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/copilot/send")
async def copilot_send_reply(req: CopilotSendRequest):
    """客服副驾驶/人工接管确认发送接口：人工编辑草稿后发送前同样强制经过出站违禁词防火墙。"""
    plat = normalize_platform(req.platform or merchant_config_center.get_config().active_platform)
    outbound = sanitize_outbound_reply(req.content.strip(), platform=plat)
    if outbound["triggered"] and outbound["action"] == "BLOCK_AND_REPLACE":
        return {
            "ok": False,
            "blocked": True,
            "platform": plat,
            "hits": outbound["hits"],
            "safe_suggestion": outbound["sanitized_text"],
            "message": "草稿命中平台违禁/导流红线，已被出站防火墙拦截，请修改后再发送。",
        }

    sent_text = outbound["sanitized_text"]
    if req.trace_id:
        async with AsyncSessionLocal() as session:
            trace = await session.get(AgentTrace, req.trace_id)
            if trace is not None:
                steps = json.loads(trace.steps_json or "[]")
                steps.append(
                    {
                        "node": "copilot_send",
                        "operator": req.operator,
                        "platform": plat,
                        "rewritten": outbound["triggered"],
                        "sent_preview": sent_text[:160],
                    }
                )
                trace.steps_json = json.dumps(steps, ensure_ascii=False)
                trace.status = "SENT_BY_COPILOT"
                await session.commit()

    return {
        "ok": True,
        "blocked": False,
        "platform": plat,
        "operator": req.operator,
        "rewritten": outbound["triggered"],
        "hits": outbound["hits"],
        "sent_content": sent_text,
    }


@app.get("/api/approvals")
async def list_approvals(status: str | None = Query(default=None, description="按状态过滤：PENDING/APPROVED/REJECTED")):
    async with AsyncSessionLocal() as session:
        stmt = select(ApprovalRecord).order_by(ApprovalRecord.created_at.desc())
        if status:
            stmt = stmt.where(ApprovalRecord.status == status.upper())
        rows = (await session.execute(stmt)).scalars().all()
        return {
            "count": len(rows),
            "items": [
                {
                    "approval_id": r.approval_id,
                    "thread_id": r.thread_id,
                    "order_id": r.order_id,
                    "action_type": r.action_type,
                    "amount": r.amount,
                    "reason": r.reason,
                    "status": r.status,
                    "reviewer": r.reviewer,
                    "idempotency_key": r.idempotency_key,
                    "created_at": r.created_at.isoformat(sep=" "),
                    "decided_at": r.decided_at.isoformat(sep=" ") if r.decided_at else None,
                }
                for r in rows
            ],
        }


@app.post("/api/approvals/{approval_id}/decision")
async def decide_approval(approval_id: str, req: ApprovalDecisionRequest):
    """批准或驳回挂起的高风险操作；Redis 分布式锁 + 数据库主键唯一约束双保险防并发重复退款。"""
    async with redis_guard.distributed_lock(f"approval:{approval_id}", ttl_sec=20, wait_timeout_sec=12.0) as locked:
        if not locked:
            raise HTTPException(status_code=409, detail="该审批单正在处理中，请勿并发重复提交。")

        async with AsyncSessionLocal() as session:
            rec = await session.get(ApprovalRecord, approval_id)
            if rec is None:
                raise HTTPException(status_code=404, detail=f"未找到审批单 {approval_id}")

            if rec.status != "PENDING":
                if rec.status == "APPROVED" and req.decision == "APPROVE":
                    replay_res = await call_mcp_tool(
                        "create_refund_request",
                        {
                            "order_id": rec.order_id,
                            "amount": rec.amount,
                            "reason": rec.reason,
                            "idempotency_key": rec.idempotency_key,
                            "approved_by": rec.reviewer or req.reviewer,
                        },
                    )
                    return {
                        "approval_id": rec.approval_id,
                        "thread_id": rec.thread_id,
                        "status": rec.status,
                        "idempotency_key": rec.idempotency_key,
                        "idempotent_replay": True,
                        "refund_result": replay_res,
                        "lock_backend": redis_guard.backend,
                        "message": "该审批单已批准并完成退款，本次重复提交命中幂等保护，未产生重复退款。",
                    }
                return {
                    "approval_id": rec.approval_id,
                    "thread_id": rec.thread_id,
                    "status": rec.status,
                    "idempotency_key": rec.idempotency_key,
                    "idempotent_replay": True,
                    "lock_backend": redis_guard.backend,
                    "message": f"该审批单当前已处于终态 {rec.status}，忽略重复操作。",
                }

            thread_id = rec.thread_id
            idempotency_key = rec.idempotency_key

        graph = get_agent_graph()
        config = {"configurable": {"thread_id": thread_id}}
        snapshot = await graph.aget_state(config)
        if not snapshot or not snapshot.next:
            async with AsyncSessionLocal() as session:
                rec = await session.get(ApprovalRecord, approval_id)
                if rec is None:
                    raise HTTPException(status_code=404, detail=f"未找到审批单 {approval_id}")
                new_status = "APPROVED" if req.decision == "APPROVE" else "REJECTED"
                rec.status = new_status
                rec.reviewer = req.reviewer
                rec.decided_at = datetime.now()
                await session.commit()
                order_id, amount, reason = rec.order_id, rec.amount, rec.reason

            refund_result = None
            if req.decision == "APPROVE":
                refund_result = await call_mcp_tool(
                    "create_refund_request",
                    {
                        "order_id": order_id,
                        "amount": amount,
                        "reason": reason,
                        "idempotency_key": idempotency_key,
                        "approved_by": req.reviewer,
                    },
                )
            return {
                "approval_id": approval_id,
                "thread_id": thread_id,
                "status": "APPROVED" if req.decision == "APPROVE" else "REJECTED",
                "idempotency_key": idempotency_key,
                "idempotent_replay": False,
                "lock_backend": redis_guard.backend,
                "resumed_from_checkpoint": False,
                "refund_result": refund_result,
                "final_answer": (
                    f"审批单 {approval_id} 已批准并执行幂等退款（工单号 {refund_result.get('ticket_id')}）。"
                    if req.decision == "APPROVE" and refund_result
                    else f"审批单 {approval_id} 已被 {req.reviewer} 驳回。"
                ),
            }

        resumed = await resume_agent_after_approval(
            thread_id=thread_id,
            decision=req.decision,
            reviewer=req.reviewer,
            comment=req.comment,
        )

        refund_result = None
        for obs in reversed(resumed.get("tool_observations") or []):
            if obs.get("tool_name") == "create_refund_request":
                refund_result = obs.get("result")
                break

        return {
            "approval_id": approval_id,
            "thread_id": thread_id,
            "trace_id": resumed.get("trace_id"),
            "status": "APPROVED" if req.decision == "APPROVE" else "REJECTED",
            "idempotency_key": idempotency_key,
            "idempotent_replay": False,
            "lock_backend": redis_guard.backend,
            "resumed_from_checkpoint": True,
            "refund_result": refund_result,
            "final_answer": resumed.get("final_answer"),
            "prompt_tokens": resumed.get("prompt_tokens", 0),
            "completion_tokens": resumed.get("completion_tokens", 0),
            "estimated_cost_cny": resumed.get("estimated_cost_cny", 0.0),
        }


@app.get("/api/traces")
async def list_traces(limit: int = Query(default=20, ge=1, le=100)):
    async with AsyncSessionLocal() as session:
        stmt = select(AgentTrace).order_by(AgentTrace.created_at.desc()).limit(limit)
        rows = (await session.execute(stmt)).scalars().all()
        return {
            "count": len(rows),
            "items": [
                {
                    "trace_id": r.trace_id,
                    "session_id": r.session_id,
                    "platform": r.platform,
                    "run_mode": r.run_mode,
                    "user_query": r.user_query,
                    "model_tier": r.model_tier,
                    "model_name": r.model_name,
                    "prompt_tokens": r.prompt_tokens,
                    "completion_tokens": r.completion_tokens,
                    "estimated_cost_cny": r.estimated_cost_cny,
                    "latency_ms": r.latency_ms,
                    "guard_hit_type": r.guard_hit_type,
                    "saved_loss_cny": r.saved_loss_cny,
                    "status": r.status,
                    "steps": json.loads(r.steps_json),
                    "created_at": r.created_at.isoformat(sep=" "),
                }
                for r in rows
            ],
        }


@app.get("/api/traces/{trace_id}")
async def get_trace(trace_id: str):
    async with AsyncSessionLocal() as session:
        row = await session.get(AgentTrace, trace_id)
        if row is None:
            raise HTTPException(status_code=404, detail=f"未找到轨迹 {trace_id}")
        return {
            "trace_id": row.trace_id,
            "session_id": row.session_id,
            "platform": row.platform,
            "run_mode": row.run_mode,
            "user_query": row.user_query,
            "model_tier": row.model_tier,
            "model_name": row.model_name,
            "prompt_tokens": row.prompt_tokens,
            "completion_tokens": row.completion_tokens,
            "estimated_cost_cny": row.estimated_cost_cny,
            "latency_ms": row.latency_ms,
            "guard_hit_type": row.guard_hit_type,
            "saved_loss_cny": row.saved_loss_cny,
            "status": row.status,
            "steps": json.loads(row.steps_json),
            "created_at": row.created_at.isoformat(sep=" "),
        }


@app.get("/api/eval/report")
async def get_eval_report():
    """读取最近一次 30 条 Golden Dataset 自动化对比评测报告。"""
    report_path = PROJECT_ROOT / "data" / "eval" / "latest_report.json"
    if not report_path.exists():
        raise HTTPException(status_code=404, detail="尚未生成评测报告，请先运行 scripts/run_benchmark.sh")
    return json.loads(report_path.read_text(encoding="utf-8"))


@app.get("/api/sandbox/artifacts/{filename}")
async def get_sandbox_artifact(filename: str):
    """提供 aegis-sandbox 联动生成的财务对账图表等产物只读下载（防路径穿越）。"""
    safe_name = Path(filename).name
    target = PROJECT_ROOT / "data" / "artifacts" / "sandbox" / safe_name
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail=f"未找到沙箱产物 {safe_name}")
    return FileResponse(str(target))


# 托管前端静态构建产物（frontend/dist），支持单端口开发与 Docker 公网一键部署
FRONTEND_DIST = PROJECT_ROOT / "frontend" / "dist"
if (FRONTEND_DIST / "assets").exists():
    app.mount("/assets", StaticFiles(directory=str(FRONTEND_DIST / "assets")), name="assets")


@app.get("/")
async def serve_spa_root():
    index_html = FRONTEND_DIST / "index.html"
    if index_html.exists():
        return FileResponse(str(index_html))
    return {"message": "OpsPilot API is running. Visit /docs or build frontend/dist for the console UI."}
