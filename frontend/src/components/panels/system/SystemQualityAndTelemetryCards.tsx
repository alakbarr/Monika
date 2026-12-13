import React from 'react';
import { Badge } from '../../ui/Badge';
import { fmt } from '../../../lib/formatters';
import type { AnalysisQualityRealtimeResponse, SSVPHealthResponse } from '../../../types/openapi';
import { AlertTriangle, ShieldCheck } from 'lucide-react';

interface SystemQualityCardProps {
  analysisQuality: AnalysisQualityRealtimeResponse | null;
}

export const SystemQualityCard: React.FC<SystemQualityCardProps> = ({ analysisQuality }) => {
  if (!analysisQuality) return null;

  const dist = analysisQuality.confluence_score_distribution ?? { high: 0, medium: 0, low: 0 };
  const total = (dist.high ?? 0) + (dist.medium ?? 0) + (dist.low ?? 0);

  return (
    <section className="ws-surface">
      <div className="ws-section-head">
        <span className="ws-section-title">ANALYSIS QUALITY METRICS (7D)</span>
        {analysisQuality.alert && <AlertTriangle size={15} color="var(--color-warn)" />}
      </div>
      <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
        <div className="ws-sys-kpi-2x2">
          {[
            {
              label: 'Compliance',
              value: fmt.pct(analysisQuality.compliance_rate_pct ?? 0),
              color: (analysisQuality.compliance_rate_pct ?? 0) >= 90 ? 'var(--color-gain)' : 'var(--color-warn)',
            },
            {
              label: 'Win Rate',
              value: analysisQuality.win_rate_pct != null ? fmt.pct(analysisQuality.win_rate_pct) : '—',
              color: (analysisQuality.win_rate_pct ?? 0) >= 45 ? 'var(--color-gain)' : 'var(--color-loss)',
            },
            {
              label: 'Confluence',
              value: analysisQuality.avg_confluence_score?.toFixed(1) ?? '—',
              color: 'var(--color-ink)',
            },
            {
              label: 'Priced-In',
              value: analysisQuality.avg_priced_in_score?.toFixed(1) ?? '—',
              color: 'var(--color-ink)',
            },
          ].map(({ label, value, color }) => (
            <div key={label} className="ws-mini-card" style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
              <span className="ws-kpi-label" style={{ textTransform: 'uppercase' }}>{label}</span>
              <span
                className="tabular-nums"
                style={{
                  fontFamily: 'var(--font-mono)',
                  fontWeight: 700,
                  fontSize: '17px',
                  color,
                }}
              >
                {value}
              </span>
            </div>
          ))}
        </div>

        <div>
          <div
            style={{
              fontSize: '11px',
              color: 'var(--color-ink-muted)',
              textTransform: 'uppercase',
              letterSpacing: '0.05em',
              marginBottom: '8px',
              fontWeight: 600,
              fontFamily: 'var(--font-mono)',
            }}
          >
            CONFLUENCE TIER DISTRIBUTION
          </div>
          <div
            style={{
              display: 'flex',
              gap: '2px',
              alignItems: 'center',
              height: '8px',
              borderRadius: '999px',
              overflow: 'hidden',
              background: 'var(--color-well)',
              border: '1px solid var(--color-rule-soft)',
            }}
          >
            {total > 0 &&
              (['high', 'medium', 'low'] as const).map((tier) => {
                const count = dist[tier] ?? 0;
                if (count <= 0) return null;
                const pct = (count / total) * 100;
                const colors = {
                  high: 'var(--color-gain)',
                  medium: 'var(--color-warn)',
                  low: 'var(--color-loss)',
                };
                return (
                  <div
                    key={tier}
                    style={{ width: `${pct}%`, height: '100%', background: colors[tier] }}
                    title={`${tier}: ${count} (${pct.toFixed(0)}%)`}
                  />
                );
              })}
          </div>
          <div
            className="tabular-nums"
            style={{
              display: 'flex',
              justifyContent: 'space-between',
              fontSize: '11.5px',
              marginTop: '8px',
              fontFamily: 'var(--font-mono)',
              fontWeight: 600,
            }}
          >
            <span style={{ color: 'var(--color-gain)' }}>High: {dist.high ?? 0}</span>
            <span style={{ color: 'var(--color-warn)' }}>Med: {dist.medium ?? 0}</span>
            <span style={{ color: 'var(--color-loss)' }}>Low: {dist.low ?? 0}</span>
          </div>
        </div>
      </div>
    </section>
  );
};

