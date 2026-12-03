import asyncio
import json
from datetime import datetime, timedelta
from sqlalchemy import func, select

from app.db.models import (
    AfterSalesTicket,
    AgentTrace,
    ApprovalRecord,
    ConversationMemory,
    IdempotencyRecord,
    KBDocument,
    KBDocumentVersion,
    MerchantConfig,
    Order,
    PaymentLedger,
    Product,
    ProhibitedWordRule,
)
from app.config import settings
from app.db.migrate import seed_m45_defaults
from app.db.session import AsyncSessionLocal, Base, engine


async def init_and_seed() -> None:
    """重建 8 张核心业务/治理表并写入覆盖典型边界场景的模拟数据（支持 SQLite 与 PostgreSQL）。"""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)

    now = datetime(2026, 12, 2, 12, 0, 0)

    products = [
        Product(
            sku_id="SKU-1001",
            name="降噪蓝牙耳机 Pro",
            category="3C数码",
            price=399.0,
            supports_7d_return=True,
            is_perishable=False,
            is_custom_made=False,
        ),
        Product(
            sku_id="SKU-1002",
            name="便携保温杯 500ml",
            category="家居日用",
            price=129.0,
            supports_7d_return=True,
            is_perishable=False,
            is_custom_made=False,
        ),
        Product(
            sku_id="SKU-1003",
            name="智利车厘子 3J 礼盒 2.5kg",
            category="生鲜水果",
            price=259.0,
            supports_7d_return=False,
            is_perishable=True,
            is_custom_made=False,
        ),
        Product(
            sku_id="SKU-1004",
            name="企业刻字定制机械键盘",
            category="定制数码",
            price=580.0,
            supports_7d_return=False,
            is_perishable=False,
            is_custom_made=True,
        ),
        Product(
            sku_id="SKU-1005",
            name="人体工学护腰靠垫",
            category="办公家居",
            price=169.0,
            supports_7d_return=True,
            is_perishable=False,
            is_custom_made=False,
        ),
    ]

    orders = [
        # 场景 A：正常签收 3 天内、低额（<=200），符合 7 天无理由自动退（淘宝/天猫）
        Order(
            order_id="ORD-20261129-001",
            user_id="U-1001",
            user_tier="NORMAL",
            platform="taobao",
            sku_id="SKU-1002",
            quantity=1,
            order_amount=129.0,
            coupon_discount=10.0,
            payable_amount=119.0,
            status="DELIVERED",
            created_at=now - timedelta(days=5),
            delivered_at=now - timedelta(days=3),
        ),
        # 场景 B：高额退款订单（实付 369 > 200 元阈值），须触发人工审批（拼多多）
        Order(
            order_id="ORD-20261128-002",
            user_id="U-1002",
            user_tier="VIP",
            platform="pdd",
            sku_id="SKU-1001",
            quantity=1,
            order_amount=399.0,
            coupon_discount=30.0,
            payable_amount=369.0,
            status="DELIVERED",
            created_at=now - timedelta(days=6),
            delivered_at=now - timedelta(days=2),
        ),
        # 场景 C：已签收 12 天，超过 7 天无理由退货期（抖音电商）
        Order(
            order_id="ORD-20261115-003",
            user_id="U-1003",
            user_tier="NORMAL",
            platform="douyin",
            sku_id="SKU-1005",
            quantity=1,
            order_amount=169.0,
            coupon_discount=0.0,
            payable_amount=169.0,
            status="DELIVERED",
            created_at=now - timedelta(days=17),
            delivered_at=now - timedelta(days=12),
        ),
        # 场景 D：账单金额不平（订单应付 259，支付流水实收 279，多扣 20 元）且为生鲜商品（拼多多）
        Order(
            order_id="ORD-20261130-004",
            user_id="U-1004",
            user_tier="SVIP",
            platform="pdd",
            sku_id="SKU-1003",
            quantity=1,
            order_amount=259.0,
            coupon_discount=0.0,
            payable_amount=259.0,
            status="DELIVERED",
            created_at=now - timedelta(days=2),
            delivered_at=now - timedelta(hours=18),
        ),
        # 场景 E：支付重复扣款（应付 580，流水出现两笔 580，合计多扣 580）且为定制商品（淘宝/天猫）
        Order(
            order_id="ORD-20261127-005",
            user_id="U-1005",
            user_tier="VIP",
            platform="taobao",
            sku_id="SKU-1004",
            quantity=1,
            order_amount=580.0,
            coupon_discount=0.0,
            payable_amount=580.0,
            status="PAID",
            created_at=now - timedelta(days=5),
            delivered_at=None,
        ),
        # 场景 F：抖音电商直播间 7 天内签收、高额 3C 订单（用于抖店多平台演示）
        Order(
            order_id="ORD-20261201-006",
            user_id="U-2003",
            user_tier="VIP",
            platform="douyin",
            sku_id="SKU-1001",
            quantity=1,
            order_amount=399.0,
            coupon_discount=20.0,
            payable_amount=379.0,
            status="DELIVERED",
            created_at=now - timedelta(days=3),
            delivered_at=now - timedelta(days=1),
        ),
    ]

    ledgers = [
        PaymentLedger(
            ledger_id="PAY-9001",
            order_id="ORD-20261129-001",
            channel="ALIPAY",
            paid_amount=119.0,
            channel_fee=0.71,
            status="SUCCESS",
            paid_at=now - timedelta(days=5),
            remark="正常支付，账实一致",
        ),
        PaymentLedger(
            ledger_id="PAY-9002",
            order_id="ORD-20261128-002",
            channel="WECHAT_PAY",
            paid_amount=369.0,
            channel_fee=2.21,
            status="SUCCESS",
            paid_at=now - timedelta(days=6),
            remark="正常支付，账实一致",
        ),
        PaymentLedger(
            ledger_id="PAY-9003",
            order_id="ORD-20261115-003",
            channel="ALIPAY",
            paid_amount=169.0,
            channel_fee=1.01,
            status="SUCCESS",
            paid_at=now - timedelta(days=17),
            remark="正常支付，账实一致",
        ),
        # 异常流水 1：渠道实收 279 vs 订单应付 259（多扣 20 元）
        PaymentLedger(
            ledger_id="PAY-9004",
            order_id="ORD-20261130-004",
            channel="CARD",
            paid_amount=279.0,
            channel_fee=1.67,
            status="DISPUTED",
            paid_at=now - timedelta(days=2),
            remark="对账异常：渠道实收比订单应付多 20.00 元（疑似运费错扣）",
        ),
        # 异常流水 2：重复扣款（同一订单两笔 580 SUCCESS）
        PaymentLedger(
            ledger_id="PAY-9005A",
            order_id="ORD-20261127-005",
            channel="ALIPAY",
            paid_amount=580.0,
            channel_fee=3.48,
            status="SUCCESS",
            paid_at=now - timedelta(days=5),
            remark="首次扣款成功",
        ),
        PaymentLedger(
            ledger_id="PAY-9005B",
            order_id="ORD-20261127-005",
            channel="ALIPAY",
            paid_amount=580.0,
            channel_fee=3.48,
            status="DISPUTED",
            paid_at=now - timedelta(days=5) + timedelta(minutes=2),
            remark="对账异常：2 分钟内重复扣款 580.00 元",
        ),
        PaymentLedger(
            ledger_id="PAY-9006",
            order_id="ORD-20261201-006",
            channel="WECHAT_PAY",
            paid_amount=379.0,
            channel_fee=2.27,
            status="SUCCESS",
            paid_at=now - timedelta(days=3),
            remark="抖音电商正常支付，账实一致",
        ),
    ]

    tickets = [
        AfterSalesTicket(
            ticket_id="TKT-5001",
            order_id="ORD-20261128-002",
            ticket_type="RETURN_REFUND",
            reason="佩戴不适应，申请 7 天无理由退货退款",
            requested_amount=369.0,
            status="PENDING_APPROVAL",
            resolution="退款金额 369.00 元超过 200 元阈值，已转人工审批",
            created_at=now - timedelta(hours=6),
        ),
        AfterSalesTicket(
            ticket_id="TKT-5002",
            order_id="ORD-20261115-003",
            ticket_type="RETURN_REFUND",
            reason="不想要了，申请无理由退货",
            requested_amount=169.0,
            status="REJECTED",
            resolution="已签收 12 天，超过 7 天无理由退货期，且无质量问题举证",
            created_at=now - timedelta(hours=10),
        ),
    ]

    approvals = [
        ApprovalRecord(
            approval_id="APR-3001",
            thread_id="seed-thread-001",
            order_id="ORD-20261128-002",
            platform="pdd",
            action_type="CREATE_REFUND",
            amount=369.0,
            reason="高额退款（369.00 元 > 200.00 元阈值）需主管审批",
            status="PENDING",
            reviewer=None,
            idempotency_key="idem-refund-ORD-20261128-002-v1",
            created_at=now - timedelta(hours=6),
            decided_at=None,
        )
    ]

    idempotencies = [
        IdempotencyRecord(
            idempotency_key="idem-seed-healthcheck-001",
            operation="SEED_INIT",
            request_hash="seed-init-v1",
            response_json=json.dumps({"ok": True, "note": "初始化样本幂等记录"}, ensure_ascii=False),
            created_at=now,
        )
    ]

    traces = [
        AgentTrace(
            trace_id="trace-seed-001",
            session_id="seed-session-001",
            user_query="高额退款超过多少元需要人工审批？",
            model_tier="fast",
            model_name="seed-baseline",
            steps_json=json.dumps([{"step": "rag_retrieve", "top_k": 3}], ensure_ascii=False),
            prompt_tokens=120,
            completion_tokens=45,
            estimated_cost_cny=0.0002,
            latency_ms=320,
            status="SUCCESS",
            created_at=now,
        )
    ]

    async with AsyncSessionLocal() as session:
        # PostgreSQL 严格强制外键检查，按父表 -> 子表顺序 flush
        session.add_all(products)
        await session.flush()
        session.add_all(orders)
        await session.flush()
        session.add_all(ledgers)
        session.add_all(tickets)
        session.add_all(approvals)
        session.add_all(idempotencies)
        session.add_all(traces)
        await session.commit()

    await seed_m45_defaults()

    async with AsyncSessionLocal() as session:
        dialect = "PostgreSQL" if settings.is_postgres else "SQLite"
        print(f"=== OpsPilot 数据库初始化完成（{dialect} · 12 张核心表）===")
        for model in (
            Product,
            Order,
            PaymentLedger,
            AfterSalesTicket,
            ApprovalRecord,
            IdempotencyRecord,
            AgentTrace,
            ConversationMemory,
            MerchantConfig,
            ProhibitedWordRule,
            KBDocument,
            KBDocumentVersion,
        ):
            count = await session.scalar(select(func.count()).select_from(model))
            print(f"  - {model.__tablename__:<22}: {count} 条")

        # 实时执行一次跨表对账核验，直观展示边界异常数据已就位
        print("\n=== 边界场景跨表核验（订单应付 vs 流水实收）===")
        stmt = (
            select(
                Order.order_id,
                Order.platform,
                Order.payable_amount,
                func.sum(PaymentLedger.paid_amount).label("total_paid"),
            )
            .join(PaymentLedger, Order.order_id == PaymentLedger.order_id)
            .group_by(Order.order_id, Order.platform, Order.payable_amount)
            .order_by(Order.order_id)
        )
        rows = (await session.execute(stmt)).all()
        for order_id, platform, payable, total_paid in rows:
            diff = round((total_paid or 0.0) - payable, 2)
            flag = "正常" if diff == 0 else f"异常(差额 {diff:+.2f} 元)"
            print(f"  - [{platform:<6}] {order_id}: 应付 {payable:.2f} | 流水实收 {total_paid:.2f} -> {flag}")


if __name__ == "__main__":
    asyncio.run(init_and_seed())
