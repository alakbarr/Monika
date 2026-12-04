import React from 'react';
import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';

const { mockCreateChart } = vi.hoisted(() => {
  const seriesSetData = vi.fn();
  const seriesUpdate = vi.fn();
  const addSeries = vi.fn(() => ({
    setData: seriesSetData,
    update: seriesUpdate,
    createPriceLine: vi.fn(() => ({})),
    removePriceLine: vi.fn(),
  }));
  const createChart = vi.fn(() => ({
    addSeries,
    panes: () => [{ setStretchFactor: vi.fn() }],
    timeScale: () => ({
      getVisibleLogicalRange: () => null,
      setVisibleLogicalRange: vi.fn(),
      fitContent: vi.fn(),
    }),
    subscribeCrosshairMove: vi.fn(),
    unsubscribeCrosshairMove: vi.fn(),
    applyOptions: vi.fn(),
    remove: vi.fn(),
  }));
  return {
    mockCreateChart: createChart,
  };
});

vi.mock('lightweight-charts', () => ({
  createChart: mockCreateChart,
  ColorType: { Solid: 'solid' },
  CrosshairMode: { Normal: 0 },
  CandlestickSeries: 'CandlestickSeries',
  LineSeries: 'LineSeries',
  HistogramSeries: 'HistogramSeries',
  createSeriesMarkers: vi.fn(),
}));

vi.mock('recharts', () => {
  const ChartShell = ({ children }: { children?: React.ReactNode }) => (
    <svg data-testid="recharts-chart">{children}</svg>
  );
  return {
    ResponsiveContainer: ({ children }: { children?: React.ReactNode }) => (
      <div data-testid="responsive-container">{children}</div>
    ),
    BarChart: ChartShell,
    LineChart: ChartShell,
    AreaChart: ChartShell,
    Bar: ({ dataKey }: { dataKey?: string }) => <g data-testid={`bar-${dataKey}`} />,
    Line: () => <g data-testid="recharts-line" />,
    Area: () => <g data-testid="recharts-area" />,
    XAxis: () => <g data-testid="xaxis" />,
    YAxis: () => <g data-testid="yaxis" />,
    Tooltip: () => <g data-testid="tooltip" />,
    ReferenceLine: () => <g data-testid="ref-line" />,
    CartesianGrid: () => <g data-testid="grid" />,
  };
});

import { PerformancePanel } from '../PerformancePanel';
import { PerformanceBySymbolTable } from '../performance/PerformanceBySymbolTable';
import { AssetAnalysisWorkspace } from '../brief_data/AssetAnalysisWorkspace';
import { CalendarCotWorkspace } from '../brief_data/CalendarCotWorkspace';
import { FedWatchWorkspace } from '../brief_data/FedWatchWorkspace';
import { SentimentWorkspace } from '../brief_data/SentimentWorkspace';
import { VixWorkspace } from '../brief_data/VixWorkspace';
import { MacroCalendarBiasRow } from '../market_data/MacroCalendarBiasRow';
import { SentimentYieldsRow } from '../market_data/SentimentYieldsRow';
import { FedWatchCotRow } from '../market_data/FedWatchCotRow';
import { TechnicalSmcCard } from '../market_data/TechnicalSmcCard';
import { WatchlistVixRow } from '../market_data/WatchlistVixRow';
import { useDashboardStore } from '../../../store/dashboardStore';
import { api } from '../../../lib/api';
import { sounds } from '../../../lib/soundEffects';

const resetStore = (overrides: Record<string, unknown> = {}) => {
  useDashboardStore.setState({
    loading: false,
    overview: null,
    paperStats: null,
    factorAnalysis: null,
    decisionDist: null,
    vixHistory: [],
    brief: null,
    marketQuotes: {},
    selectedSymbol: null,
    lastTickBySymbol: {},
    loadChartConfigsFromServer: vi.fn().mockResolvedValue(undefined),
    saveChartWorkspaceConfig: vi.fn().mockResolvedValue(undefined),
    applyChartPreset: vi.fn().mockResolvedValue(undefined),
    ...overrides,
  });
};

