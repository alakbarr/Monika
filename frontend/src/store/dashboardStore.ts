import { create } from 'zustand';
import { api } from '../lib/api';
import { nodeRegistry } from '../lib/nodeRegistry';
import type {
  HealthStatusResponse,
  OverviewResponse,
  PositionItem,
  ActivityLogItem,
  AnalysisItem,
  PaperTradingStatsResponse,
  FactorAnalysisResponse,
  EdgeMetricsResponse,
  VixDataPoint,
  BriefItem,
  BriefRefreshResponse,
  RiskStateResponse,
  DecisionDistributionSymbolStats,
  LLMQuotaResponse,
  AntigravityProfilesResponse,
  AnalysisQualityRealtimeResponse,
} from '../types/openapi';
import type {
  ChartPresetId,
  ChartWorkspaceConfig,
} from '../types/ui';
import {
  CHART_PRESETS,
  normalizeChartWorkspaceConfig,
} from '../lib/chartWorkspaceHelpers';
import {
  getInitialChartConfigs,
  persistChartConfigsLocally,
  resolveTab,
  deriveExecutionMode,
  applyTickBatchToState,
} from './chartConfigStoreHelpers';
import {
  buildUiSnapshot,
  executeUiBridgeCommand,
  type UiCommandResult,
} from './uiBridgeCommands';

export { deriveExecutionMode };

interface DashboardState {
  health: HealthStatusResponse | null;
  overview: OverviewResponse | null;
  positions: PositionItem[];
  activity: ActivityLogItem[];
  analyses: AnalysisItem[];
  paperStats: PaperTradingStatsResponse | null;
  factorAnalysis: FactorAnalysisResponse | null;
  edgeMetrics: EdgeMetricsResponse | null;
  vixHistory: VixDataPoint[];
  brief: BriefItem | null;
  briefHistory: BriefItem[];
  briefRefreshing: boolean;
  riskState: RiskStateResponse | null;
  llmQuota: LLMQuotaResponse | null;
  antigravityProfiles: AntigravityProfilesResponse | null;
  decisionDist: Record<string, DecisionDistributionSymbolStats> | null;
  analysisQuality: AnalysisQualityRealtimeResponse | null;
  marketQuotes: Record<string, { price: number; changePct: number }>;

  chartConfigs: {
    global: ChartWorkspaceConfig;
    symbols: Record<string, ChartWorkspaceConfig>;
    loadedFromServer: boolean;
  };
  lastTickBySymbol: Record<string, { bid: number; ask: number; spread: number; timestamp: string }>;

  loading: boolean;
  error: string | null;
  lastRefresh: Date | null;
  selectedSymbol: string | null;
  activeTab: string;
  wsConnected: boolean;
  isAuthenticated: boolean;
  authRequired: boolean;
  authMode: string;
  isLocalhost: boolean;
  standbyMode: boolean;
  uiPreferencesLoaded: boolean;
  theme: 'light' | 'dark';
  timeZoneDisplay: 'UTC' | 'LOCAL';

  setTheme: (theme: 'light' | 'dark') => void;
  setTimeZoneDisplay: (tz: 'UTC' | 'LOCAL') => void;
  fetchAll: () => Promise<void>;
  fetchQuick: () => Promise<void>;
  fetchAuthStatus: () => Promise<void>;
  resetForNodeSwitch: () => void;
  setActiveTab: (tab: string) => void;
  setSelectedSymbol: (symbol: string | null) => void;
  setWsConnected: (connected: boolean) => void;
  updateTickPrice: (tick: Record<string, unknown>) => void;
  addActivity: (event: Record<string, unknown>) => void;

  loadChartConfigsFromServer: () => Promise<void>;
  loadBriefHistory: (limit?: number) => Promise<void>;
  refreshBrief: () => Promise<BriefRefreshResponse | null>;
  getEffectiveChartConfig: (symbol: string) => { config: ChartWorkspaceConfig; isSymbolOverride: boolean };
  saveChartWorkspaceConfig: (symbol: string, config: ChartWorkspaceConfig, scope: 'global' | 'symbol') => Promise<void>;
  applyChartPreset: (symbol: string, presetId: ChartPresetId, scope: 'global' | 'symbol') => Promise<void>;
  resetSymbolChartOverride: (symbol: string) => Promise<void>;
  applyUiBridgeCommand: (command: Record<string, unknown>) => UiCommandResult;
  loadUiPreferencesFromServer: (entryTab?: string) => Promise<void>;
}

