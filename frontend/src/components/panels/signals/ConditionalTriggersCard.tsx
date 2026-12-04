import React from 'react';
import { SlidersHorizontal } from 'lucide-react';
import type { TradeTriggerItem } from '../../../types/openapi';
import { fmt } from '../../../lib/formatters';
import { parseTriggerCondition } from './signalConditionParser';

interface ConditionalTriggersCardProps {
  filteredTriggers: TradeTriggerItem[];
  triggerStatusFilter: string;
  onFilterChange: (val: string) => void;
  approveMsg: string | null;
  approvingId: number | null;
  onConfirmApprove: (id: number) => void;
  onOpenDossier: (target: { id?: number | string; symbol?: string; ticket?: number }) => void;
}

function triggerStatusPillClass(status?: string | null): string {
  const lower = (status || '').toLowerCase();
  if (lower === 'fired') return 'ws-pill ws-pill--gain';
  if (lower === 'pending') return 'ws-pill ws-pill--warn';
  return 'ws-pill';
}

export const ConditionalTriggersCard: React.FC<ConditionalTriggersCardProps> = ({
  filteredTriggers,
  triggerStatusFilter,
  onFilterChange,
  approveMsg,
  approvingId,
  onConfirmApprove,
  onOpenDossier,
}) => (
  <div className="ws-surface">
    <div className="ws-section-head">
      <div className="ws-section-title">
        <span>Conditional Trade Triggers</span>
        <span className="ws-pill tabular-nums" style={{ fontFamily: 'var(--font-mono)' }}>
          {filteredTriggers.length}
        </span>
      </div>

      <div className="ws-toolbar-group">
        <SlidersHorizontal size={13} color="var(--color-ink-muted)" />
        <select
          aria-label="Filter triggers by status"
          className="ws-select"
          value={triggerStatusFilter}
          onChange={(e) => onFilterChange(e.target.value)}
        >
          <option value="all">All Triggers</option>
          <option value="pending">Pending Only</option>
          <option value="fired">Fired Only</option>
          <option value="cancelled">Cancelled</option>
        </select>
      </div>
    </div>

    {approveMsg && (
      <div style={{ padding: '8px 16px', background: 'var(--color-well)', borderBottom: '1px solid var(--color-rule-soft)', fontSize: '12px', color: 'var(--color-ink)' }}>
        {approveMsg}
      </div>
    )}

    <div style={{ overflowX: 'auto' }}>
      <table className="ws-clean-table">
        <thead>
          <tr>
            <th scope="col" style={{ textAlign: 'left' }}>ID / Type</th>
            <th scope="col" style={{ textAlign: 'left' }}>Analysis</th>
            <th scope="col" style={{ textAlign: 'left' }}>Condition Summary</th>
            <th scope="col" style={{ textAlign: 'left' }}>Created / Age</th>
            <th scope="col" style={{ textAlign: 'left' }}>Fired At</th>
            <th scope="col" style={{ textAlign: 'right' }}>Status</th>
          </tr>
        </thead>
        <tbody>
          {filteredTriggers.length > 0 ? (
            filteredTriggers.map((t) => {
              const condSummary = parseTriggerCondition(t.trigger_type, t.condition);
              const isPending = t.status?.toLowerCase() === 'pending';
              const analysisId = t.asset_analysis_id;

              return (
                <tr key={t.id}>
                  <td>
                    <div className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', fontWeight: 600, color: 'var(--color-ink)' }}>
                      #{t.id}
                    </div>
                    <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>{t.trigger_type}</div>
                  </td>
                  <td>
                    {analysisId ? (
                      <button
                        type="button"
                        className="ws-btn-subtle tabular-nums"
                        style={{ fontFamily: 'var(--font-mono)' }}
                        onClick={() => onOpenDossier({ id: analysisId })}
                        title="Inspect Decision Dossier"
                      >
                        #{analysisId}
                      </button>
                    ) : (
                      <span style={{ color: 'var(--color-ink-muted)' }}>—</span>
                    )}
                  </td>
                  <td style={{ maxWidth: '420px', minWidth: '240px' }}>
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '3px' }} title={condSummary.rawJson}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
                        {condSummary.symbol && (
                          <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '12px' }}>{condSummary.symbol}</strong>
                        )}
                        <span className="ws-pill ws-pill--info">{condSummary.badgeLabel}</span>
                        <span style={{ fontSize: '12px', fontWeight: 500, color: 'var(--color-ink)' }}>{condSummary.headline}</span>
                      </div>

                      {condSummary.subDetail && (
                        <div style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)', display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
                          <span>{condSummary.subDetail}</span>
                          {condSummary.fireAtFormatted && (
                            <span style={{ color: 'var(--color-warn)', fontWeight: 500 }}>
                              · Fires {condSummary.fireAtFormatted}
                            </span>
                          )}
                        </div>
                      )}
                    </div>
                  </td>
                  <td className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-ink-muted)', whiteSpace: 'nowrap' }}>
                    <div title={fmt.localTooltip(t.created_at)}>{fmt.utc(t.created_at)}</div>
                    <div style={{ color: isPending ? 'var(--color-warn)' : 'var(--color-ink-muted)', marginTop: '2px' }}>
                      {fmt.relativeTime(t.created_at)}
                    </div>
                  </td>
                  <td className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-ink-muted)', whiteSpace: 'nowrap' }}>
                    <span title={fmt.localTooltip(t.fired_at)}>{fmt.utc(t.fired_at)}</span>
                  </td>
                  <td style={{ textAlign: 'right' }}>
                    <div style={{ display: 'inline-flex', alignItems: 'center', gap: '8px', justifyContent: 'flex-end' }}>
                      <span className={triggerStatusPillClass(t.status)}>
                        {(t.status || 'UNKNOWN').toUpperCase()}
                      </span>
                      {isPending && (
                        <button
                          type="button"
                          disabled={approvingId === t.id}
                          onClick={() => onConfirmApprove(t.id)}
                          className="ws-btn-subtle"
                          style={{ color: 'var(--color-gain)', borderColor: 'var(--color-gain-border)' }}
                          title="Approve this pending trigger for execution in MT5"
                        >
                          {approvingId === t.id ? '...' : 'Approve'}
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              );
            })
          ) : (
            <tr>
              <td colSpan={6} style={{ padding: '24px', textAlign: 'center', color: 'var(--color-ink-muted)' }}>
                No triggers found matching criteria.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  </div>
);