const mockMarketApis = (opts: {
  indicators?: Record<string, unknown> | null;
  indicatorsReject?: boolean;
  structure?: Record<string, unknown> | null;
  structureReject?: boolean;
  calendar?: Array<Record<string, unknown>>;
  calendarReject?: boolean;
  fedwatch?: Record<string, unknown> | null;
  fedwatchReject?: boolean;
  yields?: Record<string, unknown> | null;
  yieldsReject?: boolean;
  fearGreed?: Record<string, unknown> | null;
  fearGreedReject?: boolean;
  sentimentComp?: Record<string, unknown> | null;
  sentimentCompReject?: boolean;
} = {}) => {
  vi.spyOn(api, 'marketChartWorkspace').mockResolvedValue({
    symbol: 'EURUSD',
    timeframe: 'H4',
    source: 'mt5',
    spread: 0.4,
    candles: [
      { time: 1732204800, open: 1.05, high: 1.055, low: 1.049, close: 1.053, volume: 100 },
    ],
    indicator_series: {},
    indicator_summary: {},
  } as never);

  if (opts.indicatorsReject) {
    vi.spyOn(api, 'marketIndicators').mockRejectedValue(new Error('ind offline'));
  } else {
    vi.spyOn(api, 'marketIndicators').mockResolvedValue(
      (opts.indicators !== undefined ? { indicators: opts.indicators } : { indicators: null }) as never,
    );
  }

  if (opts.structureReject) {
    vi.spyOn(api, 'marketStructure').mockRejectedValue(new Error('struct offline'));
  } else {
    vi.spyOn(api, 'marketStructure').mockResolvedValue((opts.structure ?? null) as never);
  }

  if (opts.calendarReject) {
    vi.spyOn(api, 'calendarUpcoming').mockRejectedValue(new Error('cal offline'));
  } else {
    vi.spyOn(api, 'calendarUpcoming').mockResolvedValue((opts.calendar ?? []) as never);
  }

  if (opts.fedwatchReject) {
    vi.spyOn(api, 'marketFedWatch').mockRejectedValue(new Error('fw offline'));
  } else {
    vi.spyOn(api, 'marketFedWatch').mockResolvedValue((opts.fedwatch ?? null) as never);
  }

  if (opts.yieldsReject) {
    vi.spyOn(api, 'marketYields').mockRejectedValue(new Error('yields offline'));
  } else {
    vi.spyOn(api, 'marketYields').mockResolvedValue((opts.yields ?? null) as never);
  }

  if (opts.fearGreedReject) {
    vi.spyOn(api, 'marketFearGreed').mockRejectedValue(new Error('fg offline'));
  } else {
    vi.spyOn(api, 'marketFearGreed').mockResolvedValue((opts.fearGreed ?? null) as never);
  }

  if (opts.sentimentCompReject) {
    vi.spyOn(api, 'marketSentimentComposite').mockRejectedValue(new Error('sc offline'));
  } else {
    vi.spyOn(api, 'marketSentimentComposite').mockResolvedValue((opts.sentimentComp ?? null) as never);
  }
};

