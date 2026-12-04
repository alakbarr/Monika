import { apiDel, apiGet, apiPatch, apiPost } from './apiClient';
import type {
  ActionStatusResponse,
  ActivityLogItem,
  AnalysisItem,
  AnalysisQualityRealtimeResponse,
  AntigravityProfilesResponse,
  AuthRoleResponse,
  BriefHistoryResponse,
  BriefRefreshResponse,
  BriefResponse,
  ContextTrackerResponse,
  ConversationMessageItem,
  ConversationSessionItem,
  DebateOutcomesResponse,
  DecisionDistributionSymbolStats,
  EdgeMetricsResponse,
  FactorAnalysisResponse,
  HarnessCycleResponse,
  HarnessLibraryResponse,
  HarnessTreeResponse,
  HealthStatusResponse,
  LLMQuotaResponse,
  MT5SignalsResponse,
  OverviewResponse,
  PaperTradingStatsResponse,
  PositionItem,
  RiskOverrideResponse,
  RiskStateResponse,
  SessionMutationResponse,
  SystemLogsResponse,
  TokenCyclesResponse,
  TokenPerTurnCostResponse,
  TokenSummaryResponse,
  TradeTriggersResponse,
  TradingActionResponse,
  VixDataPoint,
  WsTicketResponse,
} from '../types/openapi';
import type { TokenRecentLog, TokenRoleItem, TokenSubsystemItem, TokenSymbolItem } from '../types/ui';

