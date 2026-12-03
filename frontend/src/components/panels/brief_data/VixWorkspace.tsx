import React from 'react';
import { pipMultiplier } from '../../../lib/formatters';
import { useDashboardStore } from '../../../store/dashboardStore';
import { Card } from '../../ui/Card';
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

export const VixWorkspace: React.FC = () => {
  const { vixHistory, marketQuotes, selectedSymbol, setSelectedSymbol } = useDashboardStore();
  const activeSymbol = selectedSymbol || 'EURUSD';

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
    <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
      <WatchlistVixRow
        watchlist={watchlist}
        selectedSymbol={activeSymbol}
        onSelectSymbol={setSelectedSymbol}
        vixHistory={vixHistory}
      />

      <Card title="DETERMINISTIC RISKGATE VIX REGIME THROTTLES" variant="salmon">
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))', gap: '10px', fontSize: '12px' }}>
          <div style={{ padding: '10px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)' }}>
            <strong style={{ color: 'var(--color-profit)' }}>NORMAL (VIX &lt; 20)</strong>
            <div style={{ color: 'var(--color-ink-soft)', marginTop: '4px' }}>Full sizing budget (1.0x multiplier) active.</div>
          </div>
          <div style={{ padding: '10px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)' }}>
            <strong style={{ color: 'var(--color-brass)' }}>CAUTION (20 – 25)</strong>
            <div style={{ color: 'var(--color-ink-soft)', marginTop: '4px' }}>Moderate volatility scaling; tighter spread vigilance.</div>
          </div>
          <div style={{ padding: '10px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)' }}>
            <strong style={{ color: 'var(--color-warn)' }}>DEFENSIVE (25 – 30)</strong>
            <div style={{ color: 'var(--color-ink-soft)', marginTop: '4px' }}>Position sizing throttled and weak R:R setups rejected.</div>
          </div>
          <div style={{ padding: '10px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)' }}>
            <strong style={{ color: 'var(--color-loss)' }}>EXTREME (&ge; 30)</strong>
            <div style={{ color: 'var(--color-ink-soft)', marginTop: '4px' }}>Discretionary entries fail-closed unless orthog/hedge exempt.</div>
          </div>
        </div>
      </Card>
    </div>
  );
};
