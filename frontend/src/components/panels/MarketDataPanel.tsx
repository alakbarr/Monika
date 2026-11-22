import React, { useState, useEffect, useCallback } from 'react';
import { useDashboardStore } from '../../store/dashboardStore';
import { fmt, pipMultiplier } from '../../lib/formatters';
import { api } from '../../lib/api';
import type {
  CalendarEventItem,
  FedWatchResponse,
  YieldsResponse,
  FearGreedResponse,
  SentimentCompositeResponse,
  MarketStructureResponse,
} from '../../types/openapi';
import { WatchlistVixRow } from './market_data/WatchlistVixRow';
import { TechnicalSmcCard } from './market_data/TechnicalSmcCard';
import { MacroCalendarBiasRow } from './market_data/MacroCalendarBiasRow';
import { SentimentYieldsRow } from './market_data/SentimentYieldsRow';
import { FedWatchCotRow } from './market_data/FedWatchCotRow';

const CandlestickChart = React.lazy(() =>
  import('../charts/CandlestickChart').then((m) => ({ default: m.CandlestickChart }))
);

const DEFAULT_SYMBOLS = [
  { symbol: 'XAUUSD', name: 'Gold Spot / US Dollar' },
  { symbol: 'EURUSD', name: 'Euro vs US Dollar' },
  { symbol: 'GBPUSD', name: 'British Pound vs USD' },
  { symbol: 'USDJPY', name: 'US Dollar vs Japanese Yen' },
  { symbol: 'BTCUSD', name: 'Bitcoin Spot Index' },
  { symbol: 'XTIUSD', name: 'WTI Crude Oil Spot' },
  { symbol: 'XBRUSD', name: 'Brent Crude Oil Spot' },
];

