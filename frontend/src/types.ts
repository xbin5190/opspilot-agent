export interface HealthInfo {
  status: string;
  milestone: string;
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
  doc_title: string;
  section_title: string;
  content: string;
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
