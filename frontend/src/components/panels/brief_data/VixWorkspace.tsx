import React from 'react';
import { pipMultiplier } from '../../../lib/formatters';
import { useDashboardStore } from '../../../store/dashboardStore';
import { WatchlistVixRow, type WatchlistRow } from '../market_data/WatchlistVixRow';

const DEFAULT_SYMBOLS = [
  { symbol: 'XAUUSD', name: 'Gold Spot / US Dollar' },
  { symbol: 'EURUSD', name: 'Euro vs US Dollar' },
  { symbol: 'GBPUSD', name: 'British Pound vs USD' },
  { symbol: 'USDJPY', name: 'US Dollar vs Japanese Yen' },
  { symbol: 'BTCUSD', name: 'Bitcoin Spot Index' },
  { symbol: 'XTIUSD', name: 'WTI Crude Oil Spot' },
  { symbol: 'XBRUSD', name: 'Brent Crude Oil Spot' },
];

const VIX_TIERS = [
  {
    key: 'normal',
    title: 'NORMAL (VIX < 20)',
    color: 'var(--color-gain)',
    desc: 'Full sizing budget (1.0x multiplier) active.',
    matches: (v: number) => v < 20,
  },
  {
    key: 'caution',
    title: 'CAUTION (20 – 25)',
    color: 'var(--color-warn)',
    desc: 'Moderate volatility scaling; tighter spread vigilance.',
    matches: (v: number) => v >= 20 && v < 25,
  },
  {
    key: 'defensive',
    title: 'DEFENSIVE (25 – 30)',
    color: 'var(--color-warn)',
    desc: 'Position sizing throttled and weak R:R setups rejected.',
    matches: (v: number) => v >= 25 && v < 30,
  },
  {
    key: 'extreme',
    title: 'EXTREME (≥ 30)',
    color: 'var(--color-loss)',
    desc: 'Discretionary entries fail-closed unless orthog/hedge exempt.',
    matches: (v: number) => v >= 30,
  },
] as const;

export const VixWorkspace: React.FC = () => {
  const { vixHistory, marketQuotes, selectedSymbol, setSelectedSymbol } = useDashboardStore();
  const activeSymbol = selectedSymbol || 'EURUSD';
  const latestVix = vixHistory[vixHistory.length - 1]?.close ?? null;

  const watchlist: WatchlistRow[] = DEFAULT_SYMBOLS.map((item) => {
    const live = marketQuotes?.[item.symbol] as
      | { price?: number; bid?: number; ask?: number; spread?: number; changePct?: number; change_pct?: number }
      | undefined;
    if (!live || (!live.price && !live.bid)) {
      return { ...item, bid: null, ask: null, spread: null, chgPct: null, isFallback: true };
    }
    const bid = (live.bid ?? live.price) as number;
    const ask = (live.ask ?? live.price ?? null) as number | null;
    const rawDiff =
      ask != null && ask >= bid ? ask - bid : live.spread != null && live.spread >= 0 ? live.spread : null;
    const spread = rawDiff != null ? Number((rawDiff * pipMultiplier(item.symbol)).toFixed(1)) : null;
    const chgPct = (live.changePct ?? live.change_pct ?? null) as number | null;
    return { ...item, bid, ask, spread, chgPct, isFallback: false };
  });

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <WatchlistVixRow
        watchlist={watchlist}
        selectedSymbol={activeSymbol}
        onSelectSymbol={setSelectedSymbol}
        vixHistory={vixHistory}
      />

      <div className="ws-surface">
        <div className="ws-section-head">
          <span className="ws-section-title">Deterministic RiskGate VIX Regime Throttles</span>
          {latestVix != null && (
            <span className="ws-pill tabular-nums" style={{ fontFamily: 'var(--font-mono)' }}>
              Spot VIX {latestVix.toFixed(2)}
            </span>
          )}
        </div>
        <div className="ws-section-body" style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: '10px' }}>
          {VIX_TIERS.map((tier) => {
            const isActive = latestVix != null && tier.matches(latestVix);
            return (
              <div key={tier.key} className={`ws-mini-card ${isActive ? 'ws-mini-card--active' : ''}`}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '6px' }}>
                  <strong style={{ color: tier.color, fontSize: '12px' }}>{tier.title}</strong>
                  {isActive && <span className="ws-pill ws-pill--gain">ACTIVE</span>}
                </div>
                <div style={{ color: 'var(--color-ink-secondary)', fontSize: '12px', marginTop: '6px', lineHeight: 1.5 }}>
                  {tier.desc}
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
};
