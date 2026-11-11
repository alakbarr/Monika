import React, { useState, useEffect, useCallback } from 'react';
import { Card } from '../ui/Card';
import { Badge } from '../ui/Badge';
import { VixSparkline } from '../charts/VixSparkline';
const CandlestickChart = React.lazy(() =>
  import('../charts/CandlestickChart').then((m) => ({ default: m.CandlestickChart }))
);
import { useDashboardStore } from '../../store/dashboardStore';
import { fmt, vixSentiment } from '../../lib/formatters';
import { api } from '../../lib/api';
import type {
  CalendarEventItem,
  FedWatchResponse,
  YieldsResponse,
  FearGreedResponse,
  SentimentCompositeResponse,
} from '../../types/api';
import { TrendingUp, TrendingDown, Minus } from 'lucide-react';

const BIAS_ICON: Record<string, React.ReactNode> = {
  bullish: <TrendingUp size={18} color="var(--color-profit)" />,
  bearish: <TrendingDown size={18} color="var(--color-loss)" />,
  neutral: <Minus size={18} color="var(--color-ink-muted)" />,
};

const BIAS_COLOR: Record<string, string> = {
  bullish: 'var(--color-profit)',
  bearish: 'var(--color-loss)',
  neutral: 'var(--color-ink-muted)',
};

