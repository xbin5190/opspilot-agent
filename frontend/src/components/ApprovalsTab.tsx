import React, { useEffect, useState } from 'react';
import { CheckCircle2, RefreshCw, Repeat, ShieldCheck, XCircle } from 'lucide-react';
import type { ApprovalItem } from '../types';

export const ApprovalsTab: React.FC = () => {
  const [items, setItems] = useState<ApprovalItem[]>([]);
  const [filter, setFilter] = useState<string>('ALL');
  const [reviewer, setReviewer] = useState('finance_lead');
  const [loadingId, setLoadingId] = useState<string | null>(null);
  const [receipt, setReceipt] = useState<Record<string, unknown> | null>(null);

  const fetchApprovals = async () => {
    const qs = filter === 'ALL' ? '' : `?status=${filter}`;
    const res = await fetch(`/api/approvals${qs}`);
    const data = await res.json();
    setItems(data.items || []);
  };

  useEffect(() => {
    fetchApprovals();
  }, [filter]);

  const handleDecision = async (approvalId: string, decision: 'APPROVE' | 'REJECT', comment: string) => {
    setLoadingId(approvalId);
    try {
      const res = await fetch(`/api/approvals/${approvalId}/decision`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ decision, reviewer, comment }),
      });
      const data = await res.json();
      setReceipt(data);
      await fetchApprovals();
    } finally {
      setLoadingId(null);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <div className="card">
        <div className="panel-header">
          <div className="panel-title">
            <ShieldCheck size={16} />
            高风险写操作审批台（Human-in-the-Loop + Idempotency 防重）
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <span style={{ fontSize: 12, color: '#64748b' }}>审批人：</span>
            <input
              className="text-input"
              style={{ width: 130 }}
              value={reviewer}
              onChange={(e) => setReviewer(e.target.value)}
            />
            <select className="select-input" value={filter} onChange={(e) => setFilter(e.target.value)}>
              <option value="ALL">全部状态</option>
              <option value="PENDING">待审批 (PENDING)</option>
              <option value="APPROVED">已批准 (APPROVED)</option>
              <option value="REJECTED">已驳回 (REJECTED)</option>
            </select>
            <button type="button" className="btn btn-outline btn-sm" onClick={fetchApprovals}>
              <RefreshCw size={13} />
              刷新
            </button>
          </div>
        </div>

        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>审批单号</th>
                <th>订单号 / 动作</th>
                <th>退款金额</th>
                <th>挂起原因与幂等键</th>
                <th>状态 / 审批人</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {items.length === 0 ? (
                <tr>
                  <td colSpan={6} style={{ textAlign: 'center', color: '#64748b', padding: 30 }}>
                    当前筛选条件下暂无审批单。可在 Tab 1 触发一笔 &gt; 200 元的高额退款生成待审批单。
                  </td>
                </tr>
              ) : (
                items.map((row) => (
                  <tr key={row.approval_id}>
                    <td style={{ fontFamily: 'var(--mono)', fontWeight: 600 }}>{row.approval_id}</td>
                    <td>
                      <div style={{ fontFamily: 'var(--mono)' }}>{row.order_id}</div>
                      <span className="badge badge-gray">{row.action_type}</span>
                    </td>
                    <td style={{ fontWeight: 700, color: '#dc2626' }}>¥{row.amount.toFixed(2)}</td>
                    <td>
                      <div>{row.reason}</div>
                      <div style={{ fontFamily: 'var(--mono)', fontSize: 11, color: '#64748b', marginTop: 4 }}>
                        key: {row.idempotency_key}
                      </div>
                    </td>
                    <td>
                      <span
                        className={`badge ${
                          row.status === 'PENDING'
                            ? 'badge-amber'
                            : row.status === 'APPROVED'
                            ? 'badge-green'
                            : 'badge-red'
                        }`}
                      >
                        {row.status}
                      </span>
                      {row.reviewer && (
                        <div style={{ fontSize: 11, color: '#64748b', marginTop: 4 }}>by {row.reviewer}</div>
                      )}
                    </td>
                    <td>
                      {row.status === 'PENDING' ? (
                        <div style={{ display: 'flex', gap: 6 }}>
                          <button
                            type="button"
                            className="btn btn-success btn-sm"
                            disabled={loadingId === row.approval_id}
                            onClick={() => handleDecision(row.approval_id, 'APPROVE', '财务核验通过')}
                          >
                            <CheckCircle2 size={13} />
                            批准执行
                          </button>
                          <button
                            type="button"
                            className="btn btn-danger btn-sm"
                            disabled={loadingId === row.approval_id}
                            onClick={() => handleDecision(row.approval_id, 'REJECT', '风险审核驳回')}
                          >
                            <XCircle size={13} />
                            驳回
                          </button>
                        </div>
                      ) : row.status === 'APPROVED' ? (
                        <button
                          type="button"
                          className="btn btn-outline btn-sm"
                          disabled={loadingId === row.approval_id}
                          onClick={() => handleDecision(row.approval_id, 'APPROVE', '模拟网络重试重复提交')}
                          title="演示同一审批单被重复点击批准时，幂等键防重不产生第二笔退款"
                        >
                          <Repeat size={13} />
                          模拟重复批准（测幂等）
                        </button>
                      ) : (
                        <span style={{ color: '#94a3b8', fontSize: 12 }}>已终态</span>
                      )}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>

      {receipt && (
        <div className="card" style={{ padding: 16 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
            <div style={{ fontWeight: 600 }}>
              最新审批执行回执{' '}
              {receipt.idempotent_replay ? (
                <span className="badge badge-amber">已命中幂等防重（idempotent_replay = true，未产生第二笔退款）</span>
              ) : (
                <span className="badge badge-green">首次执行成功</span>
              )}
            </div>
            <button type="button" className="btn btn-outline btn-sm" onClick={() => setReceipt(null)}>
              关闭回执
            </button>
          </div>
          <pre className="code-pre" style={{ maxHeight: 260 }}>
            {JSON.stringify(receipt, null, 2)}
          </pre>
        </div>
      )}
    </div>
  );
};
