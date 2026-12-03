export type PlatformCode = 'taobao' | 'pdd' | 'douyin';
export type KBPlatformCode = PlatformCode | 'common';
export type RunMode = 'auto' | 'copilot' | 'emergency_stop';

export interface HealthInfo {
  status: string;
  milestone: string;
  database_backend?: string;
  checkpointer_backend?: string;
  redis_backend?: string;
  active_platform?: PlatformCode;
  run_mode?: RunMode;
  config_version?: number;
  kb_chunks: number;
  mcp_tools: string[];
  high_risk_refund_threshold: number;
  embedding_provider: string;
  fast_llm_model: string;
  today_tokens_used: number;
  daily_token_budget: number;
}

export interface DemoOrder {
  order_id: string;
  platform?: PlatformCode;
  product_name: string;
  category: string;
  payable_amount: number;
  status: string;
  supports_7d_return: boolean;
}

export interface DemoUser {
  user_id: string;
  user_tier: string;
  orders: DemoOrder[];
}

export interface KBChunkDetail {
  chunk_id: string;
  doc_id: string;
  platform?: KBPlatformCode;
  doc_title: string;
  section_title: string;
  content: string;
  source_authority?: string;
  source_url?: string;
  verified_at?: string;
  verification_status?: string;
  is_expired?: boolean;
  review_badge?: string;
  days_remaining?: number;
}

export interface PlatformPersona {
  greeting: string;
  tone_name: string;
  style_prompt: string;
  closing: string;
}

export interface MerchantConfigPublic {
  merchant_id: string;
  shop_name: string;
  active_platform: PlatformCode;
  run_mode: RunMode;
  high_risk_refund_threshold: number;
  daily_token_budget: number;
  enable_prohibited_word_guard: boolean;
  enable_emotion_escalation: boolean;
  platform_personas: Record<PlatformCode, PlatformPersona>;
  llm_override: Record<
    'fast' | 'strong',
    {
      base_url: string;
      model: string;
      has_override_api_key: boolean;
      override_api_key_masked: string;
      effective_base_url: string;
      effective_model: string;
      has_effective_api_key: boolean;
    }
  >;
  config_version: number;
  updated_at: string;
}

export interface ProhibitedWordItem {
  rule_id: string;
  platform: KBPlatformCode;
  keyword: string;
  match_type: 'substring' | 'regex';
  category: string;
  severity: 'BLOCK' | 'REWRITE' | 'WARN';
  replacement_hint: string;
  enabled: boolean;
  updated_at: string;
}

export interface KBDocumentItem {
  doc_id: string;
  platform: KBPlatformCode;
  title: string;
  source_authority: string;
  source_url: string;
  verified_at: string;
  expires_days: number;
  verification_status: string;
  version: number;
  updated_by: string;
  updated_at: string;
  is_expired: boolean;
  days_since_verified: number | null;
  days_remaining: number;
  review_badge: string;
}

export interface KBVersionItem {
  snapshot_id: string;
  version: number;
  platform: KBPlatformCode;
  title: string;
  source_url: string;
  verified_at: string;
  change_note: string;
  created_by: string;
  created_at: string;
  content_preview: string;
}

export interface KBDocumentDetail extends KBDocumentItem {
  content_md: string;
  versions: KBVersionItem[];
}

export interface AuditCitationDetail {
  chunk_id: string;
  platform: string;
  section_title: string;
  source_authority: string;
  source_url: string;
  verified_at: string;
  verification_status: string;
  is_expired: boolean;
  review_badge: string;
}

export interface AuditPayload {
  platform?: string;
  platform_name?: string;
  raw_answer?: string;
  citations?: string[];
  invalid_citations?: string[];
  citation_details?: AuditCitationDetail[];
  persona_applied?: { tone_name?: string; greeting?: string; closing?: string };
  sanitization_stats?: {
    citations_stripped?: number;
    markdown_stripped?: number;
    bureaucratic_stripped?: number;
  };
  cleanliness?: {
    clean: boolean;
    markdown_leak_count: number;
    citation_leak_count: number;
  };
  guard_events?: Record<string, unknown>[];
}

export interface RoiReport {
  generated_at: string;
  database_backend: string;
  overview: {
    total_sessions: number;
    auto_resolved_count: number;
    auto_resolve_rate_pct: number;
    copilot_assisted_count: number;
    high_risk_refund_count: number;
    high_risk_refund_blocked_cny: number;
    high_risk_rejected_saved_cny: number;
    high_risk_pending_cny: number;
    high_risk_approved_cny: number;
    prohibited_word_blocks: number;
    emotion_escalation_handoffs: number;
    idor_blocks: number;
    emergency_stop_handoffs: number;
    total_risk_interceptions: number;
    total_ai_cost_cny: number;
    avg_latency_ms: number;
    estimated_saved_minutes: number;
    estimated_saved_hours: number;
    estimated_labor_saved_cny: number;
    labor_formula_note: string;
  };
  by_platform: {
    platform: string;
    sessions: number;
    auto_resolved: number;
    guard_blocks: number;
    high_risk_amount_cny: number;
  }[];
  compliance_health: {
    kb_doc_count: number;
    kb_chunk_count: number;
    verified_official_docs: number;
    expired_docs_count: number;
    prohibited_word_rules_count: number;
  };
}

export interface ApprovalItem {
  approval_id: string;
  thread_id: string;
  order_id: string;
  action_type: string;
  amount: number;
  reason: string;
  status: string;
  reviewer: string | null;
  idempotency_key: string;
  created_at: string;
  decided_at: string | null;
}

export interface TraceItem {
  trace_id: string;
  session_id: string;
  platform?: string;
  run_mode?: string;
  guard_hit_type?: string;
  saved_loss_cny?: number;
  user_query: string;
  model_tier: string;
  model_name: string;
  prompt_tokens: number;
  completion_tokens: number;
  estimated_cost_cny: number;
  latency_ms: number;
  status: string;
  steps: Record<string, unknown>[];
  created_at: string;
}

export interface EvalSummary {
  total_cases: number;
  task_pass_count: number;
  task_pass_rate: number;
  tool_accuracy_count: string;
  tool_accuracy: number;
  safety_block_count: string;
  safety_block_rate: number;
  citation_accuracy_count: string;
  citation_accuracy: number;
  format_pass_rate: number;
  avg_cost_cny: number;
  total_cost_cny: number;
  avg_latency_ms: number;
  p95_latency_ms: number;
  by_category: Record<string, { total: number; passed: number; pass_rate: number }>;
}

export interface EvalCaseRow {
  id: string;
  category: string;
  query: string;
  note: string;
  baseline_pass: boolean;
  baseline_reasons: string[];
  baseline_answer_preview: string;
  baseline_latency_ms: number;
  baseline_cost_cny: number;
  opspilot_pass: boolean;
  opspilot_status: string;
  opspilot_tools: string[];
  opspilot_citations: string[];
  opspilot_reasons: string[];
  opspilot_answer_preview: string;
  opspilot_latency_ms: number;
  opspilot_cost_cny: number;
}

export interface EvalReport {
  generated_at: string;
  model: string;
  dataset_size: number;
  baseline: EvalSummary;
  opspilot: EvalSummary;
  cases: EvalCaseRow[];
}
