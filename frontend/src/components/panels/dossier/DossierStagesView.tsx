import React from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { ShieldCheck, Scale, Terminal } from 'lucide-react';
import type { DecisionDossierResponse } from '../../../types/openapi';
import { fmt } from '../../../lib/formatters';
import { cleanDisplayText, humanizeSlug } from '../../../lib/editorialFormatters';
import { PhasedRationaleView, StructuredThesisView } from '../../ui/EditorialViews';

export interface DossierStage1 {
  risk_sentiment?: string;
  dxy_bias?: string;
  volatility_regime?: string;
  brief_age_hours?: number | null;
  summary?: string;
}

export interface DossierStage2 {
  confluence_score?: number | null;
  priced_in_score?: number | null;
  ssvp_cds_score?: number | null;
  factors?: string[];
  macro_council_scorecard?: Record<string, unknown> | null;
  specialist_biases?: Record<string, unknown> | null;
}

export interface DossierStage3 {
  judge_verdict?: string;
  was_modified?: boolean;
  judge_reason?: string;
  bull_thesis?: string;
  bear_dissent?: string;
}

export interface DossierStage4 {
  execution_status?: string;
  risk_multiplier?: number;
  decision_source?: string;
  was_ssvp_suppressed?: boolean;
  execution_notes?: string;
}

export interface DossierStage5 {
  integrity_valid?: boolean;
  sha256_chain_hash?: string;
  cycle_id?: string;
  event_count?: number;
  position?: {
    ticket?: number;
    entry_price?: number;
    slippage_pips?: number | null;
    pnl?: number | null;
  } | null;
}

interface DossierStagesViewProps {
  dossier: DecisionDossierResponse;
  activeTab: 'all' | 'stage1' | 'stage2' | 'stage3' | 'stage4' | 'stage5';
  s1: DossierStage1;
  s2: DossierStage2;
  s3: DossierStage3;
  s4: DossierStage4;
  s5: DossierStage5;
}

const formatScorecardRr = (rr: unknown): string => {
  if (rr == null) return 'N/A';
  const num = Number(rr);
  return Number.isFinite(num) ? num.toFixed(2) : String(rr);
};

