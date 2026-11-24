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
import { countActiveIndicators, type ClientCandle } from '../../lib/chartWorkspaceHelpers';
import { IndicatorStudioPopover } from './IndicatorStudioPopover';
import { POPULAR_SYMBOLS, type HudData, type HudItem } from './candlestick/chartUtils';
import { ChartControlsToolbar } from './candlestick/ChartControlsToolbar';
import { ChartHud } from './candlestick/ChartHud';
import { ChartStatusBar } from './candlestick/ChartStatusBar';
import { renderOverlaySeries } from './candlestick/renderOverlaySeries';
import { renderPriceLinesAndMarkers } from './candlestick/renderPriceLines';
import { renderOscillatorPanes, type OscillatorPaneId } from './candlestick/renderOscillatorPanes';
import { useChartWorkspaceData } from './candlestick/useChartWorkspaceData';

interface CandlestickChartProps {
  initialSymbol?: string;
  initialTimeframe?: string;
  height?: number;
  className?: string;
}

export const CandlestickChart: React.FC<CandlestickChartProps> = ({
  initialSymbol = 'EURUSD',
  initialTimeframe = 'H4',
  height = 520,
  className,
}) => {
  const [chartContainerEl, setChartContainerEl] = useState<HTMLDivElement | null>(null);
  const chartInstanceRef = useRef<IChartApi | null>(null);
  const candleSeriesRef = useRef<ISeriesApi<'Candlestick'> | null>(null);
  const priceLinesRef = useRef<Array<ReturnType<ISeriesApi<'Candlestick'>['createPriceLine']>>>([]);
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

  const activeOscillatorList = useMemo(() => {
    const list: OscillatorPaneId[] = [];
    const osc = activeConfig.oscillators;
    if (osc.volume?.enabled) list.push('volume');
    if (osc.rsi?.enabled) list.push('rsi');
    if (osc.macd?.enabled) list.push('macd');
    if (osc.stochastic?.enabled) list.push('stochastic');
    if (osc.adx?.enabled) list.push('adx');
    if (osc.atr?.enabled) list.push('atr');
    if (osc.cvd_volatility?.enabled) list.push('cvd');
    return list;
  }, [activeConfig.oscillators]);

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
    const totalChartHeight = isFullscreen
      ? Math.max(560, window.innerHeight - 190)
      : height + activeOscillatorList.length * 115;

    const prevRange = prevRangeRef.current;
    prevRangeRef.current = null;
    clearPriceLines();

    const chart = createChart(container, {
      width: container.clientWidth || 800,
      height: totalChartHeight,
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
      },
      0
    );
    candleSeriesRef.current = candleSeries;

    if (candles.length > 0) {
      candleSeries.setData(
        candles.map((c) => ({ time: c.time as Time, open: c.open, high: c.high, low: c.low, close: c.close }))
      );
    }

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

    const handleResize = () => {
      if (container && chartInstanceRef.current) {
        const newTotalHeight = isFullscreen
          ? Math.max(560, window.innerHeight - 190)
          : height + activeOscillatorList.length * 115;
        chartInstanceRef.current.applyOptions({ width: container.clientWidth, height: newTotalHeight });
      }
    };
    const resizeObserver = new ResizeObserver(() => handleResize());
    resizeObserver.observe(container);

    return () => {
      prevRangeRef.current = chart.timeScale().getVisibleLogicalRange();
      resizeObserver.disconnect();
      chart.unsubscribeCrosshairMove(handleCrosshair);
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
    activeConfig,
    isFullscreen,
    height,
    palette,
    symbol,
    timeframe,
    clearPriceLines,
  ]);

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

  const totalChartHeight = isFullscreen
    ? Math.max(560, window.innerHeight - 190)
    : height + activeOscillatorList.length * 115;

  return (
    <section
      className={`editorial-section ${className ?? ''}`.trim()}
      style={{
        display: 'flex',
        flexDirection: 'column',
        gap: '12px',
        background: 'var(--color-surface)',
        border: '1px solid var(--color-border)',
        borderRadius: '2px',
        padding: '16px',
        position: isFullscreen ? 'fixed' : 'relative',
        top: isFullscreen ? 0 : undefined,
        left: isFullscreen ? 0 : undefined,
        width: isFullscreen ? '100vw' : undefined,
        height: isFullscreen ? '100vh' : undefined,
        zIndex: isFullscreen ? 9999 : undefined,
        overflow: isFullscreen ? 'auto' : undefined,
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
        activeIndicatorsCount={activeIndicatorsCount}
        onSelectSymbol={handleSelectSymbol}
        onSelectTimeframe={handleSelectTimeframe}
        onRefresh={() => loadData()}
        onApplyPreset={(pId) => applyChartPreset(symbol, pId, isSymbolPinned ? 'symbol' : 'global')}
        onOpenStudio={() => setIsStudioOpen(true)}
        onToggleVisionSync={handleToggleVisionSync}
        onToggleFullscreen={() => setIsFullscreen((v) => !v)}
      />
      <div style={{ width: '100%', position: 'relative', borderRadius: '2px', overflow: 'hidden', background: palette.background }}>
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
            }}
          >
            UNAVAILABLE — {fetchError ?? `No verified market candles for ${symbol} (${timeframe}).`}
          </div>
        )}
        <ChartHud activeHud={activeHud} symbol={symbol} timeframe={timeframe} palette={palette} isLight={isLight} />
        <div ref={setChartContainerEl} style={{ width: '100%', height: `${totalChartHeight}px`, position: 'relative' }} />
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
