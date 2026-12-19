import { apiDel, apiGet, apiGetText, apiPatch, apiPost, apiPostForm, apiPut, ensureLocalSessionToken } from './apiClient';
import { coreAndTradingApi } from './apiCore';
import { onboardingRemoteApi } from './apiOnboardingRemote';
import type {
  AgentDirectiveCreateRequest,
  AgentDirectiveListResponse,
  AgentDirectiveResponse,
  AgentFeedbackListResponse,
  AgentGroupChatRequest,
  AgentGroupChatResponse,
  AgentGroupMessagesResponse,
  AgentHierarchyResponse,
  AgentInterruptClearResponse,
  AgentInterruptResponse,
  AgentMemoriesResponse,
  AgentMemoryMutationResponse,
  AgentMemoryUpdateRequest,
  AgentMemoryUpsertRequest,
  AgentTaskReportsResponse,
  AggregatedSentimentResponse,
  AutonomousIncidentListResponse,
  BacktestRunDetailsResponse,
  BacktestRunRequest,
  BacktestRunsResponse,
  BacktestTriggerResponse,
  BenchmarkApplyWinnerRequest,
  BenchmarkCompareResponse,
  BenchmarkLeaderboardResponse,
  BenchmarkModelsResponse,
  BenchmarkQuadrantResponse,
  BenchmarkRunDetailResponse,
  BenchmarkRunRequest,
  BenchmarkRunsResponse,
  BenchmarkTasksResponse,
  BenchmarkTriggerResponse,
  BudgetAndLimitsResponse,
  BudgetAndLimitsUpdateRequest,
  COTReportItem,
  CalendarEventItem,
  CandidateLessonItem,
  ChartConfigBundleResponse,
  ChartConfigDeleteResponse,
  ChartConfigSaveResponse,
  ChartDrawingCreateRequest,
  ChartDrawingListResponse,
  ChartDrawingMutationResponse,
  ChartDrawingUpdateRequest,
  ChartWorkspaceResponse,
  ClassifiedNewsItem,
  ConfigSettingsResponse,
  ConfigUpdateResponse,
  CookieSessionActionResponse,
  CookieSessionTestResponse,
  CookieSessionUploadRequest,
  CookieSessionsListResponse,
  CoreMemoryLayersResponse,
  CorrelationMatrixResponse,
  CredentialEnvListResponse,
  CredentialEnvMutationResponse,
  CrystallizedSkillsResponse,
  CustomBacktestAnalyticsResponse,
  CustomIndicatorDeleteResponse,
  CustomIndicatorExportMql5Response,
  CustomIndicatorItem,
  CustomIndicatorListResponse,
  CustomIndicatorMutationResponse,
  CustomIndicatorUpsertRequest,
  CustomIndicatorValidateRequest,
  CustomIndicatorValidateResponse,
  CustomModelCreateRequest,
  CustomStrategiesListResponse,
  CustomStrategyDeleteResponse,
  CustomStrategyItem,
  CustomStrategyMutationResponse,
  CustomStrategyUpsertRequest,
  CycleLineageResponse,
  CycleTraceSummaryResponse,
  DecisionDossierResponse,
  DecisionReflectionItem,
  ExecutiveDigestResponse,
  FearGreedResponse,
  FedWatchResponse,
  GraphStateResponse,
  IndicatorCatalogResponse,
  ManualOrderPreviewResponse,
  ManualOrderSubmitResponse,
  MarketCandlesResponse,
  MarketStructureResponse,
  McpClientMutationResponse,
  McpClientServerUpsertRequest,
  McpClientTestResponse,
  McpClientsListResponse,
  McpToolsResponse,
  MemorySearchResponse,
  MissionActionResponse,
  MissionApprovalActionRequest,
  MissionApprovalActionResponse,
  MissionDeliverablesResponse,
  MissionDetailResponse,
  MissionExtendRequest,
  MissionListResponse,
  MissionSteerRequest,
  MissionSteerResponse,
  ModelCatalogMutationResponse,
  ModelCatalogResponse,
  ModelDiscoverTriggerRequest,
  ModelDiscoveryResponse,
  ModelImportRequest,
  ModelImportResponse,
  ModelTestResponse,
  ModelUpdateRequest,
  NewsFeedResponse,
  NewsFetchFullResponse,
  OrderLogItem,
  OrchestrationStatusResponse,
  PendingOrderModifyRequest,
  PendingOrderMutationResponse,
  PendingOrdersResponse,
  PlaybookHistoryEntry,
  PlaybookRollbackResponse,
  PlaybookRuleItem,
  PlaybookTreeResponse,
  PluginCatalogResponse,
  PluginInstallResponse,
  PluginToggleResponse,
  PluginsResponse,
  ProactiveProposalDecideRequest,
  ProactiveProposalListResponse,
  ProactiveProposalResponse,
  PromptCacheMetricsResponse,
  ProviderDetailResponse,
  ProviderListResponse,
  ProviderMutationResponse,
  ProviderProbeResponse,
  ProviderUpsertRequest,
  QuantTearsheetResponse,
  RiskScorecardResponse,
  SSVPHealthResponse,
  SentimentCompositeResponse,
  SkillActionResponse,
  SkillConsumersResponse,
  SkillCreateRequest,
  SkillDetailResponse,
  SkillStatsResponse,
  SkillUpdateRequest,
  SkillsCatalogResponse,
  SlowLlmResponse,
  StrategyAiDraftRequest,
  StrategyAiDraftResponse,
  StrategyValidateRequest,
  StrategyValidateResponse,
  StrategyProfileRollbackResponse,
  StrategyProfileSelectResponse,
  StrategyProfilesResponse,
  StrategyToggleResponse,
  TaskRolePatchRequest,
  TaskRoleUpdateResponse,
  TechnicalIndicatorsResponse,
  ToolLatenciesResponse,
  TraceSearchResponse,
  TraceTreeResponse,
  TradeHistoryResponse,
  TradingActionResponse,
  TrajectoriesResponse,
  TwitterFeedResponse,
  UiPreferencesResponse,
  UiPreferencesUpdateRequest,
  UnifiedSignalsResponse,
  UploadRefResponse,
  YieldsResponse,
} from '../types/openapi';
import type { ChartWorkspaceConfig } from '../types/ui';

