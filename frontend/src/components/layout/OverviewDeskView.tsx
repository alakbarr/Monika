import React, { Suspense } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { Skeleton } from '../ui/Skeleton';
import { Badge } from '../ui/Badge';
import { CockpitBar } from '../panels/CockpitBar';
import { PositionsTable } from '../panels/PositionsTable';
import type { AnalysisItem, BriefItem } from '../../types/openapi';

const CandlestickChart = React.lazy(() =>
  import('../charts/CandlestickChart').then((m) => ({ default: m.CandlestickChart }))
);

const formatMacroNarrative = (raw?: string | null): string => {
  if (!raw) return '';
  let text = raw.replace(/([^\n])\s*(###+\s+)/g, '$1\n\n$2');
  text = text.replace(
    /(###+\s+[^\n#]+?)(?=\s+(?:Global|Monetary|Yield|Commodities|Tactical|The|In|Across|[A-Z][a-z]+ markets))/g,
    '$1\n\n'
  );
  return text;
};

interface OverviewDeskViewProps {
  brief: BriefItem | null;
  latestDispatch: AnalysisItem | null;
  selectedSymbol: string;
  showSmcChart: boolean;
  onToggleSmcChart: () => void;
  onOpenDossier: (item: AnalysisItem) => void;
  onOpenBriefTab: (tab: string) => void;
}

export const OverviewDeskView: React.FC<OverviewDeskViewProps> = ({
  brief,
  latestDispatch,
  selectedSymbol,
  showSmcChart,
  onToggleSmcChart,
  onOpenDossier,
  onOpenBriefTab,
}) => (
  <div style={{ display: 'flex', flexDirection: 'column', gap: '36px' }}>
    <CockpitBar showSmcChart={showSmcChart} onToggleSmcChart={onToggleSmcChart} />

    {showSmcChart && (
      <section className="editorial-section swiss-crosshair" style={{ borderTop: '1px solid var(--color-rule)', paddingTop: '20px' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '14px' }}>
          <span className="section-kicker">
            MULTI-ASSET SMC STRUCTURE &amp; TIMESFM FORECAST CONE · {selectedSymbol || 'EURUSD'}
          </span>
        </div>
        <Suspense fallback={<Skeleton height="440px" />}>
          <CandlestickChart
            key={selectedSymbol || 'EURUSD'}
            initialSymbol={selectedSymbol || 'EURUSD'}
            initialTimeframe="H4"
            height={440}
          />
        </Suspense>
      </section>
    )}

    <div className="overview-grid">
      <div>
        <PositionsTable />
      </div>

      <aside
        className="overview-aside"
        style={{ borderLeft: '1px solid var(--color-rule)', paddingLeft: '28px', display: 'flex', flexDirection: 'column', gap: '28px' }}
      >
        <section className="editorial-section swiss-crosshair" style={{ padding: '20px 24px', display: 'flex', flexDirection: 'column', gap: '14px' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '2px' }}>
            <span className="section-kicker">LATEST INVESTMENT DISPATCH</span>
            {latestDispatch && (() => {
              const d = (latestDispatch.decision || 'wait').toLowerCase();
              const variant = d === 'buy' || d === 'sell' || d === 'wait' || d === 'avoid' ? d : 'wait';
              return <Badge variant={variant}>{(latestDispatch.decision || 'WAIT').toUpperCase()}</Badge>;
            })()}
          </div>

          {latestDispatch ? (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
              <h2 style={{ margin: 0, fontFamily: 'var(--font-editorial)', fontSize: '24px', fontWeight: 500, color: 'var(--color-ink)', lineHeight: 1.25 }}>
                {latestDispatch.symbol} —{' '}
                {latestDispatch.decision?.toUpperCase() === 'BUY'
                  ? 'Institutional Accumulation & Bullish Confluence'
                  : latestDispatch.decision?.toUpperCase() === 'SELL'
                    ? 'Distribution Supply Zone & Downside Asymmetry'
                    : 'Equilibrium Consolidation & Patience Protocol'}
              </h2>

              <blockquote
                style={{
                  margin: 0,
                  padding: '14px 18px',
                  background: 'var(--color-surface-well)',
                  borderLeft: '3px solid var(--color-ink)',
                  borderRadius: '0 var(--radius-xs) var(--radius-xs) 0',
                  fontFamily: 'var(--font-editorial)',
                  fontStyle: 'italic',
                  fontSize: '17px',
                  color: 'var(--color-ink-secondary)',
                  lineHeight: 1.5,
                }}
              >
                “{latestDispatch.rationale || 'Awaiting next multi-agent dialectic synthesis.'}”
              </blockquote>

              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  paddingTop: '12px',
                  borderTop: '1px solid var(--color-rule)',
                  fontFamily: 'var(--font-mono)',
                  fontSize: 'var(--text-xs)',
                  color: 'var(--color-ink-muted)',
                }}
              >
                <span>
                  CONFIDENCE:{' '}
                  <strong style={{ color: 'var(--color-ink)' }}>
                    {latestDispatch.confidence != null
                      ? `${(latestDispatch.confidence <= 1 ? latestDispatch.confidence * 100 : latestDispatch.confidence).toFixed(0)}%`
                      : '—'}
                  </strong>
                </span>
                <button type="button" onClick={() => onOpenDossier(latestDispatch)} className="editorial-btn" style={{ padding: '4px 10px' }}>
                  OPEN DOSSIER →
                </button>
              </div>
            </div>
          ) : (
            <div style={{ padding: '24px 0', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)', fontSize: 'var(--text-xs)' }}>
              — No intelligence dispatch archived yet —
            </div>
          )}
        </section>

        <section className="editorial-section swiss-crosshair" style={{ padding: '20px 24px', display: 'flex', flexDirection: 'column', gap: '14px' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <span className="section-kicker">MACRO REGIME &amp; DAILY BRIEF</span>
            <button type="button" onClick={() => onOpenBriefTab('brief')} className="editorial-btn" style={{ padding: '4px 10px' }}>
              FULL BRIEF →
            </button>
          </div>

          {brief?.structured &&
            (brief.structured.risk_sentiment ||
              brief.structured.yield_curve_regime ||
              brief.structured.systemic_liquidity_trend ||
              brief.structured.key_data_points_used?.vix_close != null) && (
              <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
                {brief.structured.risk_sentiment && (
                  <span
                    style={{
                      padding: '2px 7px',
                      fontSize: '11px',
                      fontFamily: 'var(--font-mono)',
                      fontWeight: 600,
                      background:
                        brief.structured.risk_sentiment === 'risk-off'
                          ? 'var(--color-loss-soft)'
                          : brief.structured.risk_sentiment === 'risk-on'
                            ? 'var(--color-gain-soft)'
                            : 'var(--color-surface-well)',
                      border: `1px solid ${
                        brief.structured.risk_sentiment === 'risk-off'
                          ? 'var(--color-loss)'
                          : brief.structured.risk_sentiment === 'risk-on'
                            ? 'var(--color-gain)'
                            : 'var(--color-rule)'
                      }`,
                      borderRadius: '2px',
                      color:
                        brief.structured.risk_sentiment === 'risk-off'
                          ? 'var(--color-loss)'
                          : brief.structured.risk_sentiment === 'risk-on'
                            ? 'var(--color-gain)'
                            : 'var(--color-ink)',
                      letterSpacing: '0.04em',
                    }}
                  >
                    SENTIMENT: {brief.structured.risk_sentiment.toUpperCase()}
                  </span>
                )}
                {brief.structured.yield_curve_regime && (
                  <span style={{ padding: '2px 7px', fontSize: '11px', fontFamily: 'var(--font-mono)', fontWeight: 600, background: 'var(--color-surface-well)', border: '1px solid var(--color-rule)', borderRadius: '2px', color: 'var(--color-ink)', letterSpacing: '0.04em' }}>
                    CURVE: {brief.structured.yield_curve_regime.toUpperCase().replace(/_/g, ' ')}
                  </span>
                )}
                {brief.structured.systemic_liquidity_trend && (
                  <span style={{ padding: '2px 7px', fontSize: '11px', fontFamily: 'var(--font-mono)', fontWeight: 600, background: 'var(--color-surface-well)', border: '1px solid var(--color-rule)', borderRadius: '2px', color: 'var(--color-ink)', letterSpacing: '0.04em' }}>
                    LIQUIDITY: {brief.structured.systemic_liquidity_trend.toUpperCase()}
                  </span>
                )}
                {brief.structured.key_data_points_used?.vix_close != null && (
                  <span style={{ padding: '2px 7px', fontSize: '11px', fontFamily: 'var(--font-mono)', fontWeight: 600, background: 'var(--color-surface-well)', border: '1px solid var(--color-rule)', borderRadius: '2px', color: 'var(--color-ink-muted)', letterSpacing: '0.04em' }}>
                    VIX REF: {String(brief.structured.key_data_points_used.vix_close)}
                  </span>
                )}
              </div>
            )}

          <div style={{ maxHeight: '320px', overflowY: 'auto', paddingRight: '6px' }}>
            <ReactMarkdown
              remarkPlugins={[remarkGfm]}
              components={{
                h1: ({ children }) => (
                  <h4 style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.06em', color: 'var(--color-ink)', borderBottom: '1px solid var(--color-rule)', paddingBottom: '3px', margin: '14px 0 6px 0' }}>
                    {children}
                  </h4>
                ),
                h2: ({ children }) => (
                  <h4 style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.06em', color: 'var(--color-ink)', borderBottom: '1px solid var(--color-rule)', paddingBottom: '3px', margin: '14px 0 6px 0' }}>
                    {children}
                  </h4>
                ),
                h3: ({ children }) => (
                  <h4 style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.06em', color: 'var(--color-ink)', borderBottom: '1px solid var(--color-rule)', paddingBottom: '3px', margin: '14px 0 6px 0' }}>
                    {children}
                  </h4>
                ),
                h4: ({ children }) => (
                  <h5 style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.05em', color: 'var(--color-ink-secondary)', margin: '10px 0 4px 0' }}>
                    {children}
                  </h5>
                ),
                p: ({ children }) => (
                  <p style={{ margin: '0 0 10px 0', fontSize: 'var(--text-body-sm)', lineHeight: 1.65, color: 'var(--color-ink-secondary)' }}>
                    {children}
                  </p>
                ),
                strong: ({ children }) => <strong style={{ color: 'var(--color-ink)', fontWeight: 600 }}>{children}</strong>,
                em: ({ children }) => <em style={{ color: 'var(--color-ink)', fontStyle: 'italic' }}>{children}</em>,
                ul: ({ children }) => <ul style={{ margin: '6px 0 10px 0', paddingLeft: '20px', color: 'var(--color-ink-secondary)' }}>{children}</ul>,
                ol: ({ children }) => <ol style={{ margin: '6px 0 10px 0', paddingLeft: '20px', color: 'var(--color-ink-secondary)' }}>{children}</ol>,
                li: ({ children }) => <li style={{ margin: '3px 0', lineHeight: 1.55, fontSize: 'var(--text-body-sm)' }}>{children}</li>,
                blockquote: ({ children }) => (
                  <blockquote style={{ margin: '8px 0', padding: '8px 12px', borderLeft: '2px solid var(--color-ink)', background: 'var(--color-surface-well)', fontStyle: 'italic', color: 'var(--color-ink-secondary)' }}>
                    {children}
                  </blockquote>
                ),
              }}
            >
              {formatMacroNarrative(
                brief?.structured?.macro_narrative ||
                  brief?.content_markdown ||
                  'Macroeconomic regime monitor active. Click Full Brief to inspect cross-asset yields, FedWatch probabilities, and central bank calendar.'
              )}
            </ReactMarkdown>
          </div>
        </section>
      </aside>
    </div>
  </div>
);
