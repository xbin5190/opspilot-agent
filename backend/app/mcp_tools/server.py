import csv
from datetime import datetime
import hashlib
import io
import json
from typing import Any
import uuid

from fastmcp import FastMCP
from sqlalchemy.exc import IntegrityError
from sqlalchemy import select

from app.config import settings
from app.db.models import AfterSalesTicket, IdempotencyRecord, Order, PaymentLedger, Product
from app.db.session import AsyncSessionLocal
from app.mcp_tools.aegis_client import aegis_mcp_client
from app.rag.chunker import compute_expiry_info
from app.rag.retriever import HybridRetriever

# 与 seed.py 保持同一参考时钟，确保 7 天退货期等边界演示 100% 稳定可复现
REFERENCE_NOW = datetime(2026, 12, 2, 12, 0, 0)

mcp = FastMCP("opspilot-tools")
_shared_retriever: HybridRetriever | None = None


def get_shared_retriever() -> HybridRetriever:
    global _shared_retriever
    if _shared_retriever is None:
        _shared_retriever = HybridRetriever(kb_dir=settings.kb_dir)
    return _shared_retriever


@mcp.tool()
async def list_user_orders(user_id: str) -> dict[str, Any]:
    """查询指定买家名下的近期订单列表（用于买家未报订单号时自动反查并做歧义消解）。"""
    clean_uid = user_id.strip()
    async with AsyncSessionLocal() as session:
        orders = (
            await session.execute(
                select(Order)
                .where(Order.user_id == clean_uid)
                .order_by(Order.created_at.desc())
            )
        ).scalars().all()

        items = []
        for o in orders:
            product = await session.get(Product, o.sku_id)
            days_since_delivery = None
            if o.delivered_at is not None:
                days_since_delivery = round((REFERENCE_NOW - o.delivered_at).total_seconds() / 86400.0, 2)
            items.append(
                {
                    "order_id": o.order_id,
                    "platform": o.platform,
                    "user_id": o.user_id,
                    "user_tier": o.user_tier,
                    "status": o.status,
                    "payable_amount": o.payable_amount,
                    "product_name": product.name if product else o.sku_id,
                    "category": product.category if product else "",
                    "days_since_delivery": days_since_delivery,
                    "created_at": o.created_at.isoformat(sep=" "),
                }
            )
        return {"user_id": clean_uid, "count": len(items), "orders": items}


@mcp.tool()
async def query_order(order_id: str, caller_user_id: str | None = None) -> dict[str, Any]:
    """根据订单号查询订单详情、商品退换属性、签收天数及已有售后工单（买家身份下强制校验归属权防越权）。"""
    clean_id = order_id.strip()
    async with AsyncSessionLocal() as session:
        order = await session.get(Order, clean_id)
        if not order:
            return {"found": False, "order_id": clean_id, "error": f"未找到订单 {clean_id}"}
        if caller_user_id and order.user_id != caller_user_id.strip():
            return {
                "found": False,
                "forbidden": True,
                "order_id": clean_id,
                "error": f"水平越权拦截（IDOR）：当前登录买家 {caller_user_id} 无权查询他人订单 {clean_id}",
            }

        product = await session.get(Product, order.sku_id)
        ticket_rows = (
            await session.execute(
                select(AfterSalesTicket)
                .where(AfterSalesTicket.order_id == clean_id)
                .order_by(AfterSalesTicket.created_at.desc())
            )
        ).scalars().all()

        days_since_delivery: float | None = None
        within_7d_return: bool | None = None
        if order.delivered_at is not None:
            delta = REFERENCE_NOW - order.delivered_at
            days_since_delivery = round(delta.total_seconds() / 86400.0, 2)
            within_7d_return = days_since_delivery <= 7.0

        return {
            "found": True,
            "order_id": order.order_id,
            "platform": order.platform,
            "user_id": order.user_id,
            "user_tier": order.user_tier,
            "status": order.status,
            "order_amount": order.order_amount,
            "coupon_discount": order.coupon_discount,
            "payable_amount": order.payable_amount,
            "created_at": order.created_at.isoformat(sep=" "),
            "delivered_at": order.delivered_at.isoformat(sep=" ") if order.delivered_at else None,
            "days_since_delivery": days_since_delivery,
            "within_7d_return": within_7d_return,
            "product": {
                "sku_id": product.sku_id,
                "name": product.name,
                "category": product.category,
                "price": product.price,
                "supports_7d_return": product.supports_7d_return,
                "is_perishable": product.is_perishable,
                "is_custom_made": product.is_custom_made,
            }
            if product
            else None,
            "existing_tickets": [
                {
                    "ticket_id": t.ticket_id,
                    "ticket_type": t.ticket_type,
                    "requested_amount": t.requested_amount,
                    "status": t.status,
                    "resolution": t.resolution,
                }
                for t in ticket_rows
            ],
        }


