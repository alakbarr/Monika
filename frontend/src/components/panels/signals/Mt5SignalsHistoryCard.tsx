import React from 'react';
import { AlertTriangle, ArrowDownRight, ArrowUpRight, SlidersHorizontal } from 'lucide-react';
import type { MT5SignalItem } from '../../../types/openapi';
import { fmt } from '../../../lib/formatters';
import { formatLatency, type AggregatedSignalGroup } from './signalConditionParser';

interface Mt5SignalsHistoryCardProps {
  filteredCount: number;
  signalStatusFilter: string;
  onFilterChange: (val: string) => void;
  aggregatedSignals: AggregatedSignalGroup[];
  expiredSignals: MT5SignalItem[];
  selectedSignalId: number | null;
  onSelectSignal: (id: number) => void;
  onKeyDown: (e: React.KeyboardEvent) => void;
  onOpenDossier: (target: { id?: number | string; symbol?: string; ticket?: number }) => void;
}

function signalStatusPillClass(status?: string | null): string {
  const lower = (status || '').toLowerCase();
  if (lower === 'executed') return 'ws-pill ws-pill--gain';
  if (lower === 'pending') return 'ws-pill ws-pill--warn';
  return 'ws-pill ws-pill--loss';
}

export const Mt5SignalsHistoryCard: React.FC<Mt5SignalsHistoryCardProps> = ({
  filteredCount,
  signalStatusFilter,
  onFilterChange,
  aggregatedSignals,
  expiredSignals,
  selectedSignalId,
  onSelectSignal,
  onKeyDown,
  onOpenDossier,
}) => (
  <div className="ws-surface">
    <div className="ws-section-head">
      <div className="ws-section-title">
        <span>MT5 Broker Signals &amp; Execution History</span>
        <span className="ws-pill tabular-nums" style={{ fontFamily: 'var(--font-mono)' }}>
          {filteredCount}
        </span>
      </div>

      <div className="ws-toolbar-group">
        <SlidersHorizontal size={13} color="var(--color-ink-muted)" />
        <select
          aria-label="Filter MT5 signals by status"
          className="ws-select"
          value={signalStatusFilter}
          onChange={(e) => onFilterChange(e.target.value)}
        >
          <option value="all">All Statuses</option>
          <option value="executed">Executed</option>
          <option value="pending">Pending</option>
          <option value="failed">Failed / Rejected</option>
        </select>
      </div>
    </div>

    <div
      style={{ overflowX: 'auto', maxHeight: '420px', overflowY: 'auto', outline: 'none' }}
      tabIndex={0}
      onKeyDown={onKeyDown}
      aria-label="MT5 signals ledger. Use J and K or arrow keys to navigate rows."
    >
      <table className="ws-clean-table">
        <thead>
          <tr>
            <th scope="col" style={{ textAlign: 'left' }}>Signal ID</th>
            <th scope="col" style={{ textAlign: 'left' }}>Symbol / Action</th>
            <th scope="col" style={{ textAlign: 'left' }}>MT5 Ticket</th>
            <th scope="col" style={{ textAlign: 'left' }}>Created</th>
            <th scope="col" style={{ textAlign: 'left' }}>Executed</th>
            <th scope="col" style={{ textAlign: 'left' }}>Latency</th>
            <th scope="col" style={{ textAlign: 'left' }}>Notes / Error</th>
            <th scope="col" style={{ textAlign: 'right' }}>Status</th>
          </tr>
        </thead>
        <tbody>
          {aggregatedSignals.length > 0 ? (
            aggregatedSignals.map((group) => {
              const s = group.primary;
              const isBuy = s.action?.toLowerCase() === 'buy';
              const latency = formatLatency(s.created_at, s.executed_at);
              const isSelected = selectedSignalId === s.id;

              return (
                <tr
                  key={s.id}
                  aria-selected={isSelected}
                  onClick={() => onSelectSignal(s.id)}
                  style={{
                    cursor: 'pointer',
                    background: isSelected ? 'var(--color-well)' : undefined,
                  }}
                >
                  <td className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '5px' }}>
                      <span>#{s.id}</span>
                      {group.count > 1 && (
                        <span
                          className="ws-pill ws-pill--warn"
                          title={`Aggregated ${group.count} identical signals (#${group.items.map((i) => i.id).join(', #')})`}
                        >
                          ×{group.count}
                        </span>
                      )}
                    </div>
                  </td>
                  <td>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                      <strong style={{ fontFamily: 'var(--font-mono)', color: 'var(--color-ink)' }}>{s.symbol}</strong>
                      <span className={`ws-pill ${isBuy ? 'ws-pill--gain' : 'ws-pill--loss'}`}>
                        {isBuy ? <ArrowUpRight size={10} /> : <ArrowDownRight size={10} />}
                        {s.action?.toUpperCase() ?? 'N/A'}
                      </span>
                      <button
                        type="button"
                        className="ws-btn-subtle"
                        onClick={(e) => {
                          e.stopPropagation();
                          onOpenDossier({ id: s.asset_analysis_id || undefined, symbol: s.symbol, ticket: s.mt5_ticket || undefined });
                        }}
                        title="Inspect Decision Dossier for this signal"
                      >
                        Dossier
                      </button>
                    </div>
                  </td>
                  <td className="tabular-nums" style={{ fontFamily: 'var(--font-mono)' }}>
                    {s.mt5_ticket ? <strong style={{ color: 'var(--color-ink)' }}>#{s.mt5_ticket}</strong> : <span style={{ color: 'var(--color-ink-muted)' }}>—</span>}
                  </td>
                  <td className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)', fontSize: '11px', whiteSpace: 'nowrap' }}>
                    <span title={fmt.localTooltip(s.created_at)}>{fmt.utc(s.created_at)}</span>
                    {group.count > 1 && group.firstCreatedAt !== group.lastCreatedAt && (
                      <div style={{ fontSize: '10.5px', color: 'var(--color-ink-soft)' }}>to {fmt.utc(group.lastCreatedAt)}</div>
                    )}
                  </td>
                  <td className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)', fontSize: '11px', whiteSpace: 'nowrap' }}>
                    <span title={fmt.localTooltip(s.executed_at)}>{fmt.utc(s.executed_at)}</span>
                  </td>
                  <td className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', fontSize: '11.5px', color: latency !== '—' ? 'var(--color-ink)' : 'var(--color-ink-muted)' }}>
                    {latency}
                  </td>
                  <td style={{ maxWidth: '240px' }}>
                    {s.error_message ? (
                      <div style={{ color: 'var(--color-loss)', fontSize: '11.5px', display: 'flex', alignItems: 'center', gap: '4px' }}>
                        <AlertTriangle size={12} />
                        <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{s.error_message}</span>
                      </div>
                    ) : (
                      <span style={{ color: 'var(--color-ink-muted)', fontSize: '11.5px' }}>—</span>
                    )}
                  </td>
                  <td style={{ textAlign: 'right' }}>
                    <span className={signalStatusPillClass(s.status)}>
                      {(s.status || 'UNKNOWN').toUpperCase()}
                    </span>
                  </td>
                </tr>
              );
            })
          ) : (
            <tr>
              <td colSpan={8} style={{ padding: '24px', textAlign: 'center', color: 'var(--color-ink-muted)' }}>
                No signals found matching criteria.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>

    {expiredSignals.length > 0 && (
      <div style={{ padding: '10px 16px', borderTop: '1px solid var(--color-rule-soft)', background: 'var(--color-well)' }}>
        <details>
          <summary style={{ cursor: 'pointer', fontSize: '12px', fontWeight: 600, color: 'var(--color-ink-muted)' }}>
            Expired / Stale Signals ({expiredSignals.length})
          </summary>
          <div style={{ marginTop: '8px', overflowX: 'auto' }}>
            <table className="ws-clean-table" style={{ fontSize: '11.5px' }}>
              <thead>
                <tr>
                  <th scope="col" style={{ textAlign: 'left' }}>Signal ID</th>
                  <th scope="col" style={{ textAlign: 'left' }}>Symbol / Action</th>
                  <th scope="col" style={{ textAlign: 'left' }}>Created</th>
                  <th scope="col" style={{ textAlign: 'left' }}>Error / Reason</th>
                  <th scope="col" style={{ textAlign: 'right' }}>Status</th>
                </tr>
              </thead>
              <tbody>
                {expiredSignals.map((s) => (
                  <tr key={s.id}>
                    <td className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>#{s.id}</td>
                    <td style={{ fontFamily: 'var(--font-mono)' }}>
                      {s.symbol} {s.action?.toUpperCase()}
                    </td>
                    <td className="tabular-nums" title={fmt.localTooltip(s.created_at)} style={{ fontFamily: 'var(--font-mono)', whiteSpace: 'nowrap' }}>
                      {fmt.utc(s.created_at)}
                    </td>
                    <td style={{ color: 'var(--color-loss)' }}>{s.error_message || 'TTL Expired without broker fill'}</td>
                    <td style={{ textAlign: 'right' }}>
                      <span className="ws-pill ws-pill--loss">{(s.status || 'EXPIRED').toUpperCase()}</span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      </div>
    )}
  </div>
);
