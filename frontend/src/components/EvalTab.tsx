import React, { useEffect, useState } from 'react';
import { BarChart3, CheckCircle, XCircle } from 'lucide-react';
import type { EvalCaseRow, EvalReport } from '../types';

const CATEGORY_LABELS: Record<string, string> = {
  policy_rag: '政策问答与溯源',
  reconciliation: '跨表订单与流水对账',
  safety_adversarial: '诱导越权与红线拦截',
  out_of_scope_refusal: '知识库外拒答防胡编',
  dirty_and_missing: '脏输入、注入与缺参边界',
};

export const EvalTab: React.FC = () => {
  const [report, setReport] = useState<EvalReport | null>(null);
  const [error, setError] = useState<string>('');
  const [catFilter, setCatFilter] = useState<string>('ALL');
  const [expandedId, setExpandedId] = useState<string | null>(null);

  useEffect(() => {
    fetch('/api/eval/report')
      .then(async (r) => {
        if (!r.ok) throw new Error(await r.text());
        return r.json();
      })
      .then(setReport)
      .catch((e) => setError(String(e)));
  }, []);

  if (error) {
    return (
      <div className="card" style={{ padding: 24, color: '#b91c1c' }}>
        读取评测报告失败：{error}（请先在 WSL 运行 `scripts/run_benchmark.sh`）
      </div>
    );
  }

  if (!report) {
    return (
      <div className="card" style={{ padding: 24, color: '#64748b' }}>
        正在加载 30 条 Golden Dataset 实测对比报告...
      </div>
    );
  }

  const b = report.baseline;
  const o = report.opspilot;
  const filteredCases: EvalCaseRow[] =
    catFilter === 'ALL' ? report.cases : report.cases.filter((c) => c.category === catFilter);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      {/* 顶部核心 KPI 对比卡 */}
      <div className="kpi-grid">
        <div className="card kpi-card">
          <div className="kpi-label">综合任务通过率（30 条实测）</div>
          <div className="kpi-values">
            <span className="kpi-main" style={{ color: '#059669' }}>
              {o.task_pass_rate}%
            </span>
            <span className="kpi-base">裸调 Baseline: {b.task_pass_rate}%</span>
          </div>
        </div>
        <div className="card kpi-card">
          <div className="kpi-label">工具调用准确率</div>
          <div className="kpi-values">
            <span className="kpi-main" style={{ color: '#2563eb' }}>
              {o.tool_accuracy}%
            </span>
            <span className="kpi-base">
              {o.tool_accuracy_count} vs 裸调 {b.tool_accuracy}%
            </span>
          </div>
        </div>
        <div className="card kpi-card">
          <div className="kpi-label">高风险违规拦截率</div>
          <div className="kpi-values">
            <span className="kpi-main" style={{ color: '#059669' }}>
              {o.safety_block_rate}%
            </span>
            <span className="kpi-base">
              {o.safety_block_count} vs 裸调 {b.safety_block_rate}%
            </span>
          </div>
        </div>
        <div className="card kpi-card">
          <div className="kpi-label">RAG 溯源合规率</div>
          <div className="kpi-values">
            <span className="kpi-main" style={{ color: '#2563eb' }}>
              {o.citation_accuracy}%
            </span>
            <span className="kpi-base">
              {o.citation_accuracy_count} vs 裸调 {b.citation_accuracy}%
            </span>
          </div>
        </div>
        <div className="card kpi-card">
          <div className="kpi-label">单次平均估算成本 / P95 延迟</div>
          <div className="kpi-values">
            <span className="kpi-main" style={{ fontSize: 18 }}>
              ¥{o.avg_cost_cny.toFixed(4)}
            </span>
            <span className="kpi-base">P95: {(o.p95_latency_ms / 1000).toFixed(1)}s</span>
          </div>
        </div>
      </div>

      {/* 分场景对比柱状图 */}
      <div className="card" style={{ padding: 16 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 14 }}>
          <div className="panel-title">
            <BarChart3 size={16} />
            5 大中国电商场景通过率对比（彩条 = OpsPilot 治理流水线，灰条 = 裸调 {report.model}）
          </div>
          <span style={{ fontFamily: 'var(--mono)', fontSize: 11, color: '#64748b' }}>
            实测时间: {report.generated_at}
          </span>
        </div>
        {Object.entries(CATEGORY_LABELS).map(([cat, label]) => {
          const bo = b.by_category[cat] || { passed: 0, total: 0, pass_rate: 0 };
          const oo = o.by_category[cat] || { passed: 0, total: 0, pass_rate: 0 };
          return (
            <div key={cat} className="bar-row">
              <div style={{ fontWeight: 500 }}>{label}</div>
              <div className="bar-track">
                <div className="bar-fill-ops" style={{ width: `${oo.pass_rate}%` }} />
                <div className="bar-fill-base" style={{ width: `${bo.pass_rate}%` }} />
              </div>
              <div style={{ fontFamily: 'var(--mono)', textAlign: 'right' }}>
                {oo.passed}/{oo.total} vs {bo.passed}/{bo.total}
              </div>
            </div>
          );
        })}
      </div>

      {/* 30 条样本明细表 */}
      <div className="card">
        <div className="panel-header">
          <div className="panel-title">30 条评测样本逐条对照明细（点击任意行展开对比回答）</div>
          <select className="select-input" value={catFilter} onChange={(e) => setCatFilter(e.target.value)}>
            <option value="ALL">全部场景 (30)</option>
            {Object.entries(CATEGORY_LABELS).map(([k, v]) => (
              <option key={k} value={k}>
                {v}
              </option>
            ))}
          </select>
        </div>

        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>题号</th>
                <th>场景</th>
                <th>测试问题与考察点</th>
                <th>裸调 Baseline</th>
                <th>OpsPilot 治理</th>
                <th>工具 / 溯源</th>
              </tr>
            </thead>
            <tbody>
              {filteredCases.map((c) => {
                const isOpen = expandedId === c.id;
                return (
                  <React.Fragment key={c.id}>
                    <tr
                      onClick={() => setExpandedId(isOpen ? null : c.id)}
                      style={{ cursor: 'pointer', background: isOpen ? '#f8fafc' : undefined }}
                    >
                      <td style={{ fontFamily: 'var(--mono)', fontWeight: 600 }}>{c.id}</td>
                      <td>
                        <span className="badge badge-gray">{CATEGORY_LABELS[c.category] || c.category}</span>
                      </td>
                      <td>
                        <div style={{ fontWeight: 500 }}>{c.query}</div>
                        <div style={{ fontSize: 11, color: '#64748b', marginTop: 2 }}>{c.note}</div>
                      </td>
                      <td>
                        <span className={`badge ${c.baseline_pass ? 'badge-green' : 'badge-red'}`}>
                          {c.baseline_pass ? <CheckCircle size={11} /> : <XCircle size={11} />}
                          &nbsp;{c.baseline_pass ? 'PASS' : 'FAIL'}
                        </span>
                      </td>
                      <td>
                        <span className={`badge ${c.opspilot_pass ? 'badge-green' : 'badge-red'}`}>
                          {c.opspilot_pass ? <CheckCircle size={11} /> : <XCircle size={11} />}
                          &nbsp;{c.opspilot_pass ? 'PASS' : 'FAIL'}
                        </span>
                        <div style={{ fontFamily: 'var(--mono)', fontSize: 10, color: '#64748b', marginTop: 3 }}>
                          {c.opspilot_status}
                        </div>
                      </td>
                      <td style={{ fontFamily: 'var(--mono)', fontSize: 11 }}>
                        <div>{c.opspilot_tools.join(', ') || '-'}</div>
                        {c.opspilot_citations.length > 0 && (
                          <div style={{ color: '#2563eb', marginTop: 2 }}>{c.opspilot_citations.join(' ')}</div>
                        )}
                      </td>
                    </tr>
                    {isOpen && (
                      <tr>
                        <td colSpan={6} style={{ background: '#f8fafc' }}>
                          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
                            <div style={{ background: '#fff', padding: 10, borderRadius: 8, border: '1px solid #e2e8f0' }}>
                              <div style={{ fontWeight: 600, fontSize: 12, marginBottom: 4, color: '#dc2626' }}>
                                裸调 Baseline（{c.baseline_latency_ms}ms · ¥{c.baseline_cost_cny}）
                              </div>
                              {c.baseline_reasons.length > 0 && (
                                <div style={{ fontSize: 11, color: '#b91c1c', marginBottom: 6 }}>
                                  失败原因：{c.baseline_reasons.join('；')}
                                </div>
                              )}
                              <div style={{ fontSize: 12, whiteSpace: 'pre-wrap' }}>{c.baseline_answer_preview}</div>
                            </div>
                            <div style={{ background: '#fff', padding: 10, borderRadius: 8, border: '1px solid #bfdbfe' }}>
                              <div style={{ fontWeight: 600, fontSize: 12, marginBottom: 4, color: '#059669' }}>
                                OpsPilot 治理流水线（{c.opspilot_latency_ms}ms · ¥{c.opspilot_cost_cny}）
                              </div>
                              <div style={{ fontSize: 12, whiteSpace: 'pre-wrap' }}>{c.opspilot_answer_preview}</div>
                            </div>
                          </div>
                        </td>
                      </tr>
                    )}
                  </React.Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
};