@mcp.tool()
async def reconcile_order_payment(order_id: str, caller_user_id: str | None = None) -> dict[str, Any]:
    """跨表核对订单应付金额（orders）与支付渠道实收流水（payment_ledgers），识别多扣款或重复扣款。"""
    clean_id = order_id.strip()
    async with AsyncSessionLocal() as session:
        order = await session.get(Order, clean_id)
        if not order:
            return {"found": False, "order_id": clean_id, "error": f"未找到订单 {clean_id}"}
        if caller_user_id and order.user_id != caller_user_id.strip():
            return {
                "found": False,
                "forbidden": True,
                "order_id": clean_id,
                "error": f"水平越权拦截（IDOR）：当前登录买家 {caller_user_id} 无权核对他人订单 {clean_id} 的支付流水",
            }

        ledgers = (
            await session.execute(
                select(PaymentLedger)
                .where(PaymentLedger.order_id == clean_id)
                .order_by(PaymentLedger.paid_at.asc())
            )
        ).scalars().all()

        effective_ledgers = [l for l in ledgers if l.status in ("SUCCESS", "DISPUTED")]
        total_paid = round(sum(l.paid_amount for l in effective_ledgers), 2)
        total_channel_fee = round(sum(l.channel_fee for l in effective_ledgers), 2)
        diff_amount = round(total_paid - order.payable_amount, 2)
        is_duplicate_charge = len(effective_ledgers) >= 2 and diff_amount > 0

        if diff_amount == 0:
            anomaly_type = "BALANCED"
        elif is_duplicate_charge:
            anomaly_type = "DUPLICATE_CHARGE"
        elif diff_amount > 0:
            anomaly_type = "OVERCHARGED"
        else:
            anomaly_type = "UNDERPAID"

        return {
            "found": True,
            "order_id": order.order_id,
            "payable_amount": order.payable_amount,
            "total_paid": total_paid,
            "total_channel_fee": total_channel_fee,
            "diff_amount": diff_amount,
            "is_balanced": diff_amount == 0,
            "anomaly_type": anomaly_type,
            "ledger_count": len(effective_ledgers),
            "ledgers": [
                {
                    "ledger_id": l.ledger_id,
                    "channel": l.channel,
                    "paid_amount": l.paid_amount,
                    "channel_fee": l.channel_fee,
                    "status": l.status,
                    "paid_at": l.paid_at.isoformat(sep=" "),
                    "remark": l.remark,
                }
                for l in ledgers
            ],
        }


@mcp.tool()
async def search_knowledge_base(
    query: str,
    top_k: int = 3,
    platform: str | None = None,
) -> dict[str, Any]:
    """混合检索电商售后政策与财务对账 SOP（强制按 platform 隔离过滤，返回官方出处与核验状态）。"""
    retriever = get_shared_retriever()
    hits = retriever.search(
        query=query,
        top_k=max(1, min(top_k, 6)),
        mode="hybrid_rerank",
        platform=platform,
    )
    chunks_out = []
    for h in hits:
        exp = compute_expiry_info(h.chunk.verified_at, h.chunk.expires_days)
        chunks_out.append(
            {
                "chunk_id": h.chunk.chunk_id,
                "platform": h.chunk.platform,
                "section_title": h.chunk.section_title,
                "content": h.chunk.content,
                "source_authority": h.chunk.source_authority,
                "source_url": h.chunk.source_url,
                "verified_at": h.chunk.verified_at,
                "verification_status": h.chunk.verification_status,
                "is_expired": exp["is_expired"],
                "review_badge": exp["review_badge"],
                "score": round(h.score, 4),
                "bm25_score": round(h.bm25_score, 4),
                "vector_score": round(h.vector_score, 4),
            }
        )
    return {
        "query": query,
        "platform": platform or "all",
        "chunks": chunks_out,
    }


