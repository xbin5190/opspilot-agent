import React, { useEffect, useState } from 'react';
import {
  AlertTriangle,
  Bot,
  CheckCircle2,
  Coins,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  TrendingUp,
} from 'lucide-react';
import type { RoiReport } from '../types';

interface RoiTabProps {
  onGoConfig: () => void;
  onGoApprovals: () => void;
}

const PLATFORM_NAMES: Record<string, string> = {
  taobao: '淘宝 / 天猫',
  pdd: '拼多多',
  douyin: '抖音电商 / 抖店',
  common: '通用 / 未分平台',
};

export const RoiTab: React.FC<RoiTabProps> = ({ onGoConfig, onGoApprovals }) => {
  const [report, setReport] = useState<RoiReport | null>(null);
  const [loading, setLoading] = useState(true);

  const loadRoi = () => {
    setLoading(true);
    fetch('/api/analytics/roi')
      .then((r) => r.json())
      .then(setReport)
      .catch(() => {})
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    loadRoi();
  }, []);

  if (loading && !report) {
    return <div className="card" style={{ padding: 24 }}>正在从数据库实时聚合 ROI 拦截战报...</div>;
  }
  if (!report) {
    return <div className="card" style={{ padding: 24 }}>无法加载 ROI 战报，请检查后端服务状态。</div>;
  }

  const ov = report.overview;
  const ch = report.compliance_health;

  return (
    <div>
      <div className="card" style={{ padding: '14px 18px', marginBottom: 14, display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
        <div>
          <div style={{ fontWeight: 700, fontSize: 16, display: 'flex', alignItems: 'center', gap: 8 }}>
            <TrendingUp size={18} color="#2563eb" />
            老板视角 · AI 客服风控拦截与 ROI 实时战报
          </div>
          <div style={{ fontSize: 12, color: '#64748b', marginTop: 2 }}>
            数据 100% 实时聚合自 {report.database_backend.toUpperCase()} 真实业务与审计表 · 更新时间：{report.generated_at}
          </div>
        </div>
        <div style={{ display: 'flex', gap: 8 }}>
          <button type="button" className="btn btn-outline btn-sm" onClick={onGoApprovals}>
            查看高额审批台
          </button>
          <button type="button" className="btn btn-primary btn-sm" onClick={loadRoi}>
            <RefreshCw size={13} />
            刷新实测数据
          </button>
        </div>
      </div>

      {/* 四大老板核心指标卡 */}
      <div className="kpi-grid">
        <div className="card kpi-card" style={{ borderLeft: '4px solid #d97706' }}>
          <div className="kpi-label" style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <ShieldAlert size={14} color="#d97706" />
            高危退款拦截保护资金
          </div>
          <div className="kpi-values">
            <span className="kpi-main" style={{ color: '#b45309' }}>
              ¥{ov.high_risk_refund_blocked_cny.toFixed(2)}
            </span>
            <span className="kpi-base">{ov.high_risk_refund_count} 笔</span>
          </div>
          <div style={{ fontSize: 11, color: '#64748b', marginTop: 6 }}>
            已驳回直接止损 ¥{ov.high_risk_rejected_saved_cny.toFixed(2)} · 待审锁定 ¥{ov.high_risk_pending_cny.toFixed(2)}
          </div>
        </div>

        <div className="card kpi-card" style={{ borderLeft: '4px solid #dc2626' }}>
          <div className="kpi-label" style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <AlertTriangle size={14} color="#dc2626" />
            防封店与高危投诉熔断
          </div>
          <div className="kpi-values">
            <span className="kpi-main" style={{ color: '#b91c1c' }}>
              {ov.prohibited_word_blocks + ov.emotion_escalation_handoffs + ov.idor_blocks} 次
            </span>
          </div>
          <div style={{ fontSize: 11, color: '#64748b', marginTop: 6 }}>
            违禁导流 {ov.prohibited_word_blocks} · 情绪投诉熔断 {ov.emotion_escalation_handoffs} · 越权拦截 {ov.idor_blocks}
          </div>
        </div>

        <div className="card kpi-card" style={{ borderLeft: '4px solid #059669' }}>
          <div className="kpi-label" style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <Bot size={14} color="#059669" />
            自动闭环率与估算省人工
          </div>
          <div className="kpi-values">
            <span className="kpi-main" style={{ color: '#047857' }}>
              {ov.auto_resolve_rate_pct}%
            </span>
            <span className="kpi-base">省 ¥{ov.estimated_labor_saved_cny.toFixed(2)}</span>
          </div>
          <div style={{ fontSize: 11, color: '#64748b', marginTop: 6 }}>
            自动闭环 {ov.auto_resolved_count}/{ov.total_sessions} 单 · 副驾驶 {ov.copilot_assisted_count} 单 · 约 {ov.estimated_saved_hours}h
          </div>
        </div>

        <div className="card kpi-card" style={{ borderLeft: '4px solid #2563eb' }}>
          <div className="kpi-label" style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <Coins size={14} color="#2563eb" />
            AI 累计真实 API 成本
          </div>
          <div className="kpi-values">
            <span className="kpi-main">¥{ov.total_ai_cost_cny.toFixed(4)}</span>
            <span className="kpi-base">均延 {ov.avg_latency_ms}ms</span>
          </div>
          <div style={{ fontSize: 11, color: '#64748b', marginTop: 6 }}>
            一键急停转人工 {ov.emergency_stop_handoffs} 次 · 按真实 Token 账单估算
          </div>
        </div>
      </div>

      {/* 下半区：分平台分布 + 合规健康度 */}
      <div className="config-grid">
        <div className="card" style={{ padding: 16 }}>
          <div style={{ fontWeight: 700, fontSize: 14, marginBottom: 10 }}>多平台接待与拦截分布</div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>电商平台</th>
                  <th>接待会话</th>
                  <th>自动闭环</th>
                  <th>风控命中</th>
                  <th>拦截高额退款</th>
                </tr>
              </thead>
              <tbody>
                {report.by_platform.map((row) => (
                  <tr key={row.platform}>
                    <td style={{ fontWeight: 600 }}>{PLATFORM_NAMES[row.platform] || row.platform}</td>
                    <td>{row.sessions}</td>
                    <td>{row.auto_resolved}</td>
                    <td>
                      <span className={`badge ${row.guard_blocks > 0 ? 'badge-amber' : 'badge-gray'}`}>
                        {row.guard_blocks}
                      </span>
                    </td>
                    <td style={{ fontFamily: 'var(--mono)' }}>¥{row.high_risk_amount_cny.toFixed(2)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div style={{ fontSize: 11, color: '#64748b', marginTop: 10 }}>
            * 人工工时节省口径：{ov.labor_formula_note}（仅用于老板测算参考，其余拦截单数与金额均为数据库实绩）。
          </div>
        </div>

        <div className="card" style={{ padding: 16 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
            <div style={{ fontWeight: 700, fontSize: 14, display: 'flex', alignItems: 'center', gap: 6 }}>
              <ShieldCheck size={16} color="#059669" />
              多平台规则与防封店健康度
            </div>
            <button type="button" className="btn btn-outline btn-sm" onClick={onGoConfig}>
              去配置台维护
            </button>
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10, marginBottom: 12 }}>
            <div style={{ padding: 12, background: '#f8fafc', borderRadius: 10, border: '1px solid #e2e8f0' }}>
              <div style={{ fontSize: 12, color: '#64748b' }}>知识库文档 / 检索切片</div>
              <div style={{ fontSize: 20, fontWeight: 700, marginTop: 4 }}>
                {ch.kb_doc_count} 份 / {ch.kb_chunk_count} 片
              </div>
            </div>
            <div style={{ padding: 12, background: '#f8fafc', borderRadius: 10, border: '1px solid #e2e8f0' }}>
              <div style={{ fontSize: 12, color: '#64748b' }}>官方一手核验规则文档</div>
              <div style={{ fontSize: 20, fontWeight: 700, color: '#059669', marginTop: 4 }}>
                {ch.verified_official_docs} 份
              </div>
            </div>
            <div style={{ padding: 12, background: '#f8fafc', borderRadius: 10, border: '1px solid #e2e8f0' }}>
              <div style={{ fontSize: 12, color: '#64748b' }}>生效违禁词 / 导流红线</div>
              <div style={{ fontSize: 20, fontWeight: 700, color: '#2563eb', marginTop: 4 }}>
                {ch.prohibited_word_rules_count} 条
              </div>
            </div>
            <div
              style={{
                padding: 12,
                background: ch.expired_docs_count > 0 ? '#fffbeb' : '#ecfdf5',
                borderRadius: 10,
                border: `1px solid ${ch.expired_docs_count > 0 ? '#fcd34d' : '#a7f3d0'}`,
              }}
            >
              <div style={{ fontSize: 12, color: '#64748b' }}>超 90 天待复核过期规则</div>
              <div
                style={{
                  fontSize: 20,
                  fontWeight: 700,
                  color: ch.expired_docs_count > 0 ? '#b45309' : '#047857',
                  marginTop: 4,
                }}
              >
                {ch.expired_docs_count} 份
              </div>
            </div>
          </div>

          <div style={{ fontSize: 12, color: '#475569', display: 'flex', alignItems: 'center', gap: 6 }}>
            <CheckCircle2 size={14} color="#059669" />
            所有平台检索均强制隔离执行 `platform IN (当前平台, common)`，杜绝跨平台规则串台。
          </div>
        </div>
      </div>
    </div>
  );
};
