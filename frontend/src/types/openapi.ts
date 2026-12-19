/*
 * =============================================================================
 * AUTO-GENERATED FILE — DO NOT EDIT MANUALLY
 * Generated from FastAPI OpenAPI schema via scripts/generate_openapi_types.py
 * Strictly typed (ADR-005 SSOT — zero `any` types).
 * =============================================================================
 */

export interface ActionStatusResponse {
  details?: Record<string, unknown> | null;
  message?: string;
  status: string;
}

export interface ActivityLogItem {
  actor: string;
  category: string;
  description: string;
  id: number;
  related_id?: number | null;
  timestamp?: string | null;
}

export interface AgentDirectiveCreateRequest {
  eval_mode?: "async" | "caller_handles";
  group_id: string;
  objective: string;
  priority?: number;
  target_role?: string | null;
}

export interface AgentDirectiveItem {
  created_at?: string | null;
  directive_id: string;
  error_text?: string | null;
  eval_mode?: string;
  group_id: string;
  hop_count?: number;
  issuer_role: string;
  objective: string;
  parent_directive_id?: string | null;
  priority?: number;
  result_summary?: string | null;
  revision_count?: number;
  status?: string;
  target_role: string;
  updated_at?: string | null;
}

export interface AgentDirectiveListResponse {
  count?: number;
  directives?: AgentDirectiveItem[];
  status?: string;
}

export interface AgentDirectiveResponse {
  created?: boolean;
  directive: AgentDirectiveItem;
  status?: string;
}

export interface AgentFeedbackItem {
  created_at?: string | null;
  directive_id?: string | null;
  eval_source?: string;
  feedback_id: string;
  feedback_summary: string;
  group_id: string;
  memory_key?: string | null;
  report_id?: number | null;
  target_role: string;
  verdict: string;
}

export interface AgentFeedbackListResponse {
  count?: number;
  feedback?: AgentFeedbackItem[];
  status?: string;
}

export interface AgentGroupChatRequest {
  content: string;
  sender_role?: string;
  target_role?: string | null;
}

export interface AgentGroupChatResponse {
  agent_message: AgentGroupMessageItem;
  group_id: string;
  model_used?: string | null;
  status?: string;
  target_role: string;
  user_message: AgentGroupMessageItem;
}

export interface AgentGroupItem {
  active_directives_count?: number;
  description: string;
  group_id: string;
  interrupt_info?: Record<string, unknown> | null;
  interrupted?: boolean;
  is_orchestration?: boolean;
  label: string;
  latest_report_at?: string | null;
  latest_report_title?: string | null;
  lead: AgentRoleMetaItem;
  open_incidents_count?: number;
  report_count?: number;
  running?: boolean;
  subagents?: AgentRoleMetaItem[];
}

export interface AgentGroupMessageItem {
  content: string;
  created_at?: string | null;
  cycle_id?: string | null;
  group_id: string;
  id: number;
  message_type?: string;
  metadata_json?: string | null;
  sender_role: string;
  sender_type?: string;
  target_role?: string | null;
}

export interface AgentGroupMessagesResponse {
  count?: number;
  group_id: string;
  messages?: AgentGroupMessageItem[];
}

export interface AgentHierarchyResponse {
  critical_execution_locked?: boolean;
  critical_reason?: string | null;
  groups?: AgentGroupItem[];
  status?: string;
}

export interface AgentInterruptClearResponse {
  cleared_by: string;
  group_id: string;
  message: AgentGroupMessageItem;
  status?: string;
  was_interrupted?: boolean;
}

export interface AgentInterruptRequest {
  reason?: string;
}

export interface AgentInterruptResponse {
  group_id: string;
  message: AgentGroupMessageItem;
  reason: string;
  requested_at: string;
  requested_by: string;
  status?: string;
}

export interface AgentMemoriesResponse {
  agent_id: string;
  count?: number;
  memories?: AgentMemoryItem[];
}

export interface AgentMemoryItem {
  agent_id: string;
  category?: string;
  confidence?: number;
  created_at?: string | null;
  id: number;
  is_active?: boolean;
  key: string;
  source?: string;
  updated_at?: string | null;
  value: string;
}

export interface AgentMemoryMutationResponse {
  agent_id: string;
  memory?: AgentMemoryItem | null;
  memory_id?: number | null;
  message?: string;
  status?: string;
}

export interface AgentMemoryUpdateRequest {
  category?: string | null;
  confidence?: number | null;
  is_active?: boolean | null;
  key?: string | null;
  value?: string | null;
}

export interface AgentMemoryUpsertRequest {
  category?: string;
  confidence?: number;
  is_active?: boolean;
  key: string;
  source?: string;
  value: string;
}

export interface AgentRoleMetaItem {
  chat_allowed?: boolean;
  effective_config_role: string;
  fallback_1?: string | null;
  fallbacks?: string[];
  is_fast_reflex?: boolean;
  max_tokens?: number | null;
  primary_model?: string | null;
  provider?: string | null;
  role: string;
  temperature?: number | null;
  thinking?: unknown | null;
}

export interface AgentTaskReportItem {
  agent_role: string;
  created_at?: string | null;
  cycle_id?: string | null;
  duration_ms?: number | null;
  group_id: string;
  id: number;
  payload_json?: string | null;
  status?: string;
  summary: string;
  symbol?: string | null;
  title: string;
}

export interface AgentTaskReportsResponse {
  count?: number;
  group_id: string;
  reports?: AgentTaskReportItem[];
}

export interface AggregatedSentimentResponse {
  currencies?: Record<string, Record<string, number>>;
  period_hours?: number;
  timestamp: string;
  total_articles?: number;
}

export interface AnalysisItem {
  confidence?: number | null;
  decision: string;
  generated_at?: string | null;
  id: number;
  invalidation?: string;
  rationale?: string;
  reevaluation_trigger?: string | null;
  stop_loss?: number | null;
  symbol: string;
  take_profit?: number | null;
}

export interface AnalysisQualityRealtimeResponse {
  alert?: boolean;
  avg_confluence_score?: number | null;
  avg_priced_in_score?: number | null;
  closed_trades_7d?: number;
  compliance_rate_pct?: number;
  confluence_score_distribution?: Record<string, number>;
  missing_confluence_score_pct?: number;
  missing_priced_in_score_pct?: number;
  period?: string;
  total_actionable_analyses?: number;
  win_rate_pct?: number | null;
}

export interface AntigravityProfileStatusItem {
  active_sessions?: number;
  auth_halted?: boolean;
  auth_method?: string;
  authenticated?: boolean;
  cooldown_remaining?: number;
  enabled?: boolean;
  healthy?: boolean;
  max_concurrent?: number;
  message?: string;
  profile_id: string;
  storage_mode?: string;
  tier?: string | null;
}

export interface AntigravityProfilesResponse {
  bridge_healthy?: boolean;
  bridge_running?: boolean;
  bridge_version?: string | null;
  default_profile?: string;
  profiles?: AntigravityProfileStatusItem[];
  timestamp?: string;
}

/** Request to preview (`dry_run=True`) or apply an incoming node sync bundle. */
export interface ApplyConfigSyncRequest {
  bundle: ConfigSyncBundleResponse;
  dry_run?: boolean;
}

/** Verification report of accepted vs strictly rejected sync keys. */
export interface ApplyConfigSyncResponse {
  applied?: boolean;
  backup_path?: string | null;
  changed_keys?: string[];
  dry_run?: boolean;
  rejected_keys?: string[];
}

export interface AuthStatusResponse {
  auth_mode?: "api_key" | "device_token" | "local_session" | "none";
  auth_required?: boolean;
  authenticated?: boolean;
  is_localhost?: boolean;
}

export interface AutonomousIncidentItem {
  actions_taken_json?: string | null;
  component: string;
  fingerprint: string;
  first_seen_at?: string | null;
  incident_id: string;
  last_seen_at?: string | null;
  occurrences?: number;
  resolution_notes?: string | null;
  resolved_at?: string | null;
  severity?: string;
  status?: string;
  summary: string;
  tier?: number;
}

export interface AutonomousIncidentListResponse {
  count?: number;
  incidents?: AutonomousIncidentItem[];
  status?: string;
}

export interface BacktestRunDetailsResponse {
  limit?: number | null;
  offset?: number;
  run: BacktestRunItem;
  total_trades?: number;
  trades?: BacktestTradeItem[];
  trades_count?: number;
}

export interface BacktestRunItem {
  created_at?: string | null;
  custom_strategy_id?: string | null;
  custom_strategy_name?: string | null;
  end_date?: string | null;
  final_equity?: number | null;
  id: number;
  initial_equity: number;
  max_drawdown_pct?: number | null;
  mode: string;
  profit_factor?: number | null;
  sharpe_ratio?: number | null;
  start_date?: string | null;
  step_hours?: number | null;
  symbol?: string | null;
  timeframe?: string | null;
  total_trades?: number | null;
  win_rate?: number | null;
  win_rate_pct?: number | null;
}

export interface BacktestRunRequest {
  custom_strategy_id?: string | null;
  days?: number;
  decision_mode?: string | null;
  initial_equity?: number;
  mode?: string;
  step_hours?: number;
  strategy_profile?: string | null;
  symbol?: string | null;
  timeframe?: string | null;
}

export interface BacktestRunsResponse {
  runs?: BacktestRunItem[];
  total?: number;
}

export interface BacktestTradeItem {
  confidence?: number | null;
  decision_source?: string | null;
  direction: string;
  entry_price: number;
  entry_time?: string | null;
  executed_lots?: number | null;
  exit_price?: number | null;
  exit_reason?: string | null;
  exit_time?: string | null;
  id: number;
  pnl_pct?: number | null;
  pnl_pips?: number | null;
  rationale?: string | null;
  source_strategy_id?: string | null;
  symbol: string;
}

export interface BacktestTriggerResponse {
  message: string;
  status?: string;
}

export interface BatchCloseRequest {
  filter_type?: string;
  reason?: string;
  symbol?: string | null;
  tickets?: number[];
}

export interface BenchmarkApplyWinnerRequest {
  model_id: string;
  reason?: string | null;
  task_role: string;
}

export interface BenchmarkCompareResponse {
  comparisons?: BenchmarkComparisonItem[];
  task_id: string;
  total_evaluations?: number;
}

export interface BenchmarkComparisonItem {
  cached_tokens?: number;
  category?: string | null;
  cost_usd?: number;
  cost_usd_no_cache?: number;
  cost_usd_with_cache?: number;
  created_at?: string | null;
  deterministic_score?: number | null;
  error?: string | null;
  id: number;
  input_tokens?: number;
  judge_overall?: number | null;
  latency_s?: number;
  model_name: string;
  output_tokens?: number;
  provider?: string | null;
  provider_route?: string;
  run_id?: number | null;
  schema_valid?: boolean | null;
  score?: number | null;
  task_id: string;
  thinking_tokens?: number;
}

export interface BenchmarkLeaderboardItem {
  avg_cost_usd?: number;
  avg_latency_s?: number;
  avg_score?: number;
  composite_rank?: number;
  errors?: number;
  model_name: string;
  pass_rate_pct?: number;
  total_tasks?: number;
  total_tokens?: number;
}

export interface BenchmarkLeaderboardResponse {
  leaderboard?: BenchmarkLeaderboardItem[];
  run_id?: number | null;
}

export interface BenchmarkModelsResponse {
  candidates?: string[];
  defaults?: Record<string, unknown>;
  router_matrix?: Record<string, unknown>;
  tiers?: Record<string, unknown>;
}

export interface BenchmarkQuadrantResponse {
  points?: Record<string, unknown>[];
  quadrant?: Record<string, unknown>[];
  run_id: number;
}

export interface BenchmarkRunDetailResponse {
  report_markdown?: string;
  results?: Record<string, unknown>[];
  run?: Record<string, unknown>;
  total_results?: number;
}

export interface BenchmarkRunItem {
  finished_at?: string | null;
  id: number;
  is_running?: boolean;
  judge_model?: string | null;
  models_count?: number;
  reference_model?: string | null;
  started_at?: string | null;
  tasks_count?: number;
}

export interface BenchmarkRunRequest {
  compare_routers?: boolean | null;
  concurrency?: number | null;
  judge_model?: string | null;
  judge_models?: string[] | null;
  models?: string[] | null;
  provider_route?: string | null;
  reference_model?: string | null;
  symbols?: string[] | null;
  task_id?: string | null;
  tasks?: string[] | null;
  tier?: string | null;
  use_fixtures?: boolean | null;
}

export interface BenchmarkRunsResponse {
  runs?: BenchmarkRunItem[];
  total?: number;
}

export interface BenchmarkTaskItem {
  category: string;
  id: string;
  is_decision_model?: boolean;
  mode: string;
}

export interface BenchmarkTasksResponse {
  categories?: string[];
  tasks?: BenchmarkTaskItem[];
  total?: number;
}

export interface BenchmarkTriggerResponse {
  message: string;
  models_count?: number;
  status?: string;
  tasks_count?: number;
  tier?: string;
  use_fixtures?: boolean;
}

export interface Body_upload_image_api_v1_uploads_post {
  file: string;
  session_id?: string;
}

export interface BriefHistoryResponse {
  items?: BriefItem[];
  total?: number;
}

export interface BriefItem {
  confidence?: number | null;
  content_markdown?: string;
  debate_bear_thesis?: string | null;
  debate_bull_thesis?: string | null;
  debate_winner?: string | null;
  generated_at?: string | null;
  id: number;
  risk_sentiment?: string | null;
  structured?: BriefStructuredPayload | null;
  valid_until?: string | null;
}

export interface BriefRefreshResponse {
  brief_id?: number | null;
  message?: string | null;
  reason?: string | null;
  skipped?: boolean;
  status: string;
}

export interface BriefResponse {
  brief?: BriefItem | null;
}

export interface BriefStructuredPayload {
  confidence?: number | null;
  contrarian_opportunities?: unknown | null;
  cross_asset_confirmations?: unknown | null;
  currency_bias?: Record<string, string>;
  key_data_points_used?: Record<string, unknown> | null;
  key_upcoming_risks?: Record<string, unknown>[];
  macro_narrative?: string | null;
  priced_in_assessment?: unknown | null;
  risk_sentiment?: string | null;
  systemic_liquidity_trend?: string | null;
  yield_curve_regime?: string | null;
  [key: string]: unknown;
}

export interface BudgetAndLimitsResponse {
  alert_threshold_pct?: number;
  buckets?: Record<string, CostBucketLimitsItem>;
  cycle_budget?: Record<string, unknown>;
  daily_anthropic_limit?: number;
  daily_budget_usd?: number | null;
  daily_gemini_limit?: number;
  daily_token_budget?: number | null;
  daily_token_limit?: number;
  enforce?: boolean;
  live_status?: Record<string, unknown>;
  monthly_budget_usd?: number | null;
  provider_rate_limits?: Record<string, ProviderRateLimitItem>;
  status?: string;
  weekly_budget_usd?: number | null;
}

export interface BudgetAndLimitsUpdateRequest {
  alert_threshold_pct?: number | null;
  buckets?: Record<string, CostBucketLimitsItem> | null;
  cycle_budget?: Record<string, unknown> | null;
  daily_anthropic_limit?: number | null;
  daily_budget_usd?: number | null;
  daily_gemini_limit?: number | null;
  daily_token_budget?: number | null;
  daily_token_limit?: number | null;
  enforce?: boolean | null;
  monthly_budget_usd?: number | null;
  provider_rate_limits?: Record<string, Record<string, unknown>> | null;
  reason?: string | null;
  weekly_budget_usd?: number | null;
}

export interface BudgetClearPauseRequest {
  bucket?: "trading" | "general" | "autonomous" | null;
  reason?: string | null;
}

export interface BulkBreakevenRequest {
  only_profit?: boolean;
  symbol?: string | null;
}

export interface COTReportItem {
  asset_mgr_long?: number;
  asset_mgr_short?: number;
  dealer_long?: number;
  dealer_short?: number;
  id?: number | null;
  leveraged_long?: number;
  leveraged_short?: number;
  market_code: string;
  net_position?: number;
  report_date?: string | null;
}

export interface CalendarEventItem {
  actual?: string | null;
  country?: string | null;
  currency?: string | null;
  event_name: string;
  event_time?: string | null;
  forecast?: string | null;
  id: number;
  impact?: string | null;
  previous?: string | null;
  surprise_score?: number | null;
}

export interface CandidateLessonItem {
  condition_tags?: string | null;
  evaluated_trades_count?: number;
  id: number;
  lesson_text: string;
  promoted_at?: string | null;
  proposed_at?: string | null;
  rejection_reason?: string | null;
  sharpe_delta?: number;
  status: string;
  symbol: string;
  win_rate_delta?: number;
}

export interface ChartConfigBundleResponse {
  global?: Record<string, unknown> | null;
  presets?: Record<string, unknown> | null;
  symbols?: Record<string, unknown>;
  updated_at?: string | null;
}

export interface ChartConfigDeleteResponse {
  bundle?: Record<string, unknown> | null;
  deleted?: boolean;
  status?: string;
  symbol: string;
}

/** Request payload for saving global or per-symbol chart workspace configuration. */
export interface ChartConfigSaveRequest {
  config?: Record<string, unknown>;
  scope?: string;
  symbol?: string | null;
}

export interface ChartConfigSaveResponse {
  bundle?: Record<string, unknown> | null;
  config?: Record<string, unknown>;
  scope?: string;
  status?: string;
  symbol?: string | null;
}

export interface ChartDrawingCreateRequest {
  drawing_type: string;
  label?: string | null;
  points: Record<string, unknown>[];
  style?: Record<string, unknown> | null;
  timeframe?: string;
}

export interface ChartDrawingItem {
  created_at?: string | null;
  drawing_type: string;
  id: string;
  label?: string | null;
  points?: Record<string, unknown>[];
  style?: Record<string, unknown>;
  symbol: string;
  timeframe: string;
  updated_at?: string | null;
}

export interface ChartDrawingListResponse {
  items?: ChartDrawingItem[];
  symbol: string;
  timeframe?: string | null;
}

export interface ChartDrawingMutationResponse {
  deleted?: boolean | null;
  drawing?: ChartDrawingItem | null;
  id?: string | null;
  status?: string;
}

export interface ChartDrawingUpdateRequest {
  label?: string | null;
  points?: Record<string, unknown>[] | null;
  style?: Record<string, unknown> | null;
  timeframe?: string | null;
}

export interface ChartStructurePayload {
  breaks?: StructureBreakItem[];
  fair_value_gaps?: FVGItem[];
  liquidity_pools?: LiquidityZoneItem[];
  liquidity_zones?: LiquidityZoneItem[];
  order_blocks?: OrderBlockItem[];
  structure_breaks?: StructureBreakItem[];
  timesfm?: TimesFMConeItem | null;
  timesfm_cone?: TimesFMConeItem | null;
  volume_profile?: VolumeProfileLevels | null;
}

export interface ChartWorkspaceResponse {
  active_positions?: Record<string, unknown>[];
  ai_proposals?: Record<string, unknown>[];
  candles?: OhlcvCandleItem[];
  config?: Record<string, unknown>;
  count?: number;
  indicator_series?: Record<string, unknown>;
  indicator_summary?: Record<string, unknown>;
  indicators?: Record<string, unknown>;
  is_synthetic?: boolean | null;
  latest_ai_proposal?: Record<string, unknown> | null;
  pivot_points?: Record<string, unknown> | null;
  positions?: Record<string, unknown>[];
  source?: string | null;
  spread?: number | null;
  structure?: ChartStructurePayload | null;
  summary?: Record<string, unknown>[];
  symbol: string;
  timeframe: string;
  workspace_config?: Record<string, unknown>;
}

export interface ChatCompletionChoice {
  finish_reason?: string;
  index: number;
  message: ChatCompletionChoiceMessage;
}

export interface ChatCompletionChoiceMessage {
  content: string;
  role: string;
}

export interface ChatCompletionRequest {
  max_tokens?: number | null;
  messages: ChatMessage[];
  metadata?: Record<string, unknown> | null;
  model?: string;
  stream?: boolean | null;
  temperature?: number | null;
  tool_choice?: unknown | null;
  tools?: Record<string, unknown>[] | null;
  top_p?: number | null;
}

export interface ChatCompletionResponse {
  choices: ChatCompletionChoice[];
  created: number;
  id: string;
  model: string;
  object?: string;
  usage?: Record<string, unknown> | null;
}

