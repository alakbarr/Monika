import React from 'react';
import { VixSparkline } from '../../charts/VixSparkline';
import { fmt } from '../../../lib/formatters';
import type { VixDataPoint } from '../../../types/openapi';

export interface WatchlistRow {
  symbol: string;
  name: string;
  bid: number | null;
  ask: number | null;
  spread: number | null;
  chgPct: number | null;
  isFallback: boolean;
}

interface WatchlistVixRowProps {
  watchlist: WatchlistRow[];
  selectedSymbol: string;
  onSelectSymbol: (symbol: string) => void;
  vixHistory: VixDataPoint[];
}

function vixRegimePill(val: number): { label: string; pillClass: string } {
  if (val >= 30) return { label: 'EXTREME', pillClass: 'ws-pill ws-pill--loss' };
  if (val >= 25) return { label: 'DEFENSIVE', pillClass: 'ws-pill ws-pill--warn' };
  if (val >= 20) return { label: 'CAUTION', pillClass: 'ws-pill ws-pill--warn' };
  return { label: 'NORMAL', pillClass: 'ws-pill ws-pill--gain' };
}

export const WatchlistVixRow: React.FC<WatchlistVixRowProps> = ({
  watchlist,
  selectedSymbol,
  onSelectSymbol,
  vixHistory,
}) => {
  const latest = vixHistory[vixHistory.length - 1];
  const latestClose = latest?.close != null ? latest.close : null;
  const regime = latestClose != null ? vixRegimePill(latestClose) : null;

  return (
    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(340px, 1fr))', gap: '16px' }}>
      <div className="ws-surface">
        <div className="ws-section-head">
          <span className="ws-section-title">Multi-Asset Watchlist</span>
          <span className="ws-section-sub">Click row to focus instrument</span>
        </div>
        <div style={{ overflowX: 'auto' }}>
          <table className="ws-clean-table">
            <thead>
              <tr>
                <th scope="col" style={{ textAlign: 'left' }}>Symbol</th>
                <th scope="col" style={{ textAlign: 'right' }}>Bid</th>
                <th scope="col" style={{ textAlign: 'right' }}>Ask</th>
                <th scope="col" style={{ textAlign: 'right' }}>Spread</th>
                <th scope="col" style={{ textAlign: 'right' }}>24h Chg</th>
                <th scope="col" style={{ textAlign: 'right' }}>Action</th>
              </tr>
            </thead>
            <tbody>
              {watchlist.map((row) => {
                const isSelected = selectedSymbol === row.symbol;
                return (
                  <tr
                    key={row.symbol}
                    onClick={() => onSelectSymbol(row.symbol)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault();
                        onSelectSymbol(row.symbol);
                      }
                    }}
                    tabIndex={0}
                    role="button"
                    aria-pressed={isSelected}
                    style={{
                      cursor: 'pointer',
                      background: isSelected ? 'var(--color-well)' : undefined,
                    }}
                    title="Click to focus symbol"
                  >
                    <td>
                      <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                        <strong style={{ fontFamily: 'var(--font-mono)', color: 'var(--color-ink)' }}>{row.symbol}</strong>
                        {row.isFallback && <span className="ws-pill ws-pill--warn">OFFLINE</span>}
                      </div>
                      <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>{row.name}</div>
                    </td>
                    <td className="tabular-nums" style={{ textAlign: 'right', fontFamily: 'var(--font-mono)', fontWeight: 600 }}>
                      {row.bid != null && Number.isFinite(row.bid) ? (
                        fmt.price(row.bid, row.symbol)
                      ) : (
                        <span style={{ color: 'var(--color-ink-muted)', fontWeight: 400 }}>—</span>
                      )}
                    </td>
                    <td className="tabular-nums" style={{ textAlign: 'right', fontFamily: 'var(--font-mono)', fontWeight: 600 }}>
                      {row.ask != null && Number.isFinite(row.ask) ? (
                        fmt.price(row.ask, row.symbol)
                      ) : (
                        <span style={{ color: 'var(--color-ink-muted)', fontWeight: 400 }}>—</span>
                      )}
                    </td>
                    <td className="tabular-nums" style={{ textAlign: 'right', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                      {row.spread != null && Number.isFinite(row.spread) ? `${row.spread} p` : '—'}
                    </td>
                    <td
                      className="tabular-nums"
                      style={{
                        textAlign: 'right',
                        fontFamily: 'var(--font-mono)',
                        fontWeight: 600,
                        color:
                          row.chgPct != null && Number.isFinite(row.chgPct)
                            ? row.chgPct >= 0
                              ? 'var(--color-gain)'
                              : 'var(--color-loss)'
                            : 'var(--color-ink-muted)',
                      }}
                    >
                      {row.chgPct != null && Number.isFinite(row.chgPct) ? `${row.chgPct >= 0 ? '+' : ''}${row.chgPct.toFixed(2)}%` : '—'}
                    </td>
                    <td style={{ textAlign: 'right' }}>
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          onSelectSymbol(row.symbol);
                        }}
                        className="ws-btn-subtle"
                        style={isSelected ? { background: 'var(--color-ink)', color: 'var(--color-on-inverted)', borderColor: 'var(--color-ink)' } : undefined}
                        title={`Focus chart on ${row.symbol}`}
                      >
                        {isSelected ? 'Active' : 'Chart'}
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>

      <div className="ws-surface">
        <div className="ws-section-head">
          <span className="ws-section-title">Implied Volatility Index (CBOE VIX)</span>
          {regime && latestClose != null && (
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <strong className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', fontSize: '18px', color: 'var(--color-ink)' }}>
                {latestClose.toFixed(2)}
              </strong>
              <span className={regime.pillClass}>{regime.label}</span>
            </div>
          )}
        </div>

        <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
          <VixSparkline data={vixHistory} height={155} showAxes />

          <div
            style={{
              display: 'flex',
              gap: '12px',
              flexWrap: 'wrap',
              justifyContent: 'space-between',
              paddingTop: '10px',
              borderTop: '1px solid var(--color-rule-soft)',
              fontSize: '11px',
              fontFamily: 'var(--font-mono)',
            }}
          >
            <span style={{ color: 'var(--color-gain)' }}>● &lt;20 Normal</span>
            <span style={{ color: 'var(--color-warn)' }}>● 20–25 Caution</span>
            <span style={{ color: 'var(--color-warn)' }}>● 25–30 Defensive</span>
            <span style={{ color: 'var(--color-loss)' }}>● ≥30 Extreme</span>
          </div>
        </div>
      </div>
    </div>
  );
};
