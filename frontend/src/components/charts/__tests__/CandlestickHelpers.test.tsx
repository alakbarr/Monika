import { act, render, renderHook, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { IChartApi, ISeriesApi } from 'lightweight-charts';
import { getChartPalette } from '../../../theme/tokens';
import { DEFAULT_CHART_WORKSPACE_CONFIG } from '../../../lib/chartWorkspaceHelpers';
import { computeVisibleVolumeProfile, formatPrice } from '../candlestick/chartUtils';
import { ChartHud } from '../candlestick/ChartHud';
import { ChartStatusBar } from '../candlestick/ChartStatusBar';
import { renderOverlaySeries } from '../candlestick/renderOverlaySeries';
import { renderPriceLinesAndMarkers } from '../candlestick/renderPriceLines';
import { renderOscillatorPanes } from '../candlestick/renderOscillatorPanes';
import { renderCustomIndicatorSeries } from '../candlestick/renderCustomIndicatorSeries';
import { useChartWorkspaceData } from '../candlestick/useChartWorkspaceData';
import { api } from '../../../lib/api';
import { useDashboardStore } from '../../../store/dashboardStore';

const { mockCreateSeriesMarkers } = vi.hoisted(() => ({
  mockCreateSeriesMarkers: vi.fn(),
}));

vi.mock('lightweight-charts', () => ({
  LineSeries: 'LineSeries',
  HistogramSeries: 'HistogramSeries',
  createSeriesMarkers: mockCreateSeriesMarkers,
}));

function makeMockChart() {
  const seriesRecords: Array<{ setData: ReturnType<typeof vi.fn>; createPriceLine: ReturnType<typeof vi.fn> }> = [];
  const addSeries = vi.fn(() => {
    const s = { setData: vi.fn(), createPriceLine: vi.fn(() => ({})) };
    seriesRecords.push(s);
    return s;
  });
  return {
    chart: { addSeries } as unknown as IChartApi,
    addSeries,
    seriesRecords,
  };
}

describe('Candlestick modular helpers coverage', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    mockCreateSeriesMarkers.mockReset();
    useDashboardStore.setState({ lastTickBySymbol: {} });
  });

  it('chartUtils formatPrice and computeVisibleVolumeProfile handle all branches', () => {
    expect(formatPrice(undefined, 'EURUSD')).toBe('—');
    expect(formatPrice(Number.NaN, 'EURUSD')).toBe('—');
    expect(formatPrice(150.1234, 'USDJPY')).toBe('150.123');
    expect(formatPrice(2650.456, 'XAUUSD')).toBe('2650.46');
    expect(formatPrice(91234.56, 'BTCUSD')).toBe('91234.6');
    expect(formatPrice(4250.123, 'US500')).toBe('4250.12');
    expect(formatPrice(1.08456, 'EURUSD')).toBe('1.08456');

    expect(computeVisibleVolumeProfile([])).toBeNull();
    expect(
      computeVisibleVolumeProfile(
        Array.from({ length: 5 }, (_, i) => ({ time: i, open: 1, high: 1, low: 1, close: 1, volume: 0 })),
      ),
    ).toBeNull();

    // Upward expansion & downward expansion with missing volumes
    const candlesLow = [
      { time: 1, open: 10, high: 10.5, low: 10, close: 10.0, volume: 0 },
      { time: 2, open: 10, high: 12.0, low: 10, close: 11.9, volume: 10 },
      { time: 3, open: 11, high: 15.0, low: 11, close: 14.9, volume: 50 },
      { time: 4, open: 12, high: 13.0, low: 11, close: 12.2, volume: 20 },
      { time: 5, open: 12, high: 14.0, low: 11, close: 13.5, volume: 15 },
    ];
    const vp1 = computeVisibleVolumeProfile(candlesLow);
    expect(vp1).not.toBeNull();
    expect(vp1!.vah).toBeGreaterThanOrEqual(vp1!.val);

    // Concentrated at top bucket so expansion goes downward
    const candlesHigh = [
      { time: 1, open: 10, high: 20, low: 10, close: 10.1, volume: 5 },
      { time: 2, open: 12, high: 20, low: 10, close: 12.0, volume: 5 },
      { time: 3, open: 15, high: 20, low: 10, close: 15.0, volume: 10 },
      { time: 4, open: 19, high: 20, low: 10, close: 19.9, volume: 100 },
      { time: 5, open: 19, high: 20, low: 10, close: 19.8, volume: 10 },
    ];
    const vp2 = computeVisibleVolumeProfile(candlesHigh);
    expect(vp2).not.toBeNull();

    // POC at bucket 0 with higher volume right above it -> expands upward via upIdx++
    const candlesBottomPoc = [
      { time: 1, open: 10, high: 20, low: 10, close: 10.0, volume: 40 },
      { time: 2, open: 10.5, high: 20, low: 10, close: 10.5, volume: 30 },
      { time: 3, open: 11, high: 20, low: 10, close: 11.0, volume: 25 },
      { time: 4, open: 15, high: 20, low: 10, close: 15.0, volume: 5 },
      { time: 5, open: 19, high: 20, low: 10, close: 19.9, volume: 5 },
    ];
    expect(computeVisibleVolumeProfile(candlesBottomPoc)).not.toBeNull();
  });

  it('ChartHud and ChartStatusBar cover null, empty, positive/negative drift, and indicator caps', () => {
    const palette = getChartPalette(true);
    const { rerender, container } = render(
      <ChartHud activeHud={null} symbol="EURUSD" timeframe="H4" palette={palette} isLight={true} />,
    );
    expect(container.firstChild).toBeNull();

    rerender(
      <ChartHud
        symbol="EURUSD"
        timeframe="H4"
        palette={palette}
        isLight={false}
        activeHud={{
          timeStr: '12:00',
          open: 1.08,
          high: 1.09,
          low: 1.07,
          close: 1.085,
          changePct: 0.46,
          volume: 1200,
          indicators: [
            { name: 'EMA9', value: 1.084, color: '#00aa00' },
            { name: 'REGIME', value: 'TREND' },
          ],
        }}
      />,
    );
    expect(screen.getByText('+0.46%')).toBeInTheDocument();
    expect(screen.getByText(/V:\s*1[.,]200/)).toBeInTheDocument();

    rerender(
      <ChartHud
        symbol="EURUSD"
        timeframe="H4"
        palette={palette}
        isLight={true}
        activeHud={{
          timeStr: '13:00',
          open: 1.09,
          high: 1.09,
          low: 1.08,
          close: 1.082,
          changePct: -0.73,
          indicators: [],
        }}
      />,
    );
    expect(screen.getByText('-0.73%')).toBeInTheDocument();

    const { rerender: rerenderStatus } = render(
      <ChartStatusBar
        symbol="EURUSD"
        structureData={{
          order_blocks: [{}],
          fair_value_gaps: [{}, {}],
          breaks: [{}],
          liquidity_pools: [{}, {}, {}],
          timesfm_cone: { drift: 0.012 },
        }}
        activePositions={[{ id: 1, symbol: 'eurusd', direction: 'buy', entry_price: 1.08 }]}
        latestAiProposal={{ symbol: 'eurusd', decision: 'buy', confidence: 0.88, entry_price: 1.08 }}
      />,
    );
    expect(screen.getByText(/TIMESFM ▲ BULL/)).toBeInTheDocument();
    expect(screen.getByText('1 POS ACTIVE')).toBeInTheDocument();
    expect(screen.getByText('AI BUY (88%)')).toBeInTheDocument();

    rerenderStatus(
      <ChartStatusBar
        symbol="EURUSD"
        structureData={{ structure_breaks: [{}], timesfm_cone: { drift: -0.02 } }}
        activePositions={[{ id: 2, symbol: 'USDJPY', direction: 'sell', entry_price: 150 }]}
        latestAiProposal={{ symbol: 'EURUSD', decision: 'sell', entry_price: 1.08 }}
      />,
    );
    expect(screen.getByText(/TIMESFM ▼ BEAR/)).toBeInTheDocument();
    expect(screen.getByText('AI SELL')).toBeInTheDocument();
  });

  it('renderOverlaySeries renders every moving average, band, channel, vwap, supertrend, and ichimoku', () => {
    const { chart, addSeries } = makeMockChart();
    const palette = getChartPalette(false);
    const config = structuredClone(DEFAULT_CHART_WORKSPACE_CONFIG);
    config.overlays.ema = { enabled: true, periods: [9, 20, 21, 50, 100, 200] };
    config.overlays.sma = { enabled: true, periods: [20, 50, 200] };
    config.overlays.wma = { enabled: true, periods: [20] };
    config.overlays.bollinger = { enabled: true, period: 20, std_dev: 2 };
    config.overlays.keltner = { enabled: true, window: 20, multiplier: 1.5 };
    config.overlays.donchian = { enabled: true, window: 20 };
    config.overlays.vwap = { enabled: true };
    config.overlays.supertrend = { enabled: true, period: 10, multiplier: 3 };
    config.overlays.ichimoku = { enabled: true };

    const pts = [{ time: 1000, value: 1.08 }, { time: 2000, value: 1.09 }];
    const serverSeries = {
      ema_9: pts, ema_20: pts, ema_21: pts, ema_50: pts, ema_100: pts, ema_200: pts,
      sma_20: pts, sma_50: pts, sma_200: pts,
      wma_20: pts,
      bb_upper: pts, bb_mid: pts, bb_lower: pts,
      kc_upper: pts, kc_mid: pts, kc_lower: pts,
      dc_upper: pts, dc_mid: pts, dc_lower: pts,
      vwap: pts,
      supertrend: [
        { time: 1000, value: 1.07, direction: 1 },
        { time: 2000, value: 1.09, direction: -1 },
      ],
      ichimoku_tenkan: pts, ichimoku_kijun: pts, ichimoku_senkou_a: pts, ichimoku_senkou_b: pts,
    };

    renderOverlaySeries(chart, config.overlays, serverSeries, palette);
    expect(addSeries).toHaveBeenCalledTimes(26);

    // Bull-only / bear-only supertrend direction undefined branch
    const { chart: chart2, addSeries: addSeries2 } = makeMockChart();
    renderOverlaySeries(
      chart2,
      config.overlays,
      { supertrend: [{ time: 1000, value: 1.07 }] },
      palette,
    );
    expect(addSeries2).toHaveBeenCalledTimes(1);
  });

  it('renderPriceLinesAndMarkers handles pivots, SMC zones, breaks, VP fallback, TimesFM, positions, and AI proposals', () => {
    const palette = getChartPalette(true);
    const createdLines: unknown[] = [];
    const candleSeries = {
      createPriceLine: vi.fn((opts) => {
        createdLines.push(opts);
        return opts;
      }),
    } as unknown as ISeriesApi<'Candlestick'>;

    const config = structuredClone(DEFAULT_CHART_WORKSPACE_CONFIG);
    config.overlays.pivot_points = { enabled: true, method: 'classic' };
    config.overlays.smc_order_blocks = true;
    config.overlays.smc_fvg = true;
    config.overlays.smc_liquidity = true;
    config.overlays.smc_bos = true;
    config.overlays.volume_profile = true;
    config.overlays.timesfm_cone = true;
    config.overlays.show_positions = true;
    config.overlays.show_ai_proposals = true;

    const candles = Array.from({ length: 6 }, (_, i) => ({
      time: 1000 + i * 60,
      open: 1.08 + i * 0.001,
      high: 1.09 + i * 0.001,
      low: 1.07 + i * 0.001,
      close: 1.085 + i * 0.001,
      volume: 100 + i * 10,
    }));

    const lines = renderPriceLinesAndMarkers({
      candleSeries,
      candles,
      overlays: config.overlays,
      serverPivots: { pivot: 1.085, r1: 1.09, s1: 1.08, r2: 1.095, s2: 1.075 },
      structureData: {
        order_blocks: [
          { direction: 'bullish', price_high: 1.082, price_low: 1.08 },
          { type: 'bearish', top: 1.092, bottom: 1.09 },
        ],
        fair_value_gaps: [
          { direction: 'bullish', gap_high: 1.083, gap_low: 1.081 },
          { type: 'bearish', top_price: 1.089, bottom_price: 1.087 },
          { top: 1.095, bottom: 1.093 },
        ],
        liquidity_pools: [{ price: 1.096, type: 'EQH' }, { price: 1.074 }],
        structure_breaks: [
          { time: 1060, direction: 'bullish', type: 'CHoCH' },
          { time: 1120, direction: 'bearish' },
          { time: 1180 },
        ],
        timesfm_cone: {
          drift: 0.005,
          quantiles: { q10: [1.08], q50: [1.088], q90: [1.095] },
        },
      } as never,
      activePositions: [
        { ticket: 101, symbol: 'EURUSD', direction: 'buy', entry_price: 1.082, sl: 1.078, tp: 1.092 },
        { id: 102, symbol: 'EURUSD', direction: 'sell', entry_price: 1.089 },
      ],
      latestAiProposal: { symbol: 'eurusd', decision: 'buy', entry_price: 1.084, sl: 1.08, tp: 1.094, confidence: 0.9 },
      symbol: 'EURUSD',
      palette,
    });
    expect(lines.length).toBeGreaterThan(20);
    expect(mockCreateSeriesMarkers).toHaveBeenCalledTimes(1);

    // Fallback branches: breaks alias, explicit volume_profile, empty quantiles, markers exception, AI proposal without confidence
    mockCreateSeriesMarkers.mockImplementationOnce(() => {
      throw new Error('out of range');
    });
    renderPriceLinesAndMarkers({
      candleSeries,
      candles,
      overlays: config.overlays,
      serverPivots: { pivot: 1.08 },
      structureData: {
        breaks: [{ time: 1060, direction: 'bullish' }],
        volume_profile: { poc: 1.085, vah: 1.09, val: 1.08 },
        timesfm_cone: {},
      } as never,
      activePositions: [
        { id: 1, symbol: 'EURUSD', direction: 'buy', entry_price: 1.08 },
        { id: 3, symbol: 'EURUSD', direction: 'buy', entry_price: 1.08, sl: 1.07, tp: 1.09 },
      ],
      latestAiProposal: { symbol: 'EURUSD', decision: 'sell', entry_price: 1.09 },
      symbol: 'EURUSD',
      palette,
    });
  });

  it('renderOscillatorPanes renders all 7 oscillator pane types and modes', () => {
    const palette = getChartPalette(false);
    const config = structuredClone(DEFAULT_CHART_WORKSPACE_CONFIG);
    const { chart, addSeries } = makeMockChart();
    const pts = [{ time: 1000, value: 50, bullish: true }, { time: 2000, value: -10, bullish: false }];

    renderOscillatorPanes(
      chart,
      ['volume', 'rsi', 'macd', 'stochastic', 'adx', 'atr', 'cvd'],
      config,
      {
        volume: [{ time: 1000, value: 100, bullish: false }, { time: 2000, value: 200, color: '#ff0' }, { time: 3000, value: 50 }],
        volume_ma: pts,
        rsi: pts,
        macd_hist: pts,
        macd_line: pts,
        macd_signal: pts,
        stoch_k: pts,
        stoch_d: pts,
        adx: pts,
        plus_di: pts,
        minus_di: pts,
        atr: pts,
        cvd: pts,
      },
      palette,
    );
    expect(addSeries).toHaveBeenCalledTimes(13);

    // CVD modes: yz_vol & ac1 + empty series fallback
    const { chart: c2 } = makeMockChart();
    config.oscillators.rsi.overbought = 0;
    config.oscillators.rsi.oversold = 0;
    config.oscillators.cvd_volatility.mode = 'yz_vol';
    renderOscillatorPanes(c2, ['rsi', 'cvd'], config, { yz_vol: pts }, palette);

    config.oscillators.cvd_volatility.mode = 'ac1';
    renderOscillatorPanes(c2, ['cvd'], config, { ac1: pts }, palette);

    config.oscillators.cvd_volatility.mode = '' as never;
    renderOscillatorPanes(c2, ['volume', 'macd', 'stochastic', 'adx', 'atr', 'cvd'], config, {}, palette);
  });

  it('useChartWorkspaceData covers workspace success, candle fallback, error handling, unmount safety, and live ticks', async () => {
    const candlesRef = { current: [] as Array<{ time: number; open: number; high: number; low: number; close: number; volume?: number }> };
    const updateMock = vi.fn();
    const candleSeriesRef = { current: { update: updateMock } as unknown as ISeriesApi<'Candlestick'> };

    const wsSpy = vi.spyOn(api, 'marketChartWorkspace').mockResolvedValueOnce({
      candles: [
        { time: 2000, open: 1.09, high: 1.1, low: 1.08, close: 1.095 },
        { time: 1000, open: 1.08, high: 1.09, low: 1.07, close: 1.085, volume: 120 },
      ],
      indicators: { ema_20: [{ time: 1000, value: 1.08 }] },
      indicator_summary: {
        _overall: { signal: 'bullish' },
        rsi: { name: 'RSI', latest: 58.2, signal: 'bullish' },
        macd: { latest: { main: 0.001, sig: null }, signal: 'bearish' },
        adx: { latest: null, signal: 'neutral' },
        note: { latest: 'HOLD', signal: 'other' },
      },
      is_synthetic: true,
      spread: 1.4,
      active_positions: [{ id: 1 }],
      latest_ai_proposal: { decision: 'buy' },
    } as never);

    const { result, unmount } = renderHook(() =>
      useChartWorkspaceData('EURUSD', 'H4', candlesRef, candleSeriesRef),
    );

    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.candles[0].time).toBe(1000);
    expect(result.current.source).toBe('synthetic_preview');
    expect(result.current.serverIndicatorSummary).toHaveLength(4);
    expect(result.current.spreadPips).toBe(1.4);

    // Trigger live ticks: bid, price fallback, invalid 0 tick
    act(() => {
      useDashboardStore.setState({
        lastTickBySymbol: {
          EURUSD: { bid: 1.098, spread: 1.1, timestamp: new Date(2100 * 1000).toISOString() } as never,
        },
      });
    });
    expect(updateMock).toHaveBeenCalledTimes(1);
    expect(result.current.lastPrice).toBe(1.098);

    act(() => {
      useDashboardStore.setState({
        lastTickBySymbol: {
          EURUSD: { price: 1.099, timestamp: new Date(2160 * 1000).toISOString() } as never,
        },
      });
    });
    expect(updateMock).toHaveBeenCalledTimes(2);

    act(() => {
      useDashboardStore.setState({
        lastTickBySymbol: {
          EURUSD: { price: 0, timestamp: new Date(2200 * 1000).toISOString() } as never,
        },
      });
    });
    expect(updateMock).toHaveBeenCalledTimes(2);

    act(() => {
      useDashboardStore.setState({
        lastTickBySymbol: {
          EURUSD: { timestamp: new Date(2220 * 1000).toISOString() } as never,
        },
      });
    });
    expect(updateMock).toHaveBeenCalledTimes(2);

    // Fallback to marketCandles + marketStructure (is_synthetic: true and explicit source)
    wsSpy.mockRejectedValueOnce(new Error('workspace down'));
    const candlesSpy = vi.spyOn(api, 'marketCandles').mockResolvedValueOnce({
      candles: [{ time: 3000, open: 1.1, high: 1.11, low: 1.09, close: 1.105 }],
      spread: 0.9,
      is_synthetic: false,
    } as never);
    vi.spyOn(api, 'marketStructure').mockResolvedValue({ breaks: [] } as never);

    await act(async () => {
      await result.current.loadData();
    });
    expect(result.current.source).toBe('database');

    wsSpy.mockResolvedValueOnce({ candles: [] } as never);
    candlesSpy.mockResolvedValueOnce({
      candles: [{ time: 3060, open: 1.1, high: 1.11, low: 1.09, close: 1.105 }],
      is_synthetic: true,
    } as never);
    await act(async () => {
      await result.current.loadData();
    });
    expect(result.current.source).toBe('synthetic_preview');

    wsSpy.mockResolvedValueOnce({ candles: [] } as never);
    candlesSpy.mockResolvedValueOnce({
      candles: [{ time: 3120, open: 1.1, high: 1.11, low: 1.09, close: 1.105 }],
      source: 'polygon',
    } as never);
    await act(async () => {
      await result.current.loadData();
    });
    expect(result.current.source).toBe('polygon');

    // Empty candles branch sets fetchError
    wsSpy.mockResolvedValueOnce({ candles: [] } as never);
    candlesSpy.mockResolvedValueOnce({ candles: [] } as never);
    await act(async () => {
      await result.current.loadData();
    });
    expect(result.current.fetchError).toContain('Market feed unavailable');

    // Full catch branch
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    wsSpy.mockRejectedValueOnce(new Error('ws down'));
    candlesSpy.mockRejectedValueOnce(new Error('candles down'));
    await act(async () => {
      await result.current.loadData();
    });
    expect(result.current.fetchError).toContain('Unable to load market workspace');
    expect(errSpy).toHaveBeenCalled();

    // Summary array, ai_proposals array, & mt5 source branch
    wsSpy.mockResolvedValueOnce({
      candles: [{ time: 4000, open: 1.1, high: 1.12, low: 1.09, close: 1.11, volume: 10 }],
      summary: [{ id: 'ema', name: 'EMA', value: 1.1 }],
      ai_proposals: [{ decision: 'sell' }],
      source: 'mt5',
    } as never);
    await act(async () => {
      await result.current.loadData();
    });
    expect(result.current.source).toBe('mt5');
    expect(result.current.latestAiProposal?.decision).toBe('sell');

    // Unmount mid-flight during resolve & reject skips state updates; calling loadData after unmount returns immediately
    let resolveLate!: (v: unknown) => void;
    wsSpy.mockRejectedValueOnce(new Error('skip ws'));
    candlesSpy.mockReturnValueOnce(new Promise((res) => { resolveLate = res; }) as never);
    const pendingLoad = result.current.loadData();

    // Reject path after unmount (separate mounted hook instance)
    const { result: resultReject, unmount: unmountReject } = renderHook(() =>
      useChartWorkspaceData('EURUSD', 'H4', candlesRef, candleSeriesRef),
    );
    let rejectLate!: (e: Error) => void;
    wsSpy.mockRejectedValueOnce(new Error('skip ws'));
    candlesSpy.mockReturnValueOnce(new Promise((_, rej) => { rejectLate = rej; }) as never);
    const pendingReject = resultReject.current.loadData();
    unmountReject();
    rejectLate(new Error('late boom'));
    await pendingReject;

    unmount();
    resolveLate({ candles: [] });
    await pendingLoad;
    await result.current.loadData();
  });

  it('renderCustomIndicatorSeries handles empty, disabled, overlay bands, oscillator, and probability_band panes', () => {
    const palette = getChartPalette(false);
    const { chart, addSeries, seriesRecords } = makeMockChart();

    expect(renderCustomIndicatorSeries(chart, undefined, {}, palette, 1)).toBe(0);
    expect(renderCustomIndicatorSeries(chart, [], {}, palette, 1)).toBe(0);

    const added = renderCustomIndicatorSeries(
      chart,
      [
        { id: 'skip1', slug: 'skip1', render_mode: 'oscillator', enabled: false },
        { id: 'skip2', slug: '', render_mode: 'oscillator', enabled: true },
        { id: 'ov1', slug: 'ov_ema', render_mode: 'overlay', enabled: true },
        { id: 'osc1', slug: 'osc_empty', render_mode: 'oscillator', enabled: true },
        { id: 'prob1', slug: 'prob_regime', render_mode: 'probability_band', enabled: true },
      ],
      {
        custom_ov_ema: [{ time: 100, value: 1.08 }],
        custom_ov_ema__upper: [{ time: 100, value: 1.09 }],
        custom_ov_ema__lower: [{ time: 100, value: 1.07 }],
        custom_prob_regime: [{ time: 100, value: 0.72 }],
      },
      palette,
      2,
    );

    expect(added).toBe(2);
    expect(addSeries).toHaveBeenCalledTimes(5); // ov main+upper+lower + osc main + prob main
    const probSeries = seriesRecords[seriesRecords.length - 1];
    expect(probSeries.createPriceLine).toHaveBeenCalledTimes(3);
  });
});
