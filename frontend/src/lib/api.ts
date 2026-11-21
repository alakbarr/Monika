import type {
  ActionStatusResponse,
  ActivityLogItem,
  AggregatedSentimentResponse,
  AnalysisItem,
  AnalysisQualityRealtimeResponse,
  AuthRoleResponse,
  BacktestRunDetailsResponse,
  BacktestRunsResponse,
  BacktestTriggerResponse,
  BenchmarkCompareResponse,
  BenchmarkLeaderboardResponse,
  BenchmarkModelsResponse,
  BenchmarkQuadrantResponse,
  BenchmarkRunDetailResponse,
  BenchmarkRunRequest,
  BenchmarkRunsResponse,
  BenchmarkTasksResponse,
  BenchmarkTriggerResponse,
  BriefResponse,
  COTReportItem,
  CalendarEventItem,
  CandidateLessonItem,
  ChartConfigBundleResponse,
  ChartConfigDeleteResponse,
  ChartConfigSaveResponse,
  ChartWorkspaceResponse,
  ClassifiedNewsItem,
  ConfigSettingsResponse,
  ConfigUpdateResponse,
  ContextTrackerResponse,
  ConversationMessageItem,
  ConversationSessionItem,
  CorrelationMatrixResponse,
  CrystallizedSkillsResponse,
  CycleLineageResponse,
  CycleTraceSummaryResponse,
  DebateOutcomesResponse,
  DecisionDistributionSymbolStats,
  DecisionDossierResponse,
  DecisionReflectionItem,
  EdgeMetricsResponse,
  FactorAnalysisResponse,
  FearGreedResponse,
  FedWatchResponse,
  GeminiQuotaResponse,
  GraphStateResponse,
  HealthStatusResponse,
  MT5SignalsResponse,
  ManualOrderPreviewResponse,
  ManualOrderSubmitResponse,
  MarketCandlesResponse,
  MarketStructureResponse,
  MemorySearchResponse,
  OrderLogItem,
  OverviewResponse,
  PaperTradingStatsResponse,
  PlaybookHistoryEntry,
  PlaybookRollbackResponse,
  PlaybookRuleItem,
  PlaybookTreeResponse,
  PluginCatalogResponse,
  PluginInstallResponse,
  PluginToggleResponse,
  PluginsResponse,
  PositionItem,
  PromptCacheMetricsResponse,
  QuantTearsheetResponse,
  RiskOverrideResponse,
  RiskScorecardResponse,
  RiskStateResponse,
  SSVPHealthResponse,
  SentimentCompositeResponse,
  SkillActionResponse,
  SkillStatsResponse,
  SkillsCatalogResponse,
  SlowLlmResponse,
  StrategyProfileSelectResponse,
  StrategyProfilesResponse,
  StrategyToggleResponse,
  SystemLogsResponse,
  TechnicalIndicatorsResponse,
  TokenCyclesResponse,
  TokenPerTurnCostResponse,
  TokenSummaryResponse,
  ToolLatenciesResponse,
  TraceSearchResponse,
  TraceTreeResponse,
  TradeTriggersResponse,
  TradingActionResponse,
  TrajectoriesResponse,
  VixDataPoint,
  WsTicketResponse,
  YieldsResponse,
} from '../types/openapi';
import type {
  ChartWorkspaceConfig,
  TokenRecentLog,
  TokenRoleItem,
  TokenSubsystemItem,
  TokenSymbolItem,
} from '../types/ui';

const BASE = '/api/v1';

export type TokenStorageType = 'session' | 'memory';

let inMemoryToken: string | null = null;
let preferredStorage: TokenStorageType = 'session';

export function setTokenStorageType(type: TokenStorageType) {
  preferredStorage = type;
}

export function getStoredToken(): string {
  if (typeof window === 'undefined') return inMemoryToken || '';
  if (inMemoryToken) return inMemoryToken;
  try {
    // Purge any legacy persisted localStorage API keys on read
    localStorage.removeItem('dashboard_api_key');
    const sessionVal = sessionStorage.getItem('dashboard_api_key');
    if (sessionVal) return sessionVal;
  } catch {
    // Storage access blocked or unavailable
  }
  return '';
}

