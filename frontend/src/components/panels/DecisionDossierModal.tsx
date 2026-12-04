import React, { useEffect, useState } from 'react';
import { api } from '../../lib/api';
import type { DecisionDossierResponse } from '../../types/openapi';
import { FileText, Download, Check, AlertTriangle, Terminal, X } from 'lucide-react';
import { DossierStagesView } from './dossier/DossierStagesView';
import type {
  DossierStage1,
  DossierStage2,
  DossierStage3,
  DossierStage4,
  DossierStage5,
} from './dossier/DossierStagesView';

interface DecisionDossierModalProps {
  isOpen: boolean;
  onClose: () => void;
  analysisId?: number | string | null;
  symbol?: string | null;
  ticket?: number | null;
}

export const DecisionDossierModal: React.FC<DecisionDossierModalProps> = ({
  isOpen,
  onClose,
  analysisId,
  symbol,
  ticket,
}) => {
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [dossier, setDossier] = useState<DecisionDossierResponse | null>(null);
  const [copied, setCopied] = useState(false);
  const [activeTab, setActiveTab] = useState<'all' | 'stage1' | 'stage2' | 'stage3' | 'stage4' | 'stage5'>('all');

  useEffect(() => {
    if (!isOpen) {
      setDossier(null);
      setError(null);
      return;
    }
    const targetId = analysisId || symbol || (ticket ? String(ticket) : null);
    if (!targetId) {
      setError('No analysis ID, symbol, or ticket provided for Decision Dossier.');
      return;
    }
    setLoading(true);
    setError(null);
    api.decisionDossier(targetId, ticket || undefined)
      .then((data) => setDossier(data))
      .catch((err) => {
        console.error('Failed to load decision dossier:', err);
        setError(err.message || 'Failed to fetch Decision Dossier data.');
      })
      .finally(() => setLoading(false));
  }, [isOpen, analysisId, symbol, ticket]);

  React.useEffect(() => {
    if (!isOpen) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isOpen, onClose]);

  if (!isOpen) return null;

  const s1 = (dossier?.stage1_macro ?? {}) as DossierStage1;
  const s2 = (dossier?.stage2_tactical ?? {}) as DossierStage2;
  const s3 = (dossier?.stage3_debate ?? {}) as DossierStage3;
  const s4 = (dossier?.stage4_riskgate ?? {}) as DossierStage4;
  const s5 = (dossier?.stage5_execution ?? {}) as DossierStage5;

  const handleCopyReceipt = (activeDossier: DecisionDossierResponse) => {
    const receipt = `=== MONIKA DECISION DOSSIER RECEIPT ===
Symbol: ${activeDossier.symbol}
Decision: ${activeDossier.decision.toUpperCase()} (Confidence: ${activeDossier.confidence}%)
Generated: ${activeDossier.generated_at || 'N/A'}
Market Regime: ${activeDossier.market_regime}

--- STAGE 1: MACRO CONTEXT ---
Risk Sentiment: ${s1.risk_sentiment || 'N/A'}
DXY Bias: ${s1.dxy_bias || 'N/A'}
Volatility Regime: ${s1.volatility_regime || 'N/A'}
Brief Age: ${s1.brief_age_hours ? `${s1.brief_age_hours}h` : 'N/A'}

--- STAGE 2: TACTICAL CONFLUENCE ---
Confluence Score: ${s2.confluence_score ?? 'N/A'}
Priced-in Score: ${s2.priced_in_score ?? 'N/A'}
Stop Loss: ${activeDossier.stop_loss ?? 'N/A'} | Take Profit: ${activeDossier.take_profit ?? 'N/A'}
Active Factors: ${(s2.factors ?? []).join(', ') || 'None'}

--- STAGE 3: ADVERSARIAL DEBATE ---
Judge Verdict: ${s3.judge_verdict || 'N/A'} (Modified: ${s3.was_modified ? 'YES' : 'NO'})
Reason: ${s3.judge_reason || 'N/A'}

--- STAGE 4: RISKGATE MECHANICAL FORTRESS ---
Execution Status: ${(s4.execution_status || 'pending').toUpperCase()}
Risk Multiplier: ${s4.risk_multiplier ?? 1}x
Notes: ${s4.execution_notes || 'None'}

--- STAGE 5: EXECUTION TELEMETRY & INTEGRITY ---
Ticket: ${s5.position?.ticket ?? 'N/A'}
SHA-256 Chain Valid: ${s5.integrity_valid ? 'YES' : 'FAILED'}
Latest Hash: ${s5.sha256_chain_hash || 'N/A'}
=======================================`;
    navigator.clipboard.writeText(receipt).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 2500);
    });
  };

  const handleExportJson = (activeDossier: DecisionDossierResponse) => {
    const blob = new Blob([JSON.stringify(activeDossier, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `decision-dossier-${activeDossier.symbol}-${activeDossier.analysis_id}.json`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Decision Dossier Modal"
      className="retro-modal-scrim"
      style={{ zIndex: 10000, padding: '16px' }}
      onClick={(e) => { if (e.target === e.currentTarget) onClose(); }}
    >
      <div
        onClick={(e) => e.stopPropagation()}
        style={{
          width: '100%',
          maxWidth: '940px',
          maxHeight: '90vh',
          background: 'var(--color-canvas)',
          border: '1px solid var(--color-rule)',
          borderRadius: '14px',
          boxShadow: '0 24px 56px rgba(0, 0, 0, 0.30)',
          display: 'flex',
          flexDirection: 'column',
          overflow: 'hidden',
        }}
      >
        <div
          className="ws-section-head"
          style={{ background: 'var(--color-well)', padding: '12px 18px', flexShrink: 0 }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
            <Terminal size={15} style={{ color: 'var(--color-ink)' }} />
            <span className="ws-section-title" style={{ fontSize: '13px', letterSpacing: '0.02em' }}>
              DECISION AUDIT DOSSIER
            </span>
            {dossier && (
              <>
                <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>{dossier.symbol}</span>
                <span
                  className={`ws-pill ${
                    dossier.decision === 'buy'
                      ? 'ws-pill--gain'
                      : dossier.decision === 'sell'
                        ? 'ws-pill--loss'
                        : 'ws-pill--warn'
                  }`}
                  style={{ fontFamily: 'var(--font-mono)' }}
                >
                  {dossier.decision.toUpperCase()} ({dossier.confidence}%)
                </span>
              </>
            )}
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
            {dossier && (
              <>
                <button
                  type="button"
                  onClick={() => handleCopyReceipt(dossier)}
                  className="ws-btn-subtle"
                  title="Copy receipt summary to clipboard"
                >
                  {copied ? <Check size={12} /> : <FileText size={12} />}
                  <span>{copied ? 'COPIED' : 'RECEIPT'}</span>
                </button>
                <button
                  type="button"
                  onClick={() => handleExportJson(dossier)}
                  className="ws-btn-subtle"
                  title="Export raw JSON dossier"
                >
                  <Download size={12} />
                  <span>JSON</span>
                </button>
              </>
            )}
            <button
              type="button"
              onClick={onClose}
              title="Close"
              aria-label="Close Decision Dossier"
              className="ws-icon-btn"
              style={{ width: '28px', height: '28px', minWidth: '28px', minHeight: '28px' }}
            >
              <X size={14} />
            </button>
          </div>
        </div>

        {dossier && (
          <div
            style={{
              padding: '9px 18px',
              borderBottom: '1px solid var(--color-rule-soft)',
              background: 'var(--color-canvas)',
              overflowX: 'auto',
              flexShrink: 0,
            }}
          >
            <div className="ws-seg-group" style={{ width: 'max-content' }}>
              {[
                { id: 'all', label: 'ALL STAGES' },
                { id: 'stage1', label: '1. MACRO REALITY' },
                { id: 'stage2', label: '2. CONFLUENCE & SMC' },
                { id: 'stage3', label: '3. DEBATE & JUDGE' },
                { id: 'stage4', label: '4. RISKGATE FORTRESS' },
                { id: 'stage5', label: '5. TELEMETRY & HASH' },
              ].map((tab) => {
                const isActive = activeTab === tab.id;
                return (
                  <button
                    key={tab.id}
                    type="button"
                    onClick={() => setActiveTab(tab.id as typeof activeTab)}
                    className={`ws-seg-btn ${isActive ? 'ws-seg-btn--active' : ''}`}
                    style={{ height: '26px', fontSize: '11px', fontFamily: 'var(--font-mono)' }}
                  >
                    {tab.label}
                  </button>
                );
              })}
            </div>
          </div>
        )}

        <div
          data-testid="dossier-scroll-body"
          style={{
            flex: 1,
            minHeight: 0,
            overflowY: 'auto',
            padding: '16px 18px',
            background: 'var(--color-well)',
          }}
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
            {loading && (
              <div style={{ padding: '44px 0', textAlign: 'center', color: 'var(--color-ink-muted)' }}>
                <p style={{ fontSize: '12.5px', margin: 0 }}>
                  Synthesizing decision lineage and reconstructing audit trail...
                </p>
              </div>
            )}

            {error && !loading && (
              <div
                style={{
                  background: 'var(--color-loss-bg)',
                  border: '1px solid var(--color-loss-border)',
                  borderRadius: '10px',
                  padding: '12px 14px',
                  color: 'var(--color-loss)',
                }}
              >
                <div style={{ fontWeight: 700, display: 'flex', alignItems: 'center', gap: '6px', marginBottom: '4px' }}>
                  <AlertTriangle size={15} />
                  <span>Dossier Retrieval Error</span>
                </div>
                <div style={{ fontSize: '12.5px' }}>{error}</div>
              </div>
            )}

            {dossier && !loading && (
              <DossierStagesView dossier={dossier} activeTab={activeTab} s1={s1} s2={s2} s3={s3} s4={s4} s5={s5} />
            )}
          </div>
        </div>

        <div
          className="ws-section-head"
          style={{
            borderTop: '1px solid var(--color-rule-soft)',
            borderBottom: 'none',
            background: 'var(--color-well)',
            padding: '10px 18px',
            flexShrink: 0,
          }}
        >
          <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
            DETERMINISTIC AUDIT STANDARD §7.2 · MONIKA FORTRESS
          </span>
          <button
            type="button"
            onClick={onClose}
            style={{
              height: '30px',
              padding: '0 16px',
              borderRadius: '8px',
              border: 'none',
              background: 'var(--color-ink)',
              color: 'var(--color-on-inverted)',
              fontSize: '12px',
              fontWeight: 600,
              cursor: 'pointer',
            }}
          >
            Close
          </button>
        </div>
      </div>
    </div>
  );
};
export default DecisionDossierModal;
