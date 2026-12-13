import React from 'react';
import { ShieldCheck, AlertTriangle } from 'lucide-react';

export interface ManualOrderPreviewData {
  estimated_risk_usd?: number | null;
  estimated_reward_usd?: number | null;
  rr_ratio?: number | null;
  sl_distance_pips?: number | null;
  tp_distance_pips?: number | null;
  risk_gate_allowed?: boolean;
  risk_gate_reason?: string | null;
  risk_amount?: number;
  reward_amount?: number;
  risk_reward_ratio?: number;
  passed_risk_gate?: boolean;
  violations?: string[];
  preview_token?: string | null;
  expires_at?: number | null;
}

export const ManualOrderRiskPreviewCard: React.FC<{
  preview: ManualOrderPreviewData | null;
  loadingPreview: boolean;
}> = ({ preview, loadingPreview }) => {
  const riskUsd = preview?.estimated_risk_usd ?? preview?.risk_amount;
  const rewardUsd = preview?.estimated_reward_usd ?? preview?.reward_amount;
  const rrRatio = preview?.rr_ratio ?? preview?.risk_reward_ratio;
  const gatePassed = preview?.risk_gate_allowed ?? preview?.passed_risk_gate ?? false;
  const gateWarning = preview?.risk_gate_reason || preview?.violations?.[0] || 'Risk Gate warning';

  return (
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
            {riskUsd != null ? `$${riskUsd.toFixed(2)}` : '—'}
          </span>
        </div>
        <div style={{ borderLeft: '1px solid var(--color-rule-soft)', borderRight: '1px solid var(--color-rule-soft)' }}>
          <span style={{ display: 'block', fontSize: '10.5px', color: 'var(--color-ink-muted)', marginBottom: '2px' }}>Est. Reward</span>
          <span className="tabular-nums" style={{ fontSize: '13px', fontFamily: 'var(--font-mono)', fontWeight: 600, color: 'var(--color-gain)' }}>
            {rewardUsd != null ? `$${rewardUsd.toFixed(2)}` : '—'}
          </span>
        </div>
        <div>
          <span style={{ display: 'block', fontSize: '10.5px', color: 'var(--color-ink-muted)', marginBottom: '2px' }}>R:R Ratio</span>
          <span className="tabular-nums" style={{ fontSize: '13px', fontFamily: 'var(--font-mono)', fontWeight: 600, color: 'var(--color-ink)' }}>
            {rrRatio != null ? `1:${rrRatio.toFixed(2)}` : '—'}
          </span>
        </div>
      </div>

      <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '11.5px', fontFamily: 'var(--font-sans)' }}>
        {gatePassed ? (
          <>
            <ShieldCheck size={14} color="var(--color-gain)" />
            <span style={{ color: 'var(--color-gain)', fontWeight: 600 }}>Deterministic RiskGate validation passed</span>
          </>
        ) : (
          <>
            <AlertTriangle size={14} color="var(--color-loss)" />
            <span style={{ color: 'var(--color-loss)', fontWeight: 600 }}>{gateWarning}</span>
          </>
        )}
      </div>
    </div>
  );
};
