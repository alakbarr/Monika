import React from 'react';
import { ShieldCheck, AlertTriangle } from 'lucide-react';

export interface ManualOrderPreviewData {
  risk_amount?: number;
  reward_amount?: number;
  risk_reward_ratio?: number;
  sl_distance_pips?: number;
  tp_distance_pips?: number;
  passed_risk_gate?: boolean;
  violations?: string[];
  preview_token?: string;
  expires_at?: number;
}

export const ManualOrderRiskPreviewCard: React.FC<{
  preview: ManualOrderPreviewData | null;
  loadingPreview: boolean;
}> = ({ preview, loadingPreview }) => (
  <div style={{ padding: '12px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', display: 'flex', flexDirection: 'column', gap: '8px' }}>
    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
      <span className="editorial-kicker">II. REAL-TIME RISK &amp; REWARD METRICS</span>
      {loadingPreview && <span style={{ fontSize: '11px', fontFamily: 'var(--font-precision)', color: 'var(--color-ink-muted)' }}>Calculating...</span>}
    </div>

    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: '8px', textAlign: 'center', borderTop: '1px solid var(--color-rule)', borderBottom: '1px solid var(--color-rule)', padding: '8px 0' }}>
      <div>
        <span className="editorial-kicker" style={{ display: 'block', marginBottom: '2px' }}>EST. RISK</span>
        <span className="tabular-nums" style={{ fontSize: '13px', fontFamily: 'var(--font-precision)', fontWeight: 600, color: 'var(--color-ledger-red)' }}>
          {preview?.risk_amount != null ? `$${preview.risk_amount.toFixed(2)}` : '—'}
        </span>
      </div>
      <div style={{ borderLeft: '1px solid var(--color-rule)', borderRight: '1px solid var(--color-rule)' }}>
        <span className="editorial-kicker" style={{ display: 'block', marginBottom: '2px' }}>EST. REWARD</span>
        <span className="tabular-nums" style={{ fontSize: '13px', fontFamily: 'var(--font-precision)', fontWeight: 600, color: 'var(--color-ledger-green)' }}>
          {preview?.reward_amount != null ? `$${preview.reward_amount.toFixed(2)}` : '—'}
        </span>
      </div>
      <div>
        <span className="editorial-kicker" style={{ display: 'block', marginBottom: '2px' }}>R:R RATIO</span>
        <span className="tabular-nums" style={{ fontSize: '13px', fontFamily: 'var(--font-precision)', fontWeight: 600, color: 'var(--color-ink)' }}>
          {preview?.risk_reward_ratio != null ? `1:${preview.risk_reward_ratio.toFixed(2)}` : '—'}
        </span>
      </div>
    </div>

    <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '11px', fontFamily: 'var(--font-precision)' }}>
      {preview?.passed_risk_gate ? (
        <>
          <ShieldCheck size={14} color="var(--color-ledger-green)" />
          <span style={{ color: 'var(--color-ledger-green)', fontWeight: 600 }}>Deterministic RiskGate validation passed</span>
        </>
      ) : (
        <>
          <AlertTriangle size={14} color="var(--color-ledger-red)" />
          <span style={{ color: 'var(--color-ledger-red)', fontWeight: 600 }}>{preview?.violations?.[0] || 'Risk Gate warning'}</span>
        </>
      )}
    </div>
  </div>
);
