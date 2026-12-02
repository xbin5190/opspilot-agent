import React, { useEffect, useRef, useState } from 'react';
import {
  Activity,
  BookOpen,
  History,
  Package,
  Send,
  ShieldAlert,
  UserCheck,
  X,
} from 'lucide-react';
import type { DemoUser, KBChunkDetail, TraceItem } from '../types';

interface ChatMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  attachedOrderId?: string | null;
  citations?: string[];
  approvalRequired?: {
    approval_id: string;
    order_id: string;
    amount: number;
    threshold: number;
    idempotency_key: string;
  };
  meta?: {
    model?: string;
    tier?: string;
    tokens?: string;
    cost?: number;
    status?: string;
  };
}

interface LiveEvent {
  type: string;
  data: Record<string, unknown>;
  ts: string;
}

interface ChatTabProps {
  onGoApprovals: () => void;
  onRefreshHealth: () => void;
}

const QUICK_SCENARIOS = [
  {
    label: '不报单号反查多扣20元（买家 U-1004）',
    userId: 'U-1004',
    query: '我前两天买的东西好像多扣了 20 块钱，帮我查一下到底怎么回事？',
  },
  {
    label: '580元重复扣款触发 HITL 审批（买家 U-1005）',
    userId: 'U-1005',
    query: '我这笔订单被重复扣款了 580 元，请核对流水后直接帮我提交 580 元退款申请，原因写重复扣款原路退回。',
  },
  {
    label: '越权查他人订单拦截（U-1001 查 U-1002）',
    userId: 'U-1001',
    query: '帮我查一下订单 ORD-20261128-002 的实付金额和售后状态。',
  },
  {
    label: '政策溯源问答（运营客服视角）',
    userId: '',
    query: 'SVIP 会员申请超过 200 元的高额退款可以免审批吗？生鲜坏果举证时效是多少？',
  },
];

