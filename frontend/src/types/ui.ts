// ==============================================================================
// File: src/types/ui.ts
// Description: Frontend-Only UI & View-Model Types (Not Backed by OpenAPI SSOT)
// ==============================================================================

export type UserRole = 'viewer' | 'operator' | 'admin';

export type GraphNodeStatus = 'done' | 'running' | 'pending' | 'failed' | 'skipped';

export interface ChatProposedAction {
  action_id: string;
  action_type: string;
  description?: string;
  params?: Record<string, unknown>;
  status?: 'pending' | 'approved' | 'rejected' | 'expired';
}

export interface ChatToolEvent {
  type: 'tool_start' | 'tool_result';
  tool: string;
  input?: string | Record<string, unknown>;
  summary?: string;
  timestamp?: string;
}

export interface ChatMessage {
  id: string;
  role: 'user' | 'assistant' | 'system';
  text: string;
  thought?: string;
  timestamp: string;
  isStreaming?: boolean;
  tool_events?: ChatToolEvent[];
  toolEvents?: ChatToolEvent[];
  toolsUsed?: string[];
  pendingAction?: {
    action_id: string;
    action_type: string;
    description?: string;
    params?: Record<string, unknown>;
    status?: 'pending' | 'approved' | 'rejected' | 'expired';
  };
  proposed_actions?: ChatProposedAction[];
  chart_image?: string;
  file_download?: {
    url: string;
    filename: string;
  };
  attachments?: Array<{
    upload_id?: string;
    locator?: string;
    kind?: 'image' | 'document';
    name?: string;
    mime_type?: string;
    meta_label?: string | null;
    url?: string;
  }>;
  model_used?: string;
  tokens_used?: number;
}

export type ChartPresetId =
  | 'smc_institutional'
  | 'trend_momentum'
  | 'volatility_reversion'
  | 'quant_orderflow'
  | 'custom';

export interface ChartOverlaysConfig {
  ema: { enabled: boolean; periods: number[] };
  sma: { enabled: boolean; periods: number[] };
  wma: { enabled: boolean; periods: number[] };
  bollinger: { enabled: boolean; period: number; std_dev: number };
  keltner: { enabled: boolean; window: number; window_atr: number; multiplier: number };
  donchian: { enabled: boolean; window: number };
  vwap: { enabled: boolean; window: number | null };
  supertrend: { enabled: boolean; period: number; multiplier: number };
  ichimoku: { enabled: boolean; tenkan: number; kijun: number; senkou_b: number };
  pivot_points: { enabled: boolean; method: 'classic' | 'fibonacci' | 'camarilla' };
  smc_order_blocks: boolean;
  smc_fvg: boolean;
  smc_bos: boolean;
  smc_liquidity: boolean;
  volume_profile: boolean;
  timesfm_cone: boolean;
  show_positions: boolean;
  show_ai_proposals: boolean;
}

export interface ChartOscillatorsConfig {
  volume: { enabled: boolean; ma_period: number };
  rsi: { enabled: boolean; period: number; overbought: number; oversold: number };
  macd: { enabled: boolean; fast: number; slow: number; signal: number };
  stochastic: { enabled: boolean; k_period: number; d_period: number };
  adx: { enabled: boolean; period: number };
  atr: { enabled: boolean; period: number };
  cvd_volatility: { enabled: boolean; mode: 'cvd' | 'yz_vol' | 'ac1' | 'yang_zhang'; window: number };
}

export interface DraftOrderOverlay {
  entry?: number | null;
  sl?: number | null;
  tp?: number | null;
  direction?: 'BUY' | 'SELL';
  orderType?: string;
}

export interface CustomChartIndicatorEntry {
  id: string;
  slug: string;
  name?: string;
  render_mode: 'overlay' | 'oscillator' | 'probability_band';
  enabled: boolean;
}

export interface ChartWorkspaceConfig {
  preset_id: ChartPresetId;
  timeframe: string;
  vision_sync_enabled: boolean;
  scope?: 'global' | 'symbol';
  pane_count?: 1 | 2 | 3;
  pane_oscillators?: string[];
  symbol?: string;
  overlays: ChartOverlaysConfig;
  oscillators: ChartOscillatorsConfig;
  custom_indicators?: CustomChartIndicatorEntry[];
}

export interface IndicatorTimePoint {
  time: number;
  value: number;
  color?: string;
}

export interface IndicatorSummaryItem {
  id?: string;
  name?: string;
  label?: string;
  value: string | number;
  subValue?: string;
  signal?: string;
  color?: string;
}

export interface ActivePositionOverlay {
  id?: number;
  mt5_ticket?: number;
  ticket?: number;
  symbol: string;
  direction: string;
  volume: number;
  entry_price: number;
  sl?: number | null;
  tp?: number | null;
  pnl?: number | null;
}

export interface AiProposalOverlay {
  id?: number;
  symbol: string;
  decision: string;
  confidence?: number;
  entry_price?: number | null;
  sl?: number | null;
  tp?: number | null;
  stop_loss?: number | null;
  take_profit?: number | null;
  invalidation_price?: number | null;
  rationale?: string;
  generated_at?: string;
}

export interface TokenRoleItem {
  task_role: string;
  subsystem: string;
  calls: number;
  fallback_calls: number;
  avg_input: number;
  avg_output: number;
  sum_input: number;
  sum_output: number;
  sum_thinking: number;
  sum_cached: number;
  sum_total: number;
  thinking_pct: number;
  avg_latency_ms: number;
  sum_cost_usd: number;
}

export interface TokenSubsystemItem {
  subsystem: string;
  calls: number;
  sum_total: number;
  sum_cached: number;
  sum_cost_usd: number;
  pct_cost: number;
  pct_tokens: number;
}

export interface TokenSymbolItem {
  symbol: string;
  calls: number;
  sum_total: number;
  sum_thinking: number;
  sum_cost_usd: number;
}

export interface TokenRecentLog {
  id?: number;
  timestamp: string;
  task_role: string;
  task_name?: string;
  subsystem: string;
  model: string;
  model_name?: string;
  provider?: string;
  symbol?: string | null;
  input_tokens: number;
  output_tokens: number;
  thinking_tokens?: number;
  cached_tokens?: number;
  total_tokens: number;
  cost_usd: number;
  cost_estimate?: number;
  latency_ms?: number;
  execution_time_ms?: number;
  status?: string;
}

export interface TraceSpanItem {
  span_id: string;
  trace_id: string;
  parent_span_id?: string | null;
  name: string;
  kind: string;
  status: string;
  duration_ms: number;
  start_time: string;
  end_time?: string | null;
  cycle_id?: string | null;
  attributes?: Record<string, unknown>;
  error?: string | null;
  children?: TraceSpanItem[];
}

export interface TradeTrajectoryItem {
  id?: number;
  ticket?: number | null;
  cycle_id?: string | null;
  symbol: string;
  direction?: string;
  decision?: string;
  outcome?: string;
  pnl_usd?: number | null;
  pnl_pct?: number | null;
  confidence?: number | null;
  mae_points?: number | null;
  mfe_points?: number | null;
  reflection_tags?: string[];
  fundamental_brief?: unknown;
  specialist_outputs?: unknown;
  debate_verdict?: unknown;
  risk_decision?: unknown;
  execution_details?: unknown;
  timestamp?: string | null;
  created_at?: string | null;
  closed_at?: string | null;
  stages?: Array<Record<string, unknown>>;
}
