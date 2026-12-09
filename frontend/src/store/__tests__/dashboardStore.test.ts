import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { waitFor } from '@testing-library/react';
import { api } from '../../lib/api';
import { CHART_PRESETS, DEFAULT_CHART_WORKSPACE_CONFIG } from '../../lib/chartWorkspaceHelpers';
import { nodeRegistry } from '../../lib/nodeRegistry';
import { useDashboardStore } from '../dashboardStore';
import type { ChartPresetId } from '../../types/ui';

function resetStoreState() {
  useDashboardStore.setState({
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
    chartConfigs: {
      global: DEFAULT_CHART_WORKSPACE_CONFIG,
      symbols: {},
      loadedFromServer: false,
    },
    lastTickBySymbol: {},
    loading: true,
    error: null,
    lastRefresh: null,
    selectedSymbol: null,
    activeTab: 'overview',
    wsConnected: false,
    isAuthenticated: false,
    authRequired: false,
    authMode: 'none',
    isLocalhost: false,
    uiPreferencesLoaded: false,
    standbyMode: false,
    theme: 'light',
    timeZoneDisplay: 'UTC',
  });
}

describe('dashboardStore', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    localStorage.clear();
    window.history.replaceState({}, '', '/');
    Object.defineProperty(document, 'hidden', { configurable: true, value: false });
    resetStoreState();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    Object.defineProperty(document, 'hidden', { configurable: true, value: false });
  });

  it('initializes tab, theme, and timezone from URL query params, localStorage, or SSR fallback', async () => {
    vi.resetModules();
    window.history.replaceState({}, '', '/?tab=journal&theme=dark');
    localStorage.setItem('monika_timezone', 'LOCAL');
    const mod1 = await import('../dashboardStore');
    const s1 = mod1.useDashboardStore.getState();
    expect(s1.activeTab).toBe('asset_analysis');
    expect(s1.theme).toBe('dark');
    expect(s1.timeZoneDisplay).toBe('LOCAL');

    vi.resetModules();
    window.history.replaceState({}, '', '/');
    localStorage.setItem('monika_theme', 'dark');
    const mod2 = await import('../dashboardStore');
    expect(mod2.useDashboardStore.getState().theme).toBe('dark');

    vi.resetModules();
    const originalWindow = globalThis.window;
    vi.stubGlobal('window', undefined);
    try {
      const modSsr = await import('../dashboardStore');
      const sSsr = modSsr.useDashboardStore.getState();
      expect(sSsr.activeTab).toBe('chat');
      expect(sSsr.theme).toBe('light');
      expect(sSsr.timeZoneDisplay).toBe('UTC');
    } finally {
      vi.stubGlobal('window', originalWindow);
    }
  });

  it('updates theme, timezone, tab, selectedSymbol, and wsConnected', () => {
    const store = useDashboardStore.getState();

    store.setTheme('dark');
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark');
    expect(localStorage.getItem('monika_theme')).toBe('dark');
    expect(useDashboardStore.getState().theme).toBe('dark');

    store.setTimeZoneDisplay('LOCAL');
    expect(localStorage.getItem('monika_timezone')).toBe('LOCAL');
    expect(useDashboardStore.getState().timeZoneDisplay).toBe('LOCAL');

    store.setActiveTab('atelier');
    expect(useDashboardStore.getState().activeTab).toBe('settings_trade_risk');
    expect(window.location.search).toContain('tab=settings_trade_risk');

    store.setSelectedSymbol('XAUUSD');
    expect(useDashboardStore.getState().selectedSymbol).toBe('XAUUSD');

    store.setWsConnected(true);
    expect(useDashboardStore.getState().wsConnected).toBe(true);

    // SSR guards in setTimeZoneDisplay and setActiveTab
    const originalWindow = globalThis.window;
    vi.stubGlobal('window', undefined);
    try {
      useDashboardStore.getState().setTimeZoneDisplay('UTC');
      useDashboardStore.getState().setActiveTab('capital');
      expect(useDashboardStore.getState().timeZoneDisplay).toBe('UTC');
      expect(useDashboardStore.getState().activeTab).toBe('trading_terminal');
    } finally {
      vi.stubGlobal('window', originalWindow);
    }
  });

  it('fetchAuthStatus handles authenticated, localhost bootstrap, auth-required, fallback, and fail-closed error responses', async () => {
    const statusSpy = vi.spyOn(api, 'authStatus');
    const localSessionSpy = vi.spyOn(api, 'ensureLocalSession');

    statusSpy.mockResolvedValueOnce({
      authenticated: true,
      is_localhost: false,
      auth_required: true,
      auth_mode: 'api_key',
    } as never);
    await useDashboardStore.getState().fetchAuthStatus();
    expect(useDashboardStore.getState().isAuthenticated).toBe(true);
    expect(useDashboardStore.getState().authRequired).toBe(true);
    expect(useDashboardStore.getState().authMode).toBe('api_key');
    expect(useDashboardStore.getState().isLocalhost).toBe(false);
    expect(localSessionSpy).not.toHaveBeenCalled();

    // Unauthenticated localhost without API key acquires session cookie automatically
    statusSpy
      .mockResolvedValueOnce({
        authenticated: false,
        is_localhost: true,
        auth_required: false,
        auth_mode: 'none',
      } as never)
      .mockResolvedValueOnce({
        authenticated: true,
        is_localhost: true,
        auth_required: false,
        auth_mode: 'local_session',
      } as never);
    localSessionSpy.mockResolvedValueOnce(true);
    await useDashboardStore.getState().fetchAuthStatus();
    expect(localSessionSpy).toHaveBeenCalledTimes(1);
    expect(useDashboardStore.getState().isAuthenticated).toBe(true);
    expect(useDashboardStore.getState().authMode).toBe('local_session');
    expect(useDashboardStore.getState().isLocalhost).toBe(true);

    // Localhost bootstrap returns false -> keeps initial unauthenticated status (fallback auth_mode: '')
    statusSpy.mockResolvedValueOnce({
      authenticated: false,
      is_localhost: true,
      auth_required: false,
      auth_mode: '',
    } as never);
    localSessionSpy.mockResolvedValueOnce(false);
    await useDashboardStore.getState().fetchAuthStatus();
    expect(useDashboardStore.getState().isAuthenticated).toBe(false);
    expect(useDashboardStore.getState().authMode).toBe('none');

    // Network/API error fails closed
    statusSpy.mockRejectedValueOnce(new Error('auth offline'));
    await useDashboardStore.getState().fetchAuthStatus();
    expect(useDashboardStore.getState().isAuthenticated).toBe(false);
    expect(useDashboardStore.getState().authRequired).toBe(true);
    expect(useDashboardStore.getState().authMode).toBe('none');
    expect(useDashboardStore.getState().isLocalhost).toBe(false);
  });

  it('fetchQuick handles full success, partial rejection, non-arrays, all-rejected, and synchronous throws', async () => {
    const overviewSpy = vi.spyOn(api, 'overview');
    const posSpy = vi.spyOn(api, 'positions');
    const actSpy = vi.spyOn(api, 'activity');
    const healthSpy = vi.spyOn(api, 'health');

    overviewSpy.mockResolvedValueOnce({ equity: 10500 } as never);
    posSpy.mockResolvedValueOnce([{ id: 1, symbol: 'EURUSD', direction: 'BUY' }] as never);
    actSpy.mockResolvedValueOnce([{ id: 10, description: 'Init' }] as never);
    healthSpy.mockResolvedValueOnce({ status: 'ok' } as never);

    await useDashboardStore.getState().fetchQuick();
    expect(useDashboardStore.getState().overview).toEqual({ equity: 10500 });
    expect(useDashboardStore.getState().positions).toHaveLength(1);
    expect(useDashboardStore.getState().activity).toHaveLength(1);
    expect(useDashboardStore.getState().health).toEqual({ status: 'ok' });
    expect(useDashboardStore.getState().error).toBeNull();

    // Partial rejection + non-array guard preserves previous state for failed/malformed pieces
    overviewSpy.mockRejectedValueOnce(new Error('timeout'));
    posSpy.mockResolvedValueOnce({ invalid: true } as never);
    actSpy.mockRejectedValueOnce(new Error('timeout'));
    healthSpy.mockRejectedValueOnce(new Error('timeout'));

    await useDashboardStore.getState().fetchQuick();
    expect(useDashboardStore.getState().overview).toEqual({ equity: 10500 });
    expect(useDashboardStore.getState().positions).toHaveLength(1);
    expect(useDashboardStore.getState().activity).toHaveLength(1);
    expect(useDashboardStore.getState().health).toEqual({ status: 'ok' });
    expect(useDashboardStore.getState().error).toBeNull();

    // All 4 rejected
    overviewSpy.mockRejectedValueOnce(new Error('down'));
    posSpy.mockRejectedValueOnce(new Error('down'));
    actSpy.mockRejectedValueOnce(new Error('down'));
    healthSpy.mockRejectedValueOnce(new Error('down'));

    await useDashboardStore.getState().fetchQuick();
    expect(useDashboardStore.getState().error).toBe('Connection lost. Backend unreachable.');

    // Synchronous throw hits outer catch
    overviewSpy.mockImplementationOnce(() => {
      throw new Error('sync boom');
    });
    await useDashboardStore.getState().fetchQuick();
    expect(useDashboardStore.getState().error).toBe('Connection lost. Retrying...');
  });

  it('fetchAll handles full load, partial critical/secondary rejections, and outer catch', async () => {
    vi.spyOn(api, 'authStatus').mockResolvedValue({
      authenticated: true,
      is_localhost: true,
      auth_required: false,
      auth_mode: 'local_session',
    } as never);
    const overviewSpy = vi.spyOn(api, 'overview').mockResolvedValue({ equity: 25000 } as never);
    const posSpy = vi.spyOn(api, 'positions').mockResolvedValue([{ id: 7, symbol: 'XAUUSD' }] as never);
    const riskSpy = vi.spyOn(api, 'risk').mockResolvedValue({ trading_paused: false } as never);
    const healthSpy = vi.spyOn(api, 'health').mockResolvedValue({ status: 'healthy' } as never);
    vi.spyOn(api, 'getChartConfig').mockRejectedValue(new Error('config down'));

    const actSpy = vi.spyOn(api, 'activity').mockResolvedValue([{ id: 1 }] as never);
    const anaSpy = vi.spyOn(api, 'analysis').mockResolvedValue([{ id: 2 }] as never);
    const paperSpy = vi.spyOn(api, 'paperTrading').mockResolvedValue({ win_rate: 0.6 } as never);
    const factorSpy = vi.spyOn(api, 'factorAnalysis').mockResolvedValue({ factors: [] } as never);
    const edgeSpy = vi.spyOn(api, 'edgeMetrics').mockResolvedValue({ expectancy: 0.4 } as never);
    const vixSpy = vi.spyOn(api, 'vix').mockResolvedValue([{ value: 18 }] as never);
    const briefSpy = vi.spyOn(api, 'brief').mockResolvedValue({ brief: { summary: 'Calm' } } as never);
    const quotaSpy = vi.spyOn(api, 'llmQuota').mockResolvedValue({ active_providers: ['openrouter'], slots: {} } as never);
    const agProfilesSpy = vi.spyOn(api, 'antigravityProfiles').mockResolvedValue({
      bridge_running: true,
      bridge_healthy: true,
      profiles: [{ profile_id: 'default', healthy: true }],
    } as never);
    const distSpy = vi.spyOn(api, 'decisionDistribution').mockResolvedValue([{ symbol: 'XAUUSD' }] as never);
    const qualSpy = vi.spyOn(api, 'analysisQuality').mockResolvedValue({ score: 0.9 } as never);

    await useDashboardStore.getState().fetchAll();
    // Allow secondary Promise.allSettled .then() microtask to resolve
    await new Promise((r) => setTimeout(r, 0));

    let state = useDashboardStore.getState();
    expect(state.loading).toBe(false);
    expect(state.overview).toEqual({ equity: 25000 });
    expect(state.brief).toEqual({ summary: 'Calm' });
    expect(state.decisionDist).toEqual([{ symbol: 'XAUUSD' }]);
    expect(state.error).toBeNull();

    // Second fetchAll with existing overview skips loading=true, >=2 critical failures sets error,
    // and secondary rejections preserve prior values
    overviewSpy.mockRejectedValueOnce(new Error('fail1'));
    posSpy.mockResolvedValueOnce([{ id: 7, symbol: 'XAUUSD' }] as never);
    riskSpy.mockRejectedValueOnce(new Error('fail3'));
    healthSpy.mockRejectedValueOnce(new Error('fail4'));
    actSpy.mockRejectedValueOnce(new Error('s1'));
    anaSpy.mockRejectedValueOnce(new Error('s2'));
    paperSpy.mockRejectedValueOnce(new Error('s3'));
    factorSpy.mockRejectedValueOnce(new Error('s4'));
    edgeSpy.mockRejectedValueOnce(new Error('s5'));
    vixSpy.mockRejectedValueOnce(new Error('s6'));
    briefSpy.mockRejectedValueOnce(new Error('s7'));
    quotaSpy.mockRejectedValueOnce(new Error('s8'));
    agProfilesSpy.mockRejectedValueOnce(new Error('s8b'));
    distSpy.mockRejectedValueOnce(new Error('s9'));
    qualSpy.mockRejectedValueOnce(new Error('s10'));

    await useDashboardStore.getState().fetchAll();
    await new Promise((r) => setTimeout(r, 0));

    state = useDashboardStore.getState();
    expect(state.error).toBe('Failed to connect to backend API. Please verify the service is running.');
    expect(state.paperStats).toEqual({ win_rate: 0.6 });
    expect(state.brief).toEqual({ summary: 'Calm' });

    // Force secondary .then callback to throw into .catch(() => {}), and also cover rejected positions in fetchAll
    const allSettledSpy = vi.spyOn(Promise, 'allSettled');
    allSettledSpy
      .mockResolvedValueOnce([
        { status: 'fulfilled', value: { equity: 26000 } },
        { status: 'rejected', reason: new Error('positions fail') },
        { status: 'fulfilled', value: {} },
        { status: 'fulfilled', value: {} },
      ] as never)
      .mockRejectedValueOnce(new Error('secondary promise failure'));
    await useDashboardStore.getState().fetchAll();
    await new Promise((r) => setTimeout(r, 0));
    allSettledSpy.mockRestore();

    // Synchronous throw in fetchAll hits outer catch
    overviewSpy.mockImplementationOnce(() => {
      throw new Error('fatal');
    });
    await useDashboardStore.getState().fetchAll();
    expect(useDashboardStore.getState().loading).toBe(false);
    expect(useDashboardStore.getState().error).toBe('Failed to load dashboard data.');
  });

  it('batches updateTickPrice via RAF, hidden setTimeout fallback, and non-RAF synchronous fallback', () => {
    vi.useFakeTimers();

    useDashboardStore.setState({
      positions: [
        { id: 1, symbol: 'EURUSD', direction: 'BUY', price_current: 1.08, current_price: 1.08, pnl: 5 } as never,
      ],
    });

    // Missing symbol ignored
    useDashboardStore.getState().updateTickPrice({ bid: 1.09 });
    expect(useDashboardStore.getState().lastTickBySymbol).toEqual({});

    // RAF coalescing (two ticks before RAF fires -> only one flush)
    let rafCallback: FrameRequestCallback | null = null;
    const rafSpy = vi.spyOn(window, 'requestAnimationFrame').mockImplementation((cb) => {
      rafCallback = cb;
      return 1;
    });

    useDashboardStore.getState().updateTickPrice({ symbol: 'EURUSD', bid: 1.085, ask: 1.086 });
    useDashboardStore.getState().updateTickPrice({ symbol: 'EURUSD', bid: 1.087, ask: 1.088 });
    expect(rafSpy).toHaveBeenCalledTimes(1);
    expect(useDashboardStore.getState().positions[0].price_current).toBe(1.08);

    rafCallback!(16);
    expect(useDashboardStore.getState().positions[0].price_current).toBe(1.087);

    // Hidden tab falls back to 100ms setTimeout
    Object.defineProperty(document, 'hidden', { configurable: true, value: true });
    useDashboardStore.getState().updateTickPrice({ symbol: 'EURUSD', bid: 1.091, ask: 1.092 });
    expect(useDashboardStore.getState().positions[0].price_current).toBe(1.087);
    vi.advanceTimersByTime(100);
    expect(useDashboardStore.getState().positions[0].price_current).toBe(1.091);

    // Missing requestAnimationFrame flushes immediately
    rafSpy.mockRestore();
    const originalRaf = window.requestAnimationFrame;
    (window as unknown as { requestAnimationFrame?: unknown }).requestAnimationFrame = undefined;
    try {
      useDashboardStore.getState().updateTickPrice({ symbol: 'EURUSD', bid: 1.095, ask: 1.096 });
      expect(useDashboardStore.getState().positions[0].price_current).toBe(1.095);
    } finally {
      window.requestAnimationFrame = originalRaf;
    }
  });

  it('addActivity formats diverse event shapes and caps list at 50 items', () => {
    const store = useDashboardStore.getState();

    store.addActivity({
      id: 1,
      related_id: 99,
      description: 'Kill switch pressed',
      category: 'risk',
      actor: 'operator',
      timestamp: '2025-01-01T00:00:00Z',
    });
    store.addActivity({
      trade_id: 42,
      type: 'trade_approved',
      status: 'executed',
    });
    store.addActivity({
      trade_id: 43,
    });
    store.addActivity({
      message: 'Steer injected',
    });
    store.addActivity({
      foo: 'bar',
    });

    const items = useDashboardStore.getState().activity;
    expect(items).toHaveLength(5);
    expect(items[4]).toMatchObject({
      id: 1,
      related_id: 99,
      description: 'Kill switch pressed',
      category: 'risk',
      actor: 'operator',
    });
    expect(items[3]).toMatchObject({ related_id: 42, description: 'trade_approved #42 executed' });
    expect(items[2]).toMatchObject({ related_id: 43, description: 'Trade #43 approved' });
    expect(items[1]).toMatchObject({ related_id: null, description: 'Steer injected' });
    expect(items[0].description).toBe('{"foo":"bar"}');

    for (let i = 0; i < 60; i++) {
      store.addActivity({ description: `event-${i}` });
    }
    expect(useDashboardStore.getState().activity).toHaveLength(50);
  });

  it('manages chart workspace configs, optimistic persistence, presets, and symbol overrides', async () => {
    const getCfgSpy = vi.spyOn(api, 'getChartConfig');
    const saveCfgSpy = vi.spyOn(api, 'saveChartConfig');
    const delCfgSpy = vi.spyOn(api, 'deleteChartConfigOverride');

    getCfgSpy.mockResolvedValueOnce({
      global: { timeframe: 'D1' },
      symbols: { XAUUSD: { timeframe: 'M15' }, BAD: null },
    } as never);
    await useDashboardStore.getState().loadChartConfigsFromServer();

    expect(useDashboardStore.getState().chartConfigs.loadedFromServer).toBe(true);
    expect(useDashboardStore.getState().chartConfigs.global.timeframe).toBe('D1');
    expect(useDashboardStore.getState().chartConfigs.symbols.XAUUSD.timeframe).toBe('M15');
    expect(useDashboardStore.getState().chartConfigs.symbols.BAD).toBeUndefined();

    // Missing global or error marks loadedFromServer=false
    getCfgSpy.mockResolvedValueOnce({} as never);
    await useDashboardStore.getState().loadChartConfigsFromServer();
    getCfgSpy.mockRejectedValueOnce(new Error('offline'));
    await useDashboardStore.getState().loadChartConfigsFromServer();
    expect(useDashboardStore.getState().chartConfigs.loadedFromServer).toBe(false);

    expect(useDashboardStore.getState().getEffectiveChartConfig('XAUUSD')).toMatchObject({
      isSymbolOverride: true,
    });
    expect(useDashboardStore.getState().getEffectiveChartConfig('EURUSD')).toMatchObject({
      isSymbolOverride: false,
    });

    // Optimistic global & symbol save survives API failure
    saveCfgSpy.mockRejectedValueOnce(new Error('save failed'));
    await useDashboardStore
      .getState()
      .saveChartWorkspaceConfig('EURUSD', { ...DEFAULT_CHART_WORKSPACE_CONFIG, timeframe: 'M5' }, 'global');
    expect(useDashboardStore.getState().chartConfigs.global.timeframe).toBe('M5');
    expect(localStorage.getItem('monika_chart_configs_v1')).toContain('M5');

    saveCfgSpy.mockResolvedValueOnce({ status: 'ok' } as never);
    await useDashboardStore
      .getState()
      .applyChartPreset('GBPUSD', 'trend_momentum', 'symbol');
    expect(useDashboardStore.getState().chartConfigs.symbols.GBPUSD.preset_id).toBe('trend_momentum');
    expect(useDashboardStore.getState().chartConfigs.symbols.GBPUSD.scope).toBe('symbol');

    // Unknown preset falls back to smc_institutional; undefined timeframe/vision_sync falls back to template
    useDashboardStore.setState((s) => ({
      chartConfigs: {
        ...s.chartConfigs,
        global: {
          ...CHART_PRESETS.smc_institutional,
          timeframe: '' as never,
          vision_sync_enabled: undefined as unknown as boolean,
        },
      },
    }));
    saveCfgSpy.mockResolvedValueOnce({ status: 'ok' } as never);
    await useDashboardStore
      .getState()
      .applyChartPreset('AUDUSD', 'nonexistent_preset' as ChartPresetId, 'global');
    expect(useDashboardStore.getState().chartConfigs.global.timeframe).toBe(
      CHART_PRESETS.smc_institutional.timeframe,
    );

    // resetSymbolChartOverride guards and resilient delete
    await useDashboardStore.getState().resetSymbolChartOverride('');
    await useDashboardStore.getState().resetSymbolChartOverride('UNKNOWN');
    expect(delCfgSpy).not.toHaveBeenCalled();

    delCfgSpy.mockRejectedValueOnce(new Error('delete failed'));
    await useDashboardStore.getState().resetSymbolChartOverride('GBPUSD');
    expect(useDashboardStore.getState().chartConfigs.symbols.GBPUSD).toBeUndefined();

    saveCfgSpy.mockResolvedValueOnce({ status: 'ok' } as never);
    await useDashboardStore
      .getState()
      .saveChartWorkspaceConfig('EURUSD', { ...DEFAULT_CHART_WORKSPACE_CONFIG, timeframe: 'H1' }, 'symbol');
    delCfgSpy.mockResolvedValueOnce({ status: 'deleted' } as never);
    await useDashboardStore.getState().resetSymbolChartOverride('EURUSD');
    expect(useDashboardStore.getState().chartConfigs.symbols.EURUSD).toBeUndefined();
  });

  it('covers loadBriefHistory and refreshBrief success, fallback, and error paths', async () => {
    const historySpy = vi.spyOn(api, 'briefHistory');
    const refreshSpy = vi.spyOn(api, 'refreshBrief');
    const briefSpy = vi.spyOn(api, 'brief');

    // Non-array response leaves archive intact & rejection is non-fatal
    historySpy.mockResolvedValueOnce({ total: 0, items: null } as never);
    await useDashboardStore.getState().loadBriefHistory();
    expect(useDashboardStore.getState().briefHistory).toEqual([]);

    historySpy.mockRejectedValueOnce(new Error('archive err'));
    await useDashboardStore.getState().loadBriefHistory(5);

    historySpy.mockResolvedValueOnce({
      total: 1,
      items: [{ id: 10, content_markdown: 'Session brief' }],
    } as never);
    await useDashboardStore.getState().loadBriefHistory(10);
    expect(useDashboardStore.getState().briefHistory).toHaveLength(1);

    // refreshBrief success with brief sync + subsequent archive reload
    refreshSpy.mockResolvedValueOnce({ status: 'success', brief_id: 11 } as never);
    briefSpy.mockResolvedValueOnce({ brief: { id: 11, content_markdown: 'Refreshed brief' } } as never);
    historySpy.mockResolvedValueOnce({
      total: 1,
      items: [{ id: 11, content_markdown: 'Refreshed brief' }],
    } as never);
    const resOk = await useDashboardStore.getState().refreshBrief();
    expect(resOk?.status).toBe('success');
    expect(useDashboardStore.getState().brief?.id).toBe(11);
    expect(useDashboardStore.getState().briefRefreshing).toBe(false);

    // refreshBrief success where api.brief rejects and api.brief resolves null/undefined brief
    refreshSpy.mockResolvedValueOnce({ status: 'success', brief_id: 12 } as never);
    briefSpy.mockRejectedValueOnce(new Error('latest fetch err'));
    historySpy.mockResolvedValueOnce({ total: 0, items: [] } as never);
    await useDashboardStore.getState().refreshBrief();

    refreshSpy.mockResolvedValueOnce({ status: 'success', brief_id: 13 } as never);
    briefSpy.mockResolvedValueOnce({ brief: undefined } as never);
    historySpy.mockResolvedValueOnce({ total: 0, items: [] } as never);
    await useDashboardStore.getState().refreshBrief();
    expect(useDashboardStore.getState().brief).toBeNull();

    // Non-success status (skipped) & nullish response
    refreshSpy.mockResolvedValueOnce({ status: 'skipped', skipped: true } as never);
    expect((await useDashboardStore.getState().refreshBrief())?.status).toBe('skipped');
    refreshSpy.mockResolvedValueOnce(undefined as never);
    expect(await useDashboardStore.getState().refreshBrief()).toBeNull();

    // Outer rejection resets briefRefreshing cleanly
    refreshSpy.mockRejectedValueOnce(new Error('network fail'));
    expect(await useDashboardStore.getState().refreshBrief()).toBeNull();
    expect(useDashboardStore.getState().briefRefreshing).toBe(false);
  });

  it('executes P2-D ui_bridge commands, indicator toggles, canvas capture, and server preference hydration', async () => {
    const prefsSpy = vi.spyOn(api, 'getUiPreferences');

    // loadUiPreferencesFromServer rejects silently & ignores missing preferences
    prefsSpy.mockRejectedValueOnce(new Error('prefs offline'));
    await useDashboardStore.getState().loadUiPreferencesFromServer();
    prefsSpy.mockResolvedValueOnce({ status: 'success' } as never);
    await useDashboardStore.getState().loadUiPreferencesFromServer();

    // loadUiPreferencesFromServer hydrates full state cleanly only when updated_at is present
    prefsSpy.mockResolvedValueOnce({
      status: 'success',
      preferences: {
        theme: 'dark',
        active_tab: 'terminal',
        selected_symbol: 'xauusd',
        chart_timeframe: 'H1',
        indicators: ['ema', 'sma', 'bb', 'order_blocks', 'fvg', 'smc', 'liquidity', 'rsi', 'macd', 'volume'],
        updated_at: '2026-12-06T00:00:00Z',
      },
    } as never);
    await useDashboardStore.getState().loadUiPreferencesFromServer();
    expect(useDashboardStore.getState().theme).toBe('dark');
    expect(useDashboardStore.getState().activeTab).toBe('trading_terminal');
    expect(useDashboardStore.getState().selectedSymbol).toBe('XAUUSD');
    expect(useDashboardStore.getState().chartConfigs.global.timeframe).toBe('H1');

    // Race guard: if user switches tab while getUiPreferences is in-flight, user activeTab is preserved
    prefsSpy.mockImplementationOnce(async () => {
      useDashboardStore.getState().setActiveTab('sys_risk_monitor');
      return {
        status: 'success',
        preferences: {
          theme: 'dark',
          active_tab: 'chat',
          updated_at: '2026-12-06T00:00:01Z',
        },
      } as never;
    });
    await useDashboardStore.getState().loadUiPreferencesFromServer();
    expect(useDashboardStore.getState().activeTab).toBe('sys_risk_monitor');

    // Empty hydrate_preferences object leaves existing state intact
    const emptyHydrate = useDashboardStore.getState().applyUiBridgeCommand({ action: 'hydrate_preferences' });
    expect(emptyHydrate.ok).toBe(true);

    // Partial hydrate (invalid theme / tab / blank symbol / invalid timeframe / non-array indicators)
    const partialHydrate = useDashboardStore.getState().applyUiBridgeCommand({
      action: 'hydrate_preferences',
      preferences: {
        theme: 'sepia',
        active_tab: 'nonexistent_tab',
        selected_symbol: '   ',
        chart_timeframe: 'INVALID_TF',
      },
    });
    expect(partialHydrate.ok).toBe(true);
    expect(partialHydrate.state.indicators).toEqual(
      expect.arrayContaining(['ema', 'sma', 'bollinger', 'smc_order_blocks', 'smc_fvg', 'smc_bos', 'smc_liquidity', 'rsi', 'macd', 'volume']),
    );

    // Individual allowlisted actions + validations
    expect(useDashboardStore.getState().applyUiBridgeCommand({ action: 'set_theme', theme: 'light' }).state.theme).toBe('light');
    expect(useDashboardStore.getState().applyUiBridgeCommand({ action: 'set_theme', theme: 'invalid' }).ok).toBe(false);

    expect(useDashboardStore.getState().applyUiBridgeCommand({ action: 'navigate_tab', tab: 'sys_risk_monitor' }).state.active_tab).toBe('sys_risk_monitor');
    expect(useDashboardStore.getState().applyUiBridgeCommand({ action: 'navigate_tab', tab: 'bad_tab' }).ok).toBe(false);
    expect(useDashboardStore.getState().applyUiBridgeCommand({ action: 'navigate_tab', tab: 123 }).ok).toBe(false);

    expect(useDashboardStore.getState().applyUiBridgeCommand({ action: 'set_chart_view' }).ok).toBe(false);
    expect(useDashboardStore.getState().applyUiBridgeCommand({ action: 'set_chart_view', symbol: 'GBPUSD' }).state.selected_symbol).toBe('GBPUSD');
    expect(useDashboardStore.getState().applyUiBridgeCommand({ action: 'set_chart_view', timeframe: 'M15' }).state.chart_timeframe).toBe('M15');
    expect(useDashboardStore.getState().applyUiBridgeCommand({ action: 'set_chart_view', timeframe: 'H99' }).ok).toBe(false);

    // toggle_indicator across overlay, smc, oscillator, non-boolean flip, explicit bool, invalid
    expect(useDashboardStore.getState().applyUiBridgeCommand({ action: 'toggle_indicator', indicator: 'ema', enabled: false }).ok).toBe(true);
    expect(useDashboardStore.getState().applyUiBridgeCommand({ action: 'toggle_indicator', indicator: 'smc_bos' }).ok).toBe(true);
    expect(useDashboardStore.getState().applyUiBridgeCommand({ action: 'toggle_indicator', indicator: 'rsi' }).ok).toBe(true);
    expect(useDashboardStore.getState().applyUiBridgeCommand({ action: 'toggle_indicator', indicator: 42 }).ok).toBe(false);
    expect(useDashboardStore.getState().applyUiBridgeCommand({ action: 'toggle_indicator', indicator: 'unknown' }).ok).toBe(false);

    // refresh_drawings custom event
    const evSpy = vi.spyOn(window, 'dispatchEvent');
    expect(useDashboardStore.getState().applyUiBridgeCommand({ action: 'refresh_drawings', symbol: 'EURUSD', timeframe: 'H4' }).ok).toBe(true);
    expect(evSpy).toHaveBeenCalled();

    // capture_chart_canvas absent, canvas without toDataURL, canvas with toDataURL
    expect(useDashboardStore.getState().applyUiBridgeCommand({ action: 'capture_chart_canvas' }).ok).toBe(false);
    const canvasNoFn = document.createElement('canvas');
    (canvasNoFn as unknown as { toDataURL?: unknown }).toDataURL = undefined;
    document.body.appendChild(canvasNoFn);
    expect(useDashboardStore.getState().applyUiBridgeCommand({ action: 'capture_chart_canvas' }).snapshot?.data_url_prefix).toBe('');
    canvasNoFn.remove();

    const canvasWithFn = document.createElement('canvas');
    canvasWithFn.width = 800;
    canvasWithFn.height = 400;
    canvasWithFn.toDataURL = () => 'data:image/png;base64,iVBORw0KGgo=';
    document.body.appendChild(canvasWithFn);
    const capRes = useDashboardStore.getState().applyUiBridgeCommand({ action: 'capture_chart_canvas' });
    expect(capRes.ok).toBe(true);
    expect(capRes.snapshot?.width).toBe(800);
    canvasWithFn.remove();

    // get_ui_state & unknown / missing action
    expect(useDashboardStore.getState().applyUiBridgeCommand({ action: 'get_ui_state' }).ok).toBe(true);
    expect(useDashboardStore.getState().applyUiBridgeCommand({ action: 'exec_js' }).ok).toBe(false);
    expect(useDashboardStore.getState().applyUiBridgeCommand({}).ok).toBe(false);

    // Unset all indicators back cleanly so readActiveIndicators false-branches are also exercised
    useDashboardStore.getState().applyUiBridgeCommand({
      action: 'hydrate_preferences',
      preferences: { indicators: [] },
    });
    expect(useDashboardStore.getState().applyUiBridgeCommand({ action: 'get_ui_state' }).state.indicators).toEqual([]);
  });

  it('handles zeroNodeIdle, resetForNodeSwitch (with pending tick timer), and switchGeneration stale-response guards', async () => {
    vi.useFakeTimers();
    nodeRegistry.resetForTests();
    await nodeRegistry.upsertNode({
      nodeId: 'nd_a',
      label: 'Node A',
      mode: 'local',
      endpoints: ['http://127.0.0.1:8000'],
      authKind: 'local_dpapi',
    });
    await nodeRegistry.upsertNode({
      nodeId: 'nd_b',
      label: 'Node B',
      mode: 'vps',
      endpoints: ['https://vps.ts.net'],
      authKind: 'device_token',
    });

    // 1. resetForNodeSwitch cancels queued RAF/timer tick and wipes state to UNVERIFIED
    vi.spyOn(window, 'requestAnimationFrame').mockReturnValue(77);
    const cancelRafSpy = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => {});
    useDashboardStore.setState({
      overview: { equity: 12000 } as never,
      positions: [{ id: 1, symbol: 'EURUSD' }] as never,
      isAuthenticated: true,
    });
    useDashboardStore.getState().updateTickPrice({ symbol: 'EURUSD', bid: 1.09, ask: 1.091 });
    useDashboardStore.getState().resetForNodeSwitch();
    expect(cancelRafSpy).toHaveBeenCalledWith(77);
    expect(useDashboardStore.getState().overview).toBeNull();
    expect(useDashboardStore.getState().positions).toEqual([]);
    expect(useDashboardStore.getState().isAuthenticated).toBe(false);

    // 2. Stale switchGeneration guards across fetchAuthStatus, fetchQuick, fetchAll, chart, brief, uiPrefs
    let resolveAuth1!: (v: unknown) => void;
    let resolveAuth2!: (v: unknown) => void;
    let rejectAuthErr!: (e: unknown) => void;
    const authSpy = vi.spyOn(api, 'authStatus');

    // 2a. Switch during initial authStatus()
    authSpy.mockImplementationOnce(() => new Promise((r) => { resolveAuth1 = r; }) as never);
    const pAuth1 = useDashboardStore.getState().fetchAuthStatus();
    await nodeRegistry.switchActiveNode('nd_b');
    resolveAuth1({ authenticated: true, is_localhost: false, auth_required: false, auth_mode: 'device_token' });
    await pAuth1;
    expect(useDashboardStore.getState().isAuthenticated).toBe(false);

    // 2b. Switch during ensureLocalSession() & second authStatus()
    authSpy.mockResolvedValueOnce({ authenticated: false, is_localhost: true, auth_required: false, auth_mode: 'none' } as never);
    let resolveSess!: (v: boolean) => void;
    const sessSpy = vi.spyOn(api, 'ensureLocalSession').mockImplementationOnce(() => new Promise((r) => { resolveSess = r; }));
    const pAuth2 = useDashboardStore.getState().fetchAuthStatus();
    await Promise.resolve();
    await nodeRegistry.switchActiveNode('nd_a');
    resolveSess(true);
    await pAuth2;

    authSpy.mockReset();
    authSpy
      .mockResolvedValueOnce({ authenticated: false, is_localhost: true, auth_required: false, auth_mode: 'none' } as never)
      .mockImplementationOnce(() => new Promise((r) => { resolveAuth2 = r; }) as never);
    sessSpy.mockResolvedValueOnce(true);
    const pAuth3 = useDashboardStore.getState().fetchAuthStatus();
    await Promise.resolve();
    await Promise.resolve();
    await nodeRegistry.switchActiveNode('nd_b');
    resolveAuth2({ authenticated: true, is_localhost: true, auth_required: false, auth_mode: 'local_session' });
    await pAuth3;
    expect(useDashboardStore.getState().isAuthenticated).toBe(false);

    // 2c. Switch before authStatus catch settles
    authSpy.mockReset();
    authSpy.mockImplementationOnce(() => new Promise((_, rej) => { rejectAuthErr = rej; }) as never);
    const pAuthErr = useDashboardStore.getState().fetchAuthStatus();
    await nodeRegistry.switchActiveNode('nd_a');
    rejectAuthErr(new Error('stale auth fail'));
    await pAuthErr;
    expect(useDashboardStore.getState().authRequired).toBe(false);

    // 2d. Stale fetchQuick (normal settle & outer catch)
    let resolveQuickOv!: (v: unknown) => void;
    const ovSpy = vi.spyOn(api, 'overview').mockImplementationOnce(() => new Promise((r) => { resolveQuickOv = r; }) as never);
    vi.spyOn(api, 'positions').mockResolvedValue([]);
    vi.spyOn(api, 'activity').mockResolvedValue([]);
    vi.spyOn(api, 'health').mockResolvedValue({ status: 'ok' } as never);
    const pQuick1 = useDashboardStore.getState().fetchQuick();
    await nodeRegistry.switchActiveNode('nd_b');
    resolveQuickOv({ equity: 99999 });
    await pQuick1;
    expect(useDashboardStore.getState().overview).toBeNull();

    const allSettledSpy = vi.spyOn(Promise, 'allSettled').mockImplementationOnce(
      () =>
        new Promise((_, rej) => {
          void nodeRegistry.switchActiveNode('nd_a').then(() => rej(new Error('stale quick err')));
        }) as never,
    );
    await useDashboardStore.getState().fetchQuick();
    expect(useDashboardStore.getState().error).toBeNull();
    allSettledSpy.mockRestore();

    // 2e. Stale fetchAll (after fetchAuthStatus, after critical batch, after secondary batch, and outer catch)
    let resolveFetchAllAuth!: (v: unknown) => void;
    authSpy.mockImplementationOnce(() => new Promise((r) => { resolveFetchAllAuth = r; }) as never);
    const pAll1 = useDashboardStore.getState().fetchAll();
    await nodeRegistry.switchActiveNode('nd_b');
    resolveFetchAllAuth({ authenticated: true, is_localhost: false, auth_required: false, auth_mode: 'device_token' });
    await pAll1;
    expect(useDashboardStore.getState().overview).toBeNull();

    authSpy.mockResolvedValue({ authenticated: true, is_localhost: true, auth_required: false, auth_mode: 'local_session' } as never);
    let resolveCritOv!: (v: unknown) => void;
    let markCritStarted!: () => void;
    const critStarted = new Promise<void>((res) => { markCritStarted = res; });
    ovSpy.mockImplementationOnce(() => new Promise((r) => { resolveCritOv = r; markCritStarted(); }) as never);
    const pAll2 = useDashboardStore.getState().fetchAll();
    await critStarted;
    await nodeRegistry.switchActiveNode('nd_a');
    resolveCritOv({ equity: 88888 });
    await pAll2;
    expect(useDashboardStore.getState().overview).toBeNull();

    // Secondary batch stale check & outer catch stale check
    ovSpy.mockResolvedValue({ equity: 11111 } as never);
    vi.spyOn(api, 'risk').mockResolvedValue({ trading_paused: false } as never);
    let resolveBrief!: (v: unknown) => void;
    let markBriefStarted!: () => void;
    const briefStarted = new Promise<void>((res) => { markBriefStarted = res; });
    vi.spyOn(api, 'brief').mockImplementationOnce(() => new Promise((r) => { resolveBrief = r; markBriefStarted(); }) as never);
    vi.spyOn(api, 'analysis').mockResolvedValue([]);
    vi.spyOn(api, 'paperTrading').mockResolvedValue({} as never);
    vi.spyOn(api, 'factorAnalysis').mockResolvedValue({} as never);
    vi.spyOn(api, 'edgeMetrics').mockResolvedValue({} as never);
    vi.spyOn(api, 'vix').mockResolvedValue([]);
    vi.spyOn(api, 'llmQuota').mockResolvedValue({} as never);
    vi.spyOn(api, 'antigravityProfiles').mockResolvedValue({} as never);
    vi.spyOn(api, 'decisionDistribution').mockResolvedValue({} as never);
    vi.spyOn(api, 'analysisQuality').mockResolvedValue({} as never);
    vi.spyOn(api, 'getChartConfig').mockImplementationOnce(
      () =>
        new Promise((res) => {
          setTimeout(() => res({ global: DEFAULT_CHART_WORKSPACE_CONFIG, symbols: {} } as never), 10);
        }),
    );
    vi.spyOn(api, 'briefHistory').mockImplementationOnce(
      () =>
        new Promise((res) => {
          setTimeout(() => res({ items: [{ summary: 'stale' }] } as never), 10);
        }),
    );
    vi.spyOn(api, 'getUiPreferences').mockImplementationOnce(
      () =>
        new Promise((res) => {
          setTimeout(() => res({ preferences: { updated_at: '2026-12-09T00:00:00Z', theme: 'dark' } } as never), 10);
        }),
    );

    const pAll3 = useDashboardStore.getState().fetchAll();
    await briefStarted;
    await nodeRegistry.switchActiveNode('nd_b');
    resolveBrief({ brief: { summary: 'stale brief' } });
    await vi.advanceTimersByTimeAsync(20);
    await pAll3;
    expect(useDashboardStore.getState().brief).toBeNull();
    expect(useDashboardStore.getState().briefHistory).toEqual([]);

    // fetchAll outer catch when generation already changed
    const fetchAuthFailSpy = vi
      .spyOn(useDashboardStore.getState(), 'fetchAuthStatus')
      .mockImplementationOnce(async () => {
        await nodeRegistry.switchActiveNode('nd_a');
        throw new Error('stale fetchAll outer boom');
      });
    await useDashboardStore.getState().fetchAll();
    expect(useDashboardStore.getState().error).toBeNull();
    fetchAuthFailSpy.mockRestore();

    // 3. zeroNodeIdle skips fetchAuthStatus, fetchQuick, fetchAll cleanly
    await nodeRegistry.removeNode('nd_a');
    await nodeRegistry.removeNode('nd_b');
    nodeRegistry.setRemoteOnlyMode(true);
    await useDashboardStore.getState().fetchAuthStatus();
    await useDashboardStore.getState().fetchQuick();
    await useDashboardStore.getState().fetchAll();
    expect(useDashboardStore.getState().loading).toBe(false);

    nodeRegistry.resetForTests();
  });

  it('hydrates standbyMode and implicit node id from api.nodeIdentity only while switchGeneration matches', async () => {
    nodeRegistry.resetForTests();
    vi.spyOn(useDashboardStore.getState(), 'fetchAuthStatus').mockResolvedValue(undefined);
    vi.spyOn(api, 'overview').mockResolvedValue({ agent_status: 'running' } as never);
    vi.spyOn(api, 'positions').mockResolvedValue([]);
    vi.spyOn(api, 'risk').mockResolvedValue({ trading_paused: false } as never);
    vi.spyOn(api, 'health').mockResolvedValue({ status: 'ok' } as never);
    vi.spyOn(api, 'getChartConfig').mockResolvedValue({ global: DEFAULT_CHART_WORKSPACE_CONFIG, symbols: {} } as never);
    vi.spyOn(api, 'getUiPreferences').mockResolvedValue({ preferences: {} } as never);

    let resolveId!: (v: unknown) => void;
    vi.spyOn(api, 'nodeIdentity').mockResolvedValueOnce({
      node_id: 'nd_win_1',
      label: 'Win',
      role: 'primary_mt5',
      capabilities: { execution_supported: true, terminal_available: true },
      paper_trading: true,
      mt5_connected: false,
      standby_mode: true,
    } as never);

    await useDashboardStore.getState().fetchAll();
    await waitFor(() => expect(useDashboardStore.getState().standbyMode).toBe(true));

    // Stale generation ignores nodeIdentity resolution
    vi.spyOn(api, 'nodeIdentity').mockImplementationOnce(
      () => new Promise((r) => { resolveId = r; }) as never,
    );
    await useDashboardStore.getState().fetchAll();
    nodeRegistry.upsertNode({ nodeId: 'nd_x', label: 'X', endpoint: 'http://127.0.0.1:9999', role: 'primary_mt5' });
    await nodeRegistry.switchActiveNode('nd_x');
    expect(useDashboardStore.getState().standbyMode).toBe(false);
    resolveId({ node_id: 'nd_stale', standby_mode: true });
    await Promise.resolve();
    await Promise.resolve();
    expect(useDashboardStore.getState().standbyMode).toBe(false);

    // Rejected nodeIdentity is swallowed safely without setting error + entryTab preserves tab changed mid-fetchAll
    useDashboardStore.setState({ activeTab: 'chat', uiPreferencesLoaded: false });
    vi.spyOn(api, 'overview').mockImplementationOnce(async () => {
      useDashboardStore.getState().setActiveTab('settings_app');
      return { agent_status: 'running' } as never;
    });
    vi.spyOn(api, 'getUiPreferences').mockResolvedValueOnce({
      status: 'success',
      preferences: { theme: 'light', active_tab: 'chat', updated_at: '2026-12-09T00:00:02Z' },
    } as never);
    vi.spyOn(api, 'nodeIdentity').mockRejectedValueOnce(new Error('identity offline'));
    await useDashboardStore.getState().fetchAll();
    await waitFor(() => expect(api.getUiPreferences).toHaveBeenCalled());
    expect(useDashboardStore.getState().activeTab).toBe('settings_app');
    expect(useDashboardStore.getState().error).toBeNull();

    nodeRegistry.resetForTests();
  });
});
