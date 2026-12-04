import React from 'react';
import type { DebateOutcomeItem } from '../../../types/openapi';
import { cleanDisplayText } from '../../../lib/editorialFormatters';
import {
  StructuredThesisView,
  PhasedRationaleView,
  SpecialistMatrixItemView,
} from '../../ui/EditorialViews';
import {
  TrendingUp,
  TrendingDown,
  Scale,
  Clock,
  ChevronDown,
  ChevronUp,
} from 'lucide-react';

interface DebateOutcomeCardProps {
  item: DebateOutcomeItem;
  isExpanded: boolean;
  onToggleExpand: (id: number) => void;
}

function statusPillClass(status: string): string {
  const lower = status.toLowerCase();
  if (lower === 'executed' || lower === 'approved') return 'ws-pill ws-pill--gain';
  if (lower === 'rejected' || lower === 'failed') return 'ws-pill ws-pill--loss';
  return 'ws-pill';
}

export const DebateOutcomeCard: React.FC<DebateOutcomeCardProps> = ({
  item,
  isExpanded,
  onToggleExpand,
}) => {
  const isBuy = item.decision?.toLowerCase() === 'buy';
  const rawConf = item.confidence ?? 0;
  const confVal = rawConf <= 1 && rawConf > 0 ? rawConf * 100 : rawConf;
  const adj = item.specialist_adjudication;
  const dec = (item.decision || 'HOLD').toLowerCase();
  const dirPillClass = dec === 'buy' ? 'ws-pill ws-pill--gain' : dec === 'sell' ? 'ws-pill ws-pill--loss' : 'ws-pill';

  return (
    <div className="ws-surface">
      <div
        onClick={() => onToggleExpand(item.id)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            onToggleExpand(item.id);
          }
        }}
        role="button"
        tabIndex={0}
        aria-expanded={isExpanded}
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          cursor: 'pointer',
          userSelect: 'none',
          flexWrap: 'wrap',
          gap: '12px',
          padding: '12px 16px',
          background: isExpanded ? 'var(--color-well)' : 'transparent',
          borderBottom: isExpanded ? '1px solid var(--color-rule-soft)' : 'none',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: '12px', flexWrap: 'wrap' }}>
          <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '14.5px', color: 'var(--color-ink)' }}>
            {item.symbol}
          </strong>

          <span className={dirPillClass}>
            {dec === 'buy' ? <TrendingUp size={11} /> : dec === 'sell' ? <TrendingDown size={11} /> : null}
            {dec.toUpperCase()}
          </span>

          <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
            <span style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)' }}>Conviction</span>
            <span className="tabular-nums" style={{ fontSize: '12px', fontWeight: 600, color: 'var(--color-ink)', fontFamily: 'var(--font-mono)' }}>
              {item.confidence !== null && item.confidence !== undefined ? `${confVal.toFixed(0)}%` : '—'}
            </span>
            <div style={{ width: '48px', height: '4px', borderRadius: '99px', background: 'var(--color-rule-soft)', overflow: 'hidden' }}>
              <div
                style={{
                  width: `${Math.min(100, Math.max(0, confVal))}%`,
                  height: '100%',
                  background: isBuy ? 'var(--color-gain)' : 'var(--color-loss)',
                }}
              />
            </div>
          </div>

          {item.confluence_score !== null && item.confluence_score !== undefined && (
            <span className="tabular-nums" style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
              Confluence <strong style={{ color: 'var(--color-ink)' }}>{item.confluence_score}</strong>
            </span>
          )}

          {item.risk_multiplier !== null && item.risk_multiplier !== undefined && (
            <span className="tabular-nums" style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
              Risk <strong style={{ color: 'var(--color-ink-secondary)' }}>{item.risk_multiplier}x</strong>
            </span>
          )}
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
          {item.execution_status && (
            <span className={statusPillClass(item.execution_status)}>
              {item.execution_status.toUpperCase()}
            </span>
          )}
          <span className="tabular-nums" style={{ fontSize: '11px', color: 'var(--color-ink-muted)', display: 'inline-flex', alignItems: 'center', gap: '4px', fontFamily: 'var(--font-mono)' }}>
            <Clock size={11} />
            {item.generated_at ? new Date(item.generated_at).toLocaleString() : '—'}
          </span>
          {isExpanded ? <ChevronUp size={15} color="var(--color-ink-muted)" /> : <ChevronDown size={15} color="var(--color-ink-muted)" />}
        </div>
      </div>

      {isExpanded && (
        <div style={{ display: 'flex', flexDirection: 'column' }}>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', borderBottom: '1px solid var(--color-rule-soft)' }}>
            <div style={{ padding: '16px 18px', borderRight: '1px solid var(--color-rule-soft)', display: 'flex', flexDirection: 'column', gap: '10px' }}>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                <span style={{ fontSize: '11px', fontWeight: 700, letterSpacing: '0.03em', color: 'var(--color-gain)', textTransform: 'uppercase' }}>
                  Bull Case · Proponent
                </span>
                <TrendingUp size={13} color="var(--color-gain)" />
              </div>
              <StructuredThesisView content={item.debate_bull_thesis} type="bull" symbol={item.symbol} />
            </div>

            <div style={{ padding: '16px 18px', display: 'flex', flexDirection: 'column', gap: '10px' }}>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                <span style={{ fontSize: '11px', fontWeight: 700, letterSpacing: '0.03em', color: 'var(--color-loss)', textTransform: 'uppercase' }}>
                  Bear Case · Dissent
                </span>
                <TrendingDown size={13} color="var(--color-loss)" />
              </div>
              <StructuredThesisView content={item.debate_bear_dissent} type="bear" symbol={item.symbol} />
            </div>
          </div>

          <div style={{ padding: '16px 18px', background: 'var(--color-well)', display: 'flex', flexDirection: 'column', gap: '12px' }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '8px' }}>
              <span className="ws-pill ws-pill--info">
                <Scale size={12} />
                Chief Risk Judge · {cleanDisplayText(item.debate_verdict || item.decision?.toUpperCase() || 'ADJUDICATED')}
              </span>
              <span className="tabular-nums" style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                Record #{item.id}
              </span>
            </div>

            {(item.debate_reason || item.rationale) && (
              <blockquote
                style={{
                  margin: 0,
                  paddingLeft: '12px',
                  borderLeft: '2px solid var(--color-ink)',
                  fontFamily: 'var(--font-sans)',
                  fontSize: '13.5px',
                  lineHeight: 1.6,
                  color: 'var(--color-ink)',
                }}
              >
                “{cleanDisplayText(item.debate_reason || item.rationale)}”
              </blockquote>
            )}

            {item.rationale && item.debate_reason && item.rationale !== item.debate_reason && (
              <div style={{ paddingTop: '10px', borderTop: '1px solid var(--color-rule-soft)' }}>
                <div style={{ fontSize: '11px', fontWeight: 600, color: 'var(--color-ink-muted)', marginBottom: '8px', textTransform: 'uppercase' }}>
                  Detailed Synthesis &amp; Regime Audit
                </div>
                <PhasedRationaleView text={item.rationale} variant="broadsheet" />
              </div>
            )}

            {Boolean(adj) && (
              <div style={{ paddingTop: '10px', borderTop: '1px solid var(--color-rule-soft)' }}>
                <div style={{ fontSize: '11px', fontWeight: 600, color: 'var(--color-ink-muted)', marginBottom: '10px', textTransform: 'uppercase' }}>
                  Specialist Adjudication Matrix
                </div>
                {typeof adj === 'object' ? (
                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(240px, 1fr))', gap: '10px' }}>
                    {Object.entries(adj as Record<string, unknown>).map(([k, v]) => (
                      <SpecialistMatrixItemView key={k} labelKey={k} value={v} />
                    ))}
                  </div>
                ) : (
                  <div style={{ fontSize: '12px', color: 'var(--color-ink-secondary)', lineHeight: 1.6 }}>
                    {cleanDisplayText(adj)}
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
};