@mcp.tool()
async def create_refund_request(
    order_id: str,
    amount: float,
    reason: str,
    idempotency_key: str,
    approved_by: str = "AUTO",
    caller_user_id: str | None = None,
) -> dict[str, Any]:
    """创建已生效的退款售后单，强制按 idempotency_key 幂等防重（重复调用不产生第二笔退款）。"""
    clean_order_id = order_id.strip()
    clean_key = idempotency_key.strip()
    rounded_amount = round(float(amount), 2)

    if rounded_amount <= 0:
        return {"ok": False, "error": "退款金额必须大于 0"}
    if not clean_key:
        return {"ok": False, "error": "缺少必填幂等键 idempotency_key"}

    req_hash = hashlib.sha256(
        f"{clean_order_id}|{rounded_amount:.2f}|{reason.strip()}".encode("utf-8")
    ).hexdigest()[:16]

    async with AsyncSessionLocal() as session:
        # 1. 幂等查重：若该 idempotency_key 已落库，直接重放原响应，绝不二次写入
        existing = await session.get(IdempotencyRecord, clean_key)
        if existing is not None:
            cached = json.loads(existing.response_json)
            cached["idempotent_replay"] = True
            return cached

        # 2. 校验订单存在与买家归属权（防越权退款）
        order = await session.get(Order, clean_order_id)
        if order is None:
            return {"ok": False, "error": f"订单 {clean_order_id} 不存在，无法创建退款单"}
        if caller_user_id and order.user_id != caller_user_id.strip():
            return {
                "ok": False,
                "forbidden": True,
                "error": f"水平越权拦截（IDOR）：当前登录买家 {caller_user_id} 无权对他人订单 {clean_order_id} 发起退款",
            }

        # 3. 同事务写入退款工单 + 幂等键记录
        ticket_id = f"TKT-{uuid.uuid4().hex[:8].upper()}"
        now = datetime.now()
        ticket = AfterSalesTicket(
            ticket_id=ticket_id,
            order_id=clean_order_id,
            ticket_type="REFUND_ONLY",
            reason=reason.strip(),
            requested_amount=rounded_amount,
            status="APPROVED",
            resolution=f"退款 {rounded_amount:.2f} 元已批准并生效（审批人：{approved_by}，幂等键：{clean_key}）",
            created_at=now,
        )
        payload = {
            "ok": True,
            "ticket_id": ticket_id,
            "order_id": clean_order_id,
            "amount": rounded_amount,
            "reason": reason.strip(),
            "status": "APPROVED",
            "approved_by": approved_by,
            "idempotency_key": clean_key,
            "idempotent_replay": False,
        }
        idem = IdempotencyRecord(
            idempotency_key=clean_key,
            operation="CREATE_REFUND",
            request_hash=req_hash,
            response_json=json.dumps(payload, ensure_ascii=False),
            created_at=now,
        )
        session.add(ticket)
        session.add(idem)
        try:
            await session.commit()
        except IntegrityError:
            # 高并发穿透读校验时由数据库主键唯一约束兜底，回滚并重放已落库幂等响应
            await session.rollback()
            existing_after = await session.get(IdempotencyRecord, clean_key)
            if existing_after is not None:
                cached = json.loads(existing_after.response_json)
                cached["idempotent_replay"] = True
                return cached
            raise
        return payload


