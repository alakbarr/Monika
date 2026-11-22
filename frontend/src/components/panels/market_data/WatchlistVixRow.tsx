import React from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import { VixSparkline } from '../../charts/VixSparkline';
import { vixSentiment } from '../../../lib/formatters';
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

export const WatchlistVixRow: React.FC<WatchlistVixRowProps> = ({
  watchlist,
  selectedSymbol,
  onSelectSymbol,
  vixHistory,
}) => {
  const latest = vixHistory[vixHistory.length - 1];
  const vixS = latest?.close != null ? vixSentiment(latest.close) : null;

  return (
    <div style={{ display: 'grid', gridTemplateColumns: '1.4fr 1fr', gap: '20px' }}>
      <Card title="REAL-TIME MARKET QUOTES · MULTI-ASSET WATCHLIST" variant="blue">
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
                      borderBottom: '1px solid var(--color-rule)',
                      cursor: 'pointer',
                      background: isSelected ? 'rgba(232, 185, 74, 0.12)' : undefined,
                    }}
                    title="Click to view Technical Indicators & SMC Structure"
                  >
                    <td style={{ padding: '8px 10px' }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                        <span style={{ fontWeight: 800, color: 'var(--color-ink)' }}>{row.symbol}</span>
                        {row.isFallback && <Badge variant="warn" size="sm">OFFLINE</Badge>}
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
                      {row.spread != null && Number.isFinite(row.spread) ? `${row.spread} p` : <span style={{ color: 'var(--text-muted, var(--color-ink-muted))' }}>—</span>}
                    </td>
                    <td
                      className="tabular-nums"
                      style={{
                        textAlign: 'right',
                        padding: '8px 10px',
                        fontWeight: 800,
                        color:
                          row.chgPct != null && Number.isFinite(row.chgPct)
                            ? row.chgPct >= 0
                              ? 'var(--color-ledger-green)'
                              : 'var(--color-ledger-red)'
                            : 'var(--text-muted, var(--color-ink-muted))',
                      }}
                    >
                      {row.chgPct != null && Number.isFinite(row.chgPct) ? `${row.chgPct >= 0 ? '+' : ''}${row.chgPct.toFixed(2)}%` : '—'}
                    </td>
                    <td style={{ textAlign: 'center', padding: '8px 10px' }}>
                      <div style={{ display: 'inline-flex', alignItems: 'center', gap: '6px' }}>
                        <Badge variant={isSelected ? 'warn' : 'profit'} size="sm">{isSelected ? 'ACTIVE' : 'INSPECT'}</Badge>
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            onSelectSymbol(row.symbol);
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

      <Card title="IMPLIED VOLATILITY INDEX (CBOE VIX)" variant="salmon">
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '8px' }}>
          <span style={{ fontSize: '11px', color: 'var(--color-ink-soft)', textTransform: 'uppercase' }}>Current VIX Level:</span>
          {vixS && latest && latest.close != null && (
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

        <div
          style={{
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
          }}
        >
          <span style={{ color: 'var(--color-ledger-green)', display: 'flex', alignItems: 'center', gap: '4px' }}>
            <span style={{ width: 8, height: 2, background: 'var(--color-ledger-green)' }} /> &lt;15 Low Volatility
          </span>
          <span style={{ color: 'var(--color-brass)', display: 'flex', alignItems: 'center', gap: '4px' }}>
            <span style={{ width: 8, height: 2, background: 'var(--color-brass)' }} /> 15-25 Elevated Risk
          </span>
          <span style={{ color: 'var(--color-ledger-red)', display: 'flex', alignItems: 'center', gap: '4px' }}>
            <span style={{ width: 8, height: 2, background: 'var(--color-ledger-red)' }} /> &gt;25 High Volatility
          </span>
        </div>
      </Card>
    </div>
  );
};
