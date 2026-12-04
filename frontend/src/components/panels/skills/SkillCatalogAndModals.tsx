import React from 'react';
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
    <table className="ws-clean-table">
      <thead style={{ position: 'sticky', top: 0, zIndex: 10 }}>
        <tr>
          <th style={{ textAlign: 'left' }}>Skill</th>
          <th style={{ textAlign: 'left' }}>Symbol</th>
          <th style={{ textAlign: 'left' }}>Status</th>
          <th style={{ textAlign: 'right' }}>Win Rate</th>
          <th style={{ textAlign: 'right' }}>Attributed P&amp;L</th>
          <th style={{ textAlign: 'left' }}>Updated</th>
          <th style={{ textAlign: 'right' }}>Actions</th>
        </tr>
      </thead>
      <tbody>
        {skills.map((sk) => {
          const isDep = sk.is_deprecated || sk.status === 'deprecated';
          return (
            <tr key={sk.name} style={{ opacity: isDep ? 0.72 : 1 }}>
              <td>
                <div style={{ fontWeight: 600, color: 'var(--color-ink)' }}>{sk.name}</div>
                <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', display: 'flex', alignItems: 'center', gap: '4px', fontFamily: 'var(--font-mono)' }}>
                  <FileCode size={11} /> {sk.file}
                </div>
                {sk.description && (
                  <div style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)', marginTop: '2px', maxWidth: '380px', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                    {sk.description}
                  </div>
                )}
              </td>

              <td style={{ fontFamily: 'var(--font-mono)', fontWeight: 600 }}>{sk.symbol}</td>

              <td>
                <span className={`ws-pill ${isDep ? 'ws-pill--loss' : 'ws-pill--gain'}`}>
                  {isDep ? 'Deprecated' : 'Active'}
                </span>
                {sk.deprecation_reason && (
                  <div style={{ fontSize: '11px', color: 'var(--color-loss)', marginTop: '3px' }}>
                    {sk.deprecation_reason}
                  </div>
                )}
              </td>

              <td className="tabular-nums" style={{ textAlign: 'right', fontFamily: 'var(--font-mono)' }}>
                <span style={{ fontWeight: 600 }}>{((sk.win_rate ?? 0) * 100).toFixed(1)}%</span>
                <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                  {sk.win_count}W / {sk.total_trades}T
                </div>
              </td>

              <td
                className="tabular-nums"
                style={{
                  textAlign: 'right',
                  fontFamily: 'var(--font-mono)',
                  fontWeight: 600,
                  color: (sk.total_pnl_usd ?? 0) >= 0 ? 'var(--color-gain)' : 'var(--color-loss)',
                }}
              >
                {fmt.usd(sk.total_pnl_usd ?? 0)}
              </td>

              <td style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)', whiteSpace: 'nowrap' }}>
                {sk.last_crystallized_at ? fmt.datetime(sk.last_crystallized_at) : '—'}
              </td>

              <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                <button
                  type="button"
                  onClick={() => onOpenStats(sk.name)}
                  className="editorial-btn editorial-btn--ghost"
                  style={{
                    height: '26px',
                    padding: '0 9px',
                    marginRight: '6px',
                    borderRadius: '7px',
                    fontSize: '11.5px',
                    fontFamily: 'var(--font-sans)',
                  }}
                >
                  Stats
                </button>

                {!isDep && (
                  <button
                    type="button"
                    onClick={() => onRequestDeprecate(sk.name)}
                    className="editorial-btn editorial-btn-danger"
                    style={{
                      height: '26px',
                      padding: '0 9px',
                      borderRadius: '7px',
                      fontSize: '11.5px',
                      fontFamily: 'var(--font-sans)',
                    }}
                  >
                    Prune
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
