import React from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import { AlertTriangle, ArrowDownRight, ArrowUpRight, Radio, SlidersHorizontal } from 'lucide-react';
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
  <Card
    className="ledger-card"
    header={
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', width: '100%', flexWrap: 'wrap', gap: '12px' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          <Radio size={16} color="var(--color-brass)" />
          <span style={{ fontWeight: 600, textTransform: 'uppercase', letterSpacing: '0.04em', fontSize: '12px' }}>
            MT5 Broker Signals & Execution History
          </span>
          <Badge variant="neutral">{filteredCount} signals</Badge>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          <SlidersHorizontal size={13} color="var(--color-ink-muted)" />
          <select
            value={signalStatusFilter}
            onChange={(e) => onFilterChange(e.target.value)}
            style={{
              background: 'var(--color-surface)',
              color: 'var(--color-ink)',
              border: '1px solid var(--color-border)',
              borderRadius: 'var(--radius-sm)',
              height: '26px',
              boxSizing: 'border-box',
              padding: '0 8px',
              fontSize: '11px',
              outline: 'none',
              cursor: 'pointer',
              fontFamily: 'var(--font-precision)',
              display: 'inline-flex',
              alignItems: 'center',
            }}
          >
            <option value="all">All Statuses</option>
            <option value="executed">Executed</option>
            <option value="pending">Pending</option>
            <option value="failed">Failed / Rejected</option>
          </select>
        </div>
      </div>
    }
  >
    <div
      style={{ overflowX: 'auto', maxHeight: '420px', overflowY: 'auto', outline: 'none' }}
      tabIndex={0}
      onKeyDown={onKeyDown}
      aria-label="MT5 signals ledger. Use J and K or arrow keys to navigate rows."
    >
      <table className="ledger-table" style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12px' }}>
        <thead>
          <tr style={{ position: 'sticky', top: 0, zIndex: 1 }}>
            <th scope="col">Signal ID</th>
            <th scope="col">Symbol / Action</th>
            <th scope="col">MT5 Ticket</th>
            <th scope="col">Created</th>
            <th scope="col">Executed</th>
            <th scope="col">Fill Latency</th>
            <th scope="col">Notes / Error</th>
            <th
              scope="col"
              style={{
                textAlign: 'right',
                position: 'sticky',
                right: 0,
                background: 'var(--bg-surface, var(--color-surface))',
                zIndex: 2,
                boxShadow: '-1px 0 0 var(--border-subtle, var(--color-rule))',
              }}
            >
              Status
            </th>
          </tr>
        </thead>
        <tbody>
          {aggregatedSignals.length > 0 ? (
            aggregatedSignals.map((group) => {
              const s = group.primary;
              const isBuy = s.action?.toLowerCase() === 'buy';
              const statusLower = s.status?.toLowerCase();
              const latency = formatLatency(s.created_at, s.executed_at);

              return (
                <tr
                  key={s.id}
                  className={selectedSignalId === s.id ? 'retro-row-selected' : ''}
                  aria-selected={selectedSignalId === s.id}
                  onClick={() => onSelectSignal(s.id)}
                  style={{ cursor: 'pointer' }}
                >
                  <td style={{ color: 'var(--color-ink-muted)' }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '4px' }}>
                      <span>#{s.id}</span>
                      {group.count > 1 && (
                        <span
                          style={{
                            padding: '1px 5px',
                            fontSize: '11px',
                            fontWeight: 800,
                            fontFamily: 'var(--font-precision)',
                            background: 'var(--color-win-yellow)',
                            color: 'var(--color-on-win-yellow)',
                            borderRadius: 'var(--radius-xs)',
                            border: '1px solid var(--color-rule)',
                          }}
                          title={`Aggregated ${group.count} identical signals (#${group.items.map((i) => i.id).join(', #')})`}
                        >
                          ×{group.count}
                        </span>
                      )}
                    </div>
                  </td>
                  <td>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                      <span style={{ fontWeight: 700, color: 'var(--color-ink)' }}>{s.symbol}</span>
                      <Badge variant={isBuy ? 'buy' : 'sell'} size="sm">
                        {isBuy ? <ArrowUpRight size={10} style={{ marginRight: 2 }} /> : <ArrowDownRight size={10} style={{ marginRight: 2 }} />}
                        {s.action?.toUpperCase() ?? 'N/A'}
                      </Badge>
                      <button
                        type="button"
                        onClick={() => onOpenDossier({ id: s.asset_analysis_id || undefined, symbol: s.symbol, ticket: s.mt5_ticket || undefined })}
                        style={{
                          padding: '2px 8px',
                          minHeight: '24px',
                          fontSize: '11px',
                          fontFamily: 'var(--font-precision)',
                          fontWeight: 'bold',
                          background: 'var(--color-info-dim)',
                          color: 'var(--color-win-blue)',
                          border: '1px solid var(--color-win-blue)',
                          borderRadius: '2px',
                          cursor: 'pointer',
                          marginLeft: '2px',
                          display: 'inline-flex',
                          alignItems: 'center',
                        }}
                        title="Inspect Decision Dossier for this signal"
                      >
                        DOSSIER
                      </button>
                    </div>
                  </td>
                  <td>
                    {s.mt5_ticket ? (
                      <span style={{ color: 'var(--color-brass)', fontWeight: 600 }}>#{s.mt5_ticket}</span>
                    ) : (
                      <span style={{ color: 'var(--color-ink-muted)' }}>—</span>
                    )}
                  </td>
                  <td style={{ color: 'var(--color-ink-muted)', fontSize: '11px', whiteSpace: 'nowrap' }}>
                    <span title={fmt.localTooltip(s.created_at)}>{fmt.utc(s.created_at)}</span>
                    {group.count > 1 && group.firstCreatedAt !== group.lastCreatedAt && (
                      <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)' }}>to {fmt.utc(group.lastCreatedAt)}</div>
                    )}
                  </td>
                  <td style={{ color: 'var(--color-ink-muted)', fontSize: '11px', whiteSpace: 'nowrap' }}>
                    <span title={fmt.localTooltip(s.executed_at)}>{fmt.utc(s.executed_at)}</span>
                  </td>
                  <td style={{ fontSize: '11px', color: latency !== '—' ? 'var(--color-ink)' : 'var(--color-ink-muted)' }}>{latency}</td>
                  <td style={{ maxWidth: '240px' }}>
                    {s.error_message ? (
                      <div style={{ color: 'var(--color-loss)', fontSize: '11px', display: 'flex', alignItems: 'center', gap: '4px' }}>
                        <AlertTriangle size={12} />
                        <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{s.error_message}</span>
                      </div>
                    ) : (
                      <span style={{ color: 'var(--color-ink-muted)', fontSize: '11px' }}>—</span>
                    )}
                  </td>
                  <td
                    style={{
                      textAlign: 'right',
                      position: 'sticky',
                      right: 0,
                      background: 'var(--bg-surface, var(--color-surface))',
                      zIndex: 2,
                      boxShadow: '-1px 0 0 var(--border-subtle, var(--color-rule))',
                    }}
                  >
                    <Badge variant={statusLower === 'executed' ? 'profit' : statusLower === 'pending' ? 'warn' : 'loss'}>
                      {s.status}
                    </Badge>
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
      <div
        style={{
          margin: '12px',
          border: '1px dashed var(--color-rule)',
          borderRadius: 'var(--radius-sm)',
          padding: '8px 12px',
          background: 'repeating-linear-gradient(45deg, var(--color-loss-dim) 0px, var(--color-loss-dim) 4px, transparent 4px, transparent 8px)',
        }}
      >
        <details>
          <summary
            style={{
              cursor: 'pointer',
              fontFamily: 'var(--font-precision)',
              fontSize: '11px',
              fontWeight: 800,
              color: 'var(--color-ink-muted)',
              letterSpacing: '0.04em',
            }}
          >
            [ ⚠ EXPIRED / STALE SIGNALS ({expiredSignals.length}) ▸ ]
          </summary>
          <div style={{ marginTop: '8px', overflowX: 'auto' }}>
            <table className="ledger-table" style={{ width: '100%', borderCollapse: 'collapse', fontSize: '11px', opacity: 0.85 }}>
              <thead>
                <tr>
                  <th scope="col">Signal ID</th>
                  <th scope="col">Symbol / Action</th>
                  <th scope="col">Created</th>
                  <th scope="col">Error / Reason</th>
                  <th scope="col" style={{ textAlign: 'right' }}>
                    Status
                  </th>
                </tr>
              </thead>
              <tbody>
                {expiredSignals.map((s) => (
                  <tr key={s.id}>
                    <td style={{ color: 'var(--color-ink-muted)' }}>#{s.id}</td>
                    <td>
                      {s.symbol} {s.action?.toUpperCase()}
                    </td>
                    <td title={fmt.localTooltip(s.created_at)} style={{ whiteSpace: 'nowrap' }}>
                      {fmt.utc(s.created_at)}
                    </td>
                    <td style={{ color: 'var(--color-loss)' }}>{s.error_message || 'TTL Expired without broker fill'}</td>
                    <td style={{ textAlign: 'right' }}>
                      <Badge variant="loss">{s.status || 'EXPIRED'}</Badge>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      </div>
    )}
  </Card>
);