export const MarketDataPanel: React.FC = () => {
  const { vixHistory, brief, marketQuotes, selectedSymbol: storeSelectedSymbol, setSelectedSymbol: setStoreSelectedSymbol } = useDashboardStore();
  const selectedSymbol = storeSelectedSymbol || 'EURUSD';
  const [liveCalendar, setLiveCalendar] = useState<CalendarEventItem[]>([]);
  const [fedwatch, setFedwatch] = useState<FedWatchResponse | null>(null);
  const [yields, setYields] = useState<YieldsResponse | null>(null);
  const [fearGreed, setFearGreed] = useState<FearGreedResponse | null>(null);
  const [sentimentComp, setSentimentComp] = useState<SentimentCompositeResponse | null>(null);
  const [indicators, setIndicators] = useState<Record<string, unknown> | null>(null);
  const [structure, setStructure] = useState<MarketStructureResponse | null>(null);
  const [techLoading, setTechLoading] = useState(false);

  const handleSelectSymbol = useCallback(async (symbol: string) => {
    setStoreSelectedSymbol(symbol);
    setTechLoading(true);
    try {
      const [indRes, structRes] = await Promise.allSettled([
        api.marketIndicators(symbol, 'H1'),
        api.marketStructure(symbol, 'H4'),
      ]);
      if (indRes.status === 'fulfilled' && indRes.value?.indicators) {
        setIndicators(indRes.value.indicators);
      } else {
        setIndicators(null);
      }
      setStructure(structRes.status === 'fulfilled' ? structRes.value : null);
    } catch {
      // ignore
    } finally {
      setTechLoading(false);
    }
  }, [setStoreSelectedSymbol]);

  useEffect(() => {
    handleSelectSymbol(selectedSymbol);
  }, [selectedSymbol, handleSelectSymbol]);

  useEffect(() => {
    let mounted = true;
    const fetchData = async () => {
      try {
        const [calRes, fwRes, yRes, fgRes, scRes] = await Promise.allSettled([
          api.calendarUpcoming(),
          api.marketFedWatch(),
          api.marketYields(),
          api.marketFearGreed(),
          api.marketSentimentComposite(),
        ]);
        if (!mounted) return;
        if (calRes.status === 'fulfilled' && Array.isArray(calRes.value) && calRes.value.length > 0) setLiveCalendar(calRes.value);
        if (fwRes.status === 'fulfilled' && fwRes.value) setFedwatch(fwRes.value);
        if (yRes.status === 'fulfilled' && yRes.value) setYields(yRes.value);
        if (fgRes.status === 'fulfilled' && fgRes.value) setFearGreed(fgRes.value);
        if (scRes.status === 'fulfilled' && scRes.value) setSentimentComp(scRes.value);
      } catch {
        // ignore
      }
    };
    fetchData();
    const interval = setInterval(fetchData, 60_000);
    return () => {
      mounted = false;
      clearInterval(interval);
    };
  }, []);

  const watchlist = DEFAULT_SYMBOLS.map((item) => {
    const live = marketQuotes?.[item.symbol] as {
      price?: number;
      bid?: number;
      ask?: number;
      spread?: number;
      changePct?: number;
      change_pct?: number;
    } | undefined;
    if (!live || (!live.price && !live.bid)) {
      return { ...item, bid: null, ask: null, spread: null, chgPct: null, isFallback: true };
    }
    const bid = (live.bid ?? live.price ?? null) as number | null;
    const ask = (live.ask ?? live.price ?? null) as number | null;
    const rawDiff =
      ask != null && bid != null && ask >= bid ? ask - bid : live.spread != null && live.spread >= 0 ? live.spread : null;
    const spread = rawDiff != null ? Number((rawDiff * pipMultiplier(item.symbol)).toFixed(1)) : null;
    const chgPct = (live.changePct ?? live.change_pct ?? null) as number | null;
    return { ...item, bid, ask, spread, chgPct, isFallback: false };
  });

  const macroEvents = liveCalendar.length > 0
    ? liveCalendar.map((evt) => {
        let timeStr = 'Upcoming';
        if (evt.event_time) {
          const formatted = fmt.utc(evt.event_time);
          timeStr = formatted !== '—' ? formatted : 'Upcoming';
        }
        return {
          time: timeStr,
          currency: evt.currency || 'MACRO',
          event: evt.event_name,
          impact: (evt.impact || 'medium').toLowerCase(),
          forecast: evt.forecast || '—',
          previous: evt.previous || '—',
          actual: evt.actual,
          surprise: evt.surprise_score,
        };
      })
    : brief?.structured?.key_upcoming_risks && brief.structured.key_upcoming_risks.length > 0
      ? brief.structured.key_upcoming_risks.map((evt) => ({
          time: String(evt.time || 'Upcoming'),
          currency: 'MACRO',
          event: String(evt.event || ''),
          impact: String(evt.expected_impact || 'medium').toLowerCase(),
          forecast: '—',
          previous: '—',
          actual: null as string | null,
          surprise: null as number | null,
        }))
      : [];

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '20px', fontFamily: 'var(--font-precision)' }}>
      <div
        className="liquid-glass-panel swiss-crosshair"
        style={{
          padding: '16px 20px',
          display: 'flex',
          alignItems: 'flex-end',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: '12px',
        }}
      >
        <div>
          <div className="editorial-kicker">I. MACRO &amp; MULTI-ASSET TELEMETRY</div>
          <h2 style={{ fontFamily: 'var(--font-display)', fontSize: '24px', fontWeight: 400, color: 'var(--color-ink)' }}>
            Real-Time Market Structure &amp; Central Bank Surveillance
          </h2>
        </div>
        <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
          ACTIVE FOCUS: <strong style={{ color: 'var(--color-ink)' }}>{selectedSymbol}</strong>
        </div>
      </div>

      <WatchlistVixRow
        watchlist={watchlist}
        selectedSymbol={selectedSymbol}
        onSelectSymbol={handleSelectSymbol}
        vixHistory={vixHistory}
      />

      <React.Suspense
        fallback={
          <div style={{ padding: '40px', textAlign: 'center', color: 'var(--color-ink-muted)' }}>
            Loading Candlestick Chart Station...
          </div>
        }
      >
        <CandlestickChart initialSymbol={selectedSymbol || 'EURUSD'} initialTimeframe="H4" height={520} />
      </React.Suspense>

      {selectedSymbol && (
        <TechnicalSmcCard
          selectedSymbol={selectedSymbol}
          techLoading={techLoading}
          indicators={indicators}
          structure={structure}
        />
      )}

      <MacroCalendarBiasRow
        macroEvents={macroEvents}
        currencyBias={brief?.structured?.currency_bias as Record<string, string> | undefined}
        pricedInAssessment={brief?.structured?.priced_in_assessment}
        contrarianOpportunities={brief?.structured?.contrarian_opportunities}
      />

      <SentimentYieldsRow fearGreed={fearGreed} yields={yields} />

      <FedWatchCotRow fedwatch={fedwatch} sentimentComp={sentimentComp} />
    </div>
  );
};