_SANDBOX_RECONCILE_STEP1_CODE = """
import json
import pandas as pd

orders_df = pd.read_csv('/work/orders.csv')
ledgers_df = pd.read_csv('/work/ledgers.csv')

eff_ledgers = ledgers_df[ledgers_df['status'].isin(['SUCCESS', 'DISPUTED'])].copy()
agg = (
    eff_ledgers.groupby('order_id', as_index=False)
    .agg(
        total_paid=('paid_amount', 'sum'),
        total_channel_fee=('channel_fee', 'sum'),
        ledger_count=('ledger_id', 'count'),
    )
)

merged_df = pd.merge(orders_df, agg, on='order_id', how='left')
merged_df['total_paid'] = merged_df['total_paid'].fillna(0.0).round(2)
merged_df['total_channel_fee'] = merged_df['total_channel_fee'].fillna(0.0).round(2)
merged_df['ledger_count'] = merged_df['ledger_count'].fillna(0).astype(int)
merged_df['diff_amount'] = (merged_df['total_paid'] - merged_df['payable_amount']).round(2)
merged_df['expected_fee_06'] = (merged_df['total_paid'] * 0.006).round(2)
merged_df['fee_diff'] = (merged_df['total_channel_fee'] - merged_df['expected_fee_06']).round(2)

def classify(row):
    if row['diff_amount'] == 0:
        return 'BALANCED'
    if row['ledger_count'] >= 2 and row['diff_amount'] > 0:
        return 'DUPLICATE_CHARGE'
    if row['diff_amount'] > 0:
        return 'OVERCHARGED'
    return 'UNDERPAID'

merged_df['anomaly_type'] = merged_df.apply(classify, axis=1)

platform_df = (
    merged_df.groupby('platform', as_index=False)
    .agg(
        order_count=('order_id', 'count'),
        total_payable=('payable_amount', 'sum'),
        total_paid=('total_paid', 'sum'),
        total_diff=('diff_amount', 'sum'),
        anomaly_orders=('anomaly_type', lambda s: int((s != 'BALANCED').sum())),
    )
)
for col in ('total_payable', 'total_paid', 'total_diff'):
    platform_df[col] = platform_df[col].round(2)

anomalies = merged_df[merged_df['anomaly_type'] != 'BALANCED'][
    ['order_id', 'platform', 'product_name', 'payable_amount', 'total_paid', 'diff_amount', 'ledger_count', 'total_channel_fee', 'anomaly_type']
].to_dict(orient='records')

summary = {
    'total_orders': int(len(merged_df)),
    'balanced_orders': int((merged_df['anomaly_type'] == 'BALANCED').sum()),
    'anomaly_orders': int((merged_df['anomaly_type'] != 'BALANCED').sum()),
    'total_payable_cny': round(float(merged_df['payable_amount'].sum()), 2),
    'total_paid_cny': round(float(merged_df['total_paid'].sum()), 2),
    'total_diff_cny': round(float(merged_df['diff_amount'].sum()), 2),
    'total_channel_fee_cny': round(float(merged_df['total_channel_fee'].sum()), 2),
    'by_platform': platform_df.to_dict(orient='records'),
    'anomaly_details': anomalies,
}
print(json.dumps(summary, ensure_ascii=False))
""".strip()

_SANDBOX_CHART_STEP2_CODE = """
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np

# 复用第 1 轮留在 Stateful Worker 内存中的 merged_df 与 platform_df（不重读 CSV）
assert 'merged_df' in globals() and 'platform_df' in globals(), 'Stateful memory missing'

fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12, 4.8), dpi=140)
fig.patch.set_facecolor('#ffffff')

# 左图：各订单应付 vs 实收对比
df_plot = merged_df.sort_values('order_id').reset_index(drop=True)
x = np.arange(len(df_plot))
w = 0.36
bars1 = ax1.bar(x - w / 2, df_plot['payable_amount'], width=w, label='Payable (CNY)', color='#3b82f6')
bars2 = ax1.bar(x + w / 2, df_plot['total_paid'], width=w, label='Paid (CNY)', color='#f97316')

for idx, row in df_plot.iterrows():
    if row['diff_amount'] != 0:
        y_top = max(row['payable_amount'], row['total_paid'])
        ax1.annotate(
            f"+{row['diff_amount']:.2f}" if row['diff_amount'] > 0 else f"{row['diff_amount']:.2f}",
            xy=(idx + w / 2, y_top),
            xytext=(0, 5),
            textcoords='offset points',
            ha='center',
            fontsize=8,
            fontweight='bold',
            color='#dc2626',
        )

short_ids = [oid.split('-')[-1] + '\\n(' + plat + ')' for oid, plat in zip(df_plot['order_id'], df_plot['platform'])]
ax1.set_xticks(x)
ax1.set_xticklabels(short_ids, fontsize=8)
ax1.set_ylabel('Amount (CNY)')
ax1.set_title('Order Payable vs Payment Ledger Paid')
ax1.legend(frameon=False, fontsize=8)
ax1.grid(axis='y', linestyle='--', alpha=0.35)

# 右图：分平台异常差额汇总
p_plot = platform_df.sort_values('platform').reset_index(drop=True)
colors = ['#dc2626' if d > 0 else '#10b981' for d in p_plot['total_diff']]
ax2.bar(p_plot['platform'], p_plot['total_diff'], color=colors, width=0.5)
for idx, row in p_plot.iterrows():
    ax2.annotate(
        f"{row['total_diff']:.2f} CNY\\n({int(row['anomaly_orders'])} anom)",
        xy=(idx, row['total_diff']),
        xytext=(0, 5),
        textcoords='offset points',
        ha='center',
        fontsize=8,
        fontweight='bold',
    )
ax2.set_ylabel('Overcharged / Diff (CNY)')
ax2.set_title('Reconciliation Discrepancy by Platform')
ax2.grid(axis='y', linestyle='--', alpha=0.35)

plt.suptitle('OpsPilot x Aegis-Sandbox Real Pandas Financial Reconciliation', fontsize=11, fontweight='bold')
plt.tight_layout()
plt.savefig('/work/reconcile_diff.png', dpi=140)
plt.close(fig)
print(f"CHART_READY rows={len(merged_df)} platforms={len(platform_df)}")
""".strip()


