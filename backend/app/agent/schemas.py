from typing import Any, Literal
from pydantic import BaseModel, Field, model_validator


class AgentPlan(BaseModel):
    """Pydantic v2 严格校验 LLM 的每一步规划输出，格式或参数错误将触发自纠错重试。"""

    thought: str = Field(..., min_length=1, description="本步简短分析思考")
    action: Literal["call_tool", "final_answer"] = Field(..., description="下一步动作类型")
    tool_name: Literal[
        "list_user_orders",
        "query_order",
        "reconcile_order_payment",
        "search_knowledge_base",
        "create_refund_request",
        "run_reconciliation_code_in_sandbox",
    ] | None = Field(default=None, description="当 action=call_tool 时的目标工具名")
    tool_args: dict[str, Any] = Field(default_factory=dict, description="工具入参字典")
    answer: str | None = Field(default=None, description="当 action=final_answer 时给买家的自然口语回复（不含 Markdown 与内部编号）")
    citations: list[str] = Field(default_factory=list, description="供后台审计溯源的知识库片段 ID 列表，例如 ['platform_taobao_rules#c01']")

    @model_validator(mode="after")
    def validate_action_fields(self) -> "AgentPlan":
        if self.action == "call_tool":
            if not self.tool_name:
                raise ValueError("action 为 call_tool 时必须提供 tool_name")

            args = self.tool_args or {}
            if self.tool_name == "list_user_orders":
                if not str(args.get("user_id", "")).strip():
                    raise ValueError("list_user_orders 必须提供非空字符串参数 user_id")
            elif self.tool_name in ("query_order", "reconcile_order_payment"):
                if not str(args.get("order_id", "")).strip():
                    raise ValueError(f"{self.tool_name} 必须提供非空字符串参数 order_id")
            elif self.tool_name == "search_knowledge_base":
                if not str(args.get("query", "")).strip():
                    raise ValueError("search_knowledge_base 必须提供非空字符串参数 query")
            elif self.tool_name == "create_refund_request":
                if not str(args.get("order_id", "")).strip():
                    raise ValueError("create_refund_request 必须提供非空 order_id")
                try:
                    amt = float(args.get("amount"))
                except (TypeError, ValueError) as exc:
                    raise ValueError("create_refund_request 必须提供数字类型参数 amount") from exc
                if amt <= 0:
                    raise ValueError("create_refund_request 的 amount 必须大于 0")
                if not str(args.get("reason", "")).strip():
                    raise ValueError("create_refund_request 必须提供非空 reason")
        else:
            if not (self.answer and self.answer.strip()):
                raise ValueError("action 为 final_answer 时必须提供非空 answer")

        return self


class ApprovalDecisionRequest(BaseModel):
    decision: Literal["APPROVE", "REJECT"] = Field(..., description="审批动作：APPROVE 或 REJECT")
    reviewer: str = Field(default="ops_lead", min_length=1, max_length=64, description="审批人")
    comment: str = Field(default="", max_length=256, description="审批备注")