export function setStoredToken(token: string, storageType: TokenStorageType = preferredStorage) {
  inMemoryToken = token;
  if (typeof window === 'undefined') return;
  try {
    localStorage.removeItem('dashboard_api_key');
    if (storageType === 'session') {
      sessionStorage.setItem('dashboard_api_key', token);
    } else if (storageType === 'memory') {
      sessionStorage.removeItem('dashboard_api_key');
    }
  } catch {
    // Storage access blocked
  }
}

export function clearStoredToken() {
  inMemoryToken = null;
  if (typeof window === 'undefined') return;
  try {
    sessionStorage.removeItem('dashboard_api_key');
    localStorage.removeItem('dashboard_api_key');
  } catch {
    // Storage access blocked
  }
}

function getHeaders(): HeadersInit {
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
  };
  const apiKey = getStoredToken();
  if (apiKey) {
    headers['X-API-Key'] = apiKey;
  }
  return headers;
}

async function get<T>(endpoint: string): Promise<T> {
  const res = await fetch(`${BASE}${endpoint}`, {
    headers: getHeaders(),
    credentials: 'same-origin',
  });
  if (res.status === 401 || res.status === 403) {
    if (typeof window !== 'undefined') {
      window.dispatchEvent(new CustomEvent('dashboard-auth-error', { detail: { status: res.status } }));
    }
  }
  if (!res.ok) throw new Error(`API ${endpoint}: ${res.status}`);
  return res.json() as Promise<T>;
}