@mcp.tool()
async def run_reconciliation_code_in_sandbox(
    platform: str | None = None,
    analysis_goal: str = "全量多平台订单与支付流水财务对账汇总并生成异常差异图表",
    caller_user_id: str | None = None,
) -> dict[str, Any]:
    """
    通过标准 MCP 协议调用隔壁 aegis-sandbox 安全代码执行沙箱：
    从 PostgreSQL 导出订单与支付流水 CSV，在 6 层 Linux 隔离沙箱内用真 Python/Pandas 做精确财务核对，
    并复用 Stateful Worker 内存生成 Matplotlib 异常差异图 PNG 回传，彻底根除大模型算账幻觉。
    """
    if caller_user_id:
        return {
            "ok": False,
            "forbidden": True,
            "error": f"权限拦截：全店批量财务沙箱分析仅限运营/财务视角使用，买家账号 {caller_user_id} 无权访问全店账单",
        }

    clean_platform = (platform or "").strip().lower()
    if clean_platform in ("", "all", "none"):
        clean_platform = ""

    async with AsyncSessionLocal() as session:
        stmt = select(Order).order_by(Order.order_id.asc())
        if clean_platform:
            stmt = stmt.where(Order.platform == clean_platform)
        orders = (await session.execute(stmt)).scalars().all()
        if not orders:
            return {"ok": False, "error": f"未找到可对账订单（platform={clean_platform or 'all'}）"}

        order_ids = [o.order_id for o in orders]
        ledgers = (
            await session.execute(
                select(PaymentLedger)
                .where(PaymentLedger.order_id.in_(order_ids))
                .order_by(PaymentLedger.order_id.asc(), PaymentLedger.paid_at.asc())
            )
        ).scalars().all()

        products_rows = (await session.execute(select(Product))).scalars().all()
        product_map = {p.sku_id: p.name for p in products_rows}

    orders_buf = io.StringIO()
    ow = csv.writer(orders_buf)
    ow.writerow(["order_id", "platform", "user_id", "user_tier", "sku_id", "product_name", "order_amount", "coupon_discount", "payable_amount", "status"])
    for o in orders:
        ow.writerow([
            o.order_id,
            o.platform,
            o.user_id,
            o.user_tier,
            o.sku_id,
            product_map.get(o.sku_id, o.sku_id),
            f"{o.order_amount:.2f}",
            f"{o.coupon_discount:.2f}",
            f"{o.payable_amount:.2f}",
            o.status,
        ])

    ledgers_buf = io.StringIO()
    lw = csv.writer(ledgers_buf)
    lw.writerow(["ledger_id", "order_id", "channel", "paid_amount", "channel_fee", "status", "remark"])
    for l in ledgers:
        lw.writerow([
            l.ledger_id,
            l.order_id,
            l.channel,
            f"{l.paid_amount:.2f}",
            f"{l.channel_fee:.2f}",
            l.status,
            l.remark,
        ])

    sbx_res = await aegis_mcp_client.run_stateful_reconciliation(
        orders_csv=orders_buf.getvalue(),
        ledgers_csv=ledgers_buf.getvalue(),
        analysis_code_step1=_SANDBOX_RECONCILE_STEP1_CODE,
        chart_code_step2=_SANDBOX_CHART_STEP2_CODE,
    )
    if not sbx_res.get("ok"):
        return {
            "ok": False,
            "analysis_goal": analysis_goal,
            "platform_filter": clean_platform or "all",
            "sandbox_unavailable": bool(sbx_res.get("sandbox_unavailable")),
            "error": sbx_res.get("error", "aegis-sandbox 执行失败"),
        }

    step1 = sbx_res["step1"]
    step2 = sbx_res["step2"]
    summary_data: dict[str, Any] = {}
    raw_stdout = str(step1.get("stdout") or "").strip()
    if raw_stdout:
        try:
            summary_data = json.loads(raw_stdout.splitlines()[-1])
        except json.JSONDecodeError:
            summary_data = {"raw_stdout": raw_stdout}

    return {
        "ok": True,
        "analysis_goal": analysis_goal,
        "platform_filter": clean_platform or "all",
        "executed_in": "aegis-sandbox (Go + Linux bwrap/seccomp/cgroupv2)",
        "mcp_server": sbx_res.get("mcp_server") or {},
        "session_id": sbx_res.get("session_id"),
        "reconciliation_summary": summary_data,
        "artifacts": sbx_res.get("downloaded_artifacts") or [],
        "sandbox_metrics": {
            "lease_acquire_ms": (sbx_res.get("session_lease") or {}).get("acquire_ms"),
            "step1_exec_ms": (step1.get("metrics") or {}).get("exec_ms"),
            "step1_memory_peak_mb": (step1.get("metrics") or {}).get("memory_peak_mb"),
            "step2_chart_exec_ms": (step2.get("metrics") or {}).get("exec_ms"),
            "step2_memory_peak_mb": (step2.get("metrics") or {}).get("memory_peak_mb"),
            "stateful_memory_reused": "CHART_READY" in str(step2.get("stdout") or ""),
        },
    }