export interface ChatMessage {
  content: unknown;
  role: string;
}

export interface ClassifiedNewsItem {
  currency_tags?: string | null;
  fetched_at?: string | null;
  id: number;
  impact?: string | null;
  key_data_point?: string | null;
  published_at?: string | null;
  sentiment?: string | null;
  source?: string | null;
  summary?: string | null;
  title: string;
  url?: string | null;
}

export interface ClosePositionRequest {
  paper_trade_id?: number | null;
  percentage?: number | null;
  position_id?: number | null;
  reason?: string;
  symbol?: string | null;
  ticket?: number | null;
  volume?: number | null;
}

/** Request to finalize onboarding and optionally promote standby TradingAgent. */
export interface CompleteOnboardingRequest {
  mark_tour_completed?: boolean;
  promote_engine?: boolean;
}

export interface ConfigSettingsResponse {
  active_profile?: string | null;
  file_path?: string | null;
  raw_yaml?: string | null;
  settings?: Record<string, unknown>;
  status?: string;
  updated_at?: string | null;
}

/** Allowlist-filtered configuration & strategy sync bundle (`G45`). */
export interface ConfigSyncBundleResponse {
  exported_at: string;
  markdown_files?: Record<string, string>;
  settings_patch?: Record<string, unknown>;
  source_label: string;
  source_node_id: string;
}

export interface ConfigUpdateRequest {
  force_graduation_override?: boolean;
  override_reason?: string | null;
  reason?: string | null;
  settings: Record<string, unknown>;
}

export interface ConfigUpdateResponse {
  backup_path?: string | null;
  message?: string;
  paper_trading_enabled?: boolean | null;
  reloaded?: boolean | null;
  status?: string;
  timestamped_backup?: string | null;
  updated_keys?: string[];
  warnings?: string[];
}

export interface ContextTrackerResponse {
  active_cycles?: number | null;
  cache_hit_rate?: number;
  cached_tokens?: number;
  cycle_id?: string | null;
  details?: Record<string, unknown> | null;
  input_tokens?: number;
  last_turn_context_tokens?: number;
  max_context_window?: number;
  model?: string | null;
  output_tokens?: number;
  span_count?: number;
  used_tokens?: number;
  utilization_pct?: number;
  utilization_ratio?: number;
}

export interface ConversationMessageItem {
  id: number;
  message: string;
  role: string;
  session_id?: string | null;
  timestamp?: string | null;
}

export interface ConversationSessionItem {
  channel?: string | null;
  first_active?: string | null;
  last_active?: string | null;
  last_message?: string;
  last_role?: string | null;
  message_count?: number;
  session_id: string;
  source: string;
  title?: string | null;
}

export interface CookieSessionActionResponse {
  cookie_count?: number;
  domains?: string[];
  message?: string;
  name: string;
  status?: string;
}

export interface CookieSessionItem {
  cookie_count?: number;
  domains?: string[];
  exists?: boolean;
  name: string;
  platform: string;
  quarantined?: boolean;
  size_bytes?: number;
  updated_at?: string | null;
}

export interface CookieSessionTestResponse {
  cookie_count?: number;
  domains?: string[];
  has_auth_cookies?: boolean;
  message?: string;
  name: string;
  ok?: boolean;
  platform: string;
  quarantined?: boolean;
  status?: string;
}

export interface CookieSessionUploadRequest {
  cookies_json: unknown;
  name: string;
  platform?: "twitter" | "tradingview";
  reason?: string | null;
}

export interface CookieSessionsListResponse {
  count?: number;
  sessions?: CookieSessionItem[];
  status?: string;
  twitter_health?: Record<string, unknown>;
}

export interface CoreMemoryDocument {
  content?: string;
  exists?: boolean;
  filename: string;
  read_only?: boolean;
}

export interface CoreMemoryLayersResponse {
  macro_reality: CoreMemoryDocument;
  market_chronicle?: MarketChronicleLayerItem[];
  trading_soul: CoreMemoryDocument;
}

export interface CorrelationMatrixResponse {
  correlated_pairs?: Record<string, unknown>[];
  matrix?: Record<string, Record<string, number>>;
  portfolio_heat?: number;
  status?: string;
  symbols?: string[];
  timestamp: string;
}

export interface CostBucketLimitsItem {
  daily_budget_usd?: number | null;
  enforce?: boolean;
  monthly_budget_usd?: number | null;
  weekly_budget_usd?: number | null;
}

export interface CredentialEnvItem {
  category: string;
  description?: string;
  doc_url?: string | null;
  group?: string;
  input_kind?: "secret" | "key_pool" | "text" | "number";
  is_sensitive?: boolean;
  is_set?: boolean;
  key: string;
  label?: string;
  masked_preview?: string;
  protection_reason?: string | null;
  read_only?: boolean;
  source?: string;
}

export interface CredentialEnvListResponse {
  count?: number;
  items?: CredentialEnvItem[];
  protected_items?: CredentialEnvItem[];
  status?: string;
}

export interface CredentialEnvMutationResponse {
  deleted_keys?: string[];
  message?: string;
  status?: string;
  updated_keys?: string[];
}

export interface CredentialEnvUpdateRequest {
  entries: Record<string, string>;
  reason?: string | null;
}

export interface CrystallizeSkillRequest {
  symbol?: string | null;
}

export interface CrystallizedSkillItem {
  avg_confidence?: number | null;
  deprecation_reason?: string | null;
  description?: string;
  file: string;
  is_deprecated?: boolean;
  last_crystallized_at?: string | null;
  name: string;
  recent_win_rate?: number | null;
  status?: string;
  symbol: string;
  total_pnl_usd?: number;
  total_trades?: number;
  win_count?: number;
  win_rate?: number;
}

export interface CrystallizedSkillsResponse {
  skills?: CrystallizedSkillItem[];
  total?: number;
}

export interface CustomBacktestAnalyticsResponse {
  cscv_pbo?: Record<string, unknown>;
  custom_strategy_id?: string | null;
  custom_strategy_name?: string | null;
  equity_curve?: Record<string, unknown>[];
  monte_carlo?: Record<string, unknown>;
  run_id: number;
  symbol?: string | null;
  tearsheet?: Record<string, unknown>;
  timeframe?: string | null;
}

export interface CustomIndicatorDeleteResponse {
  indicator_id: string;
  status?: string;
}

export interface CustomIndicatorExportMql5Response {
  filename: string;
  indicator_id: string;
  mql5_code: string;
  slug: string;
}

export interface CustomIndicatorItem {
  brier_score?: number | null;
  created_at?: string | null;
  created_by?: string;
  default_params?: Record<string, unknown>;
  description?: string | null;
  ece?: number | null;
  honest_feasibility_stop?: boolean;
  id: string;
  is_active?: boolean;
  mql5_code?: string | null;
  name: string;
  python_code: string;
  render_mode?: string;
  slug: string;
  updated_at?: string | null;
  validation_report?: Record<string, unknown> | null;
  validation_status?: string;
  wilson_lcb?: number | null;
}

export interface CustomIndicatorListResponse {
  indicators?: CustomIndicatorItem[];
}

export interface CustomIndicatorMutationResponse {
  indicator: CustomIndicatorItem;
  status?: string;
}

export interface CustomIndicatorUpsertRequest {
  default_params?: Record<string, unknown>;
  description?: string | null;
  horizon_bars?: number;
  is_active?: boolean;
  min_signals?: number;
  name: string;
  python_code: string;
  render_mode?: string;
  slug?: string | null;
  symbol?: string;
  target_accuracy?: number;
  timeframe?: string;
}

export interface CustomIndicatorValidateRequest {
  horizon_bars?: number;
  min_signals?: number;
  ohlcv_rows?: Record<string, unknown>[] | null;
  python_code: string;
  render_mode?: string;
  symbol?: string;
  target_accuracy?: number;
  timeframe?: string;
}

export interface CustomIndicatorValidateResponse {
  brier_score?: number;
  ece?: number;
  holdout_accuracy?: number;
  holdout_signals?: number;
  honest_feasibility_stop: boolean;
  oos_accuracy?: number;
  oos_signals?: number;
  passed_security_and_causality: boolean;
  reason?: string;
  selective_accuracy?: number | null;
  selective_signals?: number;
  selective_wilson_lcb?: number | null;
  total_bars?: number;
  validation_status: string;
  walk_forward_accuracies?: number[];
  wilson_lcb_95?: number;
}

export interface CustomModelCreateRequest {
  aliases?: string[] | null;
  api_key_env?: string | null;
  base_url?: string | null;
  billing_mode?: string | null;
  cached_read_per_1m?: number | null;
  context_window?: number | null;
  cost_tier?: string | null;
  default_thinking?: string | null;
  deprecated?: boolean;
  display_name?: string | null;
  extra_body?: Record<string, unknown> | null;
  extra_headers?: Record<string, string> | null;
  free_tier_eligible?: boolean | null;
  input_per_1m?: number | null;
  is_free?: boolean | null;
  max_output_tokens?: number | null;
  model_id: string;
  model_name?: string | null;
  output_per_1m?: number | null;
  protocol?: string | null;
  provider: string;
  rate_limits?: Record<string, unknown> | null;
  reasoning_levels?: string[] | null;
  reasoning_style?: string | null;
  status?: string | null;
  supports_caching?: boolean;
  supports_json_mode?: boolean | null;
  supports_streaming?: boolean | null;
  supports_structured_output?: boolean | null;
  supports_tool_calling?: boolean;
  supports_vision?: boolean;
  tags?: string[] | null;
  wire_dialect?: string | null;
  wire_model?: string | null;
}

export interface CustomStrategiesListResponse {
  strategies?: CustomStrategyItem[];
}

export interface CustomStrategyDeleteResponse {
  status?: string;
  strategy_id: string;
}

export interface CustomStrategyItem {
  compiled_code?: string | null;
  created_at?: string | null;
  created_by?: string;
  description?: string | null;
  id: string;
  is_active?: boolean;
  last_backtest_run_id?: number | null;
  last_validation_error?: string | null;
  last_validation_status?: string;
  mode?: string;
  name: string;
  python_code?: string | null;
  symbol?: string;
  timeframe?: string;
  updated_at?: string | null;
  visual_rules?: Record<string, unknown> | null;
}

export interface CustomStrategyMutationResponse {
  status?: string;
  strategy: CustomStrategyItem;
}

export interface CustomStrategyUpsertRequest {
  description?: string | null;
  mode?: string;
  name: string;
  python_code?: string | null;
  symbol?: string;
  timeframe?: string;
  visual_rules?: Record<string, unknown> | null;
}

export interface CycleLineageResponse {
  cycle_id: string;
  end_time?: string | null;
  events?: Record<string, unknown>[];
  integrity_error?: string | null;
  integrity_valid?: boolean;
  lineage?: Record<string, unknown>[];
  start_time?: string | null;
  total_events?: number;
}

export interface CycleTraceSummaryResponse {
  cycle_id: string;
  graph_state?: GraphStateResponse | null;
  spans?: Record<string, unknown>[];
  summary?: Record<string, unknown>;
}

export interface DataFreshnessSummary {
  calendar_hours_old?: number | null;
  cot_days_old?: number | null;
  news_hours_old?: number | null;
  vix_days_old?: number | null;
}

export interface DebateOutcomeItem {
  confidence?: number | null;
  confluence_score?: number | null;
  debate_bear_dissent?: unknown | null;
  debate_bull_thesis?: unknown | null;
  debate_reason?: string | null;
  debate_verdict?: string | null;
  decision: string;
  execution_status?: string | null;
  generated_at?: string | null;
  id: number;
  rationale?: string | null;
  risk_multiplier?: number | null;
  specialist_adjudication?: unknown | null;
  symbol: string;
}

export interface DebateOutcomesResponse {
  items?: DebateOutcomeItem[];
  total?: number;
}

export interface DecisionDistributionSymbolStats {
  avoid?: number;
  buy?: number;
  sell?: number;
  skip?: number;
  total?: number;
  trade_rate_pct?: number;
  wait?: number;
}

export interface DecisionDossierResponse {
  analysis_id: number;
  confidence?: number;
  decision: string;
  generated_at?: string | null;
  invalidation?: string | null;
  invalidation_price?: number | null;
  market_regime?: string;
  price_at_analysis?: number | null;
  rationale?: string | null;
  stage1_macro?: Record<string, unknown>;
  stage2_tactical?: Record<string, unknown>;
  stage3_debate?: Record<string, unknown>;
  stage4_riskgate?: Record<string, unknown>;
  stage5_execution?: Record<string, unknown>;
  status?: string | null;
  stop_loss?: number | null;
  symbol: string;
  take_profit?: number | null;
}

export interface DecisionQualityTelemetryResponse {
  behavioral_diagnostics?: Record<string, unknown>;
  decision_quality?: Record<string, unknown>;
}

export interface DecisionReflectionItem {
  alpha_return?: number | null;
  confidence?: number;
  confluence_score?: number | null;
  debate_summary?: string | null;
  debate_verdict?: string | null;
  decision: string;
  exit_reason?: string | null;
  holding_hours?: number | null;
  id: number;
  is_paper_whatif?: boolean;
  lesson_tags?: string | null;
  macro_thesis_correct?: boolean | null;
  next_trade_adjustment?: string | null;
  outcome_pnl_usd?: number | null;
  outcome_process_classification?: string | null;
  process_was_sound?: boolean | null;
  rationale_summary?: string | null;
  reflection_text?: string | null;
  specific_lesson?: string | null;
  symbol: string;
  was_profitable?: boolean | null;
  whatif_reason?: string | null;
}

export interface DeprecateSkillRequest {
  reason?: string | null;
}

/** Outcome of atomic EA copy, SHA-256 check, and live heartbeat check. */
export interface EaInstallResponse {
  ea_heartbeat_alive?: boolean;
  ea_magic_match?: boolean;
  installed?: boolean;
  message?: string;
  sha256?: string;
  target_path?: string;
}

export interface EdgeMetricsResponse {
  alert?: boolean;
  edge_metrics?: Record<string, unknown>;
  timestamp: string;
}

/** Shared broker account execution lease diagnostics. */
export interface ExecutionLeaseStatusResponse {
  account_key?: string | null;
  expires_at?: string | null;
  holder_node_id?: string | null;
  holder_node_tag?: string | null;
  holding_live_lease?: boolean;
}

export interface ExecutiveDigestResponse {
  briefing?: Record<string, unknown>;
  delivered?: boolean;
  queued_flushed?: number;
  sent?: boolean;
  slot_key?: string;
  status?: string;
}

export interface FVGItem {
  bottom?: number | null;
  bottom_price?: number | null;
  direction?: string | null;
  end_time?: number | null;
  formed_at?: string | null;
  gap_high?: number | null;
  gap_low?: number | null;
  id?: number | null;
  start_time?: number | null;
  top?: number | null;
  top_price?: number | null;
  type?: string | null;
}

export interface FactorAnalysisResponse {
  days_analyzed?: number | null;
  factor_effectiveness?: Record<string, unknown>;
  insufficient_data?: boolean | null;
  total_trades_analyzed?: number | null;
}

export interface FearGreedResponse {
  classification?: string;
  current_value?: number;
  fetched_at?: string | null;
  history_7d?: Record<string, unknown>[];
  interpretation?: string | null;
  wow_change?: number | null;
}

export interface FedWatchResponse {
  central_banks?: Record<string, unknown>[];
  fedwatch?: Record<string, unknown>[];
  total_central_banks?: number;
  total_fedwatch?: number;
}

export interface GatewayHealthResponse {
  service: string;
  status: string;
  timestamp: number;
  two_plane_fortress: string;
  version: string;
}

export interface GatewayModelItem {
  id: string;
  object?: string;
  owned_by: string;
}

export interface GatewayModelsResponse {
  data?: GatewayModelItem[];
  object?: string;
}

export interface GraphCycleItem {
  cycle_id: string;
  duration_ms?: number | null;
  label?: string | null;
  status?: string;
  timestamp?: string | null;
}

export interface GraphNodeItem {
  completed_at?: string | null;
  duration_ms?: number;
  error?: string | null;
  id: string;
  input_summary?: string;
  name: string;
  output_payload?: Record<string, unknown> | null;
  stage: string;
  started_at?: string | null;
  status: string;
  tokens: GraphNodeTokens;
}

export interface GraphNodeTokens {
  cost_usd?: number;
  input?: number;
  output?: number;
  total?: number;
}

export interface GraphStateResponse {
  available_cycles?: GraphCycleItem[];
  available_symbols?: string[];
  completed_at?: string | null;
  cycle_id: string;
  edges?: Record<string, unknown>[];
  nodes?: GraphNodeItem[];
  selected_symbol?: string | null;
  started_at?: string | null;
  status?: string;
  total_duration_ms?: number;
  total_tokens: GraphNodeTokens;
}

export interface HTTPValidationError {
  detail?: ValidationError[];
}

export interface HarnessCycleRequest {
  domain?: string | null;
  k_candidates?: number;
}

export interface HarnessCycleResponse {
  chosen_candidate: string;
  chosen_is_base?: boolean;
  composite_score?: number;
  domain: string;
  experience_recorded?: boolean;
  run_id: string;
  summary?: unknown | null;
  was_modified?: boolean;
  why?: string;
}

export interface HarnessLibraryResponse {
  domains?: Record<string, unknown>[];
  total_domains?: number;
}

export interface HarnessTreeResponse {
  always_on_chars?: number;
  always_on_max_chars?: number;
  components?: Record<string, unknown>[];
  status?: string;
  surface_name: string;
  total_components?: number;
}

export interface HealthDiagnostics {
  active_tasks?: number;
  active_threads?: number;
  disk_usage_gb?: number | null;
  memory_usage_mb?: number | null;
  python_version?: string;
}

export interface HealthStatusResponse {
  active_llm_providers?: string[];
  api_cost_ytd_usd?: number | null;
  data_freshness?: DataFreshnessSummary | null;
  db_connected?: boolean;
  dead_letter_count?: number;
  diagnostics?: HealthDiagnostics | null;
  heartbeat_age_seconds?: number | null;
  last_analysis_cycle?: string | null;
  last_scraper_run?: string | null;
  llm_api_available?: boolean;
  llm_quota?: Record<string, unknown>;
  mt5_connected?: boolean;
  status?: string;
  timestamp?: string;
  uptime_seconds?: number;
}

export interface IndicatorCatalogItem {
  category: string;
  default_key: string;
  description?: string;
  id: string;
  label: string;
  params?: Record<string, Record<string, unknown>>;
}

export interface IndicatorCatalogResponse {
  indicators?: IndicatorCatalogItem[];
}

/** Request to atomically install `AIAgent_EA.ex5` into a MetaTrader data directory. */
export interface InstallEaRequest {
  magic_number?: number | null;
  terminal_data_dir: string;
}

export interface LLMQuotaPoolSummary {
  date_pt?: string;
  forbidden_key_ids?: string[];
  forbidden_keys?: number;
  healthy_keys?: number;
  provider?: string;
  reset_tz?: string;
  seconds_until_reset_pt?: number;
  total_keys?: number;
}

export interface LLMQuotaResponse {
  active_providers?: string[];
  models?: Record<string, LLMQuotaSlot>;
  pool?: LLMQuotaPoolSummary | null;
  providers?: Record<string, Record<string, unknown>>;
  slots?: Record<string, LLMQuotaSlot>;
  timestamp: string;
}

export interface LLMQuotaSlot {
  forbidden_keys?: number | null;
  healthy_keys?: number | null;
  max_rpd?: number;
  pct_used?: number | null;
  provider?: string;
  remaining?: number;
  reset_tz?: string | null;
  seconds_until_reset_pt?: number | null;
  tier?: string;
  total_keys?: number | null;
  used?: number;
}

export interface LiquidityZoneItem {
  id?: number | null;
  identified_at?: string | null;
  price?: number | null;
  type?: string | null;
  zone_high?: number | null;
  zone_low?: number | null;
}

export interface LocalSessionResponse {
  mode?: "local_boot_token";
  status?: string;
}

export interface MT5SignalItem {
  action: string;
  asset_analysis_id?: number | null;
  confidence?: number | null;
  confluence_score?: number | null;
  created_at?: string | null;
  decision?: string | null;
  error_message?: string | null;
  executed_at?: string | null;
  id: number;
  mt5_ticket?: number | null;
  rationale?: string | null;
  sl?: number | null;
  status: string;
  symbol: string;
  tp?: number | null;
}

