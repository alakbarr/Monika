import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { CandlestickChart } from '../CandlestickChart';
import { useDashboardStore } from '../../../store/dashboardStore';
import { DEFAULT_CHART_WORKSPACE_CONFIG } from '../../../lib/chartWorkspaceHelpers';
import { api } from '../../../lib/api';

const {
  mockCreateChart,
  mockCandleSeries,
  chartState,
} = vi.hoisted(() => {
  const state: {
    crosshairCb: ((param: unknown) => void) | null;
    resizeCb: (() => void) | null;
    throwRemove: boolean;
    throwRemovePriceLine: boolean;
    throwVisibleRange: boolean;
    prevRange: { from: number; to: number } | null;
  } = {
    crosshairCb: null,
    resizeCb: null,
    throwRemove: false,
    throwRemovePriceLine: false,
    throwVisibleRange: false,
    prevRange: null,
  };

  const candleSeries = {
    setData: vi.fn(),
    update: vi.fn(),
    createPriceLine: vi.fn(() => ({})),
    removePriceLine: vi.fn(() => {
      if (state.throwRemovePriceLine) throw new Error('remove line failed');
    }),
  };

  const addSeries = vi.fn(() => candleSeries);
  const createChart = vi.fn(() => ({
    addSeries,
    panes: () => [{ setStretchFactor: vi.fn() }, { setStretchFactor: vi.fn() }],
    timeScale: () => ({
      getVisibleLogicalRange: () => state.prevRange,
      setVisibleLogicalRange: vi.fn(() => {
        if (state.throwVisibleRange) throw new Error('invalid range');
      }),
      fitContent: vi.fn(),
    }),
    subscribeCrosshairMove: vi.fn((cb: (p: unknown) => void) => {
      state.crosshairCb = cb;
    }),
    unsubscribeCrosshairMove: vi.fn(),
    applyOptions: vi.fn(),
    remove: vi.fn(() => {
      if (state.throwRemove) throw new Error('remove chart failed');
    }),
  }));

  return { mockCreateChart: createChart, mockCandleSeries: candleSeries, chartState: state };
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

describe('CandlestickChart workstation integration coverage', () => {
  const OrigResizeObserver = globalThis.ResizeObserver;

  beforeEach(() => {
    vi.restoreAllMocks();
    chartState.crosshairCb = null;
    chartState.resizeCb = null;
    chartState.throwRemove = false;
    chartState.throwRemovePriceLine = false;
    chartState.throwVisibleRange = false;
    chartState.prevRange = null;

    globalThis.ResizeObserver = class {
      observe = vi.fn();
      unobserve = vi.fn();
      disconnect = vi.fn();
      constructor(cb: () => void) {
        chartState.resizeCb = cb;
      }
    } as unknown as typeof ResizeObserver;

    const baseCfg = structuredClone(DEFAULT_CHART_WORKSPACE_CONFIG);
    baseCfg.oscillators.volume.enabled = true;
    baseCfg.oscillators.rsi.enabled = true;
    baseCfg.oscillators.macd.enabled = true;
    baseCfg.oscillators.stochastic.enabled = true;
    baseCfg.oscillators.adx.enabled = true;
    baseCfg.oscillators.atr.enabled = true;
    baseCfg.oscillators.cvd_volatility.enabled = true;

    useDashboardStore.setState({
      theme: 'light',
      selectedSymbol: 'NZDUSD',
      chartConfigs: {
        global: baseCfg,
        symbols: {},
      },
      lastTickBySymbol: {},
      loadChartConfigsFromServer: vi.fn().mockResolvedValue(undefined),
      saveChartWorkspaceConfig: vi.fn().mockResolvedValue(undefined),
      applyChartPreset: vi.fn().mockResolvedValue(undefined),
      resetSymbolChartOverride: vi.fn().mockResolvedValue(undefined),
    });
  });

  afterEach(() => {
    globalThis.ResizeObserver = OrigResizeObserver;
  });

  it('covers toolbar controls, custom symbol prepending, presets, pinned scope, crosshair HUD, resize, fullscreen, and cleanup catches', async () => {
    vi.spyOn(api, 'marketChartWorkspace').mockResolvedValue({
      symbol: 'NZDUSD',
      timeframe: 'H4',
      source: 'live_broker',
      spread: 0.8,
      candles: [
        { time: 1700000000, open: 0.61, high: 0.62, low: 0.6, close: 0.615, volume: 300 },
        { time: 1700003600, open: 0, high: 0.63, low: 0.61, close: 0.625, volume: 0 },
      ],
      indicator_series: {
        supertrend: [
          { time: 1700000000, value: 0.605, direction: 1 },
          { time: 1700003600, value: 0.635, direction: -1 },
          { time: 999999, value: 0.61 },
        ],
        ema_20: [{ time: 1700000000, value: 0.612, color: '#112233' }],
      },
      structure: {
        order_blocks: [{ direction: 'bullish', price_high: 0.65, price_low: 0.6 }],
      },
      summary: [
        { id: 'rsi', name: 'RSI', value: 62.5, signal: 'bullish' },
        { id: 'adx', label: 'ADX', value: 25.1, signal: 'bearish' },
        { id: 'atr', value: 0.002 },
        { value: 1 },
      ],
    } as never);

    const { rerender, unmount } = render(
      <CandlestickChart initialSymbol="NZDUSD" initialTimeframe="H4" className="custom-chart" />,
    );

    await waitFor(() => {
      expect(mockCandleSeries.setData).toHaveBeenCalled();
    });

    // Crosshair hover on bar 1 (positive changePct, volume, supertrend bull + custom indicator), bar 2 (supertrend bear, open=0), and mouse leave (null)
    act(() => {
      chartState.crosshairCb?.({
        time: 1700000000,
        seriesData: new Map([[mockCandleSeries, { open: 0.61, high: 0.62, low: 0.6, close: 0.615 }]]),
      });
    });
    expect(screen.getByText('+0.82%')).toBeInTheDocument();

    act(() => {
      chartState.crosshairCb?.({
        time: 1700003600,
        seriesData: new Map([[mockCandleSeries, { open: 0, close: 0.625 }]]),
      });
    });
    act(() => {
      chartState.crosshairCb?.({
        time: 999999,
        seriesData: new Map([[mockCandleSeries, { open: 0.6, close: 0.61 }]]),
      });
    });
    act(() => {
      chartState.crosshairCb?.({
        time: '2026-11-24' as never,
        seriesData: new Map([[mockCandleSeries, { open: 0.6, close: 0.61 }]]),
      });
    });
    act(() => {
      chartState.crosshairCb?.({ time: undefined, seriesData: new Map() });
    });

    // Trigger ResizeObserver
    act(() => {
      chartState.resizeCb?.();
    });

    // Drawing toolbar starts collapsed when drawingCount === 0, toggles open/closed via Draw button
    expect(screen.queryByText('OBJECTS: 0')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Toggle Drawing Tools' }));
    expect(screen.getByText('OBJECTS: 0')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Toggle Drawing Tools' }));
    expect(screen.queryByText('OBJECTS: 0')).not.toBeInTheDocument();

    // Fullscreen toggle + Escape + resize in fullscreen (both clientHeight === 0 fallback and measured clientHeight > 0)
    fireEvent.click(screen.getByRole('button', { name: 'Enter Fullscreen Workstation' }));
    act(() => {
      chartState.resizeCb?.();
    });
    const chartCanvasHost = document.querySelector('section.ws-surface div[style*="min-height: 320px"]');
    if (chartCanvasHost) {
      Object.defineProperty(chartCanvasHost, 'clientHeight', { configurable: true, value: 720 });
      act(() => {
        chartState.resizeCb?.();
      });
    }
    fireEvent.keyDown(window, { key: 'a' });
    fireEvent.keyDown(window, { key: 'Escape' });

    // Select symbol, timeframe, preset, vision sync, refresh, and studio modal
    await act(async () => {
      fireEvent.change(screen.getByLabelText('Chart Symbol'), { target: { value: 'XAUUSD' } });
      await Promise.resolve();
      await Promise.resolve();
    });
    await act(async () => {
      fireEvent.change(screen.getByLabelText('Chart Symbol'), { target: { value: 'GBPUSD' } });
      await Promise.resolve();
      await Promise.resolve();
    });
    fireEvent.click(screen.getByRole('button', { name: 'Select D1 timeframe' }));
    fireEvent.change(screen.getByLabelText('Chart Preset'), { target: { value: 'trend_momentum' } });
    fireEvent.click(screen.getByRole('button', { name: /Vision Sync/i }));
    await act(async () => {
      fireEvent.click(screen.getByTitle('Refresh Market Candles & Telemetry'));
      await Promise.resolve();
      await Promise.resolve();
    });
    fireEvent.click(screen.getByTitle('Open Indicator Studio'));
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Done' }));

    // Pinned symbol config, prevRange throwing setVisibleLogicalRange, dark theme
    chartState.prevRange = { from: 0, to: 10 };
    chartState.throwVisibleRange = true;
    const pinnedCfg = structuredClone(DEFAULT_CHART_WORKSPACE_CONFIG);
    pinnedCfg.vision_sync_enabled = false;
    pinnedCfg.timeframe = '';
    await act(async () => {
      useDashboardStore.setState((s) => ({
        theme: 'dark',
        selectedSymbol: 'USDJPY',
        chartConfigs: {
          ...s.chartConfigs,
          symbols: { USDJPY: pinnedCfg },
        },
      }));
      rerender(<CandlestickChart initialSymbol="" initialTimeframe="" />);
      await Promise.resolve();
      await Promise.resolve();
    });

    // Also test empty storeSelectedSymbol branch cleanly + prop-only initialSymbol update
    await act(async () => {
      useDashboardStore.setState({ selectedSymbol: '' });
      rerender(<CandlestickChart initialSymbol="AUDUSD" initialTimeframe="" />);
      await Promise.resolve();
      await Promise.resolve();
    });
    await act(async () => {
      rerender(<CandlestickChart initialSymbol="" initialTimeframe="" />);
      await Promise.resolve();
    });

    expect(screen.getByText('Global')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Select M15 timeframe' }));
    fireEvent.change(screen.getByLabelText('Chart Preset'), { target: { value: 'volatility_reversion' } });
    fireEvent.click(screen.getByRole('button', { name: /Vision Sync/i }));

    // Switch back to pinned USDJPY and exercise pinned-scope controls + catch blocks on unmount
    await act(async () => {
      useDashboardStore.setState({ selectedSymbol: 'USDJPY' });
      rerender(<CandlestickChart initialSymbol="" initialTimeframe="" />);
      await Promise.resolve();
    });
    expect(screen.getByText('Pinned (USDJPY)')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Select M15 timeframe' }));
    fireEvent.change(screen.getByLabelText('Chart Preset'), { target: { value: 'volatility_reversion' } });
    fireEvent.click(screen.getByRole('button', { name: /Vision Off/i }));

    chartState.throwRemove = true;
    chartState.throwRemovePriceLine = true;
    unmount();

    // Mount once with initialSymbol="" and selectedSymbol="" to cover empty symKey branch
    act(() => {
      useDashboardStore.setState({ selectedSymbol: '' });
    });
    const { unmount: unmountEmpty } = render(<CandlestickChart initialSymbol="" />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    unmountEmpty();
  });

  it('renders database, synthetic_preview, and unavailable source badges with non-empty candles', async () => {
    act(() => {
      useDashboardStore.setState({ selectedSymbol: 'EURUSD' });
    });
    const wsSpy = vi.spyOn(api, 'marketChartWorkspace');
    for (const [src, badge] of [
      ['database', 'DB HISTORICAL'],
      ['synthetic_preview', 'SYNTHETIC PREVIEW'],
      ['unavailable', 'UNAVAILABLE'],
      [undefined, 'MT5 LIVE'],
    ] as const) {
      wsSpy.mockResolvedValueOnce({
        symbol: 'EURUSD',
        timeframe: 'H4',
        ...(src ? { source: src } : {}),
        candles: [{ time: 1700000000, open: 1.08, high: 1.09, low: 1.07, close: 1.085 }],
        indicator_series: {},
      } as never);
      const { unmount } = render(<CandlestickChart initialSymbol="EURUSD" initialTimeframe="H4" />);
      await waitFor(() => expect(screen.getByText(badge)).toBeInTheDocument());
      unmount();
    }
  });

  it('allocates dynamic panes and renders enabled custom_indicators on CandlestickChart', async () => {
    const customCfg = structuredClone(DEFAULT_CHART_WORKSPACE_CONFIG);
    customCfg.custom_indicators = [
      { id: 'c1', slug: 'my_prob', name: 'My Prob', render_mode: 'probability_band', enabled: true },
      { id: 'c2', slug: 'my_ov', name: 'My Ov', render_mode: 'overlay', enabled: true },
    ];
    act(() => {
      useDashboardStore.setState((s) => ({
        selectedSymbol: 'EURUSD',
        chartConfigs: { ...s.chartConfigs, global: customCfg },
      }));
    });
    vi.spyOn(api, 'marketChartWorkspace').mockResolvedValue({
      symbol: 'EURUSD',
      timeframe: 'H4',
      source: 'database',
      candles: [{ time: 1700000000, open: 1.08, high: 1.09, low: 1.07, close: 1.085 }],
      indicator_series: {
        custom_my_prob: [{ time: 1700000000, value: 0.72 }],
        custom_my_ov: [{ time: 1700000000, value: 1.082 }],
      },
    } as never);
    const { unmount } = render(<CandlestickChart initialSymbol="EURUSD" initialTimeframe="H4" />);
    await waitFor(() => expect(screen.getByText('DB HISTORICAL')).toBeInTheDocument());
    await waitFor(() => expect(mockCandleSeries.setData).toHaveBeenCalled());
    expect(mockCandleSeries.createPriceLine).toHaveBeenCalled();
    unmount();
  });
});
