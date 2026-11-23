import { useCallback, useEffect, useRef, useState } from 'react';
import type { ISeriesApi, Time } from 'lightweight-charts';
import { api } from '../../../lib/api';
import {
  mergeRealtimeTickIntoCandles,
  type ChartPivotPoints,
  type ClientCandle,
  type ServerIndicatorPoint,
} from '../../../lib/chartWorkspaceHelpers';
import { useDashboardStore } from '../../../store/dashboardStore';
import type { ChartStructurePayload, MarketStructureResponse } from '../../../types/openapi';
import type { ActivePositionOverlay, AiProposalOverlay, IndicatorSummaryItem } from '../../../types/ui';

function mapSummaryObj(rawSummary: Record<string, unknown> | undefined | null): IndicatorSummaryItem[] {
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
      signal: obj.signal === 'bullish' || obj.signal === 'bearish' || obj.signal === 'neutral' ? obj.signal : undefined,
    });
  }
  return items;
}

export function useChartWorkspaceData(
  symbol: string,
  timeframe: string,
  candlesRef: React.MutableRefObject<ClientCandle[]>,
  candleSeriesRef: React.MutableRefObject<ISeriesApi<'Candlestick'> | null>
) {
  const [loading, setLoading] = useState<boolean>(true);
  const [lastPrice, setLastPrice] = useState<number | null>(null);
  const [spreadPips, setSpreadPips] = useState<number | null>(null);
  const [candles, setCandles] = useState<ClientCandle[]>([]);
  const [structureData, setStructureData] = useState<ChartStructurePayload | MarketStructureResponse | null>(null);
  const [activePositions, setActivePositions] = useState<ActivePositionOverlay[]>([]);
  const [latestAiProposal, setLatestAiProposal] = useState<AiProposalOverlay | null>(null);
  const [serverSeries, setServerSeries] = useState<Record<string, ServerIndicatorPoint[]>>({});
  const [serverPivots, setServerPivots] = useState<ChartPivotPoints | null>(null);
  const [serverIndicatorSummary, setServerIndicatorSummary] = useState<IndicatorSummaryItem[]>([]);
  const [source, setSource] = useState<string>('unavailable');
  const [fetchError, setFetchError] = useState<string | null>(null);

  const lastTick = useDashboardStore((s) => s.lastTickBySymbol[symbol]);

  const isMountedRef = useRef(true);
  useEffect(() => {
    isMountedRef.current = true;
    return () => {
      isMountedRef.current = false;
    };
  }, []);

  const loadData = useCallback(async () => {
    if (!isMountedRef.current) return;
    setLoading(true);
    setFetchError(null);
    try {
      let fetchedCandles: ClientCandle[] = [];
      let fetchedSeries: Record<string, ServerIndicatorPoint[]> = {};
      let fetchedPivots: ChartPivotPoints | null = null;
      let fetchedStructure: ChartStructurePayload | MarketStructureResponse | null = null;
      let fetchedPositions: ActivePositionOverlay[] = [];
      let fetchedAiProposal: AiProposalOverlay | null = null;
      let fetchedSummary: IndicatorSummaryItem[] = [];
      let detectedSource = 'unavailable';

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
          fetchedSummary =
            Array.isArray(wsRes.summary) && wsRes.summary.length > 0
              ? (wsRes.summary as unknown as IndicatorSummaryItem[])
              : mapSummaryObj(wsRes.indicator_summary);
          detectedSource = wsRes.source || (wsRes.is_synthetic ? 'synthetic_preview' : 'mt5');
          if (typeof wsRes.spread === 'number') setSpreadPips(wsRes.spread);
        }
      } catch {
        // Fallback below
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
          if (typeof cRes.spread === 'number') setSpreadPips(cRes.spread);
        } else {
          setFetchError(`Market feed unavailable for ${symbol} (${timeframe}).`);
        }
        fetchedStructure = sRes;
      }

      if (!isMountedRef.current) return;
      if (fetchedCandles.length > 0) {
        const sorted = [...fetchedCandles].sort((a, b) => a.time - b.time);
        setCandles(sorted);
        candlesRef.current = sorted;
        setLastPrice(sorted[sorted.length - 1].close);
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
      if (!isMountedRef.current) return;
      setCandles([]);
      candlesRef.current = [];
      setServerSeries({});
      setServerPivots(null);
      setServerIndicatorSummary([]);
      setLastPrice(null);
      setSource('unavailable');
      setFetchError(`Unable to load market workspace for ${symbol} (${timeframe}).`);
    } finally {
      if (isMountedRef.current) setLoading(false);
    }
  }, [symbol, timeframe, candlesRef]);

  useEffect(() => {
    loadData();
  }, [symbol, timeframe, loadData]);

  useEffect(() => {
    if (!lastTick || candlesRef.current.length === 0 || !candleSeriesRef.current) return;
    const tickObj = lastTick as { bid?: number; price?: number; spread?: number; timestamp: string };
    const tickPrice =
      typeof tickObj.bid === 'number' && tickObj.bid > 0
        ? tickObj.bid
        : typeof tickObj.price === 'number'
        ? tickObj.price
        : null;
    if (!tickPrice) return;

    const updatedCandles = mergeRealtimeTickIntoCandles(candlesRef.current, tickPrice, lastTick.timestamp, timeframe);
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
    if (typeof lastTick.spread === 'number') setSpreadPips(lastTick.spread);
  }, [lastTick, timeframe, candlesRef, candleSeriesRef]);

  return {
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
  };
}
