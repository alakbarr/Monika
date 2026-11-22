import React from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import { fmt } from '../../../lib/formatters';
import type { AnalysisQualityRealtimeResponse, SSVPHealthResponse } from '../../../types/openapi';
import { AlertTriangle, ShieldCheck } from 'lucide-react';

interface SystemQualityCardProps {
  analysisQuality: AnalysisQualityRealtimeResponse | null;
}

export const SystemQualityCard: React.FC<SystemQualityCardProps> = ({ analysisQuality }) => {
  if (!analysisQuality) return null;

  return (
    <Card
      header={
        <div style={{ display: 'flex', alignItems: 'center', gap: '10px', width: '100%' }}>
          <div
            style={{
              fontSize: 'var(--text-caption)',
              fontWeight: 'var(--weight-bold)',
              color: 'var(--color-ink-muted)',
              textTransform: 'uppercase',
              letterSpacing: '0.1em',
              fontFamily: 'var(--font-precision)',
            }}
          >
            ANALYSIS QUALITY METRICS (7D)
          </div>
          {analysisQuality.alert && <AlertTriangle size={16} color="var(--color-brass)" />}
        </div>
      }
    >
      <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
        <div
          style={{
            display: 'grid',
            gridTemplateColumns: '1fr 1fr',
            gap: '12px',
            background: 'var(--color-surface)',
            padding: '16px',
            borderRadius: '2px',
            border: '1px solid var(--color-rule)',
          }}
        >
          {[
            {
              label: 'Compliance',
              value: fmt.pct(analysisQuality.compliance_rate_pct ?? 0),
              color: (analysisQuality.compliance_rate_pct ?? 0) >= 90 ? 'var(--color-profit)' : 'var(--color-brass)',
            },
            {
              label: 'Win Rate',
              value: analysisQuality.win_rate_pct != null ? fmt.pct(analysisQuality.win_rate_pct) : '—',
              color: (analysisQuality.win_rate_pct ?? 0) >= 45 ? 'var(--color-profit)' : 'var(--color-loss)',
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
            <div key={label} style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
              <span
                style={{
                  fontSize: 'var(--text-xs)',
                  color: 'var(--color-ink-muted)',
                  textTransform: 'uppercase',
                  letterSpacing: '0.05em',
                  fontFamily: 'var(--font-precision)',
                }}
              >
                {label}
              </span>
              <span
                style={{
                  fontFamily: 'var(--font-precision)',
                  fontVariantNumeric: 'tabular-nums',
                  fontWeight: 'var(--weight-bold)',
                  fontSize: 'var(--text-title-sm)',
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
              fontSize: 'var(--text-xs)',
              color: 'var(--color-ink-muted)',
              textTransform: 'uppercase',
              letterSpacing: '0.05em',
              marginBottom: '8px',
              fontWeight: 'var(--weight-bold)',
              fontFamily: 'var(--font-precision)',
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
              borderRadius: '2px',
              overflow: 'hidden',
              border: '1px solid var(--color-rule)',
            }}
          >
            {(['high', 'medium', 'low'] as const).map((tier) => {
              const dist = analysisQuality.confluence_score_distribution ?? { high: 0, medium: 0, low: 0 };
              const total = (dist.high ?? 0) + (dist.medium ?? 0) + (dist.low ?? 0);
              const pct = total > 0 ? ((dist[tier] ?? 0) / total) * 100 : 0;
              const colors = {
                high: 'var(--color-profit)',
                medium: 'var(--color-brass)',
                low: 'var(--color-loss)',
              };
              return (
                <div
                  key={tier}
                  style={{ width: `${pct || 1}%`, height: '100%', background: colors[tier] }}
                  title={`${tier}: ${dist[tier] ?? 0} (${pct.toFixed(0)}%)`}
                />
              );
            })}
          </div>
          <div
            style={{
              display: 'flex',
              justifyContent: 'space-between',
              fontSize: 'var(--text-xs)',
              color: 'var(--color-ink-muted)',
              marginTop: '8px',
              fontFamily: 'var(--font-precision)',
              fontVariantNumeric: 'tabular-nums',
              fontWeight: 'var(--weight-bold)',
            }}
          >
            <span style={{ color: 'var(--color-profit)' }}>High: {analysisQuality.confluence_score_distribution?.high ?? 0}</span>
            <span style={{ color: 'var(--color-brass)' }}>Med: {analysisQuality.confluence_score_distribution?.medium ?? 0}</span>
            <span style={{ color: 'var(--color-loss)' }}>Low: {analysisQuality.confluence_score_distribution?.low ?? 0}</span>
          </div>
        </div>
      </div>
    </Card>
  );
};

interface SsvpHealthCardProps {
  ssvpHealth: SSVPHealthResponse | null;
}

export const SsvpHealthCard: React.FC<SsvpHealthCardProps> = ({ ssvpHealth }) => {
  if (!ssvpHealth) return null;

  const cal = (ssvpHealth.calibration ?? {}) as { result?: { is_cds_predictive?: boolean }; calibrated_threshold?: number };
  const inf = (ssvpHealth.inflation ?? {}) as { detected?: boolean };

  return (
    <Card
      header={
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', width: '100%' }}>
          <div
            style={{
              fontSize: 'var(--text-caption)',
              fontWeight: 'var(--weight-bold)',
              color: 'var(--color-ink-muted)',
              textTransform: 'uppercase',
              letterSpacing: '0.1em',
              fontFamily: 'var(--font-precision)',
              display: 'flex',
              alignItems: 'center',
              gap: '8px',
            }}
          >
            <ShieldCheck size={16} color="var(--color-profit)" />
            <span>SSVP & CDS CALIBRATION TELEMETRY</span>
          </div>
          <Badge variant={ssvpHealth.status === 'healthy' ? 'profit' : 'warn'}>
            {(ssvpHealth.status || 'degraded').toUpperCase()}
          </Badge>
        </div>
      }
    >
      <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))',
            gap: '12px',
            background: 'var(--color-surface)',
            padding: '16px',
            borderRadius: '2px',
            border: '1px solid var(--color-rule)',
          }}
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
            <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)', textTransform: 'uppercase', fontFamily: 'var(--font-precision)' }}>
              CDS Predictive Signal
            </span>
            <span
              style={{
                fontFamily: 'var(--font-precision)',
                fontWeight: 'var(--weight-bold)',
                fontSize: 'var(--text-body)',
                color:
                  cal.result?.is_cds_predictive === true
                    ? 'var(--color-profit)'
                    : cal.result?.is_cds_predictive === false
                      ? 'var(--color-loss)'
                      : 'var(--color-brass)',
              }}
            >
              {cal.result?.is_cds_predictive === true
                ? 'VALID / PREDICTIVE'
                : cal.result?.is_cds_predictive === false
                  ? 'CALIBRATION DRIFT'
                  : 'UNVERIFIED'}
            </span>
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
            <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)', textTransform: 'uppercase', fontFamily: 'var(--font-precision)' }}>
              CDS Threshold
            </span>
            <span style={{ fontFamily: 'var(--font-precision)', fontWeight: 'var(--weight-bold)', fontSize: 'var(--text-body)', color: 'var(--color-ink)' }}>
              {cal.calibrated_threshold != null ? `${cal.calibrated_threshold.toFixed(2)}` : 'UNVERIFIED'}
            </span>
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
            <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)', textTransform: 'uppercase', fontFamily: 'var(--font-precision)' }}>
              Score Inflation
            </span>
            <span
              style={{
                fontFamily: 'var(--font-precision)',
                fontWeight: 'var(--weight-bold)',
                fontSize: 'var(--text-body)',
                color: inf.detected === true ? 'var(--color-loss)' : inf.detected === false ? 'var(--color-profit)' : 'var(--color-brass)',
              }}
            >
              {inf.detected === true ? 'INFLATION DETECTED' : inf.detected === false ? 'NORMAL / UNBIASED' : 'UNVERIFIED'}
            </span>
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
            <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)', textTransform: 'uppercase', fontFamily: 'var(--font-precision)' }}>
              Telemetry Updated
            </span>
            <span style={{ fontFamily: 'var(--font-precision)', fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)' }}>
              {new Date(ssvpHealth.timestamp).toLocaleTimeString()}
            </span>
          </div>
        </div>
      </div>
    </Card>
  );
};
