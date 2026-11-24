import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, act } from '@testing-library/react';
import { CandlestickChart } from '../charts/CandlestickChart';
import { useDashboardStore } from '../../store/dashboardStore';
import { api } from '../../lib/api';

const { mockCreateChart, mockSeriesSetData, mockSeriesUpdate, mockAddSeries } = vi.hoisted(() => {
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
    mockSeriesSetData: seriesSetData,
    mockSeriesUpdate: seriesUpdate,
    mockAddSeries: addSeries,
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

describe('CandlestickChart SSOT indicator_series, live tick update, and fail-closed error regressions', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useDashboardStore.setState({
      selectedSymbol: 'EURUSD',
      lastTickBySymbol: {},
      loadChartConfigsFromServer: vi.fn().mockResolvedValue(undefined),
      saveChartWorkspaceConfig: vi.fn().mockResolvedValue(undefined),
      applyChartPreset: vi.fn().mockResolvedValue(undefined),
    });
  });

  it('renders backend indicator_series and updates live ticks incrementally without re-calling createChart', async () => {
    const t1 = 1732204800; // aligned to 4h boundary (120292 * 14400)
    const t2 = 1732219200; // aligned to 4h boundary (120293 * 14400)
    vi.spyOn(api, 'marketChartWorkspace').mockResolvedValueOnce({
      symbol: 'EURUSD',
      timeframe: 'H4',
      source: 'mt5',
      spread: 0.4,
      candles: [
        { time: t1, open: 1.05, high: 1.055, low: 1.049, close: 1.053, volume: 100 },
        { time: t2, open: 1.053, high: 1.058, low: 1.052, close: 1.056, volume: 120 },
      ],
      indicator_series: {
        ema_20: [
          { time: t1, value: 1.051 },
          { time: t2, value: 1.054 },
        ],
      },
      indicator_summary: {
        ema_20: { name: 'EMA 20', latest: 1.054, signal: 'bullish' },
      },
    } as never);

    render(<CandlestickChart initialSymbol="EURUSD" initialTimeframe="H4" />);

    await waitFor(
      () => {
        expect(mockSeriesSetData).toHaveBeenCalled();
      },
      { timeout: 5000 },
    );
    const chartCountAfterInit = mockCreateChart.mock.calls.length;
    expect(chartCountAfterInit).toBeGreaterThanOrEqual(1);
    expect(mockAddSeries).toHaveBeenCalled();
    expect(screen.getByText(/EMA 20/i)).toBeInTheDocument();

    act(() => {
      useDashboardStore.setState({
        lastTickBySymbol: {
          EURUSD: {
            bid: 1.059,
            ask: 1.0592,
            spread: 0.2,
            timestamp: new Date((t2 + 60) * 1000).toISOString(),
          },
        },
      });
    });

    await waitFor(() => {
      expect(mockSeriesUpdate).toHaveBeenCalledWith(
        expect.objectContaining({
          close: 1.059,
        })
      );
    });
    expect(mockCreateChart.mock.calls.length).toBe(chartCountAfterInit);
  });

  it('shows UNAVAILABLE alert instead of demo fallback when backend market feed fails', async () => {
    vi.spyOn(api, 'marketChartWorkspace').mockRejectedValueOnce(new Error('Feed timeout'));
    vi.spyOn(api, 'marketCandles').mockRejectedValueOnce(new Error('Candles offline'));

    render(<CandlestickChart initialSymbol="EURUSD" initialTimeframe="H4" />);

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/UNAVAILABLE/i);
    expect(screen.queryByText(/\bdemo\b/i)).not.toBeInTheDocument();
  });
});
