import React from 'react';
import { assessmentColor } from '../../../lib/formatters';
import { cleanDisplayText } from '../../../lib/editorialFormatters';
import type { BriefItem } from '../../../types/openapi';

type UnknownRecord = Record<string, unknown>;

const asRecord = (val: unknown): UnknownRecord | null =>
  val && typeof val === 'object' && !Array.isArray(val) ? (val as UnknownRecord) : null;

export const CouncilPillarsAndTimesFM: React.FC<{ structured: UnknownRecord }> = ({ structured }) => {
  const pillars = asRecord(structured.council_macro_pillars);
  const timesfm = asRecord(structured.timesfm_pillar_matrix);
  if (!pillars && !timesfm) return null;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      {pillars && Object.keys(pillars).length > 0 && (
        <div>
          <div className="section-kicker" style={{ marginBottom: '10px' }}>5-PILLAR COUNCIL MACRO REGIME</div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(210px, 1fr))', gap: '10px' }}>
            {Object.entries(pillars).map(([assetClass, rawPillar]) => {
              const p = asRecord(rawPillar);
              if (!p) return null;
              const regime = String(p.macro_regime ?? 'NEUTRAL').toUpperCase();
              const twScore = Number(p.macro_tailwind_score ?? 0);
              const rkScore = Number(p.macro_risk_score ?? 0);
              const twTags = Array.isArray(p.allowed_tw_tags) ? p.allowed_tw_tags.map(String) : [];
              const rkTags = Array.isArray(p.allowed_rk_tags) ? p.allowed_rk_tags.map(String) : [];
              const badgeColor =
                regime === 'RISK_ON'
                  ? 'var(--color-text-profit)'
                  : regime === 'RISK_OFF'
                    ? 'var(--color-text-loss)'
                    : 'var(--color-text-warn)';
              return (
                <div key={assetClass} style={{ border: '1px solid var(--color-rule)', padding: '12px', background: 'var(--color-canvas)' }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '6px' }}>
                    <strong style={{ fontFamily: 'var(--font-mono)', fontSize: 'var(--text-body-sm)' }}>{assetClass}</strong>
                    <span style={{ fontFamily: 'var(--font-mono)', fontSize: 'var(--text-xs)', fontWeight: 700, color: badgeColor }}>{regime}</span>
                  </div>
                  <div style={{ fontSize: 'var(--text-xs)', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)', marginBottom: '6px' }}>
                    TW={twScore} | RK={rkScore}
                    {p.vix_spot != null ? ` | VIX=${String(p.vix_spot)}` : ''}
                  </div>
                  {(twTags.length > 0 || rkTags.length > 0) && (
                    <div style={{ fontSize: 'var(--text-caption)', color: 'var(--color-ink-soft)', lineHeight: 1.4 }}>
                      {[...twTags, ...rkTags].slice(0, 3).join(', ')}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}

      {timesfm && Object.keys(timesfm).length > 0 && (
        <div>
          <div className="section-kicker" style={{ marginBottom: '10px' }}>TIMESFM 3.0 NEURAL H1 VOLATILITY &amp; QUANTILE SKEW</div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(185px, 1fr))', gap: '10px' }}>
            {Object.entries(timesfm).map(([sym, rawEntry]) => {
              const entry = asRecord(rawEntry);
              if (!entry) return null;
              const skew = typeof entry.quantile_skew === 'number' ? entry.quantile_skew : null;
              const volExp = typeof entry.volatility_expansion_ratio === 'number' ? entry.volatility_expansion_ratio : null;
              const expRange = typeof entry.expected_range === 'number' ? entry.expected_range : null;
              const skewColor =
                skew != null && skew > 0.1
                  ? 'var(--color-text-profit)'
                  : skew != null && skew < -0.1
                    ? 'var(--color-text-loss)'
                    : 'var(--color-ink)';
              return (
                <div key={sym} style={{ border: '1px solid var(--color-rule)', padding: '10px 12px', background: 'var(--color-canvas)' }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '4px' }}>
                    <strong style={{ fontFamily: 'var(--font-mono)', fontSize: 'var(--text-body-sm)' }}>{sym}</strong>
                    <span style={{ fontFamily: 'var(--font-mono)', fontSize: 'var(--text-xs)', color: skewColor }}>
                      Skew: {skew != null ? skew.toFixed(3) : 'N/A'}
                    </span>
                  </div>
                  <div style={{ fontSize: 'var(--text-caption)', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                    Range: {expRange != null ? expRange.toFixed(2) : 'N/A'} | VolExp: {volExp != null ? `${volExp.toFixed(2)}x` : 'N/A'}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
};

export const BriefDriversAndCounterThesis: React.FC<{ structured: UnknownRecord; brief: BriefItem }> = ({ structured, brief }) => {
  const keyDrivers = Array.isArray(structured.key_drivers) ? structured.key_drivers : [];
  const pricedIn = asRecord(structured.priced_in_assessment);
  const counterThesis = typeof structured.strongest_counter_thesis === 'string' ? structured.strongest_counter_thesis : null;
  const risks = Array.isArray(structured.key_upcoming_risks) ? structured.key_upcoming_risks : [];
  const hasDebate = Boolean(brief.debate_bull_thesis || brief.debate_bear_thesis || brief.debate_winner);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      {(keyDrivers.length > 0 || pricedIn || counterThesis) && (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: '12px' }}>
          {keyDrivers.length > 0 && (
            <div style={{ border: '1px solid var(--color-rule)', padding: '14px', background: 'var(--color-paper-raised)' }}>
              <div className="section-kicker" style={{ marginBottom: '8px' }}>KEY MACRO DRIVERS</div>
              <ul style={{ margin: 0, paddingLeft: '18px', fontSize: 'var(--text-body-sm)', lineHeight: 1.55 }}>
                {keyDrivers.map((drv, idx) => {
                  const rec = asRecord(drv);
                  const label = rec ? String(rec.title ?? rec.driver ?? rec.summary ?? JSON.stringify(rec)) : String(drv);
                  return <li key={idx}>{cleanDisplayText(label)}</li>;
                })}
              </ul>
            </div>
          )}

          {pricedIn && (
            <div style={{ border: '1px solid var(--color-rule)', padding: '14px', background: 'var(--color-paper-raised)' }}>
              <div className="section-kicker" style={{ marginBottom: '8px' }}>PRICED-IN ASSESSMENT</div>
              <div style={{ fontSize: 'var(--text-body-sm)', lineHeight: 1.55 }}>
                {pricedIn.dominant_driver != null && (
                  <p style={{ margin: '0 0 6px 0' }}>
                    <strong>Driver:</strong> {cleanDisplayText(String(pricedIn.dominant_driver))}
                  </p>
                )}
                <div style={{ fontFamily: 'var(--font-mono)', fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)' }}>
                  Score: {pricedIn.priced_in_score != null ? `${String(pricedIn.priced_in_score)}/10` : 'N/A'} | Sell-the-News Risk:{' '}
                  {String(pricedIn.sell_the_news_risk ?? 'N/A').toUpperCase()}
                </div>
              </div>
            </div>
          )}

          {counterThesis && (
            <div style={{ border: '1px solid var(--color-rule)', padding: '14px', background: 'var(--color-paper-raised)' }}>
              <div className="section-kicker" style={{ marginBottom: '8px', color: 'var(--color-text-warn)' }}>STRONGEST COUNTER-THESIS</div>
              <p style={{ margin: 0, fontSize: 'var(--text-body-sm)', lineHeight: 1.55 }}>{cleanDisplayText(counterThesis)}</p>
            </div>
          )}
        </div>
      )}

      {risks.length > 0 && (
        <div>
          <div className="section-kicker" style={{ marginBottom: '8px' }}>UPCOMING EVENT RISKS</div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(220px, 1fr))', gap: '8px' }}>
            {risks.map((item, idx) => {
              const r = asRecord(item);
              const title = r ? String(r.event ?? r.title ?? r.name ?? JSON.stringify(r)) : String(item);
              const impact = r?.impact ? String(r.impact).toUpperCase() : null;
              const timing = r?.time ?? r?.date ?? r?.currency ?? null;
              return (
                <div key={idx} style={{ border: '1px solid var(--color-rule)', padding: '10px 12px', background: 'var(--color-canvas)', fontSize: 'var(--text-xs)' }}>
                  <div style={{ fontWeight: 600 }}>{cleanDisplayText(title)}</div>
                  {(impact || timing) && (
                    <div style={{ fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)', marginTop: '4px' }}>
                      {[timing ? String(timing) : null, impact].filter(Boolean).join(' · ')}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}

      {hasDebate && (
        <div style={{ border: '1px solid var(--color-rule)', padding: '14px', background: 'var(--color-paper-raised)' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '8px' }}>
            <span className="section-kicker">STAGE 1 MACRO ADVERSARIAL DEBATE</span>
            {brief.debate_winner && (
              <span style={{ fontFamily: 'var(--font-mono)', fontSize: 'var(--text-xs)', fontWeight: 700, color: 'var(--color-text-accent)' }}>
                WINNER: {brief.debate_winner.toUpperCase()}
              </span>
            )}
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))', gap: '12px', fontSize: 'var(--text-body-sm)', lineHeight: 1.5 }}>
            {brief.debate_bull_thesis && (
              <div style={{ borderLeft: '3px solid var(--color-ledger-green)', paddingLeft: '10px' }}>
                <strong style={{ display: 'block', fontSize: 'var(--text-xs)', color: 'var(--color-text-profit)', marginBottom: '4px' }}>MACRO BULL</strong>
                <span>{cleanDisplayText(brief.debate_bull_thesis)}</span>
              </div>
            )}
            {brief.debate_bear_thesis && (
              <div style={{ borderLeft: '3px solid var(--color-ledger-red)', paddingLeft: '10px' }}>
                <strong style={{ display: 'block', fontSize: 'var(--text-xs)', color: 'var(--color-text-loss)', marginBottom: '4px' }}>MACRO BEAR</strong>
                <span>{cleanDisplayText(brief.debate_bear_thesis)}</span>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
};

export const CurrencyAndAssetMatrix: React.FC<{ structured: UnknownRecord }> = ({ structured }) => {
  const currencyBias = asRecord(structured.currency_bias);
  const confidences = asRecord(structured.currency_confidence);
  const invalidations = asRecord(structured.currency_invalidation);
  const perAssetMatrix = asRecord(structured.per_asset_macro_matrix);
  const hasCurrency = Boolean(currencyBias && Object.keys(currencyBias).length > 0);
  const hasPerAsset = Boolean(perAssetMatrix && Object.keys(perAssetMatrix).length > 0);

  if (!hasCurrency && !hasPerAsset) return null;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      {hasCurrency && currencyBias && (
        <div>
          <div className="section-kicker" style={{ marginBottom: '12px' }}>CURRENCY BIAS MATRIX</div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(220px, 1fr))', gap: '12px' }}>
            {Object.entries(currencyBias).map(([pair, bias]) => {
              const assessment = String(bias);
              const conf = confidences?.[pair];
              const inv = invalidations?.[pair];
              return (
                <div key={pair} style={{ border: '1px solid var(--color-rule)', padding: '14px', background: 'var(--color-canvas)' }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                    <span style={{ fontFamily: 'var(--font-mono)', fontWeight: 700, fontSize: 'var(--text-body-md)' }}>{pair}</span>
                    <span style={{ fontFamily: 'var(--font-mono)', fontSize: 'var(--text-xs)', fontWeight: 600, color: assessmentColor(assessment), textTransform: 'uppercase' }}>
                      {cleanDisplayText(assessment).toUpperCase()}
                    </span>
                  </div>
                  {(conf != null || inv != null) && (
                    <div style={{ marginTop: '8px', fontSize: 'var(--text-caption)', color: 'var(--color-ink-muted)', lineHeight: 1.45 }}>
                      {conf != null && <div>Confidence: {(Number(conf) <= 1 ? Number(conf) * 100 : Number(conf)).toFixed(0)}%</div>}
                      {inv != null && <div>Invalidation: {cleanDisplayText(String(inv))}</div>}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}

      {hasPerAsset && perAssetMatrix && (
        <div>
          <div className="section-kicker" style={{ marginBottom: '10px' }}>PER-ASSET INSTITUTIONAL MATRIX</div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(250px, 1fr))', gap: '10px' }}>
            {Object.entries(perAssetMatrix).map(([sym, rawCtx]) => {
              const ctx = asRecord(rawCtx);
              if (!ctx) return null;
              const bias = String(ctx.directional_bias ?? ctx.bias ?? 'neutral');
              return (
                <div key={sym} style={{ border: '1px solid var(--color-rule)', padding: '12px', background: 'var(--color-canvas)', fontSize: 'var(--text-xs)', lineHeight: 1.5 }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '6px' }}>
                    <strong style={{ fontFamily: 'var(--font-mono)', fontSize: 'var(--text-body-sm)' }}>{sym}</strong>
                    <span style={{ fontFamily: 'var(--font-mono)', fontWeight: 700, color: assessmentColor(bias), textTransform: 'uppercase' }}>
                      {bias}
                    </span>
                  </div>
                  {ctx.structural_driver != null && (
                    <div><strong>Structural:</strong> {cleanDisplayText(String(ctx.structural_driver))}</div>
                  )}
                  {ctx.tactical_catalyst != null && (
                    <div><strong>Tactical:</strong> {cleanDisplayText(String(ctx.tactical_catalyst))}</div>
                  )}
                  {ctx.invalidation_level != null && (
                    <div style={{ fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)', marginTop: '4px' }}>
                      Invalidation: {String(ctx.invalidation_level)}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
};