async function post<T>(endpoint: string, body?: unknown): Promise<T> {
  const res = await fetch(`${BASE}${endpoint}`, {
    method: 'POST',
    headers: getHeaders(),
    credentials: 'same-origin',
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (res.status === 401 || res.status === 403) {
    if (typeof window !== 'undefined') {
      window.dispatchEvent(new CustomEvent('dashboard-auth-error', { detail: { status: res.status } }));
    }
  }
  if (!res.ok) {
    const errData = (await res.json().catch(() => ({}))) as { detail?: string; message?: string };
    throw new Error(errData.detail || errData.message || `API POST ${endpoint}: ${res.status}`);
  }
  return res.json() as Promise<T>;
}

async function put<T>(endpoint: string, body?: unknown): Promise<T> {
  const res = await fetch(`${BASE}${endpoint}`, {
    method: 'PUT',
    headers: getHeaders(),
    credentials: 'same-origin',
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (res.status === 401 || res.status === 403) {
    if (typeof window !== 'undefined') {
      window.dispatchEvent(new CustomEvent('dashboard-auth-error', { detail: { status: res.status } }));
    }
  }
  if (!res.ok) {
    const errData = (await res.json().catch(() => ({}))) as { detail?: string; message?: string };
    throw new Error(errData.detail || errData.message || `API PUT ${endpoint}: ${res.status}`);
  }
  return res.json() as Promise<T>;
}

async function del<T>(endpoint: string): Promise<T> {
  const res = await fetch(`${BASE}${endpoint}`, {
    method: 'DELETE',
    headers: getHeaders(),
    credentials: 'same-origin',
  });
  if (res.status === 401 || res.status === 403) {
    if (typeof window !== 'undefined') {
      window.dispatchEvent(new CustomEvent('dashboard-auth-error', { detail: { status: res.status } }));
    }
  }
  if (!res.ok) {
    const errData = (await res.json().catch(() => ({}))) as { detail?: string; message?: string };
    throw new Error(errData.detail || errData.message || `API DELETE ${endpoint}: ${res.status}`);
  }
  return res.json() as Promise<T>;
}

export const api = {
  health: () => get<HealthStatusResponse>('/health/diagnostics'),
  overview: () => get<OverviewResponse>('/overview'),
  positions: (status: 'open' | 'closed' | 'all' = 'open', limit = 200) =>
    get<PositionItem[]>(`/positions?status=${status}&limit=${limit}`),
  activity: (limit = 50, category?: string) =>
    get<ActivityLogItem[]>(
      `/activity?limit=${limit}${category ? `&category=${category}` : ''}`
    ),
  analysis: (limit = 20, symbol?: string) =>
    get<AnalysisItem[]>(
      `/analysis?limit=${limit}${symbol ? `&symbol=${symbol}` : ''}`
    ),
  paperTrading: () =>
    get<PaperTradingStatsResponse>('/paper-trading'),
  factorAnalysis: () =>
    get<FactorAnalysisResponse>('/factor-analysis'),
  edgeMetrics: () =>
    get<EdgeMetricsResponse>('/edge-metrics'),
  vix: (limit = 30) =>
    get<VixDataPoint[]>(`/vix?limit=${limit}`),
  brief: () => get<BriefResponse>('/brief'),
  risk: () => get<RiskStateResponse>('/risk'),
  geminiQuota: () =>
    get<GeminiQuotaResponse>('/gemini-quota'),
  decisionDistribution: () =>
    get<Record<string, DecisionDistributionSymbolStats>>('/decision-distribution'),
  analysisQuality: () =>
    get<AnalysisQualityRealtimeResponse>('/analysis-quality-realtime'),

  // Token Audit & Observability
  tokensSummary: (hours = 24) =>
    get<TokenSummaryResponse>(`/tokens/summary?hours=${hours}`),
  tokensRoles: (hours = 24) =>
    get<{ total_roles: number; items: TokenRoleItem[] }>(
      `/tokens/roles?hours=${hours}`
    ),
  tokensSubsystems: (hours = 24) =>
    get<{ total_subsystems: number; items: TokenSubsystemItem[] }>(
      `/tokens/subsystems?hours=${hours}`
    ),
  tokensSymbols: (hours = 24) =>
    get<{ total_symbols: number; items: TokenSymbolItem[] }>(
      `/tokens/symbols?hours=${hours}`
    ),
  tokensRecent: (limit = 50) =>
    get<{ total: number; items: TokenRecentLog[] }>(
      `/tokens/recent?limit=${limit}`
    ),

  // Signals, Triggers & Debate Outcomes
  mt5Signals: (limit = 50) =>
    get<MT5SignalsResponse>(`/signals/mt5?limit=${limit}`),
  triggers: (status?: string, limit = 50) =>
    get<TradeTriggersResponse>(
      `/triggers?limit=${limit}${status ? `&status=${encodeURIComponent(status)}` : ''}`
    ),
  debateOutcomes: (limit = 20) =>
    get<DebateOutcomesResponse>(`/debate-outcomes?limit=${limit}`),

  // Phase 2: RBAC & Auth
  authRole: () =>
    get<AuthRoleResponse>('/auth/role'),
  ensureLocalSession: async (): Promise<boolean> => {
    if (getStoredToken()) return true;
    try {
      const res = await fetch(`${BASE}/auth/local-session`, {
        method: 'POST',
        credentials: 'same-origin',
      });
      return res.ok;
    } catch {
      return false;
    }
  },

  // Phase 2: Full Config Editor
  configSettings: () =>
    get<ConfigSettingsResponse>('/config/settings'),
  configSchema: () =>
    get<Record<string, unknown>>('/config/schema'),
  updateConfigSettings: (
    settings: Record<string, unknown>,
    reason?: string,
    extra?: { force_graduation_override?: boolean; override_reason?: string }
  ) =>
    put<ConfigUpdateResponse>('/config/settings', {
      settings,
      reason,
      ...(extra || {}),
    }),
  strategyProfiles: () =>
    get<StrategyProfilesResponse>('/config/strategy-profiles'),
  selectStrategyProfile: (payload: {
    profile_id: string;
    decision_mode?: string;
    max_risk_amount_usd?: number | null;
    clear_max_risk_usd_cap?: boolean;
    reason?: string;
  }) =>
    post<StrategyProfileSelectResponse>('/config/strategy-profile', payload),
  toggleStrategy: (payload: { strategy_id: string; enabled: boolean; reason?: string }) =>
    post<StrategyToggleResponse>('/config/strategy-toggle', payload),

  // Phase 2: Session Browser
  sessions: (source?: string, limit = 50) =>
    get<ConversationSessionItem[]>(
      `/sessions?limit=${limit}${source ? `&source=${encodeURIComponent(source)}` : ''}`
    ),
  sessionMessages: (sessionId: string, limit = 100) =>
    get<ConversationMessageItem[]>(
      `/sessions/${encodeURIComponent(sessionId)}/messages?limit=${limit}`
    ),

  // Read-only redacted system logs
  systemLogs: (file?: string, level = 'INFO', limit = 200) => {
    const params = new URLSearchParams({ level, limit: String(limit) });
    if (file) params.set('file', file);
    return get<SystemLogsResponse>(`/system/logs?${params.toString()}`);
  },

  // Operational Actions
  triggerCycle: (forced = true, reason = 'Triggered from Dashboard') =>
    post<TradingActionResponse>('/actions/trigger-cycle', { forced, reason }),
  overrideRisk: (payload: Record<string, unknown>) =>
    post<RiskOverrideResponse>('/actions/override-risk', payload),
  emergencyKill: () =>
    post<TradingActionResponse>('/actions/emergency-kill', {}),
  resumeTrading: () =>
    post<TradingActionResponse>('/actions/resume-trading', {}),
  createWsTicket: () =>
    post<WsTicketResponse>('/ws/ticket', {}),
  closePosition: (ticketOrId: { ticket?: number; position_id?: number; volume?: number; percentage?: number; reason?: string }) =>
    post<TradingActionResponse>('/actions/close-position', ticketOrId),
  breakevenPosition: (ticket: number) =>
    post<TradingActionResponse>(`/positions/${ticket}/breakeven`, {}),
  bulkBreakeven: (onlyProfit = true, symbol?: string) =>
    post<TradingActionResponse>('/actions/bulk-breakeven', { only_profit: onlyProfit, symbol }),
  killSymbol: (symbol: string) =>
    post<TradingActionResponse>(`/actions/kill-symbol/${symbol}`, {}),
  approveTrade: (tradeId: number) =>
    post<TradingActionResponse>(`/actions/approve-trade/${tradeId}`),
  shutdownSystem: () =>
    post<ActionStatusResponse>('/actions/shutdown', {}),

  // Phase 5: LangGraph Pipeline Visualizer
  graphState: (cycleId?: string, symbol?: string) => {
    const sp = new URLSearchParams();
    if (cycleId) sp.append('cycle_id', cycleId);
    if (symbol) sp.append('symbol', symbol);
    const qs = sp.toString();
    return get<GraphStateResponse>(
      `/observability/graph-state${qs ? `?${qs}` : ''}`
    );
  },
  cycleTraceSummary: (cycleId: string) =>
    get<CycleTraceSummaryResponse>(
      `/traces/cycle/${encodeURIComponent(cycleId)}`
    ),
  playbookTree: () =>
    get<PlaybookTreeResponse>('/observability/playbook-tree'),
  promptCacheMetrics: (limit = 10) =>
    get<PromptCacheMetricsResponse>(`/observability/prompt-cache-metrics?limit=${limit}`),
  toolLatencies: () =>
    get<ToolLatenciesResponse>('/observability/tool-latencies'),

  // Phase 5: Memory System Browser & Search
  memoryReflections: (params?: {
    symbol?: string;
    limit?: number;
    profitable_only?: boolean;
    whatif_only?: boolean;
    search?: string;
  }) => {
    const sp = new URLSearchParams();
    if (params?.symbol) sp.append('symbol', params.symbol);
    if (params?.limit) sp.append('limit', String(params.limit));
    if (params?.profitable_only !== undefined) sp.append('profitable_only', String(params.profitable_only));
    if (params?.whatif_only !== undefined) sp.append('whatif_only', String(params.whatif_only));
    if (params?.search) sp.append('search', params.search);
    const qs = sp.toString();
    return get<DecisionReflectionItem[]>(`/memory/reflections${qs ? `?${qs}` : ''}`);
  },
  memoryLessons: (params?: { symbol?: string; status?: string; limit?: number }) => {
    const sp = new URLSearchParams();
    if (params?.symbol) sp.append('symbol', params.symbol);
    if (params?.status) sp.append('status', params.status);
    if (params?.limit) sp.append('limit', String(params.limit));
    const qs = sp.toString();
    return get<CandidateLessonItem[]>(`/memory/lessons${qs ? `?${qs}` : ''}`);
  },
  memorySearch: (query: string, symbol?: string, limit = 50) =>
    post<MemorySearchResponse>('/memory/search', { query, symbol, limit }),
  memoryPlaybooks: (limit = 50) =>
    get<PlaybookRuleItem[]>(`/memory/playbooks?limit=${limit}`),

  // Backtest Management & Telemetry
  backtestRuns: (limit = 20, offset = 0) =>
    get<BacktestRunsResponse>(`/backtest/runs?limit=${limit}&offset=${offset}`),
  backtestRunDetails: (runId: number) =>
    get<BacktestRunDetailsResponse>(`/backtest/runs/${runId}`),
  triggerBacktest: (body: { days: number; mode: string; initial_equity: number; step_hours: number }) =>
    post<BacktestTriggerResponse>('/backtest/run', body),

  // Trace Search & Distributed Spans
  searchTraces: (params?: {
    kind?: string;
    min_duration_ms?: number;
    status?: string;
    provider?: string;
    model?: string;
    limit?: number;
  }) => {
    const sp = new URLSearchParams();
    if (params?.kind) sp.append('kind', params.kind);
    if (params?.min_duration_ms !== undefined) sp.append('min_duration_ms', String(params.min_duration_ms));
    if (params?.status) sp.append('status', params.status);
    if (params?.provider) sp.append('provider', params.provider);
    if (params?.model) sp.append('model', params.model);
    if (params?.limit) sp.append('limit', String(params.limit));
    const qs = sp.toString();
    return get<TraceSearchResponse>(`/traces/search${qs ? `?${qs}` : ''}`);
  },
  slowLlmCalls: (thresholdMs = 15000, limit = 20) =>
    get<SlowLlmResponse>(
      `/traces/slow-llm?threshold_ms=${thresholdMs}&limit=${limit}`
    ),
  traceTree: (traceId: string) =>
    get<TraceTreeResponse>(`/traces/${encodeURIComponent(traceId)}`),

  // Token Context & Turn Cost
  tokenContextTracker: () =>
    get<ContextTrackerResponse>('/tokens/context-tracker'),
  tokenCycles: (cycleId?: string, hours = 24) => {
    const sp = new URLSearchParams();
    if (cycleId) sp.append('cycle_id', cycleId);
    sp.append('hours', String(hours));
    return get<TokenCyclesResponse>(`/tokens/cycles?${sp.toString()}`);
  },
  tokenPerTurnCost: (hours = 24) =>
    get<TokenPerTurnCostResponse>(`/tokens/per-turn-cost?hours=${hours}`),

  // Orders Audit Trail
  orders: (limit = 50, action?: string) =>
    get<OrderLogItem[]>(
      `/orders?limit=${limit}${action ? `&action=${encodeURIComponent(action)}` : ''}`
    ),

  // SSVP Health Telemetry
  ssvpHealth: () =>
    get<SSVPHealthResponse>('/ssvp-health'),

  // Steer Directive
  steer: (body: { message: string; mode?: string; symbols?: string[] }) =>
    post<TradingActionResponse>('/actions/steer', body),

  // Market Intelligence & Calendar
  calendarEvents: (params?: { currency?: string; impact?: string; days_ahead?: number; limit?: number }) => {
    const sp = new URLSearchParams();
    if (params?.currency) sp.append('currency', params.currency);
    if (params?.impact) sp.append('impact', params.impact);
    if (params?.days_ahead !== undefined) sp.append('days_ahead', String(params.days_ahead));
    if (params?.limit !== undefined) sp.append('limit', String(params.limit));
    const qs = sp.toString();
    return get<CalendarEventItem[]>(`/calendar/events${qs ? `?${qs}` : ''}`);
  },
  calendarUpcoming: () =>
    get<CalendarEventItem[]>('/calendar/upcoming'),
  marketCot: (marketCode?: string, limit = 20) =>
    get<COTReportItem[]>(
      `/market/cot?limit=${limit}${marketCode ? `&market_code=${encodeURIComponent(marketCode)}` : ''}`
    ),
  newsClassified: (params?: { symbol?: string; sentiment?: string; impact?: string; hours?: number; limit?: number }) => {
    const sp = new URLSearchParams();
    if (params?.symbol) sp.append('symbol', params.symbol);
    if (params?.sentiment) sp.append('sentiment', params.sentiment);
    if (params?.impact) sp.append('impact', params.impact);
    if (params?.hours !== undefined) sp.append('hours', String(params.hours));
    if (params?.limit !== undefined) sp.append('limit', String(params.limit));
    const qs = sp.toString();
    return get<ClassifiedNewsItem[]>(`/news/classified${qs ? `?${qs}` : ''}`);
  },
  newsSentiment: () =>
    get<AggregatedSentimentResponse>('/news/sentiment'),
  skillsList: () =>
    get<SkillsCatalogResponse>('/skills'),
  pluginsList: () =>
    get<PluginsResponse>('/plugins'),
  tearsheetLatest: () =>
    get<QuantTearsheetResponse>('/reports/tearsheet/latest'),

  // Risk Scorecard & Correlation Matrix
  riskScorecard: (symbol = 'EURUSD') =>
    get<RiskScorecardResponse>(`/risk/scorecard?symbol=${encodeURIComponent(symbol)}`),
  riskCorrelationMatrix: () =>
    get<CorrelationMatrixResponse>('/risk/correlation-matrix'),

  // Playbook Mutation History & 1-Click Rollback
  playbookHistory: (name: string) =>
    get<PlaybookHistoryEntry[]>(`/memory/playbooks/${encodeURIComponent(name)}/history`),
  playbookRollback: (name: string, targetHash?: string) =>
    post<PlaybookRollbackResponse>(
      `/memory/playbooks/${encodeURIComponent(name)}/rollback`,
      { target_hash: targetHash, reason: 'Operator rollback from dashboard' }
    ),

  // Market Intelligence & Sentiment
  marketFedWatch: () =>
    get<FedWatchResponse>('/market/fedwatch'),
  marketYields: () =>
    get<YieldsResponse>('/market/yields'),
  marketFearGreed: () =>
    get<FearGreedResponse>('/market/fear-greed'),
  marketSentimentComposite: () =>
    get<SentimentCompositeResponse>('/market/sentiment-composite'),

  // Technical Indicators & SMC Structure
  marketIndicators: (symbol: string, timeframe = 'H1') =>
    get<TechnicalIndicatorsResponse>(
      `/market/indicators/${encodeURIComponent(symbol)}?timeframe=${encodeURIComponent(timeframe)}`
    ),
  marketStructure: (symbol: string, timeframe = 'H4') =>
    get<MarketStructureResponse>(
      `/market/structure/${encodeURIComponent(symbol)}?timeframe=${encodeURIComponent(timeframe)}`
    ),

  // Position Management & Modification
  positionModify: (ticket: number, body: { sl?: number; tp?: number; comment?: string }) =>
    post<TradingActionResponse>(`/positions/${ticket}/modify`, body),

  // Autonomous Skill Crystallizer & Lifecycle
  skillsCrystallized: () =>
    get<CrystallizedSkillsResponse>('/skills/crystallized'),
  skillStats: (name: string) =>
    get<SkillStatsResponse>(`/skills/${encodeURIComponent(name)}/stats`),
  skillCurate: () =>
    post<SkillActionResponse>('/skills/curate', {}),
  skillDeprecate: (name: string, reason?: string) =>
    post<SkillActionResponse>(
      `/skills/${encodeURIComponent(name)}/deprecate`,
      { reason: reason || 'Operator manual deprecation' }
    ),
  skillCrystallize: (symbol?: string) =>
    post<SkillActionResponse>(
      '/skills/crystallize',
      symbol ? { symbol } : {}
    ),

  // Trajectories & Decision Lineage (FASE 5)
  tradeTrajectories: (limit = 50) =>
    get<TrajectoriesResponse>(`/observability/trajectories?limit=${limit}`),
  cycleLineage: (cycleId: string, targetSeq?: number) => {
    const qs = targetSeq !== undefined ? `?target_seq=${targetSeq}` : '';
    return get<CycleLineageResponse>(
      `/observability/cycles/${encodeURIComponent(cycleId)}/lineage${qs}`
    );
  },

  // Plugin Marketplace & Harness Lifecycle
  plugins: () =>
    get<PluginsResponse>('/plugins'),
  pluginCatalog: () =>
    get<PluginCatalogResponse>('/plugins/catalog'),
  pluginToggle: (pluginId: string, category: string, enabled: boolean) =>
    post<PluginToggleResponse>('/plugins/toggle', {
      plugin_id: pluginId,
      category,
      enabled,
    }),
  pluginInstall: (packageName: string) =>
    post<PluginInstallResponse>('/plugins/install', {
      package_name: packageName,
    }),
  pluginUninstall: (packageName: string) =>
    post<PluginInstallResponse>('/plugins/uninstall', {
      package_name: packageName,
    }),

  // Benchmark & Model Lab
  benchmarkTasks: () =>
    get<BenchmarkTasksResponse>('/benchmark/tasks'),
  benchmarkModels: () =>
    get<BenchmarkModelsResponse>('/benchmark/models'),
  benchmarkRuns: (limit = 20, offset = 0) =>
    get<BenchmarkRunsResponse>(`/benchmark/runs?limit=${limit}&offset=${offset}`),
  benchmarkRunDetail: (runId: number) =>
    get<BenchmarkRunDetailResponse>(`/benchmark/runs/${runId}`),
  benchmarkQuadrant: (runId: number) =>
    get<BenchmarkQuadrantResponse>(`/benchmark/quadrant/${runId}`),
  benchmarkLeaderboard: (runId?: number) =>
    get<BenchmarkLeaderboardResponse>(runId ? `/benchmark/leaderboard?run_id=${runId}` : '/benchmark/leaderboard'),
  benchmarkRunTrigger: (req: BenchmarkRunRequest) =>
    post<BenchmarkTriggerResponse>('/benchmark/run', req),
  benchmarkCompare: (taskId: string, limit = 50) =>
    get<BenchmarkCompareResponse>(`/benchmark/compare?task_id=${encodeURIComponent(taskId)}&limit=${limit}`),

  // Market Candles (OHLCV) & Structure Levels (SMC + TimesFM)
  marketCandles: (symbol: string, timeframe = 'H4', count = 150) =>
    get<MarketCandlesResponse>(
      `/market/candles/${encodeURIComponent(symbol)}?timeframe=${encodeURIComponent(timeframe)}&count=${count}`
    ),

  // Manual Order Management & Batch Liquidation
  previewManualOrder: (req: { symbol: string; direction: 'buy' | 'sell' | 'BUY' | 'SELL'; volume?: number; price?: number; sl?: number; tp?: number }) =>
    post<ManualOrderPreviewResponse>('/orders/preview', req),
  submitManualOrder: (req: {
    symbol: string;
    direction: 'buy' | 'sell' | 'BUY' | 'SELL';
    volume: number;
    price?: number;
    sl?: number;
    tp?: number;
    comment?: string;
    order_type?: string;
    is_paper?: boolean;
    preview_token?: string;
    token_expires_at?: number;
  }) =>
    post<ManualOrderSubmitResponse>('/orders/submit', req),
  closeBatchPositions: (req: { symbol?: string; tickets?: number[]; close_all?: boolean; filter_type?: string; reason?: string }) =>
    post<TradingActionResponse>('/actions/close-batch', req),

  // Phase 4: 1-Click Decision Dossier
  decisionDossier: (analysisId: number | string, ticket?: number) =>
    get<DecisionDossierResponse>(
      `/analysis/decision-dossier/${encodeURIComponent(String(analysisId))}${ticket ? `?ticket=${ticket}` : ''}`
    ),

  // Institutional Chart Workspace & Indicator Studio
  getChartConfig: () =>
    get<ChartConfigBundleResponse>('/market/chart-config'),
  saveChartConfig: (
    scope: 'global' | 'symbol',
    config: ChartWorkspaceConfig,
    symbol?: string
  ) =>
    put<ChartConfigSaveResponse>('/market/chart-config', { scope, symbol, config }),
  deleteChartConfigOverride: (symbol: string) =>
    del<ChartConfigDeleteResponse>(`/market/chart-config/${encodeURIComponent(symbol)}`),
  marketChartWorkspace: (symbol: string, timeframe?: string, count = 250) =>
    get<ChartWorkspaceResponse>(
      `/market/chart-workspace/${encodeURIComponent(symbol)}?count=${count}${
        timeframe ? `&timeframe=${encodeURIComponent(timeframe)}` : ''
      }`
    ),
};
