from datetime import datetime
from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


class Product(Base):
    """1. 商品表：记录价格、类目及退换货属性（是否支持 7 天无理由、生鲜/定制标识）。"""

    __tablename__ = "products"

    sku_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    category: Mapped[str] = mapped_column(String(64), nullable=False)
    price: Mapped[float] = mapped_column(Float, nullable=False)
    supports_7d_return: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_perishable: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_custom_made: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class Order(Base):
    """2. 订单表：记录订单金额、优惠分摊、应付金额与签收时间。"""

    __tablename__ = "orders"

    order_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    user_tier: Mapped[str] = mapped_column(String(16), default="NORMAL", nullable=False)  # NORMAL / VIP / SVIP
    sku_id: Mapped[str] = mapped_column(ForeignKey("products.sku_id"), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    order_amount: Mapped[float] = mapped_column(Float, nullable=False)
    coupon_discount: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    payable_amount: Mapped[float] = mapped_column(Float, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)  # PAID / SHIPPED / DELIVERED / REFUNDED
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class PaymentLedger(Base):
    """3. 账单流水表：记录支付渠道实收与手续费，用于与订单表做跨表对账。"""

    __tablename__ = "payment_ledgers"

    ledger_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.order_id"), index=True, nullable=False)
    channel: Mapped[str] = mapped_column(String(32), nullable=False)  # ALIPAY / WECHAT_PAY / CARD
    paid_amount: Mapped[float] = mapped_column(Float, nullable=False)
    channel_fee: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)  # SUCCESS / REFUNDED / DISPUTED
    paid_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    remark: Mapped[str] = mapped_column(String(256), default="", nullable=False)


class AfterSalesTicket(Base):
    """4. 售后工单表：记录退货/退款/破损赔付等售后申请与处理状态。"""

    __tablename__ = "after_sales_tickets"

    ticket_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.order_id"), index=True, nullable=False)
    ticket_type: Mapped[str] = mapped_column(String(32), nullable=False)  # REFUND_ONLY / RETURN_REFUND / DAMAGE_CLAIM
    reason: Mapped[str] = mapped_column(String(256), nullable=False)
    requested_amount: Mapped[float] = mapped_column(Float, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)  # OPEN / PENDING_APPROVAL / APPROVED / REJECTED
    resolution: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class ApprovalRecord(Base):
    """5. 审批记录表：记录高风险写操作（如退款 > 200 元）的人工审批状态。"""

    __tablename__ = "approval_records"

    approval_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    thread_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.order_id"), index=True, nullable=False)
    action_type: Mapped[str] = mapped_column(String(32), nullable=False)  # CREATE_REFUND / ADJUST_LEDGER
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    reason: Mapped[str] = mapped_column(String(256), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="PENDING", nullable=False)  # PENDING / APPROVED / REJECTED
    reviewer: Mapped[str | None] = mapped_column(String(64), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class IdempotencyRecord(Base):
    """6. 幂等键表：防止审批恢复或接口重试导致重复退款/重复写入。"""

    __tablename__ = "idempotency_records"

    idempotency_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    operation: Mapped[str] = mapped_column(String(64), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    response_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class AgentTrace(Base):
    """7. Agent 轨迹表：记录每次调用的模型档位、耗时、Token、费用与执行步骤。"""

    __tablename__ = "agent_traces"

    trace_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    user_query: Mapped[str] = mapped_column(Text, nullable=False)
    model_tier: Mapped[str] = mapped_column(String(16), nullable=False)  # fast / strong
    model_name: Mapped[str] = mapped_column(String(64), nullable=False)
    steps_json: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    estimated_cost_cny: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)  # SUCCESS / REFUSED / PENDING_APPROVAL / ERROR
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class ConversationMemory(Base):
    """8. 多轮对话记忆表（v2）：维护历史压缩摘要 + 最近滑动窗口轮次，防止长对话撑爆上下文。"""

    __tablename__ = "conversation_memories"

    thread_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    recent_turns_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    turn_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
