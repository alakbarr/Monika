import { describe, expect, it, vi, afterEach } from 'vitest';
import {
  CHART_PRESETS,
  DEFAULT_CHART_WORKSPACE_CONFIG,
  TIMEFRAME_SECONDS,
  countActiveIndicators,
  countCustomIndicators,
  mergeRealtimeTickIntoCandles,
  normalizeChartWorkspaceConfig,
  resolveChartPanes,
  type ClientCandle,
} from '../chartWorkspaceHelpers';
import type { ChartWorkspaceConfig } from '../../types/ui';

describe('chartWorkspaceHelpers', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('normalizes missing, partial, and zero-fallback workspace configs cleanly', () => {
    const fromNull = normalizeChartWorkspaceConfig(null);
    expect(fromNull).toEqual(DEFAULT_CHART_WORKSPACE_CONFIG);
    expect(fromNull).not.toBe(DEFAULT_CHART_WORKSPACE_CONFIG);

    const fromEmpty = normalizeChartWorkspaceConfig({});
    expect(fromEmpty.preset_id).toBe(DEFAULT_CHART_WORKSPACE_CONFIG.preset_id);
    expect(fromEmpty.timeframe).toBe(DEFAULT_CHART_WORKSPACE_CONFIG.timeframe);
    expect(fromEmpty.vision_sync_enabled).toBe(DEFAULT_CHART_WORKSPACE_CONFIG.vision_sync_enabled);
    expect(fromEmpty.scope).toBe('global');

    const withZerosAndOverrides = normalizeChartWorkspaceConfig({
      preset_id: 'custom',
      timeframe: 'M15',
      vision_sync_enabled: false,
      scope: 'symbol',
      symbol: 'XAUUSD',
      overlays: {
        ema: { enabled: false, periods: [9, 21] },
        sma: { enabled: true, periods: [50] },
        wma: { enabled: true, periods: [14] },
        bollinger: { enabled: true, period: 0, std_dev: 0 },
        keltner: { enabled: true, window: 0, window_atr: 0, multiplier: 0 },
        donchian: { enabled: true, window: 0 },
        vwap: { enabled: true, window: 12 },
        supertrend: { enabled: true, period: 0, multiplier: 0 },
        ichimoku: { enabled: true, tenkan: 0, kijun: 0, senkou_b: 0 },
        pivot_points: { enabled: true, method: 'woodie' },
        smc_order_blocks: false,
        smc_fvg: false,
        smc_bos: false,
        smc_liquidity: false,
        volume_profile: false,
        timesfm_cone: false,
        show_positions: false,
        show_ai_proposals: false,
      },
      oscillators: {
        volume: { enabled: false, ma_period: 0 },
        rsi: { enabled: false, period: 0, overbought: 0, oversold: 0 },
        macd: { enabled: true, fast: 0, slow: 0, signal: 0 },
        stochastic: { enabled: true, k_period: 0, d_period: 0 },
        adx: { enabled: true, period: 0 },
        atr: { enabled: true, period: 0 },
        cvd_volatility: { enabled: true, mode: 'yang_zhang', window: 0 },
      },
    });

    expect(withZerosAndOverrides.vision_sync_enabled).toBe(false);
    expect(withZerosAndOverrides.scope).toBe('symbol');
    expect(withZerosAndOverrides.symbol).toBe('XAUUSD');
    expect(withZerosAndOverrides.overlays.ema.periods).toEqual([9, 21]);
    expect(withZerosAndOverrides.overlays.sma.periods).toEqual([50]);
    expect(withZerosAndOverrides.overlays.wma.periods).toEqual([14]);
    expect(withZerosAndOverrides.overlays.bollinger.period).toBe(20);
    expect(withZerosAndOverrides.overlays.bollinger.std_dev).toBe(2);
    expect(withZerosAndOverrides.overlays.keltner).toEqual({
      enabled: true,
      window: 20,
      window_atr: 10,
      multiplier: 2,
    });
    expect(withZerosAndOverrides.overlays.donchian.window).toBe(20);
    expect(withZerosAndOverrides.overlays.vwap.window).toBe(12);
    expect(withZerosAndOverrides.overlays.supertrend).toEqual({
      enabled: true,
      period: 10,
      multiplier: 3,
    });
    expect(withZerosAndOverrides.overlays.ichimoku).toEqual({
      enabled: true,
      tenkan: 9,
      kijun: 26,
      senkou_b: 52,
    });
    expect(withZerosAndOverrides.overlays.pivot_points.method).toBe('woodie');
    expect(withZerosAndOverrides.oscillators.volume.ma_period).toBe(20);
    expect(withZerosAndOverrides.oscillators.rsi).toEqual({
      enabled: false,
      period: 14,
      overbought: 70,
      oversold: 30,
    });
    expect(withZerosAndOverrides.oscillators.macd).toEqual({
      enabled: true,
      fast: 12,
      slow: 26,
      signal: 9,
    });
    expect(withZerosAndOverrides.oscillators.stochastic).toEqual({
      enabled: true,
      k_period: 14,
      d_period: 3,
    });
    expect(withZerosAndOverrides.oscillators.adx.period).toBe(14);
    expect(withZerosAndOverrides.oscillators.atr.period).toBe(14);
    expect(withZerosAndOverrides.oscillators.cvd_volatility).toEqual({
      enabled: true,
      mode: 'yang_zhang',
      window: 20,
    });
  });

  it('counts active overlays, smc features, and oscillators accurately', () => {
    const allEnabled: ChartWorkspaceConfig = {
      ...CHART_PRESETS.smc_institutional,
      overlays: {
        ema: { enabled: true, periods: [9, 21] },
        sma: { enabled: true, periods: [50] },
        wma: { enabled: true, periods: [20, 100] },
        bollinger: { enabled: true, period: 20, std_dev: 2 },
        keltner: { enabled: true, window: 20, window_atr: 10, multiplier: 2 },
        donchian: { enabled: true, window: 20 },
        vwap: { enabled: true, window: null },
        supertrend: { enabled: true, period: 10, multiplier: 3 },
        ichimoku: { enabled: true, tenkan: 9, kijun: 26, senkou_b: 52 },
        pivot_points: { enabled: true, method: 'classic' },
        smc_order_blocks: true,
        smc_fvg: true,
        smc_bos: true,
        smc_liquidity: true,
        volume_profile: true,
        timesfm_cone: true,
        show_positions: true,
        show_ai_proposals: true,
      },
      oscillators: {
        volume: { enabled: true, ma_period: 20 },
        rsi: { enabled: true, period: 14, overbought: 70, oversold: 30 },
        macd: { enabled: true, fast: 12, slow: 26, signal: 9 },
        stochastic: { enabled: true, k_period: 14, d_period: 3 },
        adx: { enabled: true, period: 14 },
        atr: { enabled: true, period: 14 },
        cvd_volatility: { enabled: true, mode: 'cvd', window: 20 },
      },
    };
    expect(countActiveIndicators(allEnabled)).toEqual({
      overlaysCount: 15,
      oscillatorsCount: 7,
      smcCount: 5,
      total: 27,
    });

    const allDisabled: ChartWorkspaceConfig = {
      ...allEnabled,
      overlays: {
        ...allEnabled.overlays,
        ema: { enabled: false, periods: [20] },
        sma: { enabled: false, periods: [20] },
        wma: { enabled: false, periods: [20] },
        bollinger: { enabled: false, period: 20, std_dev: 2 },
        keltner: { enabled: false, window: 20, window_atr: 10, multiplier: 2 },
        donchian: { enabled: false, window: 20 },
        vwap: { enabled: false, window: null },
        supertrend: { enabled: false, period: 10, multiplier: 3 },
        ichimoku: { enabled: false, tenkan: 9, kijun: 26, senkou_b: 52 },
        pivot_points: { enabled: false, method: 'classic' },
        smc_order_blocks: false,
        smc_fvg: false,
        smc_bos: false,
        smc_liquidity: false,
        volume_profile: false,
        timesfm_cone: false,
        show_positions: false,
        show_ai_proposals: false,
      },
      oscillators: {
        volume: { enabled: false, ma_period: 20 },
        rsi: { enabled: false, period: 14, overbought: 70, oversold: 30 },
        macd: { enabled: false, fast: 12, slow: 26, signal: 9 },
        stochastic: { enabled: false, k_period: 14, d_period: 3 },
        adx: { enabled: false, period: 14 },
        atr: { enabled: false, period: 14 },
        cvd_volatility: { enabled: false, mode: 'cvd', window: 20 },
      },
    };
    expect(countActiveIndicators(allDisabled)).toEqual({
      overlaysCount: 0,
      oscillatorsCount: 0,
      smcCount: 0,
      total: 0,
    });

    // Edge case: enabled moving averages with missing/empty periods arrays
    const emptyMaPeriods = {
      ...allDisabled,
      overlays: {
        ...allDisabled.overlays,
        ema: { enabled: true, periods: undefined as unknown as number[] },
        sma: { enabled: true, periods: undefined as unknown as number[] },
        wma: { enabled: true, periods: undefined as unknown as number[] },
      },
    };
    expect(countActiveIndicators(emptyMaPeriods).overlaysCount).toBe(0);
  });

  it('merges realtime ticks into candles across invalid ticks, empty arrays, updates, new bars, and timestamps', () => {
    const base: ClientCandle[] = [
      { time: 1700006400, open: 2000, high: 2005, low: 1998, close: 2002 },
    ];

    // Invalid tickPrice returns reference unchanged
    expect(mergeRealtimeTickIntoCandles(base, 0)).toBe(base);
    expect(mergeRealtimeTickIntoCandles(base, -1)).toBe(base);
    expect(mergeRealtimeTickIntoCandles(base, Number.NaN)).toBe(base);
    expect(mergeRealtimeTickIntoCandles(base, '1.1' as unknown as number)).toBe(base);

    // Empty candle list initializes new bar (and handles ms timestamps > 1e11)
    const fromEmpty = mergeRealtimeTickIntoCandles([], 2010, 1700006500000, 'UNKNOWN_TF');
    expect(fromEmpty).toEqual([
      { time: 1700006400, open: 2010, high: 2010, low: 2010, close: 2010, volume: 1 },
    ]);

    // Same bar updates high/low/close and increments undefined volume
    const updatedSame = mergeRealtimeTickIntoCandles(base, 2008, 1700006500, 'H4');
    expect(updatedSame).toEqual([
      { time: 1700006400, open: 2000, high: 2008, low: 1998, close: 2008, volume: 1 },
    ]);

    // Existing volume and ISO timestamp string
    const updatedIso = mergeRealtimeTickIntoCandles(
      [{ time: '1700006400' as unknown as number, open: 2000, high: 2008, low: 1998, close: 2005, volume: 3 }],
      1990,
      '2023-11-15T00:05:00Z',
      'H4',
    );
    expect(updatedIso[0]).toMatchObject({ high: 2008, low: 1990, close: 1990, volume: 4 });

    // Newer bar appends new candle
    const appended = mergeRealtimeTickIntoCandles(updatedIso, 2012, 1700020800, 'H4');
    expect(appended).toHaveLength(2);
    expect(appended[1]).toEqual({
      time: 1700020800,
      open: 2012,
      high: 2012,
      low: 2012,
      close: 2012,
      volume: 1,
    });

    // Stale bar earlier than lastTime returns original array
    expect(mergeRealtimeTickIntoCandles(appended, 1999, 1700006400, 'H4')).toBe(appended);

    // Invalid ISO string and missing timestamp fall back to Date.now()
    vi.spyOn(Date, 'now').mockReturnValue(1700035200000);
    const badIsoAppended = mergeRealtimeTickIntoCandles(appended, 2020, 'not-a-date', 'H4');
    expect(badIsoAppended[badIsoAppended.length - 1].time).toBe(1700035200);

    const noTsAppended = mergeRealtimeTickIntoCandles(appended, 2025, undefined, 'M15');
    expect(noTsAppended[noTsAppended.length - 1].time).toBe(1700035200);
    expect(TIMEFRAME_SECONDS.MN1).toBe(2592000);
  });

  it('normalizes optional pane_count/pane_oscillators and resolves 1/2/3 panes deterministically', () => {
    const normalized = normalizeChartWorkspaceConfig({
      pane_count: 5 as unknown as 1,
      pane_oscillators: ['rsi', '', 'macd', 'atr'],
    });
    expect(normalized.pane_count).toBe(3);
    expect(normalized.pane_oscillators).toEqual(['rsi', 'macd']);

    const noneEnabled: ChartWorkspaceConfig = structuredClone(DEFAULT_CHART_WORKSPACE_CONFIG);
    noneEnabled.oscillators.volume.enabled = false;
    noneEnabled.oscillators.rsi.enabled = false;
    expect(resolveChartPanes(noneEnabled)).toEqual({ paneCount: 1, activeOscillators: [] });

    const oneEnabled: ChartWorkspaceConfig = structuredClone(noneEnabled);
    oneEnabled.oscillators.atr.enabled = true;
    expect(resolveChartPanes(oneEnabled)).toEqual({ paneCount: 2, activeOscillators: ['atr'] });

    const explicitOne: ChartWorkspaceConfig = { ...noneEnabled, pane_count: 1, pane_oscillators: ['rsi'] };
    expect(resolveChartPanes(explicitOne)).toEqual({ paneCount: 1, activeOscillators: [] });

    const explicitTwoFallback: ChartWorkspaceConfig = { ...oneEnabled, pane_count: 2 };
    expect(resolveChartPanes(explicitTwoFallback)).toEqual({ paneCount: 2, activeOscillators: ['atr'] });

    const explicitTwoZeroEnabled: ChartWorkspaceConfig = { ...noneEnabled, pane_count: 2 };
    expect(resolveChartPanes(explicitTwoZeroEnabled)).toEqual({ paneCount: 2, activeOscillators: ['volume'] });

    const implicitWithPaneOscOnly: ChartWorkspaceConfig = { ...noneEnabled, pane_oscillators: ['cvd'] };
    expect(resolveChartPanes(implicitWithPaneOscOnly)).toEqual({ paneCount: 1, activeOscillators: [] });

    const implicitOneWithPaneOscOnly: ChartWorkspaceConfig = { ...oneEnabled, pane_oscillators: ['cvd'] };
    expect(resolveChartPanes(implicitOneWithPaneOscOnly)).toEqual({ paneCount: 2, activeOscillators: ['cvd'] });

    const explicitThreeWithCustom: ChartWorkspaceConfig = {
      ...oneEnabled,
      pane_count: 3,
      pane_oscillators: ['macd', 'stochastic'],
    };
    expect(resolveChartPanes(explicitThreeWithCustom)).toEqual({
      paneCount: 3,
      activeOscillators: ['macd', 'stochastic'],
    });

    const twoEnabledWithOscOnly: ChartWorkspaceConfig = structuredClone(oneEnabled);
    twoEnabledWithOscOnly.oscillators.rsi.enabled = true;
    twoEnabledWithOscOnly.pane_oscillators = ['macd'];
    expect(resolveChartPanes(twoEnabledWithOscOnly)).toEqual({
      paneCount: 3,
      activeOscillators: ['macd', 'rsi'],
    });
  });

  it('normalizes and counts custom_indicators entries fail-closed', () => {
    const norm = normalizeChartWorkspaceConfig({
      custom_indicators: [
        null as unknown as NonNullable<ChartWorkspaceConfig['custom_indicators']>[number],
        { id: '', slug: '', render_mode: 'oscillator', enabled: true },
        { id: 'i1', slug: '', render_mode: 'overlay', enabled: true },
        { id: 'i1', slug: 'i1', render_mode: 'oscillator', enabled: false },
        { id: '', slug: 'PROB_MOD', name: '  Prob Band ', render_mode: 'probability_band', enabled: undefined as unknown as boolean },
        { id: 123 as unknown as string, slug: undefined as unknown as string, render_mode: 'oscillator', enabled: false },
        { id: 'i3', slug: 'other', render_mode: 'unknown' as 'oscillator', enabled: false },
      ],
    });
    expect(norm.custom_indicators).toEqual([
      { id: 'i1', slug: 'i1', name: 'i1', render_mode: 'overlay', enabled: true },
      { id: 'prob_mod', slug: 'prob_mod', name: 'Prob Band', render_mode: 'probability_band', enabled: true },
      { id: 'i3', slug: 'other', name: 'other', render_mode: 'oscillator', enabled: false },
    ]);
    const counts = countActiveIndicators(norm);
    expect(countCustomIndicators(norm)).toBe(2);
    expect(counts.total).toBeGreaterThanOrEqual(2);
  });
});