export const coreAndTradingApi = {
  health: () => apiGet<HealthStatusResponse>('/health/diagnostics'),
  overview: () => apiGet<OverviewResponse>('/overview'),
  positions: (status: 'open' | 'closed' | 'all' = 'open', limit = 200) =>
    apiGet<PositionItem[]>(`/positions?status=${status}&limit=${limit}`),
  activity: (limit = 50, category?: string) =>
    apiGet<ActivityLogItem[]>(`/activity?limit=${limit}${category ? `&category=${category}` : ''}`),
  analysis: (limit = 20, symbol?: string) =>
    apiGet<AnalysisItem[]>(`/analysis?limit=${limit}${symbol ? `&symbol=${symbol}` : ''}`),
  paperTrading: () => apiGet<PaperTradingStatsResponse>('/paper-trading'),
  factorAnalysis: () => apiGet<FactorAnalysisResponse>('/factor-analysis'),
  edgeMetrics: () => apiGet<EdgeMetricsResponse>('/edge-metrics'),
  vix: (limit = 30) => apiGet<VixDataPoint[]>(`/vix?limit=${limit}`),
  brief: () => apiGet<BriefResponse>('/brief'),
  briefHistory: (limit = 20) => apiGet<BriefHistoryResponse>(`/briefs?limit=${limit}`),
  refreshBrief: () => apiPost<BriefRefreshResponse>('/brief/refresh', {}),
  risk: () => apiGet<RiskStateResponse>('/risk'),
  llmQuota: () => apiGet<LLMQuotaResponse>('/llm-quota'),
  antigravityProfiles: () => apiGet<AntigravityProfilesResponse>('/antigravity/profiles'),
  decisionDistribution: () => apiGet<Record<string, DecisionDistributionSymbolStats>>('/decision-distribution'),
  analysisQuality: () => apiGet<AnalysisQualityRealtimeResponse>('/analysis-quality-realtime'),

  tokensSummary: (hours = 24) => apiGet<TokenSummaryResponse>(`/tokens/summary?hours=${hours}`),
  tokensRoles: (hours = 24) => apiGet<{ total_roles: number; items: TokenRoleItem[] }>(`/tokens/roles?hours=${hours}`),
  tokensSubsystems: (hours = 24) => apiGet<{ total_subsystems: number; items: TokenSubsystemItem[] }>(`/tokens/subsystems?hours=${hours}`),
  tokensSymbols: (hours = 24) => apiGet<{ total_symbols: number; items: TokenSymbolItem[] }>(`/tokens/symbols?hours=${hours}`),
  tokensRecent: (limit = 50) => apiGet<{ total: number; items: TokenRecentLog[] }>(`/tokens/recent?limit=${limit}`),
  tokenContextTracker: () => apiGet<ContextTrackerResponse>('/tokens/context-tracker'),
  tokenCycles: (cycleId?: string, hours = 24) => {
    const sp = new URLSearchParams();
    if (cycleId) sp.append('cycle_id', cycleId);
    sp.append('hours', String(hours));
    return apiGet<TokenCyclesResponse>(`/tokens/cycles?${sp.toString()}`);
  },
  tokenPerTurnCost: (hours = 24) => apiGet<TokenPerTurnCostResponse>(`/tokens/per-turn-cost?hours=${hours}`),

  mt5Signals: (limit = 50) => apiGet<MT5SignalsResponse>(`/signals/mt5?limit=${limit}`),
  triggers: (status?: string, limit = 50) =>
    apiGet<TradeTriggersResponse>(`/triggers?limit=${limit}${status ? `&status=${encodeURIComponent(status)}` : ''}`),
  debateOutcomes: (limit = 20) => apiGet<DebateOutcomesResponse>(`/debate-outcomes?limit=${limit}`),

  authRole: () => apiGet<AuthRoleResponse>('/auth/role'),
  enterSafeMode: (targetRole: 'viewer' | 'operator') =>
    apiPost<AuthRoleResponse>('/auth/safe-mode', { target_role: targetRole }),
  elevateFromSafeMode: (payload: { token?: string; pin?: string }) =>
    apiPost<AuthRoleResponse>('/auth/elevate', payload),
  harnessTree: () => apiGet<HarnessTreeResponse>('/harness/tree'),
  harnessLibrary: () => apiGet<HarnessLibraryResponse>('/harness/library'),
  triggerHarnessCycle: (domain?: string, kCandidates?: number) =>
    apiPost<HarnessCycleResponse>('/harness/cycle', {
      ...(domain ? { domain } : {}),
      ...(kCandidates !== undefined ? { k_candidates: kCandidates } : {}),
    }),
  sessions: (source?: string, limit = 50, search?: string) => {
    const sp = new URLSearchParams({ limit: String(limit) });
    if (source) sp.set('source', source);
    if (search) sp.set('search', search);
    return apiGet<ConversationSessionItem[]>(`/sessions?${sp.toString()}`);
  },
  sessionMessages: (sessionId: string, limit = 100) =>
    apiGet<ConversationMessageItem[]>(`/sessions/${encodeURIComponent(sessionId)}/messages?limit=${limit}`),
  renameSession: (sessionId: string, title: string) =>
    apiPatch<SessionMutationResponse>(`/sessions/${encodeURIComponent(sessionId)}`, { title }),
  deleteSession: (sessionId: string) =>
    apiDel<SessionMutationResponse>(`/sessions/${encodeURIComponent(sessionId)}`),
  systemLogs: (file?: string, level = 'INFO', limit = 200) => {
    const params = new URLSearchParams({ level, limit: String(limit) });
    if (file) params.set('file', file);
    return apiGet<SystemLogsResponse>(`/system/logs?${params.toString()}`);
  },

  triggerCycle: (forced = true, reason = 'Triggered from Dashboard') =>
    apiPost<TradingActionResponse>('/actions/trigger-cycle', { forced, reason }),
  overrideRisk: (payload: Record<string, unknown>) => apiPost<RiskOverrideResponse>('/actions/override-risk', payload),
  emergencyKill: () => apiPost<TradingActionResponse>('/actions/emergency-kill', {}),
  pauseTrading: () => apiPost<TradingActionResponse>('/actions/pause', {}),
  resumeTrading: () => apiPost<TradingActionResponse>('/actions/resume-trading', {}),
  createWsTicket: () => apiPost<WsTicketResponse>('/ws/ticket', {}),
  closePosition: (ticketOrId: { ticket?: number; position_id?: number; volume?: number; percentage?: number; reason?: string }) =>
    apiPost<TradingActionResponse>('/actions/close-position', ticketOrId),
  breakevenPosition: (ticket: number) => apiPost<TradingActionResponse>(`/positions/${ticket}/breakeven`, {}),
  bulkBreakeven: (onlyProfit = true, symbol?: string) =>
    apiPost<TradingActionResponse>('/actions/bulk-breakeven', { only_profit: onlyProfit, symbol }),
  killSymbol: (symbol: string) => apiPost<TradingActionResponse>(`/actions/kill-symbol/${symbol}`, {}),
  approveTrade: (tradeId: number) => apiPost<TradingActionResponse>(`/actions/approve-trade/${tradeId}`),
  shutdownSystem: () => apiPost<ActionStatusResponse>('/actions/shutdown', {}),
  steer: (body: { message: string; mode?: string; symbols?: string[] }) => apiPost<TradingActionResponse>('/actions/steer', body),
};