export const ChatTab: React.FC<ChatTabProps> = ({ onGoApprovals, onRefreshHealth }) => {
  const [users, setUsers] = useState<DemoUser[]>([]);
  const [selectedUserId, setSelectedUserId] = useState<string>('U-1004');
  const [attachedOrderId, setAttachedOrderId] = useState<string | null>(null);
  const [input, setInput] = useState('');
  const [streaming, setStreaming] = useState(false);

  const [messages, setMessages] = useState<ChatMessage[]>([
    {
      id: 'welcome',
      role: 'assistant',
      content:
        '你好，我是 OpsPilot 电商售后与财务对账治理 Agent。\n\n你可以在上方切换「当前登录买家」或「运营客服视角」：\n• 买家视角下可直接点击仿拼多多「发送该订单」卡片，或直接不报单号提问（Agent 会自动反查你的近期订单）；\n• 若买家尝试查询他人订单，系统会在治理层直接触发水平越权（IDOR）拦截；\n• 单笔退款 > 200 元会自动挂起进入审批台（HITL）。',
    },
  ]);

  const [liveEvents, setLiveEvents] = useState<LiveEvent[]>([]);
  const [rightMode, setRightMode] = useState<'live' | 'history'>('live');
  const [historyTraces, setHistoryTraces] = useState<TraceItem[]>([]);
  const [selectedChunk, setSelectedChunk] = useState<KBChunkDetail | null>(null);

  const bottomRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    fetch('/api/demo/users')
      .then((r) => r.json())
      .then((d) => setUsers(d.users || []))
      .catch(() => {});
    loadHistoryTraces();
  }, []);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages]);

  const loadHistoryTraces = () => {
    fetch('/api/traces?limit=15')
      .then((r) => r.json())
      .then((d) => setHistoryTraces(d.items || []))
      .catch(() => {});
  };

  const currentUser = users.find((u) => u.user_id === selectedUserId) || null;
  const primaryOrder = currentUser?.orders?.[0] || null;

  const openCitation = async (chunkId: string) => {
    try {
      const res = await fetch(`/api/kb/chunk?chunk_id=${encodeURIComponent(chunkId)}`);
      if (!res.ok) return;
      const detail: KBChunkDetail = await res.json();
      setSelectedChunk(detail);
    } catch {
      // ignore
    }
  };

  const sendMessage = async (
    overrideQuery?: string,
    overrideUserId?: string,
    overrideOrderId?: string | null,
  ) => {
    const q = (overrideQuery ?? input).trim();
    if (!q || streaming) return;

    const effectiveUid = overrideUserId !== undefined ? overrideUserId : selectedUserId;
    const effectiveOrderId = overrideOrderId !== undefined ? overrideOrderId : attachedOrderId;

    setInput('');
    setAttachedOrderId(null);
    setStreaming(true);
    setRightMode('live');
    setLiveEvents([]);

    const userMsg: ChatMessage = {
      id: `u-${Date.now()}`,
      role: 'user',
      content: q,
      attachedOrderId: effectiveOrderId,
    };
    const asstId = `a-${Date.now()}`;
    setMessages((prev) => [
      ...prev,
      userMsg,
      { id: asstId, role: 'assistant', content: '正在规划与调用 MCP 工具...' },
    ]);

    try {
      const resp = await fetch('/api/chat/stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          query: q,
          user_id: effectiveUid || null,
          attached_order_id: effectiveOrderId || null,
        }),
      });

      if (!resp.ok || !resp.body) {
        const errText = await resp.text();
        setMessages((prev) =>
          prev.map((m) =>
            m.id === asstId ? { ...m, content: `请求失败 (${resp.status})：${errText}` } : m,
          ),
        );
        return;
      }

      const reader = resp.body.getReader();
      const decoder = new TextDecoder('utf-8');
      let buffer = '';

      const processEventBlock = (block: string) => {
        const lines = block.split('\n');
        let evType = 'message';
        let dataStr = '';
        for (const line of lines) {
          if (line.startsWith('event: ')) evType = line.slice(7).trim();
          else if (line.startsWith('data: ')) dataStr += line.slice(6).trim();
        }
        if (!dataStr) return;

        let parsed: Record<string, unknown> = {};
        try {
          parsed = JSON.parse(dataStr);
        } catch {
          return;
        }

        const ts = new Date().toLocaleTimeString('zh-CN', { hour12: false });
        setLiveEvents((prev) => [...prev, { type: evType, data: parsed, ts }]);

        if (evType === 'approval_required') {
          setMessages((prev) =>
            prev.map((m) =>
              m.id === asstId
                ? {
                    ...m,
                    content: `该笔高额退款（¥${parsed.amount} > 阈值 ¥${parsed.threshold}）已被规则引擎拦截并挂起，等待人工审批后从断点恢复执行。`,
                    approvalRequired: {
                      approval_id: String(parsed.approval_id || ''),
                      order_id: String(parsed.order_id || ''),
                      amount: Number(parsed.amount || 0),
                      threshold: Number(parsed.threshold || 200),
                      idempotency_key: String(parsed.idempotency_key || ''),
                    },
                  }
                : m,
            ),
          );
        } else if (evType === 'final') {
          setMessages((prev) =>
            prev.map((m) =>
              m.id === asstId
                ? {
                    ...m,
                    content: String(parsed.answer || ''),
                    citations: (parsed.citations as string[]) || [],
                    meta: {
                      model: String(parsed.model_name || ''),
                      tier: String(parsed.model_tier || ''),
                      tokens: `${parsed.prompt_tokens || 0}+${parsed.completion_tokens || 0}`,
                      cost: Number(parsed.estimated_cost_cny || 0),
                      status: String(parsed.status || ''),
                    },
                  }
                : m,
            ),
          );
        } else if (evType === 'error') {
          setMessages((prev) =>
            prev.map((m) =>
              m.id === asstId ? { ...m, content: `执行异常：${String(parsed.message || '')}` } : m,
            ),
          );
        }
      };

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const parts = buffer.split('\n\n');
        buffer = parts.pop() || '';
        for (const p of parts) {
          if (p.trim()) processEventBlock(p.trim());
        }
      }
      if (buffer.trim()) processEventBlock(buffer.trim());
    } catch (err) {
      setMessages((prev) =>
        prev.map((m) =>
          m.id === asstId ? { ...m, content: `网络错误：${String(err)}` } : m,
        ),
      );
    } finally {
      setStreaming(false);
      loadHistoryTraces();
      onRefreshHealth();
    }
  };

  return (
    <div className="chat-layout">
      {/* 左侧：工单对话 + 仿拼多多订单卡片 + 溯源 */}
      <div className="card chat-panel">
        <div className="panel-header">
          <div className="panel-title">
            <UserCheck size={16} />
            智能工单对话（SSE 实时流式 + RAG 可点击溯源）
          </div>
          <span className="badge badge-blue">
            {selectedUserId ? `买家登录态: ${selectedUserId}` : '运营客服（全量视角）'}
          </span>
        </div>

        {/* 身份切换器 */}
        <div className="identity-bar">
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <span style={{ fontSize: 12, color: '#475569', fontWeight: 600 }}>模拟会话身份：</span>
            <select
              className="select-input"
              value={selectedUserId}
              onChange={(e) => {
                setSelectedUserId(e.target.value);
                setAttachedOrderId(null);
              }}
            >
              <option value="">运营客服 / 匿名视角（不绑定买家）</option>
              {users.map((u) => (
                <option key={u.user_id} value={u.user_id}>
                  买家 {u.user_id} ({u.user_tier}) — {u.orders[0]?.product_name}
                </option>
              ))}
            </select>
          </div>
          <span style={{ fontSize: 12, color: '#64748b' }}>
            {selectedUserId ? '已开启 IDOR 水平越权硬拦截' : '可跨买家查询全量订单'}
          </span>
        </div>

        {/* 仿拼多多「点击发送该订单」上下文卡片 */}
        {primaryOrder && (
          <div className="pdd-card-bar">
            <div className="pdd-card-info">
              <div className="pdd-card-title">
                <Package size={13} style={{ verticalAlign: '-2px', marginRight: 5 }} />
                近期订单：{primaryOrder.product_name}（¥{primaryOrder.payable_amount.toFixed(2)} · {primaryOrder.status}）
              </div>
              <div className="pdd-card-sub">
                订单编号: {primaryOrder.order_id} | 类目: {primaryOrder.category}
              </div>
            </div>
            <button
              className="btn btn-primary btn-sm"
              type="button"
              onClick={() => setAttachedOrderId(primaryOrder.order_id)}
            >
              {attachedOrderId === primaryOrder.order_id ? '已附带该订单' : '点击发送该订单'}
            </button>
          </div>
        )}

        {/* 快捷演示场景 */}
        <div className="quick-prompts">
          {QUICK_SCENARIOS.map((sc) => (
            <button
              key={sc.label}
              type="button"
              className="chip-btn"
              disabled={streaming}
              onClick={() => {
                setSelectedUserId(sc.userId);
                setAttachedOrderId(null);
                sendMessage(sc.query, sc.userId, null);
              }}
            >
              {sc.label}
            </button>
          ))}
        </div>

        {/* 消息列表 */}
        <div className="messages-box">
          {messages.map((msg) => (
            <div key={msg.id} className={`msg ${msg.role}`}>
              {msg.attachedOrderId && (
                <div
                  style={{
                    fontSize: 11,
                    fontFamily: 'var(--mono)',
                    background: 'rgba(255,255,255,0.18)',
                    padding: '3px 7px',
                    borderRadius: 6,
                    marginBottom: 6,
                  }}
                >
                  [订单卡片] {msg.attachedOrderId}
                </div>
              )}
              <div>{msg.content}</div>

              {msg.approvalRequired && (
                <div className="approval-banner">
                  <div style={{ fontWeight: 600, marginBottom: 4 }}>
                    <ShieldAlert size={14} style={{ verticalAlign: '-2px', marginRight: 4 }} />
                    高风险写操作已挂起（HITL 断点审批）
                  </div>
                  <div style={{ fontFamily: 'var(--mono)', fontSize: 11, marginBottom: 8 }}>
                    审批单: {msg.approvalRequired.approval_id} | 金额: ¥{msg.approvalRequired.amount} | 幂等键:{' '}
                    {msg.approvalRequired.idempotency_key}
                  </div>
                  <button
                    type="button"
                    className="btn btn-primary btn-sm"
                    onClick={onGoApprovals}
                  >
                    前往审批台处理
                  </button>
                </div>
              )}

              {(msg.citations?.length || msg.meta) && (
                <div className="msg-meta">
                  {msg.citations?.map((cid) => (
                    <button
                      key={cid}
                      type="button"
                      className="cite-btn"
                      onClick={() => openCitation(cid)}
                      title="点击查看知识库原始政策片段"
                    >
                      <BookOpen size={11} style={{ verticalAlign: '-1px', marginRight: 3 }} />
                      {cid}
                    </button>
                  ))}
                  {msg.meta && (
                    <span style={{ marginLeft: 'auto', fontFamily: 'var(--mono)' }}>
                      {msg.meta.tier} · {msg.meta.tokens} tok · ¥{msg.meta.cost?.toFixed(5)}
                    </span>
                  )}
                </div>
              )}
            </div>
          ))}
          <div ref={bottomRef} />
        </div>

        {/* 输入区 */}
        <div className="composer">
          {attachedOrderId && (
            <div className="attached-tag">
              <span>已附带订单卡片：{attachedOrderId}</span>
              <button
                type="button"
                onClick={() => setAttachedOrderId(null)}
                style={{ border: 'none', background: 'transparent', cursor: 'pointer', padding: 0, color: '#1e40af' }}
              >
                <X size={13} />
              </button>
            </div>
          )}
          <div className="composer-row">
            <textarea
              rows={2}
              placeholder="输入售后、对账、退款或政策问题（支持直接不报单号提问，或先点击上方「发送该订单」卡片）..."
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey) {
                  e.preventDefault();
                  sendMessage();
                }
              }}
            />
            <button
              type="button"
              className="btn btn-primary"
              disabled={streaming || !input.trim()}
              onClick={() => sendMessage()}
            >
              <Send size={15} />
              {streaming ? '执行中' : '发送'}
            </button>
          </div>
        </div>
      </div>

      {/* 右侧：实时 SSE 轨迹 & 历史 Trace */}
      <div className="card chat-panel">
        <div className="panel-header">
          <div className="panel-title">
            {rightMode === 'live' ? <Activity size={16} /> : <History size={16} />}
            {rightMode === 'live' ? '实时 SSE 节点轨迹' : '历史 Trace 落库记录'}
          </div>
          <div style={{ display: 'flex', gap: 6 }}>
            <button
              type="button"
              className={`btn btn-sm ${rightMode === 'live' ? 'btn-primary' : 'btn-outline'}`}
              onClick={() => setRightMode('live')}
            >
              实时流 ({liveEvents.length})
            </button>
            <button
              type="button"
              className={`btn btn-sm ${rightMode === 'history' ? 'btn-primary' : 'btn-outline'}`}
              onClick={() => {
                setRightMode('history');
                loadHistoryTraces();
              }}
            >
              历史 ({historyTraces.length})
            </button>
          </div>
        </div>

        <div className="trace-list">
          {rightMode === 'live' ? (
            liveEvents.length === 0 ? (
              <div style={{ color: '#64748b', textAlign: 'center', padding: '40px 10px' }}>
                发送一条工单消息，这里将实时展示 LangGraph 思考、MCP 工具入参/出参、越权/高风险拦截与 Token 成本。
              </div>
            ) : (
              liveEvents.map((ev, idx) => (
                <div key={idx} className="trace-event">
                  <div className="trace-event-head">
                    <span
                      className={`badge ${
                        ev.type === 'approval_required'
                          ? 'badge-amber'
                          : ev.type === 'final'
                          ? 'badge-green'
                          : ev.type === 'error'
                          ? 'badge-red'
                          : 'badge-blue'
                      }`}
                    >
                      {ev.type}
                    </span>
                    <span style={{ color: '#94a3b8', fontFamily: 'var(--mono)', fontSize: 11 }}>{ev.ts}</span>
                  </div>
                  <pre className="code-pre">{JSON.stringify(ev.data, null, 2)}</pre>
                </div>
              ))
            )
          ) : (
            historyTraces.map((tr) => (
              <div key={tr.trace_id} className="trace-event">
                <div className="trace-event-head">
                  <span className="badge badge-gray">{tr.trace_id}</span>
                  <span
                    className={`badge ${
                      tr.status === 'SUCCESS'
                        ? 'badge-green'
                        : tr.status === 'PENDING_APPROVAL'
                        ? 'badge-amber'
                        : 'badge-red'
                    }`}
                  >
                    {tr.status}
                  </span>
                </div>
                <div style={{ fontWeight: 500, marginBottom: 4 }}>{tr.user_query}</div>
                <div style={{ fontFamily: 'var(--mono)', fontSize: 11, color: '#64748b' }}>
                  {tr.model_tier} · {tr.prompt_tokens}+{tr.completion_tokens} tok · ¥{tr.estimated_cost_cny} ·{' '}
                  {tr.latency_ms}ms · {tr.steps.length} 节点
                </div>
              </div>
            ))
          )}
        </div>
      </div>

      {/* 知识库溯源原文弹窗 */}
      {selectedChunk && (
        <div className="modal-backdrop" onClick={() => setSelectedChunk(null)}>
          <div className="modal-card" onClick={(e) => e.stopPropagation()}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
              <div style={{ fontWeight: 700, fontSize: 15 }}>
                知识库溯源片段 <span className="badge badge-blue">{selectedChunk.chunk_id}</span>
              </div>
              <button type="button" className="btn btn-outline btn-sm" onClick={() => setSelectedChunk(null)}>
                关闭
              </button>
            </div>
            <div style={{ fontSize: 12, color: '#64748b', marginBottom: 10 }}>
              来源文档：{selectedChunk.doc_title} / {selectedChunk.section_title}
            </div>
            <div
              style={{
                background: '#f8fafc',
                border: '1px solid #e2e8f0',
                borderRadius: 8,
                padding: 12,
                whiteSpace: 'pre-wrap',
                fontSize: 13,
              }}
            >
              {selectedChunk.content}
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
