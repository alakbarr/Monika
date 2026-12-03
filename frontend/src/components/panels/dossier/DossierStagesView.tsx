import React from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { ShieldCheck, Scale, Terminal } from 'lucide-react';
import type { DecisionDossierResponse } from '../../../types/openapi';
import { fmt } from '../../../lib/formatters';
import { cleanDisplayText, humanizeSlug } from '../../../lib/editorialFormatters';
import { PhasedRationaleView, StructuredThesisView } from '../../ui/EditorialViews';
import { badgeStyle } from './dossierStyles';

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

const cardStyle: React.CSSProperties = {
  background: 'var(--color-paper)',
  border: '1px solid var(--color-rule)',
  borderRadius: 'var(--radius-sm)',
  padding: '12px 14px',
  boxShadow: 'var(--shadow-card)',
};

interface DossierStagesViewProps {
  dossier: DecisionDossierResponse;
  activeTab: 'all' | 'stage1' | 'stage2' | 'stage3' | 'stage4' | 'stage5';
  s1: DossierStage1;
  s2: DossierStage2;
  s3: DossierStage3;
  s4: DossierStage4;
  s5: DossierStage5;
}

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
    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: '12px', padding: '12px 16px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', borderRadius: 'var(--radius-sm)', boxShadow: 'var(--shadow-card)', fontSize: 'var(--text-body-sm)', fontFamily: 'var(--font-precision)' }}>
      <div>
        <span style={{ color: 'var(--color-ink-soft)', display: 'block', fontSize: 'var(--text-caption)' }}>ANALYSIS ID</span>
        <strong style={{ color: 'var(--color-ink)' }}>#{dossier.analysis_id}</strong>
      </div>
      <div>
        <span style={{ color: 'var(--color-ink-soft)', display: 'block', fontSize: 'var(--text-caption)' }}>MARKET REGIME</span>
        <strong style={{ color: 'var(--color-text-info)', textTransform: 'uppercase' }}>{cleanDisplayText(dossier.market_regime)}</strong>
      </div>
      <div>
        <span style={{ color: 'var(--color-ink-soft)', display: 'block', fontSize: 'var(--text-caption)' }}>PRICE AT ANALYSIS</span>
        <strong style={{ color: 'var(--color-ink)' }}>{dossier.price_at_analysis ? fmt.price(dossier.price_at_analysis, dossier.symbol) : 'N/A'}</strong>
      </div>
      <div>
        <span style={{ color: 'var(--color-ink-soft)', display: 'block', fontSize: 'var(--text-caption)' }}>EXECUTION STATUS</span>
        <strong
          style={{
            color:
              s4.execution_status === 'approved' || s4.execution_status === 'executed'
                ? 'var(--color-text-profit)'
                : s4.execution_status === 'rejected' || s4.execution_status === 'blocked'
                  ? 'var(--color-text-loss)'
                  : 'var(--color-text-warn)',
            textTransform: 'uppercase',
          }}
        >
          {s4.execution_status || 'PENDING'}
        </strong>
      </div>
    </div>

    {(activeTab === 'all' || activeTab === 'stage1') && (
      <div style={cardStyle}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', borderBottom: '1px solid var(--color-border)', paddingBottom: '8px', marginBottom: '10px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <span style={{ width: '8px', height: '8px', borderRadius: '50%', background: 'var(--color-win-blue)' }} />
            <strong style={{ fontFamily: 'var(--font-precision)', fontSize: 'var(--text-body-sm)', color: 'var(--color-text-info)' }}>STAGE 1: MACRO REALITY</strong>
          </div>
          {s1.brief_age_hours != null && <span style={{ fontSize: 'var(--text-caption)', color: 'var(--color-ink-soft)' }}>Brief Age: {s1.brief_age_hours}h</span>}
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: '8px', marginBottom: '10px' }}>
          <div style={{ padding: '8px', background: 'var(--color-paper-raised)', border: '1px solid var(--color-border)', borderRadius: 'var(--radius-xs)' }}>
            <span style={{ color: 'var(--color-ink-soft)', fontSize: 'var(--text-caption)', display: 'block' }}>Risk Sentiment</span>
            <strong style={{ textTransform: 'uppercase', color: 'var(--color-ink)' }}>{cleanDisplayText(s1.risk_sentiment || 'N/A')}</strong>
          </div>
          <div style={{ padding: '8px', background: 'var(--color-paper-raised)', border: '1px solid var(--color-border)', borderRadius: 'var(--radius-xs)' }}>
            <span style={{ color: 'var(--color-ink-soft)', fontSize: 'var(--text-caption)', display: 'block' }}>DXY Bias</span>
            <strong style={{ textTransform: 'uppercase', color: 'var(--color-text-info)' }}>{cleanDisplayText(s1.dxy_bias || 'N/A')}</strong>
          </div>
          <div style={{ padding: '8px', background: 'var(--color-paper-raised)', border: '1px solid var(--color-border)', borderRadius: 'var(--radius-xs)' }}>
            <span style={{ color: 'var(--color-ink-soft)', fontSize: 'var(--text-caption)', display: 'block' }}>Volatility Regime</span>
            <strong style={{ textTransform: 'uppercase', color: 'var(--color-text-warn)' }}>{cleanDisplayText(s1.volatility_regime || 'N/A')}</strong>
          </div>
        </div>
        {s1.summary && (
          <div style={{ padding: '12px 14px', background: 'var(--color-paper-sunken)', border: '1px solid var(--color-border)', borderRadius: 'var(--radius-xs)', fontSize: 'var(--text-body-sm)', lineHeight: 1.6, maxHeight: '380px', overflowY: 'auto' }}>
            <span style={{ display: 'block', fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)', marginBottom: '8px', fontWeight: 700, letterSpacing: '0.04em' }}>
              MACRO BRIEF SUMMARY &amp; SYSTEMIC NARRATIVE
            </span>
            <div style={{ color: 'var(--color-ink)', fontFamily: 'var(--font-sans)', lineHeight: 1.65 }}>
              <ReactMarkdown remarkPlugins={[remarkGfm]}>{cleanDisplayText(s1.summary)}</ReactMarkdown>
            </div>
          </div>
        )}
      </div>
    )}

    {(activeTab === 'all' || activeTab === 'stage2') && (
      <div style={cardStyle}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', borderBottom: '1px solid var(--color-border)', paddingBottom: '8px', marginBottom: '10px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <span style={{ width: '8px', height: '8px', borderRadius: '50%', background: 'var(--color-ledger-green)' }} />
            <strong style={{ fontFamily: 'var(--font-precision)', fontSize: 'var(--text-body-sm)', color: 'var(--color-text-profit)' }}>STAGE 2: TACTICAL CONFLUENCE &amp; SMC</strong>
          </div>
          <div style={{ display: 'flex', gap: '12px', fontSize: 'var(--text-caption)', fontFamily: 'var(--font-precision)' }}>
            <span>Confluence: <strong style={{ color: 'var(--color-text-profit)' }}>{s2.confluence_score != null ? (s2.confluence_score <= 10 ? `${s2.confluence_score}/10` : `${s2.confluence_score}/100`) : 'N/A'}</strong></span>
            <span>Priced-in: <strong style={{ color: 'var(--color-text-warn)' }}>{s2.priced_in_score != null ? (s2.priced_in_score <= 10 ? `${s2.priced_in_score}/10` : `${s2.priced_in_score}/100`) : 'N/A'}</strong></span>
          </div>
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: '8px', marginBottom: '10px' }}>
          <div style={{ padding: '8px', background: 'var(--color-paper-raised)', border: '1px solid var(--color-border)', borderRadius: 'var(--radius-xs)' }}>
            <span style={{ color: 'var(--color-ink-soft)', fontSize: 'var(--text-caption)', display: 'block' }}>Stop Loss</span>
            <strong style={{ color: 'var(--color-text-loss)' }}>{dossier.stop_loss ? fmt.price(dossier.stop_loss, dossier.symbol) : 'N/A'}</strong>
          </div>
          <div style={{ padding: '8px', background: 'var(--color-paper-raised)', border: '1px solid var(--color-border)', borderRadius: 'var(--radius-xs)' }}>
            <span style={{ color: 'var(--color-ink-soft)', fontSize: 'var(--text-caption)', display: 'block' }}>Take Profit</span>
            <strong style={{ color: 'var(--color-text-profit)' }}>{dossier.take_profit ? fmt.price(dossier.take_profit, dossier.symbol) : 'N/A'}</strong>
          </div>
          <div style={{ padding: '8px', background: 'var(--color-paper-raised)', border: '1px solid var(--color-border)', borderRadius: 'var(--radius-xs)' }}>
            <span style={{ color: 'var(--color-ink-soft)', fontSize: 'var(--text-caption)', display: 'block' }}>Invalidation Level</span>
            <strong style={{ color: 'var(--color-text-warn)' }}>{dossier.invalidation_price ? fmt.price(dossier.invalidation_price, dossier.symbol) : dossier.invalidation || 'N/A'}</strong>
          </div>
          <div style={{ padding: '8px', background: 'var(--color-paper-raised)', border: '1px solid var(--color-border)', borderRadius: 'var(--radius-xs)' }}>
            <span style={{ color: 'var(--color-ink-soft)', fontSize: 'var(--text-caption)', display: 'block' }}>SSVP CDS Score</span>
            <strong style={{ color: 'var(--color-text-info)' }}>{s2.ssvp_cds_score ?? 'N/A'}</strong>
          </div>
        </div>
        {dossier.rationale && (
          <div style={{ marginBottom: '12px' }}>
            <span style={{ display: 'block', fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)', marginBottom: '6px', fontWeight: 700, letterSpacing: '0.04em' }}>STAGE 2 · TECHNICAL &amp; SMC RATIONALE</span>
            <PhasedRationaleView text={dossier.rationale} variant="modal" />
          </div>
        )}
        {s2.factors && s2.factors.length > 0 && (
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px', alignItems: 'center' }}>
            <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)', fontWeight: 700 }}>ALPHA FACTORS:</span>
            {s2.factors.map((factor: string, idx: number) => (
              <span key={idx} style={badgeStyle('var(--color-paper-raised)', 'var(--color-ink)')}>{humanizeSlug(factor)}</span>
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
            <div style={{ marginTop: '12px', padding: '10px 12px', background: 'var(--color-paper-sunken)', border: '1px solid var(--color-border)', borderRadius: 'var(--radius-xs)' }}>
              <span style={{ display: 'block', fontSize: 'var(--text-xs)', color: 'var(--color-text-info)', marginBottom: '8px', fontWeight: 700 }}>
                8-AGENT MACRO COUNCIL GROUNDING &amp; SCORECARD
              </span>
              {sc && (
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: '12px', fontSize: 'var(--text-caption)', fontFamily: 'var(--font-precision)', marginBottom: '8px' }}>
                  <span>Archetype: <strong>{String(sc.archetype_id ?? 'N/A')}</strong></span>
                  <span>Pillar: <strong>{String(sc.asset_class ?? 'N/A')}</strong></span>
                  <span>Judge Tier: <strong>{String(sc.judge_tier ?? 'N/A')} ({String(sc.judge_tier_mult ?? 1)}x)</strong></span>
                  <span>R:R: <strong>{sc.rr_ratio != null ? String(sc.rr_ratio) : 'N/A'}</strong></span>
                </div>
              )}
              {grounding && (
                <div style={{ fontSize: 'var(--text-caption)', fontFamily: 'var(--font-precision)', color: 'var(--color-ink-muted)', marginBottom: '8px' }}>
                  Regime: <strong>{String(grounding.macro_regime ?? 'NEUTRAL')}</strong> | TW={String(grounding.macro_tailwind_score ?? 0)} | RK={String(grounding.macro_risk_score ?? 0)}
                </div>
              )}
              {specialists && Object.keys(specialists).length > 0 && (
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))', gap: '8px' }}>
                  {Object.entries(specialists).map(([role, detail]) => (
                    <div key={role} style={{ padding: '6px 8px', background: 'var(--color-paper-raised)', border: '1px solid var(--color-border)', borderRadius: 'var(--radius-xs)', fontSize: 'var(--text-caption)' }}>
                      <strong style={{ display: 'block', textTransform: 'uppercase' }}>{humanizeSlug(role)}</strong>
                      <span>{cleanDisplayText(String(detail?.stance ?? detail?.bias ?? detail?.verdict ?? detail?.summary ?? 'logged'))}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          );
        })()}
      </div>
    )}

    {(activeTab === 'all' || activeTab === 'stage3') && (
      <div style={cardStyle}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', borderBottom: '1px solid var(--color-border)', paddingBottom: '8px', marginBottom: '10px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <Scale size={16} color="var(--color-win-salmon)" />
            <strong style={{ fontFamily: 'var(--font-precision)', fontSize: 'var(--text-body-sm)', color: 'var(--color-ink)' }}>STAGE 3: ADVERSARIAL DEBATE</strong>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', fontSize: 'var(--text-caption)' }}>
            <span>Judicial Verdict: <strong style={{ textTransform: 'uppercase', color: 'var(--color-text-accent)' }}>{cleanDisplayText(s3.judge_verdict || 'N/A')}</strong></span>
            {s3.was_modified && <span style={badgeStyle('var(--color-warn-dim)', 'var(--color-text-warn)')}>DEBATE MODIFIED</span>}
          </div>
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: '14px', marginBottom: '12px' }}>
          <div style={{ padding: '12px 14px', background: 'var(--color-profit-bg)', border: '1px solid var(--color-ledger-green)', borderRadius: 'var(--radius-xs)' }}>
            <span style={{ display: 'block', fontSize: 'var(--text-xs)', fontWeight: 700, color: 'var(--color-text-profit)', marginBottom: '8px' }}>I. BULL ADVOCATE THESIS</span>
            <StructuredThesisView content={s3.bull_thesis} type="bull" symbol={dossier.symbol} />
          </div>
          <div style={{ padding: '12px 14px', background: 'var(--color-loss-bg)', border: '1px solid var(--color-ledger-red)', borderRadius: 'var(--radius-xs)' }}>
            <span style={{ display: 'block', fontSize: 'var(--text-xs)', fontWeight: 700, color: 'var(--color-text-loss)', marginBottom: '8px' }}>II. BEAR DISSENT REBUTTAL</span>
            <StructuredThesisView content={s3.bear_dissent} type="bear" symbol={dossier.symbol} />
          </div>
        </div>
        {s3.judge_reason && (
          <div style={{ padding: '10px 12px', background: 'var(--color-paper-sunken)', border: '1px solid var(--color-border)', borderRadius: 'var(--radius-xs)', fontSize: 'var(--text-body-sm)', lineHeight: 1.55 }}>
            <span style={{ display: 'block', fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)', marginBottom: '6px', fontWeight: 700 }}>III. JUDICIAL CONSIDERATIONS</span>
            <p style={{ margin: 0, color: 'var(--color-ink)', fontFamily: 'var(--font-sans)', lineHeight: 1.6 }}>{cleanDisplayText(s3.judge_reason)}</p>
          </div>
        )}
      </div>
    )}

    {(activeTab === 'all' || activeTab === 'stage4') && (
      <div style={cardStyle}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', borderBottom: '1px solid var(--color-border)', paddingBottom: '8px', marginBottom: '10px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <ShieldCheck size={16} color="var(--color-win-blue)" />
            <strong style={{ fontFamily: 'var(--font-precision)', fontSize: 'var(--text-body-sm)', color: 'var(--color-text-info)' }}>STAGE 4: RISKGATE MECHANICAL FORTRESS</strong>
          </div>
          <span style={{ fontSize: 'var(--text-caption)', fontFamily: 'var(--font-precision)' }}>Risk Multiplier: <strong style={{ color: 'var(--color-text-info)' }}>{s4.risk_multiplier ?? 1}x</strong></span>
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: '8px', marginBottom: '10px' }}>
          <div style={{ padding: '8px', background: 'var(--color-paper-raised)', border: '1px solid var(--color-border)', borderRadius: 'var(--radius-xs)' }}>
            <span style={{ color: 'var(--color-ink-soft)', fontSize: 'var(--text-caption)', display: 'block' }}>RiskGate Status</span>
            <strong style={{ textTransform: 'uppercase', color: s4.execution_status === 'approved' || s4.execution_status === 'executed' ? 'var(--color-text-profit)' : 'var(--color-text-loss)' }}>
              {s4.execution_status || 'PENDING'}
            </strong>
          </div>
          <div style={{ padding: '8px', background: 'var(--color-paper-raised)', border: '1px solid var(--color-border)', borderRadius: 'var(--radius-xs)' }}>
            <span style={{ color: 'var(--color-ink-soft)', fontSize: 'var(--text-caption)', display: 'block' }}>Decision Source</span>
            <strong style={{ color: 'var(--color-ink)' }}>{s4.decision_source || '—'}</strong>
          </div>
          <div style={{ padding: '8px', background: 'var(--color-paper-raised)', border: '1px solid var(--color-border)', borderRadius: 'var(--radius-xs)' }}>
            <span style={{ color: 'var(--color-ink-soft)', fontSize: 'var(--text-caption)', display: 'block' }}>SSVP Suppression</span>
            <strong style={{ color: s4.was_ssvp_suppressed ? 'var(--color-text-warn)' : 'var(--color-ink)' }}>{s4.was_ssvp_suppressed ? 'SUPPRESSED' : 'CLEAN'}</strong>
          </div>
        </div>
        {s4.execution_notes && (
          <div style={{ padding: '8px 10px', background: 'var(--color-paper-sunken)', border: '1px solid var(--color-border)', borderRadius: 'var(--radius-xs)', fontSize: 'var(--text-caption)', fontFamily: 'var(--font-precision)', whiteSpace: 'pre-wrap', lineHeight: 1.5 }}>
            <span style={{ display: 'block', fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)', marginBottom: '4px', fontWeight: 700 }}>RISKGATE AUDIT NOTES:</span>
            {cleanDisplayText(s4.execution_notes)}
          </div>
        )}
      </div>
    )}

    {(activeTab === 'all' || activeTab === 'stage5') && (
      <div style={cardStyle}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', borderBottom: '1px solid var(--color-border)', paddingBottom: '8px', marginBottom: '10px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <Terminal size={16} color="var(--color-brass)" />
            <strong style={{ fontFamily: 'var(--font-precision)', fontSize: 'var(--text-body-sm)', color: 'var(--color-ink)' }}>STAGE 5: EXECUTION TELEMETRY &amp; INTEGRITY</strong>
          </div>
          <span style={badgeStyle(s5.integrity_valid ? 'var(--color-profit-bg)' : 'var(--color-loss-bg)', s5.integrity_valid ? 'var(--color-text-profit)' : 'var(--color-text-loss)')}>
            {s5.integrity_valid ? '✓ SHA-256 VALID' : '✕ INTEGRITY COMPROMISED'}
          </span>
        </div>

        {s5.position ? (
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: '8px', padding: '8px', background: 'var(--color-paper-raised)', border: '1px solid var(--color-border)', borderRadius: 'var(--radius-xs)', marginBottom: '10px', fontSize: 'var(--text-caption)', fontFamily: 'var(--font-precision)' }}>
            <div><span style={{ color: 'var(--color-ink-soft)', display: 'block' }}>MT5 Ticket</span><strong>#{s5.position.ticket ?? '—'}</strong></div>
            <div><span style={{ color: 'var(--color-ink-soft)', display: 'block' }}>Fill Price</span><strong>{fmt.price(s5.position.entry_price ?? 0, dossier.symbol)}</strong></div>
            <div><span style={{ color: 'var(--color-ink-soft)', display: 'block' }}>Slippage</span><strong>{(s5.position.slippage_pips ?? 0).toFixed(1)} pips</strong></div>
            <div><span style={{ color: 'var(--color-ink-soft)', display: 'block' }}>PnL</span><strong style={{ color: (s5.position.pnl ?? 0) >= 0 ? 'var(--color-text-profit)' : 'var(--color-text-loss)' }}>{fmt.usd(s5.position.pnl ?? 0, true)}</strong></div>
          </div>
        ) : (
          <div style={{ padding: '8px 10px', background: 'var(--color-paper-sunken)', border: '1px solid var(--color-border)', borderRadius: 'var(--radius-xs)', fontSize: 'var(--text-caption)', color: 'var(--color-ink-soft)', marginBottom: '10px' }}>
            ℹ️ No live broker position executed for decision {dossier.decision.toUpperCase()}.
          </div>
        )}

        <div style={{ padding: '8px 10px', background: 'var(--color-paper-sunken)', border: '1px solid var(--color-border)', borderRadius: 'var(--radius-xs)', fontSize: 'var(--text-caption)', fontFamily: 'var(--font-precision)' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: '4px' }}>
            <span>Cycle ID: <strong>{s5.cycle_id || '—'}</strong></span>
            <span>Total Events: <strong style={{ color: 'var(--color-text-info)' }}>{s5.event_count ?? 0}</strong></span>
          </div>
          {s5.sha256_chain_hash && (
            <div style={{ wordBreak: 'break-all', fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)' }}>
              Chain Hash: <code style={{ color: 'var(--color-text-info)' }}>{s5.sha256_chain_hash}</code>
            </div>
          )}
        </div>
      </div>
    )}
  </>
);
