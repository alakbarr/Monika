import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { BacktestLaunchAndRunsRow } from '../backtest/BacktestLaunchAndRunsRow';
import { BacktestMetricsAndTradesView } from '../backtest/BacktestMetricsAndTradesView';
import { ConfigEditorMasthead } from '../config/ConfigEditorMasthead';
import { PaperConfigSection } from '../config/PaperConfigSection';
import { StrategyProfileGovernanceCard } from '../config/StrategyProfileGovernanceCard';
import { SymbolsConfigSection } from '../config/SymbolsConfigSection';
import { PositionRow } from '../positions/PositionRow';
import { RiskProtocolsAndGuardianRow } from '../risk/RiskProtocolsAndGuardianRow';
import { RiskScorecardAndMatrixRow } from '../risk/RiskScorecardAndMatrixRow';
import { ConditionalTriggersCard } from '../signals/ConditionalTriggersCard';
import { Mt5SignalsHistoryCard } from '../signals/Mt5SignalsHistoryCard';
import { OrderAuditTrailCard } from '../signals/OrderAuditTrailCard';
import { formatLatency, isSignalExpired, parseTriggerCondition } from '../signals/signalConditionParser';
import { LiveLogsViewerCard } from '../system/LiveLogsViewerCard';
import { NODE_CHANGED_EVENT, nodeRegistry } from '../../../lib/nodeRegistry';
import { SsvpHealthCard, SystemQualityCard } from '../system/SystemQualityAndTelemetryCards';
import { api } from '../../../lib/api';
import { useDashboardStore } from '../../../store/dashboardStore';

class MockLogsWs {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSING = 2;
  static CLOSED = 3;
  static instances: MockLogsWs[] = [];

