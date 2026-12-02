import React, { useEffect, useState } from 'react';
import { BarChart3, Bot, MessageSquare, ShieldCheck } from 'lucide-react';
import { ApprovalsTab } from './components/ApprovalsTab';
import { ChatTab } from './components/ChatTab';
import { EvalTab } from './components/EvalTab';
import type { HealthInfo } from './types';

type TabKey = 'chat' | 'approvals' | 'eval';

export const App: React.FC = () => {
  const [tab, setTab] = useState<TabKey>('chat');
  const [health, setHealth] = useState<HealthInfo | null>(null);

  const loadHealth = () => {
    fetch('/health')
      .then((r) => r.json())
      .then(setHealth)
      .catch(() => {});
  };

  useEffect(() => {
    loadHealth();
  }, []);

  const budgetPct = health
    ? Math.min(100, Math.round((health.today_tokens_used / Math.max(1, health.daily_token_budget)) * 100))
    : 0;

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand">
          <Bot size={20} color="#60a5fa" />
          <span>OpsPilot</span>
          <span className="brand-badge">Agent Harness Console</span>
        </div>

        <nav className="tabs">
          <button
            type="button"
            className={`tab-btn ${tab === 'chat' ? 'active' : ''}`}
            onClick={() => setTab('chat')}
          >
            <MessageSquare size={15} />
            工单对话与轨迹
          </button>
          <button
            type="button"
            className={`tab-btn ${tab === 'approvals' ? 'active' : ''}`}
            onClick={() => setTab('approvals')}
          >
            <ShieldCheck size={15} />
            高风险审批台
          </button>
          <button
            type="button"
            className={`tab-btn ${tab === 'eval' ? 'active' : ''}`}
            onClick={() => setTab('eval')}
          >
            <BarChart3 size={15} />
            AI 评测看板 (30)
          </button>
        </nav>

        <div className="status-pills">
          {health ? (
            <>
              <span className="pill">
                <span className="dot-ok" />
                {health.fast_llm_model}
              </span>
              <span className="pill" title="今日累计 Token / 日预算上限">
                日预算 {health.today_tokens_used.toLocaleString()} / {health.daily_token_budget.toLocaleString()} ({budgetPct}%)
              </span>
            </>
          ) : (
            <span className="pill">连接中...</span>
          )}
        </div>
      </header>

      <main className="main-wrap">
        {tab === 'chat' && (
          <ChatTab onGoApprovals={() => setTab('approvals')} onRefreshHealth={loadHealth} />
        )}
        {tab === 'approvals' && <ApprovalsTab />}
        {tab === 'eval' && <EvalTab />}
      </main>
    </div>
  );
};

export default App;
