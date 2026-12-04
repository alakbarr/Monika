import React from 'react';
import { EmptyState } from '../../ui/EmptyState';
import { TrendingUp, TrendingDown, Minus } from 'lucide-react';

const BIAS_ICON: Record<string, React.ReactNode> = {
  bullish: <TrendingUp size={15} color="var(--color-gain)" />,
  bearish: <TrendingDown size={15} color="var(--color-loss)" />,
  neutral: <Minus size={15} color="var(--color-ink-muted)" />,
};

const BIAS_PILL: Record<string, string> = {
  bullish: 'ws-pill ws-pill--gain',
  bearish: 'ws-pill ws-pill--loss',
  neutral: 'ws-pill',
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

function impactPillClass(impact: string): string {
  const lower = impact.toLowerCase();
  if (lower === 'high') return 'ws-pill ws-pill--loss';
  if (lower === 'medium') return 'ws-pill ws-pill--warn';
  return 'ws-pill';
}

export const MacroCalendarBiasRow: React.FC<MacroCalendarBiasRowProps> = ({
  macroEvents,
  currencyBias,
  pricedInAssessment,
  contrarianOpportunities,
}) => (
  <>
    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(340px, 1fr))', gap: '16px' }}>
      <div className="ws-surface">
        <div className="ws-section-head">
          <span className="ws-section-title">Macroeconomic Calendar &amp; Releases</span>
          <span className="ws-section-sub tabular-nums">{macroEvents.length} events</span>
        </div>
        {macroEvents.length === 0 ? (
          <div style={{ padding: '24px', textAlign: 'center', color: 'var(--color-ink-muted)', fontSize: '12px' }}>
            No high-impact macroeconomic releases scheduled for this session.
          </div>
        ) : (
          <div style={{ maxHeight: '340px', overflowY: 'auto' }}>
            <table className="ws-clean-table">
              <thead>
                <tr>
                  <th scope="col" style={{ textAlign: 'left' }}>Time</th>
                  <th scope="col" style={{ textAlign: 'left' }}>Ccy</th>
                  <th scope="col" style={{ textAlign: 'left' }}>Event</th>
                  <th scope="col" style={{ textAlign: 'right' }}>Fcst / Act</th>
                  <th scope="col" style={{ textAlign: 'right' }}>Impact</th>
                </tr>
              </thead>
              <tbody>
                {macroEvents.map((evt, idx) => (
                  <tr key={idx}>
                    <td className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-ink-muted)', whiteSpace: 'nowrap' }}>
                      {evt.time}
                    </td>
                    <td>
                      <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>{evt.currency}</span>
                    </td>
                    <td style={{ color: 'var(--color-ink)', fontSize: '12.5px' }}>{evt.event}</td>
                    <td className="tabular-nums" style={{ textAlign: 'right', fontFamily: 'var(--font-mono)', fontSize: '11.5px', whiteSpace: 'nowrap' }}>
                      {evt.actual ? (
                        <strong style={{ color: 'var(--color-gain)' }}>Act: {evt.actual}</strong>
                      ) : (
                        <span style={{ color: 'var(--color-ink-muted)' }}>Fcst: {evt.forecast}</span>
                      )}
                    </td>
                    <td style={{ textAlign: 'right' }}>
                      <span className={impactPillClass(evt.impact)}>{evt.impact.toUpperCase()}</span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div className="ws-surface">
        <div className="ws-section-head">
          <span className="ws-section-title">Fundamental Currency Bias Matrix</span>
        </div>
        <div className="ws-section-body">
          {currencyBias ? (
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(100px, 1fr))', gap: '8px' }}>
              {Object.entries(currencyBias).map(([currency, bias]) => {
                const key = bias.toLowerCase();
                return (
                  <div key={currency} className="ws-mini-card" style={{ textAlign: 'center', display: 'flex', flexDirection: 'column', alignItems: 'center', gap: '5px' }}>
                    <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '13px', color: 'var(--color-ink)' }}>{currency}</strong>
                    <div>{BIAS_ICON[key] || <Minus size={15} color="var(--color-ink-muted)" />}</div>
                    <span className={BIAS_PILL[key] || 'ws-pill'}>{bias.toUpperCase()}</span>
                  </div>
                );
              })}
            </div>
          ) : (
            <EmptyState
              title="UNVERIFIED — NO MACRO DATA"
              message="Currency macro directional biases will appear once live Macro Brief telemetry is synchronized."
            />
          )}
        </div>
      </div>
    </div>

    {Boolean(pricedInAssessment || contrarianOpportunities) && (
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))', gap: '16px' }}>
        {pricedInAssessment != null && (() => {
          const pia = pricedInAssessment as { dominant_driver?: string; priced_in_score?: number; sell_the_news_risk?: string };
          return (
            <div className="ws-surface">
              <div className="ws-section-head">
                <span className="ws-section-title">Macro Priced-In Assessment</span>
              </div>
              <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '8px', fontSize: '12.5px' }}>
                {typeof pricedInAssessment === 'object' ? (
                  <>
                    {pia.dominant_driver && <div><strong>Dominant Driver:</strong> {pia.dominant_driver}</div>}
                    {pia.priced_in_score != null && (
                      <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                        <strong>Priced-In Score:</strong>
                        <span className={pia.priced_in_score >= 8 ? 'ws-pill ws-pill--loss' : pia.priced_in_score >= 5 ? 'ws-pill ws-pill--warn' : 'ws-pill ws-pill--gain'}>
                          {pia.priced_in_score} / 10
                        </span>
                      </div>
                    )}
                    {pia.sell_the_news_risk && <div><strong>Sell-The-News Risk:</strong> {pia.sell_the_news_risk}</div>}
                  </>
                ) : (
                  <div>{String(pricedInAssessment)}</div>
                )}
              </div>
            </div>
          );
        })()}

        {contrarianOpportunities != null && (
          <div className="ws-surface">
            <div className="ws-section-head">
              <span className="ws-section-title">Contrarian Asymmetry Alerts</span>
            </div>
            <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '8px', fontSize: '12.5px' }}>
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
                    <div key={i} className="ws-mini-card">
                      {typeof rawOpp === 'object' && rawOpp !== null ? (
                        <>
                          <strong style={{ color: 'var(--color-ink)' }}>{opp.asset || opp.opportunity || `Opportunity #${i + 1}`}</strong>
                          <div style={{ color: 'var(--color-ink-secondary)', marginTop: '2px' }}>
                            {opp.rationale || opp.description || opp.summary || 'Contrarian divergence detected.'}
                          </div>
                        </>
                      ) : (
                        <div>{String(rawOpp)}</div>
                      )}
                    </div>
                  );
                })}
            </div>
          </div>
        )}
      </div>
    )}
  </>
);