export interface MT5SignalsResponse {
  executed_count?: number;
  items?: MT5SignalItem[];
  total?: number;
}

export interface ManualOrderPreviewRequest {
  direction?: string;
  entry_price?: number | null;
  expiration_utc?: string | null;
  fixed_lots?: number | null;
  order_type?: string;
  price?: number | null;
  risk_percent?: number | null;
  sl?: number | null;
  symbol: string;
  tp?: number | null;
  volume?: number | null;
}

export interface ManualOrderPreviewResponse {
  direction: string;
  entry_price: number;
  estimated_reward_usd?: number | null;
  estimated_risk_usd?: number | null;
  expiration_utc?: string | null;
  expires_at?: number | null;
  is_paper?: boolean;
  margin_required?: number | null;
  order_type?: string;
  preview_token?: string | null;
  risk_gate_allowed?: boolean;
  risk_gate_reason?: string | null;
  rr_ratio?: number | null;
  sl?: number | null;
  sl_distance_pips?: number | null;
  symbol: string;
  tp?: number | null;
  tp_distance_pips?: number | null;
  volume: number;
}

export interface ManualOrderSubmitRequest {
  comment?: string;
  direction?: string;
  expiration_utc?: string | null;
  is_paper?: boolean | null;
  lots?: number | null;
  order_type?: string;
  preview_token?: string | null;
  price?: number | null;
  sl?: number | null;
  symbol: string;
  token_expires_at?: number | null;
  tp?: number | null;
  volume?: number | null;
}

export interface ManualOrderSubmitResponse {
  is_paper?: boolean;
  message?: string | null;
  price?: number | null;
  result?: Record<string, unknown>;
  status: string;
  ticket?: number | null;
}

export interface MarketCandlesResponse {
  candles?: OhlcvCandleItem[];
  count?: number;
  is_synthetic?: boolean | null;
  source?: string | null;
  spread?: number | null;
  status?: string | null;
  symbol: string;
  timeframe: string;
  timestamp?: string | null;
}

export interface MarketChronicleLayerItem {
  category?: string;
  created_at?: string | null;
  currencies_affected?: string | null;
  id: number;
  is_ongoing?: boolean;
  severity?: string;
  summary?: string;
  title: string;
}

export interface MarketStructureResponse {
  breaks?: StructureBreakItem[];
  fair_value_gaps?: FVGItem[];
  liquidity_pools?: LiquidityZoneItem[];
  order_blocks?: OrderBlockItem[];
  structure_breaks?: StructureBreakItem[];
  symbol: string;
  timeframe: string;
  timesfm_cone?: TimesFMConeItem | null;
  timestamp: string;
  volume_profile?: VolumeProfileLevels | null;
}

export interface McpClientMutationResponse {
  message?: string;
  name: string;
  reloaded?: boolean;
  status?: string;
}

export interface McpClientServerItem {
  allow_local_mcp?: boolean;
  args?: string[];
  auth_token_masked?: string | null;
  cached_tools?: string[];
  cached_tools_count?: number;
  command?: string;
  description?: string;
  enabled?: boolean;
  env?: Record<string, string>;
  has_auth_token?: boolean;
  name: string;
  proxy?: string | null;
  running?: boolean;
  timeout_seconds?: number | null;
  transport?: string;
  url?: string | null;
}

export interface McpClientServerUpsertRequest {
  allow_local_mcp?: boolean;
  args?: string[];
  auth_token?: string | null;
  command?: string;
  description?: string;
  enabled?: boolean;
  env?: Record<string, string> | null;
  name: string;
  proxy?: string | null;
  timeout_seconds?: number | null;
  transport?: "stdio" | "sse" | "http";
  url?: string | null;
}

export interface McpClientTestResponse {
  error?: string | null;
  latency_ms?: number;
  name: string;
  ok?: boolean;
  status?: string;
  tools?: string[];
  tools_count?: number;
}

export interface McpClientsListResponse {
  count?: number;
  enabled?: boolean;
  servers?: McpClientServerItem[];
  status?: string;
  timeout_seconds?: number;
}

export interface McpMessageResponse {
  error?: Record<string, unknown> | null;
  id?: unknown | null;
  jsonrpc?: string;
  result?: unknown | null;
}

export interface McpToolsResponse {
  count?: number;
  tools?: Record<string, unknown>[];
}

export interface MemorySearchRequest {
  limit?: number;
  query: string;
  symbol?: string | null;
}

export interface MemorySearchResponse {
  lessons?: Record<string, unknown>[];
  query: string;
  reflections?: Record<string, unknown>[];
  total_matches?: number;
}

export interface MissionActionResponse {
  message?: string;
  mission?: Record<string, unknown> | null;
  mission_id: string;
  mission_status: string;
  status?: string;
}

export interface MissionApprovalActionRequest {
  approval_id: string;
  note?: string | null;
}

export interface MissionApprovalActionResponse {
  action_type: string;
  approval_id: string;
  approval_status: string;
  message?: string;
  mission_id: string;
  profile_id: string;
  reloaded?: boolean | null;
  status?: string;
  target_mode?: string;
}

export interface MissionDeliverablesResponse {
  count?: number;
  deliverables?: Record<string, unknown>[];
  mission_id: string;
  status?: string;
}

export interface MissionDetailResponse {
  deliverables?: Record<string, unknown>[];
  mission?: Record<string, unknown>;
  pareto_frontier?: Record<string, unknown>[];
  pending_approvals?: Record<string, unknown>[];
  remaining_holdout_audits?: number;
  status?: string;
  waves?: Record<string, unknown>[];
}

export interface MissionExtendRequest {
  extra_hours?: number;
  extra_paid_cost_usd?: number;
  extra_waves?: number;
}

export interface MissionListResponse {
  count?: number;
  missions?: Record<string, unknown>[];
  status?: string;
}

export interface MissionSteerRequest {
  instruction: string;
}

export interface MissionSteerResponse {
  event_id: number;
  instruction: string;
  message?: string;
  mission_id: string;
  status?: string;
}

export interface ModelCatalogEntryItem {
  aliases?: string[];
  api_key_env?: string | null;
  base_url?: string | null;
  capabilities?: Record<string, unknown> | null;
  context_window?: number | null;
  cost_tier?: string | null;
  custom?: boolean;
  default_thinking?: string | null;
  deprecated?: boolean;
  display_name?: string | null;
  extra_body?: Record<string, unknown>;
  extra_headers?: Record<string, string>;
  in_use_by?: string[];
  max_output_tokens?: number | null;
  model_id: string;
  model_name?: string | null;
  pricing?: Record<string, unknown> | null;
  protocol?: string | null;
  provider?: string;
  rate_limits?: Record<string, unknown> | null;
  reasoning?: Record<string, unknown> | null;
  source?: string;
  status?: string;
  supports_caching?: boolean;
  supports_json_mode?: boolean;
  supports_streaming?: boolean;
  supports_structured_output?: boolean;
  supports_tool_calling?: boolean;
  supports_vision?: boolean;
  tags?: string[];
  tier1_corroborated?: boolean;
  wire_model?: string | null;
}

export interface ModelCatalogMutationResponse {
  message?: string;
  model_id: string;
  reloaded?: boolean;
  replaced_with?: string | null;
  status?: string;
  updated_references?: Record<string, string>[];
}

export interface ModelCatalogResponse {
  count?: number;
  models?: ModelCatalogEntryItem[];
  providers?: string[];
  status?: string;
}

export interface ModelDiscoverTriggerRequest {
  include_cli?: boolean;
  provider_ids?: string[] | null;
  timeout_seconds?: number;
}

export interface ModelDiscoveryEntryItem {
  already_in_catalog?: boolean;
  billing_mode?: string;
  context_window?: number;
  deprecated?: boolean;
  display_name?: string | null;
  free_tier_eligible?: boolean;
  id: string;
  input_per_1m?: number;
  is_free?: boolean;
  max_output_tokens?: number;
  output_per_1m?: number;
  provider: string;
  reasoning_style?: string | null;
  source_kind?: string;
  supports_caching?: boolean;
  supports_structured_output?: boolean;
  supports_tool_calling?: boolean;
  supports_vision?: boolean;
  wire_dialect?: string | null;
  wire_model: string;
}

export interface ModelDiscoveryResponse {
  diff_summary?: Record<string, unknown>;
  discovery_version?: number;
  providers?: Record<string, ProviderDiscoveryStatusItem>;
  status?: string;
  total_discovered?: number;
}

export interface ModelImportRequest {
  model_ids?: string[];
  models?: CustomModelCreateRequest[];
  provider_id?: string | null;
}

export interface ModelImportResponse {
  count?: number;
  errors?: Record<string, string>[];
  imported?: string[];
  reloaded?: boolean;
  skipped?: string[];
  status?: string;
}

export interface ModelTestRequest {
  model_id: string;
  timeout_seconds?: number;
}

export interface ModelTestResponse {
  error?: string | null;
  latency_ms?: number;
  model_id: string;
  ok?: boolean;
  preview?: string | null;
  provider?: string;
  status?: string;
}

export interface ModelUpdateRequest {
  aliases?: string[] | null;
  api_key_env?: string | null;
  base_url?: string | null;
  billing_mode?: string | null;
  cached_read_per_1m?: number | null;
  context_window?: number | null;
  cost_tier?: string | null;
  default_thinking?: string | null;
  deprecated?: boolean | null;
  display_name?: string | null;
  extra_body?: Record<string, unknown> | null;
  extra_headers?: Record<string, string> | null;
  free_tier_eligible?: boolean | null;
  input_per_1m?: number | null;
  is_free?: boolean | null;
  max_output_tokens?: number | null;
  model_name?: string | null;
  output_per_1m?: number | null;
  protocol?: string | null;
  provider?: string | null;
  rate_limits?: Record<string, unknown> | null;
  reasoning_levels?: string[] | null;
  reasoning_style?: string | null;
  status?: string | null;
  supports_caching?: boolean | null;
  supports_json_mode?: boolean | null;
  supports_streaming?: boolean | null;
  supports_structured_output?: boolean | null;
  supports_tool_calling?: boolean | null;
  supports_vision?: boolean | null;
  tags?: string[] | null;
  wire_dialect?: string | null;
  wire_model?: string | null;
}

export interface ModifyPositionRequest {
  comment?: string | null;
  sl?: number | null;
  tp?: number | null;
}

/** Structured MetaTrader 5 broker login and AlgoTrading verification result. */
export interface Mt5ProbeResponse {
  account_name?: string | null;
  algo_trading_enabled?: boolean;
  balance?: number | null;
  currency?: string | null;
  ea_installed?: boolean;
  message?: string;
  ok?: boolean;
}

/** Detected MetaTrader 5 installation directory and EA checksum verification state. */
export interface Mt5TerminalCandidate {
  data_dir: string;
  ea_installed?: boolean;
  ea_sha256_match?: boolean;
  experts_dir?: string;
  install_dir?: string;
  terminal_exe?: string;
}

/** List of locally discovered MetaTrader 5 data folders. */
export interface Mt5TerminalsResponse {
  terminals?: Mt5TerminalCandidate[];
}

export interface NewsFeedItem {
  currency_tags?: string | null;
  fetched_at?: string | null;
  full_content?: string | null;
  has_full_content?: boolean;
  id: number;
  impact?: string | null;
  key_data_point?: string | null;
  metadata?: Record<string, unknown> | null;
  published_at?: string | null;
  sentiment?: string | null;
  source?: string | null;
  summary?: string | null;
  title: string;
  url?: string | null;
}

export interface NewsFeedResponse {
  items?: NewsFeedItem[];
  limit?: number;
  offset?: number;
  sources?: string[];
  total?: number;
}

export interface NewsFetchFullResponse {
  cached?: boolean;
  detail?: string | null;
  engine?: string | null;
  full_content?: string | null;
  news_id: number;
  status: string;
  title?: string | null;
}

/** Immutable node identity and operational posture for multi-node switching. */
export interface NodeIdentityResponse {
  app_version: string;
  deployment_mode: "local" | "vps" | "remote_only";
  installation_tier: "trial" | "full";
  label: string;
  node_id: string;
  node_tag: string;
  os_name: string;
  paper_trading_enabled?: boolean;
  standby_mode?: boolean;
}

export interface OhlcvCandleItem {
  close: number;
  high: number;
  low: number;
  open: number;
  time: number;
  volume?: number;
}

/** Response confirming onboarding persistence and standby-to-active promotion. */
export interface OnboardingCompleteResponse {
  promoted?: boolean;
  standby_mode?: boolean;
  startup_warnings?: string[];
}

/** Full readiness snapshot driving the post-install guided Onboarding Hub. */
export interface OnboardingStatusResponse {
  active_providers?: string[];
  ai_ready?: boolean;
  algo_trading_enabled?: boolean;
  deployment_mode?: "local" | "vps" | "remote_only";
  ea_heartbeat_alive?: boolean;
  ea_installed?: boolean;
  ea_magic_match?: boolean;
  installation_tier?: "trial" | "full";
  mt5_connected?: boolean;
  mt5_terminals?: Mt5TerminalCandidate[];
  paired_devices_count?: number;
  paper_trading_enabled?: boolean;
  standby_mode?: boolean;
  telegram_ready?: boolean;
  tour_completed?: boolean;
  trader_profile_ready?: boolean;
}

export interface OperatorFeedbackListResponse {
  cycle_id: string;
  feedback?: Record<string, unknown>[];
  total?: number;
}

export interface OperatorFeedbackRequest {
  category: string;
  note?: string;
  operator_id?: string;
  rating: number;
  symbol?: string | null;
  target_event_seq?: number | null;
}

export interface OperatorFeedbackSubmitResponse {
  feedback?: Record<string, unknown>;
  status?: string;
}

export interface OrchestrationStatusResponse {
  briefing?: Record<string, unknown>;
  daemon?: Record<string, unknown>;
  status?: string;
}

export interface OrderBlockItem {
  bottom?: number | null;
  direction?: string | null;
  end_time?: number | null;
  formed_at?: string | null;
  id?: number | null;
  price_high?: number | null;
  price_low?: number | null;
  start_time?: number | null;
  top?: number | null;
  type?: string | null;
}

export interface OrderLogItem {
  action?: string;
  approved_by?: string | null;
  id: number;
  is_paper?: boolean | null;
  params?: unknown | null;
  requested_by?: string | null;
  result?: unknown | null;
  source_strategy_id?: string | null;
  symbol: string;
  timestamp?: string | null;
}

export interface OverrideRiskRequest {
  auto_execute?: boolean | null;
  clear_max_risk_usd_cap?: boolean;
  duration_seconds?: number | null;
  expires_at?: string | null;
  max_concurrent_positions?: number | null;
  max_daily_drawdown_percent?: number | null;
  max_lot_per_symbol?: number | null;
  max_portfolio_heat_pct?: number | null;
  max_risk_amount_usd?: number | null;
  max_weekly_drawdown_percent?: number | null;
  reason?: string | null;
  risk_percent_per_trade?: number | null;
  system_paused?: boolean | null;
}

export interface OverviewResponse {
  account_balance?: number | null;
  account_equity?: number | null;
  agent_status?: string;
  auto_execute?: boolean;
  current_drawdown?: number;
  daily_pnl?: number;
  daily_pnl_pct?: number | null;
  decision_mode?: string | null;
  drawdown_pct?: number | null;
  is_live?: boolean;
  is_paper?: boolean;
  kill_switch?: boolean;
  last_analysis_at?: string | null;
  open_positions_count?: number;
  pause_reason?: string | null;
  strategy_profile?: string | null;
  system_paused?: boolean;
  timestamp?: string;
  trading_paused?: boolean;
  vix?: number | null;
  vix_date?: string | null;
}

/** Single-use OTP challenge, ECDSA certificate pin, and <=200B compact QR URI. */
export interface PairChallengeResponse {
  cert_pin_sha256: string;
  challenge_id: string;
  endpoints?: string[];
  expires_at: string;
  otp_code: string;
  qr_uri: string;
}

/** Unauthenticated single-use OTP exchange request protected by IP lockout. */
export interface PairExchangeRequest {
  device_name: string;
  otp_code: string;
  platform: "android" | "windows" | "linux";
  public_key_b64?: string | null;
}

/** Paired device credential issuance response returning raw `mkd_*` token once. */
export interface PairExchangeResponse {
  device_id: string;
  device_token: string;
  node_identity: NodeIdentityResponse;
}

/** Single paired remote device record. */
export interface PairedDeviceItem {
  active_ws_count?: number;
  created_at: string;
  device_name: string;
  id: string;
  last_ip?: string | null;
  last_seen_at?: string | null;
  platform: string;
}

/** List of active paired remote devices. */
export interface PairedDevicesListResponse {
  devices?: PairedDeviceItem[];
}

export interface PaperTradingStatsResponse {
  avg_loss_hold_hours?: number;
  avg_loss_pct?: number;
  avg_pnl_pct?: number;
  avg_rr_achieved?: number;
  avg_win_hold_hours?: number;
  avg_win_pct?: number;
  by_confluence?: Record<string, unknown>;
  by_priced_in?: Record<string, unknown>;
  by_symbol?: Record<string, unknown>;
  edge_alert?: boolean;
  expectancy_per_trade_R?: number;
  expectancy_per_trade_pct?: number;
  has_positive_edge?: boolean;
  losses?: number;
  market_trades?: number;
  recent_20?: Record<string, unknown>[];
  session_buckets?: Record<string, unknown>;
  total_pnl_pct?: number;
  total_trades?: number;
  win_rate_market_pct?: number;
  win_rate_pct?: number;
  wins?: number;
}

export interface PendingOrderItem {
  client_order_id: string;
  created_at?: string | null;
  decision_source?: string | null;
  direction: string;
  expiration_utc?: string | null;
  id: string;
  is_paper?: boolean;
  order_type: string;
  sl?: number | null;
  source_strategy_id?: string | null;
  status: string;
  symbol: string;
  ticket?: number | null;
  tp?: number | null;
  trigger_price: number;
  updated_at?: string | null;
  volume: number;
}

export interface PendingOrderModifyRequest {
  clear_expiration?: boolean;
  expiration_utc?: string | null;
  sl?: number | null;
  tp?: number | null;
  trigger_price?: number | null;
}

export interface PendingOrderMutationResponse {
  message?: string | null;
  order?: PendingOrderItem | null;
  status?: string;
}

export interface PendingOrdersResponse {
  items?: PendingOrderItem[];
  total?: number;
}

export interface PingResponse {
  status?: string;
  timestamp?: string;
}

export interface PlaybookHistoryEntry {
  action: string;
  author: string;
  playbook_name: string;
  reason: string;
  sha256_hash: string;
  timestamp: string;
}

export interface PlaybookRollbackRequest {
  reason?: string | null;
  target_hash?: string | null;
}

export interface PlaybookRollbackResponse {
  message: string;
  status: string;
  target_hash?: string | null;
}

export interface PlaybookRuleItem {
  deprecated_at?: string | null;
  deprecation_reason?: string | null;
  id: number;
  last_triggered_at?: string | null;
  losses_count?: number;
  promoted_at?: string | null;
  rule_hash: string;
  rule_text: string;
  status: string;
  symbol: string;
  times_triggered?: number;
  total_pnl?: number;
  win_rate?: number;
  wins_count?: number;
}

export interface PlaybookTreeResponse {
  children?: Record<string, unknown>[];
  name?: string;
  type?: string;
}

export interface PluginCatalogItem {
  author: string;
  category: string;
  default_enabled?: boolean;
  description: string;
  id: string;
  name: string;
  package: string;
  version: string;
}

export interface PluginCatalogResponse {
  catalog?: PluginCatalogItem[];
  count?: number;
  status?: string;
}

export interface PluginInstallRequest {
  package_name: string;
}

export interface PluginInstallResponse {
  output?: string;
  package_name: string;
  plugins?: PluginItem[];
  status: string;
}

export interface PluginItem {
  author?: string | null;
  can_toggle?: boolean;
  can_uninstall?: boolean;
  category: string;
  description?: string;
  enabled: boolean;
  id: string;
  name: string;
  origin: string;
  status: string;
  status_message?: string | null;
  version: string;
}

export interface PluginToggleRequest {
  category?: string;
  enabled: boolean;
  plugin_id: string;
}

export interface PluginToggleResponse {
  enabled?: boolean | null;
  message?: string;
  plugin_id?: string | null;
  plugins?: PluginItem[];
  status: string;
}

