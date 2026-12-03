import React, { useEffect, useState } from 'react';
import {
  BarChart3,
  Bot,
  MessageSquare,
  OctagonAlert,
  Settings,
  ShieldCheck,
  TrendingUp,
} from 'lucide-react';
import { ApprovalsTab } from './components/ApprovalsTab';
import { ChatTab } from './components/ChatTab';
import { EvalTab } from './components/EvalTab';
import { MerchantConfigTab } from './components/MerchantConfigTab';
import { RoiTab } from './components/RoiTab';
import type { HealthInfo, MerchantConfigPublic, PlatformCode, RunMode } from './types';

type TabKey = 'chat' | 'roi' | 'settings' | 'approvals' | 'eval';

export const App: React.FC = () => {
  const [tab, setTab] = useState<TabKey>('chat');
  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [merchantCfg, setMerchantCfg] = useState<MerchantConfigPublic | null>(null);
  const [switching, setSwitching] = useState(false);

  const loadHealth = () => {
    fetch('/health')
      .then((r) => r.json())
      .then(setHealth)
      .catch(() => {});
  };

  const loadMerchantConfig = () => {
    fetch('/api/merchant/config')
      .then((r) => r.json())
      .then(setMerchantCfg)
      .catch(() => {});
  };

  useEffect(() => {
    loadHealth();
    loadMerchantConfig();
  }, []);

  const quickUpdateConfig = async (patch: { active_platform?: PlatformCode; run_mode?: RunMode }) => {
    setSwitching(true);
    try {
      const resp = await fetch('/api/merchant/config', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(patch),
      });
      if (resp.ok) {
        const updated: MerchantConfigPublic = await resp.json();
        setMerchantCfg(updated);
        loadHealth();
      }
    } finally {
      setSwitching(false);
    }
  };

  const activePlatform: PlatformCode = merchantCfg?.active_platform || 'taobao';
  const runMode: RunMode = merchantCfg?.run_mode || 'auto';

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand">
          <Bot size={20} color="#60a5fa" />
          <span>OpsPilot</span>
          <span className="brand-badge">v2 商家治理台</span>
        </div>

        <nav className="tabs">
          <button
            type="button"
            className={`tab-btn ${tab === 'chat' ? 'active' : ''}`}
            onClick={() => setTab('chat')}
          >
            <MessageSquare size={15} />
            工单对话
          </button>
          <button
            type="button"
            className={`tab-btn ${tab === 'roi' ? 'active' : ''}`}
            onClick={() => setTab('roi')}
          >
            <TrendingUp size={15} />
            ROI 拦截战报
          </button>
          <button
            type="button"
            className={`tab-btn ${tab === 'settings' ? 'active' : ''}`}
            onClick={() => setTab('settings')}
          >
            <Settings size={15} />
            配置与知识库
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
            AI 评测
          </button>
        </nav>

        <div className="topbar-controls">
          <select
            className="topbar-select"
            disabled={switching}
            value={activePlatform}
            onChange={(e) => quickUpdateConfig({ active_platform: e.target.value as PlatformCode })}
            title="切换当前电商平台（检索、订单与违禁词实时强隔离）"
          >
            <option value="taobao">淘宝 / 天猫</option>
            <option value="pdd">拼多多</option>
            <option value="douyin">抖音电商</option>
          </select>

          <div className="mode-group" title="三档运行模式实时热切换（免重启）">
            <button
              type="button"
              disabled={switching}
              className={`mode-btn ${runMode === 'auto' ? 'active-auto' : ''}`}
              onClick={() => quickUpdateConfig({ run_mode: 'auto' })}
            >
              全自动
            </button>
            <button
              type="button"
              disabled={switching}
              className={`mode-btn ${runMode === 'copilot' ? 'active-copilot' : ''}`}
              onClick={() => quickUpdateConfig({ run_mode: 'copilot' })}
            >
              副驾驶
            </button>
            <button
              type="button"
              disabled={switching}
              className={`mode-btn stop-btn ${runMode === 'emergency_stop' ? 'active-stop' : ''}`}
              onClick={() => quickUpdateConfig({ run_mode: 'emergency_stop' })}
            >
              一键急停
            </button>
          </div>

          {health && (
            <span className="pill" title="数据库后端 / 活跃切片数">
              <span className="dot-ok" />
              {health.database_backend || 'db'} · {health.kb_chunks}片
            </span>
          )}
        </div>
      </header>

      {runMode === 'emergency_stop' && (
        <div className="emergency-strip">
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <OctagonAlert size={16} />
            当前处于【一键紧急急停】状态：所有买家消息 0 AI 自动回复、全部直转人工客服接待。
          </div>
          <button
            type="button"
            className="btn btn-outline btn-sm"
            onClick={() => quickUpdateConfig({ run_mode: 'auto' })}
          >
            解除急停（恢复全自动）
          </button>
        </div>
      )}

      <main className="main-wrap">
        {tab === 'chat' && (
          <ChatTab
            activePlatform={activePlatform}
            runMode={runMode}
            onGoApprovals={() => setTab('approvals')}
            onRefreshHealth={loadHealth}
          />
        )}
        {tab === 'roi' && (
          <RoiTab
            onGoConfig={() => setTab('settings')}
            onGoApprovals={() => setTab('approvals')}
          />
        )}
        {tab === 'settings' && (
          <MerchantConfigTab
            config={merchantCfg}
            onConfigUpdated={setMerchantCfg}
            onRefreshHealth={loadHealth}
          />
        )}
        {tab === 'approvals' && <ApprovalsTab />}
        {tab === 'eval' && <EvalTab />}
      </main>
    </div>
  );
};

export default App;
