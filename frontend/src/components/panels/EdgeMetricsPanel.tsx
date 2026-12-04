import React from 'react';
import { Skeleton } from '../ui/Skeleton';
import { useDashboardStore } from '../../store/dashboardStore';
import { fmt } from '../../lib/formatters';
import { AlertTriangle } from 'lucide-react';

export const EdgeMetricsPanel: React.FC = () => {
  const { edgeMetrics, loading } = useDashboardStore();

  if (loading) {
    return (
      <div className="ws-surface" style={{ padding: '16px' }}>
        <Skeleton height="180px" />
      </div>
    );
  }

  if (!edgeMetrics) {
    return (
      <div className="ws-surface">
        <div style={{ textAlign: 'center', color: 'var(--color-ink-muted)', padding: '36px', fontSize: '12px' }}>
          No edge metrics available.
        </div>
      </div>
    );
  }

  const periods = ['7d', '14d', '30d'] as const;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      {edgeMetrics.alert && (
        <div
          className="ws-mini-card"
          style={{
            background: 'var(--color-loss-bg)',
            borderColor: 'var(--color-loss-border)',
            padding: '12px 16px',
            display: 'flex',
            alignItems: 'center',
            gap: '12px',
          }}
        >
          <AlertTriangle color="var(--color-loss)" size={17} />
          <div>
            <div style={{ fontSize: '12px', fontWeight: 700, color: 'var(--color-loss)' }}>
              WARNING — NEGATIVE EXPECTANCY DEFICIT
            </div>
            <div style={{ fontSize: '12px', color: 'var(--color-ink-secondary)', marginTop: '2px', lineHeight: 1.4 }}>
              Expectancy is negative across recent evaluation periods. Review analysis and arbitration quality.
            </div>
          </div>
        </div>
      )}

      <div
        className="edge-periods-grid"
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))',
          gap: '14px',
        }}
      >
        {periods.map((period) => {
          const data = edgeMetrics.edge_metrics?.[period];
          if (!data) {
            return (
              <div key={period} className="ws-surface">
                <div className="ws-section-head">
                  <span className="ws-section-title">Rolling Window · {period.toUpperCase()}</span>
                </div>
                <div style={{ color: 'var(--color-ink-muted)', padding: '24px 16px', textAlign: 'center', fontSize: '12px' }}>
                  No closed trades archived for {period}.
                </div>
              </div>
            );
          }

          const m = data as {
            insufficient_data?: boolean;
            is_profitable?: boolean;
            win_rate_pct?: number;
            expectancy_per_trade_R?: number;
            avg_rr_achieved?: number;
            total_trades?: number;
            avg_holding_hours?: number;
          };
          const isInsuff = Boolean(m.insufficient_data);
          const isProfitable = Boolean(m.is_profitable);
          const winRatePct = Number(m.win_rate_pct ?? 0);
          const expR = Number(m.expectancy_per_trade_R ?? 0);
          const expColor = expR > 0 ? 'var(--color-gain)' : expR < 0 ? 'var(--color-loss)' : 'var(--color-ink-muted)';

          return (
            <div key={period} className="ws-surface">
              <div className="ws-section-head">
                <span className="ws-section-title">Rolling Window · {period.toUpperCase()}</span>
                {!isInsuff && (
                  <span className={`ws-pill ${isProfitable ? 'ws-pill--gain' : 'ws-pill--loss'}`}>
                    {isProfitable ? 'Profitable Edge' : 'No Edge'}
                  </span>
                )}
              </div>

              {isInsuff ? (
                <div style={{ color: 'var(--color-ink-muted)', fontSize: '12px', textAlign: 'center', fontStyle: 'italic', padding: '28px 16px' }}>
                  Insufficient data recorded (Min. 5 trades)
                </div>
              ) : (
                <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
                  <div style={{ paddingBottom: '10px', borderBottom: '1px solid var(--color-rule-soft)' }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', marginBottom: '6px' }}>
                      <span style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)' }}>Win Rate</span>
                      <span
                        className="tabular-nums"
                        style={{
                          fontFamily: 'var(--font-mono)',
                          fontSize: '21px',
                          fontWeight: 700,
                          color: winRatePct >= 55 ? 'var(--color-gain)' : winRatePct >= 44 ? 'var(--color-warn)' : 'var(--color-loss)',
                        }}
                      >
                        {winRatePct.toFixed(1)}%
                      </span>
                    </div>
                    <div style={{ width: '100%', height: '6px', background: 'var(--color-well)', border: '1px solid var(--color-rule-soft)', borderRadius: '999px', overflow: 'hidden' }}>
                      <div
                        style={{
                          height: '100%',
                          borderRadius: '999px',
                          width: `${Math.min(100, Math.max(0, winRatePct))}%`,
                          background: winRatePct >= 55 ? 'var(--color-gain)' : winRatePct >= 44 ? 'var(--color-warn)' : 'var(--color-loss)',
                        }}
                      />
                    </div>
                  </div>

                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: '12px' }}>
                    <span style={{ color: 'var(--color-ink-muted)' }}>Expectancy</span>
                    <span className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', fontWeight: 700, color: expColor }}>
                      {fmt.r(expR)}
                    </span>
                  </div>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: '12px' }}>
                    <span style={{ color: 'var(--color-ink-muted)' }}>Avg R:R</span>
                    <span className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', color: 'var(--color-ink)' }}>
                      {Number(m.avg_rr_achieved ?? 0).toFixed(2)}
                    </span>
                  </div>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: '12px' }}>
                    <span style={{ color: 'var(--color-ink-muted)' }}>Trades</span>
                    <span className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', color: 'var(--color-ink)' }}>
                      {Number(m.total_trades ?? 0)}
                    </span>
                  </div>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: '12px' }}>
                    <span style={{ color: 'var(--color-ink-muted)' }}>Avg Hold</span>
                    <span className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', color: 'var(--color-ink)' }}>
                      {fmt.hours(Number(m.avg_holding_hours ?? 0))}
                    </span>
                  </div>
                </div>
              )}
            </div>
          );
        })}
      </div>

      <div className="ws-surface">
        <div className="ws-section-head">
          <span className="ws-section-title">Quantitative Edge Mandate</span>
        </div>
        <div className="ws-section-body">
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: '10px', fontSize: '12px' }}>
            <div className="ws-mini-card">
              <div style={{ fontSize: '11.5px', fontWeight: 600, color: 'var(--color-gain)', marginBottom: '3px' }}>
                Benchmark Win Rate (≥ 50%)
              </div>
              <div style={{ color: 'var(--color-ink-muted)', lineHeight: 1.5 }}>
                Minimum win rate required to maintain statistical edge across FX and commodities markets.
              </div>
            </div>
            <div className="ws-mini-card">
              <div style={{ fontSize: '11.5px', fontWeight: 600, color: 'var(--color-ink)', marginBottom: '3px' }}>
                Expectancy R (&gt; +0.20R)
              </div>
              <div style={{ color: 'var(--color-ink-muted)', lineHeight: 1.5 }}>
                Formula: (WR × Avg Win R) - (LR × Avg Loss R). Computes mathematical expectancy per unit of risk.
              </div>
            </div>
            <div className="ws-mini-card">
              <div style={{ fontSize: '11.5px', fontWeight: 600, color: 'var(--color-warn)', marginBottom: '3px' }}>
                RiskGate Auto-Mitigation
              </div>
              <div style={{ color: 'var(--color-ink-muted)', lineHeight: 1.5 }}>
                When 14-day rolling expectancy falls below zero, RiskGate engages capital protection and reduces sizing.
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
