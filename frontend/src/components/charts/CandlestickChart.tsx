// ==============================================================================
// File: src/components/charts/CandlestickChart.tsx
// Description: Swiss Editorial & Liquid Glass v4.0 Multi-Pane Financial Charting
// Workstation with Bidirectional Symbol & Config Sync, Native v5 Multi-Pane
// Rendering, Instant Client-Side Indicator Math, and Zero-Flicker WebSocket Ticks.
// ==============================================================================

import React, { useEffect, useRef, useState, useMemo, useCallback } from 'react';
import {
  createChart,
  ColorType,
  CrosshairMode,
  CandlestickSeries,
  LineSeries,
  HistogramSeries,
  createSeriesMarkers,
  type IChartApi,
  type ISeriesApi,
  type Time,
  type MouseEventParams,
} from 'lightweight-charts';
import { api } from '../../lib/api';
import { useDashboardStore } from '../../store/dashboardStore';
import { getChartPalette } from '../../theme/tokens';
import type { ChartStructurePayload, MarketStructureResponse } from '../../types/openapi';
import {
  mergeRealtimeTickIntoCandles,
  countActiveIndicators,
  type ChartPivotPoints,
  type ClientCandle,
  type ServerIndicatorPoint,
} from '../../lib/chartWorkspaceHelpers';
import { IndicatorStudioPopover } from './IndicatorStudioPopover';
import {
  computeVisibleVolumeProfile,
  POPULAR_SYMBOLS,
  type HudData,
  type HudItem,
} from './candlestick/chartUtils';
import { ChartControlsToolbar } from './candlestick/ChartControlsToolbar';
import { ChartHud } from './candlestick/ChartHud';
import { ChartStatusBar } from './candlestick/ChartStatusBar';
import type {
  ActivePositionOverlay,
  AiProposalOverlay,
  IndicatorSummaryItem,
} from '../../types/ui';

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
  const chartContainerRef = useRef<HTMLDivElement>(null);
  const chartInstanceRef = useRef<IChartApi | null>(null);
  const candleSeriesRef = useRef<ISeriesApi<'Candlestick'> | null>(null);
  const priceLinesRef = useRef<Array<ReturnType<ISeriesApi<'Candlestick'>['createPriceLine']>>>([]);
  const candlesRef = useRef<ClientCandle[]>([]);

  const { theme } = useDashboardStore();
  const isLight = theme === 'light';
  const palette = useMemo(() => getChartPalette(isLight), [isLight]);

  // Store bindings
  const storeSelectedSymbol = useDashboardStore((s) => s.selectedSymbol);
  const setSelectedSymbol = useDashboardStore((s) => s.setSelectedSymbol);
  const chartConfigs = useDashboardStore((s) => s.chartConfigs);
  const loadChartConfigsFromServer = useDashboardStore((s) => s.loadChartConfigsFromServer);
  const saveChartWorkspaceConfig = useDashboardStore((s) => s.saveChartWorkspaceConfig);
  const applyChartPreset = useDashboardStore((s) => s.applyChartPreset);

  // Local state
  const [symbol, setSymbol] = useState<string>(initialSymbol);
  const [isStudioOpen, setIsStudioOpen] = useState<boolean>(false);
  const [isFullscreen, setIsFullscreen] = useState<boolean>(false);
  const [loading, setLoading] = useState<boolean>(true);
  const [lastPrice, setLastPrice] = useState<number | null>(null);
  const [spreadPips, setSpreadPips] = useState<number | null>(null);

  // Chart data state
  const [candles, setCandles] = useState<ClientCandle[]>([]);
  const [structureData, setStructureData] = useState<ChartStructurePayload | MarketStructureResponse | null>(null);
  const [activePositions, setActivePositions] = useState<ActivePositionOverlay[]>([]);
  const [latestAiProposal, setLatestAiProposal] = useState<AiProposalOverlay | null>(null);
  const [serverSeries, setServerSeries] = useState<Record<string, ServerIndicatorPoint[]>>({});
  const [serverPivots, setServerPivots] = useState<ChartPivotPoints | null>(null);
  const [serverIndicatorSummary, setServerIndicatorSummary] = useState<IndicatorSummaryItem[]>([]);
  const [source, setSource] = useState<string>('unavailable');
  const [fetchError, setFetchError] = useState<string | null>(null);
  const [hoveredHud, setHoveredHud] = useState<HudData | null>(null);

  // WebSocket tick feed
  const lastTick = useDashboardStore((s) => s.lastTickBySymbol[symbol]);

  // Load server configs once on mount
  useEffect(() => {
    loadChartConfigsFromServer();
  }, [loadChartConfigsFromServer]);

  // 1. Bidirectional Symbol Synchronization
  useEffect(() => {
    if (initialSymbol && initialSymbol !== symbol) {
      setSymbol(initialSymbol);
    }
  }, [initialSymbol, symbol]);

  useEffect(() => {
    if (storeSelectedSymbol && storeSelectedSymbol !== symbol) {
      setSymbol(storeSelectedSymbol);
    }
  }, [storeSelectedSymbol, symbol]);

  const handleSelectSymbol = useCallback((s: string) => {
    setSymbol(s);
    setSelectedSymbol(s);
  }, [setSelectedSymbol]);

  // Effective chart configuration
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

  // Active Oscillators List (determines sub-panes 1..K)
  const activeOscillatorList = useMemo(() => {
    const list: Array<'volume' | 'rsi' | 'macd' | 'stochastic' | 'adx' | 'atr' | 'cvd'> = [];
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

  // Escape key to exit fullscreen
  useEffect(() => {
    if (!isFullscreen) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setIsFullscreen(false);
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isFullscreen]);

  // Clear previous price lines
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

  // Fetch workspace or fallback candles
  const loadData = useCallback(async () => {
    setLoading(true);
    setFetchError(null);
    try {
      let fetchedCandles: ClientCandle[] = [];
      let fetchedSeries: Record<string, ServerIndicatorPoint[]> = {};
      let fetchedPivots: ChartPivotPoints | null = null;
      let fetchedStructure: typeof structureData = null;
      let fetchedPositions: ActivePositionOverlay[] = [];
      let fetchedAiProposal: AiProposalOverlay | null = null;
      let fetchedSummary: IndicatorSummaryItem[] = [];
      let detectedSource = 'unavailable';

      const mapSummaryObj = (rawSummary: Record<string, unknown> | undefined | null): IndicatorSummaryItem[] => {
        if (!rawSummary || typeof rawSummary !== 'object') return [];
        const items: IndicatorSummaryItem[] = [];
        for (const [k, v] of Object.entries(rawSummary)) {
          if (k === '_overall' || !v || typeof v !== 'object') continue;
          const obj = v as Record<string, unknown>;
          const latestVal = obj.latest;
          const displayVal =
            typeof latestVal === 'number' || typeof latestVal === 'string'
              ? latestVal
              : latestVal && typeof latestVal === 'object'
              ? Object.values(latestVal as Record<string, unknown>)
                  .map((n) => (typeof n === 'number' ? n.toFixed(2) : String(n ?? '')))
                  .join('/')
              : '—';
          items.push({
            id: k,
            name: typeof obj.name === 'string' ? obj.name : k,
            label: typeof obj.name === 'string' ? obj.name : k,
            value: displayVal,
            signal:
              obj.signal === 'bullish' || obj.signal === 'bearish' || obj.signal === 'neutral'
                ? obj.signal
                : undefined,
          });
        }
        return items;
      };

      let wsSucceeded = false;
      try {
        const wsRes = await api.marketChartWorkspace(symbol, timeframe, 250);
        if (wsRes && Array.isArray(wsRes.candles) && wsRes.candles.length > 0) {
          wsSucceeded = true;
          fetchedCandles = wsRes.candles.map((c) => ({
            time: c.time,
            open: c.open,
            high: c.high,
            low: c.low,
            close: c.close,
            volume: c.volume ?? 0,
          }));
          fetchedSeries = (wsRes.indicator_series || wsRes.indicators || {}) as Record<string, ServerIndicatorPoint[]>;
          fetchedPivots = (wsRes.pivot_points as ChartPivotPoints | null | undefined) ?? null;
          fetchedStructure = wsRes.structure || null;
          fetchedPositions = (wsRes.positions || wsRes.active_positions || []) as unknown as ActivePositionOverlay[];
          fetchedAiProposal = ((wsRes.ai_proposals?.[0] || wsRes.latest_ai_proposal) ?? null) as unknown as AiProposalOverlay | null;
          if (Array.isArray(wsRes.summary) && wsRes.summary.length > 0) {
            fetchedSummary = wsRes.summary as unknown as IndicatorSummaryItem[];
          } else {
            fetchedSummary = mapSummaryObj(wsRes.indicator_summary);
          }
          detectedSource = wsRes.source || (wsRes.is_synthetic ? 'synthetic_preview' : 'mt5');
          if (typeof wsRes.spread === 'number') {
            setSpreadPips(wsRes.spread);
          }
        }
      } catch {
        // Fallback to marketCandles + marketStructure below
      }

      if (!wsSucceeded) {
        const [cRes, sRes] = await Promise.all([
          api.marketCandles(symbol, timeframe, 250),
          api.marketStructure(symbol, timeframe).catch(() => null),
        ]);
        if (cRes && Array.isArray(cRes.candles) && cRes.candles.length > 0) {
          fetchedCandles = cRes.candles.map((c) => ({
            time: c.time,
            open: c.open,
            high: c.high,
            low: c.low,
            close: c.close,
            volume: c.volume ?? 0,
          }));
          detectedSource = cRes.source || (cRes.is_synthetic ? 'synthetic_preview' : 'database');
          const backendSpread = cRes.spread;
          if (typeof backendSpread === 'number') {
            setSpreadPips(backendSpread);
          }
        } else {
          setFetchError(`Market feed unavailable for ${symbol} (${timeframe}).`);
        }
        fetchedStructure = sRes;
      }

      if (fetchedCandles.length > 0) {
        const sorted = [...fetchedCandles].sort((a, b) => a.time - b.time);
        setCandles(sorted);
        candlesRef.current = sorted;
        const latest = sorted[sorted.length - 1];
        setLastPrice(latest.close);
      } else {
        setCandles([]);
        candlesRef.current = [];
        setLastPrice(null);
      }

      setServerSeries(fetchedSeries);
      setServerPivots(fetchedPivots);
      setStructureData(fetchedStructure);
      setActivePositions(fetchedPositions);
      setLatestAiProposal(fetchedAiProposal);
      setServerIndicatorSummary(fetchedSummary);
      setSource(detectedSource);
    } catch (err) {
      console.error('Failed to load chart data:', err);
      setCandles([]);
      candlesRef.current = [];
      setServerSeries({});
      setServerPivots(null);
      setServerIndicatorSummary([]);
      setLastPrice(null);
      setSource('unavailable');
      setFetchError(`Unable to load market workspace for ${symbol} (${timeframe}).`);
    } finally {
      setLoading(false);
    }
  }, [symbol, timeframe]);

  // Re-fetch data on symbol or timeframe change
  useEffect(() => {
    loadData();
  }, [symbol, timeframe, loadData]);

  // 4. Real-Time WebSocket Tick Updates (60fps Zero-Flicker)
  useEffect(() => {
    if (!lastTick || candlesRef.current.length === 0 || !candleSeriesRef.current) return;
    const tickObj = lastTick as { bid?: number; price?: number; spread?: number; timestamp: string };
    const tickPrice = typeof tickObj.bid === 'number' && tickObj.bid > 0
      ? tickObj.bid
      : typeof tickObj.price === 'number'
      ? tickObj.price
      : null;
    if (!tickPrice) return;

    const updatedCandles = mergeRealtimeTickIntoCandles(
      candlesRef.current,
      tickPrice,
      lastTick.timestamp,
      timeframe
    );
    candlesRef.current = updatedCandles;
    const lastCandle = updatedCandles[updatedCandles.length - 1];
    candleSeriesRef.current.update({
      time: lastCandle.time as Time,
      open: lastCandle.open,
      high: lastCandle.high,
      low: lastCandle.low,
      close: lastCandle.close,
    });
    setLastPrice(tickPrice);
    if (typeof lastTick.spread === 'number') {
      setSpreadPips(lastTick.spread);
    }
  }, [lastTick, timeframe]);

  // 3. Native Lightweight-Charts v5 Multi-Pane Rendering
  useEffect(() => {
    if (!chartContainerRef.current) return;

    const container = chartContainerRef.current;
    const totalChartHeight = isFullscreen
      ? Math.max(560, window.innerHeight - 190)
      : height + activeOscillatorList.length * 115;

    // Preserve previous visible logical range if chart was already active
    const prevRange = chartInstanceRef.current?.timeScale().getVisibleLogicalRange();

    // Cleanup previous chart instance
    clearPriceLines();
    if (chartInstanceRef.current) {
      try {
        chartInstanceRef.current.remove();
      } catch {
        // ignore
      }
      chartInstanceRef.current = null;
      candleSeriesRef.current = null;
    }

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
      grid: {
        vertLines: { color: palette.gridColor },
        horzLines: { color: palette.gridColor },
      },
      crosshair: {
        mode: CrosshairMode.Normal,
        vertLine: { color: palette.borderScale, width: 1, style: 3 },
        horzLine: { color: palette.borderScale, width: 1, style: 3 },
      },
      rightPriceScale: {
        borderColor: palette.borderScale,
        textColor: palette.textColor,
      },
      timeScale: {
        borderColor: palette.borderScale,
        timeVisible: true,
        secondsVisible: false,
      },
    });

    chartInstanceRef.current = chart;

    // --- Pane 0: Candlestick Series ---
    const candleSeries = chart.addSeries(CandlestickSeries, {
      upColor: palette.upColor,
      downColor: palette.downColor,
      borderVisible: false,
      wickUpColor: palette.upColor,
      wickDownColor: palette.downColor,
    }, 0);

    candleSeriesRef.current = candleSeries;

    if (candles.length > 0) {
      candleSeries.setData(
        candles.map((c) => ({
          time: c.time as Time,
          open: c.open,
          high: c.high,
          low: c.low,
          close: c.close,
        }))
      );
    }

    // --- Pane 0: Overlays ---
    const overlays = activeConfig.overlays;

    // EMA lines (Backend Rust/Polars SSOT)
    if (overlays.ema?.enabled && Array.isArray(overlays.ema.periods)) {
      for (const p of overlays.ema.periods) {
        const pts = serverSeries[`ema_${p}`];
        if (pts && pts.length > 0) {
          const color =
            p <= 9
              ? palette.ema9
              : p <= 20
              ? palette.ema20
              : p <= 21
              ? palette.ema21
              : p <= 50
              ? palette.ema50
              : p <= 100
              ? palette.ema100
              : palette.ema200;
          const s = chart.addSeries(LineSeries, { color, lineWidth: 1 }, 0);
          s.setData(pts.map((pt) => ({ time: pt.time as Time, value: pt.value })));
        }
      }
    }

    // SMA lines
    if (overlays.sma?.enabled && Array.isArray(overlays.sma.periods)) {
      for (const p of overlays.sma.periods) {
        const pts = serverSeries[`sma_${p}`];
        if (pts && pts.length > 0) {
          const color = p <= 20 ? palette.sma20 : p <= 50 ? palette.sma50 : palette.sma200;
          const s = chart.addSeries(LineSeries, { color, lineWidth: 1 }, 0);
          s.setData(pts.map((pt) => ({ time: pt.time as Time, value: pt.value })));
        }
      }
    }

    // WMA lines
    if (overlays.wma?.enabled && Array.isArray(overlays.wma.periods)) {
      for (const p of overlays.wma.periods) {
        const pts = serverSeries[`wma_${p}`];
        if (pts && pts.length > 0) {
          const s = chart.addSeries(LineSeries, { color: palette.wma20, lineWidth: 1 }, 0);
          s.setData(pts.map((pt) => ({ time: pt.time as Time, value: pt.value })));
        }
      }
    }

    // Bollinger Bands
    if (overlays.bollinger?.enabled) {
      if (serverSeries['bb_upper']) {
        const up = chart.addSeries(LineSeries, { color: palette.bbUpper, lineWidth: 1 }, 0);
        up.setData(serverSeries['bb_upper'].map((p) => ({ time: p.time as Time, value: p.value })));
      }
      if (serverSeries['bb_mid']) {
        const mid = chart.addSeries(LineSeries, { color: palette.bbMid, lineWidth: 1, lineStyle: 2 }, 0);
        mid.setData(serverSeries['bb_mid'].map((p) => ({ time: p.time as Time, value: p.value })));
      }
      if (serverSeries['bb_lower']) {
        const low = chart.addSeries(LineSeries, { color: palette.bbLower, lineWidth: 1 }, 0);
        low.setData(serverSeries['bb_lower'].map((p) => ({ time: p.time as Time, value: p.value })));
      }
    }

    // Keltner Channels
    if (overlays.keltner?.enabled) {
      if (serverSeries['kc_upper']) {
        const up = chart.addSeries(LineSeries, { color: palette.kcUpper, lineWidth: 1 }, 0);
        up.setData(serverSeries['kc_upper'].map((p) => ({ time: p.time as Time, value: p.value })));
      }
      if (serverSeries['kc_mid']) {
        const mid = chart.addSeries(LineSeries, { color: palette.kcMid, lineWidth: 1, lineStyle: 2 }, 0);
        mid.setData(serverSeries['kc_mid'].map((p) => ({ time: p.time as Time, value: p.value })));
      }
      if (serverSeries['kc_lower']) {
        const low = chart.addSeries(LineSeries, { color: palette.kcLower, lineWidth: 1 }, 0);
        low.setData(serverSeries['kc_lower'].map((p) => ({ time: p.time as Time, value: p.value })));
      }
    }

    // Donchian Channels
    if (overlays.donchian?.enabled) {
      if (serverSeries['dc_upper']) {
        const up = chart.addSeries(LineSeries, { color: palette.dcUpper, lineWidth: 1 }, 0);
        up.setData(serverSeries['dc_upper'].map((p) => ({ time: p.time as Time, value: p.value })));
      }
      if (serverSeries['dc_mid']) {
        const mid = chart.addSeries(LineSeries, { color: palette.dcMid, lineWidth: 1, lineStyle: 2 }, 0);
        mid.setData(serverSeries['dc_mid'].map((p) => ({ time: p.time as Time, value: p.value })));
      }
      if (serverSeries['dc_lower']) {
        const low = chart.addSeries(LineSeries, { color: palette.dcLower, lineWidth: 1 }, 0);
        low.setData(serverSeries['dc_lower'].map((p) => ({ time: p.time as Time, value: p.value })));
      }
    }

    // VWAP
    if (overlays.vwap?.enabled && serverSeries['vwap']) {
      const vwapSeries = chart.addSeries(LineSeries, { color: palette.vwapColor, lineWidth: 2 }, 0);
      vwapSeries.setData(serverSeries['vwap'].map((p) => ({ time: p.time as Time, value: p.value })));
    }

    // Supertrend (Split Bull green vs Bear red honestly using backend direction flag)
    if (overlays.supertrend?.enabled && serverSeries['supertrend'] && serverSeries['supertrend'].length > 0) {
      const bullData: Array<{ time: Time; value?: number }> = [];
      const bearData: Array<{ time: Time; value?: number }> = [];
      for (const pt of serverSeries['supertrend']) {
        const isBull = (pt.direction ?? 1) >= 0;
        if (isBull) {
          bullData.push({ time: pt.time as Time, value: pt.value });
          bearData.push({ time: pt.time as Time });
        } else {
          bullData.push({ time: pt.time as Time });
          bearData.push({ time: pt.time as Time, value: pt.value });
        }
      }
      if (bullData.some((d) => d.value !== undefined)) {
        const stBull = chart.addSeries(LineSeries, { color: palette.supertrendBull, lineWidth: 2 }, 0);
        stBull.setData(bullData);
      }
      if (bearData.some((d) => d.value !== undefined)) {
        const stBear = chart.addSeries(LineSeries, { color: palette.supertrendBear, lineWidth: 2 }, 0);
        stBear.setData(bearData);
      }
    }

    // Ichimoku Cloud
    if (overlays.ichimoku?.enabled) {
      if (serverSeries['ichimoku_tenkan']) {
        const s = chart.addSeries(LineSeries, { color: palette.ichimokuTenkan, lineWidth: 1 }, 0);
        s.setData(serverSeries['ichimoku_tenkan'].map((p) => ({ time: p.time as Time, value: p.value })));
      }
      if (serverSeries['ichimoku_kijun']) {
        const s = chart.addSeries(LineSeries, { color: palette.ichimokuKijun, lineWidth: 1 }, 0);
        s.setData(serverSeries['ichimoku_kijun'].map((p) => ({ time: p.time as Time, value: p.value })));
      }
      if (serverSeries['ichimoku_senkou_a']) {
        const s = chart.addSeries(LineSeries, { color: palette.ichimokuSenkouA, lineWidth: 1, lineStyle: 2 }, 0);
        s.setData(serverSeries['ichimoku_senkou_a'].map((p) => ({ time: p.time as Time, value: p.value })));
      }
      if (serverSeries['ichimoku_senkou_b']) {
        const s = chart.addSeries(LineSeries, { color: palette.ichimokuSenkouB, lineWidth: 1, lineStyle: 2 }, 0);
        s.setData(serverSeries['ichimoku_senkou_b'].map((p) => ({ time: p.time as Time, value: p.value })));
      }
    }

    // --- Pane 0: Price Lines & Markers ---
    // Pivot Points (Backend SSOT pivot_points)
    if (overlays.pivot_points?.enabled && serverPivots) {
      const p = serverPivots.pivot;
      const r1 = serverPivots.r1;
      const s1 = serverPivots.s1;
      const r2 = serverPivots.r2;
      const s2 = serverPivots.s2;

      if (typeof p === 'number') {
        priceLinesRef.current.push(
          candleSeries.createPriceLine({ price: p, color: palette.pivotP, lineWidth: 1, lineStyle: 2, title: 'Pivot P' })
        );
      }
      if (typeof r1 === 'number') {
        priceLinesRef.current.push(
          candleSeries.createPriceLine({ price: r1, color: palette.pivotR, lineWidth: 1, lineStyle: 2, title: 'Pivot R1' })
        );
      }
      if (typeof s1 === 'number') {
        priceLinesRef.current.push(
          candleSeries.createPriceLine({ price: s1, color: palette.pivotS, lineWidth: 1, lineStyle: 2, title: 'Pivot S1' })
        );
      }
      if (typeof r2 === 'number') {
        priceLinesRef.current.push(
          candleSeries.createPriceLine({ price: r2, color: palette.pivotR, lineWidth: 1, lineStyle: 3, title: 'Pivot R2' })
        );
      }
      if (typeof s2 === 'number') {
        priceLinesRef.current.push(
          candleSeries.createPriceLine({ price: s2, color: palette.pivotS, lineWidth: 1, lineStyle: 3, title: 'Pivot S2' })
        );
      }
    }

    // SMC Order Blocks
    if (overlays.smc_order_blocks && structureData?.order_blocks) {
      for (const ob of structureData.order_blocks.slice(0, 4)) {
        const isBullish = (ob.direction || ob.type)?.toLowerCase() === 'bullish';
        const color = isBullish ? palette.obBull : palette.obBear;
        const high = ob.price_high ?? ob.top;
        const low = ob.price_low ?? ob.bottom;
        if (typeof high === 'number' && typeof low === 'number') {
          priceLinesRef.current.push(
            candleSeries.createPriceLine({
              price: high,
              color,
              lineWidth: 1,
              lineStyle: 2,
              title: `OB High (${isBullish ? 'Bull' : 'Bear'})`,
            }),
            candleSeries.createPriceLine({
              price: low,
              color,
              lineWidth: 1,
              lineStyle: 2,
              title: 'OB Low',
            })
          );
        }
      }
    }

    // SMC Fair Value Gaps
    if (overlays.smc_fvg && structureData?.fair_value_gaps) {
      for (const fvg of structureData.fair_value_gaps.slice(0, 3)) {
        const isBullish = (fvg.direction || fvg.type)?.toLowerCase() === 'bullish';
        const color = isBullish ? palette.fvgBull : palette.fvgBear;
        const high = fvg.gap_high ?? fvg.top_price ?? fvg.top;
        const low = fvg.gap_low ?? fvg.bottom_price ?? fvg.bottom;
        if (typeof high === 'number' && typeof low === 'number') {
          priceLinesRef.current.push(
            candleSeries.createPriceLine({
              price: high,
              color,
              lineWidth: 1,
              lineStyle: 3,
              title: 'FVG High',
            }),
            candleSeries.createPriceLine({
              price: low,
              color,
              lineWidth: 1,
              lineStyle: 3,
              title: 'FVG Low',
            })
          );
        }
      }
    }

    // SMC Liquidity Pools
    if (overlays.smc_liquidity && structureData?.liquidity_pools) {
      for (const pool of structureData.liquidity_pools.slice(0, 3)) {
        if (typeof pool.price === 'number') {
          priceLinesRef.current.push(
            candleSeries.createPriceLine({
              price: pool.price,
              color: palette.eqPoolColor,
              lineWidth: 1,
              lineStyle: 2,
              title: `Liq Pool (${pool.type || 'EQ'})`,
            })
          );
        }
      }
    }

    // SMC Structure Breaks (Markers)
    if (overlays.smc_bos && (structureData?.structure_breaks || structureData?.breaks)) {
      const breaks = structureData.structure_breaks || structureData.breaks || [];
      const markers: Array<{
        time: Time;
        position: 'belowBar' | 'aboveBar';
        color: string;
        shape: 'arrowUp' | 'arrowDown';
        text: string;
      }> = [];
      for (const sb of breaks.slice(-8)) {
        if (sb.time) {
          const isBull = (sb.direction || '').toLowerCase() === 'bullish';
          markers.push({
            time: sb.time as Time,
            position: isBull ? 'belowBar' : 'aboveBar',
            color: sb.type === 'CHoCH' ? palette.chochColor : palette.bosColor,
            shape: isBull ? 'arrowUp' : 'arrowDown',
            text: `${sb.type || 'BOS'} (${sb.direction || ''})`,
          });
        }
      }
      if (markers.length > 0) {
        try {
          createSeriesMarkers(candleSeries, markers);
        } catch {
          // fallback if marker timestamps outside loaded bars
        }
      }
    }

    // Volume Profile POC / VAH / VAL
    if (overlays.volume_profile) {
      const vp = structureData?.volume_profile || computeVisibleVolumeProfile(candles);
      if (vp && typeof vp.poc === 'number') {
        priceLinesRef.current.push(
          candleSeries.createPriceLine({
            price: vp.poc,
            color: palette.pocColor,
            lineWidth: 2,
            lineStyle: 0,
            title: 'VP POC',
          }),
          candleSeries.createPriceLine({
            price: vp.vah,
            color: palette.vahValColor,
            lineWidth: 1,
            lineStyle: 2,
            title: 'VP VAH',
          }),
          candleSeries.createPriceLine({
            price: vp.val,
            color: palette.vahValColor,
            lineWidth: 1,
            lineStyle: 2,
            title: 'VP VAL',
          })
        );
      }
    }

    // TimesFM Forecast Cone
    const conePriceAnchor = candles.length > 0 ? candles[candles.length - 1].close : null;
    if (overlays.timesfm_cone && structureData?.timesfm_cone && conePriceAnchor) {
      const cone = structureData.timesfm_cone;
      const q = cone.quantiles;
      const drift = cone.drift || 0.0;
      const q10Val = q?.q10?.[q.q10.length - 1] ?? conePriceAnchor * (1 + drift - 0.004);
      const q50Val = q?.q50?.[q.q50.length - 1] ?? conePriceAnchor * (1 + drift);
      const q90Val = q?.q90?.[q.q90.length - 1] ?? conePriceAnchor * (1 + drift + 0.004);

      priceLinesRef.current.push(
        candleSeries.createPriceLine({
          price: q50Val,
          color: palette.timesfmMedian,
          lineWidth: 2,
          lineStyle: 1,
          title: 'TimesFM q50',
        }),
        candleSeries.createPriceLine({
          price: q90Val,
          color: palette.timesfmCone,
          lineWidth: 1,
          lineStyle: 2,
          title: 'TimesFM q90',
        }),
        candleSeries.createPriceLine({
          price: q10Val,
          color: palette.timesfmCone,
          lineWidth: 1,
          lineStyle: 2,
          title: 'TimesFM q10',
        })
      );
    }

    // Active Positions
    if (overlays.show_positions && activePositions && activePositions.length > 0) {
      for (const pos of activePositions) {
        if (pos.symbol.toUpperCase() === symbol.toUpperCase() && typeof pos.entry_price === 'number') {
          priceLinesRef.current.push(
            candleSeries.createPriceLine({
              price: pos.entry_price,
              color: palette.posEntry,
              lineWidth: 2,
              lineStyle: 0,
              title: `POS #${pos.ticket ?? pos.id} ${pos.direction.toUpperCase()}`,
            })
          );
          if (typeof pos.sl === 'number' && pos.sl > 0) {
            priceLinesRef.current.push(
              candleSeries.createPriceLine({
                price: pos.sl,
                color: palette.posSl,
                lineWidth: 1,
                lineStyle: 2,
                title: `SL #${pos.ticket ?? pos.id}`,
              })
            );
          }
          if (typeof pos.tp === 'number' && pos.tp > 0) {
            priceLinesRef.current.push(
              candleSeries.createPriceLine({
                price: pos.tp,
                color: palette.posTp,
                lineWidth: 1,
                lineStyle: 2,
                title: `TP #${pos.ticket ?? pos.id}`,
              })
            );
          }
        }
      }
    }

    // AI Proposals
    if (overlays.show_ai_proposals && latestAiProposal) {
      if (
        latestAiProposal.symbol.toUpperCase() === symbol.toUpperCase() &&
        typeof latestAiProposal.entry_price === 'number'
      ) {
        const confStr = latestAiProposal.confidence ? ` (${(latestAiProposal.confidence * 100).toFixed(0)}%)` : '';
        priceLinesRef.current.push(
          candleSeries.createPriceLine({
            price: latestAiProposal.entry_price,
            color: palette.aiEntry,
            lineWidth: 2,
            lineStyle: 1,
            title: `AI ${latestAiProposal.decision.toUpperCase()}${confStr}`,
          })
        );
        if (typeof latestAiProposal.sl === 'number' && latestAiProposal.sl > 0) {
          priceLinesRef.current.push(
            candleSeries.createPriceLine({
              price: latestAiProposal.sl,
              color: palette.aiSl,
              lineWidth: 1,
              lineStyle: 2,
              title: 'AI SL',
            })
          );
        }
        if (typeof latestAiProposal.tp === 'number' && latestAiProposal.tp > 0) {
          priceLinesRef.current.push(
            candleSeries.createPriceLine({
              price: latestAiProposal.tp,
              color: palette.aiTp,
              lineWidth: 1,
              lineStyle: 2,
              title: 'AI TP',
            })
          );
        }
      }
    }

    // --- Panes 1..K: Synchronized Oscillators ---
    let currentPaneIndex = 1;

    for (const oscName of activeOscillatorList) {
      const paneIdx = currentPaneIndex++;

      if (oscName === 'volume') {
        const volSeries = chart.addSeries(
          HistogramSeries,
          {
            priceFormat: { type: 'volume' },
            priceScaleId: `vol_scale_${paneIdx}`,
          },
          paneIdx
        );
        if (serverSeries['volume']) {
          volSeries.setData(
            serverSeries['volume'].map((p) => ({
              time: p.time as Time,
              value: p.value,
              color: p.bullish === false ? palette.volDown : (p.color || palette.volUp),
            }))
          );
        }
        if (serverSeries['volume_ma'] && serverSeries['volume_ma'].length > 0) {
          const maSeries = chart.addSeries(
            LineSeries,
            {
              color: palette.volMa,
              lineWidth: 1,
              priceScaleId: `vol_scale_${paneIdx}`,
            },
            paneIdx
          );
          maSeries.setData(
            serverSeries['volume_ma'].map((p) => ({
              time: p.time as Time,
              value: p.value,
            }))
          );
        }
      } else if (oscName === 'rsi') {
        const rsiSeries = chart.addSeries(
          LineSeries,
          {
            color: palette.rsiLine,
            lineWidth: 2,
            priceScaleId: `rsi_scale_${paneIdx}`,
          },
          paneIdx
        );
        if (serverSeries['rsi']) {
          rsiSeries.setData(
            serverSeries['rsi'].map((p) => ({
              time: p.time as Time,
              value: p.value,
            }))
          );
        }
        const ob = activeConfig.oscillators.rsi.overbought || 70;
        const os = activeConfig.oscillators.rsi.oversold || 30;
        rsiSeries.createPriceLine({ price: ob, color: palette.rsiBand, lineWidth: 1, lineStyle: 2, title: `OB ${ob}` });
        rsiSeries.createPriceLine({ price: 50, color: palette.borderScale, lineWidth: 1, lineStyle: 3, title: '50' });
        rsiSeries.createPriceLine({ price: os, color: palette.rsiBand, lineWidth: 1, lineStyle: 2, title: `OS ${os}` });
      } else if (oscName === 'macd') {
        const histSeries = chart.addSeries(
          HistogramSeries,
          {
            priceScaleId: `macd_scale_${paneIdx}`,
          },
          paneIdx
        );
        if (serverSeries['macd_hist']) {
          histSeries.setData(
            serverSeries['macd_hist'].map((p) => ({
              time: p.time as Time,
              value: p.value,
              color: p.value >= 0 ? palette.macdHistBull : palette.macdHistBear,
            }))
          );
        }
        const macdLine = chart.addSeries(
          LineSeries,
          {
            color: palette.macdLine,
            lineWidth: 2,
            priceScaleId: `macd_scale_${paneIdx}`,
          },
          paneIdx
        );
        if (serverSeries['macd_line']) {
          macdLine.setData(
            serverSeries['macd_line'].map((p) => ({
              time: p.time as Time,
              value: p.value,
            }))
          );
        }
        const sigLine = chart.addSeries(
          LineSeries,
          {
            color: palette.macdSignal,
            lineWidth: 1,
            priceScaleId: `macd_scale_${paneIdx}`,
          },
          paneIdx
        );
        if (serverSeries['macd_signal']) {
          sigLine.setData(
            serverSeries['macd_signal'].map((p) => ({
              time: p.time as Time,
              value: p.value,
            }))
          );
        }
        histSeries.createPriceLine({ price: 0, color: palette.borderScale, lineWidth: 1, lineStyle: 3 });
      } else if (oscName === 'stochastic') {
        const kSeries = chart.addSeries(
          LineSeries,
          {
            color: palette.stochK,
            lineWidth: 2,
            priceScaleId: `stoch_scale_${paneIdx}`,
          },
          paneIdx
        );
        if (serverSeries['stoch_k']) {
          kSeries.setData(
            serverSeries['stoch_k'].map((p) => ({
              time: p.time as Time,
              value: p.value,
            }))
          );
        }
        const dSeries = chart.addSeries(
          LineSeries,
          {
            color: palette.stochD,
            lineWidth: 1,
            priceScaleId: `stoch_scale_${paneIdx}`,
          },
          paneIdx
        );
        if (serverSeries['stoch_d']) {
          dSeries.setData(
            serverSeries['stoch_d'].map((p) => ({
              time: p.time as Time,
              value: p.value,
            }))
          );
        }
        kSeries.createPriceLine({ price: 80, color: palette.borderScale, lineWidth: 1, lineStyle: 2, title: '80' });
        kSeries.createPriceLine({ price: 20, color: palette.borderScale, lineWidth: 1, lineStyle: 2, title: '20' });
      } else if (oscName === 'adx') {
        const adxSeries = chart.addSeries(
          LineSeries,
          {
            color: palette.adxLine,
            lineWidth: 2,
            priceScaleId: `adx_scale_${paneIdx}`,
          },
          paneIdx
        );
        if (serverSeries['adx']) {
          adxSeries.setData(
            serverSeries['adx'].map((p) => ({
              time: p.time as Time,
              value: p.value,
            }))
          );
        }
        const pDi = chart.addSeries(
          LineSeries,
          {
            color: palette.plusDi,
            lineWidth: 1,
            priceScaleId: `adx_scale_${paneIdx}`,
          },
          paneIdx
        );
        if (serverSeries['plus_di']) {
          pDi.setData(
            serverSeries['plus_di'].map((p) => ({
              time: p.time as Time,
              value: p.value,
            }))
          );
        }
        const mDi = chart.addSeries(
          LineSeries,
          {
            color: palette.minusDi,
            lineWidth: 1,
            priceScaleId: `adx_scale_${paneIdx}`,
          },
          paneIdx
        );
        if (serverSeries['minus_di']) {
          mDi.setData(
            serverSeries['minus_di'].map((p) => ({
              time: p.time as Time,
              value: p.value,
            }))
          );
        }
        adxSeries.createPriceLine({ price: 25, color: palette.borderScale, lineWidth: 1, lineStyle: 2, title: '25' });
      } else if (oscName === 'atr') {
        const atrSeries = chart.addSeries(
          LineSeries,
          {
            color: palette.atrLine,
            lineWidth: 2,
            priceScaleId: `atr_scale_${paneIdx}`,
          },
          paneIdx
        );
        if (serverSeries['atr']) {
          atrSeries.setData(
            serverSeries['atr'].map((p) => ({
              time: p.time as Time,
              value: p.value,
            }))
          );
        }
      } else if (oscName === 'cvd') {
        const mode = activeConfig.oscillators.cvd_volatility?.mode || 'cvd';
        const key = mode === 'yz_vol' ? 'yz_vol' : mode === 'ac1' ? 'ac1' : 'cvd';
        const cvdSeries = chart.addSeries(
          LineSeries,
          {
            color: mode === 'yz_vol' ? palette.yzVolLine : palette.cvdBull,
            lineWidth: 2,
            priceScaleId: `cvd_scale_${paneIdx}`,
          },
          paneIdx
        );
        if (serverSeries[key]) {
          cvdSeries.setData(
            serverSeries[key].map((p) => ({
              time: p.time as Time,
              value: p.value,
            }))
          );
        }
        if (mode === 'cvd' || mode === 'ac1') {
          cvdSeries.createPriceLine({ price: 0, color: palette.borderScale, lineWidth: 1, lineStyle: 3 });
        }
      }
    }

    // Configure pane stretch factors
    const panes = chart.panes();
    if (panes[0]) panes[0].setStretchFactor(3000);
    for (let i = 1; i < panes.length; i++) {
      panes[i]?.setStretchFactor(900);
    }

    // Restore or fit range
    if (prevRange) {
      try {
        chart.timeScale().setVisibleLogicalRange(prevRange);
      } catch {
        chart.timeScale().fitContent();
      }
    } else {
      chart.timeScale().fitContent();
    }

    // 5. Interactive Crosshair Legend HUD
    const handleCrosshair = (param: MouseEventParams<Time>) => {
      if (!param.time || !param.seriesData) {
        setHoveredHud(null);
        return;
      }

      const candleVal = param.seriesData.get(candleSeries as ISeriesApi<'Candlestick'>) as {
        open?: number;
        high: number;
        low: number;
        close: number;
      } | undefined;
      if (candleVal && typeof candleVal.open === 'number') {
        const barTime = param.time;
        const cMatch = candlesRef.current.find((c) => c.time === barTime);
        const vol = cMatch?.volume ?? 0;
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
          high: candleVal.high,
          low: candleVal.low,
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
        chartInstanceRef.current.applyOptions({
          width: container.clientWidth,
          height: newTotalHeight,
        });
      }
    };

    const resizeObserver = new ResizeObserver(() => handleResize());
    resizeObserver.observe(container);

    return () => {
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

  // Display symbol pills
  const displaySymbols = useMemo(() => {
    const norm = symbol.toUpperCase();
    if (POPULAR_SYMBOLS.includes(norm)) {
      return POPULAR_SYMBOLS;
    }
    return [norm, ...POPULAR_SYMBOLS];
  }, [symbol]);

  // Active HUD default fallback (when crosshair is idle)
  const latestCandle = candles.length > 0 ? candles[candles.length - 1] : null;
  const activeHud: HudData | null = hoveredHud || (latestCandle ? {
    timeStr: new Date(latestCandle.time * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
    open: latestCandle.open,
    high: latestCandle.high,
    low: latestCandle.low,
    close: latestCandle.close,
    volume: latestCandle.volume ?? 0,
    changePct: latestCandle.open > 0 ? ((latestCandle.close - latestCandle.open) / latestCandle.open) * 100 : 0,
    indicators: serverIndicatorSummary.map((s) => ({
      name: s.name ?? s.label ?? s.id ?? 'IND',
      value: s.value,
      color: s.signal === 'bullish' ? palette.upColor : s.signal === 'bearish' ? palette.downColor : undefined,
    })),
  } : null);

  // Timeframe selector handler
  const handleSelectTimeframe = (tf: string) => {
    saveChartWorkspaceConfig(
      symbol,
      { ...activeConfig, timeframe: tf },
      isSymbolPinned ? 'symbol' : 'global'
    );
  };

  // Toggle Vision Sync handler
  const handleToggleVisionSync = () => {
    saveChartWorkspaceConfig(
      symbol,
      { ...activeConfig, vision_sync_enabled: !activeConfig.vision_sync_enabled },
      isSymbolPinned ? 'symbol' : 'global'
    );
  };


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
      {/* Workstation Controls Toolbar */}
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
      {/* ==================================================================== */}
      {/* Chart Canvas & HUD Container                                         */}
      {/* ==================================================================== */}
      <div
        style={{
          width: '100%',
          position: 'relative',
          borderRadius: '2px',
          overflow: 'hidden',
          background: palette.background,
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
            }}
          >
            UNAVAILABLE — {fetchError ?? `No verified market candles for ${symbol} (${timeframe}).`}
          </div>
        )}
        {/* HUD Crosshair & Indicators Overlay */}
        <ChartHud
          activeHud={activeHud}
          symbol={symbol}
          timeframe={timeframe}
          palette={palette}
          isLight={isLight}
        />

        <div
          ref={chartContainerRef}
          style={{
            width: '100%',
            height: `${totalChartHeight}px`,
            position: 'relative',
          }}
        />
      </div>

      {/* Footer Status Bar: SMC Telemetry & Model Projections */}
      <ChartStatusBar
        symbol={symbol}
        structureData={structureData}
        activePositions={activePositions}
        latestAiProposal={latestAiProposal}
      />
      {/* Indicator Studio Popover */}
      <IndicatorStudioPopover
        isOpen={isStudioOpen}
        onClose={() => setIsStudioOpen(false)}
        symbol={symbol}
      />
    </section>
  );
};