interface SsvpHealthCardProps {
  ssvpHealth: SSVPHealthResponse | null;
}

export const SsvpHealthCard: React.FC<SsvpHealthCardProps> = ({ ssvpHealth }) => {
  if (!ssvpHealth) return null;

  const cal = (ssvpHealth.calibration ?? {}) as {
    result?: {
      is_cds_predictive?: boolean;
      new_thresholds?: { block_buysell?: number };
      current_thresholds?: { block_buysell?: number };
    };
    calibrated_threshold?: number;
    new_thresholds?: { block_buysell?: number };
    current_thresholds?: { block_buysell?: number };
  };
  const cdsThreshold =
    cal.calibrated_threshold ??
    cal.result?.new_thresholds?.block_buysell ??
    cal.result?.current_thresholds?.block_buysell ??
    cal.new_thresholds?.block_buysell ??
    cal.current_thresholds?.block_buysell;
  const inf = (ssvpHealth.inflation ?? {}) as { detected?: boolean };

  return (
    <section className="ws-surface">
      <div className="ws-section-head">
        <span className="ws-section-title">
          <ShieldCheck size={15} color="var(--color-gain)" />
          <span>SSVP &amp; CDS CALIBRATION TELEMETRY</span>
        </span>
        <Badge variant={ssvpHealth.status === 'healthy' ? 'profit' : 'warn'} dot={false}>
          {(ssvpHealth.status || 'degraded').toUpperCase()}
        </Badge>
      </div>
      <div className="ws-section-body">
        <div className="ws-sys-kpi-2x2">
          <div className="ws-mini-card" style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
            <span className="ws-kpi-label" style={{ textTransform: 'uppercase' }}>CDS Predictive Signal</span>
            <span
              style={{
                fontFamily: 'var(--font-mono)',
                fontWeight: 700,
                fontSize: '12.5px',
                color:
                  cal.result?.is_cds_predictive === true
                    ? 'var(--color-gain)'
                    : cal.result?.is_cds_predictive === false
                      ? 'var(--color-loss)'
                      : 'var(--color-warn)',
              }}
            >
              {cal.result?.is_cds_predictive === true
                ? 'VALID / PREDICTIVE'
                : cal.result?.is_cds_predictive === false
                  ? 'CALIBRATION DRIFT'
                  : 'UNVERIFIED'}
            </span>
          </div>
          <div className="ws-mini-card" style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
            <span className="ws-kpi-label" style={{ textTransform: 'uppercase' }}>CDS Threshold</span>
            <span className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', fontWeight: 700, fontSize: '13.5px', color: 'var(--color-ink)' }}>
              {cdsThreshold != null ? `${cdsThreshold.toFixed(2)}` : 'UNVERIFIED'}
            </span>
          </div>
          <div className="ws-mini-card" style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
            <span className="ws-kpi-label" style={{ textTransform: 'uppercase' }}>Score Inflation</span>
            <span
              style={{
                fontFamily: 'var(--font-mono)',
                fontWeight: 700,
                fontSize: '12.5px',
                color: inf.detected === true ? 'var(--color-loss)' : inf.detected === false ? 'var(--color-gain)' : 'var(--color-warn)',
              }}
            >
              {inf.detected === true ? 'INFLATION DETECTED' : inf.detected === false ? 'NORMAL / UNBIASED' : 'UNVERIFIED'}
            </span>
          </div>
          <div className="ws-mini-card" style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
            <span className="ws-kpi-label" style={{ textTransform: 'uppercase' }}>Telemetry Updated</span>
            <span className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', fontWeight: 600, fontSize: '12.5px', color: 'var(--color-ink-muted)' }}>
              {new Date(ssvpHealth.timestamp).toLocaleTimeString()}
            </span>
          </div>
        </div>
      </div>
    </section>
  );
};