export interface PluginUninstallRequest {
  package_name: string;
}

export interface PluginsResponse {
  count?: number;
  plugins?: PluginItem[];
  status?: string;
  total?: number;
}

export interface PositionItem {
  analysis_id?: number | null;
  closed_at?: string | null;
  current_price?: number | null;
  decision_source?: string | null;
  direction: string;
  entry_price: number;
  floating_pnl?: number | null;
  id: number;
  initial_volume?: number | null;
  is_paper?: boolean;
  mae_pips?: number | null;
  mfe_pips?: number | null;
  mt5_ticket?: number | null;
  opened_at?: string | null;
  pair_group_id?: string | null;
  pnl?: number | null;
  price_current?: number | null;
  sl?: number | null;
  slippage_pips?: number | null;
  source_strategy_id?: string | null;
  status?: string;
  swap?: number | null;
  symbol: string;
  tp?: number | null;
  trailing_override?: unknown | null;
  volume: number;
}

export interface ProactiveProposalDecideRequest {
  decision: "approved" | "rejected" | "escalated";
  decision_notes?: string | null;
}

export interface ProactiveProposalItem {
  created_at?: string | null;
  decided_at?: string | null;
  decided_by?: string | null;
  decision_notes?: string | null;
  group_id: string;
  priority?: number;
  proposal_id: string;
  proposed_action_json?: string | null;
  proposer_role: string;
  rationale: string;
  status?: string;
  title: string;
}

export interface ProactiveProposalListResponse {
  count?: number;
  proposals?: ProactiveProposalItem[];
  status?: string;
}

export interface ProactiveProposalResponse {
  proposal: ProactiveProposalItem;
  status?: string;
}

/** Request to test an LLM API key and optionally reconcile `config/models.yaml`. */
export interface ProbeLlmRequest {
  api_key?: string;
  model?: string | null;
  provider: string;
  save?: boolean;
}

/** Request to verify MetaTrader 5 terminal connectivity and credentials. */
export interface ProbeMt5Request {
  auto_install_ea?: boolean;
  login: number;
  password: string;
  save?: boolean;
  server: string;
  terminal_exe?: string | null;
}

/** Unified probe response for LLM provider and Telegram connectivity checks. */
export interface ProbeResultResponse {
  latency_ms?: number;
  message?: string;
  ok?: boolean;
  reconciled_disabled_providers?: string[];
}

/** Request to test Telegram bot token and admin chat ID. */
export interface ProbeTelegramRequest {
  admin_chat_id: string;
  bot_token: string;
  save?: boolean;
}

export interface PromptCacheMetricsResponse {
  cycles?: Record<string, unknown>[];
  overall_hit_rate_pct?: number;
  total_cache_creation_tokens?: number;
  total_cached_tokens?: number;
  total_input_tokens?: number;
}

export interface ProviderDetailResponse {
  provider: ProviderSpecItem;
  status?: string;
}

export interface ProviderDiscoveryStatusItem {
  error?: string | null;
  fetched_at?: string | null;
  model_count?: number;
  models?: ModelDiscoveryEntryItem[];
  provider_id: string;
  status?: string;
}

export interface ProviderListResponse {
  count?: number;
  providers?: ProviderSpecItem[];
  status?: string;
}

export interface ProviderMutationResponse {
  cascade_deleted_models?: string[];
  message?: string;
  provider_id: string;
  reloaded?: boolean;
  status?: string;
}

export interface ProviderProbeRequest {
  timeout_seconds?: number;
}

export interface ProviderProbeResponse {
  discovered_count?: number;
  error?: string | null;
  fetched_at?: string | null;
  ok?: boolean;
  probe_status?: string;
  provider_id: string;
  reloaded?: boolean;
  status?: string;
}

export interface ProviderRateLimitItem {
  enabled?: boolean;
  hot_path_max_wait_seconds?: number | null;
  interactive_max_wait_seconds?: number | null;
  max_concurrent_per_key?: number | null;
  normal_max_wait_seconds?: number | null;
  provider: string;
  rpd_alert_threshold_pct?: number | null;
  tpm_safety_factor?: number | null;
  window_seconds?: number | null;
}

export interface ProviderSpecItem {
  allow_local_endpoint?: boolean;
  api_key_env?: string | null;
  api_key_rotation?: boolean;
  api_style?: string;
  auth_mode?: string;
  base_url?: string | null;
  base_url_env?: string | null;
  cli_path?: string | null;
  default_context_window?: number;
  default_headers?: Record<string, string>;
  default_max_output_tokens?: number;
  discovered_count?: number;
  discovery?: Record<string, unknown>;
  discovery_status?: string | null;
  display_name: string;
  enabled?: boolean;
  fallback_api_key_envs?: string[];
  features?: Record<string, boolean>;
  id: string;
  in_use_by?: string[];
  kind?: string;
  max_concurrent?: number | null;
  max_retries?: number;
  model_aliases?: Record<string, string>;
  model_count?: number;
  plan?: string | null;
  prefixes?: string[];
  probe_model?: string | null;
  profiles?: Record<string, Record<string, unknown>>;
  protocol?: string;
  rate_limits?: Record<string, unknown> | null;
  streaming?: Record<string, unknown>;
  timeout_seconds?: number;
  transport?: string | null;
  zdr_only?: boolean | null;
}

export interface ProviderUpsertRequest {
  allow_local_endpoint?: boolean | null;
  api_key_env?: string | null;
  api_key_rotation?: boolean | null;
  api_style?: string | null;
  auth_mode?: string | null;
  base_url?: string | null;
  base_url_env?: string | null;
  cli_path?: string | null;
  default_context_window?: number | null;
  default_headers?: Record<string, string> | null;
  default_max_output_tokens?: number | null;
  discovery?: Record<string, unknown> | null;
  display_name?: string | null;
  enabled?: boolean | null;
  fallback_api_key_envs?: string[] | null;
  features?: Record<string, boolean> | null;
  id?: string | null;
  kind?: string | null;
  max_concurrent?: number | null;
  max_retries?: number | null;
  model_aliases?: Record<string, string> | null;
  plan?: string | null;
  prefixes?: string[] | null;
  probe_model?: string | null;
  profiles?: Record<string, Record<string, unknown>> | null;
  protocol?: string | null;
  rate_limits?: Record<string, unknown> | null;
  streaming?: Record<string, unknown> | null;
  timeout_seconds?: number | null;
  transport?: string | null;
  zdr_only?: boolean | null;
}

/** FCM / device push registration payload. */
export interface PushTokenRequest {
  push_token: string;
}

export interface QuantTearsheetResponse {
  annualized_return_pct: number;
  annualized_sharpe: number;
  annualized_sortino: number;
  calmar_ratio: number;
  current_drawdown_pct: number;
  expectancy_r: number;
  expectancy_usd: number;
  final_equity: number;
  gain_to_pain_ratio: number;
  generated_at: string;
  initial_equity: number;
  losing_trades: number;
  max_drawdown_pct: number;
  payoff_ratio: number;
  profit_factor: number;
  total_net_pnl: number;
  total_return_pct: number;
  total_trades: number;
  win_rate_pct: number;
  winning_trades: number;
}

export interface RiskOverrideResponse {
  current_overrides?: Record<string, unknown>;
  effective_config?: Record<string, unknown>;
  message?: string;
  status?: string;
  updated?: Record<string, unknown>;
}

export interface RiskScorecardResponse {
  account_equity?: number | null;
  checks?: Record<string, unknown>;
  checks_failed?: string[];
  checks_passed?: string[];
  failed_count?: number;
  pass_rate_pct?: number;
  passed_count?: number;
  symbol?: string;
  timestamp?: string | null;
  total_checks?: number;
}

export interface RiskStateResponse {
  account_balance?: number | null;
  account_equity?: number | null;
  avg_rr_ratio?: number | null;
  avg_spread_pips?: number | null;
  consecutive_losses?: number;
  current_drawdown?: number;
  daily_pnl?: number;
  daily_pnl_pct?: number;
  date?: string | null;
  is_paper?: boolean;
  is_weekend?: boolean;
  margin_free?: number | null;
  margin_level_pct?: number | null;
  margin_usage_pct?: number | null;
  margin_used?: number | null;
  max_consecutive_losses?: number;
  max_daily_drawdown_pct?: number | null;
  max_positions?: number | null;
  max_risk_pct?: number | null;
  reason?: string | null;
  strategy_profile?: string | null;
  total_open_risk_pct?: number | null;
  trading_paused?: boolean;
}

export interface SSVPHealthResponse {
  calibration?: Record<string, unknown>;
  inflation?: Record<string, unknown>;
  status?: string;
  timestamp: string;
}

export interface SentimentCompositeResponse {
  crypto?: unknown | null;
  forex_fxssi?: unknown | null;
  forex_myfxbook?: unknown | null;
  institutional_cot?: COTReportItem[];
  timestamp: string;
}

export interface SessionMutationResponse {
  deleted_messages?: number;
  message?: string;
  session_id: string;
  status?: string;
  title?: string | null;
}

export interface SessionRenameRequest {
  title: string;
}

export interface SetupSubmitResponse {
  closed_trades?: number | null;
  db?: string | null;
  message: string;
  profile?: string | null;
  status: string;
  win_rate_pct?: number | null;
}

export interface SkillActionResponse {
  count?: number | null;
  crystallized?: string[] | null;
  deprecated?: string | null;
  details?: Record<string, unknown> | null;
  message?: string | null;
  new_skills?: Array<string | Record<string, unknown>> | null;
  pruned?: string[] | null;
  pruned_count?: number | null;
  pruned_skills?: string[] | null;
  skill_name?: string | null;
  status?: string;
  success?: boolean | null;
}

export interface SkillCatalogItem {
  category?: string;
  consumers?: string[];
  description?: string;
  fallback_for_tools?: string[];
  is_playbook?: boolean;
  is_protected?: boolean;
  is_runtime?: boolean;
  markets?: string[];
  name: string;
  requires_tools?: string[];
  tags?: string[];
}

export interface SkillConsumersResponse {
  consumers?: string[];
  count?: number;
  slug: string;
  status?: string;
}

export interface SkillConsumersUpdateRequest {
  agent_roles?: string[];
}

export interface SkillCreateRequest {
  category?: string;
  consumers?: string[] | null;
  content: string;
  description?: string | null;
  slug: string;
  tags?: string[] | null;
}

export interface SkillDetailResponse {
  category?: string;
  consumers?: string[];
  content?: string;
  description?: string;
  is_protected?: boolean;
  is_runtime?: boolean;
  name: string;
  slug: string;
  tags?: string[];
}

export interface SkillStatsResponse {
  deprecation_reason?: string | null;
  losses_count?: number;
  recent_outcomes?: boolean[];
  recent_win_rate?: number | null;
  skill_name: string;
  status?: string;
  times_triggered?: number;
  total_pnl?: number;
  updated_at?: string | null;
  win_rate?: number;
  wins_count?: number;
}

export interface SkillUpdateRequest {
  category?: string | null;
  content: string;
  description?: string | null;
  tags?: string[] | null;
}

export interface SkillsCatalogResponse {
  skills?: SkillCatalogItem[];
  total?: number;
}

export interface SlowLlmResponse {
  count?: number;
  spans?: SlowLlmSpanItem[];
  threshold_ms?: number;
}

export interface SlowLlmSpanItem {
  cost_usd?: number | null;
  cycle_id?: string | null;
  duration_ms?: number;
  error?: string | null;
  input_tokens?: number | null;
  model?: string | null;
  name: string;
  output_tokens?: number | null;
  provider?: string | null;
  start_time?: string | null;
  status?: string;
}

export interface SteerRequest {
  message: string;
  mode?: string | null;
  symbols?: string[] | null;
}

export interface StrategyAiDraftRequest {
  mode?: string;
  prompt: string;
  symbol?: string;
  timeframe?: string;
}

export interface StrategyAiDraftResponse {
  description: string;
  mode: string;
  model_used?: string;
  name: string;
  python_code: string;
  symbol: string;
  timeframe: string;
  valid: boolean;
  validation_error?: string | null;
  visual_rules?: Record<string, unknown> | null;
}

export interface StrategyProfileRollbackResponse {
  message?: string;
  paper_trading_enabled?: boolean;
  previous_profile?: string | null;
  reloaded?: boolean;
  rolled_back_to: string;
  status?: string;
}

export interface StrategyProfileSchema {
  ai_engine?: string;
  aliases?: string[];
  asset_universe?: string[];
  auto_execute_min_confluence?: number | null;
  custom_strategy_ids?: string[];
  decision_mode: string;
  description: string;
  expected_cagr_pct: string;
  expected_max_dd_pct: string;
  expected_trades_per_year: string;
  expected_win_rate_pct: string;
  is_custom?: boolean;
  label: string;
  profile_id: string;
  risk?: Record<string, unknown>;
  short_name: string;
  statistical_certification?: Record<string, unknown> | null;
  strategies?: Record<string, unknown>;
}

export interface StrategyProfileSelectRequest {
  clear_max_risk_usd_cap?: boolean;
  decision_mode?: string | null;
  max_risk_amount_usd?: number | null;
  profile_id: string;
  reason?: string | null;
}

export interface StrategyProfileSelectResponse {
  ai_engine?: string;
  decision_mode: string;
  message?: string;
  paper_trading_enabled?: boolean;
  reloaded?: boolean;
  status?: string;
  strategy_profile: string;
}

export interface StrategyProfilesResponse {
  active_profile: string;
  ai_engine?: string;
  custom_strategy_ids?: string[];
  decision_mode: string;
  max_portfolio_heat_pct?: number;
  max_risk_amount_usd?: number | null;
  paper_trading_enabled?: boolean;
  previous_strategy_profile?: string | null;
  profiles?: StrategyProfileSchema[];
  risk_percent_per_trade?: number;
  status?: string;
  strategies?: Record<string, unknown>;
}

export interface StrategyToggleRequest {
  enabled: boolean;
  reason?: string | null;
  strategy_id: string;
}

export interface StrategyToggleResponse {
  enabled: boolean;
  message?: string;
  reloaded?: boolean;
  status?: string;
  strategy_id: string;
}

export interface StrategyValidateRequest {
  mode?: string;
  python_code?: string | null;
  strategy_id?: string | null;
  visual_rules?: Record<string, unknown> | null;
}

export interface StrategyValidateResponse {
  compiled_code?: string | null;
  error?: string | null;
  valid: boolean;
}

export interface StructureBreakItem {
  direction: string;
  formed_at?: string | null;
  id?: number | null;
  price: number;
  time?: number | null;
  type: string;
}

export interface SystemLogLineItem {
  level?: string;
  line?: string;
}

export interface SystemLogsResponse {
  available_files?: string[];
  file?: string | null;
  lines?: SystemLogLineItem[];
  min_level?: string | null;
  total_lines?: number;
}

export interface TaskRolePatchRequest {
  fallback_1?: string | null;
  fallback_2?: string | null;
  fallback_3?: string | null;
  fallbacks?: string[] | null;
  max_cost_per_call?: number | null;
  max_tokens?: number | null;
  per_model_timeout_seconds?: number | null;
  primary?: string | null;
  provider?: string | Record<string, unknown> | null;
  reason?: string | null;
  temperature?: number | null;
  thinking?: unknown | null;
  thinking_budget?: number | null;
}

export interface TaskRoleUpdateResponse {
  config?: Record<string, unknown>;
  message?: string;
  reloaded?: boolean;
  resolved_from?: string | null;
  role: string;
  status?: string;
  tier_models?: Record<string, string>;
}

export interface TechnicalIndicatorsResponse {
  indicators?: Record<string, unknown>;
  symbol: string;
  timeframe: string;
  timestamp: string;
  total_indicators?: number;
}

export interface TimesFMConeItem {
  drift?: number;
  generated_at?: string | null;
  horizon_hours?: number | null;
  horizon_steps?: number;
  quantiles?: TimesFMQuantiles | null;
  reachability_envelope?: unknown[];
}

export interface TimesFMQuantiles {
  q10?: number[];
  q50?: number[];
  q90?: number[];
}

export interface TokenCyclesResponse {
  avg_cost_per_turn_usd?: number;
  cycles?: Record<string, unknown>[];
  items?: Record<string, unknown>[];
  total_cost_usd?: number;
  total_cycles?: number;
  total_turns?: number;
}

export interface TokenPerTurnCostResponse {
  avg_cost_per_turn_usd?: number;
  cycle_count?: number;
  time_window_hours?: number;
  total_cost_usd?: number;
  total_turns?: number;
}

export interface TokenRecentResponse {
  items?: Record<string, unknown>[];
  total?: number;
}

export interface TokenRolesResponse {
  items?: Record<string, unknown>[];
  total_roles?: number;
}

export interface TokenSubsystemsResponse {
  items?: Record<string, unknown>[];
  total_subsystems?: number;
}

export interface TokenSummaryResponse {
  avg_latency_ms?: number;
  cache_creation_tokens?: number;
  cache_hit_rate_pct?: number;
  cached_tokens?: number;
  context_tracker?: Record<string, unknown> | null;
  error_count?: number;
  fallback_count?: number;
  input_tokens?: number;
  output_tokens?: number;
  period_hours?: number | null;
  pure_content_tokens?: number;
  rate_limit_count?: number;
  success_count?: number;
  thinking_pct_of_output?: number;
  thinking_tokens?: number;
  time_window_hours?: number;
  total_calls?: number;
  total_cost_usd?: number;
  total_tokens?: number;
}

export interface TokenSymbolsResponse {
  items?: Record<string, unknown>[];
  total_symbols?: number;
}

export interface ToolLatenciesResponse {
  tools?: Record<string, unknown>[];
  total_tool_calls?: number;
}

export interface TraceSearchResponse {
  count?: number;
  spans?: Record<string, unknown>[];
}

export interface TraceTreeResponse {
  roots?: Record<string, unknown>[];
  trace_id: string;
}

export interface TracesResponse {
  spans?: Record<string, unknown>[];
  total?: number;
}

export interface TradeHistoryItem {
  analysis_id?: number | null;
  closed_at?: string | null;
  decision_source?: string | null;
  direction: string;
  entry_price?: number | null;
  exit_price?: number | null;
  exit_reason?: string | null;
  holding_hours?: number | null;
  id: string;
  mae_pips?: number | null;
  mfe_pips?: number | null;
  mode: string;
  opened_at?: string | null;
  pnl_pct?: number | null;
  pnl_usd?: number | null;
  record_type: string;
  reflection_id?: number | null;
  sl?: number | null;
  slippage_pips?: number | null;
  source_category: string;
  strategy_id?: string | null;
  symbol: string;
  ticket?: number | null;
  tp?: number | null;
  volume?: number | null;
}

export interface TradeHistoryResponse {
  items?: TradeHistoryItem[];
  limit?: number;
  offset?: number;
  total?: number;
}

export interface TradeTriggerItem {
  asset_analysis_id?: number | null;
  condition?: unknown | null;
  created_at?: string | null;
  fired_at?: string | null;
  id: number;
  status: string;
  trigger_type: string;
}

export interface TradeTriggersResponse {
  items?: TradeTriggerItem[];
  total?: number;
}

/** Request to save onboarding risk profile and `TRADING_SOUL.md` preferences. */
export interface TraderProfileRequest {
  notes?: string;
  risk_per_trade_pct: number;
  risk_preset: "conservative" | "balanced" | "growth";
  trading_style: string;
}

export interface TradingActionResponse {
  cleared?: string[] | null;
  closed_count?: number | null;
  entry_price?: number | null;
  executed?: boolean | null;
  execution?: Record<string, unknown> | null;
  failed_count?: number | null;
  forced?: boolean | null;
  id?: number | null;
  injected_at?: string | null;
  liquidation?: unknown | null;
  message?: string | null;
  mode?: string | null;
  result?: unknown | null;
  status: string;
  symbol?: string | null;
  ticket?: number | null;
  triggered_at?: string | null;
  type?: string | null;
  volume?: number | null;
}

export interface TrailingOverrideRequest {
  atr_multiplier?: number | null;
  breakeven_atr_multiple?: number | null;
  breakeven_pips?: number | null;
  enabled?: boolean;
  reset_to_default?: boolean;
  trail_atr_multiple?: number | null;
  trailing_pips?: number | null;
}

export interface TrajectoriesResponse {
  total?: number;
  trajectories?: Record<string, unknown>[];
}

export interface TriggerCycleRequest {
  context?: string | null;
  forced?: boolean;
  reason?: string;
  symbol?: string | null;
}

