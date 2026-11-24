import React, { useEffect, useState } from 'react';
import { api } from '../../lib/api';
import type { DecisionDossierResponse } from '../../types/openapi';
import { WindowFrame } from '../ui/WindowFrame';
import { FileText, Download, Check, AlertTriangle, Terminal } from 'lucide-react';
import {
  DossierStagesView,
} from './dossier/DossierStagesView';
import { badgeStyle } from './dossier/dossierStyles';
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
      style={{ zIndex: 1000, padding: '16px' }}
      onClick={(e) => { if (e.target === e.currentTarget) onClose(); }}
    >
      <div style={{ width: '100%', maxWidth: '960px', maxHeight: '90vh', display: 'flex', flexDirection: 'column' }}>
        <WindowFrame
          title={
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
              <span style={{ fontWeight: 700 }}>DECISION AUDIT DOSSIER</span>
              {dossier && (
                <>
                  <span style={badgeStyle('var(--color-paper-raised)', 'var(--color-ink)')}>{dossier.symbol}</span>
                  <span
                    style={badgeStyle(
                      dossier.decision === 'buy' ? 'var(--color-profit-bg)' : dossier.decision === 'sell' ? 'var(--color-loss-bg)' : 'var(--color-warn-dim)',
                      dossier.decision === 'buy' ? 'var(--color-text-profit)' : dossier.decision === 'sell' ? 'var(--color-text-loss)' : 'var(--color-text-warn)'
                    )}
                  >
                    {dossier.decision.toUpperCase()} ({dossier.confidence}%)
                  </span>
                </>
              )}
            </div>
          }
          icon={<Terminal size={14} />}
          variant="blue"
          onClose={onClose}
          padding="0"
          actions={
            dossier ? (
              <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                <button type="button" onClick={() => handleCopyReceipt(dossier)} className="win-btn" style={{ padding: '2px 8px', fontSize: 'var(--text-caption)', display: 'flex', alignItems: 'center', gap: '4px' }} title="Copy receipt summary to clipboard">
                  {copied ? <Check size={12} /> : <FileText size={12} />}
                  <span>{copied ? 'COPIED' : 'RECEIPT'}</span>
                </button>
                <button type="button" onClick={() => handleExportJson(dossier)} className="win-btn" style={{ padding: '2px 8px', fontSize: 'var(--text-caption)', display: 'flex', alignItems: 'center', gap: '4px' }} title="Export raw JSON dossier">
                  <Download size={12} />
                  <span>JSON</span>
                </button>
              </div>
            ) : undefined
          }
        >
          {dossier && (
            <div style={{ display: 'flex', gap: '4px', padding: '8px 16px', background: 'var(--color-paper)', borderBottom: '1px solid var(--color-rule)', overflowX: 'auto' }}>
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
                    className="win-btn"
                    style={{
                      padding: '4px 10px',
                      fontSize: 'var(--text-caption)',
                      fontFamily: 'var(--font-precision)',
                      fontWeight: isActive ? 700 : 400,
                      background: isActive ? 'var(--color-win-blue)' : 'var(--color-paper-raised)',
                      color: isActive ? 'var(--color-on-win-blue)' : 'var(--color-ink)',
                      border: '1px solid var(--color-rule)',
                      boxShadow: isActive ? 'none' : 'var(--shadow-btn)',
                      transform: isActive ? 'translate(1px, 1px)' : 'none',
                    }}
                  >
                    {tab.label}
                  </button>
                );
              })}
            </div>
          )}

          <div style={{ padding: '16px', overflowY: 'auto', maxHeight: 'calc(90vh - 120px)', display: 'flex', flexDirection: 'column', gap: '16px', background: 'var(--color-paper-raised)' }}>
            {loading && (
              <div style={{ padding: '48px 0', textAlign: 'center', color: 'var(--color-ink-soft)' }}>
                <p style={{ fontFamily: 'var(--font-precision)', fontSize: 'var(--text-body-sm)' }}>
                  Synthesizing decision lineage and reconstructing audit trail...
                </p>
              </div>
            )}

            {error && !loading && (
              <div style={{ background: 'var(--color-loss-bg)', border: '1px solid var(--color-ledger-red)', borderRadius: 'var(--radius-sm)', padding: '12px 14px', boxShadow: 'var(--shadow-card)', color: 'var(--color-text-loss)' }}>
                <div style={{ fontWeight: 700, display: 'flex', alignItems: 'center', gap: '6px', marginBottom: '4px' }}>
                  <AlertTriangle size={16} />
                  <span>Dossier Retrieval Error</span>
                </div>
                <div style={{ fontSize: 'var(--text-body-sm)' }}>{error}</div>
              </div>
            )}

            {dossier && !loading && <DossierStagesView dossier={dossier} activeTab={activeTab} s1={s1} s2={s2} s3={s3} s4={s4} s5={s5} />}
          </div>

          <div style={{ padding: '10px 16px', borderTop: '1px solid var(--color-rule)', background: 'var(--color-paper)', display: 'flex', alignItems: 'center', justifyContent: 'space-between', fontSize: 'var(--text-caption)', fontFamily: 'var(--font-precision)', color: 'var(--color-ink-soft)' }}>
            <span>DETERMINISTIC AUDIT STANDARD §7.2 | MONIKA FORTRESS</span>
            <button type="button" onClick={onClose} className="win-btn" style={{ padding: '4px 14px', fontSize: 'var(--text-body-sm)' }}>Close</button>
          </div>
        </WindowFrame>
      </div>
    </div>
  );
};
export default DecisionDossierModal;
