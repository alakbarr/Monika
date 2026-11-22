import React from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import { fmt } from '../../../lib/formatters';
import type { DecisionReflectionItem } from '../../../types/openapi';

const renderProcessOutcomeBadge = (classification?: string | null) => {
  if (!classification) return null;
  const c = classification.toLowerCase();
  if (c.includes('good_process_good_outcome') || c === 'deserved_win') return <Badge variant="active">EARNED WIN (Good Process + Win)</Badge>;
  if (c.includes('good_process_bad_outcome') || c === 'bad_luck') return <Badge variant="warn">BAD BREAK (Good Process + Loss)</Badge>;
  if (c.includes('bad_process_good_outcome') || c === 'dumb_luck') return <Badge variant="warn">DUMB LUCK (Flawed Process + Win)</Badge>;
  if (c.includes('bad_process_bad_outcome') || c === 'deserved_loss') return <Badge variant="neutral">DESERVED LOSS (Flawed Process + Loss)</Badge>;
  return <span className="stamp-badge" style={{ fontSize: '11px' }}>{classification.toUpperCase()}</span>;
};

export const MemoryReflectionsView: React.FC<{ reflections: DecisionReflectionItem[] }> = ({ reflections }) => (
  <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
    {reflections.length === 0 ? (
      <Card padding="36px" variant="gray">
        <div style={{ textAlign: 'center', color: 'var(--color-ink-soft)' }}>
          — No decision reflections matching current filter criteria —
        </div>
      </Card>
    ) : (
      reflections.map((ref) => {
        const isWin = ref.outcome_pnl_usd && ref.outcome_pnl_usd > 0;
        const cardVariant = isWin ? 'green' : ref.is_paper_whatif ? 'yellow' : 'salmon';
        return (
          <Card key={ref.id} padding="14px 18px" variant={cardVariant}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '8px', marginBottom: '8px' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                <Badge variant="active">{ref.symbol}</Badge>
                <Badge variant={ref.decision === 'buy' ? 'active' : 'warn'}>{ref.decision.toUpperCase()}</Badge>
                {ref.is_paper_whatif ? (
                  <Badge variant="warn">WHAT-IF: {ref.whatif_reason || 'UNEXECUTED'}</Badge>
                ) : (
                  <span style={{ fontWeight: 800, fontSize: 'var(--text-body-sm)', color: isWin ? 'var(--color-ledger-green)' : 'var(--color-ledger-red)' }}>
                    {fmt.usd(ref.outcome_pnl_usd || 0, true)}
                  </span>
                )}
                {ref.alpha_return !== null && ref.alpha_return !== undefined && (
                  <span style={{ fontSize: 'var(--text-xs)', fontWeight: 'bold', color: ref.alpha_return >= 0 ? 'var(--color-ledger-green)' : 'var(--color-ledger-red)' }}>
                    α: {(ref.alpha_return * 100).toFixed(2)}%
                  </span>
                )}
                {ref.exit_reason && <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)' }}>· Exit: {ref.exit_reason}</span>}
              </div>

              <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                {renderProcessOutcomeBadge(ref.outcome_process_classification)}
                {ref.macro_thesis_correct !== null && ref.macro_thesis_correct !== undefined && (
                  <Badge variant={ref.macro_thesis_correct ? 'active' : 'warn'}>{ref.macro_thesis_correct ? 'THESIS CORRECT' : 'THESIS FAILED'}</Badge>
                )}
                {ref.process_was_sound !== null && ref.process_was_sound !== undefined && (
                  <Badge variant={ref.process_was_sound ? 'active' : 'warn'}>{ref.process_was_sound ? 'SOUND PROCESS' : 'FLAWED PROCESS'}</Badge>
                )}
                {ref.debate_verdict && (
                  <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)' }}>DEBATE: <strong>{ref.debate_verdict.toUpperCase()}</strong></span>
                )}
              </div>
            </div>

            {ref.rationale_summary && (
              <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)', marginBottom: '8px' }}>
                <strong>Original Thesis:</strong> {ref.rationale_summary}
              </div>
            )}

            <div style={{ background: 'var(--color-paper-raised)', border: '1px solid var(--color-rule)', borderRadius: 'var(--radius-sm)', padding: '10px 12px', fontSize: 'var(--text-body-sm)', lineHeight: '1.5', color: 'var(--color-ink)' }}>
              {ref.reflection_text && <div>{ref.reflection_text}</div>}
              {ref.specific_lesson && (
                <div style={{ marginTop: ref.reflection_text ? '6px' : 0, fontWeight: 600 }}>
                  <span style={{ color: 'var(--color-brass)' }}>LESSON:</span> {ref.specific_lesson}
                </div>
              )}
            </div>

            {ref.next_trade_adjustment && (
              <div style={{ marginTop: '8px', fontSize: 'var(--text-xs)', color: 'var(--color-brass)' }}>
                <strong>NEXT TRADE ADJUSTMENT:</strong> {ref.next_trade_adjustment}
              </div>
            )}
          </Card>
        );
      })
    )}
  </div>
);
