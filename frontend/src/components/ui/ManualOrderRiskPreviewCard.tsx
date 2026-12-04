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
  <div className="ws-mini-card" style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
      <span style={{ fontSize: '11px', fontWeight: 600, color: 'var(--color-ink-muted)', fontFamily: 'var(--font-sans)' }}>
        Real-Time Risk &amp; Reward Metrics
      </span>
      {loadingPreview && <span className="ws-pill ws-pill--warn">Calculating...</span>}
    </div>

    <div
      style={{
        display: 'grid',
        gridTemplateColumns: 'repeat(3, 1fr)',
        gap: '8px',
        textAlign: 'center',
        borderTop: '1px solid var(--color-rule-soft)',
        borderBottom: '1px solid var(--color-rule-soft)',
        padding: '8px 0',
      }}
    >
      <div>
        <span style={{ display: 'block', fontSize: '10.5px', color: 'var(--color-ink-muted)', marginBottom: '2px' }}>Est. Risk</span>
        <span className="tabular-nums" style={{ fontSize: '13px', fontFamily: 'var(--font-mono)', fontWeight: 600, color: 'var(--color-loss)' }}>
          {preview?.risk_amount != null ? `$${preview.risk_amount.toFixed(2)}` : '—'}
        </span>
      </div>
      <div style={{ borderLeft: '1px solid var(--color-rule-soft)', borderRight: '1px solid var(--color-rule-soft)' }}>
        <span style={{ display: 'block', fontSize: '10.5px', color: 'var(--color-ink-muted)', marginBottom: '2px' }}>Est. Reward</span>
        <span className="tabular-nums" style={{ fontSize: '13px', fontFamily: 'var(--font-mono)', fontWeight: 600, color: 'var(--color-gain)' }}>
          {preview?.reward_amount != null ? `$${preview.reward_amount.toFixed(2)}` : '—'}
        </span>
      </div>
      <div>
        <span style={{ display: 'block', fontSize: '10.5px', color: 'var(--color-ink-muted)', marginBottom: '2px' }}>R:R Ratio</span>
        <span className="tabular-nums" style={{ fontSize: '13px', fontFamily: 'var(--font-mono)', fontWeight: 600, color: 'var(--color-ink)' }}>
          {preview?.risk_reward_ratio != null ? `1:${preview.risk_reward_ratio.toFixed(2)}` : '—'}
        </span>
      </div>
    </div>

    <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '11.5px', fontFamily: 'var(--font-sans)' }}>
      {preview?.passed_risk_gate ? (
        <>
          <ShieldCheck size={14} color="var(--color-gain)" />
          <span style={{ color: 'var(--color-gain)', fontWeight: 600 }}>Deterministic RiskGate validation passed</span>
        </>
      ) : (
        <>
          <AlertTriangle size={14} color="var(--color-loss)" />
          <span style={{ color: 'var(--color-loss)', fontWeight: 600 }}>{preview?.violations?.[0] || 'Risk Gate warning'}</span>
        </>
      )}
    </div>
  </div>
);
