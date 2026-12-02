import json
from typing import Any, AsyncGenerator

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.agent.graph import agent_graph, make_initial_state, resume_agent_after_approval
from app.agent.schemas import ApprovalDecisionRequest
from app.config import settings
from app.db.models import AgentTrace, ApprovalRecord
from app.db.session import AsyncSessionLocal
from app.mcp_tools.server import ALLOWED_TOOLS, call_mcp_tool, get_shared_retriever
from app.rag.qa import RAGQAService

app = FastAPI(title="OpsPilot API (Milestone 2)", version="0.2.0")

retriever = get_shared_retriever()
qa_service = RAGQAService(retriever=retriever)


class RAGQueryRequest(BaseModel):
    query: str = Field(..., min_length=1, description="用户查询问题")
    top_k: int = Field(default=3, ge=1, le=8, description="召回片段数量")
    mode: str = Field(default="hybrid", pattern="^(bm25|vector|hybrid)$", description="检索模式")


class ChatStreamRequest(BaseModel):
    query: str = Field(..., min_length=1, description="用户自然语言工单/对账/退款请求")
    thread_id: str | None = Field(default=None, description="可选会话线程 ID")


def _sse_event(event_type: str, data: dict[str, Any]) -> str:
    return f"event: {event_type}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "milestone": "M2",
        "kb_chunks": len(retriever.chunks),
        "mcp_tools": sorted(ALLOWED_TOOLS),
        "high_risk_refund_threshold": settings.high_risk_refund_threshold,
        "embedding_provider": settings.embedding_provider,
        "fast_llm_model": settings.fast_llm_model,
    }


@app.post("/api/rag/query")
async def rag_query(req: RAGQueryRequest):
    try:
        res = await qa_service.answer(query=req.query, top_k=req.top_k, mode=req.mode)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return {
        "query": res.query,
        "answer": res.answer,
        "refused": res.refused,
        "citations": res.citations,
        "invalid_citations": res.invalid_citations,
        "model": res.model,
        "latency_ms": res.latency_ms,
        "retrieved_chunks": [
            {
                "chunk_id": item.chunk.chunk_id,
                "section_title": item.chunk.section_title,
                "score": round(item.score, 4),
                "bm25_score": round(item.bm25_score, 4),
                "vector_score": round(item.vector_score, 4),
            }
            for item in res.retrieved
        ],
    }


@app.post("/api/chat/stream")
async def chat_stream(req: ChatStreamRequest):
    """SSE 实时流式推送 Agent 规划思考、工具调用、RAG 溯源、高风险审批挂起与最终总结。"""
    initial_state, thread_id = make_initial_state(user_query=req.query, thread_id=req.thread_id)
    config = {"configurable": {"thread_id": thread_id}}

    async def event_generator() -> AsyncGenerator[str, None]:
        yield _sse_event(
            "session",
            {
                "thread_id": thread_id,
                "trace_id": initial_state["trace_id"],
                "query": req.query,
            },
        )
        try:
            async for update in agent_graph.astream(initial_state, config=config, stream_mode="updates"):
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

                    if node_name == "validate_plan":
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
                        snapshot = await agent_graph.aget_state(config)
                        vals = snapshot.values if snapshot else {}
                        yield _sse_event(
                            "final",
                            {
                                "thread_id": thread_id,
                                "trace_id": initial_state["trace_id"],
                                "status": node_out.get("status"),
                                "answer": node_out.get("final_answer"),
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
    """批准或驳回挂起的高风险操作；对同一审批单重复点击批准时严格触发幂等防重。"""
    async with AsyncSessionLocal() as session:
        rec = await session.get(ApprovalRecord, approval_id)
        if rec is None:
            raise HTTPException(status_code=404, detail=f"未找到审批单 {approval_id}")

        # 重复提交幂等保护：已批准单再次收到批准请求时，走相同 idempotency_key 重放，绝不二次落库退款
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
                    "message": "该审批单已批准并完成退款，本次重复提交命中幂等保护，未产生重复退款。",
                }
            return {
                "approval_id": rec.approval_id,
                "thread_id": rec.thread_id,
                "status": rec.status,
                "idempotency_key": rec.idempotency_key,
                "idempotent_replay": True,
                "message": f"该审批单当前已处于终态 {rec.status}，忽略重复操作。",
            }

        thread_id = rec.thread_id
        idempotency_key = rec.idempotency_key

    # 首次审批：调用 LangGraph Command(resume=...) 从断点精确恢复执行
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
                    "user_query": r.user_query,
                    "model_tier": r.model_tier,
                    "model_name": r.model_name,
                    "prompt_tokens": r.prompt_tokens,
                    "completion_tokens": r.completion_tokens,
                    "estimated_cost_cny": r.estimated_cost_cny,
                    "latency_ms": r.latency_ms,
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
            "user_query": row.user_query,
            "model_tier": row.model_tier,
            "model_name": row.model_name,
            "prompt_tokens": row.prompt_tokens,
            "completion_tokens": row.completion_tokens,
            "estimated_cost_cny": row.estimated_cost_cny,
            "latency_ms": row.latency_ms,
            "status": row.status,
            "steps": json.loads(row.steps_json),
            "created_at": row.created_at.isoformat(sep=" "),
        }
