import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { IChartApi, ISeriesApi, Time } from 'lightweight-charts';
import { getChartPalette } from '../../../theme/tokens';
import { DEFAULT_CHART_WORKSPACE_CONFIG } from '../../../lib/chartWorkspaceHelpers';
import { api } from '../../../lib/api';
import { useDashboardStore } from '../../../store/dashboardStore';
import { renderDraftOrderLines } from '../candlestick/renderPriceLines';
import { ChartPaneControlsBar } from '../candlestick/ChartPaneControlsBar';
import {
  computeFibPrices,
  distanceToRay,
  distanceToSegment,
  extendRayEndpoint,
  hitTestDrawing,
  normalizeDrawingItem,
  normalizeDrawingPoint,
  requiredPointsForTool,
} from '../drawings/geometry';
import { ChartDrawingsPrimitive } from '../drawings/DrawingPrimitive';
import { DrawingToolbar } from '../drawings/DrawingToolbar';
import { useChartDrawings } from '../drawings/useChartDrawings';
import { CandlestickChart } from '../CandlestickChart';

const { mockCreateChart, mockState } = vi.hoisted(() => {
  const state: {
    clickCb: ((p: unknown) => void) | null;
    priceToCoord: number | null;
    timeToCoord: number | null;
    coordToPrice: number | null;
    coordToTime: number | null;
    throwDetach: boolean;
    throwDraftRemove: boolean;
  } = {
    clickCb: null,
    priceToCoord: 100,
    timeToCoord: 200,
    coordToPrice: 1.0875,
    coordToTime: 1700003600,
    throwDetach: false,
    throwDraftRemove: false,
  };

  let latestChart: Record<string, unknown> | null = null;
  const candleSeries: Record<string, unknown> = {
    setData: vi.fn(),
    update: vi.fn(),
    createPriceLine: vi.fn(() => ({ id: 'pl' })),
    removePriceLine: vi.fn(() => {
      if (state.throwDraftRemove) throw new Error('draft remove err');
    }),
    attachPrimitive: vi.fn((prim: { attached?: (p: unknown) => void }) => {
      prim.attached?.({
        chart: latestChart,
        series: candleSeries,
        requestUpdate: vi.fn(),
        horzScaleBehavior: {},
      });
    }),
    detachPrimitive: vi.fn((prim: { detached?: () => void }) => {
      if (state.throwDetach) throw new Error('detach err');
      prim.detached?.();
    }),
    priceToCoordinate: vi.fn(() => state.priceToCoord),
    coordinateToPrice: vi.fn(() => state.coordToPrice),
  };

  const createChart = vi.fn(() => {
    latestChart = {
      addSeries: vi.fn(() => candleSeries),
      panes: () => [{ setStretchFactor: vi.fn() }, { setStretchFactor: vi.fn() }, { setStretchFactor: vi.fn() }],
      timeScale: () => ({
        getVisibleLogicalRange: () => null,
        setVisibleLogicalRange: vi.fn(),
        fitContent: vi.fn(),
        timeToCoordinate: () => state.timeToCoord,
        coordinateToTime: () => state.coordToTime,
      }),
      subscribeCrosshairMove: vi.fn(),
      unsubscribeCrosshairMove: vi.fn(),
      subscribeClick: vi.fn((cb: (p: unknown) => void) => {
        state.clickCb = cb;
      }),
      unsubscribeClick: vi.fn(),
      applyOptions: vi.fn(),
      remove: vi.fn(),
    };
    return latestChart;
  });

  return { mockCreateChart: createChart, mockState: state };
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

describe('Fase 4B Chart Drawings, Panes & Draft Order Overlay coverage', () => {
  const OrigResizeObserver = globalThis.ResizeObserver;

  beforeEach(() => {
    vi.restoreAllMocks();
    mockState.clickCb = null;
    mockState.priceToCoord = 100;
    mockState.timeToCoord = 200;
    mockState.coordToPrice = 1.0875;
    mockState.coordToTime = 1700003600;
    mockState.throwDetach = false;
    mockState.throwDraftRemove = false;

    globalThis.ResizeObserver = class {
      observe = vi.fn();
      unobserve = vi.fn();
      disconnect = vi.fn();
    } as unknown as typeof ResizeObserver;

    const cfg = structuredClone(DEFAULT_CHART_WORKSPACE_CONFIG);
    useDashboardStore.setState({
      theme: 'light',
      selectedSymbol: 'EURUSD',
      chartConfigs: { global: cfg, symbols: {}, loadedFromServer: true },
      loadChartConfigsFromServer: vi.fn().mockResolvedValue(undefined),
      saveChartWorkspaceConfig: vi.fn().mockResolvedValue(undefined),
      applyChartPreset: vi.fn().mockResolvedValue(undefined),
    });
  });

  afterEach(() => {
    globalThis.ResizeObserver = OrigResizeObserver;
  });

  it('geometry helpers cover all tools, normalization, ray/segment distances, fibs, and hit testing', () => {
    expect(requiredPointsForTool('cursor')).toBe(0);
    expect(requiredPointsForTool('horizontal')).toBe(1);
    expect(requiredPointsForTool('text')).toBe(1);
    expect(requiredPointsForTool('trendline')).toBe(2);

    expect(normalizeDrawingPoint({ time: 'bad', price: 1.08 })).toBeNull();
    expect(normalizeDrawingPoint({ time: '1700000000', price: '1.085' })).toEqual({
      time: 1700000000,
      price: 1.085,
    });

    expect(
      normalizeDrawingItem({ id: 'x', symbol: 'EURUSD', timeframe: 'H4', drawing_type: 'unknown', points: [] })
    ).toBeNull();
    expect(
      normalizeDrawingItem({ id: 'x', symbol: 'EURUSD', timeframe: 'H4', drawing_type: 'trendline', points: [{ time: 1, price: 1 }] })
    ).toBeNull();
    const norm = normalizeDrawingItem({
      id: 'd-1',
      symbol: 'EURUSD',
      timeframe: 'H4',
      drawing_type: 'rect',
      points: [{ time: 1, price: 1.08 }, { time: 2, price: 1.09 }, { time: 'bad', price: 1 }],
      style: { color: '#ff0000', lineWidth: 3 },
      label: 'Demand Zone',
    });
    expect(norm).toEqual({
      id: 'd-1',
      drawing_type: 'rect',
      points: [{ time: 1, price: 1.08 }, { time: 2, price: 1.09 }],
      label: 'Demand Zone',
      color: '#ff0000',
      lineWidth: 3,
    });

    const normDefault = normalizeDrawingItem({
      id: 'd-2',
      symbol: 'EURUSD',
      timeframe: 'H4',
      drawing_type: 'horizontal',
      points: undefined,
    } as never);
    expect(normDefault).toBeNull();

    const normFallbackStyle = normalizeDrawingItem({
      id: 'd-3',
      symbol: 'EURUSD',
      timeframe: 'H4',
      drawing_type: 'horizontal',
      points: [{ time: 1, price: 1.08 }],
      style: { color: '', lineWidth: -1 },
    });
    expect(normFallbackStyle?.color).toBe('#b8860b');
    expect(normFallbackStyle?.lineWidth).toBe(1.5);

    expect(distanceToSegment(5, 5, 2, 2, 2, 2)).toBeCloseTo(Math.hypot(3, 3));
    expect(distanceToSegment(5, 0, 0, 0, 10, 0)).toBe(0);
    expect(distanceToRay(5, 5, 1, 1, 1, 1)).toBeCloseTo(Math.hypot(4, 4));
    expect(distanceToRay(25, 0, 0, 0, 5, 0)).toBe(0);

    expect(extendRayEndpoint({ x: 10, y: 20 }, { x: 10, y: 20 }, 800, 400)).toEqual({ x: 800, y: 20 });
    const rayEnd = extendRayEndpoint({ x: 0, y: 0 }, { x: 3, y: 4 }, 800, 400);
    expect(rayEnd.x).toBeGreaterThan(800);

    const fibs = computeFibPrices(1.1, 1.0);
    expect(fibs).toHaveLength(7);
    expect(fibs[3].price).toBeCloseTo(1.05);

    const baseDrawing = norm!;
    expect(hitTestDrawing(0, 0, baseDrawing, [], [])).toBe(false);
    expect(hitTestDrawing(50, 104, { ...baseDrawing, drawing_type: 'horizontal' }, [{ x: 0, y: 100 }], [])).toBe(true);
    expect(hitTestDrawing(50, 130, { ...baseDrawing, drawing_type: 'horizontal' }, [{ x: 0, y: 100 }], [])).toBe(false);
    expect(hitTestDrawing(110, 105, { ...baseDrawing, drawing_type: 'text' }, [{ x: 100, y: 100 }], [])).toBe(true);
    expect(hitTestDrawing(110, 105, { ...baseDrawing, drawing_type: 'trendline' }, [{ x: 100, y: 100 }], [])).toBe(false);
    expect(
      hitTestDrawing(50, 52, { ...baseDrawing, drawing_type: 'trendline' }, [{ x: 0, y: 50 }, { x: 100, y: 50 }], [])
    ).toBe(true);
    expect(
      hitTestDrawing(150, 52, { ...baseDrawing, drawing_type: 'ray' }, [{ x: 0, y: 50 }, { x: 20, y: 50 }], [])
    ).toBe(true);
    expect(
      hitTestDrawing(50, 75, baseDrawing, [{ x: 20, y: 50 }, { x: 120, y: 100 }], [])
    ).toBe(true);
    expect(
      hitTestDrawing(200, 75, baseDrawing, [{ x: 20, y: 50 }, { x: 120, y: 100 }], [])
    ).toBe(false);
    expect(
      hitTestDrawing(5, 75, { ...baseDrawing, drawing_type: 'fib' }, [{ x: 20, y: 50 }, { x: 120, y: 100 }], [75])
    ).toBe(false);
    expect(
      hitTestDrawing(50, 75, { ...baseDrawing, drawing_type: 'fib' }, [{ x: 20, y: 50 }, { x: 120, y: 100 }], [75])
    ).toBe(true);
  });

  it('ChartDrawingsPrimitive draws all shapes on CanvasRenderingTarget2D and handles null projections & hitTest', () => {
    const primitive = new ChartDrawingsPrimitive();
    expect(primitive.paneViews()[0].zOrder?.()).toBe('top');
    expect(primitive.paneViews()[0].renderer()).toBeNull();
    primitive.updateAllViews();
    primitive.detached();

    const coordsMap = new Map<number, number | null>([
      [1.08, 120],
      [1.09, 80],
      [1.085, 100],
      [999, null],
    ]);
    let mockTimeNull = false;
    const mockReqUpdate = vi.fn();
    const seriesMock = {
      priceToCoordinate: (p: number) => (coordsMap.has(p) ? coordsMap.get(p)! : 90),
    } as unknown as ISeriesApi<'Candlestick', Time>;
    const chartMock = {
      timeScale: () => ({
        timeToCoordinate: () => (mockTimeNull ? null : 50),
      }),
    } as unknown as IChartApi;

    primitive.attached({
      chart: chartMock,
      series: seriesMock,
      requestUpdate: mockReqUpdate,
      horzScaleBehavior: {} as never,
    });

    primitive.setState({
      drawings: [
        { id: 'h1', drawing_type: 'horizontal', points: [{ time: 1, price: 1.08 }], label: 'Sup', color: '#111', lineWidth: 1 },
        { id: 'h2', drawing_type: 'horizontal', points: [{ time: 1, price: 1.09 }], color: '#111', lineWidth: 1 },
        { id: 't1', drawing_type: 'text', points: [{ time: 1, price: 1.08 }], color: '#222', lineWidth: 1 },
        { id: 't2', drawing_type: 'text', points: [{ time: 1, price: 1.09 }], label: 'OB', color: '#222', lineWidth: 1 },
        { id: 'tl', drawing_type: 'trendline', points: [{ time: 1, price: 1.08 }, { time: 2, price: 1.09 }], color: '#333', lineWidth: 2 },
        { id: 'ry', drawing_type: 'ray', points: [{ time: 1, price: 1.08 }, { time: 2, price: 1.09 }], color: '#444', lineWidth: 1 },
        { id: 'rc', drawing_type: 'rect', points: [{ time: 1, price: 1.08 }, { time: 2, price: 1.09 }], color: '#555', lineWidth: 1 },
        { id: 'fb', drawing_type: 'fib', points: [{ time: 1, price: 1.09 }, { time: 2, price: 1.08 }], color: '#666', lineWidth: 1 },
        { id: 'skipped-p', drawing_type: 'horizontal', points: [{ time: 1, price: 999 }], color: '#000', lineWidth: 1 },
      ],
      selectedId: 'tl',
      draftPoints: [{ time: 1, price: 1.085 }],
      activeTool: 'horizontal',
    });

    const ctx = {
      save: vi.fn(),
      restore: vi.fn(),
      beginPath: vi.fn(),
      moveTo: vi.fn(),
      lineTo: vi.fn(),
      stroke: vi.fn(),
      fill: vi.fn(),
      arc: vi.fn(),
      fillText: vi.fn(),
      fillRect: vi.fn(),
      strokeRect: vi.fn(),
      strokeStyle: '',
      fillStyle: '',
      lineWidth: 1,
      font: '',
      globalAlpha: 1,
    };
    const renderer = primitive.paneViews()[0].renderer();
    expect(renderer).not.toBeNull();
    renderer!.draw({
      useMediaCoordinateSpace: (cb: (arg: { context: typeof ctx; mediaSize: { width: number; height: number } }) => void) =>
        cb({ context: ctx, mediaSize: { width: 800, height: 400 } }),
    } as never);
    expect(ctx.strokeRect).toHaveBeenCalledTimes(1);
    expect(ctx.arc).toHaveBeenCalled();

    expect(primitive.hitTest(50, 120)).toMatchObject({ cursorStyle: 'pointer' });
    expect(primitive.hitTest(999, 999)).toBeNull();

    // Null timeToCoordinate & null fib projection
    mockTimeNull = true;
    primitive.setState({
      drawings: [{ id: 'tl', drawing_type: 'trendline', points: [{ time: 1, price: 1.08 }, { time: 2, price: 1.09 }], color: '#333', lineWidth: 1 }],
      selectedId: null,
    });
    expect(primitive.paneViews()[0].renderer()).toBeNull();
  });

  it('renderDraftOrderLines handles null, populated, missing SL/TP, and fallback direction', () => {
    const palette = getChartPalette(false);
    const createdPrices: Array<{ price: number; title: string }> = [];
    const series = {
      createPriceLine: (opts: { price: number; title: string }) => {
        createdPrices.push(opts);
        return opts;
      },
    } as unknown as ISeriesApi<'Candlestick'>;

    expect(renderDraftOrderLines(series, null, palette)).toHaveLength(0);
    const lines = renderDraftOrderLines(
      series,
      { entry: 1.09, sl: 1.085, tp: 1.1, direction: 'BUY', orderType: 'buy_limit' },
      palette
    );
    expect(lines).toHaveLength(3);
    expect(createdPrices[0].title).toContain('DRAFT BUY (BUY_LIMIT)');

    const minimal = renderDraftOrderLines(series, { entry: 0, sl: null, tp: undefined }, palette);
    expect(minimal).toHaveLength(0);
  });

  it('DrawingToolbar and ChartPaneControlsBar handle tool selection, text input, panes, and oscillator selectors', () => {
    const onSelectTool = vi.fn();
    const onTextChange = vi.fn();
    const onDelete = vi.fn();
    const onClear = vi.fn();

    const { rerender } = render(
      <DrawingToolbar
        activeTool="text"
        onSelectTool={onSelectTool}
        selectedDrawingId="d-1"
        draftPointCount={0}
        drawingCount={2}
        textDraftLabel=""
        onTextDraftLabelChange={onTextChange}
        onDeleteSelected={onDelete}
        onClearAll={onClear}
        busy={true}
      />
    );
    fireEvent.change(screen.getByLabelText('Drawing Note Text'), { target: { value: 'Pivot' } });
    expect(onTextChange).toHaveBeenCalledWith('Pivot');
    expect(screen.getByText('Click chart to place')).toBeInTheDocument();

    rerender(
      <DrawingToolbar
        activeTool="trendline"
        onSelectTool={onSelectTool}
        selectedDrawingId="d-1"
        draftPointCount={1}
        drawingCount={2}
        textDraftLabel=""
        onTextDraftLabelChange={onTextChange}
        onDeleteSelected={onDelete}
        onClearAll={onClear}
        busy={false}
      />
    );
    expect(screen.getByText(/Click point 2\/2/i)).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Delete Selected Drawing'));
    fireEvent.click(screen.getByLabelText('Clear All Drawings'));
    expect(onDelete).toHaveBeenCalledTimes(1);
    expect(onClear).toHaveBeenCalledTimes(1);

    const onPaneCount = vi.fn();
    const onPaneOsc = vi.fn();
    render(
      <ChartPaneControlsBar
        paneCount={3}
        paneOscillators={[]}
        onChangePaneCount={onPaneCount}
        onChangePaneOscillator={onPaneOsc}
      />
    );
    fireEvent.click(screen.getByRole('button', { name: /1 · FULL CHART/i }));
    fireEvent.change(screen.getByLabelText('Pane 1 Indicator'), { target: { value: 'macd' } });
    fireEvent.change(screen.getByLabelText('Pane 2 Indicator'), { target: { value: 'atr' } });
    expect(onPaneCount).toHaveBeenCalledWith(1);
    expect(onPaneOsc).toHaveBeenCalledWith(0, 'macd');
    expect(onPaneOsc).toHaveBeenCalledWith(1, 'atr');
  });

  it('CandlestickChart covers 1/2/3 pane switching, oscillator config syncing, click drawing CRUD, Escape/Delete, and cleanup', async () => {
    vi.spyOn(api, 'marketChartWorkspace').mockResolvedValue({
      symbol: 'EURUSD',
      timeframe: 'H4',
      source: 'mt5',
      candles: [{ time: 1700000000, open: 1.08, high: 1.09, low: 1.07, close: 1.085, volume: 50 }],
      indicator_series: {},
    } as never);

    vi.spyOn(api, 'marketDrawings').mockResolvedValue({
      symbol: 'EURUSD',
      items: [
        { id: 'd-init', symbol: 'EURUSD', timeframe: 'H4', drawing_type: 'horizontal', points: [{ time: 1700000000, price: 1.0875 }] },
      ],
    });
    const createSpy = vi
      .spyOn(api, 'createMarketDrawing')
      .mockResolvedValueOnce({
        status: 'ok',
        drawing: { id: 'd-note', symbol: 'EURUSD', timeframe: 'H4', drawing_type: 'text', label: 'NOTE', points: [{ time: 1700003600, price: 1.0875 }] },
      })
      .mockResolvedValueOnce({
        status: 'ok',
        drawing: { id: 'd-trend', symbol: 'EURUSD', timeframe: 'H4', drawing_type: 'trendline', points: [{ time: 1700000000, price: 1.08 }, { time: 1700014400, price: 1.09 }] },
      })
      .mockRejectedValueOnce(new Error('Save drawing failed'));
    const deleteSpy = vi
      .spyOn(api, 'deleteMarketDrawing')
      .mockResolvedValueOnce({ status: 'ok', id: 'd-note', deleted: true })
      .mockRejectedValueOnce(new Error('Delete error'))
      .mockResolvedValue({ status: 'ok', deleted: true });

    const { unmount } = render(
      <CandlestickChart
        initialSymbol="EURUSD"
        initialTimeframe="H4"
        draftOrderOverlay={{ entry: 1.085, sl: 1.08, tp: 1.095, direction: 'BUY', orderType: 'buy_limit' }}
      />
    );

    await waitFor(() => expect(screen.getByText('OBJECTS: 1')).toBeInTheDocument());

    // Test pane count 1 -> 2 -> 3 & oscillator selectors across all types
    fireEvent.click(screen.getByRole('button', { name: /1 · FULL CHART/i }));
    fireEvent.click(screen.getByRole('button', { name: /2 · CHART \+ 1 IND/i }));
    fireEvent.click(screen.getByRole('button', { name: /3 · CHART \+ 2 IND/i }));
    const pane1Sel = screen.getByLabelText('Pane 1 Indicator');
    for (const osc of ['volume', 'rsi', 'macd', 'stochastic', 'adx', 'atr', 'cvd']) {
      fireEvent.change(pane1Sel, { target: { value: osc } });
    }

    // Trigger 1-click text tool via chart click (with null point -> return & valid point -> create)
    fireEvent.click(screen.getByLabelText('Text Annotation (1 click)'));
    await act(async () => {
      mockState.clickCb?.({});
      mockState.clickCb?.({ point: { x: 50, y: 100 } });
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(createSpy).toHaveBeenCalledTimes(1);

    // 2-click trendline + right-margin fallback when coordinateToTime is null + Delete key shortcut
    fireEvent.click(screen.getByLabelText('Trendline (2 clicks)'));
    mockState.coordToTime = null;
    await act(async () => {
      mockState.clickCb?.({ point: { x: 10, y: 120 }, time: 1700000000 });
      await Promise.resolve();
    });
    expect(screen.getByText(/Click point 2\/2/i)).toBeInTheDocument();
    await act(async () => {
      mockState.clickCb?.({ point: { x: 300, y: 80 } });
      await Promise.resolve();
      await Promise.resolve();
    });

    // Cursor click miss, then ignore Delete inside INPUT, then Delete key deletes selected drawing
    await act(async () => {
      mockState.clickCb?.({ point: { x: 10, y: 10 } });
    });
    const textInput = document.createElement('input');
    document.body.appendChild(textInput);
    fireEvent.keyDown(textInput, { key: 'Delete' });
    textInput.remove();

    // Select d-init (horizon y=100) via cursor hitTest & Delete key
    fireEvent.click(screen.getByLabelText('Cursor / Select Drawing'));
    await act(async () => {
      mockState.clickCb?.({ point: { x: 10, y: 100 } });
    });
    await act(async () => {
      fireEvent.keyDown(window, { key: 'Delete' });
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(deleteSpy).toHaveBeenCalledTimes(1);

    // Select d-trend (x=200, y=100) & fail Delete, then Escape cancels draft, then Clear All
    await act(async () => {
      mockState.clickCb?.({ point: { x: 200, y: 100 } });
    });
    await act(async () => {
      fireEvent.click(screen.getByLabelText('Delete Selected Drawing'));
      await Promise.resolve();
    });
    expect(await screen.findByText(/Drawing sync error: Delete error/i)).toBeInTheDocument();

    fireEvent.click(screen.getByLabelText('Horizontal Level (1 click)'));
    await act(async () => {
      mockState.clickCb?.({ point: { x: 10, y: 100 } });
      await Promise.resolve();
    });
    expect(await screen.findByText(/Save drawing failed/i)).toBeInTheDocument();

    fireEvent.keyDown(window, { key: 'Escape' });
    // Create returning missing drawing object + non-Error rejection + click with null coordToPrice + Backspace delete
    createSpy
      .mockResolvedValueOnce({ status: 'ok', drawing: undefined })
      .mockRejectedValueOnce('raw save error');
    deleteSpy.mockRejectedValueOnce('raw delete err');

    fireEvent.click(screen.getByLabelText('Horizontal Level (1 click)'));
    await act(async () => {
      mockState.clickCb?.({ point: { x: 10, y: 100 } });
      await Promise.resolve();
    });
    fireEvent.click(screen.getByLabelText('Horizontal Level (1 click)'));
    await act(async () => {
      mockState.clickCb?.({ point: { x: 10, y: 100 } });
      await Promise.resolve();
    });
    expect(await screen.findByText('Drawing sync error: Failed to save drawing.')).toBeInTheDocument();

    mockState.coordToPrice = null;
    await act(async () => {
      mockState.clickCb?.({ point: { x: 10, y: 100 } });
    });
    mockState.coordToPrice = 1.0875;

    // Unknown timeframe fallback (14400 step) when clicking right of candles
    fireEvent.click(screen.getByLabelText('Horizontal Level (1 click)'));
    await act(async () => {
      mockState.clickCb?.({ point: { x: 20, y: 100 } });
      await Promise.resolve();
    });

    // Clear All handles mixed/partial deletions and Backspace on cursor miss/hit
    fireEvent.keyDown(window, { key: 'Escape' });
    await act(async () => {
      mockState.clickCb?.({ point: { x: 200, y: 100 } });
    });
    await act(async () => {
      fireEvent.keyDown(window, { key: 'Backspace' });
      await Promise.resolve();
    });
    expect(await screen.findByText('Drawing sync error: Failed to delete drawing.')).toBeInTheDocument();

    await act(async () => {
      fireEvent.click(screen.getByLabelText('Clear All Drawings'));
      await Promise.resolve();
    });

    // Update draftOrderOverlay without orderType + trigger throwDraftRemove on rerender & unmount
    mockState.throwDraftRemove = true;
    mockState.throwDetach = true;
    const { rerender, unmount: unmountUsd } = render(
      <CandlestickChart
        initialSymbol="USDJPY"
        initialTimeframe="CUSTOM_TF"
        draftOrderOverlay={{ entry: 150.5 }}
      />
    );
    rerender(
      <CandlestickChart
        initialSymbol="USDJPY"
        initialTimeframe="CUSTOM_TF"
        draftOrderOverlay={{ entry: 151.0, sl: 150.0, tp: 152.5 }}
      />
    );
    unmountUsd();
    unmount();

    // Test disabled oscillators fallback (['volume', 'rsi']), single-element pane_oscillators while loop, empty symbol, and in-flight unmount
    const noOscCfg = structuredClone(DEFAULT_CHART_WORKSPACE_CONFIG);
    noOscCfg.oscillators.volume.enabled = false;
    noOscCfg.oscillators.rsi.enabled = false;
    noOscCfg.pane_count = 3;
    noOscCfg.pane_oscillators = ['rsi'];
    useDashboardStore.setState({
      selectedSymbol: '',
      chartConfigs: { global: noOscCfg, symbols: {}, loadedFromServer: true },
    });

    let resolveDrawings!: (v: unknown) => void;
    vi.spyOn(api, 'marketDrawings')
      .mockReturnValueOnce(new Promise((res) => { resolveDrawings = res; }) as never)
      .mockRejectedValueOnce(new Error('Drawings fetch failed'))
      .mockRejectedValueOnce('raw fetch failed');

    const { unmount: unmountEmpty } = render(<CandlestickChart initialSymbol="" />);
    unmountEmpty();

    const { unmount: unmountSlow } = render(<CandlestickChart initialSymbol="USDCHF" />);
    unmountSlow();
    resolveDrawings({ items: [] });
    await Promise.resolve();

    const emptyAllCfg = structuredClone(noOscCfg);
    delete emptyAllCfg.pane_count;
    delete emptyAllCfg.pane_oscillators;
    useDashboardStore.setState({
      selectedSymbol: 'GBPUSD',
      chartConfigs: { global: emptyAllCfg, symbols: {}, loadedFromServer: true },
    });
    vi.spyOn(api, 'marketChartWorkspace').mockResolvedValueOnce({
      symbol: 'GBPUSD',
      timeframe: 'CUSTOM_TF',
      source: 'mt5',
      candles: [],
      indicator_series: {},
    } as never);
    const { rerender: rerenderGbp, unmount: unmountGbp } = render(<CandlestickChart initialSymbol="GBPUSD" initialTimeframe="CUSTOM_TF" />);
    await waitFor(() => expect(screen.getByText(/Drawings fetch failed/i)).toBeInTheDocument());

    useDashboardStore.setState({
      selectedSymbol: 'USDCAD',
      chartConfigs: { global: noOscCfg, symbols: {}, loadedFromServer: true },
    });
    rerenderGbp(<CandlestickChart initialSymbol="USDCAD" initialTimeframe="CUSTOM_TF" />);
    await waitFor(() => expect(screen.getByText(/Unable to load chart drawings/i)).toBeInTheDocument());
    fireEvent.change(screen.getByLabelText('Pane 2 Indicator'), { target: { value: 'atr' } });
    fireEvent.click(screen.getByRole('button', { name: /2 · CHART \+ 1 IND/i }));
    unmountGbp();

    // Pinned symbol pane switch + non-rsi single pane_oscillators + CUSTOM_TF right-margin click on non-empty candles
    const pinnedAtrCfg = structuredClone(noOscCfg);
    pinnedAtrCfg.pane_count = 3;
    pinnedAtrCfg.pane_oscillators = ['atr'];
    pinnedAtrCfg.timeframe = 'CUSTOM_TF';
    useDashboardStore.setState({
      selectedSymbol: 'USDJPY',
      chartConfigs: { global: emptyAllCfg, symbols: { USDJPY: pinnedAtrCfg }, loadedFromServer: true },
    });
    vi.spyOn(api, 'marketDrawings').mockResolvedValueOnce({ symbol: 'USDJPY' });
    vi.spyOn(api, 'marketChartWorkspace').mockResolvedValueOnce({
      symbol: 'USDJPY',
      timeframe: 'CUSTOM_TF',
      source: 'mt5',
      candles: [{ time: 1700000000, open: 150, high: 151, low: 149, close: 150.5, volume: 10 }],
      indicator_series: {},
    } as never);
    mockState.coordToTime = null;
    const { unmount: unmountPinned } = render(<CandlestickChart initialSymbol="USDJPY" initialTimeframe="CUSTOM_TF" />);
    await waitFor(() => expect(screen.getByText('Pinned (USDJPY)')).toBeInTheDocument());
    fireEvent.change(screen.getByLabelText('Pane 2 Indicator'), { target: { value: 'macd' } });
    fireEvent.click(screen.getByRole('button', { name: /2 · CHART \+ 1 IND/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Toggle Drawing Tools' }));
    fireEvent.click(screen.getByLabelText('Horizontal Level (1 click)'));
    await act(async () => {
      mockState.clickCb?.({ point: { x: 25, y: 100 } });
      await Promise.resolve();
    });
    unmountPinned();

    // Direct hook edge cases: empty clearAll / null deleteSelected / empty timeframe default / null screenPt cursor / late rejection
    let rejectLate!: (e: unknown) => void;
    vi.spyOn(api, 'marketDrawings').mockReturnValueOnce(new Promise((_, rej) => { rejectLate = rej; }) as never);
    const { result, unmount: unmountHook } = renderHook(() => useChartDrawings('EURUSD', ''));
    vi.spyOn(api, 'createMarketDrawing').mockResolvedValueOnce({ status: 'ok', drawing: undefined });
    await act(async () => {
      await result.current.handleDeleteSelected();
      await result.current.handleClearAll();
      await result.current.handleChartCoordinateClick(null, null);
      result.current.handleSelectTool('horizontal');
    });
    await act(async () => {
      await result.current.handleChartCoordinateClick({ time: 1, price: 1.09 }, null);
    });
    const drawingsSpyRefresh = vi.spyOn(api, 'marketDrawings').mockResolvedValueOnce({ symbol: 'EURUSD', items: [] } as never);
    act(() => {
      window.dispatchEvent(new CustomEvent('monika:refresh-drawings', { detail: { symbol: 'EURUSD' } }));
    });
    expect(drawingsSpyRefresh).toHaveBeenCalledWith('EURUSD');
    unmountHook();
    rejectLate(new Error('late err'));
    await Promise.resolve();
  });
});