// Default high-liquidity watchlist symbols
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

  // Technical Indicators & SMC Structure State (FASE 3B)
  const [indicators, setIndicators] = useState<Record<string, any> | null>(null);
  const [structure, setStructure] = useState<import('../../types/api').MarketStructureResponse | null>(null);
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
      if (structRes.status === 'fulfilled') {
        setStructure(structRes.value);
      } else {
        setStructure(null);
      }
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
        if (calRes.status === 'fulfilled' && Array.isArray(calRes.value) && calRes.value.length > 0) {
          setLiveCalendar(calRes.value);
        }
        if (fwRes.status === 'fulfilled' && fwRes.value) {
          setFedwatch(fwRes.value);
        }
        if (yRes.status === 'fulfilled' && yRes.value) {
          setYields(yRes.value);
        }
        if (fgRes.status === 'fulfilled' && fgRes.value) {
          setFearGreed(fgRes.value);
        }
        if (scRes.status === 'fulfilled' && scRes.value) {
          setSentimentComp(scRes.value);
        }
      } catch {
        // Fallback gracefully
      }
    };
    fetchData();
    const interval = setInterval(fetchData, 60_000);
    return () => {
      mounted = false;
      clearInterval(interval);
    };
  }, []);

  const latest = vixHistory[vixHistory.length - 1];
  const vixS = latest ? vixSentiment(latest.close) : null;

  const watchlist = DEFAULT_SYMBOLS.map((item) => {
    const live = marketQuotes?.[item.symbol] as any;
    if (!live || (!live.price && !live.bid)) {
      return {
        ...item,
        bid: null as number | null,
        ask: null as number | null,
        spread: null as number | null,
        chgPct: null as number | null,
        isFallback: true,
      };
    }
    const bid = (live.bid ?? live.price ?? null) as number | null;
    const ask = (live.ask ?? live.price ?? null) as number | null;
    const spread = live.spread != null
      ? live.spread
      : (ask != null && bid != null ? Math.max(0, ask - bid) : null);
    const chgPct = (live.changePct ?? live.change_pct ?? null) as number | null;
    return {
      ...item,
      bid,
      ask,
      spread,
      chgPct,
      isFallback: false,
    };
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
    : (brief?.structured?.key_upcoming_risks && brief.structured.key_upcoming_risks.length > 0)
    ? brief.structured.key_upcoming_risks.map((evt) => ({
        time: evt.time || 'Upcoming',
        currency: 'MACRO',
        event: evt.event,
        impact: evt.expected_impact || 'medium',
        forecast: '—',
        previous: '—',
        actual: null,
        surprise: null,
      }))
    : [];

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '20px', fontFamily: 'var(--font-precision)' }}>
      {/* Editorial Masthead */}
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
          <h2
            style={{
              margin: '2px 0 0 0',
              fontFamily: 'var(--font-display)',
              fontSize: '24px',
              fontWeight: 400,
              color: 'var(--color-ink)',
            }}
          >
            Real-Time Market Structure &amp; Central Bank Surveillance
          </h2>
        </div>
        <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
          ACTIVE FOCUS: <strong style={{ color: 'var(--color-ink)' }}>{selectedSymbol}</strong>
        </div>
      </div>

      {/* Top Grid: Watchlist & VIX Barometer */}
      <div style={{ display: 'grid', gridTemplateColumns: '1.4fr 1fr', gap: '20px' }}>

        {/* Live Multi-Asset Watchlist Table */}
        <Card
          title="REAL-TIME MARKET QUOTES · MULTI-ASSET WATCHLIST"
          variant="blue"
        >
          <div style={{ overflowX: 'auto' }}>
            <table className="ledger-table" style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12px' }}>
              <thead>
                <tr>
                  <th scope="col" style={{ textAlign: 'left', padding: '8px 10px' }}>SYMBOL</th>
                  <th scope="col" style={{ textAlign: 'right', padding: '8px 10px' }}>BID</th>
                  <th scope="col" style={{ textAlign: 'right', padding: '8px 10px' }}>ASK</th>
                  <th scope="col" style={{ textAlign: 'right', padding: '8px 10px' }}>SPREAD</th>
                  <th scope="col" style={{ textAlign: 'right', padding: '8px 10px' }}>24H CHG</th>
                  <th scope="col" style={{ textAlign: 'center', padding: '8px 10px' }}>STATUS</th>
                </tr>
              </thead>
              <tbody>
                {watchlist.map((row) => {
                  const isSelected = selectedSymbol === row.symbol;
                  return (
                    <tr
                      key={row.symbol}
                      className="greenbar-row"
                      onClick={() => handleSelectSymbol(row.symbol)}
                      onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); handleSelectSymbol(row.symbol); } }}
                      tabIndex={0}
                      role="button"
                      aria-pressed={isSelected}
                      style={{
                        borderBottom: '1px solid var(--color-rule)',
                        cursor: 'pointer',
                        background: isSelected ? 'rgba(232, 185, 74, 0.12)' : undefined,
                      }}
                      title="Click to view Technical Indicators & SMC Structure"
                    >
                      <td style={{ padding: '8px 10px' }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                          <span style={{ fontWeight: 800, color: 'var(--color-ink)' }}>{row.symbol}</span>
                          {row.isFallback && (
                            <Badge variant="warn" size="sm">
                              DEMO
                            </Badge>
                          )}
                        </div>
                        <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)' }}>{row.name}</div>
                      </td>
                      <td className="tabular-nums" style={{ textAlign: 'right', padding: '8px 10px', fontWeight: 700, color: 'var(--color-ink)' }}>
                        {row.bid != null && Number.isFinite(row.bid) ? (
                          row.bid.toLocaleString(undefined, { minimumFractionDigits: row.symbol === 'XAUUSD' ? 2 : row.symbol === 'BTCUSD' ? 1 : 5 })
                        ) : (
                          <span style={{ color: 'var(--text-muted, var(--color-ink-muted))' }}>UNVERIFIED</span>
                        )}
                      </td>
                      <td className="tabular-nums" style={{ textAlign: 'right', padding: '8px 10px', fontWeight: 700, color: 'var(--color-ink)' }}>
                        {row.ask != null && Number.isFinite(row.ask) ? (
                          row.ask.toLocaleString(undefined, { minimumFractionDigits: row.symbol === 'XAUUSD' ? 2 : row.symbol === 'BTCUSD' ? 1 : 5 })
                        ) : (
                          <span style={{ color: 'var(--text-muted, var(--color-ink-muted))' }}>UNVERIFIED</span>
                        )}
                      </td>
                      <td className="tabular-nums" style={{ textAlign: 'right', padding: '8px 10px', color: 'var(--color-ink-soft)' }}>
                        {row.spread != null && Number.isFinite(row.spread) ? (
                          `${row.spread} p`
                        ) : (
                          <span style={{ color: 'var(--text-muted, var(--color-ink-muted))' }}>—</span>
                        )}
                      </td>
                      <td className="tabular-nums" style={{
                        textAlign: 'right',
                        padding: '8px 10px',
                        fontWeight: 800,
                        color: row.chgPct != null && Number.isFinite(row.chgPct)
                          ? (row.chgPct >= 0 ? 'var(--color-ledger-green)' : 'var(--color-ledger-red)')
                          : 'var(--text-muted, var(--color-ink-muted))',
                      }}>
                        {row.chgPct != null && Number.isFinite(row.chgPct) ? (
                          `${row.chgPct >= 0 ? '+' : ''}${row.chgPct.toFixed(2)}%`
                        ) : (
                          '—'
                        )}
                      </td>
                      <td style={{ textAlign: 'center', padding: '8px 10px' }}>
                        <div style={{ display: 'inline-flex', alignItems: 'center', gap: '6px' }}>
                          <Badge variant={isSelected ? 'warn' : 'profit'} size="sm">
                            {isSelected ? 'ACTIVE' : 'INSPECT'}
                          </Badge>
                          <button
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation();
                              handleSelectSymbol(row.symbol);
                            }}
                            className="touch-target-expand"
                            style={{
                              padding: '2px 8px',
                              minHeight: '24px',
                              borderRadius: '2px',
                              fontSize: '11px',
                              fontWeight: 700,
                              fontFamily: 'var(--font-mono)',
                              border: `1px solid ${isSelected ? 'var(--color-ink)' : 'var(--color-rule)'}`,
                              background: isSelected ? 'var(--color-ink)' : 'var(--color-surface)',
                              color: isSelected ? 'var(--color-surface)' : 'var(--color-ink)',
                              cursor: 'pointer',
                              display: 'inline-flex',
                              alignItems: 'center',
                              justifyContent: 'center',
                            }}
                            title={`Focus chart on ${row.symbol}`}
                          >
                            CHART
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </Card>

        {/* VIX Volatility Gauge & Chart */}
        <Card
          title="IMPLIED VOLATILITY INDEX (CBOE VIX)"
          variant="salmon"
        >
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '8px' }}>
            <span style={{ fontSize: '11px', color: 'var(--color-ink-soft)', textTransform: 'uppercase' }}>Current VIX Level:</span>
            {vixS && latest && (
              <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                <span className="tabular-nums" style={{ fontSize: '18px', fontWeight: 800, color: vixS.color }}>
                  {latest.close.toFixed(2)}
                </span>
                <Badge variant={latest.close >= 30 ? 'error' : latest.close >= 20 ? 'warn' : 'profit'} size="sm">
                  {vixS.label}
                </Badge>
              </div>
            )}
          </div>

          <VixSparkline data={vixHistory} height={130} showAxes />

          {/* Threshold markers */}
          <div style={{
            display: 'flex',
            gap: '12px',
            marginTop: '12px',
            fontSize: '11px',
            color: 'var(--color-ink-soft)',
            fontFamily: 'var(--font-precision)',
            justifyContent: 'space-around',
            background: 'var(--color-paper)',
            padding: '6px 8px',
            border: '1px solid var(--color-rule)',
            borderRadius: '2px',
          }}>
            <span style={{ color: 'var(--color-ledger-green)', display: 'flex', alignItems: 'center', gap: '4px' }}>
              <span style={{ width: 8, height: 2, background: 'var(--color-ledger-green)' }}></span> &lt;15 Low Volatility
            </span>
            <span style={{ color: 'var(--color-brass)', display: 'flex', alignItems: 'center', gap: '4px' }}>
              <span style={{ width: 8, height: 2, background: 'var(--color-brass)' }}></span> 15-25 Elevated Risk
            </span>
            <span style={{ color: 'var(--color-ledger-red)', display: 'flex', alignItems: 'center', gap: '4px' }}>
              <span style={{ width: 8, height: 2, background: 'var(--color-ledger-red)' }}></span> &gt;25 High Volatility
            </span>
          </div>
        </Card>
      </div>

      {/* Institutional Financial Candlestick Station */}
      <React.Suspense
        fallback={
          <div style={{ padding: '40px', textAlign: 'center', color: 'var(--color-ink-muted)' }}>
            Loading Candlestick Chart Station...
          </div>
        }
      >
        <CandlestickChart
          initialSymbol={selectedSymbol || 'EURUSD'}
          initialTimeframe="H4"
          height={520}
        />
      </React.Suspense>

      {/* Technical Indicators & SMC Market Structure Drawer (FASE 3B) */}
      {selectedSymbol && (
        <Card
          title={`TECHNICAL INDICATORS & SMC MARKET STRUCTURE · ${selectedSymbol}`}
          variant="blue"
        >
          {techLoading ? (
            <div style={{ padding: '16px', color: 'var(--color-ink-muted)' }}>
              Fetching technical snapshot and market structure for {selectedSymbol}...
            </div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
              {/* 1. Indicators Grid */}
              <div>
                <div style={{ fontSize: '11px', fontWeight: 800, color: 'var(--color-brass)', marginBottom: '8px' }}>
                  [ TECHNICAL INDICATORS (H1) ]
                </div>
                {indicators && Object.keys(indicators).length > 0 ? (
                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(130px, 1fr))', gap: '8px' }}>
                    {Object.entries(indicators).map(([k, v]) => (
                      <div key={k} style={{ padding: '8px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', borderRadius: '2px' }}>
                        <span style={{ fontSize: '11px', color: 'var(--color-ink-soft)', display: 'block' }}>{k}</span>
                        <span className="tabular-nums" style={{ fontSize: '13px', fontWeight: 800, color: 'var(--color-ink)' }}>
                          {typeof v === 'number' ? v.toFixed(typeof v === 'number' && v > 100 ? 2 : 4) : String(v)}
                        </span>
                      </div>
                    ))}
                  </div>
                ) : (
                  <div style={{ fontSize: '12px', color: 'var(--color-ink-muted)', fontStyle: 'italic' }}>
                    No indicator snapshot available for {selectedSymbol}.
                  </div>
                )}
              </div>

              {/* 2. SMC Market Structure */}
              <div>
                <div style={{ fontSize: '11px', fontWeight: 800, color: 'var(--color-brass)', marginBottom: '8px' }}>
                  [ SMART MONEY CONCEPTS (SMC) STRUCTURE (H4) ]
                </div>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: '12px' }}>
                  {/* Order Blocks */}
                  <div style={{ padding: '10px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', borderRadius: '2px' }}>
                    <span style={{ fontSize: '11px', fontWeight: 700, color: 'var(--color-ink)' }}>
                      Order Blocks ({structure?.order_blocks?.length || 0})
                    </span>
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '4px', marginTop: '6px' }}>
                      {structure?.order_blocks && structure.order_blocks.length > 0 ? (
                        structure.order_blocks.slice(0, 3).map((ob, i) => (
                          <div key={i} style={{ display: 'flex', justifyContent: 'space-between', fontSize: '11px' }}>
                            <Badge variant={ob.direction === 'bullish' ? 'profit' : 'loss'} size="sm">
                              {ob.direction.toUpperCase()}
                            </Badge>
                            <span className="tabular-nums">{ob.price_low?.toFixed(4)} - {ob.price_high?.toFixed(4)}</span>
                          </div>
                        ))
                      ) : (
                        <span style={{ fontSize: '11px', color: 'var(--color-ink-soft)' }}>No active order blocks</span>
                      )}
                    </div>
                  </div>

                  {/* Structure Breaks (BOS / CHoCH) */}
                  <div style={{ padding: '10px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', borderRadius: '2px' }}>
                    <span style={{ fontSize: '11px', fontWeight: 700, color: 'var(--color-ink)' }}>
                      Structure Breaks ({structure?.structure_breaks?.length || 0})
                    </span>
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '4px', marginTop: '6px' }}>
                      {structure?.structure_breaks && structure.structure_breaks.length > 0 ? (
                        structure.structure_breaks.slice(0, 3).map((sb, i) => (
                          <div key={i} style={{ display: 'flex', justifyContent: 'space-between', fontSize: '11px' }}>
                            <Badge variant="warn" size="sm">{sb.type} {sb.direction}</Badge>
                            <span className="tabular-nums">@{sb.price?.toFixed(4)}</span>
                          </div>
                        ))
                      ) : (
                        <span style={{ fontSize: '11px', color: 'var(--color-ink-soft)' }}>No structure breaks detected</span>
                      )}
                    </div>
                  </div>

                  {/* Fair Value Gaps (FVG) */}
                  <div style={{ padding: '10px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', borderRadius: '2px' }}>
                    <span style={{ fontSize: '11px', fontWeight: 700, color: 'var(--color-ink)' }}>
                      Fair Value Gaps ({structure?.fair_value_gaps?.length || 0})
                    </span>
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '4px', marginTop: '6px' }}>
                      {structure?.fair_value_gaps && structure.fair_value_gaps.length > 0 ? (
                        structure.fair_value_gaps.slice(0, 3).map((fvg, i) => (
                          <div key={i} style={{ display: 'flex', justifyContent: 'space-between', fontSize: '11px' }}>
                            <Badge variant="neutral" size="sm">{fvg.direction}</Badge>
                            <span className="tabular-nums">
                              {(fvg.gap_low ?? fvg.bottom_price)?.toFixed(4)} - {(fvg.gap_high ?? fvg.top_price)?.toFixed(4)}
                            </span>
                          </div>
                        ))
                      ) : (
                        <span style={{ fontSize: '11px', color: 'var(--color-ink-soft)' }}>No unfilled FVGs</span>
                      )}
                    </div>
                  </div>
                </div>
              </div>
            </div>
          )}
        </Card>
      )}

      {/* Bottom Grid: Macro News Events & Currency Bias Matrix */}
      <div style={{ display: 'grid', gridTemplateColumns: '1.2fr 1fr', gap: '20px' }}>

        {/* Macro Economic Calendar Ticker */}
        <Card
          title="MACROECONOMIC ECONOMIC CALENDAR & RELEASES"
          variant="yellow"
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
            {macroEvents.length === 0 ? (
              <div style={{ padding: '24px', textAlign: 'center', color: 'var(--color-ink-soft)', fontSize: '11px' }}>
                — No high-impact macroeconomic releases scheduled for this session —
              </div>
            ) : (
              macroEvents.map((evt, idx) => (
              <div
                key={idx}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  padding: '8px 12px',
                  background: 'var(--color-paper)',
                  border: '1px solid var(--color-rule)',
                  borderRadius: '2px',
                  fontSize: '11px',
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
                  <span className="tabular-nums" style={{ fontWeight: 800, color: 'var(--color-win-yellow)', background: 'var(--color-rule)', padding: '2px 5px', borderRadius: '2px' }}>
                    {evt.time}
                  </span>
                  <span style={{ fontWeight: 800, color: 'var(--color-ink)' }}>[{evt.currency}]</span>
                  <span style={{ color: 'var(--color-ink)' }}>{evt.event}</span>
                </div>
                <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
                  {evt.actual && (
                    <span className="tabular-nums" style={{ color: 'var(--color-profit)', fontWeight: 700 }}>
                      Act: {evt.actual}
                    </span>
                  )}
                  <span className="tabular-nums" style={{ color: 'var(--color-ink-soft)' }}>Fcst: {evt.forecast}</span>
                  <Badge variant={evt.impact === 'high' ? 'error' : 'warn'} size="sm">
                    {evt.impact.toUpperCase()}
                  </Badge>
                </div>
              </div>
            )))}
          </div>
        </Card>

        {/* Currency Bias Matrix (from brief or standard) */}
        <Card
          title="FUNDAMENTAL CURRENCY BIAS MATRIX"
          variant="green"
        >
          {brief?.structured?.currency_bias ? (
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(85px, 1fr))', gap: '8px' }}>
              {Object.entries(brief.structured.currency_bias).map(([currency, bias]) => (
                <div
                  key={currency}
                  style={{
                    background: 'var(--color-paper)',
                    borderRadius: '2px',
                    padding: '8px',
                    textAlign: 'center',
                    border: `1px solid ${
                      bias === 'bullish' ? 'var(--color-ledger-green)' : bias === 'bearish' ? 'var(--color-ledger-red)' : 'var(--color-rule)'
                    }`,
                    display: 'flex',
                    flexDirection: 'column',
                    alignItems: 'center',
                    gap: '4px',
                  }}
                >
                  <div style={{ fontWeight: 800, fontSize: '13px', color: 'var(--color-ink)' }}>{currency}</div>
                  <div>{BIAS_ICON[bias as string] || <Minus size={16} color="var(--color-ink-soft)" />}</div>
                  <div style={{ fontSize: '11px', color: BIAS_COLOR[bias as string] || 'var(--color-ink-soft)', fontWeight: 'bold', textTransform: 'uppercase' }}>
                    {bias as string}
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: '8px' }}>
              {[
                { c: 'USD', b: 'bullish' },
                { c: 'EUR', b: 'neutral' },
                { c: 'GBP', b: 'bullish' },
                { c: 'JPY', b: 'bearish' },
                { c: 'AUD', b: 'neutral' },
                { c: 'CAD', b: 'neutral' },
                { c: 'CHF', b: 'bearish' },
                { c: 'NZD', b: 'neutral' },
              ].map(({ c, b }) => (
                <div
                  key={c}
                  style={{
                    background: 'var(--color-paper)',
                    borderRadius: '2px',
                    padding: '8px',
                    textAlign: 'center',
                    border: `1px solid ${b === 'bullish' ? 'var(--color-ledger-green)' : b === 'bearish' ? 'var(--color-ledger-red)' : 'var(--color-rule)'}`,
                    display: 'flex',
                    flexDirection: 'column',
                    alignItems: 'center',
                    gap: '4px',
                  }}
                >
                  <div style={{ fontWeight: 800, fontSize: '12px', color: 'var(--color-ink)' }}>{c}</div>
                  <div>{BIAS_ICON[b]}</div>
                  <div style={{ fontSize: '11px', color: BIAS_COLOR[b], fontWeight: 'bold', textTransform: 'uppercase' }}>{b}</div>
                </div>
              ))}
            </div>
          )}
        </Card>
      </div>

      {/* Structured Macro Intelligence Section */}
      {(brief?.structured?.priced_in_assessment || brief?.structured?.contrarian_opportunities) && (
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '20px' }}>
          {/* Priced-In Intelligence */}
          {brief?.structured?.priced_in_assessment && (
            <Card title="MACRO PRICED-IN ASSESSMENT" variant="blue">
              <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', fontSize: '12px', color: 'var(--color-ink)' }}>
                {typeof brief.structured.priced_in_assessment === 'object' ? (
                  <>
                    {brief.structured.priced_in_assessment.dominant_driver && (
                      <div>
                        <strong>Dominant Driver:</strong> {brief.structured.priced_in_assessment.dominant_driver}
                      </div>
                    )}
                    {brief.structured.priced_in_assessment.priced_in_score != null && (
                      <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                        <strong>Priced-In Score:</strong>
                        <Badge variant={brief.structured.priced_in_assessment.priced_in_score >= 8 ? 'error' : brief.structured.priced_in_assessment.priced_in_score >= 5 ? 'warn' : 'profit'}>
                          {brief.structured.priced_in_assessment.priced_in_score} / 10
                        </Badge>
                      </div>
                    )}
                    {brief.structured.priced_in_assessment.sell_the_news_risk && (
                      <div>
                        <strong>Sell-The-News Risk:</strong> {brief.structured.priced_in_assessment.sell_the_news_risk}
                      </div>
                    )}
                  </>
                ) : (
                  <div>{String(brief.structured.priced_in_assessment)}</div>
                )}
              </div>
            </Card>
          )}

          {/* Contrarian Opportunities */}
          {brief?.structured?.contrarian_opportunities && (
            <Card title="CONTRARIAN ASYMMETRY ALERTS" variant="coral">
              <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', fontSize: '12px' }}>
                {Array.isArray(brief.structured.contrarian_opportunities) && brief.structured.contrarian_opportunities.map((opp: any, i: number) => (
                  <div key={i} style={{ padding: '6px 8px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', borderRadius: '2px' }}>
                    {typeof opp === 'object' ? (
                      <>
                        <div style={{ fontWeight: 800, color: 'var(--color-brass)' }}>{opp.asset || opp.opportunity || `Opportunity #${i + 1}`}</div>
                        <div style={{ color: 'var(--color-ink-soft)', marginTop: '2px' }}>
                          {opp.rationale || opp.description || opp.summary || 'Contrarian divergence detected.'}
                        </div>
                      </>
                    ) : (
                      <div style={{ color: 'var(--color-ink)' }}>{String(opp)}</div>
                    )}
                  </div>
                ))}
              </div>
            </Card>
          )}
        </div>
      )}

      {/* Grid: Fear & Greed Sentiment Barometer + US Yield Curve & 2s10s Inversion */}
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '20px' }}>
        {/* Fear & Greed Card (Fail-Closed: Never invent 50 when feed is absent) */}
        <Card title="FEAR & GREED SENTIMENT BAROMETER" variant="coral">
          <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
              <div>
                <span style={{ fontSize: '32px', fontWeight: 900, fontFamily: 'var(--font-mono)' }}>
                  {fearGreed?.current_value != null ? fearGreed.current_value : '—'}
                </span>
                <span style={{ fontSize: '14px', color: 'var(--color-ink-soft)', marginLeft: '6px' }}>/ 100</span>
              </div>
              <Badge
                variant={
                  fearGreed?.current_value == null
                    ? 'neutral'
                    : fearGreed.current_value <= 25
                    ? 'error'
                    : fearGreed.current_value <= 45
                    ? 'warn'
                    : fearGreed.current_value >= 75
                    ? 'profit'
                    : 'neutral'
                }
                size="md"
              >
                {fearGreed?.classification?.toUpperCase() || 'UNVERIFIED FEED'}
              </Badge>
            </div>

            {/* Visual Barometer */}
            <div style={{ width: '100%', height: '8px', background: 'var(--color-rule)', borderRadius: '4px', overflow: 'hidden', position: 'relative' }}>
              <div
                style={{
                  width: `${fearGreed?.current_value != null ? Math.min(Math.max(fearGreed.current_value, 0), 100) : 0}%`,
                  height: '100%',
                  background:
                    fearGreed?.current_value == null
                      ? 'transparent'
                      : fearGreed.current_value <= 25
                      ? 'var(--color-loss)'
                      : fearGreed.current_value <= 45
                      ? 'var(--color-warn)'
                      : fearGreed.current_value >= 75
                      ? 'var(--color-profit)'
                      : 'var(--color-ink-muted)',
                  transition: 'width 0.4s ease',
                }}
              />
            </div>

            <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '11px', color: 'var(--color-ink-soft)', fontWeight: 600 }}>
              <span>0 (EXTREME FEAR)</span>
              <span>50 (NEUTRAL)</span>
              <span>100 (EXTREME GREED)</span>
            </div>

            <div style={{ fontSize: '11px', color: 'var(--color-ink)', background: 'var(--color-paper)', padding: '8px', borderRadius: '2px', border: '1px solid var(--color-rule)' }}>
              <strong>Signal:</strong> {fearGreed?.interpretation || 'Sentiment feed awaiting synchronization.'}
              {fearGreed?.wow_change != null && (
                <span style={{ marginLeft: '8px', color: fearGreed.wow_change >= 0 ? 'var(--color-profit)' : 'var(--color-loss)' }}>
                  ({fearGreed.wow_change >= 0 ? '+' : ''}{fearGreed.wow_change} WoW)
                </span>
              )}
            </div>
          </div>
        </Card>

        {/* US Treasury Yields & 2s10s Spread (Fail-Closed: Zero fabricated yields) */}
        <Card title="US TREASURY YIELDS & 2S10S INVERSION" variant="blue">
          <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
              <div>
                <span style={{ fontSize: '11px', color: 'var(--color-ink-soft)', textTransform: 'uppercase', fontWeight: 700 }}>2s10s Spread:</span>
                <span
                  style={{
                    fontSize: '20px',
                    fontWeight: 900,
                    fontFamily: 'var(--font-mono)',
                    marginLeft: '8px',
                    color:
                      yields?.spread_2s10s == null
                        ? 'var(--color-ink-muted)'
                        : yields.is_inverted
                        ? 'var(--color-loss)'
                        : 'var(--color-profit)',
                  }}
                >
                  {yields?.spread_2s10s != null ? `${yields.spread_2s10s > 0 ? '+' : ''}${yields.spread_2s10s.toFixed(2)}%` : '—'}
                </span>
              </div>
              <Badge
                variant={
                  yields?.spread_2s10s == null
                    ? 'neutral'
                    : yields.is_inverted
                    ? 'error'
                    : 'profit'
                }
                size="md"
              >
                {yields?.spread_2s10s == null
                  ? 'NO YIELD FEED'
                  : yields.is_inverted
                  ? 'INVERTED (RECESSION RISK)'
                  : 'NORMAL CURVE'}
              </Badge>
            </div>

            {/* US Treasury Tenors */}
            {yields?.treasury_yields && yields.treasury_yields.length > 0 ? (
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: '8px' }}>
                {yields.treasury_yields.slice(0, 4).map((t, idx) => (
                  <div
                    key={idx}
                    style={{
                      background: 'var(--color-paper)',
                      padding: '8px',
                      borderRadius: '2px',
                      border: '1px solid var(--color-rule)',
                      textAlign: 'center',
                    }}
                  >
                    <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)', fontWeight: 700 }}>{t.tenor}</div>
                    <div style={{ fontSize: '14px', fontWeight: 800, fontFamily: 'var(--font-mono)', marginTop: '2px' }}>
                      {typeof t.yield_percent === 'number' ? `${t.yield_percent.toFixed(2)}%` : String(t.yield_percent)}
                    </div>
                  </div>
                ))}
              </div>
            ) : (
              <div
                style={{
                  background: 'var(--color-paper)',
                  padding: '14px',
                  borderRadius: 'var(--radius-xs)',
                  border: '1px solid var(--color-rule)',
                  fontSize: '11px',
                  color: 'var(--color-ink-muted)',
                  textAlign: 'center',
                }}
              >
                US Treasury yield curve telemetry not yet synchronized in database (Fail-Closed: no synthetic yields displayed).
              </div>
            )}

            {/* Global Sovereign Bonds */}
            {yields?.global_bonds && yields.global_bonds.length > 0 && (
              <div style={{ display: 'flex', gap: '8px', fontSize: '11px', color: 'var(--color-ink-soft)' }}>
                {yields.global_bonds.slice(0, 3).map((b, idx) => (
                  <div key={idx} style={{ background: 'var(--color-paper)', padding: '4px 6px', border: '1px solid var(--color-rule)', borderRadius: '2px' }}>
                    <strong>{b.country_tenor}:</strong> {typeof b.yield_percent === 'number' ? `${b.yield_percent.toFixed(2)}%` : b.yield_percent}
                  </div>
                ))}
              </div>
            )}
          </div>
        </Card>
      </div>

      {/* Grid: CME FedWatch & Central Banks + Multi-Asset Sentiment & COT Composite */}
      <div style={{ display: 'grid', gridTemplateColumns: '1.2fr 1fr', gap: '20px' }}>
        {/* FedWatch & Central Bank Expectations (Fail-Closed: Zero fabricated FOMC/CB rates) */}
        <Card title="CME FEDWATCH & CENTRAL BANK POLICY EXPECTATIONS" variant="green">
          <div style={{ display: 'flex', flexDirection: 'column', gap: '12px', fontSize: '12px' }}>
            {fedwatch?.fedwatch && fedwatch.fedwatch.length > 0 ? (
              <div style={{ background: 'var(--color-paper)', padding: '10px', borderRadius: '2px', border: '1px solid var(--color-rule)' }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: '8px' }}>
                  <span style={{ fontWeight: 800, color: 'var(--color-brass)' }}>
                    Next FOMC Meeting: {fedwatch.fedwatch[0].meeting_date}
                  </span>
                  <span style={{ fontSize: '11px', color: 'var(--color-ink-soft)' }}>CME FedWatch Tool</span>
                </div>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: '8px', textAlign: 'center' }}>
                  {Object.entries(fedwatch.fedwatch[0].probabilities || {}).slice(0, 3).map(([key, val]) => (
                    <div key={key} style={{ background: 'var(--color-surface)', padding: '6px', borderRadius: '2px' }}>
                      <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)', textTransform: 'uppercase' }}>{key.replace(/_/g, ' ')}</div>
                      <div style={{ fontSize: '13px', fontWeight: 800, fontFamily: 'var(--font-mono)', marginTop: '2px' }}>
                        {typeof val === 'number' ? `${val.toFixed(1)}%` : String(val)}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            ) : (
              <div
                style={{
                  background: 'var(--color-paper)',
                  padding: '14px',
                  borderRadius: 'var(--radius-xs)',
                  border: '1px solid var(--color-rule)',
                  fontSize: '11px',
                  color: 'var(--color-ink-muted)',
                  textAlign: 'center',
                }}
              >
                CME FedWatch FOMC rate probability feed not yet synchronized (Fail-Closed).
              </div>
            )}

            {/* Central Bank Policy Rates */}
            {fedwatch?.central_banks && fedwatch.central_banks.length > 0 ? (
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(5, 1fr)', gap: '6px', textAlign: 'center' }}>
                {fedwatch.central_banks.slice(0, 5).map((cb, idx) => (
                  <div key={idx} style={{ background: 'var(--color-paper)', padding: '6px', border: '1px solid var(--color-rule)', borderRadius: '2px' }}>
                    <div style={{ fontWeight: 800, fontSize: '11px', color: 'var(--color-ink)' }}>{cb.bank}</div>
                    <div style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 700, marginTop: '2px' }}>
                      {typeof cb.current_rate === 'number' ? `${cb.current_rate.toFixed(2)}%` : cb.current_rate}
                    </div>
                    <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)', marginTop: '2px' }}>
                      Cut: {typeof cb.prob_cut === 'number' ? `${cb.prob_cut.toFixed(0)}%` : '—'}
                    </div>
                  </div>
                ))}
              </div>
            ) : (
              <div
                style={{
                  background: 'var(--color-paper)',
                  padding: '10px',
                  borderRadius: 'var(--radius-xs)',
                  border: '1px solid var(--color-rule)',
                  fontSize: '11px',
                  color: 'var(--color-ink-muted)',
                  textAlign: 'center',
                }}
              >
                Central Bank policy rate table awaiting scraper snapshot.
              </div>
            )}
          </div>
        </Card>

        {/* Retail vs Smart Money (COT) Positioning */}
        <Card title="RETAIL VS SMART MONEY (COT) POSITIONING" variant="yellow">
          <div style={{ display: 'flex', flexDirection: 'column', gap: '10px', fontSize: '11px' }}>
            {/* Retail Positioning */}
            <div style={{ background: 'var(--color-paper)', padding: '8px 10px', borderRadius: '2px', border: '1px solid var(--color-rule)' }}>
              <div style={{ fontWeight: 800, color: 'var(--color-ink)', marginBottom: '4px' }}>
                Retail Crowd Positioning (Contrarian Lens)
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', color: 'var(--color-ink-soft)', fontSize: '11px' }}>
                <span>
                  Crypto (Binance):{' '}
                  {sentimentComp?.crypto?.ratios?.BTCUSDT?.long_pct != null
                    ? `${sentimentComp.crypto.ratios.BTCUSDT.long_pct}% Long`
                    : '— (NO FEED)'}
                </span>
                <span>
                  Forex (FXSSI):{' '}
                  {sentimentComp?.forex_fxssi?.EURUSD?.long_pct != null
                    ? `${sentimentComp.forex_fxssi.EURUSD.long_pct}% Long`
                    : '— (NO FEED)'}
                </span>
              </div>
            </div>

            {/* Smart Money Institutional COT Net */}
            <div style={{ background: 'var(--color-paper)', padding: '8px 10px', borderRadius: '2px', border: '1px solid var(--color-rule)' }}>
              <div style={{ fontWeight: 800, color: 'var(--color-brass)', marginBottom: '4px' }}>
                CFTC Institutional Net Positioning
              </div>
              {sentimentComp?.institutional_cot && sentimentComp.institutional_cot.length > 0 ? (
                <div style={{ display: 'flex', flexDirection: 'column', gap: '3px' }}>
                  {sentimentComp.institutional_cot.slice(0, 3).map((cot, idx) => (
                    <div key={idx} style={{ display: 'flex', justifyContent: 'space-between', fontFamily: 'var(--font-mono)', fontSize: '11px' }}>
                      <span>Market {cot.market_code}:</span>
                      <span style={{ color: cot.net_position >= 0 ? 'var(--color-profit)' : 'var(--color-loss)', fontWeight: 700 }}>
                        {cot.net_position >= 0 ? '+' : ''}{cot.net_position.toLocaleString()} contracts
                      </span>
                    </div>
                  ))}
                </div>
              ) : (
                <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)' }}>
                  Institutional positioning aligned with macro cyclical bias.
                </div>
              )}
            </div>

            <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontStyle: 'italic' }}>
              Contrarian rule: Extreme retail crowding (&gt;75%) triggers counter-trend screening.
            </div>
          </div>
        </Card>
      </div>
    </div>
  );
};
