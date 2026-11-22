import React from 'react';
import { Badge } from '../../ui/Badge';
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
  Award,
} from 'lucide-react';

interface DebateOutcomeCardProps {
  item: DebateOutcomeItem;
  isExpanded: boolean;
  onToggleExpand: (id: number) => void;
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
  const badgeVariant = dec === 'buy' ? 'buy' : dec === 'sell' ? 'sell' : 'neutral';

  return (
    <div
      className="editorial-section swiss-crosshair"
      style={{
        border: '1px solid var(--color-rule)',
        background: 'var(--color-paper-raised)',
      }}
    >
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
          padding: '14px 18px',
          background: isExpanded ? 'var(--color-paper)' : 'transparent',
          borderBottom: isExpanded ? '1px solid var(--color-rule)' : 'none',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: '16px', flexWrap: 'wrap' }}>
          <div
            style={{
              fontFamily: 'var(--font-display)',
              fontSize: '20px',
              color: 'var(--color-ink)',
              display: 'flex',
              alignItems: 'center',
              gap: '10px',
            }}
          >
            {item.symbol}
            <Badge variant={badgeVariant} size="sm">
              {dec === 'buy' ? (
                <TrendingUp size={11} style={{ marginRight: 3 }} />
              ) : dec === 'sell' ? (
                <TrendingDown size={11} style={{ marginRight: 3 }} />
              ) : null}
              {dec.toUpperCase()}
            </Badge>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <span className="editorial-kicker">CONVICTION</span>
            <span
              className="tabular-nums"
              style={{
                fontSize: '12px',
                fontWeight: 600,
                color: 'var(--color-ink)',
                fontFamily: 'var(--font-precision)',
              }}
            >
              {item.confidence !== null && item.confidence !== undefined ? `${confVal.toFixed(0)}%` : '—'}
            </span>
            <div style={{ width: '56px', height: '3px', background: 'var(--color-rule)', overflow: 'hidden' }}>
              <div
                style={{
                  width: `${Math.min(100, Math.max(0, confVal))}%`,
                  height: '100%',
                  background: isBuy ? 'var(--color-profit)' : 'var(--color-loss)',
                }}
              />
            </div>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
            <span className="editorial-kicker">CONFLUENCE</span>
            <span
              className="tabular-nums"
              style={{
                fontSize: '12px',
                fontWeight: 600,
                color: 'var(--color-ink)',
                fontFamily: 'var(--font-precision)',
              }}
            >
              {item.confluence_score !== null && item.confluence_score !== undefined ? item.confluence_score : '—'}
            </span>
          </div>

          {item.risk_multiplier !== null && item.risk_multiplier !== undefined && (
            <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
              <span className="editorial-kicker">RISK MULT</span>
              <span
                className="tabular-nums"
                style={{
                  fontSize: '12px',
                  fontWeight: 600,
                  color: 'var(--color-ink-soft)',
                  fontFamily: 'var(--font-precision)',
                }}
              >
                {item.risk_multiplier}x
              </span>
            </div>
          )}
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
          {item.execution_status && (
            <Badge variant="neutral" size="sm">
              {item.execution_status}
            </Badge>
          )}
          <div
            style={{
              fontSize: '11px',
              color: 'var(--color-ink-muted)',
              display: 'flex',
              alignItems: 'center',
              gap: '4px',
              fontFamily: 'var(--font-precision)',
            }}
          >
            <Clock size={11} />
            {item.generated_at ? new Date(item.generated_at).toLocaleString() : '—'}
          </div>
          {isExpanded ? <ChevronUp size={15} /> : <ChevronDown size={15} />}
        </div>
      </div>

      {isExpanded && (
        <div style={{ display: 'flex', flexDirection: 'column' }}>
          <div
            style={{
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))',
              borderBottom: '1px solid var(--color-rule)',
            }}
          >
            <div
              style={{
                padding: '18px 20px',
                borderRight: '1px solid var(--color-rule)',
                display: 'flex',
                flexDirection: 'column',
                gap: '10px',
              }}
            >
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                <span className="editorial-kicker" style={{ color: 'var(--color-profit)' }}>
                  I. BULLISH THESIS — PROPONENT
                </span>
                <TrendingUp size={13} color="var(--color-profit)" />
              </div>
              <div style={{ fontSize: '13px', color: 'var(--color-ink)', lineHeight: 1.65 }}>
                <StructuredThesisView content={item.debate_bull_thesis} type="bull" symbol={item.symbol} />
              </div>
            </div>

            <div
              style={{
                padding: '18px 20px',
                display: 'flex',
                flexDirection: 'column',
                gap: '10px',
              }}
            >
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                <span className="editorial-kicker" style={{ color: 'var(--color-loss)' }}>
                  II. BEARISH COUNTER-THESIS — DISSENT
                </span>
                <TrendingDown size={13} color="var(--color-loss)" />
              </div>
              <div style={{ fontSize: '13px', color: 'var(--color-ink)', lineHeight: 1.65 }}>
                <StructuredThesisView content={item.debate_bear_dissent} type="bear" symbol={item.symbol} />
              </div>
            </div>
          </div>

          <div
            style={{
              padding: '18px 20px',
              background: 'var(--color-paper)',
              display: 'flex',
              flexDirection: 'column',
              gap: '12px',
            }}
          >
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '8px' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                <Scale size={14} color="var(--color-accent)" />
                <span className="editorial-kicker" style={{ color: 'var(--color-accent)' }}>
                  III. CHIEF RISK JUDGE VERDICT — {cleanDisplayText(item.debate_verdict || item.decision?.toUpperCase() || 'ADJUDICATED')}
                </span>
              </div>
              <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                <Award size={13} color="var(--color-ink-muted)" />
                <span style={{ fontSize: '11px', fontFamily: 'var(--font-precision)', color: 'var(--color-ink-muted)' }}>
                  RECORD #{item.id}
                </span>
              </div>
            </div>

            {(item.debate_reason || item.rationale) && (
              <blockquote
                style={{
                  margin: 0,
                  paddingLeft: '14px',
                  borderLeft: '2px solid var(--color-accent)',
                  fontFamily: 'var(--font-display)',
                  fontSize: '16px',
                  lineHeight: 1.5,
                  color: 'var(--color-ink)',
                }}
              >
                “{cleanDisplayText(item.debate_reason || item.rationale)}”
              </blockquote>
            )}

            {item.rationale && item.debate_reason && item.rationale !== item.debate_reason && (
              <div style={{ paddingTop: '10px', borderTop: '1px solid var(--color-rule)' }}>
                <div className="editorial-kicker" style={{ marginBottom: '8px' }}>
                  DETAILED SYNTHESIS &amp; REGIME AUDIT
                </div>
                <PhasedRationaleView text={item.rationale} variant="broadsheet" />
              </div>
            )}

            {Boolean(adj) && (
              <div style={{ paddingTop: '12px', borderTop: '1px solid var(--color-rule)' }}>
                <div className="editorial-kicker" style={{ marginBottom: '10px' }}>
                  IV. SPECIALIST DIALECTIC ADJUDICATION MATRIX
                </div>
                {typeof adj === 'object' ? (
                  <div
                    style={{
                      display: 'grid',
                      gridTemplateColumns: 'repeat(auto-fill, minmax(230px, 1fr))',
                      gap: '10px',
                    }}
                  >
                    {Object.entries(adj as Record<string, unknown>).map(([k, v]) => (
                      <SpecialistMatrixItemView key={k} labelKey={k} value={v} />
                    ))}
                  </div>
                ) : (
                  <div style={{ fontSize: '12px', color: 'var(--color-ink-soft)', lineHeight: 1.6 }}>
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
