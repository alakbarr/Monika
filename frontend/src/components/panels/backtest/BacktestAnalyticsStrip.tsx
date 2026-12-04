import React from 'react';
import type { CustomBacktestAnalyticsResponse } from '../../../types/openapi';

interface BacktestAnalyticsStripProps {
  analytics: CustomBacktestAnalyticsResponse | null;
}

export const BacktestAnalyticsStrip: React.FC<BacktestAnalyticsStripProps> = ({ analytics }) => {
  const curve = analytics?.equity_curve || [];
  if (!analytics || curve.length === 0) {
    return null;
  }

  const mc = (analytics.monte_carlo || {}) as Record<string, unknown>;
  const eqDist = (mc.final_equity_distribution || {}) as Record<string, number>;
  const pbo = (analytics.cscv_pbo || {}) as Record<string, unknown>;

  const eqValues = curve.map((pt) => Number(pt.equity || 0));
  const minEq = Math.min(...eqValues);
  const maxEq = Math.max(...eqValues);
  const span = Math.max(maxEq - minEq, 1);

  const svgPoints =
    eqValues.length >= 2
      ? eqValues
          .map((v, i) => {
            const x = ((i / (eqValues.length - 1)) * 280 + 10).toFixed(1);
            const y = (74 - ((v - minEq) / span) * 60).toFixed(1);
            return `${x},${y}`;
          })
          .join(' ')
      : '';

  const pboVal = typeof pbo.pbo === 'number' ? pbo.pbo : null;
  const isOverfit = Boolean(pbo.is_overfit);

  return (
    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: '16px' }}>
      <div className="ws-surface">
        <div className="ws-section-head">
          <span className="ws-section-title">CUSTOM BACKTEST EQUITY CURVE</span>
          <span className="ws-section-sub" style={{ fontFamily: 'var(--font-mono)' }}>
            {analytics.custom_strategy_name
              ? `${analytics.custom_strategy_name} (${analytics.symbol || '—'} · ${analytics.timeframe || '—'})`
              : `Run #${analytics.run_id}`}
          </span>
        </div>
        <div className="ws-section-body">
          {svgPoints ? (
            <svg viewBox="0 0 300 84" width="100%" height="84" aria-label="Equity Curve Sparkline">
              <polyline fill="none" stroke="var(--color-gain)" strokeWidth="2.2" points={svgPoints} />
            </svg>
          ) : (
            <div style={{ fontSize: '12px', color: 'var(--color-ink-muted)', padding: '12px 0' }}>
              Insufficient points for curve
            </div>
          )}
          <div
            className="tabular-nums"
            style={{
              display: 'flex',
              justifyContent: 'space-between',
              fontSize: '11px',
              fontFamily: 'var(--font-mono)',
              color: 'var(--color-ink-muted)',
              marginTop: '6px',
            }}
          >
            <span>LOW: ${minEq.toFixed(0)}</span>
            <span>PEAK: ${maxEq.toFixed(0)}</span>
          </div>
        </div>
      </div>

      <div className="ws-surface">
        <div className="ws-section-head">
          <span className="ws-section-title">MONTE CARLO STRESS FAN</span>
          <span className="ws-section-sub" style={{ fontFamily: 'var(--font-mono)' }}>
            {Number(mc.num_simulations || 0)} paths
          </span>
        </div>
        <div className="ws-section-body">
          <div className="tabular-nums" style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '10px' }}>
            <div className="ws-mini-card">
              <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>VAR 95% MAX DD</div>
              <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '13px', color: 'var(--color-warn)' }}>
                {Number(mc.var_95_drawdown_pct || 0).toFixed(2)}%
              </strong>
            </div>
            <div className="ws-mini-card">
              <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>VAR 99% MAX DD</div>
              <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '13px', color: 'var(--color-loss)' }}>
                {Number(mc.var_99_drawdown_pct || 0).toFixed(2)}%
              </strong>
            </div>
            <div className="ws-mini-card">
              <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>P5 / P50 / P95</div>
              <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', color: 'var(--color-ink)' }}>
                ${Number(eqDist.p5 || 0).toFixed(0)} / ${Number(eqDist.median_p50 || 0).toFixed(0)} / ${Number(eqDist.p95 || 0).toFixed(0)}
              </strong>
            </div>
            <div className="ws-mini-card">
              <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>RUIN PROB</div>
              <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '13px', color: 'var(--color-ink)' }}>
                {Number(mc.ruin_probability_pct || 0).toFixed(2)}%
              </strong>
            </div>
          </div>
        </div>
      </div>

      <div className="ws-surface">
        <div className="ws-section-head">
          <span className="ws-section-title">CSCV BACKTEST OVERFIT (PBO)</span>
          {pboVal !== null ? (
            <span className={`ws-pill ${isOverfit ? 'ws-pill--warn' : 'ws-pill--gain'}`}>
              {isOverfit ? 'OVERFIT RISK' : 'PASS'}
            </span>
          ) : (
            <span className="ws-pill">NEED &gt;=8 TRADES</span>
          )}
        </div>
        <div className="ws-section-body">
          <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', marginBottom: '10px' }}>
            Rust C-ABI Combinatorial Symmetric CV
          </div>
          <div className="tabular-nums" style={{ display: 'grid', gridTemplateColumns: 'repeat(3, minmax(0, 1fr))', gap: '8px' }}>
            <div className="ws-mini-card">
              <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>OVERFIT PBO</div>
              <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '14px', color: 'var(--color-ink)' }}>
                {pboVal !== null ? `${(pboVal * 100).toFixed(1)}%` : '—'}
              </strong>
            </div>
            <div className="ws-mini-card">
              <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>OOS RANK</div>
              <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '14px', color: 'var(--color-ink)' }}>
                {typeof pbo.median_oos_rank === 'number' ? `${(pbo.median_oos_rank * 100).toFixed(1)}%` : '—'}
              </strong>
            </div>
            <div className="ws-mini-card">
              <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>SPLITS</div>
              <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '14px', color: 'var(--color-ink)' }}>
                {Number(pbo.n_combinations || 0)}
              </strong>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
