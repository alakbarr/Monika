import React from 'react';
import { fmt } from '../../../lib/formatters';

interface SymbolStatsRow {
  trades: number;
  wins: number;
  win_rate: number;
  pnl_pct: number;
}

interface PerformanceBySymbolTableProps {
  bySymbol: Record<string, SymbolStatsRow>;
}

export const PerformanceBySymbolTable: React.FC<PerformanceBySymbolTableProps> = ({ bySymbol }) => {
  const entries = Object.entries(bySymbol);
  if (entries.length === 0) return null;

  return (
    <div className="ws-surface">
      <div className="ws-section-head">
        <span className="ws-section-title">Performance by Asset / Symbol</span>
        <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>
          {entries.length} symbols
        </span>
      </div>
      <div style={{ overflowX: 'auto' }}>
        <table className="ws-clean-table">
          <thead>
            <tr>
              <th style={{ textAlign: 'left' }}>Symbol</th>
              <th style={{ textAlign: 'right' }}>Market Trades</th>
              <th style={{ textAlign: 'right' }}>Wins</th>
              <th style={{ textAlign: 'left' }}>Win Rate</th>
              <th style={{ textAlign: 'right' }}>P&amp;L %</th>
            </tr>
          </thead>
          <tbody>
            {entries
              .sort(([, a], [, b]) => b.pnl_pct - a.pnl_pct)
              .map(([sym, stats]) => {
                const hasMarketTrades = stats.trades > 0;
                const wrColor =
                  stats.win_rate >= 55
                    ? 'var(--color-gain)'
                    : stats.win_rate >= 44
                      ? 'var(--color-warn)'
                      : 'var(--color-loss)';
                const isZeroPnl = Math.abs(stats.pnl_pct) < 0.005;
                const pnlColor = isZeroPnl
                  ? 'var(--color-ink-muted)'
                  : stats.pnl_pct > 0
                    ? 'var(--color-gain)'
                    : 'var(--color-loss)';

                return (
                  <tr key={sym}>
                    <td style={{ fontFamily: 'var(--font-mono)', fontWeight: 700, color: 'var(--color-ink)' }}>
                      {sym}
                    </td>
                    <td
                      className="tabular-nums"
                      style={{
                        textAlign: 'right',
                        fontFamily: 'var(--font-mono)',
                        color: hasMarketTrades ? 'var(--color-ink)' : 'var(--color-ink-muted)',
                      }}
                    >
                      {stats.trades}
                    </td>
                    <td
                      className="tabular-nums"
                      style={{
                        textAlign: 'right',
                        fontFamily: 'var(--font-mono)',
                        color: stats.wins > 0 ? 'var(--color-gain)' : 'var(--color-ink-muted)',
                      }}
                    >
                      {stats.wins}
                    </td>
                    <td>
                      {hasMarketTrades ? (
                        <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
                          <div
                            style={{
                              width: '84px',
                              height: '6px',
                              background: 'var(--color-well)',
                              border: '1px solid var(--color-rule-soft)',
                              borderRadius: '999px',
                              overflow: 'hidden',
                            }}
                          >
                            <div
                              style={{
                                width: `${stats.win_rate}%`,
                                height: '100%',
                                background: wrColor,
                                borderRadius: '999px',
                              }}
                            />
                          </div>
                          <span
                            className="tabular-nums"
                            style={{
                              fontFamily: 'var(--font-mono)',
                              fontWeight: 700,
                              color: wrColor,
                            }}
                          >
                            {stats.win_rate.toFixed(0)}%
                          </span>
                        </div>
                      ) : (
                        <span style={{ color: 'var(--color-ink-muted)', fontSize: '11.5px', fontFamily: 'var(--font-mono)' }}>
                          —{' '}
                          <span style={{ fontFamily: 'var(--font-sans)' }}>(non-TP/SL exit)</span>
                        </span>
                      )}
                    </td>
                    <td
                      className="tabular-nums"
                      style={{
                        textAlign: 'right',
                        fontFamily: 'var(--font-mono)',
                        fontWeight: isZeroPnl ? 500 : 700,
                        color: pnlColor,
                      }}
                    >
                      {fmt.pct(stats.pnl_pct, !isZeroPnl)}
                    </td>
                  </tr>
                );
              })}
          </tbody>
        </table>
      </div>
    </div>
  );
};