  url: string;
  readyState = MockLogsWs.OPEN;
  onmessage: ((ev: { data: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  close = vi.fn(() => {
    this.readyState = MockLogsWs.CLOSED;
  });

  constructor(url: string) {
    this.url = url;
    MockLogsWs.instances.push(this);
  }
}

describe('Panel sub-modules gap closure (100% Stmt/Branch/Func/Line)', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    MockLogsWs.instances = [];
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('closes BacktestLaunchAndRunsRow and BacktestMetricsAndTradesView partial branches', () => {
    const onSelectRun = vi.fn();
    render(
      <BacktestLaunchAndRunsRow
        formDays={30}
        setFormDays={vi.fn()}
        formMode="full"
        setFormMode={vi.fn()}
        formEquity={10000}
        setFormEquity={vi.fn()}
        formStepHours={4}
        setFormStepHours={vi.fn()}
        launching={false}
        launchMsg={null}
        onLaunch={vi.fn()}
        runs={[
          {
            id: 1,
            mode: 'full',
            status: 'running',
            initial_equity: null as never,
            final_equity: null,
            win_rate_pct: null,
            sharpe_ratio: null,
            max_drawdown_pct: null,
            total_trades: null,
            start_date: null,
            end_date: null,
          } as never,
          {
            id: 2,
            mode: 'replay',
            status: 'completed',
            initial_equity: 10000,
            final_equity: 9200,
            win_rate: 42.5,
            sharpe_ratio: -0.4,
            max_drawdown_pct: 8.5,
            total_trades: 12,
            start_date: '2026-10-01T00:00:00Z',
            end_date: '2026-11-01T00:00:00Z',
          } as never,
        ]}
        loading={false}
        selectedRunId={2}
        onSelectRun={onSelectRun}
      />,
    );

    expect(screen.getByText('In Progress')).toBeInTheDocument();
    expect(screen.getByText('42.5%')).toBeInTheDocument();
    expect(screen.getByText('— → —')).toBeInTheDocument();
    fireEvent.click(screen.getByText('#1'));
    expect(onSelectRun).toHaveBeenCalledWith(1);

    // Preset buttons when runs=[], plus err banner
    const setFormDays = vi.fn();
    const setFormMode = vi.fn();
    const setFormStepHours = vi.fn();
    render(
      <BacktestLaunchAndRunsRow
        formDays={30}
        setFormDays={setFormDays}
        formMode="full"
        setFormMode={setFormMode}
        formEquity={10000}
        setFormEquity={vi.fn()}
        formStepHours={4}
        setFormStepHours={setFormStepHours}
        launching={true}
        launchMsg={{ type: 'err', text: 'Failed queue' }}
        onLaunch={vi.fn()}
        runs={[]}
        loading={false}
        selectedRunId={null}
        onSelectRun={vi.fn()}
      />,
    );
    expect(screen.getByText('Failed queue')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /7D RAPID REPLAY/i }));
    fireEvent.click(screen.getByRole('button', { name: /30D INSTITUTIONAL STANDARD/i }));
    fireEvent.click(screen.getByRole('button', { name: /90D WALK-FORWARD STRESS TEST/i }));
    expect(setFormDays).toHaveBeenCalledWith(90);
    expect(setFormMode).toHaveBeenCalledWith('walk_forward');
    expect(setFormStepHours).toHaveBeenCalledWith(12);

    // BacktestMetricsAndTradesView: runDetails null vs undefined trades vs non-empty trades with null fields
    const { rerender } = render(
      <BacktestMetricsAndTradesView
        selectedRunId={1}
        runDetails={null}
        detailsLoading={false}
        equityCurve={[]}
        quantMetrics={null}
      />,
    );
    expect(screen.getByText(/No trades executed during this backtest simulation/i)).toBeInTheDocument();

    rerender(
      <BacktestMetricsAndTradesView
        selectedRunId={1}
        runDetails={{ run: { id: 1, initial_equity: null }, trades: undefined, trades_count: 0 } as never}
        detailsLoading={false}
        equityCurve={[]}
        quantMetrics={null}
      />,
    );
    expect(screen.getByText(/No trades executed/i)).toBeInTheDocument();

    rerender(
      <BacktestMetricsAndTradesView
        selectedRunId={2}
        runDetails={{
          run: { id: 2, initial_equity: null },
          trades_count: 1,
          trades: [
            {
              id: 55,
              symbol: 'XAUUSD',
              direction: 'sell',
              entry_price: 2650,
              exit_price: 2670,
              entry_time: '2026-10-02T14:30:00Z',
              exit_time: '2026-10-03T16:00:00Z',
              pnl_pct: -2.5,
              pnl_pips: null,
              executed_lots: 0.1,
              exit_reason: 'SL',
              rationale: 'Stopped out',
            },
          ],
        } as never}
        detailsLoading={false}
        equityCurve={[{ index: 0, equity: 10000 }]}
        quantMetrics={null}
      />,
    );
    expect(screen.getByText('SELL')).toBeInTheDocument();
    expect(screen.getByText('2026-10-02 14:30')).toBeInTheDocument();
    expect(screen.getByText('2026-10-03 16:00')).toBeInTheDocument();
    expect(screen.getByText('-2.50% (0.0 pips)')).toBeInTheDocument();
  });

  it('closes Config sub-modules (Masthead, StrategyProfile, Symbols, Paper)', () => {
    const masthead = render(
      <ConfigEditorMasthead
        isAuthenticated={false}
        hasChanges={true}
        changeCount={0}
        saving={false}
        paperEnabled={false}
        activeProfileLabel="Penta Multi Asset"
        onReset={vi.fn()}
        onOpenDiffModal={vi.fn()}
      />,
    );
    expect(screen.getByText('AUTH REQUIRED')).toBeInTheDocument();
    expect(screen.getByText('MODE: LIVE BROKER')).toBeInTheDocument();
    expect(screen.getByText('PROFILE: Penta Multi Asset')).toBeInTheDocument();
    expect(screen.getByText('UNSAVED CHANGES')).toBeInTheDocument();
    masthead.rerender(
      <ConfigEditorMasthead
        isAuthenticated={true}
        hasChanges={true}
        changeCount={3}
        saving={true}
        paperEnabled={true}
        onReset={vi.fn()}
        onOpenDiffModal={vi.fn()}
      />,
    );
    expect(screen.getByText('3 UNSAVED')).toBeInTheDocument();
    expect(screen.getByText('Saving...')).toBeInTheDocument();

    const updateField = vi.fn();

    // StrategyProfileGovernanceCard: admin vs viewer, stageProfile (with existing nested config & empty prev config), mode select, checkboxes, compactMetric branches
    let configState: Record<string, unknown> = {
      trading: {
        strategy_profile: 'ai_only',
        decision_mode: 'ai_only',
        paper_trading: { enabled: false },
        risk: {
          max_positions: 3,
          cppi_governor: { enabled: true },
          selective_vix_shield: { enabled: true },
          max_usd_exposure: 3,
          max_jpy_exposure: 2,
        },
        edge_strategy: { strategies: { legacy_strat: { enabled: true } } },
      },
    };
    const setConfig = vi.fn((updater) => {
      configState = typeof updater === 'function' ? updater(configState) : updater;
    });
    const profiles = [
      {
        profile_id: 'penta_multi_asset',
        short_name: 'Penta Multi Asset',
        decision_mode: 'hybrid',
        ai_engine: 'macro_regime_council',
        auto_execute_min_confluence: 14,
        asset_universe: ['US500', 'DE30', 'XAUUSD'],
        risk: { max_positions: 17, cppi_governor: { enabled: true, dd_floor_pct: 14.0 } },
        strategies: { connors_rsi2_equity: { enabled: true }, index_ibs_pullback: { enabled: true } },
        expected_trades_per_year: '1,170',
        expected_win_rate_pct: 'not claimed (7Y unified OOS)',
        expected_cagr_pct: '28.2%',
        expected_max_dd_pct: '10.8% (7Y unified OOS verified long note)',
      },
      {
        profile_id: 'classic_alt',
        short_name: 'Classic Alt',
        decision_mode: 'hybrid',
        auto_execute_min_confluence: 14,
        asset_universe: ['EURUSD', 'XAUUSD'],
        risk: { max_positions: 5 },
        strategies: { asia_brk_metals: { enabled: true } },
        expected_trades_per_year: 140,
        expected_win_rate_pct: '58%',
        expected_cagr_pct: '24%',
        expected_max_dd_pct: '4.1%',
      },
      {
        profile_id: 'pure_quant',
        short_name: 'Pure Quant',
        decision_mode: 'quant_profile',
        expected_trades_per_year: 90,
        expected_win_rate_pct: undefined,
        expected_cagr_pct: '18%',
        expected_max_dd_pct: '3.2%',
      },
    ];
    const { rerender: rerenderStrat } = render(
      <StrategyProfileGovernanceCard
        canEdit={true}
        profilesInfo={{ active_profile: 'penta_multi_asset', decision_mode: 'hybrid', profiles } as never}
        getFieldValue={(path, fb) => {
          let cur: unknown = configState;
          for (const seg of path) {
            cur = cur && typeof cur === 'object' ? (cur as Record<string, unknown>)[seg] : undefined;
          }
          return cur !== undefined ? cur : fb;
        }}
        updateField={updateField}
        setConfig={setConfig}
      />,
    );
    expect(screen.getAllByText('Recommended').length).toBeGreaterThanOrEqual(1);

    fireEvent.click(screen.getByRole('button', { name: /Penta Multi Asset/i }));
    expect((configState.trading as Record<string, unknown>).strategy_profile).toBe('penta_multi_asset');
    expect((configState.trading as Record<string, unknown>).ai_engine).toBe('macro_regime_council');

    fireEvent.click(screen.getByRole('button', { name: /Classic Alt/i }));
    expect((configState.trading as Record<string, unknown>).strategy_profile).toBe('classic_alt');
    expect((configState.trading as Record<string, unknown>).ai_engine).toBe('classic_confluence');
    expect((configState.trading as Record<string, unknown>).paper_trading).toEqual({ enabled: false });
    const classicRisk = (configState.trading as Record<string, unknown>).risk as Record<string, unknown>;
    expect('cppi_governor' in classicRisk).toBe(false);
    expect('selective_vix_shield' in classicRisk).toBe(false);
    expect('max_usd_exposure' in classicRisk).toBe(false);
    expect('max_jpy_exposure' in classicRisk).toBe(false);

    // Empty previous config + optional fields omitted
    configState = {};
    fireEvent.click(screen.getByRole('button', { name: /Pure Quant/i }));
    expect((configState.trading as Record<string, unknown>).strategy_profile).toBe('pure_quant');

    // Strategy checkbox & non-admin viewer guard (including new Hyper-Fortress 9 core strategies)
    fireEvent.click(screen.getByLabelText(/Connors RSI\(2\)/i));
    fireEvent.click(screen.getByLabelText(/E8: Bear Gap-Fade Short/i));
    fireEvent.click(screen.getByLabelText(/E5: FX Yield-Carry JPY Trend/i));
    fireEvent.click(screen.getByLabelText(/E3: Crypto Asymmetric D1 Trend/i));
    expect(updateField).toHaveBeenCalled();

    rerenderStrat(
      <StrategyProfileGovernanceCard
        canEdit={false}
        profilesInfo={{ active_profile: 'penta_multi_asset', decision_mode: 'hybrid', profiles } as never}
        getFieldValue={(_p, fb) => fb}
        updateField={updateField}
        setConfig={setConfig}
      />,
    );
    expect(screen.getByLabelText(/Connors RSI\(2\)/i)).toBeDisabled();

    // SymbolsConfigSection & PaperConfigSection fallbacks, re-enabling paper trading & Live confirm modal
    render(<SymbolsConfigSection getFieldValue={() => null} />);

    const paperUpd = vi.fn();
    const paperView = render(
      <PaperConfigSection
        canEdit={true}
        getFieldValue={(p, fb) => {
          if (p.join('.') === 'paper_trading.min_win_rate_for_live') return 0.55;
          if (p.includes('enabled')) return false;
          return fb;
        }}
        updateField={paperUpd}
      />,
    );
    expect(screen.getByText(/≥ 55% win rate/i)).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText(/Enable Paper Trading/i));
    expect(paperUpd).toHaveBeenCalledWith(['paper_trading', 'enabled'], true, [['trading', 'paper_trading', 'enabled']]);

    paperView.rerender(
      <PaperConfigSection
        canEdit={true}
        getFieldValue={(p, fb) => {
          if (p.join('.') === 'paper_trading.min_win_rate_for_live') return 62;
          if (p.includes('enabled')) return true;
          return fb;
        }}
        updateField={paperUpd}
      />,
    );
    expect(screen.getByText(/≥ 62% win rate/i)).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText(/Enable Paper Trading/i));
    expect(screen.getByText(/S0 CAPITAL SHIELD/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'KEEP PAPER TRADING SAFE' }));
    fireEvent.click(screen.getByLabelText(/Enable Paper Trading/i));
    fireEvent.click(screen.getByRole('button', { name: 'DISARM SHIELD & SWITCH TO LIVE' }));
    expect(paperUpd).toHaveBeenCalledWith(['paper_trading', 'enabled'], false, [['trading', 'paper_trading', 'enabled']]);
  });

  it('closes PositionRow, RiskProtocolsAndGuardianRow, and RiskScorecardAndMatrixRow partial branches', () => {
    const callbacks = {
      onSelect: vi.fn(),
      onCloseClick: vi.fn(),
      onEditClick: vi.fn(),
      onBreakevenClick: vi.fn(),
      onDossierClick: vi.fn(),
    };

    const { rerender } = render(
      <table>
        <tbody>
          {/* SELL winning with R fallback without SL, current_price fallback, sl === tp -> null range */}
          <PositionRow
            pos={{
              id: 101,
              symbol: 'XAUUSD',
              direction: 'sell',
              volume: 0.1,
              entry_price: 2650,
              price_current: null as never,
              current_price: 2660,
              sl: null,
              tp: null,
              swap: 0,
              pnl: null as never,
              floating_pnl: -100,
              opened_at: null,
              is_paper: false,
            } as never}
            isSelected={false}
            showClosed={true}
            pnlUnit="r"
            {...callbacks}
          />
          {/* SELL with SL == TP and R losing + rangePct < 50 */}
          <PositionRow
            pos={{
              id: 102,
              mt5_ticket: 5002,
              symbol: 'EURUSD',
              direction: 'sell',
              volume: 0.2,
              entry_price: 1.09,
              price_current: 1.094,
              sl: 1.095,
              tp: 1.08,
              swap: null,
              pnl: -80,
              opened_at: '2026-11-24T08:00:00Z',
              is_paper: true,
            } as never}
            isSelected={true}
            showClosed={false}
            pnlUnit="r"
            {...callbacks}
          />
          {/* Degenerate sl !== tp with tiny span (< 1e-9) and entry-only fallback + winning R without SL */}
          <PositionRow
            pos={{
              id: 103,
              symbol: 'USDJPY',
              direction: 'sell',
              volume: 0.1,
              entry_price: 150,
              sl: 150,
              tp: 150 + 1e-11,
              pnl: 0,
              is_paper: true,
            } as never}
            isSelected={false}
            showClosed={true}
            pnlUnit="pips"
            {...callbacks}
          />
          <PositionRow
            pos={{
              id: 1031,
              symbol: 'EURUSD',
              direction: 'buy',
              volume: 0.1,
              entry_price: 1.08,
              price_current: 1.09,
              sl: null,
              tp: null,
              pnl: 100,
              is_paper: true,
            } as never}
            isSelected={false}
            showClosed={true}
            pnlUnit="r"
            {...callbacks}
          />
        </tbody>
      </table>,
    );
    expect(screen.getByText('▼ −$100.00')).toBeInTheDocument();
    expect(screen.getByText('▼ −0.80 R')).toBeInTheDocument();

    // Also render BUY winning R + SELL pips winning
    rerender(
      <table>
        <tbody>
          <PositionRow
            pos={{
              id: 104,
              symbol: 'EURUSD',
              direction: 'buy',
              volume: 0.1,
              entry_price: 1.08,
              price_current: 1.09,
              sl: 1.075,
              tp: 1.1,
              pnl: 100,
              is_paper: true,
            } as never}
            isSelected={false}
            showClosed={false}
            pnlUnit="r"
            {...callbacks}
          />
          <PositionRow
            pos={{
              id: 105,
              symbol: 'EURUSD',
              direction: 'sell',
              volume: 0.1,
              entry_price: 1.09,
              price_current: 1.085,
              sl: 1.095,
              tp: 1.08,
              pnl: 50,
              is_paper: true,
            } as never}
            isSelected={false}
            showClosed={false}
            pnlUnit="pips"
            {...callbacks}
          />
        </tbody>
      </table>,
    );
    expect(screen.getByText('▲ +2.00 R')).toBeInTheDocument();
    expect(screen.getByText('▲ +50.0 pips')).toBeInTheDocument();

    // RiskProtocolsAndGuardianRow: offline vs MAX/WARN thresholds & low margin/drawdown/weekend/null riskState
    const { rerender: rerenderRiskProto } = render(
      <RiskProtocolsAndGuardianRow
        isTelemetryOffline={true}
        isPaused={true}
        maxRiskPerTrade={1}
        maxDailyDrawdown={3}
        dailyDrawdownPct={0}
        maxPositions={5}
        openPositionsCount={0}
        consecutiveLosses={0}
        maxConsecutiveLosses={3}
        avgSpread={null}
        avgRR={null}
        riskState={null}
      />,
    );
    expect(screen.getAllByText('UNVERIFIED').length).toBeGreaterThanOrEqual(6);
    expect(screen.getByText('Loading risk ledger parameters...')).toBeInTheDocument();

    rerenderRiskProto(
      <RiskProtocolsAndGuardianRow
        isTelemetryOffline={false}
        isPaused={false}
        maxRiskPerTrade={1}
        maxDailyDrawdown={3}
        dailyDrawdownPct={2.8}
        maxPositions={3}
        openPositionsCount={3}
        consecutiveLosses={2}
        maxConsecutiveLosses={3}
        avgSpread={2.8}
        avgRR={1.1}
        riskState={{
          daily_pnl: -120,
          current_drawdown: -120,
          margin_free: 4500,
          margin_level_pct: 120,
          is_weekend: true,
          date: '2026-11-24',
        } as never}
      />,
    );
    expect(screen.getAllByText('WARN').length).toBe(4);
    expect(screen.getByText('MAX')).toBeInTheDocument();
    expect(screen.getByText('CLOSED')).toBeInTheDocument();
    expect(screen.getByText('120%')).toBeInTheDocument();

    rerenderRiskProto(
      <RiskProtocolsAndGuardianRow
        isTelemetryOffline={false}
        isPaused={true}
        maxRiskPerTrade={1}
        maxDailyDrawdown={3}
        dailyDrawdownPct={0.5}
        maxPositions={5}
        openPositionsCount={1}
        consecutiveLosses={3}
        maxConsecutiveLosses={3}
        avgSpread={null}
        avgRR={null}
        riskState={{
          daily_pnl: 0,
          current_drawdown: 0,
          margin_level_pct: 500,
          is_weekend: false,
          date: '2026-11-24',
        } as never}
      />,
    );
    expect(screen.getByText('500%')).toBeInTheDocument();
    expect(screen.getByText('OPEN')).toBeInTheDocument();

    rerenderRiskProto(
      <RiskProtocolsAndGuardianRow
        isTelemetryOffline={false}
        isPaused={false}
        maxRiskPerTrade={1.5}
        maxDailyDrawdown={5}
        dailyDrawdownPct={0}
        maxPositions={17}
        openPositionsCount={2}
        consecutiveLosses={0}
        maxConsecutiveLosses={3}
        avgSpread={null}
        avgRR={null}
        riskState={{
          daily_pnl: 0,
          current_drawdown: 0,
          margin_level_pct: 0,
          is_weekend: false,
          date: '2026-12-04',
        } as never}
      />,
    );
    expect(screen.getByText('0%')).toBeInTheDocument();
    expect(screen.getByText(/Hard Stop 5.0%/)).toBeInTheDocument();

    // RiskScorecardAndMatrixRow: loading vs unverified null vs CAUTION (75%) vs BLOCKED (<70%) vs null pass_rate
    const setSym = vi.fn();
    const { rerender: rerenderScore } = render(
      <RiskScorecardAndMatrixRow
        scorecardSymbol="EURUSD"
        setScorecardSymbol={setSym}
        scorecard={null}
        correlation={null}
        scorecardLoading={true}
      />,
    );
    expect(screen.getByText('Evaluating 22-point deterministic rules...')).toBeInTheDocument();
    expect(screen.getByText('Loading correlation matrix...')).toBeInTheDocument();

    rerenderScore(
      <RiskScorecardAndMatrixRow
        scorecardSymbol="EURUSD"
        setScorecardSymbol={setSym}
        scorecard={null}
        correlation={null}
        scorecardLoading={false}
      />,
    );
    expect(screen.getByText('Scorecard unavailable')).toBeInTheDocument();
    expect(screen.getByText('Correlation matrix unavailable (UNVERIFIED)')).toBeInTheDocument();

    rerenderScore(
      <RiskScorecardAndMatrixRow
        scorecardSymbol="EURUSD"
        setScorecardSymbol={setSym}
        scorecard={{
          passed_count: undefined,
          total_checks: undefined,
          pass_rate_pct: null,
          checks: {
            null_check: null,
            no_reason_check: { passed: true },
          },
        } as never}
        correlation={{
          portfolio_heat: null,
          status: undefined,
          symbols: ['EURUSD', 'USDCHF'],
          matrix: { EURUSD: { EURUSD: 1, USDCHF: -0.5 } },
          correlated_pairs: [{ pair: undefined, correlation: undefined }],
        } as never}
        scorecardLoading={false}
      />,
    );
    expect(screen.getByText('BLOCKED (UNVERIFIED)')).toBeInTheDocument();

    rerenderScore(
      <RiskScorecardAndMatrixRow
        scorecardSymbol="GBPUSD"
        setScorecardSymbol={setSym}
        scorecard={{
          passed_count: 16,
          total_checks: 22,
          pass_rate_pct: 73,
          checks: { c1: { passed: true, reason: 'OK' } },
        } as never}
        correlation={{ portfolio_heat: 0.4, status: 'elevated', symbols: ['EURUSD'], matrix: {} } as never}
        scorecardLoading={false}
      />,
    );
    expect(screen.getByText('CAUTION')).toBeInTheDocument();

    rerenderScore(
      <RiskScorecardAndMatrixRow
        scorecardSymbol="XAUUSD"
        setScorecardSymbol={setSym}
        scorecard={{
          passed_count: 10,
          total_checks: 22,
          pass_rate_pct: 45,
          checks: { c1: { passed: false, reason: 'Blocked' } },
        } as never}
        correlation={null}
        scorecardLoading={false}
      />,
    );
    expect(screen.getByText('BLOCKED')).toBeInTheDocument();

    rerenderScore(
      <RiskScorecardAndMatrixRow
        scorecardSymbol=""
        setScorecardSymbol={setSym}
        scorecard={null}
        correlation={{ portfolio_heat: 0, status: 'normal', symbols: [], matrix: {} } as never}
        scorecardLoading={false}
      />,
    );
    expect(screen.getByText('22-POINT DETERMINISTIC RISK GATE SCORECARD')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'EURUSD' })).toBeInTheDocument();
  });

  it('closes ConditionalTriggersCard, Mt5SignalsHistoryCard, OrderAuditTrailCard, and signalConditionParser', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-11-24T12:00:00Z'));

    // signalConditionParser exhaustive coverage
    expect(isSignalExpired({ id: 1, symbol: 'EURUSD', action: 'BUY', status: 'expired' })).toBe(true);
    expect(isSignalExpired({ id: 2, symbol: 'EURUSD', action: 'BUY', status: 'failed', error_message: 'Signal EXPIRED' })).toBe(true);
    expect(isSignalExpired({ id: 3, symbol: 'EURUSD', action: 'BUY', status: 'pending', created_at: '2026-11-20T00:00:00Z' })).toBe(true);
    expect(isSignalExpired({ id: 4, symbol: 'EURUSD', action: 'BUY', status: 'pending', created_at: '2026-11-24T11:30:00Z' })).toBe(false);

    expect(formatLatency(null, null)).toBe('—');
    expect(formatLatency('2026-11-24T12:00:05Z', '2026-11-24T12:00:00Z')).toBe('—');
    expect(formatLatency('2026-11-24T12:00:00.000Z', '2026-11-24T12:00:00.400Z')).toBe('400ms');
    expect(formatLatency('2026-11-24T12:00:00.000Z', '2026-11-24T12:00:02.500Z')).toBe('2.50s');

    const pForceClose = parseTriggerCondition('force_close', {
      symbol: 'eurusd',
      reason: 'nfp_spike_alpha max_hold_minutes=90 force_session_close=True',
      fire_at: '2026-11-24T15:05:00Z',
    });
    expect(pForceClose.badgeLabel).toBe('Time Stop');
    expect(pForceClose.headline).toContain('1h 30m');
    expect(pForceClose.subDetail).toContain('NFP Spike Alpha • Session Force Close');
    expect(pForceClose.fireAtFormatted).toBe('24 Nov, 15:05 UTC');

    const pForceCloseNoMatch = parseTriggerCondition('force_close', { reason: '' });
    expect(pForceCloseNoMatch.headline).toBe('Max Hold Limit Reached');
    expect(pForceCloseNoMatch.subDetail).toContain('System Default');

    const pCancelDays = parseTriggerCondition('cancel_pending', { reason: 'xti_pairs_readiness ttl_minutes=2880' });
    expect(pCancelDays.headline).toContain('~2d');
    const pCancelExactHr = parseTriggerCondition('cancel_pending', { reason: 'smc_fvg ttl_minutes=120' });
    expect(pCancelExactHr.headline).toContain('2h');
    const pCancelMins = parseTriggerCondition('cancel_pending', { reason: 'custom_strat ttl_minutes=45' });
    expect(pCancelMins.headline).toContain('45m');
    const pCancelNoMatch = parseTriggerCondition('', { reason: 'ttl_minutes' });
    expect(pCancelNoMatch.headline).toBe('Order Validity Expired');
    const pCancelNoReason = parseTriggerCondition('cancel_pending', { reason: null });
    expect(pCancelNoReason.headline).toBe('Order Validity Expired');

    const pPriceAbove = parseTriggerCondition('price_level', { symbol: 'gbpusd', price: '1.25500', direction: 'above', detail: 'Retest OB', fire_at: 'bad-date' });
    expect(pPriceAbove.headline).toBe('Price Crosses Above 1.255');
    expect(pPriceAbove.subDetail).toBe('↳ Retest OB');
    const pPriceBelow = parseTriggerCondition('price_level', { price: 1.24, direction: 'below' });
    expect(pPriceBelow.headline).toBe('Price Crosses Below 1.240');
    const pPriceInferred = parseTriggerCondition('custom_type', { price: 1.3 });
    expect(pPriceInferred.headline).toBe('Price Reaches 1.300');
    const pPriceUndefined = parseTriggerCondition('price_level', {});
    expect(pPriceUndefined.headline).toBe('Price Level Milestone');
    const pPriceNaN = parseTriggerCondition('price_level', { price: 'bad', direction: 'touch', fire_at: 1732449600000 });
    expect(pPriceNaN.headline).toBe('Price Level Milestone');

    // Invalid date throwing catch coverage in formatUtcSchedule
    const origDate = globalThis.Date;
    vi.spyOn(Date.prototype, 'getTime').mockImplementationOnce(() => {
      throw new Error('bad date');
    });
    parseTriggerCondition('indicator', { fire_at: '2026-11-24T12:00:00Z' });
    expect(origDate).toBeDefined();

    expect(parseTriggerCondition('indicator', { detail: 'RSI < 30' }).headline).toBe('Structural Indicator Signal');
    expect(parseTriggerCondition('indicator', null).subDetail).toBe('↳ Wait for indicator confirmation');
    expect(parseTriggerCondition('time', { detail: 'London Open' }).headline).toBe('Scheduled Thesis Re-evaluation');
    expect(parseTriggerCondition('time', null).subDetail).toBe('↳ Scheduled re-evaluation');
    expect(parseTriggerCondition('news', { detail: 'FOMC' }).headline).toBe('Macro Event / News Re-evaluation');
    expect(parseTriggerCondition('news', null).subDetail).toBe('↳ Macro event catalyst');

    const pSmcWithDetail = parseTriggerCondition('fvg_retest', { pattern: 'fvg', detail: 'Wait H1 close' });
    expect(pSmcWithDetail.subDetail).toBe('↳ Wait H1 close');
    const pSmcNoDetail = parseTriggerCondition('fvg_retest', { pattern: 'bos' });
    expect(pSmcNoDetail.subDetail).toBeUndefined();
    const pLongBlank = parseTriggerCondition('   ', ' '.repeat(60));
    expect(pLongBlank.badgeLabel).toBe('   ');
    expect(pLongBlank.subDetail).toContain('...');
    const pShortBlankSpaces = parseTriggerCondition('   ', '   ');
    expect(pShortBlankSpaces.headline).toBe('   ');
    expect(pShortBlankSpaces.subDetail).toBeUndefined();
    const pEmptyTrigger = parseTriggerCondition('', 'Simple fallback note');
    expect(pEmptyTrigger.badgeLabel).toBe('Trigger');
    const pShortBlank = parseTriggerCondition('   ', null);
    expect(pShortBlank.headline).toBe('—');
    expect(pShortBlank.subDetail).toBeUndefined();
    const pShortRaw = parseTriggerCondition('custom', { reason: 'Short reason' });
    expect(pShortRaw.subDetail).toBeUndefined();

    // ConditionalTriggersCard with approveMsg, pending + approvingId match, cancelled neutral badge, dossier click
    const onConfirmApprove = vi.fn();
    const onOpenDossier = vi.fn();
    render(
      <ConditionalTriggersCard
        filteredTriggers={[
          {
            id: 10,
            trigger_type: 'force_close',
            asset_analysis_id: 77,
            status: 'pending',
            condition: { symbol: 'EURUSD', reason: 'smc_fvg max_hold_minutes=60', fire_at: '2026-11-24T15:00:00Z' },
            created_at: '2026-11-24T11:00:00Z',
          },
          {
            id: 11,
            trigger_type: 'price_level',
            asset_analysis_id: null,
            status: 'pending',
            condition: { symbol: 'GBPUSD', price: 1.26, direction: 'above' },
            created_at: '2026-11-24T11:00:00Z',
          },
          {
            id: 12,
            trigger_type: 'news',
            asset_analysis_id: null,
            status: 'cancelled',
            condition: { detail: 'Cancelled manually' },
            created_at: '2026-11-24T10:00:00Z',
          },
          {
            id: 13,
            trigger_type: 'price_level',
            asset_analysis_id: null,
            status: 'fired',
            condition: { symbol: 'XAUUSD', price: 3650, direction: 'above' },
            created_at: '2026-11-24T09:00:00Z',
            fired_at: '2026-11-24T09:30:00Z',
          },
          {
            id: 14,
            trigger_type: 'custom',
            asset_analysis_id: null,
            status: '' as never,
            condition: { detail: 'No status fallback' },
            created_at: '2026-11-24T08:00:00Z',
          },
        ] as never}
        triggerStatusFilter="all"
        onFilterChange={vi.fn()}
        approveMsg="Trigger #11 queued"
        approvingId={10}
        onConfirmApprove={onConfirmApprove}
        onOpenDossier={onOpenDossier}
      />,
    );
    expect(screen.getByText(/Trigger #11 queued/)).toBeInTheDocument();
    expect(screen.getByText('CANCELLED')).toBeInTheDocument();
    expect(screen.getByText('...')).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }));
    expect(onConfirmApprove).toHaveBeenCalledWith(11);
    fireEvent.click(screen.getByRole('button', { name: '#77' }));
    expect(onOpenDossier).toHaveBeenCalledWith({ id: 77 });

    // Mt5SignalsHistoryCard: error_message on active signal, pending status, row/dossier/select/keydown handlers
    const onSelectSig = vi.fn();
    const onSigKey = vi.fn();
    const onSigFilter = vi.fn();
    const onSigDossier = vi.fn();
    render(
      <Mt5SignalsHistoryCard
        filteredCount={2}
        signalStatusFilter="all"
        onFilterChange={onSigFilter}
        aggregatedSignals={[
          {
            primary: {
              id: 201,
              symbol: 'EURUSD',
              action: 'BUY',
              status: 'executed',
              mt5_ticket: 901,
              asset_analysis_id: 55,
              created_at: '2026-11-24T10:00:00Z',
              executed_at: '2026-11-24T10:00:02Z',
              error_message: 'Broker slippage warning',
            },
            items: [],
            count: 2,
            firstCreatedAt: '2026-11-24T10:00:00Z',
            lastCreatedAt: '2026-11-24T10:05:00Z',
          },
          {
            primary: {
              id: 202,
              symbol: 'GBPUSD',
              action: 'SELL',
              status: 'pending',
              mt5_ticket: null,
              asset_analysis_id: null,
              created_at: '2026-11-24T10:01:00Z',
            },
            items: [],
            count: 1,
            firstCreatedAt: '2026-11-24T10:01:00Z',
            lastCreatedAt: '2026-11-24T10:01:00Z',
          },
        ] as never}
        expiredSignals={[
          { id: 301, symbol: 'XAUUSD', action: 'SELL', status: '', created_at: '2026-11-20T08:00:00Z' },
          { id: 302, symbol: 'GBPUSD', action: undefined as never, status: 'expired', error_message: 'Timed out', created_at: '2026-11-20T09:00:00Z' },
        ]}
        selectedSignalId={201}
        onSelectSignal={onSelectSig}
        onKeyDown={onSigKey}
        onOpenDossier={onSigDossier}
      />,
    );
    expect(screen.getByText('Broker slippage warning')).toBeInTheDocument();
    expect(screen.getByText(/TTL Expired without broker fill/)).toBeInTheDocument();
    expect(screen.getAllByText('EXPIRED').length).toBeGreaterThanOrEqual(1);
    fireEvent.click(screen.getByText('#201'));
    expect(onSelectSig).toHaveBeenCalledWith(201);
    const sigDossierBtns = screen.getAllByRole('button', { name: 'Dossier' });
    fireEvent.click(sigDossierBtns[sigDossierBtns.length - 2]);
    fireEvent.click(sigDossierBtns[sigDossierBtns.length - 1]);
    expect(onSigDossier).toHaveBeenCalledWith({ id: 55, symbol: 'EURUSD', ticket: 901 });
    expect(onSigDossier).toHaveBeenCalledWith({ id: undefined, symbol: 'GBPUSD', ticket: undefined });

    // OrderAuditTrailCard: populated orders, filtered view (including action undefined), filter change
    const onOrderFilter = vi.fn();
    const auditOrders = [
      {
        id: 1,
        action: 'place',
        symbol: 'EURUSD',
        requested_by: 'agent',
        approved_by: 'admin',
        params: { lots: 0.2 },
        result: { ticket: 444 },
        timestamp: '2026-11-24T11:00:00Z',
      },
      {
        id: 2,
        action: 'close',
        symbol: 'XAUUSD',
        requested_by: null,
        approved_by: null,
        params: 'raw params str',
        result: 'raw result str',
        timestamp: '2026-11-24T11:05:00Z',
      },
      {
        id: 3,
        action: undefined,
        symbol: 'GBPUSD',
        requested_by: null,
        params: null,
        result: null,
        timestamp: null,
      },
    ];
    const { rerender: rerenderAudit } = render(
      <OrderAuditTrailCard orders={auditOrders as never} orderActionFilter="all" onFilterChange={onOrderFilter} />,
    );
    expect(screen.getByText('admin')).toBeInTheDocument();
    expect(screen.getAllByText('system').length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText('N/A')).toBeInTheDocument();
    fireEvent.change(screen.getByDisplayValue('All Actions'), { target: { value: 'place' } });
    expect(onOrderFilter).toHaveBeenCalledWith('place');
    rerenderAudit(<OrderAuditTrailCard orders={auditOrders as never} orderActionFilter="place" onFilterChange={onOrderFilter} />);
    expect(screen.queryByText('#3')).not.toBeInTheDocument();
  });

  it('closes LiveLogsViewerCard and SystemQualityAndTelemetryCards partial branches', async () => {
    vi.stubGlobal('WebSocket', MockLogsWs as unknown as typeof WebSocket);

    const logsSpy = vi
      .spyOn(api, 'systemLogs')
      .mockResolvedValueOnce({
        file: '',
        lines: [{ level: undefined, line: undefined }, { level: 'INFO', line: 'Engine started' }],
      } as never)
      .mockRejectedValueOnce(new Error('Role forbidden'))
      .mockRejectedValueOnce('raw log error')
      .mockResolvedValueOnce({ file: 'monika.log', lines: undefined } as never);

    const ticketSpy = vi
      .spyOn(api, 'createWsTicket')
      .mockResolvedValueOnce({ ticket: 'logs-tkt' } as never)
      .mockRejectedValueOnce(new Error('ws ticket rejected'));

    await act(async () => {
      await nodeRegistry.upsertNode(
        {
          nodeId: 'nd_logs_pinned',
          label: 'Logs Node',
          mode: 'vps',
          endpoints: ['https://127.0.0.1:8000'],
          certPinSha256: 'pin_logs_sha256',
          authKind: 'device_token',
        },
        'logs-tok',
      );
      await nodeRegistry.switchActiveNode('nd_logs_pinned');
    });
    useDashboardStore.setState({ isAuthenticated: true });
    const { unmount } = render(<LiveLogsViewerCard />);
    expect(screen.getByText(/Collapsed\. Expand to view secret-redacted runtime logs/i)).toBeInTheDocument();

    // Open logs -> success with empty file fallback & null line
    fireEvent.click(screen.getByRole('button', { name: 'SHOW LOGS' }));
    expect(await screen.findByText(/Engine started/)).toBeInTheDocument();

    // Change log level -> Error branch, then non-Error branch
    const levelSelect = screen.getByLabelText('Minimum log level');
    fireEvent.change(levelSelect, { target: { value: 'WARNING' } });
    expect(await screen.findByText('Role forbidden')).toBeInTheDocument();

    fireEvent.change(levelSelect, { target: { value: 'ERROR' } });
    expect(await screen.findByText('Unable to load system logs (owner authentication required).')).toBeInTheDocument();

    // Recover logs (with lines: undefined), then toggle TAIL LIVE -> WebSocket snapshot, log_line, malformed JSON, other type, onerror, and unmount cleanup
    fireEvent.change(levelSelect, { target: { value: 'DEBUG' } });
    await waitFor(() => expect(logsSpy).toHaveBeenCalledTimes(4));
    fireEvent.click(screen.getByRole('button', { name: 'TAIL LIVE' }));
    await waitFor(() => expect(MockLogsWs.instances).toHaveLength(1));

    const ws1 = MockLogsWs.instances[0];
    act(() => {
      ws1.onmessage?.({ data: JSON.stringify({ type: 'snapshot', lines: [{ level: 'INFO', line: 'Snap line' }] }) });
      ws1.onmessage?.({ data: JSON.stringify({ type: 'log_line', line: 'Live tail line' }) });
      ws1.onmessage?.({ data: JSON.stringify({ type: 'heartbeat' }) });
      ws1.onmessage?.({ data: '{bad json' });
    });
    expect(screen.getByText(/Live tail line/)).toBeInTheDocument();

    // onerror disables stream
    act(() => {
      ws1.onerror?.();
    });
    expect(screen.getByRole('button', { name: 'TAIL LIVE' })).toBeInTheDocument();

    // Second TAIL LIVE rejects createWsTicket
    fireEvent.click(screen.getByRole('button', { name: 'TAIL LIVE' }));
    await waitFor(() => expect(ticketSpy).toHaveBeenCalledTimes(2));

    // Re-open TAIL LIVE under https + empty host fallback, then unmount closes OPEN ws
    vi.stubGlobal('location', { protocol: 'https:', host: '' } as unknown as Location);
    ticketSpy.mockResolvedValueOnce({ ticket: 'logs-tkt-2' } as never);
    fireEvent.click(screen.getByRole('button', { name: 'TAIL LIVE' }));
    await waitFor(() => expect(MockLogsWs.instances).toHaveLength(2));
    expect(MockLogsWs.instances[1].url).toContain('wss://127.0.0.1:8000/ws/logs');
    unmount();
    expect(MockLogsWs.instances[1].close).toHaveBeenCalledTimes(1);

    // Late settled promises after unmount guard (`if (!active) return;` in both .then and .catch)
    let rejectLateLogs!: (err: unknown) => void;
    logsSpy.mockImplementationOnce(() => new Promise((_, rej) => { rejectLateLogs = rej; }) as never);
    ticketSpy.mockResolvedValueOnce({ ticket: 'late' } as never);
    const { unmount: unmountLate } = render(<LiveLogsViewerCard />);
    fireEvent.click(screen.getByRole('button', { name: 'SHOW LOGS' }));
    fireEvent.click(screen.getByRole('button', { name: 'TAIL LIVE' }));
    unmountLate();
    await act(async () => {
      rejectLateLogs(new Error('late logs fail'));
      await Promise.resolve();
      await Promise.resolve();
    });

    let resolveLateLogs!: (val: unknown) => void;
    logsSpy.mockImplementationOnce(() => new Promise((res) => { resolveLateLogs = res; }) as never);
    const { unmount: unmountLateResolve } = render(<LiveLogsViewerCard />);
    fireEvent.click(screen.getByRole('button', { name: 'SHOW LOGS' }));
    unmountLateResolve();
    await act(async () => {
      resolveLateLogs({ file: 'late.log', lines: [] });
      await Promise.resolve();
      await Promise.resolve();
    });

    // NODE_CHANGED_EVENT resets logs & refreshes on new node
    logsSpy.mockResolvedValueOnce({
      file: 'node2.log',
      lines: [{ level: 'INFO', line: 'Node 2 active' }],
    } as never);
    const { unmount: unmountNodeSwitch } = render(<LiveLogsViewerCard />);
    fireEvent.click(screen.getByRole('button', { name: 'SHOW LOGS' }));
    await waitFor(() => expect(screen.getByText(/Node 2 active/)).toBeInTheDocument());
    logsSpy.mockResolvedValueOnce({
      file: 'node3.log',
      lines: [{ level: 'INFO', line: 'Node 3 active' }],
    } as never);
    act(() => {
      window.dispatchEvent(new CustomEvent(NODE_CHANGED_EVENT, { detail: { nodeId: 'nd_3' } }));
    });
    await waitFor(() => expect(screen.getByText(/Node 3 active/)).toBeInTheDocument());
    unmountNodeSwitch();
    nodeRegistry.resetForTests();

    // SystemQualityCard & SsvpHealthCard remaining branches
    const { rerender: rerenderSys } = render(
      <>
        <SystemQualityCard analysisQuality={null} />
        <SsvpHealthCard ssvpHealth={null} />
      </>,
    );
    expect(screen.queryByText('ANALYSIS QUALITY METRICS (7D)')).not.toBeInTheDocument();

    rerenderSys(
      <>
        <SystemQualityCard
          analysisQuality={{
            alert: true,
            compliance_rate_pct: 95,
            win_rate_pct: 52,
            avg_confluence_score: 7.4,
            avg_priced_in_score: 3.2,
            confluence_score_distribution: { high: 5, medium: 3, low: 2 },
          } as never}
        />
        <SsvpHealthCard
          ssvpHealth={{
            status: 'healthy',
            timestamp: '2026-11-24T12:00:00Z',
            calibration: { result: { is_cds_predictive: true }, calibrated_threshold: 0.65 },
            inflation: { detected: false },
          } as never}
        />
      </>,
    );
    expect(screen.getByText('VALID / PREDICTIVE')).toBeInTheDocument();
    expect(screen.getByText('0.65')).toBeInTheDocument();
    expect(screen.getByText('NORMAL / UNBIASED')).toBeInTheDocument();

    rerenderSys(
      <>
        <SystemQualityCard
          analysisQuality={{
            alert: false,
            compliance_rate_pct: undefined,
            win_rate_pct: 30,
            avg_confluence_score: null,
            avg_priced_in_score: null,
            confluence_score_distribution: undefined,
          } as never}
        />
        <SsvpHealthCard
          ssvpHealth={{
            status: undefined,
            timestamp: '2026-11-24T12:00:00Z',
            calibration: { result: { is_cds_predictive: false }, calibrated_threshold: null },
            inflation: { detected: true },
          } as never}
        />
      </>,
    );
    expect(screen.getByText('CALIBRATION DRIFT')).toBeInTheDocument();
    expect(screen.getByText('INFLATION DETECTED')).toBeInTheDocument();

    rerenderSys(
      <>
        <SystemQualityCard
          analysisQuality={{
            compliance_rate_pct: 80,
            win_rate_pct: null,
            confluence_score_distribution: { high: 5 },
          } as never}
        />
        <SsvpHealthCard
          ssvpHealth={{
            status: 'degraded',
            timestamp: '2026-11-24T12:00:00Z',
            calibration: undefined,
            inflation: undefined,
          } as never}
        />
      </>,
    );
    expect(screen.getAllByText('UNVERIFIED').length).toBeGreaterThanOrEqual(3);

    render(
      <>
        <SsvpHealthCard
          ssvpHealth={{
            status: 'healthy',
            timestamp: '2026-11-24T12:00:00Z',
            calibration: { result: { is_cds_predictive: true, new_thresholds: { block_buysell: 4.25 } } },
            inflation: { detected: false },
          } as never}
        />
        <SsvpHealthCard
          ssvpHealth={{
            status: 'healthy',
            timestamp: '2026-11-24T12:00:00Z',
            calibration: { result: { current_thresholds: { block_buysell: 3.75 } } },
            inflation: { detected: false },
          } as never}
        />
        <SsvpHealthCard
          ssvpHealth={{
            status: 'healthy',
            timestamp: '2026-11-24T12:00:00Z',
            calibration: { new_thresholds: { block_buysell: 3.5 } },
            inflation: { detected: false },
          } as never}
        />
        <SsvpHealthCard
          ssvpHealth={{
            status: 'healthy',
            timestamp: '2026-11-24T12:00:00Z',
            calibration: { current_thresholds: { block_buysell: 2.8 } },
            inflation: { detected: false },
          } as never}
        />
      </>,
    );
    expect(screen.getByText('4.25')).toBeInTheDocument();
    expect(screen.getByText('3.75')).toBeInTheDocument();
    expect(screen.getByText('3.50')).toBeInTheDocument();
    expect(screen.getByText('2.80')).toBeInTheDocument();

    rerenderSys(
      <SystemQualityCard
        analysisQuality={{
          compliance_rate_pct: 92,
          win_rate_pct: 50,
          confluence_score_distribution: {},
        } as never}
      />,
    );
    expect(screen.getByText('High: 0')).toBeInTheDocument();
  });
});
