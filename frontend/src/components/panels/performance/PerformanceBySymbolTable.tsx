import React from 'react';
import { Card } from '../../ui/Card';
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
  if (Object.keys(bySymbol).length === 0) return null;

  return (
    <Card title="PERFORMANCE BY ASSET / SYMBOL" variant="green" style={{ padding: '0', overflow: 'hidden' }}>
      <div style={{ overflowX: 'auto' }}>
        <table className="ledger-table" style={{ width: '100%', borderCollapse: 'collapse', textAlign: 'left' }}>
          <thead>
            <tr>
              {['Symbol', 'Trades', 'Wins', 'Win Rate', 'P&L %'].map((h) => (
                <th
                  key={h}
                  style={{
                    padding: '12px 16px',
                    fontSize: 'var(--text-xs)',
                    color: 'var(--color-ink-muted)',
                    fontWeight: 'var(--weight-bold)',
                    textTransform: 'uppercase',
                    letterSpacing: '0.05em',
                    borderBottom: '1px solid var(--color-rule)',
                    fontFamily: 'var(--font-precision)',
                  }}
                >
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {Object.entries(bySymbol)
              .sort(([, a], [, b]) => b.pnl_pct - a.pnl_pct)
              .map(([sym, stats]) => (
                <tr key={sym} style={{ borderBottom: '1px solid var(--color-rule)' }}>
                  <td style={{ padding: '12px 16px', fontFamily: 'var(--font-precision)', fontWeight: 'var(--weight-bold)', color: 'var(--color-ink)', fontSize: 'var(--text-body-sm)' }}>
                    {sym}
                  </td>
                  <td style={{ padding: '12px 16px', fontFamily: 'var(--font-precision)', fontVariantNumeric: 'tabular-nums', color: 'var(--color-ink-muted)', fontSize: 'var(--text-body-sm)' }}>
                    {stats.trades}
                  </td>
                  <td style={{ padding: '12px 16px', fontFamily: 'var(--font-precision)', fontVariantNumeric: 'tabular-nums', color: 'var(--color-profit)', fontSize: 'var(--text-body-sm)' }}>
                    {stats.wins}
                  </td>
                  <td style={{ padding: '12px 16px' }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
                      <div style={{ width: '80px', height: '6px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', borderRadius: '2px', overflow: 'hidden' }}>
                        <div
                          style={{
                            width: `${stats.win_rate}%`,
                            height: '100%',
                            background: stats.win_rate >= 55 ? 'var(--color-profit)' : stats.win_rate >= 44 ? 'var(--color-brass)' : 'var(--color-loss)',
                            borderRadius: '1px',
                          }}
                        />
                      </div>
                      <span
                        style={{
                          fontFamily: 'var(--font-precision)',
                          fontVariantNumeric: 'tabular-nums',
                          fontWeight: 'var(--weight-bold)',
                          fontSize: 'var(--text-body-sm)',
                          color: stats.win_rate >= 55 ? 'var(--color-profit)' : stats.win_rate >= 44 ? 'var(--color-brass)' : 'var(--color-loss)',
                        }}
                      >
                        {stats.win_rate.toFixed(0)}%
                      </span>
                    </div>
                  </td>
                  <td
                    style={{
                      padding: '12px 16px',
                      fontFamily: 'var(--font-precision)',
                      fontVariantNumeric: 'tabular-nums',
                      fontWeight: 'var(--weight-bold)',
                      fontSize: 'var(--text-body-sm)',
                      color: stats.pnl_pct >= 0 ? 'var(--color-profit)' : 'var(--color-loss)',
                    }}
                  >
                    {fmt.pct(stats.pnl_pct, true)}
                  </td>
                </tr>
              ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
};