/** Request to configure LAN TLS, Tailscale Serve, or Cloudflare Named Tunnel token. */
export interface TunnelConfigureRequest {
  cloudflare_tunnel_token?: string | null;
  enable_lan_tls?: boolean | null;
  enable_tailscale_serve?: boolean | null;
}

/** Current status across local pinned TLS, Tailscale, and Cloudflare transports. */
export interface TunnelStatusResponse {
  cloudflare_enabled?: boolean;
  cloudflare_url?: string | null;
  lan_cert_pin?: string | null;
  lan_enabled?: boolean;
  lan_network_profile?: "private" | "public" | "unknown";
  lan_url?: string | null;
  tailscale_connected?: boolean;
  tailscale_https_url?: string | null;
  tailscale_installed?: boolean;
  tailscale_ip?: string | null;
}

export interface TwitterFeedItem {
  content: string;
  currency_tags?: string | null;
  fetched_at?: string | null;
  handle: string;
  id: number;
  impact?: string | null;
  is_pinned?: boolean;
  is_repost?: boolean;
  media_urls?: string[];
  published_at?: string | null;
  retweet_context?: string | null;
  sentiment?: string | null;
  title: string;
  tweet_id?: string | null;
  url?: string | null;
}

export interface TwitterFeedResponse {
  handles?: string[];
  items?: TwitterFeedItem[];
  limit?: number;
  offset?: number;
  session_health: TwitterSessionHealth;
  total?: number;
}

export interface TwitterSessionHealth {
  active_sessions?: number;
  masked_sessions?: string[];
  quarantined_sessions?: number;
  status: string;
  total_sessions?: number;
}

export interface UiPreferencesPayload {
  active_tab?: string;
  chart_timeframe?: "M1" | "M5" | "M15" | "M30" | "H1" | "H4" | "D1" | "W1" | "MN1";
  indicators?: string[];
  selected_symbol?: string | null;
  theme?: "light" | "dark";
  updated_at?: string | null;
}

export interface UiPreferencesResponse {
  preferences: UiPreferencesPayload;
  status?: string;
  ws_dispatched?: number;
}

export interface UiPreferencesUpdateRequest {
  active_tab?: string | null;
  chart_timeframe?: "M1" | "M5" | "M15" | "M30" | "H1" | "H4" | "D1" | "W1" | "MN1" | null;
  indicators?: string[] | null;
  selected_symbol?: string | null;
  theme?: "light" | "dark" | null;
}

export interface UnifiedSignalItem {
  arbitration_reason?: string | null;
  confidence?: number | null;
  confluence_score?: number | null;
  decision: string;
  decision_source?: string | null;
  dossier_id: number;
  entry_price?: number | null;
  execution_notes?: string | null;
  execution_status?: string | null;
  generated_at?: string | null;
  market_regime?: string | null;
  mt5_signal?: Record<string, unknown> | null;
  quant_scorecard?: Record<string, unknown> | null;
  rationale?: string | null;
  signal_category: string;
  signal_subtype: string;
  source_strategy_id?: string | null;
  stop_loss?: number | null;
  symbol: string;
  take_profit?: number | null;
  trigger?: Record<string, unknown> | null;
}

export interface UnifiedSignalsResponse {
  ai_signals?: UnifiedSignalItem[];
  concordant_signals?: UnifiedSignalItem[];
  quant_signals?: UnifiedSignalItem[];
  summary: UnifiedSignalsSummary;
}

export interface UnifiedSignalsSummary {
  ai_total?: number;
  concordant_total?: number;
  mt5_executed_total?: number;
  quant_suppressed_or_held?: number;
  quant_total?: number;
  standalone_mt5_count?: number;
}

/** Request to run deterministic Trial (SQLite) to Full (PostgreSQL 16) upgrade. */
export interface UpgradeTierRequest {
  dry_run?: boolean;
  target_database_url?: string | null;
}

/** Deterministic verification summary for Trial-to-Full database migration. */
export interface UpgradeTierResponse {
  backup_path?: string;
  backup_sha256?: string;
  rows_migrated?: number;
  sequences_reset?: number;
  tables_migrated?: number;
  tsvectors_recomputed?: number;
  upgraded?: boolean;
  warnings?: string[];
}

export interface UploadRefResponse {
  bytes_total: number;
  extracted_text?: string | null;
  filename?: string | null;
  height: number;
  kind?: "image" | "document";
  locator: string;
  meta_label?: string | null;
  mime_type: string;
  sha256: string;
  upload_id: string;
  width: number;
}

export interface ValidationError {
  ctx?: Record<string, unknown>;
  input?: unknown;
  loc: Array<string | number>;
  msg: string;
  type: string;
}

export interface VixDataPoint {
  close?: number | null;
  date?: string | null;
}

export interface VolumeProfileLevels {
  poc: number;
  vah: number;
  val: number;
}

export interface WebhookIngressResponse {
  event_id?: string | null;
  message?: string;
  result: string;
  signal?: WebhookSignalSummary | null;
  status: string;
}

export interface WebhookSignalSummary {
  direction?: string | null;
  price?: number | null;
  sl?: number | null;
  symbol?: string | null;
  tp?: number | null;
  volume?: number | null;
}

export interface WsTicketResponse {
  expires_in_seconds?: number;
  status?: string;
  ticket: string;
  web_pty_enabled?: boolean;
}

export interface YieldsResponse {
  global_bonds?: Record<string, unknown>[];
  is_inverted?: boolean;
  spread_2s10s?: number | null;
  treasury_yields?: Record<string, unknown>[];
}

