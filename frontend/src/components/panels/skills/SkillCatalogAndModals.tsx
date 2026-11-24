import React from 'react';
import { Badge } from '../../ui/Badge';
import { ConfirmModal } from '../../ui/ConfirmModal';
import { fmt } from '../../../lib/formatters';
import type { CrystallizedSkillItem, SkillStatsResponse } from '../../../types/openapi';
import { FileCode } from 'lucide-react';

interface SkillCatalogTableProps {
  skills: CrystallizedSkillItem[];
  onOpenStats: (skillName: string) => void;
  onRequestDeprecate: (skillName: string) => void;
}

export const SkillCatalogTable: React.FC<SkillCatalogTableProps> = ({
  skills,
  onOpenStats,
  onRequestDeprecate,
}) => (
  <div className="table-responsive" style={{ maxHeight: '600px', overflowY: 'auto' }}>
    <table
      style={{
        width: '100%',
        borderCollapse: 'collapse',
        fontFamily: 'var(--font-precision)',
        fontSize: 'var(--text-body-sm)',
      }}
    >
      <thead
        style={{
          position: 'sticky',
          top: 0,
          zIndex: 10,
          background: 'var(--color-table-header)',
          borderBottom: '1px solid var(--color-rule)',
        }}
      >
        <tr>
          <th style={{ padding: '8px 12px', textAlign: 'left', fontSize: 'var(--text-xs)', fontWeight: 'bold', color: 'var(--color-ink)', textTransform: 'uppercase', borderRight: '1px solid var(--color-rule)' }}>
            Skill / File
          </th>
          <th style={{ padding: '8px 12px', textAlign: 'left', fontSize: 'var(--text-xs)', fontWeight: 'bold', color: 'var(--color-ink)', textTransform: 'uppercase', borderRight: '1px solid var(--color-rule)' }}>
            Symbol
          </th>
          <th style={{ padding: '8px 12px', textAlign: 'left', fontSize: 'var(--text-xs)', fontWeight: 'bold', color: 'var(--color-ink)', textTransform: 'uppercase', borderRight: '1px solid var(--color-rule)' }}>
            Status
          </th>
          <th style={{ padding: '8px 12px', textAlign: 'right', fontSize: 'var(--text-xs)', fontWeight: 'bold', color: 'var(--color-ink)', textTransform: 'uppercase', borderRight: '1px solid var(--color-rule)' }}>
            Win Rate
          </th>
          <th style={{ padding: '8px 12px', textAlign: 'right', fontSize: 'var(--text-xs)', fontWeight: 'bold', color: 'var(--color-ink)', textTransform: 'uppercase', borderRight: '1px solid var(--color-rule)' }}>
            Attributed P&amp;L
          </th>
          <th style={{ padding: '8px 12px', textAlign: 'left', fontSize: 'var(--text-xs)', fontWeight: 'bold', color: 'var(--color-ink)', textTransform: 'uppercase', borderRight: '1px solid var(--color-rule)' }}>
            Crystallized
          </th>
          <th style={{ padding: '8px 12px', textAlign: 'center', fontSize: 'var(--text-xs)', fontWeight: 'bold', color: 'var(--color-ink)', textTransform: 'uppercase' }}>
            Actions
          </th>
        </tr>
      </thead>
      <tbody>
        {skills.map((sk, idx) => {
          const isDep = sk.is_deprecated || sk.status === 'deprecated';
          const isEven = idx % 2 === 1;
          return (
            <tr
              key={sk.name}
              style={{
                background: isEven ? 'var(--color-profit-dim)' : 'var(--color-paper-raised)',
                borderBottom: '1px solid var(--color-rule)',
                opacity: isDep ? 0.75 : 1,
              }}
            >
              <td style={{ padding: '8px 12px', borderRight: '1px solid var(--color-rule)' }}>
                <div style={{ fontWeight: 'bold', color: 'var(--color-ink)' }}>{sk.name}</div>
                <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)', display: 'flex', alignItems: 'center', gap: '4px' }}>
                  <FileCode size={11} /> {sk.file}
                </div>
                {sk.description && (
                  <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)', marginTop: '2px', maxWidth: '380px', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                    {sk.description}
                  </div>
                )}
              </td>

              <td style={{ padding: '8px 12px', borderRight: '1px solid var(--color-rule)', fontWeight: 'bold' }}>
                {sk.symbol}
              </td>

              <td style={{ padding: '8px 12px', borderRight: '1px solid var(--color-rule)' }}>
                <Badge variant={isDep ? 'loss' : 'active'}>{isDep ? 'DEPRECATED' : 'ACTIVE'}</Badge>
                {sk.deprecation_reason && (
                  <div style={{ fontSize: '11px', color: 'var(--color-ledger-red)', marginTop: '2px' }}>
                    {sk.deprecation_reason}
                  </div>
                )}
              </td>

              <td className="tabular-nums" style={{ padding: '8px 12px', textAlign: 'right', borderRight: '1px solid var(--color-rule)', fontWeight: 'bold' }}>
                <div>{((sk.win_rate ?? 0) * 100).toFixed(1)}%</div>
                <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)' }}>
                  {sk.win_count}W / {sk.total_trades}T
                </div>
              </td>

              <td
                className="tabular-nums"
                style={{
                  padding: '8px 12px',
                  textAlign: 'right',
                  borderRight: '1px solid var(--color-rule)',
                  fontWeight: 'bold',
                  color: (sk.total_pnl_usd ?? 0) >= 0 ? 'var(--color-ledger-green)' : 'var(--color-ledger-red)',
                }}
              >
                {fmt.usd(sk.total_pnl_usd ?? 0)}
              </td>

              <td style={{ padding: '8px 12px', borderRight: '1px solid var(--color-rule)', fontSize: '11px', color: 'var(--color-ink-soft)', whiteSpace: 'nowrap' }}>
                {sk.last_crystallized_at ? fmt.datetime(sk.last_crystallized_at) : '—'}
              </td>

              <td style={{ padding: '6px 12px', textAlign: 'center', whiteSpace: 'nowrap' }}>
                <button
                  type="button"
                  onClick={() => onOpenStats(sk.name)}
                  style={{
                    padding: '2px 8px',
                    marginRight: '6px',
                    fontSize: '11px',
                    fontFamily: 'var(--font-precision)',
                    fontWeight: 'bold',
                    background: 'var(--color-paper)',
                    color: 'var(--color-ink)',
                    border: '1px solid var(--color-rule)',
                    borderRadius: '2px',
                    cursor: 'pointer',
                  }}
                  title="View empirical performance and recent trade attributions"
                >
                  STATS
                </button>

                {!isDep && (
                  <button
                    type="button"
                    onClick={() => onRequestDeprecate(sk.name)}
                    style={{
                      padding: '2px 8px',
                      fontSize: '11px',
                      fontFamily: 'var(--font-precision)',
                      fontWeight: 'bold',
                      background: 'var(--color-loss-dim)',
                      color: 'var(--color-ledger-red)',
                      border: '1px solid var(--color-ledger-red)',
                      borderRadius: '2px',
                      cursor: 'pointer',
                    }}
                    title="Manually deprecate this crystallized skill"
                  >
                    PRUNE
                  </button>
                )}
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  </div>
);

interface SkillActionModalsProps {
  selectedStats: SkillStatsResponse | null;
  deprecatingSkill: string | null;
  onCloseStats: () => void;
  onConfirmDeprecate: (skillName: string) => void;
  onCancelDeprecate: () => void;
}

export const SkillActionModals: React.FC<SkillActionModalsProps> = ({
  selectedStats,
  deprecatingSkill,
  onCloseStats,
  onConfirmDeprecate,
  onCancelDeprecate,
}) => (
  <>
    {selectedStats && (
      <ConfirmModal
        isOpen={Boolean(selectedStats)}
        title={`SKILL ATTRIBUTION STATS: ${selectedStats.skill_name.toUpperCase()}`}
        actionSummary="EMPIRICAL TRACK RECORD"
        details={
          <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', fontSize: 'var(--text-body-sm)' }}>
            <div><strong>Skill Name:</strong> {selectedStats.skill_name}</div>
            <div><strong>Status:</strong> {(selectedStats.status || 'active').toUpperCase()}</div>
            <div><strong>Times Triggered:</strong> {selectedStats.times_triggered}</div>
            <div><strong>Wins / Losses:</strong> {selectedStats.wins_count} W / {selectedStats.losses_count} L</div>
            <div><strong>Overall Win Rate:</strong> {((selectedStats.win_rate ?? 0) * 100).toFixed(1)}%</div>
            {selectedStats.recent_win_rate != null && (
              <div><strong>Recent Win Rate:</strong> {(selectedStats.recent_win_rate * 100).toFixed(1)}%</div>
            )}
            <div><strong>Cumulative P&amp;L:</strong> {fmt.usd(selectedStats.total_pnl)}</div>

            {selectedStats.recent_outcomes && selectedStats.recent_outcomes.length > 0 && (
              <div>
                <strong>Recent 10 Outcomes:</strong>
                <div style={{ display: 'flex', gap: '4px', marginTop: '4px' }}>
                  {selectedStats.recent_outcomes.map((won, idx) => (
                    <span
                      key={idx}
                      style={{
                        padding: '2px 6px',
                        fontSize: '11px',
                        fontWeight: 'bold',
                        borderRadius: '2px',
                        background: won ? 'var(--color-win-dim)' : 'var(--color-loss-dim)',
                        color: won ? 'var(--color-ledger-green)' : 'var(--color-ledger-red)',
                        border: `1px solid ${won ? 'var(--color-ledger-green)' : 'var(--color-ledger-red)'}`,
                      }}
                    >
                      {won ? 'W' : 'L'}
                    </span>
                  ))}
                </div>
              </div>
            )}

            {selectedStats.deprecation_reason && (
              <div style={{ color: 'var(--color-ledger-red)', fontSize: '11px', marginTop: '6px' }}>
                <strong>Pruning Reason:</strong> {selectedStats.deprecation_reason}
              </div>
            )}
          </div>
        }
        confirmLabel="DISMISS"
        cancelLabel="CLOSE"
        danger={false}
        onConfirm={onCloseStats}
        onCancel={onCloseStats}
      />
    )}

    {deprecatingSkill && (
      <ConfirmModal
        isOpen={true}
        title="PRUNE / DEPRECATE SKILL"
        actionSummary={`DEPRECATE: ${deprecatingSkill}`}
        details={
          <div style={{ fontSize: 'var(--text-body-sm)', color: 'var(--color-ink)' }}>
            Are you sure you want to deprecate <strong>{deprecatingSkill}</strong>?
            <p style={{ margin: '8px 0 0', color: 'var(--color-ledger-red)', fontSize: 'var(--text-xs)' }}>
              This marks the skill file as deprecated, excluding it from Stage 2 PromptAssembler and future trade plans.
            </p>
          </div>
        }
        confirmLabel="CONFIRM DEPRECATION"
        cancelLabel="CANCEL"
        danger={true}
        onConfirm={() => onConfirmDeprecate(deprecatingSkill)}
        onCancel={onCancelDeprecate}
      />
    )}
  </>
);