describe('PerformancePanel and performance subcomponents', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(sounds, 'playClick').mockImplementation(() => {});
    resetStore();
  });

  it('renders loading skeletons when loading is true', () => {
    resetStore({ loading: true });
    const { container } = render(<PerformancePanel />);
    expect(container.querySelectorAll('.ws-surface')).toHaveLength(3);
    expect(screen.queryByText(/Paper Trading Graduation Gate/i)).not.toBeInTheDocument();
  });

  it('renders fail-closed offline state when paperStats, factorAnalysis, and decisionDist are null', () => {
    resetStore({ loading: false, paperStats: null, overview: { account_balance: 0 } });
    render(<PerformancePanel />);

    expect(screen.getByText('UNVERIFIED')).toBeInTheDocument();
    expect(screen.getByText('No data')).toBeInTheDocument();
    expect(screen.getByText('No paper trading data available.')).toBeInTheDocument();
    expect(screen.getByText('LOCKED')).toBeInTheDocument();
    expect(screen.getByText(/Completed Trades/)).toBeInTheDocument();
    expect(screen.queryByText(/Performance by Asset/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Trading Decision Distribution/i)).not.toBeInTheDocument();
  });

  it('renders locked graduation state, optional fallbacks, equity curve with normalized base, and filtered session buckets', () => {
    resetStore({
      overview: null,
      paperStats: {
        total_trades: 12,
        win_rate_pct: 41.67,
        has_positive_edge: false,
        avg_win_pct: 1.5,
        avg_loss_pct: undefined,
        avg_rr_achieved: null,
        expectancy_per_trade_R: -0.18,
        avg_win_hold_hours: 4.5,
        avg_loss_hold_hours: 1.2,
        recent_20: [
          { symbol: 'EURUSD', exit_reason: 'tp_hit', pnl_pct: 1.2 },
          { symbol: 123 as never, exit_reason: null as never, pnl_pct: undefined as never },
        ],
        by_symbol: {},
        session_buckets: {
          single_trade: { total: 1, wins: 1, label: 'Ignored Bucket' },
          london: { total: 4, wins: 3, label: 'London Session' },
          ny: { total: 4, wins: 2, label: 'NY Session' },
          asia: { total: 3, wins: 1, label: 'Asia Session' },
        },
      },
      factorAnalysis: {
        insufficient_data: true,
        total_trades_analyzed: 12,
        days_analyzed: 7,
        factor_effectiveness: { rsi_neutral: { win_rate: 50, total: 10, wins: 5, assessment: 'MODERATE' } },
      },
      decisionDist: {
        EURUSD: { buy: 3, sell: 2, wait: 4, avoid: 1, trade_rate_pct: 50 },
      },
    });

    render(<PerformancePanel />);

    expect(screen.getByText('LOCKED (38 TRADES REMAINING)')).toBeInTheDocument();
    expect(screen.getByText(/Normalized index base 100\.0/i)).toBeInTheDocument();
    expect(screen.getByText('0.00')).toBeInTheDocument();
    expect(screen.queryByText(/Performance by Asset/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Confluence Factor Effectiveness/i)).not.toBeInTheDocument();

    expect(screen.queryByText('Ignored Bucket')).not.toBeInTheDocument();
    expect(screen.getByText('London Session')).toBeInTheDocument();
    expect(screen.getByText('75%')).toBeInTheDocument();
    expect(screen.getByText('NY Session')).toBeInTheDocument();
    expect(screen.getByText('50%')).toBeInTheDocument();
    expect(screen.getByText('Asia Session')).toBeInTheDocument();
    expect(screen.getByText('33%')).toBeInTheDocument();
  });

  it('renders graduated state with verified account balance, factor heatmap, and sorted symbol table', () => {
    resetStore({
      overview: { account_balance: 25000 },
      paperStats: {
        total_trades: 60,
        win_rate_pct: 62.5,
        has_positive_edge: true,
        avg_win_pct: 2.1,
        avg_loss_pct: 0.9,
        avg_rr_achieved: 2.33,
        expectancy_per_trade_R: 0.65,
        avg_win_hold_hours: 6.0,
        avg_loss_hold_hours: 2.0,
        recent_20: [{ symbol: 'XAUUSD', exit_reason: 'tp_hit', pnl_pct: 2.5 }],
        by_symbol: {
          EURUSD: { trades: 20, wins: 12, win_rate: 60, pnl_pct: 5.2 },
          AUDUSD: { trades: 0, wins: 0, win_rate: 0, pnl_pct: 1.5 },
          GBPUSD: { trades: 20, wins: 10, win_rate: 50, pnl_pct: 0 },
          USDJPY: { trades: 20, wins: 7, win_rate: 35, pnl_pct: -2.1 },
        },
        session_buckets: undefined,
      },
      factorAnalysis: {
        insufficient_data: false,
        total_trades_analyzed: 60,
        days_analyzed: 30,
        factor_effectiveness: {
          fundamental_bias: { win_rate: 68, total: 25, wins: 17, assessment: 'STRONG_PREDICTOR', significant: true },
        },
      },
      decisionDist: {
        XAUUSD: { buy: 5, sell: 1, wait: 2, avoid: 0, trade_rate_pct: 75 },
      },
    });

    render(<PerformancePanel />);

    expect(screen.getByText('GRADUATION READY (55%+ WR & 50+ TRADES)')).toBeInTheDocument();
    expect(screen.getByText('UNLOCKED')).toBeInTheDocument();
    expect(screen.getByText('2.33')).toBeInTheDocument();
    expect(screen.getByText(/Verified account base/i)).toBeInTheDocument();
    expect(screen.getByText(/Performance by Asset \/ Symbol/i)).toBeInTheDocument();
    expect(screen.getByText(/60 Trades · 30d/)).toBeInTheDocument();
    expect(screen.getByText(/\(non-TP\/SL exit\)/i)).toBeInTheDocument();

    const rows = screen.getAllByRole('row');
    expect(within(rows[1]).getByText('EURUSD')).toBeInTheDocument();
    expect(within(rows[2]).getByText('AUDUSD')).toBeInTheDocument();
    expect(within(rows[3]).getByText('GBPUSD')).toBeInTheDocument();
    expect(within(rows[4]).getByText('USDJPY')).toBeInTheDocument();
  });

  it('handles missing optional paperStats fields via nullish fallbacks and empty symbol table', () => {
    resetStore({
      paperStats: {
        total_trades: undefined,
        win_rate_pct: undefined,
        has_positive_edge: undefined,
        avg_win_pct: 0,
        avg_loss_pct: 0,
        avg_rr_achieved: 1.0,
        expectancy_per_trade_R: 0,
        avg_win_hold_hours: 0,
        avg_loss_hold_hours: 0,
        recent_20: [],
      } as never,
    });

    const { container } = render(<PerformancePanel />);
    expect(screen.getByText('LOCKED (50 TRADES REMAINING)')).toBeInTheDocument();
    expect(screen.queryByText(/Out-of-Sample Simulated Equity Curve/i)).not.toBeInTheDocument();

    // Exercise mid-tier winRate (45..54.9%) + negative equity curve return
    resetStore({
      overview: { account_balance: 10000 },
      paperStats: {
        total_trades: 10,
        win_rate_pct: 50,
        has_positive_edge: false,
        avg_win_pct: 1.0,
        avg_loss_pct: 1.5,
        avg_rr_achieved: 0.67,
        expectancy_per_trade_R: -0.1,
        avg_win_hold_hours: 2.0,
        avg_loss_hold_hours: 3.0,
        recent_20: [{ symbol: 'BTCUSD', exit_reason: 'sl_hit', pnl_pct: -2.5 }],
      } as never,
    });
    render(<PerformancePanel />);
    expect(screen.getAllByText(/9,750/).length).toBeGreaterThanOrEqual(1);

    const emptySymbolTable = render(<PerformanceBySymbolTable bySymbol={{}} />);
    expect(emptySymbolTable.container).toBeEmptyDOMElement();
    expect(container).toBeTruthy();
  });
});

