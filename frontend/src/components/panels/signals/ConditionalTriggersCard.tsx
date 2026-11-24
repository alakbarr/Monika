import React from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import { SlidersHorizontal, Zap } from 'lucide-react';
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

export const ConditionalTriggersCard: React.FC<ConditionalTriggersCardProps> = ({
  filteredTriggers,
  triggerStatusFilter,
  onFilterChange,
  approveMsg,
  approvingId,
  onConfirmApprove,
  onOpenDossier,
}) => (
  <Card
    className="ledger-card"
    header={
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', width: '100%', flexWrap: 'wrap', gap: '12px' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          <Zap size={16} color="var(--color-brass)" />
          <span style={{ fontWeight: 600, textTransform: 'uppercase', letterSpacing: '0.04em', fontSize: '12px' }}>
            Conditional Trade Triggers
          </span>
          <Badge variant="neutral">{filteredTriggers.length} items</Badge>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          <SlidersHorizontal size={13} color="var(--color-ink-muted)" />
          <select
            value={triggerStatusFilter}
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
            <option value="all">All Triggers</option>
            <option value="pending">Pending Only</option>
            <option value="fired">Fired Only</option>
            <option value="cancelled">Cancelled</option>
          </select>
        </div>
      </div>
    }
  >
    {approveMsg && (
      <div
        style={{
          padding: '8px 14px',
          background: 'var(--color-paper)',
          borderBottom: '1px solid var(--color-rule)',
          fontSize: '11px',
          color: 'var(--color-ink)',
          fontFamily: 'var(--font-precision)',
        }}
      >
        ℹ {approveMsg}
      </div>
    )}
    <div style={{ overflowX: 'auto' }}>
      <table className="ledger-table" style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12px' }}>
        <thead>
          <tr>
            <th scope="col">ID / Type</th>
            <th scope="col">Analysis ID</th>
            <th scope="col">Condition Summary</th>
            <th scope="col">Created / Age</th>
            <th scope="col">Fired At</th>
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
          {filteredTriggers.length > 0 ? (
            filteredTriggers.map((t) => {
              const condSummary = parseTriggerCondition(t.trigger_type, t.condition);
              const statusLower = t.status?.toLowerCase();
              const isPending = statusLower === 'pending';
              const analysisId = t.asset_analysis_id;

              return (
                <tr key={t.id}>
                  <td>
                    <div style={{ fontWeight: 600, color: 'var(--color-ink)', display: 'flex', alignItems: 'center', gap: '6px' }}>
                      {isPending && (
                        <span
                          style={{
                            width: '6px',
                            height: '6px',
                            borderRadius: '1px',
                            background: 'var(--color-warning)',
                            display: 'inline-block',
                          }}
                        />
                      )}
                      #{t.id} • {t.trigger_type}
                    </div>
                  </td>
                  <td style={{ color: 'var(--color-ink-muted)' }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                      <span>{analysisId ? `#${analysisId}` : '—'}</span>
                      {analysisId ? (
                        <button
                          type="button"
                          onClick={() => onOpenDossier({ id: analysisId })}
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
                            display: 'inline-flex',
                            alignItems: 'center',
                          }}
                          title="Inspect Decision Dossier"
                        >
                          DOSSIER
                        </button>
                      ) : null}
                    </div>
                  </td>
                  <td style={{ maxWidth: '420px', minWidth: '240px' }}>
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '3px', cursor: 'help' }} title={condSummary.rawJson}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'nowrap' }}>
                        {condSummary.symbol && (
                          <span
                            style={{
                              fontSize: '11px',
                              fontFamily: 'var(--font-precision)',
                              fontWeight: 'bold',
                              padding: '1px 5px',
                              borderRadius: '2px',
                              background: 'var(--color-paper-raised)',
                              color: 'var(--color-ink)',
                              border: '1px solid var(--color-rule)',
                              whiteSpace: 'nowrap',
                            }}
                          >
                            {condSummary.symbol}
                          </span>
                        )}
                        <span
                          style={{
                            fontSize: '11px',
                            fontFamily: 'var(--font-precision)',
                            fontWeight: 'bold',
                            letterSpacing: '0.04em',
                            textTransform: 'uppercase',
                            padding: '1px 5px',
                            borderRadius: '2px',
                            background: condSummary.badgeBg,
                            color: condSummary.badgeColor,
                            border: `1px solid ${condSummary.badgeBorder}`,
                            whiteSpace: 'nowrap',
                            lineHeight: '1.2',
                          }}
                        >
                          {condSummary.badgeLabel}
                        </span>
                        <span
                          style={{
                            fontSize: '11px',
                            fontWeight: 600,
                            color: 'var(--color-ink)',
                            whiteSpace: 'nowrap',
                            overflow: 'hidden',
                            textOverflow: 'ellipsis',
                          }}
                        >
                          {condSummary.headline}
                        </span>
                      </div>

                      {condSummary.subDetail && (
                        <div
                          style={{
                            fontSize: '11px',
                            color: 'var(--color-ink-muted)',
                            display: 'flex',
                            alignItems: 'center',
                            gap: '6px',
                            whiteSpace: 'nowrap',
                            overflow: 'hidden',
                            textOverflow: 'ellipsis',
                          }}
                        >
                          <span style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>{condSummary.subDetail}</span>
                          {condSummary.fireAtFormatted && (
                            <span style={{ color: 'var(--color-warning)', fontWeight: 500, flexShrink: 0 }}>
                              • Fires: {condSummary.fireAtFormatted}
                            </span>
                          )}
                        </div>
                      )}
                    </div>
                  </td>
                  <td style={{ color: 'var(--color-ink-muted)', fontSize: '11px', whiteSpace: 'nowrap' }}>
                    <div title={fmt.localTooltip(t.created_at)}>{fmt.utc(t.created_at)}</div>
                    <div
                      style={{ fontSize: '11px', color: isPending ? 'var(--color-warning)' : 'var(--color-ink-muted)', marginTop: '2px' }}
                      title={fmt.localTooltip(t.created_at)}
                    >
                      {fmt.relativeTime(t.created_at)}
                    </div>
                  </td>
                  <td style={{ color: 'var(--color-ink-muted)', fontSize: '11px', whiteSpace: 'nowrap' }}>
                    <span title={fmt.localTooltip(t.fired_at)}>{fmt.utc(t.fired_at)}</span>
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
                    <div style={{ display: 'inline-flex', alignItems: 'center', gap: '8px', justifyContent: 'flex-end' }}>
                      <Badge variant={statusLower === 'fired' ? 'profit' : statusLower === 'pending' ? 'warn' : 'neutral'}>
                        {t.status}
                      </Badge>
                      {isPending && (
                        <button
                          type="button"
                          disabled={approvingId === t.id}
                          onClick={() => onConfirmApprove(t.id)}
                          style={{
                            padding: '2px 8px',
                            minHeight: '24px',
                            fontSize: '11px',
                            fontFamily: 'var(--font-precision)',
                            fontWeight: 'bold',
                            background: 'var(--color-profit-dim)',
                            color: 'var(--color-ledger-green)',
                            border: '1px solid var(--color-ledger-green)',
                            borderRadius: '2px',
                            cursor: approvingId === t.id ? 'wait' : 'pointer',
                            display: 'inline-flex',
                            alignItems: 'center',
                          }}
                          title="Approve this pending trigger for execution in MT5"
                        >
                          {approvingId === t.id ? '...' : 'APPROVE'}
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
  </Card>
);