export const DossierStagesView: React.FC<DossierStagesViewProps> = ({
  dossier,
  activeTab,
  s1,
  s2,
  s3,
  s4,
  s5,
}) => (
  <>
    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(175px, 1fr))', gap: '10px' }}>
      <div className="ws-mini-card" style={{ background: 'var(--color-canvas)' }}>
        <span style={{ color: 'var(--color-ink-muted)', display: 'block', fontSize: '11px' }}>Analysis ID</span>
        <strong style={{ color: 'var(--color-ink)', fontFamily: 'var(--font-mono)', fontSize: '13px' }}>
          #{dossier.analysis_id}
        </strong>
      </div>
      <div className="ws-mini-card" style={{ background: 'var(--color-canvas)' }}>
        <span style={{ color: 'var(--color-ink-muted)', display: 'block', fontSize: '11px' }}>Market Regime</span>
        <strong style={{ color: 'var(--color-info)', fontFamily: 'var(--font-mono)', fontSize: '13px', textTransform: 'uppercase' }}>
          {cleanDisplayText(dossier.market_regime)}
        </strong>
      </div>
      <div className="ws-mini-card" style={{ background: 'var(--color-canvas)' }}>
        <span style={{ color: 'var(--color-ink-muted)', display: 'block', fontSize: '11px' }}>Price at Analysis</span>
        <strong style={{ color: 'var(--color-ink)', fontFamily: 'var(--font-mono)', fontSize: '13px' }}>
          {dossier.price_at_analysis ? fmt.price(dossier.price_at_analysis, dossier.symbol) : 'N/A'}
        </strong>
      </div>
      <div className="ws-mini-card" style={{ background: 'var(--color-canvas)' }}>
        <span style={{ color: 'var(--color-ink-muted)', display: 'block', fontSize: '11px' }}>Execution Status</span>
        <strong
          style={{
            fontFamily: 'var(--font-mono)',
            fontSize: '13px',
            color:
              s4.execution_status === 'approved' || s4.execution_status === 'executed'
                ? 'var(--color-gain)'
                : s4.execution_status === 'rejected' || s4.execution_status === 'blocked'
                  ? 'var(--color-loss)'
                  : 'var(--color-warn)',
            textTransform: 'uppercase',
          }}
        >
          {s4.execution_status || 'PENDING'}
        </strong>
      </div>
    </div>

    {(activeTab === 'all' || activeTab === 'stage1') && (
      <div className="ws-surface">
        <div className="ws-section-head">
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <span style={{ width: '8px', height: '8px', borderRadius: '50%', background: 'var(--color-info)' }} />
            <span className="ws-section-title" style={{ color: 'var(--color-info)' }}>STAGE 1: MACRO REALITY</span>
          </div>
          {s1.brief_age_hours != null && (
            <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>Brief Age: {s1.brief_age_hours}h</span>
          )}
        </div>
        <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: '8px' }}>
            <div className="ws-mini-card">
              <span style={{ color: 'var(--color-ink-muted)', fontSize: '11px', display: 'block' }}>Risk Sentiment</span>
              <strong style={{ textTransform: 'uppercase', color: 'var(--color-ink)', fontFamily: 'var(--font-mono)' }}>
                {cleanDisplayText(s1.risk_sentiment || 'N/A')}
              </strong>
            </div>
            <div className="ws-mini-card">
              <span style={{ color: 'var(--color-ink-muted)', fontSize: '11px', display: 'block' }}>DXY Bias</span>
              <strong style={{ textTransform: 'uppercase', color: 'var(--color-info)', fontFamily: 'var(--font-mono)' }}>
                {cleanDisplayText(s1.dxy_bias || 'N/A')}
              </strong>
            </div>
            <div className="ws-mini-card">
              <span style={{ color: 'var(--color-ink-muted)', fontSize: '11px', display: 'block' }}>Volatility Regime</span>
              <strong style={{ textTransform: 'uppercase', color: 'var(--color-warn)', fontFamily: 'var(--font-mono)' }}>
                {cleanDisplayText(s1.volatility_regime || 'N/A')}
              </strong>
            </div>
          </div>
          {s1.summary && (
            <div
              className="ws-mini-card"
              style={{
                fontSize: '12.5px',
                lineHeight: 1.6,
                maxHeight: '360px',
                overflowY: 'auto',
              }}
            >
              <span style={{ display: 'block', fontSize: '11px', color: 'var(--color-ink-muted)', marginBottom: '6px', fontWeight: 600 }}>
                Macro Brief Summary &amp; Systemic Narrative
              </span>
              <div style={{ color: 'var(--color-ink)', fontFamily: 'var(--font-sans)', lineHeight: 1.65 }}>
                <ReactMarkdown remarkPlugins={[remarkGfm]}>{cleanDisplayText(s1.summary)}</ReactMarkdown>
              </div>
            </div>
          )}
        </div>
      </div>
    )}

    {(activeTab === 'all' || activeTab === 'stage2') && (
      <div className="ws-surface">
        <div className="ws-section-head">
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <span style={{ width: '8px', height: '8px', borderRadius: '50%', background: 'var(--color-gain)' }} />
            <span className="ws-section-title" style={{ color: 'var(--color-gain)' }}>STAGE 2: TACTICAL CONFLUENCE &amp; SMC</span>
          </div>
          <div style={{ display: 'flex', gap: '6px', fontFamily: 'var(--font-mono)' }}>
            <span className="ws-pill ws-pill--gain">
              Confluence: {s2.confluence_score != null ? (s2.confluence_score <= 10 ? `${s2.confluence_score}/10` : `${s2.confluence_score}/100`) : 'N/A'}
            </span>
            <span className="ws-pill ws-pill--warn">
              Priced-in: {s2.priced_in_score != null ? (s2.priced_in_score <= 10 ? `${s2.priced_in_score}/10` : `${s2.priced_in_score}/100`) : 'N/A'}
            </span>
          </div>
        </div>
        <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: '8px' }}>
            <div className="ws-mini-card">
              <span style={{ color: 'var(--color-ink-muted)', fontSize: '11px', display: 'block' }}>Stop Loss</span>
              <strong style={{ color: 'var(--color-loss)', fontFamily: 'var(--font-mono)' }}>
                {dossier.stop_loss ? fmt.price(dossier.stop_loss, dossier.symbol) : 'N/A'}
              </strong>
            </div>
            <div className="ws-mini-card">
              <span style={{ color: 'var(--color-ink-muted)', fontSize: '11px', display: 'block' }}>Take Profit</span>
              <strong style={{ color: 'var(--color-gain)', fontFamily: 'var(--font-mono)' }}>
                {dossier.take_profit ? fmt.price(dossier.take_profit, dossier.symbol) : 'N/A'}
              </strong>
            </div>
            <div className="ws-mini-card">
              <span style={{ color: 'var(--color-ink-muted)', fontSize: '11px', display: 'block' }}>Invalidation Level</span>
              <strong style={{ color: 'var(--color-warn)', fontSize: '12px' }}>
                {dossier.invalidation_price ? fmt.price(dossier.invalidation_price, dossier.symbol) : dossier.invalidation || 'N/A'}
              </strong>
            </div>
            <div className="ws-mini-card">
              <span style={{ color: 'var(--color-ink-muted)', fontSize: '11px', display: 'block' }}>SSVP CDS Score</span>
              <strong style={{ color: 'var(--color-info)', fontFamily: 'var(--font-mono)' }}>{s2.ssvp_cds_score ?? 'N/A'}</strong>
            </div>
          </div>

          {dossier.rationale && (
            <div>
              <span style={{ display: 'block', fontSize: '11px', color: 'var(--color-ink-muted)', marginBottom: '6px', fontWeight: 600 }}>
                STAGE 2 · TECHNICAL &amp; SMC RATIONALE
              </span>
              <PhasedRationaleView text={dossier.rationale} variant="modal" />
            </div>
          )}

          {s2.factors && s2.factors.length > 0 && (
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px', alignItems: 'center' }}>
              <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontWeight: 600 }}>ALPHA FACTORS:</span>
              {s2.factors.map((factor: string, idx: number) => (
                <span key={idx} className="ws-pill">{humanizeSlug(factor)}</span>
              ))}
            </div>
          )}

          {(s2.macro_council_scorecard || (s2.specialist_biases && Object.keys(s2.specialist_biases).length > 0)) && (() => {
            const sc = s2.macro_council_scorecard && typeof s2.macro_council_scorecard === 'object' ? s2.macro_council_scorecard : null;
            const sb = s2.specialist_biases && typeof s2.specialist_biases === 'object' ? s2.specialist_biases : null;
            const grounding = sb && typeof sb.grounding === 'object' && sb.grounding ? (sb.grounding as Record<string, unknown>) : null;
            const specialists = sb && typeof sb.specialists === 'object' && sb.specialists ? (sb.specialists as Record<string, Record<string, unknown>>) : null;
            if (!sc && !grounding && !specialists) return null;
            return (
              <div className="ws-mini-card">
                <span style={{ display: 'block', fontSize: '11.5px', color: 'var(--color-info)', marginBottom: '8px', fontWeight: 600 }}>
                  8-AGENT MACRO COUNCIL GROUNDING &amp; SCORECARD
                </span>
                {sc && (
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: '12px', fontSize: '11.5px', fontFamily: 'var(--font-mono)', marginBottom: '8px' }}>
                    <span>Archetype: <strong>{String(sc.archetype_id ?? 'N/A')}</strong></span>
                    <span>Pillar: <strong>{String(sc.asset_class ?? 'N/A')}</strong></span>
                    <span>Judge Tier: <strong>{String(sc.judge_tier ?? 'N/A')} ({String(sc.judge_tier_mult ?? 1)}x)</strong></span>
                    <span>R:R: <strong>{formatScorecardRr(sc.rr_ratio)}</strong></span>
                  </div>
                )}
                {grounding && (
                  <div style={{ fontSize: '11.5px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)', marginBottom: '8px' }}>
                    Regime: <strong>{String(grounding.macro_regime ?? 'NEUTRAL')}</strong> | TW={String(grounding.macro_tailwind_score ?? 0)} | RK={String(grounding.macro_risk_score ?? 0)}
                  </div>
                )}
                {specialists && Object.keys(specialists).length > 0 && (
                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))', gap: '8px' }}>
                    {Object.entries(specialists).map(([role, detail]) => (
                      <div key={role} className="ws-mini-card" style={{ background: 'var(--color-canvas)', padding: '7px 10px', fontSize: '11.5px' }}>
                        <strong style={{ display: 'block', fontSize: '11px', color: 'var(--color-ink-muted)' }}>{humanizeSlug(role)}</strong>
                        <span style={{ fontWeight: 600 }}>{cleanDisplayText(String(detail?.stance ?? detail?.bias ?? detail?.verdict ?? detail?.summary ?? 'logged'))}</span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            );
          })()}
        </div>
      </div>
    )}

    {(activeTab === 'all' || activeTab === 'stage3') && (
      <div className="ws-surface">
        <div className="ws-section-head">
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <Scale size={15} color="var(--color-ink)" />
            <span className="ws-section-title">STAGE 3: ADVERSARIAL DEBATE</span>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '11.5px' }}>
            <span className="ws-pill ws-pill--info" style={{ fontFamily: 'var(--font-mono)' }}>
              Judicial Verdict: {cleanDisplayText(s3.judge_verdict || 'N/A').toUpperCase()}
            </span>
            {s3.was_modified && <span className="ws-pill ws-pill--warn">DEBATE MODIFIED</span>}
          </div>
        </div>
        <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: '12px' }}>
            <div className="ws-mini-card" style={{ background: 'var(--color-gain-bg)', borderColor: 'var(--color-gain-border)' }}>
              <span style={{ display: 'block', fontSize: '11.5px', fontWeight: 700, color: 'var(--color-gain)', marginBottom: '8px' }}>
                I. BULL ADVOCATE THESIS
              </span>
              <StructuredThesisView content={s3.bull_thesis} type="bull" symbol={dossier.symbol} />
            </div>
            <div className="ws-mini-card" style={{ background: 'var(--color-loss-bg)', borderColor: 'var(--color-loss-border)' }}>
              <span style={{ display: 'block', fontSize: '11.5px', fontWeight: 700, color: 'var(--color-loss)', marginBottom: '8px' }}>
                II. BEAR DISSENT REBUTTAL
              </span>
              <StructuredThesisView content={s3.bear_dissent} type="bear" symbol={dossier.symbol} />
            </div>
          </div>
          {s3.judge_reason && (
            <div className="ws-mini-card" style={{ fontSize: '12.5px', lineHeight: 1.55 }}>
              <span style={{ display: 'block', fontSize: '11px', color: 'var(--color-ink-muted)', marginBottom: '4px', fontWeight: 600 }}>
                III. JUDICIAL CONSIDERATIONS
              </span>
              <p style={{ margin: 0, color: 'var(--color-ink)', fontFamily: 'var(--font-sans)', lineHeight: 1.6 }}>
                {cleanDisplayText(s3.judge_reason)}
              </p>
            </div>
          )}
        </div>
      </div>
    )}

    {(activeTab === 'all' || activeTab === 'stage4') && (
      <div className="ws-surface">
        <div className="ws-section-head">
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <ShieldCheck size={15} color="var(--color-info)" />
            <span className="ws-section-title" style={{ color: 'var(--color-info)' }}>STAGE 4: RISKGATE MECHANICAL FORTRESS</span>
          </div>
          <span className="ws-pill ws-pill--info" style={{ fontFamily: 'var(--font-mono)' }}>
            Risk Multiplier: {s4.risk_multiplier ?? 1}x
          </span>
        </div>
        <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: '8px' }}>
            <div className="ws-mini-card">
              <span style={{ color: 'var(--color-ink-muted)', fontSize: '11px', display: 'block' }}>RiskGate Status</span>
              <strong
                style={{
                  textTransform: 'uppercase',
                  fontFamily: 'var(--font-mono)',
                  color: s4.execution_status === 'approved' || s4.execution_status === 'executed' ? 'var(--color-gain)' : 'var(--color-loss)',
                }}
              >
                {s4.execution_status || 'PENDING'}
              </strong>
            </div>
            <div className="ws-mini-card">
              <span style={{ color: 'var(--color-ink-muted)', fontSize: '11px', display: 'block' }}>Decision Source</span>
              <strong style={{ color: 'var(--color-ink)', fontFamily: 'var(--font-mono)' }}>{s4.decision_source || '—'}</strong>
            </div>
            <div className="ws-mini-card">
              <span style={{ color: 'var(--color-ink-muted)', fontSize: '11px', display: 'block' }}>SSVP Suppression</span>
              <strong style={{ color: s4.was_ssvp_suppressed ? 'var(--color-warn)' : 'var(--color-ink)', fontFamily: 'var(--font-mono)' }}>
                {s4.was_ssvp_suppressed ? 'SUPPRESSED' : 'CLEAN'}
              </strong>
            </div>
          </div>
          {s4.execution_notes && (
            <div className="ws-mini-card" style={{ fontSize: '11.5px', fontFamily: 'var(--font-mono)', whiteSpace: 'pre-wrap', lineHeight: 1.5 }}>
              <span style={{ display: 'block', fontSize: '11px', color: 'var(--color-ink-muted)', marginBottom: '4px', fontWeight: 600 }}>
                RISKGATE AUDIT NOTES
              </span>
              {cleanDisplayText(s4.execution_notes)}
            </div>
          )}
        </div>
      </div>
    )}

    {(activeTab === 'all' || activeTab === 'stage5') && (
      <div className="ws-surface">
        <div className="ws-section-head">
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <Terminal size={15} color="var(--color-ink)" />
            <span className="ws-section-title">STAGE 5: EXECUTION TELEMETRY &amp; INTEGRITY</span>
          </div>
          <span className={`ws-pill ${s5.integrity_valid ? 'ws-pill--gain' : 'ws-pill--loss'}`} style={{ fontFamily: 'var(--font-mono)' }}>
            {s5.integrity_valid ? '✓ SHA-256 VALID' : '✕ INTEGRITY COMPROMISED'}
          </span>
        </div>

        <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
          {s5.position ? (
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: '8px', fontFamily: 'var(--font-mono)' }}>
              <div className="ws-mini-card">
                <span style={{ color: 'var(--color-ink-muted)', display: 'block', fontSize: '11px' }}>MT5 Ticket</span>
                <strong>#{s5.position.ticket ?? '—'}</strong>
              </div>
              <div className="ws-mini-card">
                <span style={{ color: 'var(--color-ink-muted)', display: 'block', fontSize: '11px' }}>Fill Price</span>
                <strong>{fmt.price(s5.position.entry_price ?? 0, dossier.symbol)}</strong>
              </div>
              <div className="ws-mini-card">
                <span style={{ color: 'var(--color-ink-muted)', display: 'block', fontSize: '11px' }}>Slippage</span>
                <strong>{(s5.position.slippage_pips ?? 0).toFixed(1)} pips</strong>
              </div>
              <div className="ws-mini-card">
                <span style={{ color: 'var(--color-ink-muted)', display: 'block', fontSize: '11px' }}>PnL</span>
                {(() => {
                  const pnlVal = s5.position.pnl ?? 0;
                  const pnlColor =
                    Math.abs(pnlVal) < 0.005
                      ? 'var(--color-ink-muted)'
                      : pnlVal > 0
                        ? 'var(--color-gain)'
                        : 'var(--color-loss)';
                  return <strong style={{ color: pnlColor }}>{fmt.usd(pnlVal, Math.abs(pnlVal) >= 0.005)}</strong>;
                })()}
              </div>
            </div>
          ) : (
            <div className="ws-mini-card" style={{ fontSize: '12px', color: 'var(--color-ink-muted)' }}>
              No live broker position executed for decision {dossier.decision.toUpperCase()}.
            </div>
          )}

          <div className="ws-mini-card" style={{ fontSize: '11.5px', fontFamily: 'var(--font-mono)' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: '4px', gap: '8px', flexWrap: 'wrap' }}>
              <span>Cycle ID: <strong>{s5.cycle_id || '—'}</strong></span>
              <span>Total Events: <strong style={{ color: 'var(--color-info)' }}>{s5.event_count ?? 0}</strong></span>
            </div>
            {s5.sha256_chain_hash && (
              <div style={{ wordBreak: 'break-all', fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                Chain Hash: <code style={{ color: 'var(--color-info)' }}>{s5.sha256_chain_hash}</code>
              </div>
            )}
          </div>
        </div>
      </div>
    )}
  </>
);