/** Complete Operation Contracts (Request, Query, Path Params, Response) */
export interface ApiOperations {
  'POST /api/v1/actions/approve-trade/{trade_id}': {
    params: {
      trade_id: number;
    };
    response: TradingActionResponse;
  };
  'POST /api/v1/actions/bulk-breakeven': {
    request: BulkBreakevenRequest;
    response: TradingActionResponse;
  };
  'POST /api/v1/actions/close-batch': {
    request: BatchCloseRequest;
    response: TradingActionResponse;
  };
  'POST /api/v1/actions/close-position': {
    request: ClosePositionRequest;
    response: TradingActionResponse;
  };
  'POST /api/v1/actions/emergency-kill': {
    response: TradingActionResponse;
  };
  'POST /api/v1/actions/kill-symbol/{symbol}': {
    params: {
      symbol: string;
    };
    response: TradingActionResponse;
  };
  'POST /api/v1/actions/override-risk': {
    request: OverrideRiskRequest;
    response: RiskOverrideResponse;
  };
  'POST /api/v1/actions/pause': {
    response: TradingActionResponse;
  };
  'POST /api/v1/actions/pause-trading': {
    response: TradingActionResponse;
  };
  'POST /api/v1/actions/resume': {
    response: TradingActionResponse;
  };
  'POST /api/v1/actions/resume-trading': {
    response: TradingActionResponse;
  };
  'POST /api/v1/actions/shutdown': {
    response: ActionStatusResponse;
  };
  'POST /api/v1/actions/steer': {
    request: SteerRequest;
    response: TradingActionResponse;
  };
  'POST /api/v1/actions/trigger-cycle': {
    request: TriggerCycleRequest | null;
    response: TradingActionResponse;
  };
  'POST /api/v1/actions/unsuspend': {
    response: TradingActionResponse;
  };
  'GET /api/v1/activity': {
    query?: {
      category?: string | null;
      limit?: number;
      offset?: number;
    };
    response: ActivityLogItem[];
  };
  'POST /api/v1/agents/groups/{group_id}/chat': {
    params: {
      group_id: string;
    };
    request: AgentGroupChatRequest;
    response: AgentGroupChatResponse;
  };
  'DELETE /api/v1/agents/groups/{group_id}/interrupt': {
    params: {
      group_id: string;
    };
    response: AgentInterruptClearResponse;
  };
  'POST /api/v1/agents/groups/{group_id}/interrupt': {
    params: {
      group_id: string;
    };
    request: AgentInterruptRequest | null;
    response: AgentInterruptResponse;
  };
  'GET /api/v1/agents/groups/{group_id}/messages': {
    params: {
      group_id: string;
    };
    query?: {
      before_id?: number | null;
      limit?: number;
    };
    response: AgentGroupMessagesResponse;
  };
  'GET /api/v1/agents/groups/{group_id}/reports': {
    params: {
      group_id: string;
    };
    query?: {
      limit?: number;
    };
    response: AgentTaskReportsResponse;
  };
  'GET /api/v1/agents/hierarchy': {
    response: AgentHierarchyResponse;
  };
  'GET /api/v1/analysis': {
    query?: {
      limit?: number;
      symbol?: string | null;
    };
    response: AnalysisItem[];
  };
  'GET /api/v1/analysis-quality-realtime': {
    response: AnalysisQualityRealtimeResponse;
  };
  'GET /api/v1/analysis/decision-dossier/{analysis_id}': {
    params: {
      analysis_id: string;
    };
    query?: {
      ticket?: number | null;
    };
    response: DecisionDossierResponse;
  };
  'GET /api/v1/antigravity/profiles': {
    response: AntigravityProfilesResponse;
  };
  'POST /api/v1/auth/local-session': {
    response: LocalSessionResponse;
  };
  'GET /api/v1/auth/status': {
    response: AuthStatusResponse;
  };
  'GET /api/v1/backtest/indicators': {
    response: IndicatorCatalogResponse;
  };
  'POST /api/v1/backtest/run': {
    request: BacktestRunRequest;
    response: BacktestTriggerResponse;
  };
  'GET /api/v1/backtest/runs': {
    query?: {
      limit?: number;
      offset?: number;
    };
    response: BacktestRunsResponse;
  };
  'GET /api/v1/backtest/runs/{run_id}': {
    params: {
      run_id: number;
    };
    query?: {
      limit?: number | null;
      offset?: number;
    };
    response: BacktestRunDetailsResponse;
  };
  'GET /api/v1/backtest/runs/{run_id}/analytics': {
    params: {
      run_id: number;
    };
    response: CustomBacktestAnalyticsResponse;
  };
  'GET /api/v1/backtest/strategies': {
    query?: {
      active_only?: boolean;
    };
    response: CustomStrategiesListResponse;
  };
  'POST /api/v1/backtest/strategies': {
    request: CustomStrategyUpsertRequest;
    response: CustomStrategyMutationResponse;
  };
  'POST /api/v1/backtest/strategies/ai-draft': {
    request: StrategyAiDraftRequest;
    response: StrategyAiDraftResponse;
  };
  'POST /api/v1/backtest/strategies/validate': {
    request: StrategyValidateRequest;
    response: StrategyValidateResponse;
  };
  'DELETE /api/v1/backtest/strategies/{strategy_id}': {
    params: {
      strategy_id: string;
    };
    response: CustomStrategyDeleteResponse;
  };
  'GET /api/v1/backtest/strategies/{strategy_id}': {
    params: {
      strategy_id: string;
    };
    response: CustomStrategyItem;
  };
  'PUT /api/v1/backtest/strategies/{strategy_id}': {
    params: {
      strategy_id: string;
    };
    request: CustomStrategyUpsertRequest;
    response: CustomStrategyMutationResponse;
  };
  'POST /api/v1/backtest/strategies/{strategy_id}/export-python': {
    params: {
      strategy_id: string;
    };
    response: StrategyValidateResponse;
  };
  'POST /api/v1/benchmark/apply-winner': {
    request: BenchmarkApplyWinnerRequest;
    response: TaskRoleUpdateResponse;
  };
  'GET /api/v1/benchmark/compare': {
    query: {
      limit?: number;
      task_id: string;
    };
    response: BenchmarkCompareResponse;
  };
  'GET /api/v1/benchmark/leaderboard': {
    query?: {
      run_id?: number | null;
    };
    response: BenchmarkLeaderboardResponse;
  };
  'GET /api/v1/benchmark/models': {
    response: BenchmarkModelsResponse;
  };
  'GET /api/v1/benchmark/quadrant/{run_id}': {
    params: {
      run_id: number;
    };
    response: BenchmarkQuadrantResponse;
  };
  'POST /api/v1/benchmark/run': {
    request: BenchmarkRunRequest;
    response: BenchmarkTriggerResponse;
  };
  'GET /api/v1/benchmark/runs': {
    query?: {
      limit?: number;
      offset?: number;
    };
    response: BenchmarkRunsResponse;
  };
  'GET /api/v1/benchmark/runs/{run_id}': {
    params: {
      run_id: number;
    };
    response: BenchmarkRunDetailResponse;
  };
  'GET /api/v1/benchmark/tasks': {
    response: BenchmarkTasksResponse;
  };
  'GET /api/v1/brief': {
    response: BriefResponse;
  };
  'POST /api/v1/brief/refresh': {
    response: BriefRefreshResponse;
  };
  'GET /api/v1/briefs': {
    query?: {
      limit?: number;
    };
    response: BriefHistoryResponse;
  };
  'GET /api/v1/calendar/events': {
    query?: {
      currency?: string | null;
      days_ahead?: number;
      impact?: string | null;
      limit?: number;
    };
    response: CalendarEventItem[];
  };
  'GET /api/v1/calendar/upcoming': {
    response: CalendarEventItem[];
  };
  'GET /api/v1/config/budget-and-limits': {
    response: BudgetAndLimitsResponse;
  };
  'PUT /api/v1/config/budget-and-limits': {
    request: BudgetAndLimitsUpdateRequest;
    response: BudgetAndLimitsResponse;
  };
  'POST /api/v1/config/budget/clear-pause': {
    request: BudgetClearPauseRequest | null;
    response: ActionStatusResponse;
  };
  'GET /api/v1/config/models': {
    query?: {
      provider?: string | null;
      q?: string | null;
      status?: string | null;
      tag?: string | null;
    };
    response: ModelCatalogResponse;
  };
  'POST /api/v1/config/models': {
    request: CustomModelCreateRequest;
    response: ModelCatalogMutationResponse;
  };
  'POST /api/v1/config/models/discover': {
    request: ModelDiscoverTriggerRequest | null;
    response: ModelDiscoveryResponse;
  };
  'GET /api/v1/config/models/discovery': {
    response: ModelDiscoveryResponse;
  };
  'POST /api/v1/config/models/import': {
    request: ModelImportRequest;
    response: ModelImportResponse;
  };
  'POST /api/v1/config/models/test': {
    request: ModelTestRequest;
    response: ModelTestResponse;
  };
  'DELETE /api/v1/config/models/{model_id}': {
    params: {
      model_id: string;
    };
    query?: {
      replace_with?: string | null;
    };
    response: ModelCatalogMutationResponse;
  };
  'PUT /api/v1/config/models/{model_id}': {
    params: {
      model_id: string;
    };
    request: ModelUpdateRequest;
    response: ModelCatalogMutationResponse;
  };
  'GET /api/v1/config/plugins/schemas': {
    response: Record<string, unknown>;
  };
  'GET /api/v1/config/plugins/{plugin_id}/schema': {
    params: {
      plugin_id: string;
    };
    response: Record<string, unknown>;
  };
  'GET /api/v1/config/providers': {
    query?: {
      include_disabled?: boolean;
    };
    response: ProviderListResponse;
  };
  'POST /api/v1/config/providers': {
    request: ProviderUpsertRequest;
    response: ProviderMutationResponse;
  };
  'DELETE /api/v1/config/providers/{provider_id}': {
    params: {
      provider_id: string;
    };
    query?: {
      force_cascade?: boolean;
    };
    response: ProviderMutationResponse;
  };
  'GET /api/v1/config/providers/{provider_id}': {
    params: {
      provider_id: string;
    };
    response: ProviderDetailResponse;
  };
  'PUT /api/v1/config/providers/{provider_id}': {
    params: {
      provider_id: string;
    };
    request: ProviderUpsertRequest;
    response: ProviderMutationResponse;
  };
  'POST /api/v1/config/providers/{provider_id}/test': {
    params: {
      provider_id: string;
    };
    request: ProviderProbeRequest | null;
    response: ProviderProbeResponse;
  };
  'GET /api/v1/config/schema': {
    response: Record<string, unknown>;
  };
  'GET /api/v1/config/settings': {
    response: ConfigSettingsResponse;
  };
  'PUT /api/v1/config/settings': {
    request: ConfigUpdateRequest;
    response: ConfigUpdateResponse;
  };
  'POST /api/v1/config/strategy-profile': {
    request: StrategyProfileSelectRequest;
    response: StrategyProfileSelectResponse;
  };
  'POST /api/v1/config/strategy-profile/rollback': {
    response: StrategyProfileRollbackResponse;
  };
  'GET /api/v1/config/strategy-profiles': {
    response: StrategyProfilesResponse;
  };
  'POST /api/v1/config/strategy-toggle': {
    request: StrategyToggleRequest;
    response: StrategyToggleResponse;
  };
  'PATCH /api/v1/config/task-roles/{role}': {
    params: {
      role: string;
    };
    request: TaskRolePatchRequest;
    response: TaskRoleUpdateResponse;
  };
  'GET /api/v1/config/ui-preferences': {
    response: UiPreferencesResponse;
  };
  'PUT /api/v1/config/ui-preferences': {
    request: UiPreferencesUpdateRequest;
    response: UiPreferencesResponse;
  };
  'GET /api/v1/credentials/env': {
    response: CredentialEnvListResponse;
  };
  'PUT /api/v1/credentials/env': {
    request: CredentialEnvUpdateRequest;
    response: CredentialEnvMutationResponse;
  };
  'DELETE /api/v1/credentials/env/{key}': {
    params: {
      key: string;
    };
    response: CredentialEnvMutationResponse;
  };
  'GET /api/v1/credentials/sessions': {
    response: CookieSessionsListResponse;
  };
  'POST /api/v1/credentials/sessions': {
    request: CookieSessionUploadRequest;
    response: CookieSessionActionResponse;
  };
  'POST /api/v1/credentials/sessions/clear-quarantine': {
    query?: {
      name?: string | null;
    };
    response: CookieSessionActionResponse;
  };
  'DELETE /api/v1/credentials/sessions/{name}': {
    params: {
      name: string;
    };
    response: CookieSessionActionResponse;
  };
  'POST /api/v1/credentials/sessions/{name}/test': {
    params: {
      name: string;
    };
    response: CookieSessionTestResponse;
  };
  'GET /api/v1/debate-outcomes': {
    query?: {
      limit?: number;
    };
    response: DebateOutcomesResponse;
  };
  'GET /api/v1/decision-distribution': {
    response: Record<string, DecisionDistributionSymbolStats>;
  };
  'GET /api/v1/edge-metrics': {
    response: EdgeMetricsResponse;
  };
  'GET /api/v1/factor-analysis': {
    response: FactorAnalysisResponse;
  };
  'POST /api/v1/harness/cycle': {
    request: HarnessCycleRequest | null;
    response: HarnessCycleResponse;
  };
  'GET /api/v1/harness/library': {
    response: HarnessLibraryResponse;
  };
  'GET /api/v1/harness/tree': {
    response: HarnessTreeResponse;
  };
  'GET /api/v1/health': {
    response: HealthStatusResponse;
  };
  'GET /api/v1/health/diagnostics': {
    response: HealthStatusResponse;
  };
  'POST /api/v1/kill': {
    response: TradingActionResponse;
  };
  'GET /api/v1/llm-quota': {
    response: LLMQuotaResponse;
  };
  'GET /api/v1/market/candles/{symbol}': {
    params: {
      symbol: string;
    };
    query?: {
      count?: number;
      timeframe?: string;
    };
    response: MarketCandlesResponse;
  };
  'GET /api/v1/market/chart-config': {
    response: ChartConfigBundleResponse;
  };
  'PUT /api/v1/market/chart-config': {
    request: ChartConfigSaveRequest;
    response: ChartConfigSaveResponse;
  };
  'DELETE /api/v1/market/chart-config/{symbol}': {
    params: {
      symbol: string;
    };
    response: ChartConfigDeleteResponse;
  };
  'GET /api/v1/market/chart-workspace/{symbol}': {
    params: {
      symbol: string;
    };
    query?: {
      count?: number;
      timeframe?: string | null;
    };
    response: ChartWorkspaceResponse;
  };
  'GET /api/v1/market/cot': {
    query?: {
      limit?: number;
      market_code?: string | null;
    };
    response: COTReportItem[];
  };
  'GET /api/v1/market/custom-indicators': {
    query?: {
      active_only?: boolean;
    };
    response: CustomIndicatorListResponse;
  };
  'POST /api/v1/market/custom-indicators': {
    request: CustomIndicatorUpsertRequest;
    response: CustomIndicatorMutationResponse;
  };
  'POST /api/v1/market/custom-indicators/validate': {
    request: CustomIndicatorValidateRequest;
    response: CustomIndicatorValidateResponse;
  };
  'DELETE /api/v1/market/custom-indicators/{indicator_id}': {
    params: {
      indicator_id: string;
    };
    response: CustomIndicatorDeleteResponse;
  };
  'GET /api/v1/market/custom-indicators/{indicator_id}': {
    params: {
      indicator_id: string;
    };
    response: CustomIndicatorItem;
  };
  'PUT /api/v1/market/custom-indicators/{indicator_id}': {
    params: {
      indicator_id: string;
    };
    request: CustomIndicatorUpsertRequest;
    response: CustomIndicatorMutationResponse;
  };
  'GET /api/v1/market/custom-indicators/{indicator_id}/export-mql5': {
    params: {
      indicator_id: string;
    };
    response: CustomIndicatorExportMql5Response;
  };
  'DELETE /api/v1/market/drawings/{drawing_id}': {
    params: {
      drawing_id: string;
    };
    response: ChartDrawingMutationResponse;
  };
  'PUT /api/v1/market/drawings/{drawing_id}': {
    params: {
      drawing_id: string;
    };
    request: ChartDrawingUpdateRequest;
    response: ChartDrawingMutationResponse;
  };
  'GET /api/v1/market/drawings/{symbol}': {
    params: {
      symbol: string;
    };
    query?: {
      timeframe?: string | null;
    };
    response: ChartDrawingListResponse;
  };
  'POST /api/v1/market/drawings/{symbol}': {
    params: {
      symbol: string;
    };
    request: ChartDrawingCreateRequest;
    response: ChartDrawingMutationResponse;
  };
  'GET /api/v1/market/fear-greed': {
    response: FearGreedResponse;
  };
  'GET /api/v1/market/fedwatch': {
    response: FedWatchResponse;
  };
  'GET /api/v1/market/indicators/{symbol}': {
    params: {
      symbol: string;
    };
    query?: {
      timeframe?: string;
    };
    response: TechnicalIndicatorsResponse;
  };
  'GET /api/v1/market/sentiment-composite': {
    response: SentimentCompositeResponse;
  };
  'GET /api/v1/market/structure/{symbol}': {
    params: {
      symbol: string;
    };
    query?: {
      timeframe?: string;
    };
    response: MarketStructureResponse;
  };
  'GET /api/v1/market/yields': {
    response: YieldsResponse;
  };
  'GET /api/v1/mcp/clients': {
    response: McpClientsListResponse;
  };
  'POST /api/v1/mcp/clients': {
    request: McpClientServerUpsertRequest;
    response: McpClientMutationResponse;
  };
  'DELETE /api/v1/mcp/clients/{name}': {
    params: {
      name: string;
    };
    response: McpClientMutationResponse;
  };
  'PUT /api/v1/mcp/clients/{name}': {
    params: {
      name: string;
    };
    request: McpClientServerUpsertRequest;
    response: McpClientMutationResponse;
  };
  'POST /api/v1/mcp/clients/{name}/test': {
    params: {
      name: string;
    };
    response: McpClientTestResponse;
  };
  'POST /api/v1/mcp/messages': {
    query?: {
      sessionId?: string | null;
    };
    response: McpMessageResponse;
  };
  'GET /api/v1/mcp/sse': {
    response: unknown;
  };
  'GET /api/v1/mcp/tools': {
    response: McpToolsResponse;
  };
  'GET /api/v1/memory/agents/{agent_id}': {
    params: {
      agent_id: string;
    };
    query?: {
      category?: string | null;
      include_inactive?: boolean;
    };
    response: AgentMemoriesResponse;
  };
  'POST /api/v1/memory/agents/{agent_id}': {
    params: {
      agent_id: string;
    };
    request: AgentMemoryUpsertRequest;
    response: AgentMemoryMutationResponse;
  };
  'DELETE /api/v1/memory/agents/{agent_id}/{memory_id}': {
    params: {
      agent_id: string;
      memory_id: number;
    };
    response: AgentMemoryMutationResponse;
  };
  'PUT /api/v1/memory/agents/{agent_id}/{memory_id}': {
    params: {
      agent_id: string;
      memory_id: number;
    };
    request: AgentMemoryUpdateRequest;
    response: AgentMemoryMutationResponse;
  };
  'GET /api/v1/memory/core-layers': {
    query?: {
      chronicle_limit?: number;
    };
    response: CoreMemoryLayersResponse;
  };
  'GET /api/v1/memory/lessons': {
    query?: {
      limit?: number;
      status?: string | null;
      symbol?: string | null;
    };
    response: CandidateLessonItem[];
  };
  'GET /api/v1/memory/playbooks': {
    query?: {
      limit?: number;
    };
    response: PlaybookRuleItem[];
  };
  'GET /api/v1/memory/playbooks/{name}/history': {
    params: {
      name: string;
    };
    response: PlaybookHistoryEntry[];
  };
  'POST /api/v1/memory/playbooks/{name}/rollback': {
    params: {
      name: string;
    };
    request: PlaybookRollbackRequest | null;
    response: PlaybookRollbackResponse;
  };
  'GET /api/v1/memory/reflections': {
    query?: {
      limit?: number;
      profitable_only?: boolean | null;
      search?: string | null;
      symbol?: string | null;
      whatif_only?: boolean | null;
    };
    response: DecisionReflectionItem[];
  };
  'POST /api/v1/memory/search': {
    request: MemorySearchRequest;
    response: MemorySearchResponse;
  };
  'GET /api/v1/metrics': {
    response: string;
  };
  'GET /api/v1/missions': {
    query?: {
      limit?: number;
      status?: string | null;
    };
    response: MissionListResponse;
  };
  'GET /api/v1/missions/{mission_id}': {
    params: {
      mission_id: string;
    };
    response: MissionDetailResponse;
  };
  'POST /api/v1/missions/{mission_id}/approve-profile': {
    params: {
      mission_id: string;
    };
    request: MissionApprovalActionRequest;
    response: MissionApprovalActionResponse;
  };
  'POST /api/v1/missions/{mission_id}/cancel': {
    params: {
      mission_id: string;
    };
    response: MissionActionResponse;
  };
  'GET /api/v1/missions/{mission_id}/deliverables': {
    params: {
      mission_id: string;
    };
    response: MissionDeliverablesResponse;
  };
  'POST /api/v1/missions/{mission_id}/extend': {
    params: {
      mission_id: string;
    };
    request: MissionExtendRequest;
    response: MissionActionResponse;
  };
  'POST /api/v1/missions/{mission_id}/pause': {
    params: {
      mission_id: string;
    };
    response: MissionActionResponse;
  };
  'POST /api/v1/missions/{mission_id}/reject-profile': {
    params: {
      mission_id: string;
    };
    request: MissionApprovalActionRequest;
    response: MissionApprovalActionResponse;
  };
  'POST /api/v1/missions/{mission_id}/resume': {
    params: {
      mission_id: string;
    };
    response: MissionActionResponse;
  };
  'POST /api/v1/missions/{mission_id}/steer': {
    params: {
      mission_id: string;
    };
    request: MissionSteerRequest;
    response: MissionSteerResponse;
  };
  'GET /api/v1/news/classified': {
    query?: {
      hours?: number;
      impact?: string | null;
      limit?: number;
      sentiment?: string | null;
      symbol?: string | null;
    };
    response: ClassifiedNewsItem[];
  };
  'GET /api/v1/news/feed': {
    query?: {
      exclude_twitter?: boolean;
      hours?: number;
      impact?: string | null;
      limit?: number;
      offset?: number;
      search?: string | null;
      sentiment?: string | null;
      source?: string | null;
      symbol?: string | null;
    };
    response: NewsFeedResponse;
  };
  'GET /api/v1/news/sentiment': {
    response: AggregatedSentimentResponse;
  };
  'POST /api/v1/news/{news_id}/fetch-full': {
    params: {
      news_id: number;
    };
    query?: {
      force?: boolean;
    };
    response: NewsFetchFullResponse;
  };
  'GET /api/v1/observability/cycles/{cycle_id}/feedback': {
    params: {
      cycle_id: string;
    };
    response: OperatorFeedbackListResponse;
  };
  'POST /api/v1/observability/cycles/{cycle_id}/feedback': {
    params: {
      cycle_id: string;
    };
    request: OperatorFeedbackRequest;
    response: OperatorFeedbackSubmitResponse;
  };
  'GET /api/v1/observability/cycles/{cycle_id}/lineage': {
    params: {
      cycle_id: string;
    };
    query?: {
      target_seq?: number | null;
    };
    response: CycleLineageResponse;
  };
  'GET /api/v1/observability/decision-quality': {
    query?: {
      days_back?: number;
      symbol?: string | null;
    };
    response: DecisionQualityTelemetryResponse;
  };
  'GET /api/v1/observability/graph-state': {
    query?: {
      cycle_id?: string | null;
      symbol?: string | null;
    };
    response: GraphStateResponse;
  };
  'GET /api/v1/observability/playbook-tree': {
    response: PlaybookTreeResponse;
  };
  'GET /api/v1/observability/prompt-cache-metrics': {
    query?: {
      limit?: number;
    };
    response: PromptCacheMetricsResponse;
  };
  'GET /api/v1/observability/tool-latencies': {
    response: ToolLatenciesResponse;
  };
  'GET /api/v1/observability/trajectories': {
    query?: {
      limit?: number;
    };
    response: TrajectoriesResponse;
  };
  'POST /api/v1/onboarding/complete': {
    request: CompleteOnboardingRequest;
    response: OnboardingCompleteResponse;
  };
  'POST /api/v1/onboarding/install-ea': {
    request: InstallEaRequest;
    response: EaInstallResponse;
  };
  'GET /api/v1/onboarding/mt5-terminals': {
    response: Mt5TerminalsResponse;
  };
  'POST /api/v1/onboarding/probe-llm': {
    request: ProbeLlmRequest;
    response: ProbeResultResponse;
  };
  'POST /api/v1/onboarding/probe-mt5': {
    request: ProbeMt5Request;
    response: Mt5ProbeResponse;
  };
  'POST /api/v1/onboarding/probe-telegram': {
    request: ProbeTelegramRequest;
    response: ProbeResultResponse;
  };
  'GET /api/v1/onboarding/status': {
    response: OnboardingStatusResponse;
  };
  'POST /api/v1/onboarding/trader-profile': {
    request: TraderProfileRequest;
    response: ActionStatusResponse;
  };
  'POST /api/v1/onboarding/upgrade-tier': {
    request: UpgradeTierRequest;
    response: UpgradeTierResponse;
  };
  'POST /api/v1/orchestration/digest/trigger': {
    response: ExecutiveDigestResponse;
  };
  'GET /api/v1/orchestration/directives': {
    query?: {
      group_id?: string | null;
      limit?: number;
      status?: string | null;
    };
    response: AgentDirectiveListResponse;
  };
  'POST /api/v1/orchestration/directives': {
    request: AgentDirectiveCreateRequest;
    response: AgentDirectiveResponse;
  };
  'GET /api/v1/orchestration/feedback': {
    query?: {
      group_id?: string | null;
      limit?: number;
      target_role?: string | null;
    };
    response: AgentFeedbackListResponse;
  };
  'GET /api/v1/orchestration/incidents': {
    query?: {
      limit?: number;
      status?: string | null;
    };
    response: AutonomousIncidentListResponse;
  };
  'GET /api/v1/orchestration/proposals': {
    query?: {
      limit?: number;
      status?: string | null;
    };
    response: ProactiveProposalListResponse;
  };
  'POST /api/v1/orchestration/proposals/{proposal_id}/decide': {
    params: {
      proposal_id: string;
    };
    request: ProactiveProposalDecideRequest;
    response: ProactiveProposalResponse;
  };
  'GET /api/v1/orchestration/status': {
    response: OrchestrationStatusResponse;
  };
  'GET /api/v1/orders': {
    query?: {
      action?: string | null;
      limit?: number;
    };
    response: OrderLogItem[];
  };
  'GET /api/v1/orders/pending': {
    query?: {
      is_paper?: boolean | null;
      symbol?: string | null;
    };
    response: PendingOrdersResponse;
  };
  'DELETE /api/v1/orders/pending/{ticket}': {
    params: {
      ticket: string;
    };
    query?: {
      reason?: string;
    };
    response: PendingOrderMutationResponse;
  };
  'PUT /api/v1/orders/pending/{ticket}': {
    params: {
      ticket: string;
    };
    request: PendingOrderModifyRequest;
    response: PendingOrderMutationResponse;
  };
  'POST /api/v1/orders/preview': {
    request: ManualOrderPreviewRequest;
    response: ManualOrderPreviewResponse;
  };
  'POST /api/v1/orders/submit': {
    request: ManualOrderSubmitRequest;
    response: ManualOrderSubmitResponse;
  };
  'GET /api/v1/overview': {
    response: OverviewResponse;
  };
  'GET /api/v1/paper-trading': {
    response: PaperTradingStatsResponse;
  };
  'GET /api/v1/ping': {
    response: PingResponse;
  };
  'GET /api/v1/plugins': {
    response: PluginsResponse;
  };
  'GET /api/v1/plugins/': {
    response: PluginsResponse;
  };
  'GET /api/v1/plugins/catalog': {
    response: PluginCatalogResponse;
  };
  'POST /api/v1/plugins/install': {
    request: PluginInstallRequest;
    response: PluginInstallResponse;
  };
  'POST /api/v1/plugins/toggle': {
    request: PluginToggleRequest;
    response: PluginToggleResponse;
  };
  'POST /api/v1/plugins/uninstall': {
    request: PluginUninstallRequest;
    response: PluginInstallResponse;
  };
  'GET /api/v1/positions': {
    query?: {
      limit?: number;
      status?: string;
    };
    response: PositionItem[];
  };
  'POST /api/v1/positions/{ticket}/breakeven': {
    params: {
      ticket: number;
    };
    response: TradingActionResponse;
  };
  'POST /api/v1/positions/{ticket}/modify': {
    params: {
      ticket: number;
    };
    request: ModifyPositionRequest;
    response: TradingActionResponse;
  };
  'POST /api/v1/positions/{ticket}/trailing': {
    params: {
      ticket: number;
    };
    request: TrailingOverrideRequest;
    response: TradingActionResponse;
  };
  'POST /api/v1/remote/config/apply-sync': {
    request: ApplyConfigSyncRequest;
    response: ApplyConfigSyncResponse;
  };
  'POST /api/v1/remote/config/export-sync': {
    response: ConfigSyncBundleResponse;
  };
  'GET /api/v1/remote/devices': {
    response: PairedDevicesListResponse;
  };
  'POST /api/v1/remote/devices/push-token': {
    request: PushTokenRequest;
    response: ActionStatusResponse;
  };
  'DELETE /api/v1/remote/devices/{device_id}': {
    params: {
      device_id: string;
    };
    response: ActionStatusResponse;
  };
  'GET /api/v1/remote/node/execution-lease': {
    query?: {
      account_key?: string | null;
    };
    response: ExecutionLeaseStatusResponse;
  };
  'GET /api/v1/remote/node/identity': {
    response: NodeIdentityResponse;
  };
  'POST /api/v1/remote/pair/challenge': {
    query?: {
      ttl_seconds?: number;
    };
    response: PairChallengeResponse;
  };
  'POST /api/v1/remote/pair/exchange': {
    request: PairExchangeRequest;
    response: PairExchangeResponse;
  };
  'POST /api/v1/remote/tunnel/configure': {
    request: TunnelConfigureRequest;
    response: TunnelStatusResponse;
  };
  'GET /api/v1/remote/tunnel/status': {
    response: TunnelStatusResponse;
  };
  'GET /api/v1/reports/tearsheet/latest': {
    response: QuantTearsheetResponse;
  };
  'POST /api/v1/resume': {
    response: TradingActionResponse;
  };
  'GET /api/v1/risk': {
    response: RiskStateResponse;
  };
  'GET /api/v1/risk/correlation-matrix': {
    response: CorrelationMatrixResponse;
  };
  'GET /api/v1/risk/scorecard': {
    query?: {
      symbol?: string | null;
    };
    response: RiskScorecardResponse;
  };
  'GET /api/v1/sessions': {
    query?: {
      channel?: string | null;
      limit?: number;
      search?: string | null;
      source?: string | null;
    };
    response: ConversationSessionItem[];
  };
  'DELETE /api/v1/sessions/{session_id}': {
    params: {
      session_id: string;
    };
    response: SessionMutationResponse;
  };
  'PATCH /api/v1/sessions/{session_id}': {
    params: {
      session_id: string;
    };
    request: SessionRenameRequest;
    response: SessionMutationResponse;
  };
  'GET /api/v1/sessions/{session_id}/messages': {
    params: {
      session_id: string;
    };
    query?: {
      limit?: number;
    };
    response: ConversationMessageItem[];
  };
  'POST /api/v1/setup/submit': {
    response: SetupSubmitResponse;
  };
  'GET /api/v1/signals/mt5': {
    query?: {
      limit?: number;
    };
    response: MT5SignalsResponse;
  };
  'GET /api/v1/signals/unified': {
    query?: {
      limit?: number;
      symbol?: string | null;
    };
    response: UnifiedSignalsResponse;
  };
  'GET /api/v1/skills': {
    response: SkillsCatalogResponse;
  };
  'POST /api/v1/skills': {
    request: SkillCreateRequest;
    response: SkillDetailResponse;
  };
  'POST /api/v1/skills/crystallize': {
    request: CrystallizeSkillRequest | null;
    response: SkillActionResponse;
  };
  'GET /api/v1/skills/crystallized': {
    response: CrystallizedSkillsResponse;
  };
  'POST /api/v1/skills/curate': {
    response: SkillActionResponse;
  };
  'POST /api/v1/skills/{name}/deprecate': {
    params: {
      name: string;
    };
    request: DeprecateSkillRequest;
    response: SkillActionResponse;
  };
  'GET /api/v1/skills/{name}/stats': {
    params: {
      name: string;
    };
    response: SkillStatsResponse;
  };
  'DELETE /api/v1/skills/{slug}': {
    params: {
      slug: string;
    };
    response: SkillActionResponse;
  };
  'GET /api/v1/skills/{slug}': {
    params: {
      slug: string;
    };
    response: SkillDetailResponse;
  };
  'PUT /api/v1/skills/{slug}': {
    params: {
      slug: string;
    };
    request: SkillUpdateRequest;
    response: SkillDetailResponse;
  };
  'PUT /api/v1/skills/{slug}/consumers': {
    params: {
      slug: string;
    };
    request: SkillConsumersUpdateRequest;
    response: SkillConsumersResponse;
  };
  'GET /api/v1/ssvp-health': {
    response: SSVPHealthResponse;
  };
  'GET /api/v1/system/logs': {
    query?: {
      file?: string | null;
      level?: string;
      limit?: number;
    };
    response: SystemLogsResponse;
  };
  'GET /api/v1/tokens/context-tracker': {
    response: ContextTrackerResponse;
  };
  'GET /api/v1/tokens/cycles': {
    query?: {
      cycle_id?: string;
      hours?: number;
    };
    response: TokenCyclesResponse;
  };
  'GET /api/v1/tokens/per-turn-cost': {
    query?: {
      hours?: number;
    };
    response: TokenPerTurnCostResponse;
  };
  'GET /api/v1/tokens/recent': {
    query?: {
      limit?: number;
    };
    response: TokenRecentResponse;
  };
  'GET /api/v1/tokens/roles': {
    query?: {
      hours?: number;
    };
    response: TokenRolesResponse;
  };
  'GET /api/v1/tokens/subsystems': {
    query?: {
      hours?: number;
    };
    response: TokenSubsystemsResponse;
  };
  'GET /api/v1/tokens/summary': {
    query?: {
      hours?: number;
    };
    response: TokenSummaryResponse;
  };
  'GET /api/v1/tokens/symbols': {
    query?: {
      hours?: number;
    };
    response: TokenSymbolsResponse;
  };
  'GET /api/v1/traces': {
    query?: {
      cycle_id?: string | null;
      kind?: string | null;
      limit?: number;
      trace_id?: string | null;
    };
    response: TracesResponse;
  };
  'GET /api/v1/traces/cycle/{cycle_id}': {
    params: {
      cycle_id: string;
    };
    query?: {
      symbol?: string | null;
    };
    response: CycleTraceSummaryResponse;
  };
  'GET /api/v1/traces/search': {
    query?: {
      kind?: string | null;
      limit?: number;
      min_duration_ms?: number | null;
      model?: string | null;
      provider?: string | null;
      status?: string | null;
    };
    response: TraceSearchResponse;
  };
  'GET /api/v1/traces/slow-llm': {
    query?: {
      limit?: number;
      threshold_ms?: number;
    };
    response: SlowLlmResponse;
  };
  'GET /api/v1/traces/{trace_id}': {
    params: {
      trace_id: string;
    };
    response: TraceTreeResponse;
  };
  'GET /api/v1/trades/history': {
    query?: {
      date_from?: string | null;
      date_to?: string | null;
      limit?: number;
      mode?: string;
      offset?: number;
      source?: string;
      strategy_id?: string | null;
      symbol?: string | null;
    };
    response: TradeHistoryResponse;
  };
  'GET /api/v1/trades/history/export': {
    query?: {
      date_from?: string | null;
      date_to?: string | null;
      mode?: string;
      source?: string;
      strategy_id?: string | null;
      symbol?: string | null;
    };
    response: unknown;
  };
  'GET /api/v1/triggers': {
    query?: {
      limit?: number;
      status?: string | null;
    };
    response: TradeTriggersResponse;
  };
  'GET /api/v1/twitter/feed': {
    query?: {
      handle?: string | null;
      hours?: number;
      limit?: number;
      offset?: number;
      search?: string | null;
      symbol?: string | null;
    };
    response: TwitterFeedResponse;
  };
  'POST /api/v1/uploads': {
    request: Body_upload_image_api_v1_uploads_post;
    response: UploadRefResponse;
  };
  'GET /api/v1/vix': {
    query?: {
      limit?: number;
    };
    response: VixDataPoint[];
  };
  'POST /api/v1/webhooks/ingress': {
    response: WebhookIngressResponse;
  };
  'POST /api/v1/webhooks/tradingview': {
    response: WebhookIngressResponse;
  };
  'POST /api/v1/ws/ticket': {
    response: WsTicketResponse;
  };
  'GET /health': {
    response: GatewayHealthResponse;
  };
  'POST /v1/chat/completions': {
    request: ChatCompletionRequest;
    response: ChatCompletionResponse;
  };
  'GET /v1/models': {
    response: GatewayModelsResponse;
  };
  'GET /v1/status': {
    response: GatewayHealthResponse;
  };
  'POST /webhooks/ingress': {
    response: WebhookIngressResponse;
  };
  'POST /webhooks/tradingview': {
    response: WebhookIngressResponse;
  };
}

