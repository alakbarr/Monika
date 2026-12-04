import React from 'react';
import { Cpu } from 'lucide-react';
import type { TokenSubsystemItem, TokenSymbolItem } from '../../../types/ui';
import { fmt } from '../../../lib/formatters';

interface TokenChartsProps {
  subsystems: TokenSubsystemItem[];
  sortedSymbols: TokenSymbolItem[];
  maxSymTokens: number;
  symSortKey: keyof TokenSymbolItem;
  symSortAsc: boolean;
  toggleSymSort: (key: keyof TokenSymbolItem) => void;
  renderSortIcon: (current: string, key: string, asc: boolean) => React.ReactNode;
}

export const TokenCharts: React.FC<TokenChartsProps> = ({
  subsystems,
  sortedSymbols,
  maxSymTokens,
  symSortKey,
  symSortAsc,
  toggleSymSort,
  renderSortIcon,
}) => (
  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(360px, 1fr))', gap: '16px' }}>
    <div className="ws-surface">
      <div className="ws-section-head">
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          <Cpu size={14} color="var(--color-warn)" />
          <span className="ws-section-title">SUBSYSTEM TOKEN &amp; COST BREAKDOWN</span>
        </div>
      </div>
      <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
        {subsystems.length > 0 ? (
          subsystems.map((sub) => (
            <div key={sub.subsystem} style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '12.5px', gap: '8px' }}>
                <span style={{ fontWeight: 700, color: 'var(--color-ink)', fontFamily: 'var(--font-mono)' }}>
                  {sub.subsystem.toUpperCase()}
                </span>
                <span className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', fontSize: '11.5px', color: 'var(--color-ink-muted)' }}>
                  ${(sub.sum_cost_usd ?? 0).toFixed(4)} ({sub.pct_cost ?? 0}%) • {fmt.num(sub.sum_total ?? 0, 0)} tok ({sub.pct_tokens ?? 0}%)
                </span>
              </div>
              <div style={{ height: '6px', background: 'var(--color-well)', border: '1px solid var(--color-rule-soft)', borderRadius: '999px', overflow: 'hidden' }}>
                <div style={{ width: `${Math.min(100, Math.max(2, sub.pct_cost))}%`, height: '100%', background: 'var(--color-warn)', borderRadius: '999px' }} />
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
                <span>{sub.calls} calls</span>
                <span>Cached: {fmt.num(sub.sum_cached, 0)} tokens</span>
              </div>
            </div>
          ))
        ) : (
          <div style={{ color: 'var(--color-ink-muted)', fontSize: '12px', textAlign: 'center', padding: '24px' }}>
            No subsystem data recorded in this time window.
          </div>
        )}
      </div>
    </div>

    <div className="ws-surface">
      <div className="ws-section-head">
        <span className="ws-section-title">PER-SYMBOL COST ATTRIBUTION</span>
        <span className="ws-section-sub">Click column header to sort</span>
      </div>
      <div style={{ overflowX: 'auto' }}>
        <table className="ws-clean-table tabular-nums">
          <thead>
            <tr>
              <th onClick={() => toggleSymSort('symbol')} style={{ textAlign: 'left', cursor: 'pointer', userSelect: 'none' }}>
                <div style={{ display: 'flex', alignItems: 'center' }}>
                  Symbol {renderSortIcon(symSortKey, 'symbol', symSortAsc)}
                </div>
              </th>
              <th onClick={() => toggleSymSort('calls')} style={{ textAlign: 'left', cursor: 'pointer', userSelect: 'none' }}>
                <div style={{ display: 'flex', alignItems: 'center' }}>
                  Calls {renderSortIcon(symSortKey, 'calls', symSortAsc)}
                </div>
              </th>
              <th onClick={() => toggleSymSort('sum_total')} style={{ textAlign: 'left', cursor: 'pointer', userSelect: 'none' }}>
                <div style={{ display: 'flex', alignItems: 'center' }}>
                  Total Tokens {renderSortIcon(symSortKey, 'sum_total', symSortAsc)}
                </div>
              </th>
              <th onClick={() => toggleSymSort('sum_thinking')} style={{ textAlign: 'left', cursor: 'pointer', userSelect: 'none' }}>
                <div style={{ display: 'flex', alignItems: 'center' }}>
                  Thinking {renderSortIcon(symSortKey, 'sum_thinking', symSortAsc)}
                </div>
              </th>
              <th onClick={() => toggleSymSort('sum_cost_usd')} style={{ textAlign: 'right', cursor: 'pointer', userSelect: 'none' }}>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'flex-end' }}>
                  Cost (USD) {renderSortIcon(symSortKey, 'sum_cost_usd', symSortAsc)}
                </div>
              </th>
            </tr>
          </thead>
          <tbody>
            {sortedSymbols.length > 0 ? (
              sortedSymbols.map((sym) => {
                const barPct = Math.min(100, Math.max(2, (sym.sum_total / maxSymTokens) * 100));
                return (
                  <tr key={sym.symbol}>
                    <td style={{ fontFamily: 'var(--font-mono)', fontWeight: 700, color: 'var(--color-ink)' }}>{sym.symbol}</td>
                    <td style={{ fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>{sym.calls}</td>
                    <td>
                      <div style={{ display: 'flex', flexDirection: 'column', gap: '3px', fontFamily: 'var(--font-mono)' }}>
                        <span>{fmt.num(sym.sum_total, 0)}</span>
                        <div style={{ height: '3px', background: 'var(--color-well)', borderRadius: '999px', overflow: 'hidden', width: '80px' }}>
                          <div style={{ width: `${barPct}%`, height: '100%', background: 'var(--color-warn)', borderRadius: '999px' }} />
                        </div>
                      </div>
                    </td>
                    <td style={{ fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>{fmt.num(sym.sum_thinking, 0)}</td>
                    <td style={{ textAlign: 'right', fontFamily: 'var(--font-mono)', color: 'var(--color-warn)', fontWeight: 700 }}>
                      ${(sym.sum_cost_usd ?? 0).toFixed(4)}
                    </td>
                  </tr>
                );
              })
            ) : (
              <tr>
                <td colSpan={5} style={{ padding: '24px', textAlign: 'center', color: 'var(--color-ink-muted)' }}>
                  No per-symbol activity found.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  </div>
);
