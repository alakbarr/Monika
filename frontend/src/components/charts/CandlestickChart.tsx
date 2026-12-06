// ==============================================================================
// File: src/components/charts/CandlestickChart.tsx
// Description: Multi-Pane Financial Charting Workstation (Composition Component)
// ==============================================================================

import React, { useEffect, useRef, useState, useMemo, useCallback } from 'react';
import {
  createChart,
  ColorType,
  CrosshairMode,
  CandlestickSeries,
  type IChartApi,
  type ISeriesApi,
  type Time,
  type MouseEventParams,
} from 'lightweight-charts';
import { useDashboardStore } from '../../store/dashboardStore';
import { getChartPalette } from '../../theme/tokens';
import { countActiveIndicators, resolveChartPanes, TIMEFRAME_SECONDS, type ClientCandle } from '../../lib/chartWorkspaceHelpers';
import type { DraftOrderOverlay } from '../../types/ui';
import { IndicatorStudioPopover } from './IndicatorStudioPopover';
import { getSymbolPriceFormat, POPULAR_SYMBOLS, type HudData, type HudItem } from './candlestick/chartUtils';
import { ChartControlsToolbar } from './candlestick/ChartControlsToolbar';
import { ChartPaneControlsBar } from './candlestick/ChartPaneControlsBar';
import { DrawingToolbar } from './drawings/DrawingToolbar';
import { useChartDrawings } from './drawings/useChartDrawings';
import { ChartHud } from './candlestick/ChartHud';
import { ChartStatusBar } from './candlestick/ChartStatusBar';
import { renderOverlaySeries } from './candlestick/renderOverlaySeries';
import { renderPriceLinesAndMarkers, renderDraftOrderLines } from './candlestick/renderPriceLines';
import { renderOscillatorPanes, type OscillatorPaneId } from './candlestick/renderOscillatorPanes';
import { renderCustomIndicatorSeries } from './candlestick/renderCustomIndicatorSeries';
import { useChartWorkspaceData } from './candlestick/useChartWorkspaceData';

interface CandlestickChartProps {
  initialSymbol?: string;
  initialTimeframe?: string;
  height?: number;
  className?: string;
  draftOrderOverlay?: DraftOrderOverlay | null;
}

