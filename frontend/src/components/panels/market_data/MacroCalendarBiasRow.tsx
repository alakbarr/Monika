import React from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import { EmptyState } from '../../ui/EmptyState';
import { TrendingUp, TrendingDown, Minus } from 'lucide-react';

const BIAS_ICON: Record<string, React.ReactNode> = {
  bullish: <TrendingUp size={18} color="var(--color-profit)" />,
  bearish: <TrendingDown size={18} color="var(--color-loss)" />,
  neutral: <Minus size={18} color="var(--color-ink-muted)" />,
};

const BIAS_COLOR: Record<string, string> = {
  bullish: 'var(--color-profit)',
  bearish: 'var(--color-loss)',
  neutral: 'var(--color-ink-muted)',
};

export interface MacroEventRow {
  time: string;
  currency: string;
  event: string;
  impact: string;
  forecast: string;
  previous: string;
  actual: string | null | undefined;
  surprise: number | null | undefined;
}

interface MacroCalendarBiasRowProps {
  macroEvents: MacroEventRow[];
  currencyBias: Record<string, string> | undefined;
  pricedInAssessment: unknown;
  contrarianOpportunities: unknown;
}

export const MacroCalendarBiasRow: React.FC<MacroCalendarBiasRowProps> = ({
  macroEvents,
  currencyBias,
  pricedInAssessment,
  contrarianOpportunities,
}) => (
  <>
    <div style={{ display: 'grid', gridTemplateColumns: '1.2fr 1fr', gap: '20px' }}>
      <Card title="MACROECONOMIC ECONOMIC CALENDAR & RELEASES" variant="yellow">
        <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
          {macroEvents.length === 0 ? (
            <div style={{ padding: '24px', textAlign: 'center', color: 'var(--color-ink-soft)', fontSize: '11px' }}>
              — No high-impact macroeconomic releases scheduled for this session —
            </div>
          ) : (
            macroEvents.map((evt, idx) => (
              <div
                key={idx}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  padding: '8px 12px',
                  background: 'var(--color-paper)',
                  border: '1px solid var(--color-rule)',
                  borderRadius: '2px',
                  fontSize: '11px',
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
                  <span className="tabular-nums" style={{ fontWeight: 800, color: 'var(--color-warn)', background: 'var(--color-warn-bg)', padding: '2px 5px', borderRadius: '2px' }}>
                    {evt.time}
                  </span>
                  <span style={{ fontWeight: 800, color: 'var(--color-brass)', background: 'var(--color-surface)', padding: '2px 6px', borderRadius: '2px', border: '1px solid var(--color-rule)' }}>
                    {evt.currency}
                  </span>
                  <span style={{ color: 'var(--color-ink)' }}>{evt.event}</span>
                </div>
                <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
                  {evt.actual && (
                    <span className="tabular-nums" style={{ color: 'var(--color-profit)', fontWeight: 700 }}>
                      Act: {evt.actual}
                    </span>
                  )}
                  <span className="tabular-nums" style={{ color: 'var(--color-ink-soft)' }}>Fcst: {evt.forecast}</span>
                  <Badge variant={evt.impact === 'high' ? 'error' : 'warn'} size="sm">{evt.impact.toUpperCase()}</Badge>
                </div>
              </div>
            ))
          )}
        </div>
      </Card>

      <Card title="FUNDAMENTAL CURRENCY BIAS MATRIX" variant="green">
        {currencyBias ? (
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(85px, 1fr))', gap: '8px' }}>
            {Object.entries(currencyBias).map(([currency, bias]) => (
              <div
                key={currency}
                style={{
                  background: 'var(--color-paper)',
                  borderRadius: '2px',
                  padding: '8px',
                  textAlign: 'center',
                  border: `1px solid ${
                    bias === 'bullish' ? 'var(--color-ledger-green)' : bias === 'bearish' ? 'var(--color-ledger-red)' : 'var(--color-rule)'
                  }`,
                  display: 'flex',
                  flexDirection: 'column',
                  alignItems: 'center',
                  gap: '4px',
                }}
              >
                <div style={{ fontWeight: 800, fontSize: '13px', color: 'var(--color-ink)' }}>{currency}</div>
                <div>{BIAS_ICON[bias] || <Minus size={16} color="var(--color-ink-soft)" />}</div>
                <div style={{ fontSize: '11px', color: BIAS_COLOR[bias] || 'var(--color-ink-soft)', fontWeight: 'bold', textTransform: 'uppercase' }}>
                  {bias}
                </div>
              </div>
            ))}
          </div>
        ) : (
          <EmptyState
            title="UNVERIFIED — NO MACRO DATA"
            message="Currency macro directional biases will appear once live Macro Brief telemetry is synchronized."
          />
        )}
      </Card>
    </div>

    {Boolean(pricedInAssessment || contrarianOpportunities) && (
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '20px' }}>
        {pricedInAssessment != null && (() => {
          const pia = pricedInAssessment as { dominant_driver?: string; priced_in_score?: number; sell_the_news_risk?: string };
          return (
            <Card title="MACRO PRICED-IN ASSESSMENT" variant="blue">
              <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', fontSize: '12px', color: 'var(--color-ink)' }}>
                {typeof pricedInAssessment === 'object' ? (
                  <>
                    {pia.dominant_driver && <div><strong>Dominant Driver:</strong> {pia.dominant_driver}</div>}
                    {pia.priced_in_score != null && (
                      <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                        <strong>Priced-In Score:</strong>
                        <Badge variant={pia.priced_in_score >= 8 ? 'error' : pia.priced_in_score >= 5 ? 'warn' : 'profit'}>
                          {pia.priced_in_score} / 10
                        </Badge>
                      </div>
                    )}
                    {pia.sell_the_news_risk && <div><strong>Sell-The-News Risk:</strong> {pia.sell_the_news_risk}</div>}
                  </>
                ) : (
                  <div>{String(pricedInAssessment)}</div>
                )}
              </div>
            </Card>
          );
        })()}

        {contrarianOpportunities != null && (
          <Card title="CONTRARIAN ASYMMETRY ALERTS" variant="coral">
            <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', fontSize: '12px' }}>
              {Array.isArray(contrarianOpportunities) &&
                contrarianOpportunities.map((rawOpp: unknown, i: number) => {
                  const opp = (rawOpp && typeof rawOpp === 'object' ? rawOpp : {}) as {
                    asset?: string;
                    opportunity?: string;
                    rationale?: string;
                    description?: string;
                    summary?: string;
                  };
                  return (
                    <div key={i} style={{ padding: '6px 8px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', borderRadius: '2px' }}>
                      {typeof rawOpp === 'object' && rawOpp !== null ? (
                        <>
                          <div style={{ fontWeight: 800, color: 'var(--color-brass)' }}>{opp.asset || opp.opportunity || `Opportunity #${i + 1}`}</div>
                          <div style={{ color: 'var(--color-ink-soft)', marginTop: '2px' }}>
                            {opp.rationale || opp.description || opp.summary || 'Contrarian divergence detected.'}
                          </div>
                        </>
                      ) : (
                        <div style={{ color: 'var(--color-ink)' }}>{String(rawOpp)}</div>
                      )}
                    </div>
                  );
                })}
            </div>
          </Card>
        )}
      </div>
    )}
  </>
);