export {
  AUTH_TOKEN_CHANGED_EVENT,
  ApiError,
  clearStoredToken,
  getStoredToken,
  isAuthStatusError,
  setStoredToken,
  setTokenStorageType,
  type TokenStorageType,
} from './apiClient';

export function encodeModelPath(modelId: string): string {
  return encodeURIComponent(modelId);
}

export const api = {
  ...coreAndTradingApi,
  ...onboardingRemoteApi,
  ensureLocalSession: ensureLocalSessionToken,

  configSettings: () => apiGet<ConfigSettingsResponse>('/config/settings'),
  configSchema: () => apiGet<Record<string, unknown>>('/config/schema'),
  updateConfigSettings: (
    settings: Record<string, unknown>,
    reason?: string,
    extra?: { force_graduation_override?: boolean; override_reason?: string }
  ) => apiPut<ConfigUpdateResponse>('/config/settings', { settings, reason, ...(extra || {}) }),
  strategyProfiles: () => apiGet<StrategyProfilesResponse>('/config/strategy-profiles'),
  selectStrategyProfile: (payload: {
    profile_id: string;
    decision_mode?: string;
    max_risk_amount_usd?: number | null;
    clear_max_risk_usd_cap?: boolean;
    reason?: string;
  }) => apiPost<StrategyProfileSelectResponse>('/config/strategy-profile', payload),
  toggleStrategy: (payload: { strategy_id: string; enabled: boolean; reason?: string }) =>
    apiPost<StrategyToggleResponse>('/config/strategy-toggle', payload),
  rollbackStrategyProfile: () =>
    apiPost<StrategyProfileRollbackResponse>('/config/strategy-profile/rollback', {}),

  graphState: (cycleId?: string, symbol?: string) => {
    const sp = new URLSearchParams();
    if (cycleId) sp.append('cycle_id', cycleId);
    if (symbol) sp.append('symbol', symbol);
    const qs = sp.toString();
    return apiGet<GraphStateResponse>(`/observability/graph-state${qs ? `?${qs}` : ''}`);
  },
  cycleTraceSummary: (cycleId: string) => apiGet<CycleTraceSummaryResponse>(`/traces/cycle/${encodeURIComponent(cycleId)}`),
  playbookTree: () => apiGet<PlaybookTreeResponse>('/observability/playbook-tree'),
  promptCacheMetrics: (limit = 10) => apiGet<PromptCacheMetricsResponse>(`/observability/prompt-cache-metrics?limit=${limit}`),
  toolLatencies: () => apiGet<ToolLatenciesResponse>('/observability/tool-latencies'),

  memoryReflections: (params?: { symbol?: string; limit?: number; profitable_only?: boolean; whatif_only?: boolean; search?: string }) => {
    const sp = new URLSearchParams();
    if (params?.symbol) sp.append('symbol', params.symbol);
    if (params?.limit) sp.append('limit', String(params.limit));
    if (params?.profitable_only !== undefined) sp.append('profitable_only', String(params.profitable_only));
    if (params?.whatif_only !== undefined) sp.append('whatif_only', String(params.whatif_only));
    if (params?.search) sp.append('search', params.search);
    const qs = sp.toString();
    return apiGet<DecisionReflectionItem[]>(`/memory/reflections${qs ? `?${qs}` : ''}`);
  },
  memoryLessons: (params?: { symbol?: string; status?: string; limit?: number }) => {
    const sp = new URLSearchParams();
    if (params?.symbol) sp.append('symbol', params.symbol);
    if (params?.status) sp.append('status', params.status);
    if (params?.limit) sp.append('limit', String(params.limit));
    const qs = sp.toString();
    return apiGet<CandidateLessonItem[]>(`/memory/lessons${qs ? `?${qs}` : ''}`);
  },
  memorySearch: (query: string, symbol?: string, limit = 50) => apiPost<MemorySearchResponse>('/memory/search', { query, symbol, limit }),
  memoryPlaybooks: (limit = 50) => apiGet<PlaybookRuleItem[]>(`/memory/playbooks?limit=${limit}`),

  backtestRuns: (limit = 20, offset = 0) => apiGet<BacktestRunsResponse>(`/backtest/runs?limit=${limit}&offset=${offset}`),
  backtestRunDetails: (runId: number) => apiGet<BacktestRunDetailsResponse>(`/backtest/runs/${runId}`),
  triggerBacktest: (body: BacktestRunRequest) => apiPost<BacktestTriggerResponse>('/backtest/run', body),
  backtestIndicators: () => apiGet<IndicatorCatalogResponse>('/backtest/indicators'),
  customStrategies: (activeOnly = false) =>
    apiGet<CustomStrategiesListResponse>(activeOnly ? '/backtest/strategies?active_only=true' : '/backtest/strategies'),
  customStrategy: (strategyId: string) =>
    apiGet<CustomStrategyItem>(`/backtest/strategies/${encodeURIComponent(strategyId)}`),
  createCustomStrategy: (body: CustomStrategyUpsertRequest) =>
    apiPost<CustomStrategyMutationResponse>('/backtest/strategies', body),
  updateCustomStrategy: (strategyId: string, body: CustomStrategyUpsertRequest) =>
    apiPut<CustomStrategyMutationResponse>(`/backtest/strategies/${encodeURIComponent(strategyId)}`, body),
  deleteCustomStrategy: (strategyId: string) =>
    apiDel<CustomStrategyDeleteResponse>(`/backtest/strategies/${encodeURIComponent(strategyId)}`),
  validateCustomStrategy: (body: StrategyValidateRequest) =>
    apiPost<StrategyValidateResponse>('/backtest/strategies/validate', body),
  aiDraftStrategy: (body: StrategyAiDraftRequest) =>
    apiPost<StrategyAiDraftResponse>('/backtest/strategies/ai-draft', body),
  exportStrategyPython: (strategyId: string) =>
    apiPost<StrategyValidateResponse>(`/backtest/strategies/${encodeURIComponent(strategyId)}/export-python`, {}),
  backtestRunAnalytics: (runId: number) =>
    apiGet<CustomBacktestAnalyticsResponse>(`/backtest/runs/${runId}/analytics`),

  searchTraces: (params?: { kind?: string; min_duration_ms?: number; status?: string; provider?: string; model?: string; limit?: number }) => {
    const sp = new URLSearchParams();
    if (params?.kind) sp.append('kind', params.kind);
    if (params?.min_duration_ms !== undefined) sp.append('min_duration_ms', String(params.min_duration_ms));
    if (params?.status) sp.append('status', params.status);
    if (params?.provider) sp.append('provider', params.provider);
    if (params?.model) sp.append('model', params.model);
    if (params?.limit) sp.append('limit', String(params.limit));
    const qs = sp.toString();
    return apiGet<TraceSearchResponse>(`/traces/search${qs ? `?${qs}` : ''}`);
  },
  slowLlmCalls: (thresholdMs = 15000, limit = 20) => apiGet<SlowLlmResponse>(`/traces/slow-llm?threshold_ms=${thresholdMs}&limit=${limit}`),
  traceTree: (traceId: string) => apiGet<TraceTreeResponse>(`/traces/${encodeURIComponent(traceId)}`),
  orders: (limit = 50, action?: string) => apiGet<OrderLogItem[]>(`/orders?limit=${limit}${action ? `&action=${encodeURIComponent(action)}` : ''}`),
  ssvpHealth: () => apiGet<SSVPHealthResponse>('/ssvp-health'),

  calendarEvents: (params?: { currency?: string; impact?: string; days_ahead?: number; limit?: number }) => {
    const sp = new URLSearchParams();
    if (params?.currency) sp.append('currency', params.currency);
    if (params?.impact) sp.append('impact', params.impact);
    if (params?.days_ahead !== undefined) sp.append('days_ahead', String(params.days_ahead));
    if (params?.limit !== undefined) sp.append('limit', String(params.limit));
    const qs = sp.toString();
    return apiGet<CalendarEventItem[]>(`/calendar/events${qs ? `?${qs}` : ''}`);
  },
  calendarUpcoming: () => apiGet<CalendarEventItem[]>('/calendar/upcoming'),
  marketCot: (marketCode?: string, limit = 20) =>
    apiGet<COTReportItem[]>(`/market/cot?limit=${limit}${marketCode ? `&market_code=${encodeURIComponent(marketCode)}` : ''}`),
  newsClassified: (params?: { symbol?: string; sentiment?: string; impact?: string; hours?: number; limit?: number }) => {
    const sp = new URLSearchParams();
    if (params?.symbol) sp.append('symbol', params.symbol);
    if (params?.sentiment) sp.append('sentiment', params.sentiment);
    if (params?.impact) sp.append('impact', params.impact);
    if (params?.hours !== undefined) sp.append('hours', String(params.hours));
    if (params?.limit !== undefined) sp.append('limit', String(params.limit));
    const qs = sp.toString();
    return apiGet<ClassifiedNewsItem[]>(`/news/classified${qs ? `?${qs}` : ''}`);
  },
  newsSentiment: () => apiGet<AggregatedSentimentResponse>('/news/sentiment'),
  skillsList: () => apiGet<SkillsCatalogResponse>('/skills'),
  pluginsList: () => apiGet<PluginsResponse>('/plugins'),
  tearsheetLatest: () => apiGet<QuantTearsheetResponse>('/reports/tearsheet/latest'),
  riskScorecard: (symbol?: string) =>
    apiGet<RiskScorecardResponse>(
      symbol ? `/risk/scorecard?symbol=${encodeURIComponent(symbol)}` : '/risk/scorecard'
    ),
  riskCorrelationMatrix: () => apiGet<CorrelationMatrixResponse>('/risk/correlation-matrix'),
  playbookHistory: (name: string) => apiGet<PlaybookHistoryEntry[]>(`/memory/playbooks/${encodeURIComponent(name)}/history`),
  playbookRollback: (name: string, targetHash?: string) =>
    apiPost<PlaybookRollbackResponse>(`/memory/playbooks/${encodeURIComponent(name)}/rollback`, {
      target_hash: targetHash,
      reason: 'Operator rollback from dashboard',
    }),
  marketFedWatch: () => apiGet<FedWatchResponse>('/market/fedwatch'),
  marketYields: () => apiGet<YieldsResponse>('/market/yields'),
  marketFearGreed: () => apiGet<FearGreedResponse>('/market/fear-greed'),
  marketSentimentComposite: () => apiGet<SentimentCompositeResponse>('/market/sentiment-composite'),
  marketIndicators: (symbol: string, timeframe = 'H1') =>
    apiGet<TechnicalIndicatorsResponse>(`/market/indicators/${encodeURIComponent(symbol)}?timeframe=${encodeURIComponent(timeframe)}`),
  marketStructure: (symbol: string, timeframe = 'H4') =>
    apiGet<MarketStructureResponse>(`/market/structure/${encodeURIComponent(symbol)}?timeframe=${encodeURIComponent(timeframe)}`),
  positionModify: (ticket: number, body: { sl?: number; tp?: number; comment?: string }) =>
    apiPost<TradingActionResponse>(`/positions/${ticket}/modify`, body),
  skillsCrystallized: () => apiGet<CrystallizedSkillsResponse>('/skills/crystallized'),
  skillStats: (name: string) => apiGet<SkillStatsResponse>(`/skills/${encodeURIComponent(name)}/stats`),
  skillCurate: () => apiPost<SkillActionResponse>('/skills/curate', {}),
  skillDeprecate: (name: string, reason?: string) =>
    apiPost<SkillActionResponse>(`/skills/${encodeURIComponent(name)}/deprecate`, { reason: reason || 'Operator manual deprecation' }),
  skillCrystallize: (symbol?: string) => apiPost<SkillActionResponse>('/skills/crystallize', symbol ? { symbol } : {}),
  tradeTrajectories: (limit = 50) => apiGet<TrajectoriesResponse>(`/observability/trajectories?limit=${limit}`),
  cycleLineage: (cycleId: string, targetSeq?: number) => {
    const qs = targetSeq !== undefined ? `?target_seq=${targetSeq}` : '';
    return apiGet<CycleLineageResponse>(`/observability/cycles/${encodeURIComponent(cycleId)}/lineage${qs}`);
  },
  plugins: () => apiGet<PluginsResponse>('/plugins'),
  pluginCatalog: () => apiGet<PluginCatalogResponse>('/plugins/catalog'),
  pluginSchema: (pluginId: string) =>
    apiGet<Record<string, unknown>>(`/config/plugins/${encodeURIComponent(pluginId)}/schema`),
  pluginToggle: (pluginId: string, category: string, enabled: boolean) =>
    apiPost<PluginToggleResponse>('/plugins/toggle', { plugin_id: pluginId, category, enabled }),
  pluginInstall: (packageName: string) => apiPost<PluginInstallResponse>('/plugins/install', { package_name: packageName }),
  pluginUninstall: (packageName: string) => apiPost<PluginInstallResponse>('/plugins/uninstall', { package_name: packageName }),
  benchmarkTasks: () => apiGet<BenchmarkTasksResponse>('/benchmark/tasks'),
  benchmarkModels: () => apiGet<BenchmarkModelsResponse>('/benchmark/models'),
  benchmarkRuns: (limit = 20, offset = 0) => apiGet<BenchmarkRunsResponse>(`/benchmark/runs?limit=${limit}&offset=${offset}`),
  benchmarkRunDetail: (runId: number) => apiGet<BenchmarkRunDetailResponse>(`/benchmark/runs/${runId}`),
  benchmarkQuadrant: (runId: number) => apiGet<BenchmarkQuadrantResponse>(`/benchmark/quadrant/${runId}`),
  benchmarkLeaderboard: (runId?: number) =>
    apiGet<BenchmarkLeaderboardResponse>(runId ? `/benchmark/leaderboard?run_id=${runId}` : '/benchmark/leaderboard'),
  benchmarkRunTrigger: (req: BenchmarkRunRequest) => apiPost<BenchmarkTriggerResponse>('/benchmark/run', req),
  benchmarkCompare: (taskId: string, limit = 50) =>
    apiGet<BenchmarkCompareResponse>(`/benchmark/compare?task_id=${encodeURIComponent(taskId)}&limit=${limit}`),
  benchmarkApplyWinner: (req: BenchmarkApplyWinnerRequest) =>
    apiPost<TaskRoleUpdateResponse>('/benchmark/apply-winner', req),
  marketCandles: (symbol: string, timeframe = 'H4', count = 150) =>
    apiGet<MarketCandlesResponse>(`/market/candles/${encodeURIComponent(symbol)}?timeframe=${encodeURIComponent(timeframe)}&count=${count}`),
  previewManualOrder: (
    req: {
      symbol: string;
      direction: 'buy' | 'sell' | 'BUY' | 'SELL';
      volume?: number;
      price?: number;
      sl?: number;
      tp?: number;
      order_type?: string;
      expiration_utc?: string | null;
    },
    options?: { signal?: AbortSignal },
  ) => apiPost<ManualOrderPreviewResponse>('/orders/preview', req, options),
  submitManualOrder: (req: {
    symbol: string;
    direction: 'buy' | 'sell' | 'BUY' | 'SELL';
    volume: number;
    price?: number;
    sl?: number;
    tp?: number;
    comment?: string;
    order_type?: string;
    expiration_utc?: string | null;
    is_paper?: boolean;
    preview_token?: string;
    token_expires_at?: number;
  }) => apiPost<ManualOrderSubmitResponse>('/orders/submit', req),
  pendingOrders: (params?: { symbol?: string; is_paper?: boolean }) => {
    const qs = new URLSearchParams();
    if (params?.symbol) qs.set('symbol', params.symbol);
    if (params?.is_paper !== undefined) qs.set('is_paper', String(params.is_paper));
    const suffix = qs.toString();
    return apiGet<PendingOrdersResponse>(`/orders/pending${suffix ? `?${suffix}` : ''}`);
  },
  modifyPendingOrder: (ticket: number | string, req: PendingOrderModifyRequest) =>
    apiPut<PendingOrderMutationResponse>(`/orders/pending/${encodeURIComponent(String(ticket))}`, req),
  cancelPendingOrder: (ticket: number | string, reason?: string) => {
    const qs = reason ? `?reason=${encodeURIComponent(reason)}` : '';
    return apiDel<PendingOrderMutationResponse>(`/orders/pending/${encodeURIComponent(String(ticket))}${qs}`);
  },
  marketDrawings: (symbol: string, timeframe?: string) => {
    const qs = timeframe ? `?timeframe=${encodeURIComponent(timeframe)}` : '';
    return apiGet<ChartDrawingListResponse>(`/market/drawings/${encodeURIComponent(symbol)}${qs}`);
  },
  createMarketDrawing: (symbol: string, req: ChartDrawingCreateRequest) =>
    apiPost<ChartDrawingMutationResponse>(`/market/drawings/${encodeURIComponent(symbol)}`, req),
  updateMarketDrawing: (drawingId: string, req: ChartDrawingUpdateRequest) =>
    apiPut<ChartDrawingMutationResponse>(`/market/drawings/${encodeURIComponent(drawingId)}`, req),
  deleteMarketDrawing: (drawingId: string) =>
    apiDel<ChartDrawingMutationResponse>(`/market/drawings/${encodeURIComponent(drawingId)}`),
  tradeHistory: (params?: {
    symbol?: string;
    mode?: string;
    source?: string;
    strategy_id?: string;
    date_from?: string;
    date_to?: string;
    limit?: number;
    offset?: number;
  }) => {
    const qs = new URLSearchParams();
    if (params?.symbol) qs.set('symbol', params.symbol);
    if (params?.mode) qs.set('mode', params.mode);
    if (params?.source) qs.set('source', params.source);
    if (params?.strategy_id) qs.set('strategy_id', params.strategy_id);
    if (params?.date_from) qs.set('date_from', params.date_from);
    if (params?.date_to) qs.set('date_to', params.date_to);
    if (params?.limit !== undefined) qs.set('limit', String(params.limit));
    if (params?.offset !== undefined) qs.set('offset', String(params.offset));
    const suffix = qs.toString();
    return apiGet<TradeHistoryResponse>(`/trades/history${suffix ? `?${suffix}` : ''}`);
  },
  exportTradeHistoryCsv: (params?: {
    symbol?: string;
    mode?: string;
    source?: string;
    strategy_id?: string;
    date_from?: string;
    date_to?: string;
  }) => {
    const qs = new URLSearchParams();
    if (params?.symbol) qs.set('symbol', params.symbol);
    if (params?.mode) qs.set('mode', params.mode);
    if (params?.source) qs.set('source', params.source);
    if (params?.strategy_id) qs.set('strategy_id', params.strategy_id);
    if (params?.date_from) qs.set('date_from', params.date_from);
    if (params?.date_to) qs.set('date_to', params.date_to);
    const suffix = qs.toString();
    return apiGetText(`/trades/history/export${suffix ? `?${suffix}` : ''}`);
  },
  closeBatchPositions: (req: { symbol?: string; tickets?: number[]; close_all?: boolean; filter_type?: string; reason?: string }) =>
    apiPost<TradingActionResponse>('/actions/close-batch', req),
  decisionDossier: (analysisId: number | string, ticket?: number) =>
    apiGet<DecisionDossierResponse>(`/analysis/decision-dossier/${encodeURIComponent(String(analysisId))}${ticket ? `?ticket=${ticket}` : ''}`),
  getChartConfig: () => apiGet<ChartConfigBundleResponse>('/market/chart-config'),
  saveChartConfig: (scope: 'global' | 'symbol', config: ChartWorkspaceConfig, symbol?: string) =>
    apiPut<ChartConfigSaveResponse>('/market/chart-config', { scope, symbol, config }),
  deleteChartConfigOverride: (symbol: string) => apiDel<ChartConfigDeleteResponse>(`/market/chart-config/${encodeURIComponent(symbol)}`),
  marketChartWorkspace: (symbol: string, timeframe?: string, count = 250) =>
    apiGet<ChartWorkspaceResponse>(`/market/chart-workspace/${encodeURIComponent(symbol)}?count=${count}${timeframe ? `&timeframe=${encodeURIComponent(timeframe)}` : ''}`),
  customIndicators: (activeOnly = false) =>
    apiGet<CustomIndicatorListResponse>(activeOnly ? '/market/custom-indicators?active_only=true' : '/market/custom-indicators'),
  customIndicator: (indicatorId: string) =>
    apiGet<CustomIndicatorItem>(`/market/custom-indicators/${encodeURIComponent(indicatorId)}`),
  validateCustomIndicator: (body: CustomIndicatorValidateRequest) =>
    apiPost<CustomIndicatorValidateResponse>('/market/custom-indicators/validate', body),
  createCustomIndicator: (body: CustomIndicatorUpsertRequest) =>
    apiPost<CustomIndicatorMutationResponse>('/market/custom-indicators', body),
  updateCustomIndicator: (indicatorId: string, body: CustomIndicatorUpsertRequest) =>
    apiPut<CustomIndicatorMutationResponse>(`/market/custom-indicators/${encodeURIComponent(indicatorId)}`, body),
  deleteCustomIndicator: (indicatorId: string) =>
    apiDel<CustomIndicatorDeleteResponse>(`/market/custom-indicators/${encodeURIComponent(indicatorId)}`),
  exportCustomIndicatorMql5: (indicatorId: string) =>
    apiGet<CustomIndicatorExportMql5Response>(`/market/custom-indicators/${encodeURIComponent(indicatorId)}/export-mql5`),

  // Workspace 1: Model & Provider Catalog, Discovery & Live Task-Role Sync
  configModels: () => apiGet<ModelCatalogResponse>('/config/models'),
  modelDiscovery: () => apiGet<ModelDiscoveryResponse>('/config/models/discovery'),
  discoverModels: (payload: ModelDiscoverTriggerRequest = {}) =>
    apiPost<ModelDiscoveryResponse>('/config/models/discover', payload),
  importModels: (payload: ModelImportRequest) =>
    apiPost<ModelImportResponse>('/config/models/import', payload),
  upsertCustomModel: (payload: CustomModelCreateRequest) =>
    apiPost<ModelCatalogMutationResponse>('/config/models', payload),
  updateCustomModel: (modelId: string, payload: ModelUpdateRequest) =>
    apiPut<ModelCatalogMutationResponse>(`/config/models/${encodeModelPath(modelId)}`, payload),
  deleteCustomModel: (modelId: string, replaceWith?: string) => {
    const qs = replaceWith ? `?replace_with=${encodeURIComponent(replaceWith)}` : '';
    return apiDel<ModelCatalogMutationResponse>(`/config/models/${encodeModelPath(modelId)}${qs}`);
  },
  configProviders: (includeDisabled = true) =>
    apiGet<ProviderListResponse>(`/config/providers?include_disabled=${includeDisabled}`),
  configProviderDetail: (providerId: string) =>
    apiGet<ProviderDetailResponse>(`/config/providers/${encodeURIComponent(providerId)}`),
  upsertProvider: (payload: ProviderUpsertRequest) =>
    apiPost<ProviderMutationResponse>('/config/providers', payload),
  updateProvider: (providerId: string, payload: ProviderUpsertRequest) =>
    apiPut<ProviderMutationResponse>(`/config/providers/${encodeURIComponent(providerId)}`, payload),
  deleteProvider: (providerId: string, forceCascade = false) =>
    apiDel<ProviderMutationResponse>(`/config/providers/${encodeURIComponent(providerId)}?force_cascade=${forceCascade}`),
  testProviderConnection: (providerId: string, timeoutSeconds = 15) =>
    apiPost<ProviderProbeResponse>(`/config/providers/${encodeURIComponent(providerId)}/test`, { timeout_seconds: timeoutSeconds }),
  patchTaskRole: (role: string, payload: TaskRolePatchRequest) =>
    apiPatch<TaskRoleUpdateResponse>(`/config/task-roles/${encodeURIComponent(role)}`, payload),

  // Workspace 1: Hierarchical Sub-Agents & Cooperative Interrupt
  agentsHierarchy: () => apiGet<AgentHierarchyResponse>('/agents/hierarchy'),
  agentGroupMessages: (groupId: string, limit = 100) =>
    apiGet<AgentGroupMessagesResponse>(`/agents/groups/${encodeURIComponent(groupId)}/messages?limit=${limit}`),
  agentGroupReports: (groupId: string, limit = 50) =>
    apiGet<AgentTaskReportsResponse>(`/agents/groups/${encodeURIComponent(groupId)}/reports?limit=${limit}`),
  sendAgentGroupChat: (groupId: string, payload: AgentGroupChatRequest) =>
    apiPost<AgentGroupChatResponse>(`/agents/groups/${encodeURIComponent(groupId)}/chat`, payload),
  interruptAgentGroup: (groupId: string, reason?: string) =>
    apiPost<AgentInterruptResponse>(`/agents/groups/${encodeURIComponent(groupId)}/interrupt`, reason ? { reason } : {}),
  clearAgentGroupInterrupt: (groupId: string) =>
    apiDel<AgentInterruptClearResponse>(`/agents/groups/${encodeURIComponent(groupId)}/interrupt`),
  orchestrationStatus: () => apiGet<OrchestrationStatusResponse>('/orchestration/status'),
  orchestrationDirectives: (groupId?: string, status?: string, limit = 50) => {
    const sp = new URLSearchParams();
    if (groupId) sp.set('group_id', groupId);
    if (status) sp.set('status', status);
    sp.set('limit', String(limit));
    return apiGet<AgentDirectiveListResponse>(`/orchestration/directives?${sp.toString()}`);
  },
  createOrchestrationDirective: (payload: AgentDirectiveCreateRequest) =>
    apiPost<AgentDirectiveResponse>('/orchestration/directives', payload),
  orchestrationIncidents: (status?: string, limit = 50) =>
    apiGet<AutonomousIncidentListResponse>(
      `/orchestration/incidents?limit=${limit}${status ? `&status=${encodeURIComponent(status)}` : ''}`,
    ),
  orchestrationProposals: (status?: string, limit = 50) =>
    apiGet<ProactiveProposalListResponse>(
      `/orchestration/proposals?limit=${limit}${status ? `&status=${encodeURIComponent(status)}` : ''}`,
    ),
  decideOrchestrationProposal: (proposalId: string, payload: ProactiveProposalDecideRequest) =>
    apiPost<ProactiveProposalResponse>(`/orchestration/proposals/${encodeURIComponent(proposalId)}/decide`, payload),
  orchestrationFeedback: (groupId?: string, targetRole?: string, limit = 50) => {
    const sp = new URLSearchParams();
    if (groupId) sp.set('group_id', groupId);
    if (targetRole) sp.set('target_role', targetRole);
    sp.set('limit', String(limit));
    return apiGet<AgentFeedbackListResponse>(`/orchestration/feedback?${sp.toString()}`);
  },
  triggerExecutiveDigest: () => apiPost<ExecutiveDigestResponse>('/orchestration/digest/trigger', {}),

  // Workspace 1: Per-Agent Isolated Memories & Core Layers
  memoryCoreLayers: (chronicleLimit = 30) =>
    apiGet<CoreMemoryLayersResponse>(`/memory/core-layers?chronicle_limit=${chronicleLimit}`),
  agentMemories: (agentId: string, includeInactive = false) =>
    apiGet<AgentMemoriesResponse>(`/memory/agents/${encodeURIComponent(agentId)}?include_inactive=${includeInactive}`),
  upsertAgentMemory: (agentId: string, payload: AgentMemoryUpsertRequest) =>
    apiPost<AgentMemoryMutationResponse>(`/memory/agents/${encodeURIComponent(agentId)}`, payload),
  updateAgentMemory: (agentId: string, memoryId: number, payload: AgentMemoryUpdateRequest) =>
    apiPut<AgentMemoryMutationResponse>(`/memory/agents/${encodeURIComponent(agentId)}/${memoryId}`, payload),
  deleteAgentMemory: (agentId: string, memoryId: number) =>
    apiDel<AgentMemoryMutationResponse>(`/memory/agents/${encodeURIComponent(agentId)}/${memoryId}`),

  // Workspace 1: Dynamic Skills CRUD & Consumers
  skillDetail: (slug: string) => apiGet<SkillDetailResponse>(`/skills/${encodeURIComponent(slug)}`),
  createSkill: (payload: SkillCreateRequest) => apiPost<SkillDetailResponse>('/skills', payload),
  updateSkill: (slug: string, payload: SkillUpdateRequest) =>
    apiPut<SkillDetailResponse>(`/skills/${encodeURIComponent(slug)}`, payload),
  deleteSkill: (slug: string) => apiDel<SkillActionResponse>(`/skills/${encodeURIComponent(slug)}`),
  updateSkillConsumers: (slug: string, agentRoles: string[]) =>
    apiPut<SkillConsumersResponse>(`/skills/${encodeURIComponent(slug)}/consumers`, { agent_roles: agentRoles }),

  // Workspace 2: Brief & Data Hub
  newsFeed: (params?: {
    source?: string;
    exclude_twitter?: boolean;
    symbol?: string;
    impact?: string;
    sentiment?: string;
    search?: string;
    hours?: number;
    limit?: number;
    offset?: number;
  }) => {
    const sp = new URLSearchParams();
    if (params?.source) sp.append('source', params.source);
    if (params?.exclude_twitter !== undefined) sp.append('exclude_twitter', String(params.exclude_twitter));
    if (params?.symbol) sp.append('symbol', params.symbol);
    if (params?.impact) sp.append('impact', params.impact);
    if (params?.sentiment) sp.append('sentiment', params.sentiment);
    if (params?.search) sp.append('search', params.search);
    if (params?.hours !== undefined) sp.append('hours', String(params.hours));
    if (params?.limit !== undefined) sp.append('limit', String(params.limit));
    if (params?.offset !== undefined) sp.append('offset', String(params.offset));
    const qs = sp.toString();
    return apiGet<NewsFeedResponse>(`/news/feed${qs ? `?${qs}` : ''}`);
  },
  fetchNewsFull: (newsId: number, force = false) =>
    apiPost<NewsFetchFullResponse>(`/news/${newsId}/fetch-full?force=${force}`, {}),
  twitterFeed: (params?: {
    handle?: string;
    symbol?: string;
    search?: string;
    hours?: number;
    limit?: number;
    offset?: number;
  }) => {
    const sp = new URLSearchParams();
    if (params?.handle) sp.append('handle', params.handle);
    if (params?.symbol) sp.append('symbol', params.symbol);
    if (params?.search) sp.append('search', params.search);
    if (params?.hours !== undefined) sp.append('hours', String(params.hours));
    if (params?.limit !== undefined) sp.append('limit', String(params.limit));
    if (params?.offset !== undefined) sp.append('offset', String(params.offset));
    const qs = sp.toString();
    return apiGet<TwitterFeedResponse>(`/twitter/feed${qs ? `?${qs}` : ''}`);
  },
  unifiedSignals: (params?: { symbol?: string; limit?: number }) => {
    const sp = new URLSearchParams();
    if (params?.symbol) sp.append('symbol', params.symbol);
    if (params?.limit !== undefined) sp.append('limit', String(params.limit));
    const qs = sp.toString();
    return apiGet<UnifiedSignalsResponse>(`/signals/unified${qs ? `?${qs}` : ''}`);
  },

  // Workspace 6: Model Probe, Budget & Rate Limiters, MCP Clients, Masked Credential & Cookie Vault
  testConfigModel: (modelId: string, timeoutSeconds = 15) =>
    apiPost<ModelTestResponse>('/config/models/test', { model_id: modelId, timeout_seconds: timeoutSeconds }),
  budgetAndLimits: () => apiGet<BudgetAndLimitsResponse>('/config/budget-and-limits'),
  updateBudgetAndLimits: (payload: BudgetAndLimitsUpdateRequest) =>
    apiPut<BudgetAndLimitsResponse>('/config/budget-and-limits', payload),
  clearBudgetPause: (bucket?: 'trading' | 'general' | 'autonomous') =>
    apiPost<{ status: string; message: string }>('/config/budget/clear-pause', bucket ? { bucket } : {}),
  mcpTools: () => apiGet<McpToolsResponse>('/mcp/tools'),
  mcpClients: () => apiGet<McpClientsListResponse>('/mcp/clients'),
  upsertMcpClient: (payload: McpClientServerUpsertRequest) =>
    apiPost<McpClientMutationResponse>('/mcp/clients', payload),
  deleteMcpClient: (name: string) =>
    apiDel<McpClientMutationResponse>(`/mcp/clients/${encodeURIComponent(name)}`),
  testMcpClient: (name: string) =>
    apiPost<McpClientTestResponse>(`/mcp/clients/${encodeURIComponent(name)}/test`, {}),
  credentialEnvs: () => apiGet<CredentialEnvListResponse>('/credentials/env'),
  updateCredentialEnvs: (entries: Record<string, string>) =>
    apiPut<CredentialEnvMutationResponse>('/credentials/env', { entries }),
  deleteCredentialEnv: (key: string) =>
    apiDel<CredentialEnvMutationResponse>(`/credentials/env/${encodeURIComponent(key)}`),
  cookieSessions: () => apiGet<CookieSessionsListResponse>('/credentials/sessions'),
  uploadCookieSession: (payload: CookieSessionUploadRequest) =>
    apiPost<CookieSessionActionResponse>('/credentials/sessions', payload),
  deleteCookieSession: (name: string) =>
    apiDel<CookieSessionActionResponse>(`/credentials/sessions/${encodeURIComponent(name)}`),
  clearTwitterQuarantine: (name?: string) =>
    apiPost<CookieSessionActionResponse>(
      name
        ? `/credentials/sessions/clear-quarantine?name=${encodeURIComponent(name)}`
        : '/credentials/sessions/clear-quarantine',
      {},
    ),
  testCookieSession: (name: string) =>
    apiPost<CookieSessionTestResponse>(`/credentials/sessions/${encodeURIComponent(name)}/test`, {}),

  // Autonomous Missions & HITL Profile Approval
  listMissions: (status?: string, limit?: number) => {
    const sp = new URLSearchParams();
    if (status) sp.set('status', status);
    if (limit !== undefined) sp.set('limit', String(limit));
    const qs = sp.toString();
    return apiGet<MissionListResponse>(`/missions${qs ? `?${qs}` : ''}`);
  },
  getMissionDetail: (missionId: string) =>
    apiGet<MissionDetailResponse>(`/missions/${encodeURIComponent(missionId)}`),
  steerMission: (missionId: string, body: MissionSteerRequest) =>
    apiPost<MissionSteerResponse>(`/missions/${encodeURIComponent(missionId)}/steer`, body),
  pauseMission: (missionId: string) =>
    apiPost<MissionActionResponse>(`/missions/${encodeURIComponent(missionId)}/pause`, {}),
  resumeMission: (missionId: string) =>
    apiPost<MissionActionResponse>(`/missions/${encodeURIComponent(missionId)}/resume`, {}),
  extendMission: (missionId: string, body?: MissionExtendRequest) =>
    apiPost<MissionActionResponse>(`/missions/${encodeURIComponent(missionId)}/extend`, body ?? {}),
  cancelMission: (missionId: string) =>
    apiPost<MissionActionResponse>(`/missions/${encodeURIComponent(missionId)}/cancel`, {}),
  approveMissionProfile: (missionId: string, body: MissionApprovalActionRequest) =>
    apiPost<MissionApprovalActionResponse>(`/missions/${encodeURIComponent(missionId)}/approve-profile`, body),
  rejectMissionProfile: (missionId: string, body: MissionApprovalActionRequest) =>
    apiPost<MissionApprovalActionResponse>(`/missions/${encodeURIComponent(missionId)}/reject-profile`, body),
  getMissionDeliverables: (missionId: string) =>
    apiGet<MissionDeliverablesResponse>(`/missions/${encodeURIComponent(missionId)}/deliverables`),
  getUiPreferences: () => apiGet<UiPreferencesResponse>('/config/ui-preferences'),
  updateUiPreferences: (payload: UiPreferencesUpdateRequest) =>
    apiPut<UiPreferencesResponse>('/config/ui-preferences', payload),
  uploadChatFile: (file: File, sessionId: string = 'default') => {
    const fd = new FormData();
    fd.append('file', file);
    fd.append('session_id', sessionId);
    return apiPostForm<UploadRefResponse>('/uploads', fd);
  },
};