describe('BriefData re-homed market_data subcomponents', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    resetStore();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('fetches market telemetry across relocated Vix/AssetAnalysis/CalendarCot/FedWatch/Sentiment views and handles selection', async () => {
    resetStore({
      selectedSymbol: null,
      vixHistory: [
        { date: '2026-11-23', close: 18.2 },
        { date: '2026-11-24', close: 32.5 },
      ],
      marketQuotes: {
        XAUUSD: { bid: 2650.5, ask: 2651.0, changePct: 1.25 },
        EURUSD: { price: 1.085, change_pct: -0.45 },
        GBPUSD: { bid: 1.27, ask: 1.269, spread: 0.0003 },
        USDJPY: { bid: 154.5, ask: 154.0 },
        BTCUSD: { bid: 94500.5, ask: 94510.5, spread: -1 },
        XTIUSD: { price: 0, bid: 0 },
        XBRUSD: { bid: 75.5 },
      },
      brief: {
        structured: {
          currency_bias: { USD: 'bullish', EUR: 'bearish', JPY: 'neutral', CHF: 'mixed' },
          priced_in_assessment: {
            dominant_driver: 'Fed Hold',
            priced_in_score: 8,
            sell_the_news_risk: 'Elevated',
          },
          contrarian_opportunities: [
            { asset: 'EURUSD', rationale: 'Extreme short crowding' },
            { opportunity: 'Gold Breakout', description: 'Central bank accumulation' },
            { summary: 'Fallback summary' },
            {},
            'Raw contrarian string',
          ],
        },
      },
    });

    vi.spyOn(api, 'calendarEvents').mockResolvedValue([
      {
        event_time: '2026-11-24T13:30:00Z',
        currency: 'USD',
        event_name: 'US Core PCE',
        impact: 'HIGH',
        forecast: '2.8%',
        previous: '2.7%',
        actual: '2.9%',
      },
      {
        event_time: 'invalid-date',
        currency: '',
        event_name: 'ECB Presser',
        impact: '',
        forecast: '',
        previous: '',
        actual: null,
      },
      {
        event_time: null as never,
        currency: 'JPY',
        event_name: 'BoJ Summary',
        impact: 'low',
        forecast: '—',
        previous: '—',
      },
    ] as never);
    vi.spyOn(api, 'marketCot').mockResolvedValue([]);
    vi.spyOn(api, 'newsSentiment').mockResolvedValue({ period_hours: 24, total_articles: 0, currencies: {}, timestamp: '' });
    vi.spyOn(api, 'debateOutcomes').mockResolvedValue({ total: 0, items: [] });

    mockMarketApis({
      indicators: {
        rsi_14: { value: 62.4, direction: 'rising' },
        ema_bias: { value: 'bearish', direction: 'falling' },
        atr_14: { value: 0.0085, direction: 'flat' },
        macd: { macd: 0.0012, signal: 0.0008, hist: 0.0004 },
      },
      structure: {
        order_blocks: [
          { direction: 'bullish', price_low: 1.08, price_high: 1.082 },
          { direction: 'bearish', price_low: 1.09, price_high: 1.092 },
          { direction: undefined as never, price_low: 1.07, price_high: 1.072 },
        ],
        structure_breaks: [{ type: 'BOS_BULL', direction: 'up_trend', price: 1.0885 }],
        fair_value_gaps: [
          { direction: 'bullish', gap_low: 1.081, gap_high: 1.083 },
          { direction: undefined as never, bottom_price: 1.075, top_price: 1.077 },
        ],
      },
      fedwatch: {
        fedwatch: [
          {
            meeting_date: '2026-12-18',
            probabilities: {
              current_rate_ref: 0.045,
              most_likely: 'Hold 4.25-4.50%',
              probabilities: {
                '425-450': 82.4,
                '400-425': { probability: 17.6, action: 'cut_25bps' },
                other_key: { action: undefined },
                str_key: 'ignored' as never,
              },
            },
          },
        ],
        central_banks: [
          { bank: 'FED', current_rate: 4.5, prob_cut: 18 },
          { bank: 'ECB', current_rate: '3.25%' as never, prob_cut: undefined },
          { bank: undefined, current_rate: undefined, prob_cut: 0 },
        ],
      },
      yields: {
        spread_2s10s: -0.22,
        is_inverted: true,
        treasury_yields: [
          { tenor: undefined, yield_percent: undefined },
          { tenor: '10Y', yield_percent: 4.15 },
          { tenor: '2Y', yield_percent: 4.37 },
          { tenor: '15Y', yield_percent: '4.25%' as never },
          { tenor: '1M', yield_percent: undefined },
          { tenor: undefined, yield_percent: 3.8 },
          { tenor: '10Y_INFLATION', yield_percent: 2.35 },
          { tenor: '10Y_REAL', yield_percent: '1.80%' as never },
          { tenor: '5Y_TIPS', yield_percent: undefined },
        ],
        global_bonds: [
          { country_tenor: 'DE_10Y', yield_percent: 2.25 },
          { country_tenor: 'DE_10Y', yield_percent: 2.10 },
          { country_tenor: undefined, yield_percent: '3.10%' as never },
          { country_tenor: 'UK_10Y', yield_percent: undefined },
        ],
      },
      fearGreed: {
        current_value: 20,
        classification: 'Extreme Fear',
        interpretation: 'Risk-off positioning',
        wow_change: -5,
      },
      sentimentComp: {
        crypto: { ratios: { BTCUSDT: { long_percent: 78.2, short_percent: 21.8 } } },
        forex_fxssi: { ratios: { EURUSD: { long_percent: 22.0, short_percent: 78.0 } } },
        institutional_cot: [
          { market_code: 'EUR_FX', net_position: 12450 },
          { market_code: 'GOLD', net_position: -8320 },
          { market_code: 'OIL', net_position: undefined },
        ],
      },
    });

    render(
      <>
        <VixWorkspace />
        <AssetAnalysisWorkspace />
        <CalendarCotWorkspace />
        <SentimentWorkspace />
        <FedWatchWorkspace />
      </>,
    );

    await waitFor(
      () => {
        expect(screen.getByText('US Core PCE')).toBeInTheDocument();
        expect(screen.getByText('4.25% – 4.50%')).toBeInTheDocument();
        expect(screen.getByText('EXTREME FEAR')).toBeInTheDocument();
        expect(screen.getByText('INVERTED')).toBeInTheDocument();
      },
      { timeout: 20000 },
    );

    // Switch AssetAnalysisWorkspace to Technical & SMC tab to verify order blocks
    fireEvent.click(screen.getByRole('tab', { name: 'Technical & SMC' }));
    expect(screen.getByText(/Order Blocks \(3\)/)).toBeInTheDocument();

    expect(screen.getByText('2.9%')).toBeInTheDocument();
    expect(screen.getByText('CROWD LONG')).toBeInTheDocument();
    expect(screen.getByText('CROWD SHORT')).toBeInTheDocument();
    expect(screen.getAllByText('+12,450').length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText('-8,320').length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/10Y Breakeven Inflation:/)).toBeInTheDocument();
    expect(screen.getByText(/10Y Real TIPS Yield:/)).toBeInTheDocument();
    expect(screen.getByText(/5Y TIPS:/)).toBeInTheDocument();
    // Deduplicated global bonds: DE 10Y appears only once
    expect(screen.getAllByText('DE 10Y')).toHaveLength(1);

    const watchlistContainer = screen.getByText('Multi-Asset Watchlist').closest('.ws-surface') as HTMLElement;
    const xauRow = within(watchlistContainer).getByText('XAUUSD').closest('tr') as HTMLElement;
    fireEvent.click(xauRow);
    await waitFor(() => {
      expect(api.marketIndicators).toHaveBeenCalledWith('XAUUSD', 'H1');
    });

    const gbpRow = within(watchlistContainer).getByText('GBPUSD').closest('tr') as HTMLElement;
    fireEvent.keyDown(gbpRow, { key: 'Escape' });
    fireEvent.keyDown(gbpRow, { key: 'Enter' });
    await waitFor(() => {
      expect(api.marketIndicators).toHaveBeenCalledWith('GBPUSD', 'H1');
    });

    const jpyRow = within(watchlistContainer).getByText('USDJPY').closest('tr') as HTMLElement;
    fireEvent.keyDown(jpyRow, { key: ' ' });
    await waitFor(() => {
      expect(api.marketIndicators).toHaveBeenCalledWith('USDJPY', 'H1');
    });

    const btcRow = within(watchlistContainer).getByText('BTCUSD').closest('tr') as HTMLElement;
    fireEvent.click(within(btcRow).getByRole('button', { name: 'Chart' }));
    await waitFor(() => {
      expect(api.marketIndicators).toHaveBeenCalledWith('BTCUSD', 'H1');
    });
  }, 25000);

  it('uses brief key_upcoming_risks fallback when calendar API returns empty/rejected and handles API rejections cleanly', async () => {
    resetStore({
      selectedSymbol: 'EURUSD',
      vixHistory: [{ date: '2026-11-24', close: 24.5 }],
      brief: {
        structured: {
          key_upcoming_risks: [
            { time: '14:00 UTC', event: 'CPI Release', expected_impact: 'HIGH' },
            { time: '', event: '', expected_impact: '' },
          ],
        },
      },
    });

    vi.spyOn(api, 'calendarEvents').mockRejectedValue(new Error('cal offline'));
    vi.spyOn(api, 'marketCot').mockRejectedValue(new Error('cot offline'));
    vi.spyOn(api, 'newsSentiment').mockRejectedValue(new Error('ns offline'));
    vi.spyOn(api, 'debateOutcomes').mockResolvedValue({ total: 0, items: [] });

    mockMarketApis({
      indicatorsReject: true,
      structureReject: true,
      calendarReject: true,
      fedwatchReject: true,
      yieldsReject: true,
      fearGreedReject: true,
      sentimentCompReject: true,
    });

    render(
      <>
        <VixWorkspace />
        <AssetAnalysisWorkspace />
        <CalendarCotWorkspace />
        <SentimentWorkspace />
        <FedWatchWorkspace />
      </>,
    );

    await waitFor(() => {
      expect(screen.getByText('CPI Release')).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole('tab', { name: 'Technical & SMC' }));
    expect(screen.getByText(/No indicator snapshot available for EURUSD/i)).toBeInTheDocument();

    expect(screen.getAllByText('UNVERIFIED FEED').length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText('NO YIELD FEED').length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText(/CME FedWatch FOMC rate probability feed not yet synchronized/i).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/No active order blocks/i)).toBeInTheDocument();
    expect(screen.getByText(/No structure breaks detected/i)).toBeInTheDocument();
    expect(screen.getByText(/No unfilled FVGs/i)).toBeInTheDocument();
  }, 20000);

  it('covers remaining branches in TechnicalSmcCard, MacroCalendarBiasRow, SentimentYieldsRow, FedWatchCotRow, and WatchlistVixRow', () => {
    // TechnicalSmcCard loading state
    render(
      <TechnicalSmcCard
        selectedSymbol="XAUUSD"
        techLoading={true}
        indicators={null}
        structure={null}
      />,
    );
    expect(screen.getByText(/Fetching technical snapshot and market structure for XAUUSD/i)).toBeInTheDocument();

    // MacroCalendarBiasRow: primitive pricedInAssessment, full events, score variants (>=8, 5..7, <5), contrarianOpportunities
    render(
      <MacroCalendarBiasRow
        macroEvents={[
          { time: '13:30 UTC', currency: 'USD', event: 'Core CPI', impact: 'high', forecast: '3.1%', previous: '3.2%', actual: '3.0%', surprise: -0.1 },
          { time: '14:00 UTC', currency: 'EUR', event: 'PMI', impact: 'medium', forecast: '50.0', previous: '49.5', actual: null, surprise: null },
          { time: '15:00 UTC', currency: 'GBP', event: 'Housing', impact: 'low', forecast: '—', previous: '—', actual: null, surprise: null },
        ]}
        currencyBias={{ USD: 'bullish', EUR: 'bearish', JPY: 'neutral', CHF: 'unknown' }}
        pricedInAssessment={{ dominant_driver: 'Fed Hold', priced_in_score: 9, sell_the_news_risk: 'high' }}
        contrarianOpportunities={[
          { asset: 'EURUSD', rationale: 'Extreme retail crowding' },
          { opportunity: 'XAUUSD', description: 'Safe haven divergence' },
          { summary: 'Oil squeeze risk' },
          {},
          'Plain contrarian string',
        ]}
      />,
    );
    expect(screen.getByText('Core CPI')).toBeInTheDocument();
    expect(screen.getByText('Act: 3.0%')).toBeInTheDocument();
    expect(screen.getByText('9 / 10')).toBeInTheDocument();
    expect(screen.getByText('Plain contrarian string')).toBeInTheDocument();

    render(
      <MacroCalendarBiasRow
        macroEvents={[]}
        currencyBias={undefined}
        pricedInAssessment={null}
        contrarianOpportunities={null}
      />,
    );

    render(
      <MacroCalendarBiasRow
        macroEvents={[]}
        currencyBias={undefined}
        pricedInAssessment="Textual priced-in summary"
        contrarianOpportunities="not-an-array"
      />,
    );
    expect(screen.getByText('Textual priced-in summary')).toBeInTheDocument();
    expect(screen.getAllByText(/No high-impact macroeconomic releases scheduled/i).length).toBeGreaterThanOrEqual(2);

    render(
      <MacroCalendarBiasRow
        macroEvents={[]}
        currencyBias={{ USD: 'neutral' }}
        pricedInAssessment={{ priced_in_score: 6 }}
        contrarianOpportunities={null}
      />,
    );
    expect(screen.getByText('6 / 10')).toBeInTheDocument();

    render(
      <MacroCalendarBiasRow
        macroEvents={[]}
        currencyBias={{ EUR: 'bullish' }}
        pricedInAssessment={{ priced_in_score: 2 }}
        contrarianOpportunities={null}
      />,
    );
    expect(screen.getByText('2 / 10')).toBeInTheDocument();

    // SentimentYieldsRow: FearGreed tiers (35 warn, 60 neutral, 82 profit, clamped >100 / <0, +wow) and Normal curve
    render(
      <SentimentYieldsRow
        fearGreed={{ current_value: 35, classification: 'Fear', interpretation: 'Cautious', wow_change: 4 }}
        yields={{ spread_2s10s: 0.45, is_inverted: false, treasury_yields: [] }}
      />,
    );
    expect(screen.getByText('NORMAL CURVE')).toBeInTheDocument();
    expect(screen.getByText('2s10s +0.45%')).toBeInTheDocument();
    expect(screen.getByText('+4 WoW')).toBeInTheDocument();

    render(
      <SentimentYieldsRow
        fearGreed={{ current_value: 60, classification: '', interpretation: '', wow_change: null }}
        yields={{ spread_2s10s: 0, is_inverted: false, treasury_yields: [] }}
      />,
    );
    expect(screen.getByText('2s10s 0.00%')).toBeInTheDocument();

    render(
      <SentimentYieldsRow
        fearGreed={{ current_value: 85, classification: 'Extreme Greed', interpretation: 'Euphoria' }}
        yields={null}
      />,
    );
    expect(screen.getByText('EXTREME GREED')).toBeInTheDocument();

    // FedWatchCotRow: flat fwRaw, current_rate_ref >= 1.0, FED cb fallback, zero maxProb, BALANCED/pct fallbacks
    render(
      <FedWatchCotRow
        fedwatch={{
          fedwatch: [
            {
              meeting_date: '2026-12-18',
              probabilities: {
                current_rate_ref: 4.75,
                '500-525': 0,
              },
            },
          ],
          central_banks: [],
        } as never}
        sentimentComp={{
          crypto: { ratios: { BTCUSDT: { long_pct: 52, short_pct: 48 } } },
          forex_fxssi: { EURUSD: { long_pct: 50, short_pct: 50 } },
        } as never}
      />,
    );
    expect(screen.getByText('4.75%')).toBeInTheDocument();
    expect(screen.getAllByText('BALANCED')).toHaveLength(2);

    render(
      <FedWatchCotRow
        fedwatch={{
          fedwatch: [{ meeting_date: '2027-01-29', probabilities: {} }],
          central_banks: [{ bank: 'FED', current_rate: 4.25, prob_cut: 25 }],
        } as never}
        sentimentComp={{
          crypto: { ratios: { BTCUSDT: { long_percent: 20 } } },
          forex_myfxbook: { ratios: { EURUSD: { long_percent: 80 } } },
        } as never}
      />,
    );
    expect(screen.getByText('20.0% Long')).toBeInTheDocument();
    expect(screen.getByText('80.0% Long')).toBeInTheDocument();

    render(
      <FedWatchCotRow
        fedwatch={{
          fedwatch: [{ meeting_date: '2027-03-19', probabilities: {} }],
          central_banks: [{ bank: 'ECB', current_rate: 3.0 }],
        } as never}
        sentimentComp={{
          forex_fxssi: { EURUSD: { long_percent: 60, short_percent: 40 } },
        } as never}
      />,
    );
    expect(screen.getAllByText('UNVERIFIED').length).toBeGreaterThanOrEqual(2);

    // WatchlistVixRow: empty vixHistory & latest close null & low VIX (<20)
    render(
      <WatchlistVixRow
        watchlist={[]}
        selectedSymbol="EURUSD"
        onSelectSymbol={vi.fn()}
        vixHistory={[{ date: '2026-11-24', close: null as never }]}
      />,
    );
    render(
      <WatchlistVixRow
        watchlist={[]}
        selectedSymbol="EURUSD"
        onSelectSymbol={vi.fn()}
        vixHistory={[{ date: '2026-11-24', close: 13.4 }]}
      />,
    );
    expect(screen.getByText('13.40')).toBeInTheDocument();

    render(
      <WatchlistVixRow
        watchlist={[]}
        selectedSymbol="EURUSD"
        onSelectSymbol={vi.fn()}
        vixHistory={[{ date: '2026-11-24', close: 27.5 }]}
      />,
    );
    expect(screen.getByText('DEFENSIVE')).toBeInTheDocument();

    render(
      <WatchlistVixRow
        watchlist={[]}
        selectedSymbol="EURUSD"
        onSelectSymbol={vi.fn()}
        vixHistory={[{ date: '2026-11-24', close: 33.2 }]}
      />,
    );
    expect(screen.getByText('EXTREME')).toBeInTheDocument();
  });
});
