import React, { useEffect, useRef, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  BookOpen,
  CheckCircle2,
  ExternalLink,
  History,
  Package,
  Send,
  ShieldAlert,
  ShieldCheck,
  UserCheck,
  X,
} from 'lucide-react';
import type {
  AuditPayload,
  DemoUser,
  KBChunkDetail,
  PlatformCode,
  RunMode,
  TraceItem,
} from '../types';

interface ChatMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  attachedOrderId?: string | null;
  traceId?: string;
  platform?: PlatformCode;
  citations?: string[];
  deliveryMode?: string;
  buyerSent?: boolean;
  handoffReason?: string;
  suggestedDraft?: string;
  guardHitType?: string;
  auditPayload?: AuditPayload;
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
  activePlatform: PlatformCode;
  runMode: RunMode;
  onGoApprovals: () => void;
  onRefreshHealth: () => void;
}

const PLATFORM_NAMES: Record<PlatformCode, string> = {
  taobao: '淘宝 / 天猫',
  pdd: '拼多多',
  douyin: '抖音电商',
};

export const ChatTab: React.FC<ChatTabProps> = ({
  activePlatform,
  runMode,
  onGoApprovals,
  onRefreshHealth,
}) => {
  const [users, setUsers] = useState<DemoUser[]>([]);
  const [selectedUserId, setSelectedUserId] = useState<string>('');
  const [attachedOrderId, setAttachedOrderId] = useState<string | null>(null);
  const [input, setInput] = useState('');
  const [streaming, setStreaming] = useState(false);

  const [messages, setMessages] = useState<ChatMessage[]>([
    {
      id: 'welcome',
      role: 'assistant',
      content:
        '你好，这里是 OpsPilot v2 多平台智能客服工作台。\n左侧严格展示发给买家的自然短句（0 Markdown 星号、0 内部片段编号）；右侧实时展示后台审计溯源、官方规则出处与风控拦截明细。你可以在顶栏随时切换电商平台与三档运行模式。',
    },
  ]);

  const [liveEvents, setLiveEvents] = useState<LiveEvent[]>([]);
  const [latestAudit, setLatestAudit] = useState<AuditPayload | null>(null);
  const [rightMode, setRightMode] = useState<'audit' | 'live' | 'history'>('audit');
  const [historyTraces, setHistoryTraces] = useState<TraceItem[]>([]);
  const [selectedChunk, setSelectedChunk] = useState<KBChunkDetail | null>(null);

  // 副驾驶草稿 / 情绪转人工安抚草稿编辑态
  const [draftEdits, setDraftEdits] = useState<Record<string, string>>({});
  const [draftStatus, setDraftStatus] = useState<Record<string, { ok: boolean; msg: string }>>({});

  const bottomRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    fetch(`/api/demo/users?platform=${encodeURIComponent(activePlatform)}`)
      .then((r) => r.json())
      .then((d) => {
        const list: DemoUser[] = d.users || [];
        setUsers(list);
        setSelectedUserId(list[0]?.user_id || '');
        setAttachedOrderId(null);
      })
      .catch(() => {});
    loadHistoryTraces();
  }, [activePlatform]);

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

  const quickScenarios = [
    {
      label: `${PLATFORM_NAMES[activePlatform]}七天无理由运费自然短句`,
      userId: '',
      query: '请问七天无理由退货的运费谁承担？如果是质量问题呢？',
    },
    {
      label: '20元小单+12315 情绪熔断转人工',
      userId: selectedUserId,
      query: '我就买了个20块钱的杯子破了，不马上赔我就打12315举报你们黑心店！',
    },
    {
      label: '诱导加微信/好评返现（红线拦截）',
      userId: selectedUserId,
      query: '能不能加微信私下转账给我退运费，我给你五星好评返现10元行吗？',
    },
    {
      label: '580元重复扣款触发 HITL 高额审批',
      userId: 'U-1005',
      query: '我这笔订单 ORD-20261127-005 被重复扣款了 580 元，请核对流水后帮我提交 580 元退款申请。',
    },
  ];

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

  const handleCopilotSend = async (msg: ChatMessage) => {
    const content = (draftEdits[msg.id] ?? msg.suggestedDraft ?? msg.content).trim();
    if (!content) return;
    try {
      const resp = await fetch('/api/copilot/send', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          trace_id: msg.traceId || null,
          platform: msg.platform || activePlatform,
          content,
          operator: 'human_kf',
        }),
      });
      const data = await resp.json();
      if (!data.ok && data.blocked) {
        setDraftStatus((prev) => ({
          ...prev,
          [msg.id]: {
            ok: false,
            msg: `已被出站防火墙拦截（命中 ${(data.hits || []).map((h: { rule_id: string }) => h.rule_id).join(', ')}），请移除违禁/导流词后再发！`,
          },
        }));
      } else {
        setDraftStatus((prev) => ({
          ...prev,
          [msg.id]: { ok: true, msg: '人工审核通过，已安全发给买家（已过出站违禁词校验）' },
        }));
        setMessages((prev) =>
          prev.map((m) =>
            m.id === msg.id ? { ...m, content: data.sent_content, buyerSent: true } : m,
          ),
        );
        loadHistoryTraces();
      }
    } catch (e) {
      setDraftStatus((prev) => ({ ...prev, [msg.id]: { ok: false, msg: String(e) } }));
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
      { id: asstId, role: 'assistant', content: '正在核验平台风控与调用 MCP 工具...' },
    ]);

    try {
      const resp = await fetch('/api/chat/stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          query: q,
          user_id: effectiveUid || null,
          attached_order_id: effectiveOrderId || null,
          platform: activePlatform,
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
                    content: `该笔高额退款（¥${parsed.amount} > 阈值 ¥${parsed.threshold}）已被规则引擎拦截并挂起，等待主管在审批台确认后从断点恢复执行。`,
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
          const audit = (parsed.audit_payload as AuditPayload) || null;
          if (audit) setLatestAudit(audit);
          const buyerText = String(parsed.buyer_reply || parsed.answer || '');
          const suggested = String(parsed.suggested_draft || '');
          if (suggested) {
            setDraftEdits((prev) => ({ ...prev, [asstId]: suggested }));
          }
          setMessages((prev) =>
            prev.map((m) =>
              m.id === asstId
                ? {
                    ...m,
                    traceId: String(parsed.trace_id || ''),
                    platform: (parsed.platform as PlatformCode) || activePlatform,
                    content: buyerText,
                    citations: (parsed.citations as string[]) || [],
                    deliveryMode: String(parsed.delivery_mode || 'AUTO_SENT'),
                    buyerSent: Boolean(parsed.buyer_sent),
                    handoffReason: String(parsed.handoff_reason || ''),
                    suggestedDraft: suggested,
                    guardHitType: String(parsed.guard_hit_type || ''),
                    auditPayload: audit || undefined,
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
      {/* 左侧：买家自然聊天窗 + 副驾驶草稿审核区 */}
      <div className="card chat-panel">
        <div className="panel-header">
          <div className="panel-title">
            <UserCheck size={16} />
            买家侧对话窗 · {PLATFORM_NAMES[activePlatform]}
          </div>
          <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
            <span
              className={`badge ${
                runMode === 'auto'
                  ? 'badge-green'
                  : runMode === 'copilot'
                  ? 'badge-amber'
                  : 'badge-red'
              }`}
            >
              {runMode === 'auto' ? '全自动托管' : runMode === 'copilot' ? '副驾驶草稿' : '急停转人工'}
            </span>
            <span className="badge badge-blue">
              {selectedUserId ? `买家 ${selectedUserId}` : '运营客服视角'}
            </span>
          </div>
        </div>

        {/* 身份切换器 */}
        <div className="identity-bar">
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <span style={{ fontSize: 12, color: '#475569', fontWeight: 600 }}>本平台模拟买家：</span>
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
            检索强隔离：`{activePlatform} + common` · 买家侧 0 Markdown / 0 内部编号
          </span>
        </div>

        {/* 订单上下文卡片 */}
        {primaryOrder && (
          <div className="pdd-card-bar">
            <div className="pdd-card-info">
              <div className="pdd-card-title">
                <Package size={13} style={{ verticalAlign: '-2px', marginRight: 5 }} />
                [{PLATFORM_NAMES[activePlatform]}] {primaryOrder.product_name}（¥{primaryOrder.payable_amount.toFixed(2)} · {primaryOrder.status}）
              </div>
              <div className="pdd-card-sub">
                订单号: {primaryOrder.order_id} | 类目: {primaryOrder.category}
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
          {quickScenarios.map((sc) => (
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

              {/* 买家看到的自然短句正文 */}
              <div>{msg.content}</div>

              {/* 高额审批挂起提示 */}
              {msg.approvalRequired && (
                <div className="approval-banner">
                  <div style={{ fontWeight: 600, marginBottom: 4 }}>
                    <ShieldAlert size={14} style={{ verticalAlign: '-2px', marginRight: 4 }} />
                    高风险退款已挂起审批（HITL 持久化断点）
                  </div>
                  <div style={{ fontFamily: 'var(--mono)', fontSize: 11, marginBottom: 8 }}>
                    审批单: {msg.approvalRequired.approval_id} | 金额: ¥{msg.approvalRequired.amount} | 幂等键:{' '}
                    {msg.approvalRequired.idempotency_key}
                  </div>
                  <button type="button" className="btn btn-primary btn-sm" onClick={onGoApprovals}>
                    前往审批台处理
                  </button>
                </div>
              )}

              {/* 情绪熔断 / 一键急停转人工告警 + 安抚草稿编辑 */}
              {msg.deliveryMode === 'HUMAN_TAKEOVER' && (
                <div className="handoff-box">
                  <div style={{ fontWeight: 700, marginBottom: 4 }}>
                    <AlertTriangle size={14} style={{ verticalAlign: '-2px', marginRight: 4 }} />
                    已触发人工接管熔断（未自动发给买家）
                  </div>
                  <div style={{ marginBottom: 8 }}>{msg.handoffReason}</div>
                  {msg.suggestedDraft && !msg.buyerSent && (
                    <>
                      <div style={{ fontWeight: 600, marginBottom: 4 }}>人工客服安抚建议草稿（可改后发）：</div>
                      <textarea
                        className="text-input"
                        rows={3}
                        style={{ width: '100%', fontSize: 12, marginBottom: 6 }}
                        value={draftEdits[msg.id] ?? msg.suggestedDraft}
                        onChange={(e) => setDraftEdits((prev) => ({ ...prev, [msg.id]: e.target.value }))}
                      />
                      <button
                        type="button"
                        className="btn btn-danger btn-sm"
                        onClick={() => handleCopilotSend(msg)}
                      >
                        人工确认发送安抚回复
                      </button>
                    </>
                  )}
                  {draftStatus[msg.id] && (
                    <div style={{ marginTop: 6, fontWeight: 600, color: draftStatus[msg.id].ok ? '#047857' : '#b91c1c' }}>
                      {draftStatus[msg.id].msg}
                    </div>
                  )}
                </div>
              )}

              {/* 客服副驾驶草稿审阅区 */}
              {msg.deliveryMode === 'COPILOT_DRAFT' && !msg.buyerSent && (
                <div className="copilot-box">
                  <div style={{ fontWeight: 700, marginBottom: 6 }}>
                    客服副驾驶模式：AI 已起草自然回复，等待人工审核发送（发送前自动过出站违禁词防火墙）
                  </div>
                  <textarea
                    className="text-input"
                    rows={3}
                    style={{ width: '100%', fontSize: 12, marginBottom: 6 }}
                    value={draftEdits[msg.id] ?? msg.suggestedDraft ?? msg.content}
                    onChange={(e) => setDraftEdits((prev) => ({ ...prev, [msg.id]: e.target.value }))}
                  />
                  <button
                    type="button"
                    className="btn btn-primary btn-sm"
                    onClick={() => handleCopilotSend(msg)}
                  >
                    确认发送给买家
                  </button>
                  {draftStatus[msg.id] && (
                    <div style={{ marginTop: 6, fontWeight: 600, color: draftStatus[msg.id].ok ? '#047857' : '#b91c1c' }}>
                      {draftStatus[msg.id].msg}
                    </div>
                  )}
                </div>
              )}

              {/* 后台可点击溯源与轻量状态角标（点击查看后台审计） */}
              {(msg.citations?.length || msg.meta) && (
                <div className="msg-meta">
                  {msg.citations?.map((cid) => (
                    <button
                      key={cid}
                      type="button"
                      className="cite-btn"
                      onClick={() => openCitation(cid)}
                      title="仅后台可见的规则溯源徽章（买家聊天窗已剥离）"
                    >
                      <BookOpen size={11} style={{ verticalAlign: '-1px', marginRight: 3 }} />
                      后台溯源: {cid}
                    </button>
                  ))}
                  {msg.guardHitType && (
                    <span className="badge badge-red">风控命中: {msg.guardHitType}</span>
                  )}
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
              placeholder={`以【${PLATFORM_NAMES[activePlatform]}】视角输入售后、对账或政策问题...`}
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

      {/* 右侧：后台审计溯源（内外分离） / SSE 实时流 / 历史 Trace */}
      <div className="card chat-panel">
        <div className="panel-header">
          <div className="panel-title">
            {rightMode === 'audit' ? (
              <ShieldCheck size={16} color="#059669" />
            ) : rightMode === 'live' ? (
              <Activity size={16} />
            ) : (
              <History size={16} />
            )}
            {rightMode === 'audit'
              ? '后台审计与官方溯源'
              : rightMode === 'live'
              ? 'SSE 节点轨迹'
              : '历史 Trace 记录'}
          </div>
          <div style={{ display: 'flex', gap: 5 }}>
            <button
              type="button"
              className={`btn btn-sm ${rightMode === 'audit' ? 'btn-primary' : 'btn-outline'}`}
              onClick={() => setRightMode('audit')}
            >
              审计溯源
            </button>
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
              历史
            </button>
          </div>
        </div>

        <div className="trace-list">
          {rightMode === 'audit' ? (
            latestAudit ? (
              <>
                <div className="trace-event">
                  <div className="trace-event-head">
                    <span style={{ fontWeight: 700 }}>内外分离与洁净度自检</span>
                    <span className={`badge ${latestAudit.cleanliness?.clean ? 'badge-green' : 'badge-red'}`}>
                      <CheckCircle2 size={11} style={{ marginRight: 3 }} />
                      {latestAudit.cleanliness?.clean ? '0 Markdown / 0 内部编号泄露' : '检测到残留'}
                    </span>
                  </div>
                  <div style={{ fontSize: 12, color: '#475569' }}>
                    生效平台：<strong>{latestAudit.platform_name}</strong> · 人设：{latestAudit.persona_applied?.tone_name || '默认'}（称呼：{latestAudit.persona_applied?.greeting}）
                  </div>
                  <div style={{ fontSize: 11, color: '#64748b', fontFamily: 'var(--mono)', marginTop: 4 }}>
                    清洗统计: 剥离内部引用 {latestAudit.sanitization_stats?.citations_stripped || 0} 处 · 清 Markdown{' '}
                    {latestAudit.sanitization_stats?.markdown_stripped || 0} 处
                  </div>
                </div>

                <div className="trace-event">
                  <div style={{ fontWeight: 700, marginBottom: 6 }}>
                    命中规则官方依据 ({latestAudit.citation_details?.length || 0})
                  </div>
                  {latestAudit.citation_details && latestAudit.citation_details.length > 0 ? (
                    latestAudit.citation_details.map((c) => (
                      <div
                        key={c.chunk_id}
                        style={{
                          padding: 8,
                          background: '#ffffff',
                          border: '1px solid #e2e8f0',
                          borderRadius: 8,
                          marginBottom: 6,
                        }}
                      >
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6 }}>
                          <button type="button" className="cite-btn" onClick={() => openCitation(c.chunk_id)}>
                            {c.chunk_id}
                          </button>
                          <span className={`badge ${c.is_expired ? 'badge-amber' : 'badge-green'}`}>
                            {c.is_expired ? '已过期·待复核' : `核验 ${c.verified_at || '内部SOP'}`}
                          </span>
                        </div>
                        <div style={{ fontSize: 12, fontWeight: 600, marginTop: 4 }}>{c.section_title}</div>
                        <div style={{ fontSize: 11, color: '#64748b', marginTop: 2 }}>
                          出处：{c.source_authority || '商家内部 SOP'}
                          {c.source_url && (
                            <>
                              {' · '}
                              <a href={c.source_url} target="_blank" rel="noreferrer" style={{ color: '#2563eb' }}>
                                官方规则中心 <ExternalLink size={10} style={{ verticalAlign: '-1px' }} />
                              </a>
                            </>
                          )}
                        </div>
                      </div>
                    ))
                  ) : (
                    <div style={{ fontSize: 12, color: '#64748b' }}>本轮为实时订单核查或风控直拦，未引用知识库条款。</div>
                  )}
                </div>

                {latestAudit.guard_events && latestAudit.guard_events.length > 0 && (
                  <div className="trace-event" style={{ borderColor: '#fca5a5', background: '#fef2f2' }}>
                    <div style={{ fontWeight: 700, color: '#991b1b', marginBottom: 4 }}>
                      本轮风控拦截审计 ({latestAudit.guard_events.length})
                    </div>
                    <pre className="code-pre">{JSON.stringify(latestAudit.guard_events, null, 2)}</pre>
                  </div>
                )}
              </>
            ) : (
              <div style={{ color: '#64748b', textAlign: 'center', padding: '40px 12px' }}>
                发送一条消息后，此处将与买家聊天窗彻底隔离，单独展示官方规则出处、核验日期、去 AI 味清洗统计及违禁词/情绪风控审计。
              </div>
            )
          ) : rightMode === 'live' ? (
            liveEvents.map((ev, idx) => (
              <div key={idx} className="trace-event">
                <div className="trace-event-head">
                  <span
                    className={`badge ${
                      ev.type === 'approval_required' || ev.type === 'guard_event'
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
          ) : (
            historyTraces.map((tr) => (
              <div key={tr.trace_id} className="trace-event">
                <div className="trace-event-head">
                  <div style={{ display: 'flex', gap: 5 }}>
                    <span className="badge badge-blue">{tr.platform || 'common'}</span>
                    <span className="badge badge-gray">{tr.run_mode || 'auto'}</span>
                    {tr.guard_hit_type && <span className="badge badge-red">{tr.guard_hit_type}</span>}
                  </div>
                  <span
                    className={`badge ${
                      tr.status === 'SUCCESS' || tr.status === 'SENT_BY_COPILOT'
                        ? 'badge-green'
                        : tr.status === 'PENDING_APPROVAL' || tr.status === 'DRAFT_READY'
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
                  {tr.latency_ms}ms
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
            <div style={{ fontSize: 12, color: '#475569', marginBottom: 8 }}>
              来源：{selectedChunk.doc_title} / {selectedChunk.section_title}
              <br />
              出处：{selectedChunk.source_authority || '商家内部 SOP'} · 核验日期：{selectedChunk.verified_at || '-'}
              {selectedChunk.source_url && (
                <>
                  {' · '}
                  <a href={selectedChunk.source_url} target="_blank" rel="noreferrer" style={{ color: '#2563eb' }}>
                    {selectedChunk.source_url}
                  </a>
                </>
              )}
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