export const CandlestickChart: React.FC<CandlestickChartProps> = ({
  initialSymbol = 'EURUSD',
  initialTimeframe = 'H4',
  height = 520,
  className,
  draftOrderOverlay = null,
}) => {
  const [chartContainerEl, setChartContainerEl] = useState<HTMLDivElement | null>(null);
  const chartInstanceRef = useRef<IChartApi | null>(null);
  const candleSeriesRef = useRef<ISeriesApi<'Candlestick'> | null>(null);
  const priceLinesRef = useRef<Array<ReturnType<ISeriesApi<'Candlestick'>['createPriceLine']>>>([]);
  const draftLinesRef = useRef<Array<ReturnType<ISeriesApi<'Candlestick'>['createPriceLine']>>>([]);
  const candlesRef = useRef<ClientCandle[]>([]);
  const prevRangeRef = useRef<ReturnType<ReturnType<IChartApi['timeScale']>['getVisibleLogicalRange']> | null>(null);

  const { theme } = useDashboardStore();
  const isLight = theme === 'light';
  const palette = useMemo(() => getChartPalette(isLight), [isLight]);

  const storeSelectedSymbol = useDashboardStore((s) => s.selectedSymbol);
  const setSelectedSymbol = useDashboardStore((s) => s.setSelectedSymbol);
  const chartConfigs = useDashboardStore((s) => s.chartConfigs);
  const loadChartConfigsFromServer = useDashboardStore((s) => s.loadChartConfigsFromServer);
  const saveChartWorkspaceConfig = useDashboardStore((s) => s.saveChartWorkspaceConfig);
  const applyChartPreset = useDashboardStore((s) => s.applyChartPreset);

  const [symbol, setSymbol] = useState<string>(initialSymbol);
  const [isStudioOpen, setIsStudioOpen] = useState<boolean>(false);
  const [isFullscreen, setIsFullscreen] = useState<boolean>(false);
  const [showDrawBar, setShowDrawBar] = useState<boolean>(false);
  const [hoveredHud, setHoveredHud] = useState<HudData | null>(null);

  useEffect(() => {
    loadChartConfigsFromServer();
  }, [loadChartConfigsFromServer]);

  useEffect(() => {
    if (initialSymbol) {
      setSymbol((prev) => (prev !== initialSymbol ? initialSymbol : prev));
    }
  }, [initialSymbol]);

  useEffect(() => {
    if (storeSelectedSymbol) {
      setSymbol((prev) => (prev !== storeSelectedSymbol ? storeSelectedSymbol : prev));
    }
  }, [storeSelectedSymbol]);

  const handleSelectSymbol = useCallback(
    (s: string) => {
      setSymbol(s);
      setSelectedSymbol(s);
    },
    [setSelectedSymbol]
  );

  const { config: activeConfig, isSymbolOverride } = useMemo(() => {
    const symKey = symbol ? symbol.toUpperCase() : '';
    if (symKey && chartConfigs.symbols[symKey]) {
      return { config: chartConfigs.symbols[symKey], isSymbolOverride: true };
    }
    return { config: chartConfigs.global, isSymbolOverride: false };
  }, [chartConfigs, symbol]);

  const isSymbolPinned = isSymbolOverride;
  const timeframe = activeConfig.timeframe || initialTimeframe || 'H4';
  const activeIndicatorsCount = useMemo(() => countActiveIndicators(activeConfig), [activeConfig]);

  const { paneCount, activeOscillators: resolvedOscillators } = useMemo(
    () => resolveChartPanes(activeConfig),
    [activeConfig]
  );
  const activeOscillatorList = useMemo(
    () => resolvedOscillators as OscillatorPaneId[],
    [resolvedOscillators]
  );
  const enabledCustomPanesCount = useMemo(
    () =>
      (activeConfig.custom_indicators ?? []).filter(
        (c) => c.enabled && c.render_mode !== 'overlay'
      ).length,
    [activeConfig.custom_indicators]
  );
  const paneOscillatorSelections = useMemo(
    () =>
      activeConfig.pane_oscillators && activeConfig.pane_oscillators.length > 0
        ? activeConfig.pane_oscillators
        : resolvedOscillators.length > 0
          ? resolvedOscillators
          : ['volume', 'rsi'],
    [activeConfig.pane_oscillators, resolvedOscillators]
  );
  const drawings = useChartDrawings(symbol, timeframe);
  const { primitive: drawingsPrimitive, handleChartCoordinateClick } = drawings;

  const {
    loading,
    lastPrice,
    spreadPips,
    candles,
    structureData,
    activePositions,
    latestAiProposal,
    serverSeries,
    serverPivots,
    serverIndicatorSummary,
    source,
    fetchError,
    loadData,
  } = useChartWorkspaceData(symbol, timeframe, candlesRef, candleSeriesRef);

  useEffect(() => {
    if (!isFullscreen) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setIsFullscreen(false);
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isFullscreen]);

  const clearPriceLines = useCallback(() => {
    if (candleSeriesRef.current) {
      for (const pl of priceLinesRef.current) {
        try {
          candleSeriesRef.current.removePriceLine(pl);
        } catch {
          // ignore
        }
      }
    }
    priceLinesRef.current = [];
  }, []);

  useEffect(() => {
    if (!chartContainerEl) return;
    const container = chartContainerEl;
    const computeChartHeight = () =>
      isFullscreen
        ? Math.max(320, container.clientHeight || window.innerHeight - 160)
        : height + (activeOscillatorList.length + enabledCustomPanesCount) * 115;

    const prevRange = prevRangeRef.current;
    prevRangeRef.current = null;
    clearPriceLines();

    const chart = createChart(container, {
      width: container.clientWidth || 800,
      height: computeChartHeight(),
      layout: {
        background: { type: ColorType.Solid, color: palette.background },
        textColor: palette.textColor,
        fontSize: 11,
        fontFamily: "'JetBrains Mono', 'Fira Code', var(--font-mono), monospace",
        panes: {
          separatorColor: palette.gridColor,
          separatorHoverColor: palette.borderScale,
          enableResize: true,
        },
      },
      grid: { vertLines: { color: palette.gridColor }, horzLines: { color: palette.gridColor } },
      crosshair: {
        mode: CrosshairMode.Normal,
        vertLine: { color: palette.borderScale, width: 1, style: 3 },
        horzLine: { color: palette.borderScale, width: 1, style: 3 },
      },
      rightPriceScale: { borderColor: palette.borderScale, textColor: palette.textColor },
      timeScale: { borderColor: palette.borderScale, timeVisible: true, secondsVisible: false },
    });
    chartInstanceRef.current = chart;

    const candleSeries = chart.addSeries(
      CandlestickSeries,
      {
        upColor: palette.upColor,
        downColor: palette.downColor,
        borderVisible: false,
        wickUpColor: palette.upColor,
        wickDownColor: palette.downColor,
        priceFormat: getSymbolPriceFormat(symbol),
      },
      0
    );
    candleSeriesRef.current = candleSeries;

    if (candles.length > 0) {
      candleSeries.setData(
        candles.map((c) => ({ time: c.time as Time, open: c.open, high: c.high, low: c.low, close: c.close }))
      );
    }

    candleSeries.attachPrimitive?.(drawingsPrimitive);

    renderOverlaySeries(chart, activeConfig.overlays, serverSeries, palette);
    priceLinesRef.current = renderPriceLinesAndMarkers({
      candleSeries,
      candles,
      overlays: activeConfig.overlays,
      serverPivots,
      structureData,
      activePositions,
      latestAiProposal,
      symbol,
      palette,
    });
    renderOscillatorPanes(chart, activeOscillatorList, activeConfig, serverSeries, palette);
    renderCustomIndicatorSeries(
      chart,
      activeConfig.custom_indicators,
      serverSeries,
      palette,
      1 + activeOscillatorList.length
    );

    const panes = chart.panes();
    if (panes[0]) panes[0].setStretchFactor(3000);
    for (let i = 1; i < panes.length; i++) panes[i]?.setStretchFactor(900);

    if (prevRange) {
      try {
        chart.timeScale().setVisibleLogicalRange(prevRange);
      } catch {
        chart.timeScale().fitContent();
      }
    } else {
      chart.timeScale().fitContent();
    }

    const handleCrosshair = (param: MouseEventParams) => {
      if (!param.time || !param.seriesData) {
        setHoveredHud(null);
        return;
      }
      const candleVal = param.seriesData.get(candleSeries) as
        | { open?: number; high?: number; low?: number; close?: number }
        | undefined;
      if (candleVal && typeof candleVal.close === 'number' && typeof candleVal.open === 'number') {
        const barTime = param.time as number;
        const matchedBar = candles.find((c) => c.time === barTime);
        const vol = matchedBar?.volume ?? 0;
        const chg = candleVal.open > 0 ? ((candleVal.close - candleVal.open) / candleVal.open) * 100 : 0;
        const indVals: HudItem[] = [];
        for (const [key, pts] of Object.entries(serverSeries)) {
          const pt = pts.find((p) => p.time === barTime);
          if (pt && typeof pt.value === 'number') {
            indVals.push({
              name: key.toUpperCase().replace(/_/g, ' '),
              value: pt.value,
              color:
                key === 'supertrend'
                  ? (pt.direction ?? 1) >= 0
                    ? palette.supertrendBull
                    : palette.supertrendBear
                  : pt.color,
            });
          }
        }
        setHoveredHud({
          timeStr: typeof barTime === 'number' ? new Date(barTime * 1000).toLocaleString() : String(barTime),
          open: candleVal.open,
          high: candleVal.high ?? candleVal.close,
          low: candleVal.low ?? candleVal.close,
          close: candleVal.close,
          volume: vol,
          changePct: chg,
          indicators: indVals,
        });
      }
    };
    chart.subscribeCrosshairMove(handleCrosshair);

    const handleChartClick = (param: MouseEventParams) => {
      if (!param.point) {
        void handleChartCoordinateClick(null, null);
        return;
      }
      const rawPrice = candleSeries.coordinateToPrice?.(param.point.y);
      const timeScale = chart.timeScale();
      let timeSec: number | null = typeof param.time === 'number' ? Number(param.time) : null;
      if (timeSec === null) {
        const mapped = timeScale.coordinateToTime?.(param.point.x);
        if (typeof mapped === 'number') {
          timeSec = Number(mapped);
        } else if (candles.length > 0) {
          const lastTime = candles[candles.length - 1].time;
          const stepSec = TIMEFRAME_SECONDS[timeframe] || 14400;
          timeSec = lastTime + stepSec;
        }
      }
      const chartPoint =
        typeof rawPrice === 'number' && Number.isFinite(rawPrice) && timeSec !== null
          ? { time: timeSec, price: rawPrice }
          : null;
      void handleChartCoordinateClick(chartPoint, { x: param.point.x, y: param.point.y });
    };
    chart.subscribeClick?.(handleChartClick);

    const handleResize = () => {
      if (container && chartInstanceRef.current) {
        chartInstanceRef.current.applyOptions({
          width: container.clientWidth,
          height: computeChartHeight(),
        });
      }
    };
    const resizeObserver = new ResizeObserver(() => handleResize());
    resizeObserver.observe(container);

    return () => {
      prevRangeRef.current = chart.timeScale().getVisibleLogicalRange();
      resizeObserver.disconnect();
      chart.unsubscribeCrosshairMove(handleCrosshair);
      chart.unsubscribeClick?.(handleChartClick);
      try {
        candleSeries.detachPrimitive?.(drawingsPrimitive);
      } catch {
        // ignore
      }
      clearPriceLines();
      try {
        chart.remove();
      } catch {
        // ignore
      }
      chartInstanceRef.current = null;
      candleSeriesRef.current = null;
    };
  }, [
    chartContainerEl,
    candles,
    serverSeries,
    serverPivots,
    structureData,
    activePositions,
    latestAiProposal,
    activeOscillatorList,
    enabledCustomPanesCount,
    activeConfig,
    isFullscreen,
    height,
    palette,
    symbol,
    timeframe,
    clearPriceLines,
    drawingsPrimitive,
    handleChartCoordinateClick,
  ]);

  useEffect(() => {
    const series = candleSeriesRef.current;
    if (!series) return;
    draftLinesRef.current = renderDraftOrderLines(series, draftOrderOverlay, palette);
    return () => {
      for (const pl of draftLinesRef.current) {
        try {
          series.removePriceLine(pl);
        } catch {
          // ignore
        }
      }
      draftLinesRef.current = [];
    };
  }, [draftOrderOverlay, palette, candles, activeConfig, chartContainerEl]);

  const displaySymbols = useMemo(() => {
    const norm = symbol.toUpperCase();
    return POPULAR_SYMBOLS.includes(norm) ? POPULAR_SYMBOLS : [norm, ...POPULAR_SYMBOLS];
  }, [symbol]);

  const latestCandle = candles.length > 0 ? candles[candles.length - 1] : null;
  const activeHud: HudData | null =
    hoveredHud ||
    (latestCandle
      ? {
          timeStr: new Date(latestCandle.time * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
          open: latestCandle.open,
          high: latestCandle.high,
          low: latestCandle.low,
          close: latestCandle.close,
          volume: latestCandle.volume || 0,
          changePct: latestCandle.open > 0 ? ((latestCandle.close - latestCandle.open) / latestCandle.open) * 100 : 0,
          indicators: serverIndicatorSummary.map((s) => ({
            name: s.name ?? s.label ?? s.id ?? 'IND',
            value: s.value,
            color: s.signal === 'bullish' ? palette.upColor : s.signal === 'bearish' ? palette.downColor : undefined,
          })),
        }
      : null);

  const handleSelectTimeframe = (tf: string) =>
    saveChartWorkspaceConfig(symbol, { ...activeConfig, timeframe: tf }, isSymbolPinned ? 'symbol' : 'global');
  const handleToggleVisionSync = () =>
    saveChartWorkspaceConfig(
      symbol,
      { ...activeConfig, vision_sync_enabled: !activeConfig.vision_sync_enabled },
      isSymbolPinned ? 'symbol' : 'global'
    );

  const commitOscillatorSlots = (nextCount: 1 | 2 | 3, nextSlots: string[]) => {
    const nextOsc = structuredClone(activeConfig.oscillators);
    const activeSlice = nextSlots.slice(0, nextCount - 1);
    for (const id of activeSlice) {
      if (id === 'volume') nextOsc.volume.enabled = true;
      else if (id === 'rsi') nextOsc.rsi.enabled = true;
      else if (id === 'macd') nextOsc.macd.enabled = true;
      else if (id === 'stochastic') nextOsc.stochastic.enabled = true;
      else if (id === 'adx') nextOsc.adx.enabled = true;
      else if (id === 'atr') nextOsc.atr.enabled = true;
      else if (id === 'cvd') nextOsc.cvd_volatility.enabled = true;
    }
    void saveChartWorkspaceConfig(
      symbol,
      {
        ...activeConfig,
        preset_id: 'custom',
        pane_count: nextCount,
        pane_oscillators: activeSlice,
        oscillators: nextOsc,
      },
      isSymbolPinned ? 'symbol' : 'global'
    );
  };

  const handleChangePaneCount = (nextCount: 1 | 2 | 3) => {
    const slot0 = paneOscillatorSelections[0];
    const slot1 = paneOscillatorSelections[1] || (slot0 === 'rsi' ? 'macd' : 'rsi');
    commitOscillatorSlots(nextCount, [slot0, slot1]);
  };

  const handleChangePaneOscillator = (slotIdx: 0 | 1, oscId: OscillatorPaneId) => {
    const updated = [...paneOscillatorSelections];
    while (updated.length < 2) {
      updated.push(updated[0] === 'rsi' ? 'macd' : 'rsi');
    }
    updated[slotIdx] = oscId;
    commitOscillatorSlots(paneCount, updated);
  };

  const normalChartHeight = height + (activeOscillatorList.length + enabledCustomPanesCount) * 115;
  const isDrawBarVisible = showDrawBar || drawings.drawings.length > 0;

  return (
    <section
      className={`ws-surface ${className ?? ''}`.trim()}
      style={{
        display: 'flex',
        flexDirection: 'column',
        position: isFullscreen ? 'fixed' : 'relative',
        inset: isFullscreen ? 0 : undefined,
        width: isFullscreen ? '100vw' : undefined,
        height: isFullscreen ? '100vh' : undefined,
        borderRadius: isFullscreen ? 0 : undefined,
        border: isFullscreen ? 'none' : undefined,
        zIndex: isFullscreen ? 9999 : undefined,
        overflow: 'hidden',
        boxSizing: 'border-box',
      }}
    >
      <ChartControlsToolbar
        symbol={symbol}
        displaySymbols={displaySymbols}
        lastPrice={lastPrice}
        spreadPips={spreadPips}
        source={source}
        timeframe={timeframe}
        loading={loading}
        activeConfig={activeConfig}
        isSymbolPinned={isSymbolPinned}
        isStudioOpen={isStudioOpen}
        isFullscreen={isFullscreen}
        isDrawBarVisible={isDrawBarVisible}
        drawingCount={drawings.drawings.length}
        activeIndicatorsCount={activeIndicatorsCount}
        paneControls={
          <ChartPaneControlsBar
            paneCount={paneCount}
            paneOscillators={paneOscillatorSelections}
            onChangePaneCount={handleChangePaneCount}
            onChangePaneOscillator={handleChangePaneOscillator}
          />
        }
        onSelectSymbol={handleSelectSymbol}
        onSelectTimeframe={handleSelectTimeframe}
        onRefresh={() => loadData()}
        onApplyPreset={(pId) => applyChartPreset(symbol, pId, isSymbolPinned ? 'symbol' : 'global')}
        onOpenStudio={() => setIsStudioOpen(true)}
        onToggleVisionSync={handleToggleVisionSync}
        onToggleFullscreen={() => setIsFullscreen((v) => !v)}
        onToggleDrawBar={() => setShowDrawBar((v) => !v)}
      />
      {isDrawBarVisible && (
        <DrawingToolbar
          activeTool={drawings.activeTool}
          onSelectTool={drawings.handleSelectTool}
          selectedDrawingId={drawings.selectedDrawingId}
          draftPointCount={drawings.draftPoints.length}
          drawingCount={drawings.drawings.length}
          textDraftLabel={drawings.textDraftLabel}
          onTextDraftLabelChange={drawings.setTextDraftLabel}
          onDeleteSelected={() => void drawings.handleDeleteSelected()}
          onClearAll={() => void drawings.handleClearAll()}
          busy={drawings.busy}
        />
      )}
      {drawings.drawingError && (
        <div
          role="status"
          style={{
            padding: '6px 14px',
            fontSize: '11px',
            color: 'var(--color-loss)',
            background: 'var(--color-loss-bg)',
            borderBottom: '1px solid var(--color-loss-border)',
            flexShrink: 0,
          }}
        >
          Drawing sync error: {drawings.drawingError}
        </div>
      )}
      <div
        style={{
          width: '100%',
          position: 'relative',
          overflow: 'hidden',
          background: palette.background,
          flex: isFullscreen ? 1 : undefined,
          minHeight: isFullscreen ? 0 : undefined,
          display: 'flex',
          flexDirection: 'column',
        }}
      >
        {!loading && (source === 'unavailable' || fetchError || candles.length === 0) && (
          <div
            role="alert"
            style={{
              padding: '10px 14px',
              background: 'var(--color-loss-bg)',
              borderBottom: '1px solid var(--color-loss-border)',
              color: 'var(--color-loss)',
              fontFamily: 'var(--font-mono)',
              fontSize: '11px',
              fontWeight: 700,
              letterSpacing: '0.04em',
              flexShrink: 0,
            }}
          >
            UNAVAILABLE — {fetchError ?? `No verified market candles for ${symbol} (${timeframe}).`}
          </div>
        )}
        <ChartHud activeHud={activeHud} symbol={symbol} timeframe={timeframe} palette={palette} isLight={isLight} />
        <div
          ref={setChartContainerEl}
          style={{
            width: '100%',
            height: isFullscreen ? '100%' : `${normalChartHeight}px`,
            flex: isFullscreen ? 1 : undefined,
            minHeight: isFullscreen ? '320px' : undefined,
            position: 'relative',
          }}
        />
      </div>
      <ChartStatusBar
        symbol={symbol}
        structureData={structureData}
        activePositions={activePositions}
        latestAiProposal={latestAiProposal}
      />
      <IndicatorStudioPopover isOpen={isStudioOpen} onClose={() => setIsStudioOpen(false)} symbol={symbol} />
    </section>
  );
};
