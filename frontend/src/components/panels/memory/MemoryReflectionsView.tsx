import React from 'react';
import { fmt } from '../../../lib/formatters';
import type { DecisionReflectionItem } from '../../../types/openapi';

const renderProcessOutcomeBadge = (classification?: string | null) => {
  if (!classification) return null;
  const c = classification.toLowerCase();
  if (c.includes('good_process_good_outcome') || c === 'deserved_win') {
    return <span className="ws-pill ws-pill--gain">Earned Win</span>;
  }
  if (c.includes('good_process_bad_outcome') || c === 'bad_luck') {
    return <span className="ws-pill ws-pill--warn">Bad Break</span>;
  }
  if (c.includes('bad_process_good_outcome') || c === 'dumb_luck') {
    return <span className="ws-pill ws-pill--warn">Dumb Luck</span>;
  }
  if (c.includes('bad_process_bad_outcome') || c === 'deserved_loss') {
    return <span className="ws-pill">Deserved Loss</span>;
  }
  return <span className="ws-pill">{classification.toUpperCase()}</span>;
};

export const MemoryReflectionsView: React.FC<{ reflections: DecisionReflectionItem[] }> = ({ reflections }) => (
  <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
    {reflections.length === 0 ? (
      <div className="ws-surface" style={{ padding: '36px', textAlign: 'center', color: 'var(--color-ink-muted)', fontSize: '12.5px' }}>
        No decision reflections matching current filter criteria.
      </div>
    ) : (
      reflections.map((ref) => {
        const isWin = Boolean(ref.outcome_pnl_usd && ref.outcome_pnl_usd > 0);
        const isLoss = Boolean(ref.outcome_pnl_usd && ref.outcome_pnl_usd < 0);
        const hasCalloutContent = Boolean(ref.reflection_text || ref.specific_lesson);
        const calloutBorder = isWin
          ? 'var(--color-gain)'
          : isLoss
            ? 'var(--color-loss)'
            : 'var(--color-rule-strong)';

        return (
          <div
            key={ref.id}
            className="ws-surface"
            style={{ padding: '15px 18px', display: 'flex', flexDirection: 'column', gap: '10px' }}
          >
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '8px' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
                <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '13px', color: 'var(--color-ink)' }}>
                  {ref.symbol}
                </strong>
                <span className={`ws-pill ${ref.decision === 'buy' ? 'ws-pill--gain' : 'ws-pill--warn'}`}>
                  {ref.decision.toUpperCase()}
                </span>
                {ref.is_paper_whatif ? (
                  <span className="ws-pill ws-pill--warn">What-If: {ref.whatif_reason || 'Unexecuted'}</span>
                ) : (
                  <span
                    className="tabular-nums"
                    style={{
                      fontFamily: 'var(--font-mono)',
                      fontWeight: 600,
                      fontSize: '12.5px',
                      color: isWin ? 'var(--color-gain)' : isLoss ? 'var(--color-loss)' : 'var(--color-ink-muted)',
                    }}
                  >
                    {fmt.usd(ref.outcome_pnl_usd || 0, true)}
                  </span>
                )}
                {ref.alpha_return !== null && ref.alpha_return !== undefined && (
                  <span
                    className="tabular-nums"
                    style={{
                      fontFamily: 'var(--font-mono)',
                      fontSize: '11.5px',
                      fontWeight: 600,
                      color: ref.alpha_return >= 0 ? 'var(--color-gain)' : 'var(--color-loss)',
                    }}
                  >
                    α {(ref.alpha_return * 100).toFixed(2)}%
                  </span>
                )}
                {ref.exit_reason && (
                  <span style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                    · Exit: {ref.exit_reason}
                  </span>
                )}
              </div>

              <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
                {renderProcessOutcomeBadge(ref.outcome_process_classification)}
                {ref.macro_thesis_correct !== null && ref.macro_thesis_correct !== undefined && (
                  <span className={`ws-pill ${ref.macro_thesis_correct ? 'ws-pill--gain' : 'ws-pill--warn'}`}>
                    {ref.macro_thesis_correct ? 'Thesis Correct' : 'Thesis Failed'}
                  </span>
                )}
                {ref.process_was_sound !== null && ref.process_was_sound !== undefined && (
                  <span className={`ws-pill ${ref.process_was_sound ? 'ws-pill--gain' : 'ws-pill--warn'}`}>
                    {ref.process_was_sound ? 'Sound Process' : 'Flawed Process'}
                  </span>
                )}
                {ref.debate_verdict && (
                  <span style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                    Debate: <strong style={{ color: 'var(--color-ink)' }}>{ref.debate_verdict.toUpperCase()}</strong>
                  </span>
                )}
              </div>
            </div>

            {ref.rationale_summary && (
              <div style={{ fontSize: '12.5px', lineHeight: '1.6', color: 'var(--color-ink-secondary)', fontFamily: 'var(--font-sans)' }}>
                {ref.rationale_summary}
              </div>
            )}

            {hasCalloutContent && (
              <div
                style={{
                  background: 'var(--color-well)',
                  borderRadius: '9px',
                  borderLeft: `2.5px solid ${calloutBorder}`,
                  padding: '10px 13px',
                  fontSize: '12.5px',
                  lineHeight: '1.6',
                  color: 'var(--color-ink)',
                  fontFamily: 'var(--font-sans)',
                }}
              >
                {ref.reflection_text && <div>{ref.reflection_text}</div>}
                {ref.specific_lesson && (
                  <div style={{ marginTop: ref.reflection_text ? '6px' : 0, fontWeight: 600 }}>
                    Lesson: {ref.specific_lesson}
                  </div>
                )}
              </div>
            )}

            {ref.next_trade_adjustment && (
              <div style={{ display: 'flex', alignItems: 'baseline', gap: '8px', flexWrap: 'wrap', fontSize: '12px', color: 'var(--color-ink-secondary)', fontFamily: 'var(--font-sans)' }}>
                <span className="ws-pill ws-pill--warn">Next Adjustment</span>
                <span>{ref.next_trade_adjustment}</span>
              </div>
            )}
          </div>
        );
      })
    )}
  </div>
);
