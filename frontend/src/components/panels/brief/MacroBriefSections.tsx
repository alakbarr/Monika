import React from 'react';
import { cleanDisplayText } from '../../../lib/editorialFormatters';
import type { BriefItem } from '../../../types/openapi';

type UnknownRecord = Record<string, unknown>;

const asRecord = (val: unknown): UnknownRecord | null =>
  val && typeof val === 'object' && !Array.isArray(val) ? (val as UnknownRecord) : null;

function formatVixSpot(raw: unknown): string {
  const num = Number(raw);
  return Number.isFinite(num) ? num.toFixed(2) : String(raw);
}

function regimePillClass(regime: string): string {
  if (regime === 'RISK_ON') return 'ws-pill ws-pill--gain';
  if (regime === 'RISK_OFF') return 'ws-pill ws-pill--loss';
  return 'ws-pill ws-pill--warn';
}

function biasPillClass(bias: string): string {
  const lower = bias.toLowerCase();
  if (lower.includes('bull')) return 'ws-pill ws-pill--gain';
  if (lower.includes('bear')) return 'ws-pill ws-pill--loss';
  return 'ws-pill';
}

export const CouncilPillarsAndTimesFM: React.FC<{ structured: UnknownRecord }> = ({ structured }) => {
  const pillars = asRecord(structured.council_macro_pillars);
  const timesfm = asRecord(structured.timesfm_pillar_matrix);
  if (!pillars && !timesfm) return null;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      {pillars && Object.keys(pillars).length > 0 && (
        <div className="ws-surface">
          <div className="ws-section-head">
            <span className="ws-section-title">5-Pillar Council Macro Regime</span>
            <span className="ws-section-sub">Tailwind vs risk scores</span>
          </div>
          <div className="ws-section-body" style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(210px, 1fr))', gap: '10px' }}>
            {Object.entries(pillars).map(([assetClass, rawPillar]) => {
              const p = asRecord(rawPillar);
              if (!p) return null;
              const regime = String(p.macro_regime ?? 'NEUTRAL').toUpperCase();
              const twScore = Number(p.macro_tailwind_score ?? 0);
              const rkScore = Number(p.macro_risk_score ?? 0);
              const twTags = Array.isArray(p.allowed_tw_tags) ? p.allowed_tw_tags.map(String) : [];
              const rkTags = Array.isArray(p.allowed_rk_tags) ? p.allowed_rk_tags.map(String) : [];
              return (
                <div key={assetClass} className="ws-mini-card">
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '6px', gap: '6px' }}>
                    <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '12.5px' }}>{cleanDisplayText(assetClass)}</strong>
                    <span className={regimePillClass(regime)}>{cleanDisplayText(regime)}</span>
                  </div>
                  <div className="tabular-nums" style={{ fontSize: '11.5px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)', marginBottom: '6px' }}>
                    TW {twScore} · RK {rkScore}
                    {p.vix_spot != null ? ` · VIX ${formatVixSpot(p.vix_spot)}` : ''}
                  </div>
                  {(twTags.length > 0 || rkTags.length > 0) && (
                    <div style={{ fontSize: '11.5px', color: 'var(--color-ink-soft)', lineHeight: 1.45 }}>
                      {[...twTags, ...rkTags].slice(0, 3).map(cleanDisplayText).join(', ')}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}

      {timesfm && Object.keys(timesfm).length > 0 && (
        <div className="ws-surface">
          <div className="ws-section-head">
            <span className="ws-section-title">TimesFM 3.0 Neural H1 Volatility &amp; Quantile Skew</span>
          </div>
          <div className="ws-section-body" style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(185px, 1fr))', gap: '10px' }}>
            {Object.entries(timesfm).map(([sym, rawEntry]) => {
              const entry = asRecord(rawEntry);
              if (!entry) return null;
              const skew = typeof entry.quantile_skew === 'number' ? entry.quantile_skew : null;
              const volExp = typeof entry.volatility_expansion_ratio === 'number' ? entry.volatility_expansion_ratio : null;
              const expRange = typeof entry.expected_range === 'number' ? entry.expected_range : null;
              const skewColor =
                skew != null && skew > 0.1
                  ? 'var(--color-gain)'
                  : skew != null && skew < -0.1
                    ? 'var(--color-loss)'
                    : 'var(--color-ink)';
              return (
                <div key={sym} className="ws-mini-card">
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '4px' }}>
                    <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '12.5px' }}>{sym}</strong>
                    <span className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', fontSize: '11.5px', fontWeight: 600, color: skewColor }}>
                      Skew {skew != null ? skew.toFixed(3) : 'N/A'}
                    </span>
                  </div>
                  <div className="tabular-nums" style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                    Range {expRange != null ? expRange.toFixed(2) : 'N/A'} · VolExp {volExp != null ? `${volExp.toFixed(2)}x` : 'N/A'}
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
            <div className="ws-surface ws-section-body">
              <div className="ws-section-title" style={{ marginBottom: '8px' }}>Key Macro Drivers</div>
              <ul style={{ margin: 0, paddingLeft: '18px', fontSize: '12.5px', lineHeight: 1.6, color: 'var(--color-ink-secondary)' }}>
                {keyDrivers.map((drv, idx) => {
                  const rec = asRecord(drv);
                  const label = rec ? String(rec.title ?? rec.driver ?? rec.summary ?? JSON.stringify(rec)) : String(drv);
                  return <li key={idx}>{cleanDisplayText(label)}</li>;
                })}
              </ul>
            </div>
          )}

          {pricedIn && (
            <div className="ws-surface ws-section-body">
              <div className="ws-section-title" style={{ marginBottom: '8px' }}>Priced-In Assessment</div>
              <div style={{ fontSize: '12.5px', lineHeight: 1.6, color: 'var(--color-ink-secondary)' }}>
                {pricedIn.dominant_driver != null && (
                  <p style={{ margin: '0 0 8px 0' }}>
                    <strong style={{ color: 'var(--color-ink)' }}>Driver:</strong> {cleanDisplayText(String(pricedIn.dominant_driver))}
                  </p>
                )}
                <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
                  <span className="ws-pill tabular-nums" style={{ fontFamily: 'var(--font-mono)' }}>
                    Score {pricedIn.priced_in_score != null ? `${String(pricedIn.priced_in_score)}/10` : 'N/A'}
                  </span>
                  <span className="ws-pill ws-pill--warn">
                    Sell-the-News: {String(pricedIn.sell_the_news_risk ?? 'N/A').toUpperCase()}
                  </span>
                </div>
              </div>
            </div>
          )}

          {counterThesis && (
            <div className="ws-surface ws-section-body">
              <div className="ws-section-title" style={{ marginBottom: '8px', color: 'var(--color-warn)' }}>Strongest Counter-Thesis</div>
              <p style={{ margin: 0, fontSize: '12.5px', lineHeight: 1.6, color: 'var(--color-ink-secondary)' }}>
                {cleanDisplayText(counterThesis)}
              </p>
            </div>
          )}
        </div>
      )}

      {risks.length > 0 && (
        <div className="ws-surface">
          <div className="ws-section-head">
            <span className="ws-section-title">Upcoming Event Risks</span>
            <span className="ws-section-sub tabular-nums">{risks.length} events</span>
          </div>
          <div className="ws-section-body" style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(220px, 1fr))', gap: '8px' }}>
            {risks.map((item, idx) => {
              const r = asRecord(item);
              const title = r ? String(r.event ?? r.title ?? r.name ?? JSON.stringify(r)) : String(item);
              const impact = r?.impact ? String(r.impact).toUpperCase() : null;
              const timing = r?.time ?? r?.date ?? r?.currency ?? null;
              return (
                <div key={idx} className="ws-mini-card" style={{ fontSize: '12px' }}>
                  <div style={{ fontWeight: 600, color: 'var(--color-ink)' }}>{cleanDisplayText(title)}</div>
                  {(impact || timing) && (
                    <div className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-ink-muted)', marginTop: '4px' }}>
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
        <div className="ws-surface">
          <div className="ws-section-head">
            <span className="ws-section-title">Stage 1 Macro Adversarial Debate</span>
            {brief.debate_winner && (
              <span className={biasPillClass(brief.debate_winner)}>
                Winner: {brief.debate_winner.toUpperCase()}
              </span>
            )}
          </div>
          <div className="ws-section-body" style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))', gap: '12px', fontSize: '12.5px', lineHeight: 1.55 }}>
            {brief.debate_bull_thesis && (
              <div style={{ borderLeft: '2px solid var(--color-gain)', paddingLeft: '12px' }}>
                <strong style={{ display: 'block', fontSize: '11px', color: 'var(--color-gain)', marginBottom: '4px', textTransform: 'uppercase' }}>Macro Bull</strong>
                <span style={{ color: 'var(--color-ink-secondary)' }}>{cleanDisplayText(brief.debate_bull_thesis)}</span>
              </div>
            )}
            {brief.debate_bear_thesis && (
              <div style={{ borderLeft: '2px solid var(--color-loss)', paddingLeft: '12px' }}>
                <strong style={{ display: 'block', fontSize: '11px', color: 'var(--color-loss)', marginBottom: '4px', textTransform: 'uppercase' }}>Macro Bear</strong>
                <span style={{ color: 'var(--color-ink-secondary)' }}>{cleanDisplayText(brief.debate_bear_thesis)}</span>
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
  const invalidations = asRecord(structured.currency_invalidation) ?? asRecord(structured.invalidation_conditions);
  const perAssetMatrix = asRecord(structured.per_asset_macro_matrix);
  const hasCurrency = Boolean(currencyBias && Object.keys(currencyBias).length > 0);
  const hasPerAsset = Boolean(perAssetMatrix && Object.keys(perAssetMatrix).length > 0);

  if (!hasCurrency && !hasPerAsset) return null;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      {hasCurrency && currencyBias && (
        <div className="ws-surface">
          <div className="ws-section-head">
            <span className="ws-section-title">Currency Bias Matrix</span>
            <span className="ws-section-sub tabular-nums">{Object.keys(currencyBias).length} currencies</span>
          </div>
          <div className="ws-section-body" style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(215px, 1fr))', gap: '10px' }}>
            {Object.entries(currencyBias).map(([pair, bias]) => {
              const assessment = String(bias);
              const conf = confidences?.[pair];
              const inv = invalidations?.[pair];
              return (
                <div key={pair} className="ws-mini-card">
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                    <span style={{ fontFamily: 'var(--font-mono)', fontWeight: 700, fontSize: '13px' }}>{pair}</span>
                    <span className={biasPillClass(assessment)}>
                      {cleanDisplayText(assessment).toUpperCase()}
                    </span>
                  </div>
                  {(conf != null || inv != null) && (
                    <div style={{ marginTop: '8px', fontSize: '11.5px', color: 'var(--color-ink-muted)', lineHeight: 1.45 }}>
                      {conf != null && (
                        <div className="tabular-nums" style={{ fontFamily: 'var(--font-mono)' }}>
                          Confidence {(Number(conf) <= 1 ? Number(conf) * 100 : Number(conf)).toFixed(0)}%
                        </div>
                      )}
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
        <div className="ws-surface">
          <div className="ws-section-head">
            <span className="ws-section-title">Per-Asset Institutional Matrix</span>
            <span className="ws-section-sub tabular-nums">{Object.keys(perAssetMatrix).length} instruments</span>
          </div>
          <div className="ws-section-body" style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(245px, 1fr))', gap: '10px' }}>
            {Object.entries(perAssetMatrix).map(([sym, rawCtx]) => {
              const ctx = asRecord(rawCtx);
              if (!ctx) return null;
              const bias = String(ctx.directional_bias ?? ctx.bias ?? 'neutral');
              return (
                <div key={sym} className="ws-mini-card" style={{ fontSize: '12px', lineHeight: 1.5 }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '6px' }}>
                    <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '12.5px' }}>{sym}</strong>
                    <span className={biasPillClass(bias)}>{cleanDisplayText(bias).toUpperCase()}</span>
                  </div>
                  {ctx.structural_driver != null && (
                    <div style={{ color: 'var(--color-ink-secondary)' }}>
                      <strong style={{ color: 'var(--color-ink)' }}>Structural:</strong> {cleanDisplayText(String(ctx.structural_driver))}
                    </div>
                  )}
                  {ctx.tactical_catalyst != null && (
                    <div style={{ color: 'var(--color-ink-secondary)' }}>
                      <strong style={{ color: 'var(--color-ink)' }}>Tactical:</strong> {cleanDisplayText(String(ctx.tactical_catalyst))}
                    </div>
                  )}
                  {ctx.invalidation_level != null && (
                    <div className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-ink-muted)', marginTop: '4px' }}>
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