export type ApiOperationKey = keyof ApiOperations;
export type ApiRequest<K extends ApiOperationKey> = ApiOperations[K] extends { request: infer R }
  ? R
  : ApiOperations[K] extends { request?: infer R }
    ? R | undefined
    : never;
export type ApiQuery<K extends ApiOperationKey> = ApiOperations[K] extends { query: infer Q }
  ? Q
  : ApiOperations[K] extends { query?: infer Q }
    ? Q | undefined
    : never;
export type ApiPathParams<K extends ApiOperationKey> = ApiOperations[K] extends { params: infer P }
  ? P
  : never;
export type ApiResponse<K extends ApiOperationKey> = ApiOperations[K]['response'];

/** Registered API Routes and Methods (ADR-005 Compatibility Map) */
export interface ApiEndpoints {
  'POST /api/v1/actions/approve-trade/{trade_id}': {
    summary: 'Action Approve Trade';
    response: TradingActionResponse;
  };
  'POST /api/v1/actions/bulk-breakeven': {
    summary: 'Action Bulk Breakeven';
    response: TradingActionResponse;
  };
  'POST /api/v1/actions/close-batch': {
    summary: 'Action Close Batch';
    response: TradingActionResponse;
  };
  'POST /api/v1/actions/close-position': {
    summary: 'Action Close Position';
    response: TradingActionResponse;
  };
  'POST /api/v1/actions/emergency-kill': {
    summary: 'Action Emergency Kill';
    response: TradingActionResponse;
  };
  'POST /api/v1/actions/kill-symbol/{symbol}': {
    summary: 'Action Kill Symbol';
    response: TradingActionResponse;
  };
  'POST /api/v1/actions/override-risk': {
    summary: 'Action Override Risk';
    response: RiskOverrideResponse;
  };
  'POST /api/v1/actions/pause': {
    summary: 'Action Pause Trading';
    response: TradingActionResponse;
  };
  'POST /api/v1/actions/pause-trading': {
    summary: 'Action Pause Trading';
    response: TradingActionResponse;
  };
  'POST /api/v1/actions/resume': {
    summary: 'Action Resume Trading';
    response: TradingActionResponse;
  };
  'POST /api/v1/actions/resume-trading': {
    summary: 'Action Resume Trading';
    response: TradingActionResponse;
  };
  'POST /api/v1/actions/shutdown': {
    summary: 'Shutdown System';
    response: ActionStatusResponse;
  };
  'POST /api/v1/actions/steer': {
    summary: 'Action Steer';
    response: TradingActionResponse;
  };
  'POST /api/v1/actions/trigger-cycle': {
    summary: 'Action Trigger Cycle';
    response: TradingActionResponse;
  };
  'POST /api/v1/actions/unsuspend': {
    summary: 'Action Unsuspend Symbols';
    response: TradingActionResponse;
  };
  'GET /api/v1/activity': {
    summary: 'Get Activity';
    response: ActivityLogItem[];
  };
  'POST /api/v1/agents/groups/{group_id}/chat': {
    summary: 'Post Agent Group Chat';
    response: AgentGroupChatResponse;
  };
  'DELETE /api/v1/agents/groups/{group_id}/interrupt': {
    summary: 'Delete Agent Group Interrupt';
    response: AgentInterruptClearResponse;
  };
  'POST /api/v1/agents/groups/{group_id}/interrupt': {
    summary: 'Post Agent Group Interrupt';
    response: AgentInterruptResponse;
  };
  'GET /api/v1/agents/groups/{group_id}/messages': {
    summary: 'Get Agent Group Messages';
    response: AgentGroupMessagesResponse;
  };
  'GET /api/v1/agents/groups/{group_id}/reports': {
    summary: 'Get Agent Group Reports';
    response: AgentTaskReportsResponse;
  };
  'GET /api/v1/agents/hierarchy': {
    summary: 'Get Agents Hierarchy';
    response: AgentHierarchyResponse;
  };
  'GET /api/v1/analysis': {
    summary: 'Get Analysis';
    response: AnalysisItem[];
  };
  'GET /api/v1/analysis-quality-realtime': {
    summary: 'Get Analysis Quality Realtime';
    response: AnalysisQualityRealtimeResponse;
  };
  'GET /api/v1/analysis/decision-dossier/{analysis_id}': {
    summary: 'Get Decision Dossier';
    response: DecisionDossierResponse;
  };
  'GET /api/v1/antigravity/profiles': {
    summary: 'Get Antigravity Profiles';
    response: AntigravityProfilesResponse;
  };
  'POST /api/v1/auth/local-session': {
    summary: 'Create Local Admin Session';
    response: LocalSessionResponse;
  };
  'GET /api/v1/auth/status': {
    summary: 'Get Auth Status';
    response: AuthStatusResponse;
  };
  'GET /api/v1/backtest/indicators': {
    summary: 'List Backtest Indicators';
    response: IndicatorCatalogResponse;
  };
  'POST /api/v1/backtest/run': {
    summary: 'Trigger Backtest Run';
    response: BacktestTriggerResponse;
  };
  'GET /api/v1/backtest/runs': {
    summary: 'List Backtest Runs';
    response: BacktestRunsResponse;
  };
  'GET /api/v1/backtest/runs/{run_id}': {
    summary: 'Get Backtest Run Details';
    response: BacktestRunDetailsResponse;
  };
  'GET /api/v1/backtest/runs/{run_id}/analytics': {
    summary: 'Get Backtest Run Analytics';
    response: CustomBacktestAnalyticsResponse;
  };
  'GET /api/v1/backtest/strategies': {
    summary: 'List Custom Strategies';
    response: CustomStrategiesListResponse;
  };
  'POST /api/v1/backtest/strategies': {
    summary: 'Create Custom Strategy';
    response: CustomStrategyMutationResponse;
  };
  'POST /api/v1/backtest/strategies/ai-draft': {
    summary: 'Ai Draft Custom Strategy';
    response: StrategyAiDraftResponse;
  };
  'POST /api/v1/backtest/strategies/validate': {
    summary: 'Validate Custom Strategy';
    response: StrategyValidateResponse;
  };
  'DELETE /api/v1/backtest/strategies/{strategy_id}': {
    summary: 'Delete Custom Strategy';
    response: CustomStrategyDeleteResponse;
  };
  'GET /api/v1/backtest/strategies/{strategy_id}': {
    summary: 'Get Custom Strategy';
    response: CustomStrategyItem;
  };
  'PUT /api/v1/backtest/strategies/{strategy_id}': {
    summary: 'Update Custom Strategy';
    response: CustomStrategyMutationResponse;
  };
  'POST /api/v1/backtest/strategies/{strategy_id}/export-python': {
    summary: 'Export Visual Strategy To Python';
    response: StrategyValidateResponse;
  };
  'POST /api/v1/benchmark/apply-winner': {
    summary: 'Apply Benchmark Winner';
    response: TaskRoleUpdateResponse;
  };
  'GET /api/v1/benchmark/compare': {
    summary: 'Compare Task Benchmarks';
    response: BenchmarkCompareResponse;
  };
  'GET /api/v1/benchmark/leaderboard': {
    summary: 'Get Benchmark Leaderboard';
    response: BenchmarkLeaderboardResponse;
  };
  'GET /api/v1/benchmark/models': {
    summary: 'List Benchmark Models';
    response: BenchmarkModelsResponse;
  };
  'GET /api/v1/benchmark/quadrant/{run_id}': {
    summary: 'Get Benchmark Quadrant Chart Data';
    response: BenchmarkQuadrantResponse;
  };
  'POST /api/v1/benchmark/run': {
    summary: 'Trigger Benchmark Run';
    response: BenchmarkTriggerResponse;
  };
  'GET /api/v1/benchmark/runs': {
    summary: 'List Benchmark Runs';
    response: BenchmarkRunsResponse;
  };
  'GET /api/v1/benchmark/runs/{run_id}': {
    summary: 'Get Benchmark Run Detail';
    response: BenchmarkRunDetailResponse;
  };
  'GET /api/v1/benchmark/tasks': {
    summary: 'List Benchmark Tasks';
    response: BenchmarkTasksResponse;
  };
  'GET /api/v1/brief': {
    summary: 'Get Brief';
    response: BriefResponse;
  };
  'POST /api/v1/brief/refresh': {
    summary: 'Refresh Brief';
    response: BriefRefreshResponse;
  };
  'GET /api/v1/briefs': {
    summary: 'List Briefs';
    response: BriefHistoryResponse;
  };
  'GET /api/v1/calendar/events': {
    summary: 'Get Calendar Events';
    response: CalendarEventItem[];
  };
  'GET /api/v1/calendar/upcoming': {
    summary: 'Get Upcoming High Impact Events';
    response: CalendarEventItem[];
  };
  'GET /api/v1/config/budget-and-limits': {
    summary: 'Get Budget And Limits';
    response: BudgetAndLimitsResponse;
  };
  'PUT /api/v1/config/budget-and-limits': {
    summary: 'Update Budget And Limits';
    response: BudgetAndLimitsResponse;
  };
  'POST /api/v1/config/budget/clear-pause': {
    summary: 'Clear Budget Pause';
    response: ActionStatusResponse;
  };
  'GET /api/v1/config/models': {
    summary: 'List Model Catalog';
    response: ModelCatalogResponse;
  };
  'POST /api/v1/config/models': {
    summary: 'Upsert Custom Model';
    response: ModelCatalogMutationResponse;
  };
  'POST /api/v1/config/models/discover': {
    summary: 'Discover Models';
    response: ModelDiscoveryResponse;
  };
  'GET /api/v1/config/models/discovery': {
    summary: 'List Model Discovery';
    response: ModelDiscoveryResponse;
  };
  'POST /api/v1/config/models/import': {
    summary: 'Import Models';
    response: ModelImportResponse;
  };
  'POST /api/v1/config/models/test': {
    summary: 'Test Model Connection';
    response: ModelTestResponse;
  };
  'DELETE /api/v1/config/models/{model_id}': {
    summary: 'Delete Custom Model';
    response: ModelCatalogMutationResponse;
  };
  'PUT /api/v1/config/models/{model_id}': {
    summary: 'Update Custom Model';
    response: ModelCatalogMutationResponse;
  };
  'GET /api/v1/config/plugins/schemas': {
    summary: 'Get All Plugin Config Schemas';
    response: Record<string, unknown>;
  };
  'GET /api/v1/config/plugins/{plugin_id}/schema': {
    summary: 'Get Plugin Config Schema';
    response: Record<string, unknown>;
  };
  'GET /api/v1/config/providers': {
    summary: 'List Providers';
    response: ProviderListResponse;
  };
  'POST /api/v1/config/providers': {
    summary: 'Create Or Upsert Provider';
    response: ProviderMutationResponse;
  };
  'DELETE /api/v1/config/providers/{provider_id}': {
    summary: 'Delete Provider Route';
    response: ProviderMutationResponse;
  };
  'GET /api/v1/config/providers/{provider_id}': {
    summary: 'Get Provider Detail';
    response: ProviderDetailResponse;
  };
  'PUT /api/v1/config/providers/{provider_id}': {
    summary: 'Update Provider';
    response: ProviderMutationResponse;
  };
  'POST /api/v1/config/providers/{provider_id}/test': {
    summary: 'Test Provider Connection';
    response: ProviderProbeResponse;
  };
  'GET /api/v1/config/schema': {
    summary: 'Get Config Schema';
    response: Record<string, unknown>;
  };
  'GET /api/v1/config/settings': {
    summary: 'Get Config Settings';
    response: ConfigSettingsResponse;
  };
  'PUT /api/v1/config/settings': {
    summary: 'Update Config Settings';
    response: ConfigUpdateResponse;
  };
  'POST /api/v1/config/strategy-profile': {
    summary: 'Select Strategy Profile';
    response: StrategyProfileSelectResponse;
  };
  'POST /api/v1/config/strategy-profile/rollback': {
    summary: 'Rollback Strategy Profile';
    response: StrategyProfileRollbackResponse;
  };
  'GET /api/v1/config/strategy-profiles': {
    summary: 'List Strategy Profiles';
    response: StrategyProfilesResponse;
  };
  'POST /api/v1/config/strategy-toggle': {
    summary: 'Toggle Strategy State';
    response: StrategyToggleResponse;
  };
  'PATCH /api/v1/config/task-roles/{role}': {
    summary: 'Patch Task Role Config';
    response: TaskRoleUpdateResponse;
  };
  'GET /api/v1/config/ui-preferences': {
    summary: 'Get Ui Preferences';
    response: UiPreferencesResponse;
  };
  'PUT /api/v1/config/ui-preferences': {
    summary: 'Update Ui Preferences';
    response: UiPreferencesResponse;
  };
  'GET /api/v1/credentials/env': {
    summary: 'List Env Credentials';
    response: CredentialEnvListResponse;
  };
  'PUT /api/v1/credentials/env': {
    summary: 'Upsert Env Credentials';
    response: CredentialEnvMutationResponse;
  };
  'DELETE /api/v1/credentials/env/{key}': {
    summary: 'Delete Env Credential';
    response: CredentialEnvMutationResponse;
  };
  'GET /api/v1/credentials/sessions': {
    summary: 'List Cookie Sessions';
    response: CookieSessionsListResponse;
  };
  'POST /api/v1/credentials/sessions': {
    summary: 'Upload Cookie Session';
    response: CookieSessionActionResponse;
  };
  'POST /api/v1/credentials/sessions/clear-quarantine': {
    summary: 'Clear Twitter Session Quarantine';
    response: CookieSessionActionResponse;
  };
  'DELETE /api/v1/credentials/sessions/{name}': {
    summary: 'Delete Cookie Session';
    response: CookieSessionActionResponse;
  };
  'POST /api/v1/credentials/sessions/{name}/test': {
    summary: 'Test Cookie Session';
    response: CookieSessionTestResponse;
  };
  'GET /api/v1/debate-outcomes': {
    summary: 'Get Debate Outcomes';
    response: DebateOutcomesResponse;
  };
  'GET /api/v1/decision-distribution': {
    summary: 'Get Decision Distribution';
    response: Record<string, DecisionDistributionSymbolStats>;
  };
  'GET /api/v1/edge-metrics': {
    summary: 'Get Edge Metrics';
    response: EdgeMetricsResponse;
  };
  'GET /api/v1/factor-analysis': {
    summary: 'Get Factor Analysis';
    response: FactorAnalysisResponse;
  };
  'POST /api/v1/harness/cycle': {
    summary: 'Trigger Harness Cycle';
    response: HarnessCycleResponse;
  };
  'GET /api/v1/harness/library': {
    summary: 'Get Harness Library';
    response: HarnessLibraryResponse;
  };
  'GET /api/v1/harness/tree': {
    summary: 'Get Harness Tree';
    response: HarnessTreeResponse;
  };
  'GET /api/v1/health': {
    summary: 'Get Health';
    response: HealthStatusResponse;
  };
  'GET /api/v1/health/diagnostics': {
    summary: 'Get Health Diagnostics';
    response: HealthStatusResponse;
  };
  'POST /api/v1/kill': {
    summary: 'Action Emergency Kill';
    response: TradingActionResponse;
  };
  'GET /api/v1/llm-quota': {
    summary: 'Get Llm Quota';
    response: LLMQuotaResponse;
  };
  'GET /api/v1/market/candles/{symbol}': {
    summary: 'Get Market Candles';
    response: MarketCandlesResponse;
  };
  'GET /api/v1/market/chart-config': {
    summary: 'Get Chart Workspace Config Bundle';
    response: ChartConfigBundleResponse;
  };
  'PUT /api/v1/market/chart-config': {
    summary: 'Save Chart Workspace Config';
    response: ChartConfigSaveResponse;
  };
  'DELETE /api/v1/market/chart-config/{symbol}': {
    summary: 'Delete Chart Workspace Override';
    response: ChartConfigDeleteResponse;
  };
  'GET /api/v1/market/chart-workspace/{symbol}': {
    summary: 'Get Chart Workspace';
    response: ChartWorkspaceResponse;
  };
  'GET /api/v1/market/cot': {
    summary: 'Get Cot Reports';
    response: COTReportItem[];
  };
  'GET /api/v1/market/custom-indicators': {
    summary: 'List Custom Indicators';
    response: CustomIndicatorListResponse;
  };
  'POST /api/v1/market/custom-indicators': {
    summary: 'Create Custom Indicator';
    response: CustomIndicatorMutationResponse;
  };
  'POST /api/v1/market/custom-indicators/validate': {
    summary: 'Validate Custom Indicator Code';
    response: CustomIndicatorValidateResponse;
  };
  'DELETE /api/v1/market/custom-indicators/{indicator_id}': {
    summary: 'Delete Custom Indicator';
    response: CustomIndicatorDeleteResponse;
  };
  'GET /api/v1/market/custom-indicators/{indicator_id}': {
    summary: 'Get Custom Indicator';
    response: CustomIndicatorItem;
  };
  'PUT /api/v1/market/custom-indicators/{indicator_id}': {
    summary: 'Update Custom Indicator';
    response: CustomIndicatorMutationResponse;
  };
  'GET /api/v1/market/custom-indicators/{indicator_id}/export-mql5': {
    summary: 'Export Custom Indicator Mql5';
    response: CustomIndicatorExportMql5Response;
  };
  'DELETE /api/v1/market/drawings/{drawing_id}': {
    summary: 'Delete Chart Drawing';
    response: ChartDrawingMutationResponse;
  };
  'PUT /api/v1/market/drawings/{drawing_id}': {
    summary: 'Update Chart Drawing';
    response: ChartDrawingMutationResponse;
  };
  'GET /api/v1/market/drawings/{symbol}': {
    summary: 'List Chart Drawings';
    response: ChartDrawingListResponse;
  };
  'POST /api/v1/market/drawings/{symbol}': {
    summary: 'Create Chart Drawing';
    response: ChartDrawingMutationResponse;
  };
  'GET /api/v1/market/fear-greed': {
    summary: 'Get Market Fear Greed';
    response: FearGreedResponse;
  };
  'GET /api/v1/market/fedwatch': {
    summary: 'Get Market Fedwatch';
    response: FedWatchResponse;
  };
  'GET /api/v1/market/indicators/{symbol}': {
    summary: 'Get Technical Indicators Snapshot';
    response: TechnicalIndicatorsResponse;
  };
  'GET /api/v1/market/sentiment-composite': {
    summary: 'Get Market Sentiment Composite';
    response: SentimentCompositeResponse;
  };
  'GET /api/v1/market/structure/{symbol}': {
    summary: 'Get Market Structure Levels';
    response: MarketStructureResponse;
  };
  'GET /api/v1/market/yields': {
    summary: 'Get Market Yields';
    response: YieldsResponse;
  };
  'GET /api/v1/mcp/clients': {
    summary: 'List Mcp Clients';
    response: McpClientsListResponse;
  };
  'POST /api/v1/mcp/clients': {
    summary: 'Create Or Update Mcp Client';
    response: McpClientMutationResponse;
  };
  'DELETE /api/v1/mcp/clients/{name}': {
    summary: 'Delete Mcp Client';
    response: McpClientMutationResponse;
  };
  'PUT /api/v1/mcp/clients/{name}': {
    summary: 'Put Mcp Client';
    response: McpClientMutationResponse;
  };
  'POST /api/v1/mcp/clients/{name}/test': {
    summary: 'Test Mcp Client';
    response: McpClientTestResponse;
  };
  'POST /api/v1/mcp/messages': {
    summary: 'Mcp Post Message';
    response: McpMessageResponse;
  };
  'GET /api/v1/mcp/sse': {
    summary: 'Mcp Sse Endpoint';
    response: unknown;
  };
  'GET /api/v1/mcp/tools': {
    summary: 'List Mcp Tools';
    response: McpToolsResponse;
  };
  'GET /api/v1/memory/agents/{agent_id}': {
    summary: 'List Agent Memories';
    response: AgentMemoriesResponse;
  };
  'POST /api/v1/memory/agents/{agent_id}': {
    summary: 'Upsert Agent Memory';
    response: AgentMemoryMutationResponse;
  };
  'DELETE /api/v1/memory/agents/{agent_id}/{memory_id}': {
    summary: 'Delete Agent Memory';
    response: AgentMemoryMutationResponse;
  };
  'PUT /api/v1/memory/agents/{agent_id}/{memory_id}': {
    summary: 'Update Agent Memory';
    response: AgentMemoryMutationResponse;
  };
  'GET /api/v1/memory/core-layers': {
    summary: 'Get Core Memory Layers';
    response: CoreMemoryLayersResponse;
  };
  'GET /api/v1/memory/lessons': {
    summary: 'Get Lessons';
    response: CandidateLessonItem[];
  };
  'GET /api/v1/memory/playbooks': {
    summary: 'Get Playbooks';
    response: PlaybookRuleItem[];
  };
  'GET /api/v1/memory/playbooks/{name}/history': {
    summary: 'Get Playbook History';
    response: PlaybookHistoryEntry[];
  };
  'POST /api/v1/memory/playbooks/{name}/rollback': {
    summary: 'Rollback Playbook';
    response: PlaybookRollbackResponse;
  };
  'GET /api/v1/memory/reflections': {
    summary: 'Get Reflections';
    response: DecisionReflectionItem[];
  };
  'POST /api/v1/memory/search': {
    summary: 'Search Memory';
    response: MemorySearchResponse;
  };
  'GET /api/v1/metrics': {
    summary: 'Get Metrics';
    response: string;
  };
  'GET /api/v1/missions': {
    summary: 'List Missions';
    response: MissionListResponse;
  };
  'GET /api/v1/missions/{mission_id}': {
    summary: 'Get Mission Detail';
    response: MissionDetailResponse;
  };
  'POST /api/v1/missions/{mission_id}/approve-profile': {
    summary: 'Approve Mission Profile';
    response: MissionApprovalActionResponse;
  };
  'POST /api/v1/missions/{mission_id}/cancel': {
    summary: 'Cancel Mission';
    response: MissionActionResponse;
  };
  'GET /api/v1/missions/{mission_id}/deliverables': {
    summary: 'List Mission Deliverables';
    response: MissionDeliverablesResponse;
  };
  'POST /api/v1/missions/{mission_id}/extend': {
    summary: 'Extend Mission';
    response: MissionActionResponse;
  };
  'POST /api/v1/missions/{mission_id}/pause': {
    summary: 'Pause Mission';
    response: MissionActionResponse;
  };
  'POST /api/v1/missions/{mission_id}/reject-profile': {
    summary: 'Reject Mission Profile';
    response: MissionApprovalActionResponse;
  };
  'POST /api/v1/missions/{mission_id}/resume': {
    summary: 'Resume Mission';
    response: MissionActionResponse;
  };
  'POST /api/v1/missions/{mission_id}/steer': {
    summary: 'Steer Mission';
    response: MissionSteerResponse;
  };
  'GET /api/v1/news/classified': {
    summary: 'Get Classified News';
    response: ClassifiedNewsItem[];
  };
  'GET /api/v1/news/feed': {
    summary: 'Get News Feed';
    response: NewsFeedResponse;
  };
  'GET /api/v1/news/sentiment': {
    summary: 'Get Aggregated Sentiment';
    response: AggregatedSentimentResponse;
  };
  'POST /api/v1/news/{news_id}/fetch-full': {
    summary: 'Fetch News Full Article';
    response: NewsFetchFullResponse;
  };
  'GET /api/v1/observability/cycles/{cycle_id}/feedback': {
    summary: 'List Cycle Operator Feedback';
    response: OperatorFeedbackListResponse;
  };
  'POST /api/v1/observability/cycles/{cycle_id}/feedback': {
    summary: 'Submit Cycle Operator Feedback';
    response: OperatorFeedbackSubmitResponse;
  };
  'GET /api/v1/observability/cycles/{cycle_id}/lineage': {
    summary: 'Get Cycle Decision Lineage';
    response: CycleLineageResponse;
  };
  'GET /api/v1/observability/decision-quality': {
    summary: 'Get Decision Quality And Behavioral Telemetry';
    response: DecisionQualityTelemetryResponse;
  };
  'GET /api/v1/observability/graph-state': {
    summary: 'Get Graph State';
    response: GraphStateResponse;
  };
  'GET /api/v1/observability/playbook-tree': {
    summary: 'Get Playbook Tree';
    response: PlaybookTreeResponse;
  };
  'GET /api/v1/observability/prompt-cache-metrics': {
    summary: 'Get Prompt Cache Metrics';
    response: PromptCacheMetricsResponse;
  };
  'GET /api/v1/observability/tool-latencies': {
    summary: 'Get Tool Latencies';
    response: ToolLatenciesResponse;
  };
  'GET /api/v1/observability/trajectories': {
    summary: 'Get Trade Trajectories';
    response: TrajectoriesResponse;
  };
  'POST /api/v1/onboarding/complete': {
    summary: 'Post Complete Onboarding';
    response: OnboardingCompleteResponse;
  };
  'POST /api/v1/onboarding/install-ea': {
    summary: 'Post Install Ea';
    response: EaInstallResponse;
  };
  'GET /api/v1/onboarding/mt5-terminals': {
    summary: 'Get Mt5 Terminals';
    response: Mt5TerminalsResponse;
  };
  'POST /api/v1/onboarding/probe-llm': {
    summary: 'Post Probe Llm';
    response: ProbeResultResponse;
  };
  'POST /api/v1/onboarding/probe-mt5': {
    summary: 'Post Probe Mt5';
    response: Mt5ProbeResponse;
  };
  'POST /api/v1/onboarding/probe-telegram': {
    summary: 'Post Probe Telegram';
    response: ProbeResultResponse;
  };
  'GET /api/v1/onboarding/status': {
    summary: 'Get Onboarding Status';
    response: OnboardingStatusResponse;
  };
  'POST /api/v1/onboarding/trader-profile': {
    summary: 'Post Trader Profile';
    response: ActionStatusResponse;
  };
  'POST /api/v1/onboarding/upgrade-tier': {
    summary: 'Post Upgrade Tier';
    response: UpgradeTierResponse;
  };
  'POST /api/v1/orchestration/digest/trigger': {
    summary: 'Trigger Executive Digest';
    response: ExecutiveDigestResponse;
  };
  'GET /api/v1/orchestration/directives': {
    summary: 'List Orchestration Directives';
    response: AgentDirectiveListResponse;
  };
  'POST /api/v1/orchestration/directives': {
    summary: 'Create Orchestration Directive';
    response: AgentDirectiveResponse;
  };
  'GET /api/v1/orchestration/feedback': {
    summary: 'List Orchestration Feedback';
    response: AgentFeedbackListResponse;
  };
  'GET /api/v1/orchestration/incidents': {
    summary: 'List Orchestration Incidents';
    response: AutonomousIncidentListResponse;
  };
  'GET /api/v1/orchestration/proposals': {
    summary: 'List Orchestration Proposals';
    response: ProactiveProposalListResponse;
  };
  'POST /api/v1/orchestration/proposals/{proposal_id}/decide': {
    summary: 'Decide Orchestration Proposal';
    response: ProactiveProposalResponse;
  };
  'GET /api/v1/orchestration/status': {
    summary: 'Get Orchestration Status';
    response: OrchestrationStatusResponse;
  };
  'GET /api/v1/orders': {
    summary: 'Get Orders';
    response: OrderLogItem[];
  };
  'GET /api/v1/orders/pending': {
    summary: 'List Pending Orders';
    response: PendingOrdersResponse;
  };
  'DELETE /api/v1/orders/pending/{ticket}': {
    summary: 'Cancel Pending Order';
    response: PendingOrderMutationResponse;
  };
  'PUT /api/v1/orders/pending/{ticket}': {
    summary: 'Modify Pending Order';
    response: PendingOrderMutationResponse;
  };
  'POST /api/v1/orders/preview': {
    summary: 'Preview Manual Order';
    response: ManualOrderPreviewResponse;
  };
  'POST /api/v1/orders/submit': {
    summary: 'Submit Manual Order';
    response: ManualOrderSubmitResponse;
  };
  'GET /api/v1/overview': {
    summary: 'Get Overview';
    response: OverviewResponse;
  };
  'GET /api/v1/paper-trading': {
    summary: 'Get Paper Trading Stats';
    response: PaperTradingStatsResponse;
  };
  'GET /api/v1/ping': {
    summary: 'Ping';
    response: PingResponse;
  };
  'GET /api/v1/plugins': {
    summary: 'Get Plugins';
    response: PluginsResponse;
  };
  'GET /api/v1/plugins/': {
    summary: 'Get Plugins';
    response: PluginsResponse;
  };
  'GET /api/v1/plugins/catalog': {
    summary: 'Get Plugin Catalog';
    response: PluginCatalogResponse;
  };
  'POST /api/v1/plugins/install': {
    summary: 'Install Plugin';
    response: PluginInstallResponse;
  };
  'POST /api/v1/plugins/toggle': {
    summary: 'Toggle Plugin';
    response: PluginToggleResponse;
  };
  'POST /api/v1/plugins/uninstall': {
    summary: 'Uninstall Plugin';
    response: PluginInstallResponse;
  };
  'GET /api/v1/positions': {
    summary: 'Get Positions';
    response: PositionItem[];
  };
  'POST /api/v1/positions/{ticket}/breakeven': {
    summary: 'Action Position Breakeven';
    response: TradingActionResponse;
  };
  'POST /api/v1/positions/{ticket}/modify': {
    summary: 'Modify Position';
    response: TradingActionResponse;
  };
  'POST /api/v1/positions/{ticket}/trailing': {
    summary: 'Action Trailing Override';
    response: TradingActionResponse;
  };
  'POST /api/v1/remote/config/apply-sync': {
    summary: 'Post Apply Config Sync';
    response: ApplyConfigSyncResponse;
  };
  'POST /api/v1/remote/config/export-sync': {
    summary: 'Post Export Config Sync';
    response: ConfigSyncBundleResponse;
  };
  'GET /api/v1/remote/devices': {
    summary: 'Get Paired Devices';
    response: PairedDevicesListResponse;
  };
  'POST /api/v1/remote/devices/push-token': {
    summary: 'Post Device Push Token';
    response: ActionStatusResponse;
  };
  'DELETE /api/v1/remote/devices/{device_id}': {
    summary: 'Delete Paired Device';
    response: ActionStatusResponse;
  };
  'GET /api/v1/remote/node/execution-lease': {
    summary: 'Get Execution Lease Status';
    response: ExecutionLeaseStatusResponse;
  };
  'GET /api/v1/remote/node/identity': {
    summary: 'Get Node Identity';
    response: NodeIdentityResponse;
  };
  'POST /api/v1/remote/pair/challenge': {
    summary: 'Post Pair Challenge';
    response: PairChallengeResponse;
  };
  'POST /api/v1/remote/pair/exchange': {
    summary: 'Post Pair Exchange';
    response: PairExchangeResponse;
  };
  'POST /api/v1/remote/tunnel/configure': {
    summary: 'Post Tunnel Configure';
    response: TunnelStatusResponse;
  };
  'GET /api/v1/remote/tunnel/status': {
    summary: 'Get Tunnel Status';
    response: TunnelStatusResponse;
  };
  'GET /api/v1/reports/tearsheet/latest': {
    summary: 'Get Latest Tearsheet';
    response: QuantTearsheetResponse;
  };
  'POST /api/v1/resume': {
    summary: 'Action Resume Trading';
    response: TradingActionResponse;
  };
  'GET /api/v1/risk': {
    summary: 'Get Risk';
    response: RiskStateResponse;
  };
  'GET /api/v1/risk/correlation-matrix': {
    summary: 'Get Risk Correlation Matrix';
    response: CorrelationMatrixResponse;
  };
  'GET /api/v1/risk/scorecard': {
    summary: 'Get Risk Scorecard';
    response: RiskScorecardResponse;
  };
  'GET /api/v1/sessions': {
    summary: 'List Sessions';
    response: ConversationSessionItem[];
  };
  'DELETE /api/v1/sessions/{session_id}': {
    summary: 'Delete Session';
    response: SessionMutationResponse;
  };
  'PATCH /api/v1/sessions/{session_id}': {
    summary: 'Rename Session';
    response: SessionMutationResponse;
  };
  'GET /api/v1/sessions/{session_id}/messages': {
    summary: 'Get Session Messages';
    response: ConversationMessageItem[];
  };
  'POST /api/v1/setup/submit': {
    summary: 'Submit Setup Configuration';
    response: SetupSubmitResponse;
  };
  'GET /api/v1/signals/mt5': {
    summary: 'Get Mt5 Signals';
    response: MT5SignalsResponse;
  };
  'GET /api/v1/signals/unified': {
    summary: 'Get Unified Signals';
    response: UnifiedSignalsResponse;
  };
  'GET /api/v1/skills': {
    summary: 'Get Skills Catalog';
    response: SkillsCatalogResponse;
  };
  'POST /api/v1/skills': {
    summary: 'Create Runtime Skill';
    response: SkillDetailResponse;
  };
  'POST /api/v1/skills/crystallize': {
    summary: 'Crystallize Skills Now';
    response: SkillActionResponse;
  };
  'GET /api/v1/skills/crystallized': {
    summary: 'Get Crystallized Skills';
    response: CrystallizedSkillsResponse;
  };
  'POST /api/v1/skills/curate': {
    summary: 'Curate Crystallized Skills';
    response: SkillActionResponse;
  };
  'POST /api/v1/skills/{name}/deprecate': {
    summary: 'Deprecate Crystallized Skill';
    response: SkillActionResponse;
  };
  'GET /api/v1/skills/{name}/stats': {
    summary: 'Get Skill Stats';
    response: SkillStatsResponse;
  };
  'DELETE /api/v1/skills/{slug}': {
    summary: 'Delete Runtime Skill';
    response: SkillActionResponse;
  };
  'GET /api/v1/skills/{slug}': {
    summary: 'Get Skill Detail';
    response: SkillDetailResponse;
  };
  'PUT /api/v1/skills/{slug}': {
    summary: 'Update Runtime Skill';
    response: SkillDetailResponse;
  };
  'PUT /api/v1/skills/{slug}/consumers': {
    summary: 'Update Skill Consumers';
    response: SkillConsumersResponse;
  };
  'GET /api/v1/ssvp-health': {
    summary: 'Get Ssvp Health';
    response: SSVPHealthResponse;
  };
  'GET /api/v1/system/logs': {
    summary: 'Get System Logs';
    response: SystemLogsResponse;
  };
  'GET /api/v1/tokens/context-tracker': {
    summary: 'Get Context Tracker Metrics';
    response: ContextTrackerResponse;
  };
  'GET /api/v1/tokens/cycles': {
    summary: 'Get Tokens By Cycle';
    response: TokenCyclesResponse;
  };
  'GET /api/v1/tokens/per-turn-cost': {
    summary: 'Get Per Turn Cost Metrics';
    response: TokenPerTurnCostResponse;
  };
  'GET /api/v1/tokens/recent': {
    summary: 'Get Tokens Recent';
    response: TokenRecentResponse;
  };
  'GET /api/v1/tokens/roles': {
    summary: 'Get Tokens By Role';
    response: TokenRolesResponse;
  };
  'GET /api/v1/tokens/subsystems': {
    summary: 'Get Tokens By Subsystem';
    response: TokenSubsystemsResponse;
  };
  'GET /api/v1/tokens/summary': {
    summary: 'Get Tokens Summary';
    response: TokenSummaryResponse;
  };
  'GET /api/v1/tokens/symbols': {
    summary: 'Get Tokens By Symbol';
    response: TokenSymbolsResponse;
  };
  'GET /api/v1/traces': {
    summary: 'Get Traces';
    response: TracesResponse;
  };
  'GET /api/v1/traces/cycle/{cycle_id}': {
    summary: 'Get Cycle Trace Summary';
    response: CycleTraceSummaryResponse;
  };
  'GET /api/v1/traces/search': {
    summary: 'Search Traces';
    response: TraceSearchResponse;
  };
  'GET /api/v1/traces/slow-llm': {
    summary: 'Slow Llm Calls';
    response: SlowLlmResponse;
  };
  'GET /api/v1/traces/{trace_id}': {
    summary: 'Get Trace Tree';
    response: TraceTreeResponse;
  };
  'GET /api/v1/trades/history': {
    summary: 'Get Closed Trade History';
    response: TradeHistoryResponse;
  };
  'GET /api/v1/trades/history/export': {
    summary: 'Export Closed Trade History Csv';
    response: unknown;
  };
  'GET /api/v1/triggers': {
    summary: 'Get Trade Triggers';
    response: TradeTriggersResponse;
  };
  'GET /api/v1/twitter/feed': {
    summary: 'Get Twitter Feed';
    response: TwitterFeedResponse;
  };
  'POST /api/v1/uploads': {
    summary: 'Upload Image';
    response: UploadRefResponse;
  };
  'GET /api/v1/vix': {
    summary: 'Get Vix';
    response: VixDataPoint[];
  };
  'POST /api/v1/webhooks/ingress': {
    summary: 'General Webhook Ingress';
    response: WebhookIngressResponse;
  };
  'POST /api/v1/webhooks/tradingview': {
    summary: 'Tradingview Webhook';
    response: WebhookIngressResponse;
  };
  'POST /api/v1/ws/ticket': {
    summary: 'Create Ws Ticket';
    response: WsTicketResponse;
  };
  'GET /health': {
    summary: 'Health Check';
    response: GatewayHealthResponse;
  };
  'POST /v1/chat/completions': {
    summary: 'Chat Completions';
    response: ChatCompletionResponse;
  };
  'GET /v1/models': {
    summary: 'List Models';
    response: GatewayModelsResponse;
  };
  'GET /v1/status': {
    summary: 'Health Check';
    response: GatewayHealthResponse;
  };
  'POST /webhooks/ingress': {
    summary: 'General Webhook Ingress';
    response: WebhookIngressResponse;
  };
  'POST /webhooks/tradingview': {
    summary: 'Tradingview Webhook';
    response: WebhookIngressResponse;
  };
}