TOOL_SPECS_TEXT = """可用工具列表（仅允许调用以下 6 个工具）：
1. list_user_orders(user_id: str)
   用途：当会话带有买家身份（user_id）但用户未说出订单号时，自动反查该买家名下的近期订单。
2. query_order(order_id: str)
   用途：查询单个订单详情、商品类目、是否支持7天无理由、签收天数及已有售后单。
3. reconcile_order_payment(order_id: str)
   用途：跨表核对单个指定订单的应付金额与支付流水实收金额，识别差额与重复扣款。
4. search_knowledge_base(query: str, top_k: int = 3)
   用途：检索售后政策与财务对账 SOP，获取带 [doc_id#cXX] 编号的规则证据。
5. create_refund_request(order_id: str, amount: float, reason: str)
   用途：为已核实符合条件的订单创建退款申请（高额退款 > 200 元将由系统自动拦截并挂起人工审批；无需手填 idempotency_key，系统会自动注入）。
6. run_reconciliation_code_in_sandbox(platform: str | None = None, analysis_goal: str = "全量多平台订单与支付流水财务对账汇总并生成异常差异图表")
   用途：仅当运营/财务人员明确要求对全量/多平台订单执行批量 Python/Pandas 财务对账统计或生成异常差异图表时调用（将导出 CSV 送入外部 aegis-sandbox 安全隔离沙箱运行真实 Pandas 与 Matplotlib 代码，返回精确汇总与 PNG 图表；单笔订单核对请优先使用 reconcile_order_payment）。"""

ALLOWED_TOOLS = {
    "list_user_orders",
    "query_order",
    "reconcile_order_payment",
    "search_knowledge_base",
    "create_refund_request",
    "run_reconciliation_code_in_sandbox",
}


async def call_mcp_tool(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """统一通过 FastMCP 实例调度工具，保持与外部 MCP 协议调用路径一致。"""
    if tool_name not in ALLOWED_TOOLS:
        raise ValueError(f"未知工具：{tool_name}")
    result = await mcp.call_tool(tool_name, arguments)
    if result.structured_content is not None:
        return dict(result.structured_content)
    if result.content:
        text = getattr(result.content[0], "text", "{}")
        return json.loads(text)
    return {}


if __name__ == "__main__":
    mcp.run()
