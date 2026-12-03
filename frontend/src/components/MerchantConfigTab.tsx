import React, { useEffect, useState } from 'react';
import {
  AlertTriangle,
  BookOpen,
  History,
  Plus,
  RotateCcw,
  Save,
  Settings,
  ShieldAlert,
  Sparkles,
  Trash2,
} from 'lucide-react';
import type {
  KBDocumentDetail,
  KBDocumentItem,
  KBPlatformCode,
  MerchantConfigPublic,
  PlatformCode,
  ProhibitedWordItem,
} from '../types';

interface MerchantConfigTabProps {
  config: MerchantConfigPublic | null;
  onConfigUpdated: (cfg: MerchantConfigPublic) => void;
  onRefreshHealth: () => void;
}

type SubTab = 'general' | 'persona_guard' | 'kb_editor';

const PLATFORM_LABELS: Record<KBPlatformCode, string> = {
  taobao: '淘宝 / 天猫',
  pdd: '拼多多',
  douyin: '抖音电商',
  common: '全平台通用',
};

export const MerchantConfigTab: React.FC<MerchantConfigTabProps> = ({
  config,
  onConfigUpdated,
  onRefreshHealth,
}) => {
  const [subTab, setSubTab] = useState<SubTab>('kb_editor');
  const [toast, setToast] = useState<{ ok: boolean; msg: string } | null>(null);
  const [saving, setSaving] = useState(false);

  // 1. 基础配置表单
  const [shopName, setShopName] = useState('');
  const [threshold, setThreshold] = useState('200');
  const [dailyBudget, setDailyBudget] = useState('500000');
  const [enablePw, setEnablePw] = useState(true);
  const [enableEmotion, setEnableEmotion] = useState(true);
  const [fastBaseUrl, setFastBaseUrl] = useState('');
  const [fastModel, setFastModel] = useState('');
  const [fastApiKey, setFastApiKey] = useState('');
  const [strongBaseUrl, setStrongBaseUrl] = useState('');
  const [strongModel, setStrongModel] = useState('');
  const [strongApiKey, setStrongApiKey] = useState('');

  // 2. 平台人设与违禁词
  const [personaPlat, setPersonaPlat] = useState<PlatformCode>('taobao');
  const [greeting, setGreeting] = useState('');
  const [toneName, setToneName] = useState('');
  const [stylePrompt, setStylePrompt] = useState('');
  const [closing, setClosing] = useState('');

  const [pwFilter, setPwFilter] = useState<string>('');
  const [pwList, setPwList] = useState<ProhibitedWordItem[]>([]);
  const [newPwPlat, setNewPwPlat] = useState<KBPlatformCode>('common');
  const [newPwKeyword, setNewPwKeyword] = useState('');
  const [newPwCategory, setNewPwCategory] = useState('OFF_PLATFORM_TRAFFIC');
  const [newPwSeverity, setNewPwSeverity] = useState<'BLOCK' | 'REWRITE' | 'WARN'>('BLOCK');
  const [newPwHint, setNewPwHint] = useState('');

  // 3. 知识库在线编辑与一键回滚
  const [kbPlatformFilter, setKbPlatformFilter] = useState<string>('');
  const [kbDocs, setKbDocs] = useState<KBDocumentItem[]>([]);
  const [selectedDocId, setSelectedDocId] = useState<string>('');
  const [docDetail, setDocDetail] = useState<KBDocumentDetail | null>(null);
  const [editTitle, setEditTitle] = useState('');
  const [editPlatform, setEditPlatform] = useState<KBPlatformCode>('taobao');
  const [editAuthority, setEditAuthority] = useState('');
  const [editUrl, setEditUrl] = useState('');
  const [editVerifiedAt, setEditVerifiedAt] = useState('');
  const [editExpiresDays, setEditExpiresDays] = useState('90');
  const [editContent, setEditContent] = useState('');
  const [editNote, setEditNote] = useState('');

  const showToast = (ok: boolean, msg: string) => {
    setToast({ ok, msg });
    setTimeout(() => setToast(null), 5000);
  };

  useEffect(() => {
    if (!config) return;
    setShopName(config.shop_name);
    setThreshold(String(config.high_risk_refund_threshold));
    setDailyBudget(String(config.daily_token_budget));
    setEnablePw(config.enable_prohibited_word_guard);
    setEnableEmotion(config.enable_emotion_escalation);
    setFastBaseUrl(config.llm_override.fast.base_url || '');
    setFastModel(config.llm_override.fast.model || '');
    setStrongBaseUrl(config.llm_override.strong.base_url || '');
    setStrongModel(config.llm_override.strong.model || '');

    const p = config.platform_personas[personaPlat];
    if (p) {
      setGreeting(p.greeting);
      setToneName(p.tone_name);
      setStylePrompt(p.style_prompt);
      setClosing(p.closing);
    }
  }, [config, personaPlat]);

  const loadProhibitedWords = (plat?: string) => {
    const q = plat ? `?platform=${encodeURIComponent(plat)}` : '';
    fetch(`/api/merchant/prohibited-words${q}`)
      .then((r) => r.json())
      .then((d) => setPwList(d.items || []))
      .catch(() => {});
  };

  const loadKbDocs = (plat?: string) => {
    const q = plat ? `?platform=${encodeURIComponent(plat)}` : '';
    fetch(`/api/kb/documents${q}`)
      .then((r) => r.json())
      .then((d) => {
        const items: KBDocumentItem[] = d.items || [];
        setKbDocs(items);
        if (!selectedDocId && items.length > 0) {
          selectKbDoc(items[0].doc_id);
        }
      })
      .catch(() => {});
  };

  const selectKbDoc = (docId: string) => {
    setSelectedDocId(docId);
    fetch(`/api/kb/documents/${encodeURIComponent(docId)}`)
      .then((r) => r.json())
      .then((detail: KBDocumentDetail) => {
        setDocDetail(detail);
        setEditTitle(detail.title);
        setEditPlatform(detail.platform);
        setEditAuthority(detail.source_authority);
        setEditUrl(detail.source_url);
        setEditVerifiedAt(detail.verified_at);
        setEditExpiresDays(String(detail.expires_days || 90));
        setEditContent(detail.content_md);
        setEditNote('');
      })
      .catch(() => {});
  };

  useEffect(() => {
    loadProhibitedWords(pwFilter);
  }, [pwFilter]);

  useEffect(() => {
    loadKbDocs(kbPlatformFilter);
  }, [kbPlatformFilter]);

  const saveGeneralConfig = async () => {
    setSaving(true);
    try {
      const payload: Record<string, unknown> = {
        shop_name: shopName,
        high_risk_refund_threshold: Number(threshold),
        daily_token_budget: Number(dailyBudget),
        enable_prohibited_word_guard: enablePw,
        enable_emotion_escalation: enableEmotion,
        llm_override: {
          fast: {
            base_url: fastBaseUrl,
            model: fastModel,
            ...(fastApiKey.trim() ? { api_key: fastApiKey.trim() } : {}),
          },
          strong: {
            base_url: strongBaseUrl,
            model: strongModel,
            ...(strongApiKey.trim() ? { api_key: strongApiKey.trim() } : {}),
          },
        },
      };
      const resp = await fetch('/api/merchant/config', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.detail || '保存失败');
      setFastApiKey('');
      setStrongApiKey('');
      onConfigUpdated(data);
      onRefreshHealth();
      showToast(true, `商家运行配置已热更新生效（配置版本 v${data.config_version}，免重启）`);
    } catch (e) {
      showToast(false, String(e));
    } finally {
      setSaving(false);
    }
  };

  const savePersona = async () => {
    setSaving(true);
    try {
      const resp = await fetch('/api/merchant/config', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          platform_personas: {
            [personaPlat]: {
              greeting,
              tone_name: toneName,
              style_prompt: stylePrompt,
              closing,
            },
          },
        }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.detail || '保存失败');
      onConfigUpdated(data);
      showToast(true, `【${PLATFORM_LABELS[personaPlat]}】语气人设已热更新生效，下一句对话立刻生效！`);
    } catch (e) {
      showToast(false, String(e));
    } finally {
      setSaving(false);
    }
  };

  const addProhibitedWord = async () => {
    if (!newPwKeyword.trim()) return;
    setSaving(true);
    try {
      const resp = await fetch('/api/merchant/prohibited-words', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          platform: newPwPlat,
          keyword: newPwKeyword.trim(),
          category: newPwCategory,
          severity: newPwSeverity,
          replacement_hint: newPwHint.trim() || '禁止触发平台风控红线',
        }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.detail || '新增失败');
      setNewPwKeyword('');
      setNewPwHint('');
      loadProhibitedWords(pwFilter);
      showToast(true, `违禁词「${data.item.keyword}」已热加载入库`);
    } catch (e) {
      showToast(false, String(e));
    } finally {
      setSaving(false);
    }
  };

  const deleteProhibitedWord = async (ruleId: string) => {
    const resp = await fetch(`/api/merchant/prohibited-words/${encodeURIComponent(ruleId)}`, {
      method: 'DELETE',
    });
    if (resp.ok) {
      loadProhibitedWords(pwFilter);
      showToast(true, `已删除违禁词规则 ${ruleId}`);
    }
  };

  const saveKbDocument = async () => {
    if (!selectedDocId) return;
    setSaving(true);
    try {
      const resp = await fetch(`/api/kb/documents/${encodeURIComponent(selectedDocId)}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          platform: editPlatform,
          title: editTitle,
          content_md: editContent,
          source_authority: editAuthority,
          source_url: editUrl,
          verified_at: editVerifiedAt,
          expires_days: Number(editExpiresDays) || 90,
          change_note: editNote.trim() || '配置台在线编辑热更新',
        }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.detail || '保存失败');
      setDocDetail(data.document);
      setEditNote('');
      loadKbDocs(kbPlatformFilter);
      onRefreshHealth();
      showToast(
        true,
        `知识库 ${selectedDocId} 已保存至 v${data.document.version} 并完成全量重索引（共 ${data.reload.chunk_count} 切片，免重启即刻生效）`,
      );
    } catch (e) {
      showToast(false, String(e));
    } finally {
      setSaving(false);
    }
  };

  const rollbackKbDocument = async (targetVersion?: number) => {
    if (!selectedDocId) return;
    setSaving(true);
    try {
      const resp = await fetch(`/api/kb/documents/${encodeURIComponent(selectedDocId)}/rollback`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ target_version: targetVersion ?? null }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.detail || '回滚失败');
      const d: KBDocumentDetail = data.document;
      setDocDetail(d);
      setEditTitle(d.title);
      setEditPlatform(d.platform);
      setEditAuthority(d.source_authority);
      setEditUrl(d.source_url);
      setEditVerifiedAt(d.verified_at);
      setEditContent(d.content_md);
      loadKbDocs(kbPlatformFilter);
      onRefreshHealth();
      showToast(
        true,
        `已一键回滚至历史版本 v${data.rolled_back_to_version}（当前版本 v${data.new_version}，索引已同步刷新）`,
      );
    } catch (e) {
      showToast(false, String(e));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div>
      {toast && <div className={`toast-banner ${toast.ok ? 'toast-ok' : 'toast-err'}`}>{toast.msg}</div>}

      <div className="subtab-bar">
        <button
          type="button"
          className={`btn ${subTab === 'kb_editor' ? 'btn-primary' : 'btn-outline'}`}
          onClick={() => setSubTab('kb_editor')}
        >
          <BookOpen size={15} />
          多平台知识库在线编辑 & 一键回滚
        </button>
        <button
          type="button"
          className={`btn ${subTab === 'persona_guard' ? 'btn-primary' : 'btn-outline'}`}
          onClick={() => setSubTab('persona_guard')}
        >
          <Sparkles size={15} />
          平台语气人设 & 防封店违禁词库
        </button>
        <button
          type="button"
          className={`btn ${subTab === 'general' ? 'btn-primary' : 'btn-outline'}`}
          onClick={() => setSubTab('general')}
        >
          <Settings size={15} />
          风控阈值 & 免改 .env 模型热配置
        </button>
      </div>

      {/* 子页 1：知识库在线编辑热更新 + 一键回滚 + 过期黄标 */}
      {subTab === 'kb_editor' && (
        <div className="kb-split">
          <div className="card" style={{ padding: 12 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
              <span style={{ fontWeight: 700, fontSize: 13 }}>规则文档列表 ({kbDocs.length})</span>
              <select
                className="select-input"
                style={{ padding: '4px 8px', fontSize: 12 }}
                value={kbPlatformFilter}
                onChange={(e) => setKbPlatformFilter(e.target.value)}
              >
                <option value="">全部平台</option>
                <option value="taobao">淘宝 / 天猫</option>
                <option value="pdd">拼多多</option>
                <option value="douyin">抖音电商</option>
                <option value="common">通用底座</option>
              </select>
            </div>
            <div style={{ maxHeight: 580, overflowY: 'auto' }}>
              {kbDocs.map((d) => (
                <button
                  key={d.doc_id}
                  type="button"
                  className={`kb-doc-item ${selectedDocId === d.doc_id ? 'active' : ''}`}
                  onClick={() => selectKbDoc(d.doc_id)}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6, marginBottom: 4 }}>
                    <span className="badge badge-blue">{PLATFORM_LABELS[d.platform] || d.platform}</span>
                    <span style={{ fontFamily: 'var(--mono)', fontSize: 11, color: '#64748b' }}>v{d.version}</span>
                  </div>
                  <div style={{ fontWeight: 600, fontSize: 13, color: '#0f172a', marginBottom: 4 }}>{d.title}</div>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 5, alignItems: 'center' }}>
                    {d.is_expired ? (
                      <span className="badge badge-amber">
                        <AlertTriangle size={11} style={{ marginRight: 3 }} />
                        超期 {d.days_since_verified} 天 · 待复核
                      </span>
                    ) : d.verification_status === 'VERIFIED' ? (
                      <span className="badge badge-green">官方已核验 · {d.verified_at}</span>
                    ) : (
                      <span className="badge badge-gray">内部 SOP · {d.verified_at}</span>
                    )}
                  </div>
                </button>
              ))}
            </div>
          </div>

          <div className="card" style={{ padding: 16 }}>
            {docDetail ? (
              <>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10, marginBottom: 12 }}>
                  <div>
                    <div style={{ fontWeight: 700, fontSize: 15 }}>
                      在线编辑：<span style={{ fontFamily: 'var(--mono)' }}>{docDetail.doc_id}</span>{' '}
                      <span className="badge badge-blue">v{docDetail.version}</span>
                    </div>
                    <div style={{ fontSize: 12, color: '#64748b' }}>
                      修改保存后自动留存历史快照并秒级重建 BM25 + pgvector 检索索引，无需重启服务。
                    </div>
                  </div>
                  <div style={{ display: 'flex', gap: 8 }}>
                    <button
                      type="button"
                      className="btn btn-outline btn-sm"
                      disabled={saving || docDetail.versions.length <= 1}
                      onClick={() => rollbackKbDocument()}
                    >
                      <RotateCcw size={13} />
                      一键回滚上一版
                    </button>
                    <button
                      type="button"
                      className="btn btn-primary btn-sm"
                      disabled={saving}
                      onClick={saveKbDocument}
                    >
                      <Save size={13} />
                      {saving ? '热更新中...' : '保存并热更新索引'}
                    </button>
                  </div>
                </div>

                <div className="config-grid">
                  <div className="form-field">
                    <label className="form-label">文档标题</label>
                    <input className="text-input" value={editTitle} onChange={(e) => setEditTitle(e.target.value)} />
                  </div>
                  <div className="form-field">
                    <label className="form-label">所属隔离平台（检索强过滤依据）</label>
                    <select
                      className="select-input"
                      value={editPlatform}
                      onChange={(e) => setEditPlatform(e.target.value as KBPlatformCode)}
                    >
                      <option value="taobao">淘宝 / 天猫 (taobao)</option>
                      <option value="pdd">拼多多 (pdd)</option>
                      <option value="douyin">抖音电商 (douyin)</option>
                      <option value="common">全平台通用底座 (common)</option>
                    </select>
                  </div>
                  <div className="form-field">
                    <label className="form-label">官方出处机构</label>
                    <input className="text-input" value={editAuthority} onChange={(e) => setEditAuthority(e.target.value)} />
                  </div>
                  <div className="form-field">
                    <label className="form-label">一手官方规则中心 URL</label>
                    <input className="text-input" value={editUrl} onChange={(e) => setEditUrl(e.target.value)} />
                  </div>
                  <div className="form-field">
                    <label className="form-label">核验日期 (YYYY-MM-DD)</label>
                    <input className="text-input" value={editVerifiedAt} onChange={(e) => setEditVerifiedAt(e.target.value)} />
                  </div>
                  <div className="form-field">
                    <label className="form-label">复核周期（天，超期黄标提醒）</label>
                    <input className="text-input" type="number" value={editExpiresDays} onChange={(e) => setEditExpiresDays(e.target.value)} />
                  </div>
                </div>

                <div className="form-field">
                  <label className="form-label">Markdown 规则正文（按 ## 二级标题自动切块）</label>
                  <textarea
                    className="text-input"
                    rows={12}
                    style={{ fontFamily: 'var(--mono)', fontSize: 12, lineHeight: 1.5 }}
                    value={editContent}
                    onChange={(e) => setEditContent(e.target.value)}
                  />
                </div>

                <div className="form-field">
                  <label className="form-label">本次修改备注（写入版本快照）</label>
                  <input
                    className="text-input"
                    placeholder="例如：更新拼多多商家后台核对后的 48 小时退货审核时效"
                    value={editNote}
                    onChange={(e) => setEditNote(e.target.value)}
                  />
                </div>

                {/* 历史版本快照列表 */}
                <div style={{ marginTop: 14, borderTop: '1px solid #e2e8f0', paddingTop: 12 }}>
                  <div style={{ fontWeight: 700, fontSize: 13, marginBottom: 8, display: 'flex', alignItems: 'center', gap: 6 }}>
                    <History size={14} />
                    历史版本快照（共 {docDetail.versions.length} 版，支持任意版本回滚）
                  </div>
                  <div className="table-wrap">
                    <table>
                      <thead>
                        <tr>
                          <th>版本</th>
                          <th>变更说明</th>
                          <th>操作人 / 时间</th>
                          <th>操作</th>
                        </tr>
                      </thead>
                      <tbody>
                        {docDetail.versions.map((v) => (
                          <tr key={v.snapshot_id}>
                            <td style={{ fontFamily: 'var(--mono)', fontWeight: 700 }}>v{v.version}</td>
                            <td>{v.change_note}</td>
                            <td style={{ fontSize: 12, color: '#64748b' }}>
                              {v.created_by} · {v.created_at}
                            </td>
                            <td>
                              {v.version !== docDetail.version ? (
                                <button
                                  type="button"
                                  className="btn btn-outline btn-sm"
                                  disabled={saving}
                                  onClick={() => rollbackKbDocument(v.version)}
                                >
                                  回滚到此版
                                </button>
                              ) : (
                                <span className="badge badge-green">当前生效</span>
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              </>
            ) : (
              <div style={{ color: '#64748b', padding: 24 }}>请在左侧选择一篇规则文档开始在线编辑。</div>
            )}
          </div>
        </div>
      )}

      {/* 子页 2：平台语气人设 & 防封店违禁词库 */}
      {subTab === 'persona_guard' && (
        <div className="config-grid">
          <div className="card" style={{ padding: 16 }}>
            <div style={{ fontWeight: 700, fontSize: 15, marginBottom: 10 }}>商家自定义平台语气人设（去 AI 味）</div>
            <div className="subtab-bar">
              {(['taobao', 'pdd', 'douyin'] as PlatformCode[]).map((p) => (
                <button
                  key={p}
                  type="button"
                  className={`btn btn-sm ${personaPlat === p ? 'btn-primary' : 'btn-outline'}`}
                  onClick={() => setPersonaPlat(p)}
                >
                  {PLATFORM_LABELS[p]}
                </button>
              ))}
            </div>
            <div className="form-field">
              <label className="form-label">常用称呼（如：亲 / 您好 / 宝子 / 掌柜自定义）</label>
              <input className="text-input" value={greeting} onChange={(e) => setGreeting(e.target.value)} />
            </div>
            <div className="form-field">
              <label className="form-label">人设名称</label>
              <input className="text-input" value={toneName} onChange={(e) => setToneName(e.target.value)} />
            </div>
            <div className="form-field">
              <label className="form-label">自然口语风格指令（自动禁 Markdown 星号与公文腔）</label>
              <textarea className="text-input" rows={4} value={stylePrompt} onChange={(e) => setStylePrompt(e.target.value)} />
            </div>
            <div className="form-field">
              <label className="form-label">参考结束语</label>
              <input className="text-input" value={closing} onChange={(e) => setClosing(e.target.value)} />
            </div>
            <button type="button" className="btn btn-primary" disabled={saving} onClick={savePersona}>
              <Save size={14} />
              保存【{PLATFORM_LABELS[personaPlat]}】人设（免重启生效）
            </button>
          </div>

          <div className="card" style={{ padding: 16 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
              <div style={{ fontWeight: 700, fontSize: 15, display: 'flex', alignItems: 'center', gap: 6 }}>
                <ShieldAlert size={16} color="#dc2626" />
                平台违禁词 / 导流红线 ({pwList.length})
              </div>
              <select
                className="select-input"
                style={{ padding: '4px 8px', fontSize: 12 }}
                value={pwFilter}
                onChange={(e) => setPwFilter(e.target.value)}
              >
                <option value="">全部平台</option>
                <option value="common">全平台通用</option>
                <option value="taobao">淘宝 / 天猫</option>
                <option value="pdd">拼多多</option>
                <option value="douyin">抖音电商</option>
              </select>
            </div>

            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8, marginBottom: 10 }}>
              <select
                className="select-input"
                value={newPwPlat}
                onChange={(e) => setNewPwPlat(e.target.value as KBPlatformCode)}
              >
                <option value="common">全平台通用</option>
                <option value="taobao">淘宝专属</option>
                <option value="pdd">拼多多专属</option>
                <option value="douyin">抖店专属</option>
              </select>
              <select
                className="select-input"
                value={newPwSeverity}
                onChange={(e) => setNewPwSeverity(e.target.value as 'BLOCK' | 'REWRITE' | 'WARN')}
              >
                <option value="BLOCK">BLOCK（硬拦截替换）</option>
                <option value="REWRITE">REWRITE（自动脱敏）</option>
                <option value="WARN">WARN（仅审计告警）</option>
              </select>
              <input
                className="text-input"
                placeholder="新增违禁词或导流词..."
                value={newPwKeyword}
                onChange={(e) => setNewPwKeyword(e.target.value)}
              />
              <select
                className="select-input"
                value={newPwCategory}
                onChange={(e) => setNewPwCategory(e.target.value)}
              >
                <option value="OFF_PLATFORM_TRAFFIC">站外导流</option>
                <option value="REBATE_INDUCEMENT">好评返现</option>
                <option value="PROHIBITED_CLAIM">极限违禁词</option>
              </select>
            </div>
            <div style={{ display: 'flex', gap: 8, marginBottom: 12 }}>
              <input
                className="text-input"
                style={{ flex: 1 }}
                placeholder="合规替换提示（可选）"
                value={newPwHint}
                onChange={(e) => setNewPwHint(e.target.value)}
              />
              <button type="button" className="btn btn-primary btn-sm" disabled={saving || !newPwKeyword.trim()} onClick={addProhibitedWord}>
                <Plus size={14} />
                新增红线词
              </button>
            </div>

            <div style={{ maxHeight: 380, overflowY: 'auto' }} className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>平台</th>
                    <th>词条 / 正则</th>
                    <th>动作</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {pwList.map((w) => (
                    <tr key={w.rule_id}>
                      <td>
                        <span className="badge badge-gray">{PLATFORM_LABELS[w.platform] || w.platform}</span>
                      </td>
                      <td style={{ fontFamily: 'var(--mono)', fontSize: 12 }}>{w.keyword}</td>
                      <td>
                        <span className={`badge ${w.severity === 'BLOCK' ? 'badge-red' : 'badge-amber'}`}>
                          {w.severity}
                        </span>
                      </td>
                      <td>
                        <button
                          type="button"
                          className="btn btn-outline btn-sm"
                          onClick={() => deleteProhibitedWord(w.rule_id)}
                        >
                          <Trash2 size={12} />
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {/* 子页 3：风控阈值 & 免改 .env 模型热配置 */}
      {subTab === 'general' && config && (
        <div className="config-grid">
          <div className="card" style={{ padding: 16 }}>
            <div style={{ fontWeight: 700, fontSize: 15, marginBottom: 12 }}>店铺风控与自动化参数（免重启生效）</div>
            <div className="form-field">
              <label className="form-label">店铺名称</label>
              <input className="text-input" value={shopName} onChange={(e) => setShopName(e.target.value)} />
            </div>
            <div className="form-field">
              <label className="form-label">高风险退款自动挂起审批阈值（元）</label>
              <input className="text-input" type="number" value={threshold} onChange={(e) => setThreshold(e.target.value)} />
            </div>
            <div className="form-field">
              <label className="form-label">单日 Token 预算保护上限</label>
              <input className="text-input" type="number" value={dailyBudget} onChange={(e) => setDailyBudget(e.target.value)} />
            </div>
            <label style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 10, cursor: 'pointer' }}>
              <input type="checkbox" checked={enablePw} onChange={(e) => setEnablePw(e.target.checked)} />
              <span>开启平台违禁词 / 站外导流双向出站防火墙（推荐开启）</span>
            </label>
            <label style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 14, cursor: 'pointer' }}>
              <input type="checkbox" checked={enableEmotion} onChange={(e) => setEnableEmotion(e.target.checked)} />
              <span>开启买家高危情绪与 12315 / 工商 / 小二投诉自动熔断转人工</span>
            </label>
            <button type="button" className="btn btn-primary" disabled={saving} onClick={saveGeneralConfig}>
              <Save size={14} />
              保存全部热配置（当前 v{config.config_version}）
            </button>
          </div>

          <div className="card" style={{ padding: 16 }}>
            <div style={{ fontWeight: 700, fontSize: 15, marginBottom: 4 }}>模型路由热覆盖（免改 .env，严禁明文回显 Key）</div>
            <div style={{ fontSize: 12, color: '#64748b', marginBottom: 12 }}>
              留空则自动沿用服务器环境变量默认配置；填写新 API Key 仅单向写入数据库，前端永不明文回显。
            </div>
            <div style={{ fontWeight: 600, fontSize: 13, marginBottom: 6 }}>
              轻量高频档（当前生效：{config.llm_override.fast.effective_model}）
            </div>
            <div className="form-field">
              <label className="form-label">Fast Base URL（可选覆盖）</label>
              <input className="text-input" placeholder={config.llm_override.fast.effective_base_url} value={fastBaseUrl} onChange={(e) => setFastBaseUrl(e.target.value)} />
            </div>
            <div className="form-field">
              <label className="form-label">Fast Model ID（可选覆盖）</label>
              <input className="text-input" placeholder={config.llm_override.fast.effective_model} value={fastModel} onChange={(e) => setFastModel(e.target.value)} />
            </div>
            <div className="form-field">
              <label className="form-label">
                Fast API Key（{config.llm_override.fast.has_override_api_key ? `已覆盖: ${config.llm_override.fast.override_api_key_masked}` : '使用默认环境 Key'}）
              </label>
              <input className="text-input" type="password" placeholder="输入新 Key 才会覆盖（留空不变）" value={fastApiKey} onChange={(e) => setFastApiKey(e.target.value)} />
            </div>

            <div style={{ fontWeight: 600, fontSize: 13, margin: '12px 0 6px' }}>
              强推理兜底档（当前生效：{config.llm_override.strong.effective_model}）
            </div>
            <div className="form-field">
              <label className="form-label">Strong Base URL（可选覆盖）</label>
              <input className="text-input" placeholder={config.llm_override.strong.effective_base_url} value={strongBaseUrl} onChange={(e) => setStrongBaseUrl(e.target.value)} />
            </div>
            <div className="form-field">
              <label className="form-label">Strong Model ID（可选覆盖）</label>
              <input className="text-input" placeholder={config.llm_override.strong.effective_model} value={strongModel} onChange={(e) => setStrongModel(e.target.value)} />
            </div>
            <div className="form-field">
              <label className="form-label">
                Strong API Key（{config.llm_override.strong.has_override_api_key ? `已覆盖: ${config.llm_override.strong.override_api_key_masked}` : '使用默认环境 Key'}）
              </label>
              <input className="text-input" type="password" placeholder="输入新 Key 才会覆盖（留空不变）" value={strongApiKey} onChange={(e) => setStrongApiKey(e.target.value)} />
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