let pendingTicks: Record<string, Record<string, unknown>> = {};
let tickRafId: number | null = null;
let fetchQuickSeq = 0;
let fetchAllSeq = 0;

export const useDashboardStore = create<DashboardState>((set, get) => ({
  health: null,
  overview: null,
  positions: [],
  activity: [],
  analyses: [],
  paperStats: null,
  factorAnalysis: null,
  edgeMetrics: null,
  vixHistory: [],
  brief: null,
  briefHistory: [],
  briefRefreshing: false,
  riskState: null,
  llmQuota: null,
  antigravityProfiles: null,
  decisionDist: null,
  analysisQuality: null,
  marketQuotes: {},
  chartConfigs: getInitialChartConfigs(),
  lastTickBySymbol: {},
  loading: true,
  error: null,
  lastRefresh: null,
  selectedSymbol: null,
  activeTab: resolveTab(typeof window !== 'undefined' ? new URLSearchParams(window.location.search).get('tab') : 'chat'),
  wsConnected: false,
  isAuthenticated: false,
  authRequired: false,
  authMode: 'none',
  isLocalhost: false,
  standbyMode: false,
  uiPreferencesLoaded: false,
  theme:
    (typeof window !== 'undefined' &&
      ((new URLSearchParams(window.location.search).get('theme') as 'light' | 'dark') ||
        (localStorage.getItem('monika_theme') as 'light' | 'dark'))) ||
    'light',
  timeZoneDisplay: (typeof window !== 'undefined' && (localStorage.getItem('monika_timezone') as 'UTC' | 'LOCAL')) || 'UTC',

  setTheme: (theme) => {
    document.documentElement.setAttribute('data-theme', theme);
    localStorage.setItem('monika_theme', theme);
    set({ theme });
  },

  setTimeZoneDisplay: (timeZoneDisplay) => {
    if (typeof window !== 'undefined') {
      localStorage.setItem('monika_timezone', timeZoneDisplay);
    }
    set({ timeZoneDisplay });
  },

  fetchAuthStatus: async () => {
    if (nodeRegistry.isZeroNodeIdle()) return;
    const startGen = nodeRegistry.getSwitchGeneration();
    try {
      let res = await api.authStatus();
      if (nodeRegistry.getSwitchGeneration() !== startGen) return;
      if (res && !res.authenticated && res.is_localhost && !res.auth_required) {
        const bootstrapped = await api.ensureLocalSession();
        if (nodeRegistry.getSwitchGeneration() !== startGen) return;
        if (bootstrapped) {
          res = await api.authStatus();
          if (nodeRegistry.getSwitchGeneration() !== startGen) return;
        }
      }
      if (res) {
        set({
          isAuthenticated: Boolean(res.authenticated),
          authRequired: Boolean(res.auth_required),
          authMode: String(res.auth_mode || 'none'),
          isLocalhost: Boolean(res.is_localhost),
        });
      }
    } catch {
      if (nodeRegistry.getSwitchGeneration() !== startGen) return;
      set({
        isAuthenticated: false,
        authRequired: true,
        authMode: 'none',
        isLocalhost: false,
      });
    }
  },

  fetchQuick: async () => {
    if (nodeRegistry.isZeroNodeIdle()) return;
    const startGen = nodeRegistry.getSwitchGeneration();
    const mySeq = ++fetchQuickSeq;
    try {
      const [overview, positions, activity, health] = await Promise.allSettled([
        api.overview(),
        api.positions('all'),
        api.activity(30),
        api.health(),
      ]);
      if (nodeRegistry.getSwitchGeneration() !== startGen || mySeq !== fetchQuickSeq) return;
      const rejectedCount = [overview, positions, activity, health].filter((r) => r.status === 'rejected').length;
      if (rejectedCount === 4) {
        set({ error: 'Connection lost. Backend unreachable.' });
      } else {
        set({
          overview: overview.status === 'fulfilled' ? overview.value : get().overview,
          positions: positions.status === 'fulfilled' && Array.isArray(positions.value) ? positions.value : get().positions,
          activity: activity.status === 'fulfilled' && Array.isArray(activity.value) ? activity.value : get().activity,
          health: health.status === 'fulfilled' ? health.value : get().health,
          lastRefresh: new Date(),
          error: null,
        });
      }
    } catch {
      if (nodeRegistry.getSwitchGeneration() !== startGen || mySeq !== fetchQuickSeq) return;
      set({ error: 'Connection lost. Retrying...' });
    }
  },

  fetchAll: async () => {
    if (nodeRegistry.isZeroNodeIdle()) {
      set({ loading: false });
      return;
    }
    const startGen = nodeRegistry.getSwitchGeneration();
    const mySeq = ++fetchAllSeq;
    const entryTab = get().activeTab;
    if (get().overview === null) {
      set({ loading: true });
    }
    try {
      await get().fetchAuthStatus();
      if (nodeRegistry.getSwitchGeneration() !== startGen || mySeq !== fetchAllSeq) return;
      const [overview, positions, riskState, health] = await Promise.allSettled([
        api.overview(),
        api.positions('all'),
        api.risk(),
        api.health(),
      ]);
      if (nodeRegistry.getSwitchGeneration() !== startGen || mySeq !== fetchAllSeq) return;

      const criticalFailures = [overview, positions, health].filter((r) => r.status === 'rejected');
      const errorMessage =
        criticalFailures.length >= 2 ? 'Failed to connect to backend API. Please verify the service is running.' : null;

      set((state) => ({
        overview: overview.status === 'fulfilled' ? overview.value : state.overview,
        positions: positions.status === 'fulfilled' && Array.isArray(positions.value) ? positions.value : state.positions,
        riskState: riskState.status === 'fulfilled' ? riskState.value : state.riskState,
        health: health.status === 'fulfilled' ? health.value : state.health,
        loading: false,
        lastRefresh: new Date(),
        error: errorMessage || state.error,
      }));

      get().loadChartConfigsFromServer().catch(() => {});
      api
        .nodeIdentity()
        .then((id) => {
          if (nodeRegistry.getSwitchGeneration() === startGen && id) {
            nodeRegistry.hydrateImplicitWebNodeId(id.node_id);
            set({ standbyMode: Boolean(id.standby_mode) });
          }
        })
        .catch(() => {});
      if (!get().uiPreferencesLoaded) {
        set({ uiPreferencesLoaded: true });
        get().loadUiPreferencesFromServer(entryTab).catch(() => {});
      }
      get().loadBriefHistory(15).catch(() => {});

      Promise.allSettled([
        api.activity(50),
        api.analysis(20),
        api.paperTrading(),
        api.factorAnalysis(),
        api.edgeMetrics(),
        api.vix(30),
        api.brief(),
        api.llmQuota(),
        api.antigravityProfiles(),
        api.decisionDistribution(),
        api.analysisQuality(),
      ])
        .then(
          ([
            activity,
            analyses,
            paperStats,
            factorAnalysis,
            edgeMetrics,
            vixHistory,
            briefRes,
            llmQuota,
            antigravityProfiles,
            decisionDist,
            analysisQuality,
          ]) => {
            if (nodeRegistry.getSwitchGeneration() !== startGen || mySeq !== fetchAllSeq) return;
            set((state) => ({
              activity: activity.status === 'fulfilled' && Array.isArray(activity.value) ? activity.value : state.activity,
              analyses: analyses.status === 'fulfilled' && Array.isArray(analyses.value) ? analyses.value : state.analyses,
              paperStats: paperStats.status === 'fulfilled' ? paperStats.value : state.paperStats,
              factorAnalysis: factorAnalysis.status === 'fulfilled' ? factorAnalysis.value : state.factorAnalysis,
              edgeMetrics: edgeMetrics.status === 'fulfilled' ? edgeMetrics.value : state.edgeMetrics,
              vixHistory: vixHistory.status === 'fulfilled' && Array.isArray(vixHistory.value) ? vixHistory.value : state.vixHistory,
              brief: briefRes.status === 'fulfilled' ? briefRes.value.brief : state.brief,
              llmQuota: llmQuota.status === 'fulfilled' ? llmQuota.value : state.llmQuota,
              antigravityProfiles:
                antigravityProfiles.status === 'fulfilled' ? antigravityProfiles.value : state.antigravityProfiles,
              decisionDist: decisionDist.status === 'fulfilled' && Array.isArray(decisionDist.value) ? decisionDist.value : state.decisionDist,
              analysisQuality: analysisQuality.status === 'fulfilled' ? analysisQuality.value : state.analysisQuality,
            }));
          },
        )
        .catch(() => {});
    } catch {
      if (nodeRegistry.getSwitchGeneration() !== startGen || mySeq !== fetchAllSeq) return;
      set({ loading: false, error: 'Failed to load dashboard data.' });
    }
  },

  resetForNodeSwitch: () => {
    fetchQuickSeq += 1;
    fetchAllSeq += 1;
    pendingTicks = {};
    if (tickRafId !== null) {
      window.cancelAnimationFrame?.(tickRafId);
      window.clearTimeout?.(tickRafId);
      tickRafId = null;
    }
    set({
      health: null,
      overview: null,
      positions: [],
      activity: [],
      analyses: [],
      paperStats: null,
      factorAnalysis: null,
      edgeMetrics: null,
      vixHistory: [],
      brief: null,
      briefHistory: [],
      briefRefreshing: false,
      riskState: null,
      llmQuota: null,
      antigravityProfiles: null,
      decisionDist: null,
      analysisQuality: null,
      marketQuotes: {},
      lastTickBySymbol: {},
      loading: true,
      error: null,
      lastRefresh: null,
      wsConnected: false,
      isAuthenticated: false,
      authRequired: false,
      authMode: 'none',
      isLocalhost: false,
      standbyMode: false,
      uiPreferencesLoaded: false,
    });
  },

  setActiveTab: (tab) => {
    const resolved = resolveTab(tab);
    set({ activeTab: resolved });
    if (typeof window !== 'undefined') {
      const url = new URL(window.location.href);
      url.searchParams.set('tab', resolved);
      window.history.replaceState({}, '', url.toString());
    }
  },

  setSelectedSymbol: (symbol) => set({ selectedSymbol: symbol }),
  setWsConnected: (connected) => set({ wsConnected: connected }),

  updateTickPrice: (tick) => {
    const sym = tick.symbol as string;
    if (!sym) return;

    pendingTicks[sym] = tick;

    const flushTicks = () => {
      tickRafId = null;
      const ticksToApply = pendingTicks;
      pendingTicks = {};
      const state = get();
      set(
        applyTickBatchToState(
          ticksToApply,
          state.positions,
          state.marketQuotes,
          state.lastTickBySymbol,
        ),
      );
    };

    if (typeof window !== 'undefined' && typeof window.requestAnimationFrame === 'function') {
      if (tickRafId === null) {
        if (typeof document !== 'undefined' && document.hidden) {
          tickRafId = window.setTimeout(flushTicks, 100) as unknown as number;
        } else {
          tickRafId = window.requestAnimationFrame(flushTicks);
        }
      }
    } else {
      flushTicks();
    }
  },

  addActivity: (event) => {
    const relatedId =
      typeof event.related_id === 'number'
        ? event.related_id
        : typeof event.trade_id === 'number'
          ? event.trade_id
          : null;
    const desc =
      (event.description as string) ||
      (event.message as string) ||
      (event.trade_id
        ? `${(event.type as string) || 'Trade'} #${event.trade_id} ${event.status || 'approved'}`
        : JSON.stringify(event));

    const activityLog: ActivityLogItem = {
      id: typeof event.id === 'number' ? event.id : Date.now() + Math.random(),
      timestamp: (event.timestamp as string) || new Date().toISOString(),
      category: (event.category as ActivityLogItem['category']) || 'trading',
      description: desc,
      related_id: relatedId,
      actor: (event.actor as string) || 'dashboard',
    };
    const activity = [activityLog, ...get().activity].slice(0, 50);
    set({ activity });
  },

  loadChartConfigsFromServer: async () => {
    const startGen = nodeRegistry.getSwitchGeneration();
    try {
      const res = await api.getChartConfig();
      if (nodeRegistry.getSwitchGeneration() !== startGen) return;
      if (res && res.global) {
        const globalNorm = normalizeChartWorkspaceConfig(res.global);
        const symbolsNorm: Record<string, ChartWorkspaceConfig> = {};
        if (res.symbols && typeof res.symbols === 'object') {
          for (const [sym, cfg] of Object.entries(res.symbols)) {
            if (cfg && typeof cfg === 'object') {
              symbolsNorm[sym] = normalizeChartWorkspaceConfig(cfg as Partial<ChartWorkspaceConfig>);
            }
          }
        }
        persistChartConfigsLocally({ global: globalNorm, symbols: symbolsNorm });
        set({ chartConfigs: { global: globalNorm, symbols: symbolsNorm, loadedFromServer: true } });
      }
    } catch {
      set((state) => ({
        chartConfigs: { ...state.chartConfigs, loadedFromServer: false },
      }));
    }
  },

  loadBriefHistory: async (limit = 20) => {
    const startGen = nodeRegistry.getSwitchGeneration();
    try {
      const res = await api.briefHistory(limit);
      if (nodeRegistry.getSwitchGeneration() !== startGen) return;
      if (res && Array.isArray(res.items)) {
        set({ briefHistory: res.items });
      }
    } catch {
      // Non-fatal archive fetch failure keeps existing brief history intact
    }
  },

  refreshBrief: async () => {
    set({ briefRefreshing: true });
    try {
      const res = await api.refreshBrief();
      if (res && res.status === 'success') {
        try {
          const latest = await api.brief();
          if (latest && 'brief' in latest) {
            set({ brief: latest.brief ?? null });
          }
        } catch {
          // Latest brief will sync on next poll if single fetch fails
        }
        await get().loadBriefHistory(20);
      }
      set({ briefRefreshing: false });
      return res ?? null;
    } catch {
      set({ briefRefreshing: false });
      return null;
    }
  },

  getEffectiveChartConfig: (symbol: string) => {
    const { chartConfigs } = get();
    if (symbol && chartConfigs.symbols[symbol]) {
      return { config: chartConfigs.symbols[symbol], isSymbolOverride: true };
    }
    return { config: chartConfigs.global, isSymbolOverride: false };
  },

  saveChartWorkspaceConfig: async (symbol: string, config: ChartWorkspaceConfig, scope: 'global' | 'symbol') => {
    const norm = normalizeChartWorkspaceConfig(config);
    const prev = get().chartConfigs;
    const nextGlobal = scope === 'global' ? norm : prev.global;
    const nextSymbols = scope === 'symbol' ? { ...prev.symbols, [symbol]: norm } : { ...prev.symbols };

    set({
      chartConfigs: { global: nextGlobal, symbols: nextSymbols, loadedFromServer: prev.loadedFromServer },
    });
    persistChartConfigsLocally({ global: nextGlobal, symbols: nextSymbols });

    try {
      await api.saveChartConfig(scope, norm, symbol);
    } catch {
      // Optimistic state remains locally valid even if server persistence temporarily fails
    }
  },

  applyChartPreset: async (symbol: string, presetId: ChartPresetId, scope: 'global' | 'symbol') => {
    const template = CHART_PRESETS[presetId] || CHART_PRESETS.smc_institutional;
    const currentConfig = get().getEffectiveChartConfig(symbol).config;

    const merged: ChartWorkspaceConfig = {
      ...template,
      preset_id: presetId,
      timeframe: currentConfig.timeframe || template.timeframe,
      vision_sync_enabled: currentConfig.vision_sync_enabled ?? template.vision_sync_enabled,
      scope,
      symbol: scope === 'symbol' ? symbol : undefined,
    };

    await get().saveChartWorkspaceConfig(symbol, merged, scope);
  },

  resetSymbolChartOverride: async (symbol: string) => {
    if (!symbol) return;
    const prev = get().chartConfigs;
    if (!prev.symbols[symbol]) return;

    const nextSymbols = { ...prev.symbols };
    delete nextSymbols[symbol];

    set({
      chartConfigs: { global: prev.global, symbols: nextSymbols, loadedFromServer: prev.loadedFromServer },
    });
    persistChartConfigsLocally({ global: prev.global, symbols: nextSymbols });

    try {
      await api.deleteChartConfigOverride(symbol);
    } catch {
      // Local removal remains effective
    }
  },

  applyUiBridgeCommand: (command) => {
    const buildHandles = () => {
      const s = get();
      return {
        theme: s.theme,
        activeTab: s.activeTab,
        selectedSymbol: s.selectedSymbol,
        chartConfigs: s.chartConfigs,
        setTheme: s.setTheme,
        setActiveTab: s.setActiveTab,
        setSelectedSymbol: s.setSelectedSymbol,
        setChartGlobalConfig: (config: ChartWorkspaceConfig) => {
          const prev = get().chartConfigs;
          persistChartConfigsLocally({ global: config, symbols: prev.symbols });
          set({ chartConfigs: { ...prev, global: config } });
        },
      };
    };
    return executeUiBridgeCommand(buildHandles(), command, () => buildUiSnapshot(buildHandles()));
  },

  loadUiPreferencesFromServer: async (entryTab?: string) => {
    const startGen = nodeRegistry.getSwitchGeneration();
    try {
      const bootTab = entryTab ?? get().activeTab;
      const res = await api.getUiPreferences();
      if (nodeRegistry.getSwitchGeneration() !== startGen) return;
      if (res?.preferences?.updated_at) {
        const prefs =
          get().activeTab !== bootTab
            ? { ...res.preferences, active_tab: get().activeTab }
            : res.preferences;
        get().applyUiBridgeCommand({ action: 'hydrate_preferences', preferences: prefs });
      }
    } catch {
      // Offline/uninitialized preference endpoint leaves local defaults intact
    }
  },
}));

nodeRegistry.registerNodeSwitchResetHandler(() => {
  useDashboardStore.getState().resetForNodeSwitch();
});
