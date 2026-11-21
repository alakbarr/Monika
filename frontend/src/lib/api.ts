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
  return res.json();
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
    const errData = await res.json().catch(() => ({}));
    throw new Error(errData.detail || errData.message || `API POST ${endpoint}: ${res.status}`);
  }
  return res.json();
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
    const errData = await res.json().catch(() => ({}));
    throw new Error(errData.detail || errData.message || `API PUT ${endpoint}: ${res.status}`);
  }
  return res.json();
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
    const errData = await res.json().catch(() => ({}));
    throw new Error(errData.detail || errData.message || `API DELETE ${endpoint}: ${res.status}`);
  }
  return res.json();
}

export const api = {
  health: () => get<import('../types/api').HealthStatus>('/health/diagnostics'),
  overview: () => get<import('../types/api').Overview>('/overview'),
  positions: (status: 'open' | 'closed' | 'all' = 'open', limit = 200) =>
    get<import('../types/api').Position[]>(`/positions?status=${status}&limit=${limit}`),
  activity: (limit = 50, category?: string) =>
    get<import('../types/api').ActivityLog[]>(
      `/activity?limit=${limit}${category ? `&category=${category}` : ''}`
    ),
  analysis: (limit = 20, symbol?: string) =>
    get<import('../types/api').Analysis[]>(
      `/analysis?limit=${limit}${symbol ? `&symbol=${symbol}` : ''}`
    ),
  paperTrading: () =>
    get<import('../types/api').PaperTradingStats>('/paper-trading'),
  factorAnalysis: () =>
    get<import('../types/api').FactorAnalysis>('/factor-analysis'),
  edgeMetrics: () =>
    get<import('../types/api').EdgeMetrics>('/edge-metrics'),
  vix: (limit = 30) =>
    get<import('../types/api').VixDataPoint[]>(`/vix?limit=${limit}`),
  brief: () => get<{ brief: import('../types/api').Brief | null }>('/brief'),
  risk: () => get<import('../types/api').RiskState>('/risk'),
  geminiQuota: () =>
    get<import('../types/api').GeminiQuota>('/gemini-quota'),
  decisionDistribution: () =>
    get<import('../types/api').DecisionDistribution>('/decision-distribution'),
  analysisQuality: () =>
    get<import('../types/api').AnalysisQualityRealtime>('/analysis-quality-realtime'),

  // Token Audit & Observability
  tokensSummary: (hours = 24) =>
    get<import('../types/api').TokenSummary>(`/tokens/summary?hours=${hours}`),
  tokensRoles: (hours = 24) =>
    get<{ total_roles: number; items: import('../types/api').TokenRoleItem[] }>(
      `/tokens/roles?hours=${hours}`
    ),
  tokensSubsystems: (hours = 24) =>
    get<{ total_subsystems: number; items: import('../types/api').TokenSubsystemItem[] }>(
      `/tokens/subsystems?hours=${hours}`
    ),
  tokensSymbols: (hours = 24) =>
    get<{ total_symbols: number; items: import('../types/api').TokenSymbolItem[] }>(
      `/tokens/symbols?hours=${hours}`
    ),
  tokensRecent: (limit = 50) =>
    get<{ total: number; items: import('../types/api').TokenRecentLog[] }>(
      `/tokens/recent?limit=${limit}`
    ),

  // Signals, Triggers & Debate Outcomes
  mt5Signals: (limit = 50) =>
    get<{ total: number; items: import('../types/api').MT5SignalItem[] }>(
      `/signals/mt5?limit=${limit}`
    ),
  triggers: (status?: string, limit = 50) =>
    get<{ total: number; items: import('../types/api').TradeTriggerItem[] }>(
      `/triggers?limit=${limit}${status ? `&status=${encodeURIComponent(status)}` : ''}`
    ),
  debateOutcomes: (limit = 20) =>
    get<{ total: number; items: import('../types/api').DebateOutcomeItem[] }>(
      `/debate-outcomes?limit=${limit}`
    ),

  // Phase 2: RBAC & Auth
  authRole: () =>
    get<import('../types/api').AuthRoleResponse>('/auth/role'),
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
    get<import('../types/api').ConfigResponse>('/config/settings'),
  configSchema: () =>
    get<Record<string, unknown>>('/config/schema'),
  updateConfigSettings: (
    settings: Record<string, unknown>,
    reason?: string,
    extra?: { force_graduation_override?: boolean; override_reason?: string }
  ) =>
    put<import('../types/api').ConfigUpdateResult>('/config/settings', {
      settings,
      reason,
      ...(extra || {}),
    }),
  strategyProfiles: () =>
    get<import('../types/api').StrategyProfilesResponse>('/config/strategy-profiles'),
  selectStrategyProfile: (payload: {
    profile_id: string;
    decision_mode?: string;
    max_risk_amount_usd?: number | null;
    clear_max_risk_usd_cap?: boolean;
    reason?: string;
  }) =>
    post<import('../types/api').StrategyProfileSelectResult>('/config/strategy-profile', payload),
  toggleStrategy: (payload: { strategy_id: string; enabled: boolean; reason?: string }) =>
    post<{ status: string; strategy_id: string; enabled: boolean; reloaded: boolean; message: string }>(
      '/config/strategy-toggle',
      payload
    ),

  // Phase 2: Session Browser
  sessions: (source?: string, limit = 50) =>
    get<import('../types/api').ConversationSession[]>(
      `/sessions?limit=${limit}${source ? `&source=${encodeURIComponent(source)}` : ''}`
    ),
  sessionMessages: (sessionId: string, limit = 100) =>
    get<import('../types/api').ConversationMessage[]>(
      `/sessions/${encodeURIComponent(sessionId)}/messages?limit=${limit}`
    ),

  // Read-only redacted system logs
  systemLogs: (file?: string, level = 'INFO', limit = 200) => {
    const params = new URLSearchParams({ level, limit: String(limit) });
    if (file) params.set('file', file);
    return get<{ file: string; available_files: string[]; min_level: string; count: number; lines: { level: string; line: string }[] }>(`/system/logs?${params.toString()}`);
  },

  // Operational Actions
  triggerCycle: (forced = true, reason = 'Triggered from Dashboard') =>
    post<{ status: string; message: string }>('/actions/trigger-cycle', { forced, reason }),
  overrideRisk: (payload: Record<string, unknown>) =>
    post<{ status: string; message: string }>('/actions/override-risk', payload),
  emergencyKill: () =>
    post<{ status: string; message: string }>('/actions/emergency-kill', {}),
  resumeTrading: () =>
    post<{ status: string; message: string }>('/actions/resume-trading', {}),
  createWsTicket: () =>
    post<{ status: string; ticket: string; expires_in_seconds: number; role: string }>('/ws/ticket', {}),
  closePosition: (ticketOrId: { ticket?: number; position_id?: number; volume?: number; percentage?: number; reason?: string }) =>
    post<{ status: string; result: unknown }>('/actions/close-position', ticketOrId),
  breakevenPosition: (ticket: number) =>
    post<{ status: string; message: string }>(`/positions/${ticket}/breakeven`, {}),
  bulkBreakeven: (onlyProfit = true, symbol?: string) =>
    post<{ status: string; message: string }>('/actions/bulk-breakeven', { only_profit: onlyProfit, symbol }),
  killSymbol: (symbol: string) =>
    post<{ status: string; message: string }>(`/actions/kill-symbol/${symbol}`, {}),
  approveTrade: (tradeId: number) =>
    post<{ status: string; message?: string }>(`/actions/approve-trade/${tradeId}`),

  // Phase 5: LangGraph Pipeline Visualizer
  graphState: (cycleId?: string, symbol?: string) => {
    const sp = new URLSearchParams();
    if (cycleId) sp.append('cycle_id', cycleId);
    if (symbol) sp.append('symbol', symbol);
    const qs = sp.toString();
    return get<import('../types/api').GraphStateResponse>(
      `/observability/graph-state${qs ? `?${qs}` : ''}`
    );
  },
  cycleTraceSummary: (cycleId: string) =>
    get<import('../types/api').CycleTraceSummaryResponse>(
      `/traces/cycle/${encodeURIComponent(cycleId)}`
    ),
  playbookTree: () =>
    get<any>('/observability/playbook-tree'),
  promptCacheMetrics: (limit = 10) =>
    get<any>(`/observability/prompt-cache-metrics?limit=${limit}`),
  toolLatencies: () =>
    get<{ tools: any[] }>('/observability/tool-latencies'),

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
    return get<import('../types/api').DecisionReflectionItem[]>(`/memory/reflections${qs ? `?${qs}` : ''}`);
  },
  memoryLessons: (params?: { symbol?: string; status?: string; limit?: number }) => {
    const sp = new URLSearchParams();
    if (params?.symbol) sp.append('symbol', params.symbol);
    if (params?.status) sp.append('status', params.status);
    if (params?.limit) sp.append('limit', String(params.limit));
    const qs = sp.toString();
    return get<import('../types/api').CandidateLessonItem[]>(`/memory/lessons${qs ? `?${qs}` : ''}`);
  },
  memorySearch: (query: string, symbol?: string, limit = 50) =>
    post<import('../types/api').MemorySearchResult>('/memory/search', { query, symbol, limit }),
  memoryPlaybooks: (limit = 50) =>
    get<import('../types/api').PlaybookRuleItem[]>(`/memory/playbooks?limit=${limit}`),

  // Backtest Management & Telemetry
  backtestRuns: (limit = 20, offset = 0) =>
    get<{ total: number; runs: import('../types/api').BacktestRunItem[] }>(
      `/backtest/runs?limit=${limit}&offset=${offset}`
    ),
  backtestRunDetails: (runId: number) =>
    get<import('../types/api').BacktestRunDetails>(`/backtest/runs/${runId}`),
  triggerBacktest: (body: { days: number; mode: string; initial_equity: number; step_hours: number }) =>
    post<{ status: string; message: string }>('/backtest/run', body),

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
    return get<{ count: number; spans: import('../types/api').TraceSpanItem[] }>(`/traces/search${qs ? `?${qs}` : ''}`);
  },
  slowLlmCalls: (thresholdMs = 15000, limit = 20) =>
    get<{ threshold_ms: number; count: number; spans: import('../types/api').SlowLlmSpanItem[] }>(
      `/traces/slow-llm?threshold_ms=${thresholdMs}&limit=${limit}`
    ),
  traceTree: (traceId: string) =>
    get<{ trace_id: string; roots: any[] }>(`/traces/${encodeURIComponent(traceId)}`),

  // Token Context & Turn Cost
  tokenContextTracker: () =>
    get<Record<string, any>>('/tokens/context-tracker'),
  tokenCycles: (cycleId?: string, hours = 24) => {
    const sp = new URLSearchParams();
    if (cycleId) sp.append('cycle_id', cycleId);
    sp.append('hours', String(hours));
    return get<Record<string, any>>(`/tokens/cycles?${sp.toString()}`);
  },
  tokenPerTurnCost: (hours = 24) =>
    get<import('../types/api').TokenTurnCostMetrics>(`/tokens/per-turn-cost?hours=${hours}`),

  // Orders Audit Trail
  orders: (limit = 50, action?: string) =>
    get<import('../types/api').OrderLogItem[]>(
      `/orders?limit=${limit}${action ? `&action=${encodeURIComponent(action)}` : ''}`
    ),

  // SSVP Health Telemetry
  ssvpHealth: () =>
    get<import('../types/api').SSVPHealthMetrics>('/ssvp-health'),

  // Steer Directive
  steer: (body: { message: string; mode?: string; symbols?: string[] }) =>
    post<{ status: string; message: string; mode?: string; injected_at?: string }>('/actions/steer', body),

  // Market Intelligence & Calendar
  calendarEvents: (params?: { currency?: string; impact?: string; days_ahead?: number; limit?: number }) => {
    const sp = new URLSearchParams();
    if (params?.currency) sp.append('currency', params.currency);
    if (params?.impact) sp.append('impact', params.impact);
    if (params?.days_ahead !== undefined) sp.append('days_ahead', String(params.days_ahead));
    if (params?.limit !== undefined) sp.append('limit', String(params.limit));
    const qs = sp.toString();
    return get<import('../types/api').CalendarEventItem[]>(`/calendar/events${qs ? `?${qs}` : ''}`);
  },
  calendarUpcoming: () =>
    get<import('../types/api').CalendarEventItem[]>('/calendar/upcoming'),
  marketCot: (marketCode?: string, limit = 20) =>
    get<import('../types/api').COTReportItem[]>(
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
    return get<import('../types/api').ClassifiedNewsItem[]>(`/news/classified${qs ? `?${qs}` : ''}`);
  },
  newsSentiment: () =>
    get<import('../types/api').AggregatedSentimentItem>('/news/sentiment'),
  skillsList: () =>
    get<{ skills: import('../types/api').SkillCatalogItem[]; total: number }>('/skills'),
  pluginsList: () =>
    get<{ plugins: import('../types/api').PluginCatalogItem[]; total: number }>('/plugins'),
  tearsheetLatest: () =>
    get<import('../types/api').QuantTearsheetItem>('/reports/tearsheet/latest'),

  // Risk Scorecard & Correlation Matrix
  riskScorecard: (symbol = 'EURUSD') =>
    get<import('../types/api').RiskScorecardItem>(`/risk/scorecard?symbol=${encodeURIComponent(symbol)}`),
  riskCorrelationMatrix: () =>
    get<import('../types/api').CorrelationMatrixItem>('/risk/correlation-matrix'),

  // Playbook Mutation History & 1-Click Rollback
  playbookHistory: (name: string) =>
    get<import('../types/api').PlaybookHistoryEntry[]>(`/memory/playbooks/${encodeURIComponent(name)}/history`),
  playbookRollback: (name: string, targetHash?: string) =>
    post<{ status: string; message: string; target_hash?: string }>(
      `/memory/playbooks/${encodeURIComponent(name)}/rollback`,
      { target_hash: targetHash, reason: 'Operator rollback from dashboard' }
    ),

  // Market Intelligence & Sentiment
  marketFedWatch: () =>
    get<import('../types/api').FedWatchResponse>('/market/fedwatch'),
  marketYields: () =>
    get<import('../types/api').YieldsResponse>('/market/yields'),
  marketFearGreed: () =>
    get<import('../types/api').FearGreedResponse>('/market/fear-greed'),
  marketSentimentComposite: () =>
    get<import('../types/api').SentimentCompositeResponse>('/market/sentiment-composite'),

  // Technical Indicators & SMC Structure
  marketIndicators: (symbol: string, timeframe = 'H1') =>
    get<import('../types/api').TechnicalIndicatorsResponse>(
      `/market/indicators/${encodeURIComponent(symbol)}?timeframe=${encodeURIComponent(timeframe)}`
    ),
  marketStructure: (symbol: string, timeframe = 'H4') =>
    get<import('../types/api').MarketStructureResponse>(
      `/market/structure/${encodeURIComponent(symbol)}?timeframe=${encodeURIComponent(timeframe)}`
    ),

  // Position Management & Modification
  positionModify: (ticket: number, body: { sl?: number; tp?: number; comment?: string }) =>
    post<import('../types/api').ModifyPositionResponse>(`/positions/${ticket}/modify`, body),

  // Autonomous Skill Crystallizer & Lifecycle
  skillsCrystallized: () =>
    get<{ skills: import('../types/api').CrystallizedSkillItem[]; total: number }>('/skills/crystallized'),
  skillStats: (name: string) =>
    get<import('../types/api').SkillStatsItem>(`/skills/${encodeURIComponent(name)}/stats`),
  skillCurate: () =>
    post<{ status: string; pruned_skills: any[]; pruned_count: number }>('/skills/curate', {}),
  skillDeprecate: (name: string, reason?: string) =>
    post<{ status: string; skill_name: string; success: boolean }>(
      `/skills/${encodeURIComponent(name)}/deprecate`,
      { reason: reason || 'Operator manual deprecation' }
    ),
  skillCrystallize: (symbol?: string) =>
    post<{ status: string; new_skills: any[]; count: number }>(
      '/skills/crystallize',
      symbol ? { symbol } : {}
    ),

  // Trajectories & Decision Lineage (FASE 5)
  tradeTrajectories: (limit = 50) =>
    get<import('../types/api').TrajectoriesResponse>(`/observability/trajectories?limit=${limit}`),
  cycleLineage: (cycleId: string, targetSeq?: number) => {
    const qs = targetSeq !== undefined ? `?target_seq=${targetSeq}` : '';
    return get<import('../types/api').CycleLineageResponse>(
      `/observability/cycles/${encodeURIComponent(cycleId)}/lineage${qs}`
    );
  },

  // Plugin Marketplace & Harness Lifecycle
  plugins: () =>
    get<import('../types/api').PluginsResponse>('/plugins'),
  pluginCatalog: () =>
    get<import('../types/api').PluginCatalogResponse>('/plugins/catalog'),
  pluginToggle: (pluginId: string, category: string, enabled: boolean) =>
    post<import('../types/api').PluginToggleResponse>('/plugins/toggle', {
      plugin_id: pluginId,
      category,
      enabled,
    }),
  pluginInstall: (packageName: string) =>
    post<import('../types/api').PluginInstallResponse>('/plugins/install', {
      package_name: packageName,
    }),
  pluginUninstall: (packageName: string) =>
    post<{ status: string; output: string; plugins: import('../types/api').PluginItem[] }>('/plugins/uninstall', {
      package_name: packageName,
    }),

  // Benchmark & Model Lab
  benchmarkTasks: () =>
    get<{ total: number; tasks: any[]; categories: string[] }>('/benchmark/tasks'),
  benchmarkModels: () =>
    get<{ candidates: string[]; tiers: Record<string, any>; router_matrix: Record<string, string[]>; defaults: any }>('/benchmark/models'),
  benchmarkRuns: (limit = 20, offset = 0) =>
    get<{ total: number; runs: any[] }>(`/benchmark/runs?limit=${limit}&offset=${offset}`),
  benchmarkRunDetail: (runId: number) =>
    get<{ run: any; total_results: number; report_markdown: string; results: any[] }>(`/benchmark/runs/${runId}`),
  benchmarkQuadrant: (runId: number) =>
    get<{ run_id: number; points: any[] }>(`/benchmark/quadrant/${runId}`),
  benchmarkLeaderboard: (runId?: number) =>
    get<{ run_id: number; leaderboard: any[] }>(runId ? `/benchmark/leaderboard?run_id=${runId}` : '/benchmark/leaderboard'),
  benchmarkRunTrigger: (req: any) =>
    post<{ status: string; message: string; tasks_count: number; models_count: number }>('/benchmark/run', req),
  benchmarkCompare: (taskId: string, limit = 50) =>
    get<{ task_id: string; total_evaluations: number; comparisons: any[] }>(`/benchmark/compare?task_id=${encodeURIComponent(taskId)}&limit=${limit}`),

  // Market Candles (OHLCV) & Structure Levels (SMC + TimesFM)
  marketCandles: (symbol: string, timeframe = 'H4', count = 150) =>
    get<{ symbol: string; timeframe: string; count: number; candles: Array<{ time: number; open: number; high: number; low: number; close: number; volume: number }> }>(
      `/market/candles/${encodeURIComponent(symbol)}?timeframe=${encodeURIComponent(timeframe)}&count=${count}`
    ),

  // Manual Order Management & Batch Liquidation
  previewManualOrder: (req: { symbol: string; direction: 'buy' | 'sell' | 'BUY' | 'SELL'; volume?: number; price?: number; sl?: number; tp?: number }) =>
    post<{
      symbol: string;
      direction: string;
      entry_price: number;
      sl?: number;
      tp?: number;
      volume: number;
      sl_distance_pips?: number;
      tp_distance_pips?: number;
      estimated_risk_usd?: number;
      estimated_reward_usd?: number;
      rr_ratio?: number;
      margin_required?: number;
      risk_gate_allowed: boolean;
      risk_gate_reason: string;
      preview_token?: string;
      expires_at?: number;
      is_paper?: boolean;
    }>('/orders/preview', req),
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
    post<{ status: string; message: string; ticket?: number; price?: number }>('/orders/submit', req),
  closeBatchPositions: (req: { symbol?: string; tickets?: number[]; close_all?: boolean; filter_type?: string; reason?: string }) =>
    post<{ status: string; message: string; closed_count?: number; failed_count?: number }>('/actions/close-batch', req),

  // Phase 4: 1-Click Decision Dossier
  decisionDossier: (analysisId: number | string, ticket?: number) =>
    get<import('../types/api').DecisionDossierData>(
      `/analysis/decision-dossier/${encodeURIComponent(String(analysisId))}${ticket ? `?ticket=${ticket}` : ''}`
    ),

  // Institutional Chart Workspace & Indicator Studio
  getChartConfig: () =>
    get<import('../types/api').ChartConfigBundleResponse>('/market/chart-config'),
  saveChartConfig: (
    scope: 'global' | 'symbol',
    config: import('../types/api').ChartWorkspaceConfig,
    symbol?: string
  ) =>
    put<{
      status: string;
      scope: string;
      symbol?: string;
      config: import('../types/api').ChartWorkspaceConfig;
    }>('/market/chart-config', { scope, symbol, config }),
  deleteChartConfigOverride: (symbol: string) =>
    del<{ status: string; symbol: string }>(`/market/chart-config/${encodeURIComponent(symbol)}`),
  marketChartWorkspace: (symbol: string, timeframe?: string, count = 250) =>
    get<import('../types/api').ChartWorkspacePayload>(
      `/market/chart-workspace/${encodeURIComponent(symbol)}?count=${count}${
        timeframe ? `&timeframe=${encodeURIComponent(timeframe)}` : ''
      }`
    ),
};
