import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../api';
import { coreAndTradingApi } from '../apiCore';
import { DEFAULT_CHART_WORKSPACE_CONFIG } from '../chartWorkspaceHelpers';

describe('api & coreAndTradingApi endpoint serialization', () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ ok: true }),
      text: async () => 'symbol,mode\nEURUSD,paper\n',
    });
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('invokes all coreAndTradingApi endpoints with default and optional query parameters', async () => {
    await coreAndTradingApi.health();
    await coreAndTradingApi.overview();
    await coreAndTradingApi.positions();
    await coreAndTradingApi.positions('closed', 50);
    await coreAndTradingApi.activity();
    await coreAndTradingApi.activity(10, 'risk');
    await coreAndTradingApi.analysis();
    await coreAndTradingApi.analysis(5, 'XAUUSD');
    await coreAndTradingApi.paperTrading();
    await coreAndTradingApi.factorAnalysis();
    await coreAndTradingApi.edgeMetrics();
    await coreAndTradingApi.vix();
    await coreAndTradingApi.vix(60);
    await coreAndTradingApi.brief();
    await coreAndTradingApi.briefHistory();
    await coreAndTradingApi.briefHistory(10);
    await coreAndTradingApi.refreshBrief();
    await coreAndTradingApi.risk();
    await coreAndTradingApi.llmQuota();
    await coreAndTradingApi.antigravityProfiles();
    await coreAndTradingApi.decisionDistribution();
    await coreAndTradingApi.analysisQuality();
    await coreAndTradingApi.tokensSummary();
    await coreAndTradingApi.tokensSummary(48);
    await coreAndTradingApi.tokensRoles();
    await coreAndTradingApi.tokensRoles(12);
    await coreAndTradingApi.tokensSubsystems();
    await coreAndTradingApi.tokensSubsystems(12);
    await coreAndTradingApi.tokensSymbols();
    await coreAndTradingApi.tokensSymbols(12);
    await coreAndTradingApi.tokensRecent();
    await coreAndTradingApi.tokensRecent(25);
    await coreAndTradingApi.tokenContextTracker();
    await coreAndTradingApi.tokenCycles();
    await coreAndTradingApi.tokenCycles('cyc-1', 48);
    await coreAndTradingApi.tokenPerTurnCost();
    await coreAndTradingApi.tokenPerTurnCost(72);
    await coreAndTradingApi.mt5Signals();
    await coreAndTradingApi.mt5Signals(15);
    await coreAndTradingApi.triggers();
    await coreAndTradingApi.triggers('pending approval', 10);
    await coreAndTradingApi.debateOutcomes();
    await coreAndTradingApi.debateOutcomes(5);
    await coreAndTradingApi.authStatus();
    await coreAndTradingApi.sessions();
    await coreAndTradingApi.sessions('web chat', 20);
    await coreAndTradingApi.sessionMessages('sess/1');
    await coreAndTradingApi.sessionMessages('sess-2', 30);
    await coreAndTradingApi.systemLogs();
    await coreAndTradingApi.systemLogs('monika.log', 'ERROR', 100);
    await coreAndTradingApi.triggerCycle();
    await coreAndTradingApi.triggerCycle(false, 'Scheduled');
    await coreAndTradingApi.bootstrapLocalSession();
    await coreAndTradingApi.harnessTree();
    await coreAndTradingApi.harnessLibrary();
    await coreAndTradingApi.triggerHarnessCycle();
    await coreAndTradingApi.triggerHarnessCycle('smc', 3);
    await coreAndTradingApi.overrideRisk({ max_daily_drawdown_pct: 5 });
    await coreAndTradingApi.emergencyKill();
    await coreAndTradingApi.pauseTrading();
    await coreAndTradingApi.resumeTrading();
    await coreAndTradingApi.createWsTicket();
    await coreAndTradingApi.closePosition({ ticket: 123, percentage: 50, reason: 'TP' });
    await coreAndTradingApi.breakevenPosition(456);
    await coreAndTradingApi.bulkBreakeven();
    await coreAndTradingApi.bulkBreakeven(false, 'EURUSD');
    await coreAndTradingApi.killSymbol('XAUUSD');
    await coreAndTradingApi.approveTrade(99);
    await coreAndTradingApi.shutdownSystem();
    await coreAndTradingApi.steer({ message: 'Hold fire', mode: 'cautious', symbols: ['EURUSD'] });

    const calledUrls = fetchMock.mock.calls.map((c) => c[0]);
    expect(calledUrls).toContain('/api/v1/positions?status=open&limit=200');
    expect(calledUrls).toContain('/api/v1/positions?status=closed&limit=50');
    expect(calledUrls).toContain('/api/v1/activity?limit=10&category=risk');
    expect(calledUrls).toContain('/api/v1/analysis?limit=5&symbol=XAUUSD');
    expect(calledUrls).toContain('/api/v1/tokens/cycles?cycle_id=cyc-1&hours=48');
    expect(calledUrls).toContain('/api/v1/triggers?limit=10&status=pending%20approval');
    expect(calledUrls).toContain('/api/v1/sessions/sess%2F1/messages?limit=100');
    expect(calledUrls).toContain('/api/v1/system/logs?level=ERROR&limit=100&file=monika.log');
    expect(calledUrls).toContain('/api/v1/actions/approve-trade/99');
    expect(calledUrls).toContain('/api/v1/briefs?limit=10');
    expect(calledUrls).toContain('/api/v1/brief/refresh');
    expect(calledUrls).toContain('/api/v1/actions/pause');
  });

  it('invokes all extended api endpoints with default and optional query parameters', async () => {
    await api.ensureLocalSession();
    await api.configSettings();
    await api.configSchema();
    await api.updateConfigSettings({ a: 1 }, 'tune');
    await api.updateConfigSettings({ a: 2 }, 'override', {
      force_graduation_override: true,
      override_reason: 'approved',
    });
    await api.strategyProfiles();
    await api.selectStrategyProfile({ profile_id: 'balanced' });
    await api.toggleStrategy({ strategy_id: 'smc', enabled: true, reason: 'enable' });

    await api.graphState();
    await api.graphState('cyc-2', 'EURUSD');
    await api.cycleTraceSummary('cyc/2');
    await api.playbookTree();
    await api.promptCacheMetrics();
    await api.promptCacheMetrics(25);
    await api.toolLatencies();

    await api.memoryReflections();
    await api.memoryReflections({
      symbol: 'XAUUSD',
      limit: 15,
      profitable_only: false,
      whatif_only: true,
      search: 'sweep',
    });
    await api.memoryLessons();
    await api.memoryLessons({ symbol: 'EURUSD', status: 'promoted', limit: 25 });
    await api.memorySearch('liquidity');
    await api.memorySearch('liquidity', 'XAUUSD', 10);
    await api.memoryPlaybooks();
    await api.memoryPlaybooks(20);

    await api.backtestRuns();
    await api.backtestRuns(10, 5);
    await api.backtestRunDetails(42);
    await api.triggerBacktest({ days: 30, mode: 'smc', initial_equity: 10000, step_hours: 4 });

    await api.searchTraces();
    await api.searchTraces({
      kind: 'llm',
      min_duration_ms: 0,
      status: 'ok',
      provider: 'gemini',
      model: 'flash',
      limit: 40,
    });
    await api.slowLlmCalls();
    await api.slowLlmCalls(5000, 10);
    await api.traceTree('trace/abc');
    await api.orders();
    await api.orders(20, 'BUY LIMIT');
    await api.ssvpHealth();

    await api.calendarEvents();
    await api.calendarEvents({ currency: 'USD', impact: 'high', days_ahead: 0, limit: 15 });
    await api.calendarUpcoming();
    await api.marketCot();
    await api.marketCot('099741', 10);
    await api.newsClassified();
    await api.newsClassified({
      symbol: 'EURUSD',
      sentiment: 'bullish',
      impact: 'high',
      hours: 0,
      limit: 5,
    });
    await api.newsSentiment();
    await api.skillsList();
    await api.pluginsList();
    await api.tearsheetLatest();
    await api.riskScorecard();
    await api.riskScorecard('XAU/USD');
    await api.riskCorrelationMatrix();
    await api.playbookHistory('trend v1');
    await api.playbookRollback('trend v1', 'hash123');
    await api.marketFedWatch();
    await api.marketYields();
    await api.marketFearGreed();
    await api.marketSentimentComposite();
    await api.marketIndicators('EURUSD');
    await api.marketIndicators('EUR/USD', 'M15');
    await api.marketStructure('GBPUSD');
    await api.marketStructure('GBP/USD', 'D1');
    await api.positionModify(777, { sl: 1.08, tp: 1.12 });
    await api.skillsCrystallized();
    await api.skillStats('smc/sweep');
    await api.skillCurate();
    await api.skillDeprecate('old skill');
    await api.skillDeprecate('old skill', 'superseded');
    await api.skillCrystallize();
    await api.skillCrystallize('XAUUSD');
    await api.tradeTrajectories();
    await api.tradeTrajectories(10);
    await api.cycleLineage('cyc-9');
    await api.cycleLineage('cyc-9', 0);
    await api.plugins();
    await api.pluginCatalog();
    await api.pluginSchema('my/plugin');
    await api.pluginToggle('p1', 'data', true);
    await api.pluginInstall('pkg-a');
    await api.pluginUninstall('pkg-a');
    await api.benchmarkTasks();
    await api.benchmarkModels();
    await api.benchmarkRuns();
    await api.benchmarkRuns(5, 2);
    await api.benchmarkRunDetail(9);
    await api.benchmarkQuadrant(9);
    await api.benchmarkLeaderboard();
    await api.benchmarkLeaderboard(9);
    await api.benchmarkRunTrigger({ tasks: ['t1'], models: ['m1'] } as never);
    await api.benchmarkCompare('task 1');
    await api.benchmarkCompare('task 1', 12);
    await api.marketCandles('EURUSD');
    await api.newsFeed();
    await api.newsFeed({
      source: 'RSS',
      exclude_twitter: false,
      symbol: 'XAU',
      impact: 'HIGH',
      sentiment: 'bullish',
      search: 'gold',
      hours: 24,
      limit: 10,
      offset: 25,
    });
    await api.fetchNewsFull(7);
    await api.fetchNewsFull(7, true);
    await api.twitterFeed();
    await api.twitterFeed({ handle: 'macro', symbol: 'USD', search: 'fed', hours: 48, limit: 20, offset: 10 });
    await api.unifiedSignals();
    await api.unifiedSignals({ symbol: 'EURUSD', limit: 20 });
    await api.marketCandles('EUR/USD', 'M5', 100);
    await api.previewManualOrder({ symbol: 'EURUSD', direction: 'BUY', volume: 0.1 });
    await api.submitManualOrder({ symbol: 'EURUSD', direction: 'SELL', volume: 0.2, is_paper: true });
    await api.closeBatchPositions({ close_all: true, reason: 'EOD' });
    await api.decisionDossier(101);
    await api.decisionDossier('102/a', 888);
    await api.getChartConfig();
    await api.saveChartConfig('symbol', DEFAULT_CHART_WORKSPACE_CONFIG, 'XAUUSD');
    await api.deleteChartConfigOverride('XAU/USD');
    await api.marketChartWorkspace('EURUSD');
    await api.marketChartWorkspace('EUR/USD', 'M15', 300);
    await api.customIndicators();
    await api.customIndicators(true);
    await api.customIndicator('ind/1');
    await api.validateCustomIndicator({ python_code: 'def compute(df):\n    return df["close"]' });
    await api.createCustomIndicator({ name: 'Prob Ind', python_code: 'def compute(df):\n    return df["close"]' });
    await api.updateCustomIndicator('ind/1', { name: 'Prob Ind V2', python_code: 'def compute(df):\n    return df["close"]' });
    await api.deleteCustomIndicator('ind/1');
    await api.exportCustomIndicatorMql5('ind/1');
    await api.pendingOrders();
    await api.pendingOrders({ symbol: 'EURUSD', is_paper: true });
    await api.modifyPendingOrder(701, { trigger_price: 1.09, sl: 1.08, tp: 1.11 });
    await api.cancelPendingOrder(701);
    await api.cancelPendingOrder(701, 'Changed mind');
    await api.marketDrawings('EUR/USD');
    await api.marketDrawings('EUR/USD', 'H4');
    await api.createMarketDrawing('EUR/USD', { drawing_type: 'horizontal', points: [{ time: 1, price: 1.09 }] });
    await api.updateMarketDrawing('d/1', { label: 'Support' });
    await api.deleteMarketDrawing('d/1');
    await api.tradeHistory();
    await api.tradeHistory({
      symbol: 'EURUSD',
      mode: 'paper',
      source: 'ai',
      strategy_id: 'smc',
      date_from: '2026-01-01',
      date_to: '2026-01-31',
      limit: 50,
      offset: 25,
    });
    await api.exportTradeHistoryCsv();
    await api.exportTradeHistoryCsv({
      symbol: 'EURUSD',
      mode: 'live',
      source: 'quant',
      strategy_id: 'ibs',
      date_from: '2026-01-01',
      date_to: '2026-01-31',
    });
    await api.testConfigModel('gpt-6');
    await api.testConfigModel('gpt-6', 10);
    await api.budgetAndLimits();
    await api.updateBudgetAndLimits({ daily_budget_usd: 5 });
    await api.clearBudgetPause();
    await api.clearBudgetPause('trading');
    await api.clearBudgetPause('autonomous');
    await api.clearAgentGroupInterrupt('macro');
    await api.orchestrationStatus();
    await api.orchestrationDirectives();
    await api.orchestrationDirectives('macro', 'pending', 10);
    await api.createOrchestrationDirective({ group_id: 'macro', objective: 'Check NFP' });
    await api.orchestrationIncidents();
    await api.orchestrationIncidents('open', 10);
    await api.orchestrationProposals();
    await api.orchestrationProposals('pending', 10);
    await api.decideOrchestrationProposal('p1', { decision: 'approved' });
    await api.orchestrationFeedback();
    await api.orchestrationFeedback('macro', 'stage1_fundamental', 10);
    await api.triggerExecutiveDigest();
    await api.mcpTools();
    await api.mcpClients();
    await api.upsertMcpClient({ name: 'm1', transport: 'stdio' });
    await api.deleteMcpClient('m1');
    await api.testMcpClient('m1');
    await api.credentialEnvs();
    await api.updateCredentialEnvs({ GEMINI_API_KEY: 'abc' });
    await api.deleteCredentialEnv('GEMINI_API_KEY');
    await api.cookieSessions();
    await api.uploadCookieSession({ name: 'tv_session.json', platform: 'tradingview', cookies_json: [] });
    await api.deleteCookieSession('tv_session.json');
    await api.clearTwitterQuarantine();
    await api.clearTwitterQuarantine('acct1');
    await api.testCookieSession('tv_session.json');
    await api.getUiPreferences();
    await api.updateUiPreferences({ theme: 'dark', active_tab: 'trading_terminal' });
    await api.uploadChatFile(new File(['hello'], 'note.txt', { type: 'text/plain' }));
    await api.uploadChatFile(new File(['hello'], 'note2.txt', { type: 'text/plain' }), 'sess-9');

    const calledUrls = fetchMock.mock.calls.map((c) => c[0]);
    expect(calledUrls).toContain('/api/v1/uploads');
    expect(calledUrls).toContain('/api/v1/config/ui-preferences');
    expect(calledUrls).toContain('/api/v1/observability/graph-state');
    expect(calledUrls).toContain('/api/v1/observability/graph-state?cycle_id=cyc-2&symbol=EURUSD');
    expect(calledUrls).toContain(
      '/api/v1/memory/reflections?symbol=XAUUSD&limit=15&profitable_only=false&whatif_only=true&search=sweep',
    );
    expect(calledUrls).toContain('/api/v1/memory/lessons?symbol=EURUSD&status=promoted&limit=25');
    expect(calledUrls).toContain(
      '/api/v1/traces/search?kind=llm&min_duration_ms=0&status=ok&provider=gemini&model=flash&limit=40',
    );
    expect(calledUrls).toContain('/api/v1/calendar/events?currency=USD&impact=high&days_ahead=0&limit=15');
    expect(calledUrls).toContain('/api/v1/news/classified?symbol=EURUSD&sentiment=bullish&impact=high&hours=0&limit=5');
    expect(calledUrls).toContain('/api/v1/observability/cycles/cyc-9/lineage?target_seq=0');
    expect(calledUrls).toContain('/api/v1/benchmark/leaderboard?run_id=9');
    expect(calledUrls).toContain('/api/v1/analysis/decision-dossier/102%2Fa?ticket=888');
    expect(calledUrls).toContain('/api/v1/market/chart-workspace/EUR%2FUSD?count=300&timeframe=M15');
    expect(calledUrls).toContain('/api/v1/orders/pending?symbol=EURUSD&is_paper=true');
    expect(calledUrls).toContain('/api/v1/market/drawings/EUR%2FUSD?timeframe=H4');
    expect(calledUrls).toContain('/api/v1/config/plugins/my%2Fplugin/schema');
    expect(calledUrls).toContain('/api/v1/trades/history/export?symbol=EURUSD&mode=live&source=quant&strategy_id=ibs&date_from=2026-01-01&date_to=2026-01-31');
  });
});
