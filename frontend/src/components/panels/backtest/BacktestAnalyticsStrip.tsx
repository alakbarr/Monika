import React from 'react';
import { Badge } from '../../ui/Badge';
import { Card } from '../../ui/Card';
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
    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: 'var(--space-md)' }}>
      <Card title="CUSTOM BACKTEST EQUITY CURVE">
        <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)', marginBottom: '6px' }}>
          {analytics.custom_strategy_name
            ? `${analytics.custom_strategy_name} (${analytics.symbol || '—'} · ${analytics.timeframe || '—'})`
            : `Run #${analytics.run_id}`}
        </div>
        {svgPoints ? (
          <svg viewBox="0 0 300 84" width="100%" height="84" aria-label="Equity Curve Sparkline">
            <polyline fill="none" stroke="var(--color-moss)" strokeWidth="2.2" points={svgPoints} />
          </svg>
        ) : (
          <div style={{ fontSize: 'var(--text-body-sm)', color: 'var(--color-ink-soft)' }}>Insufficient points for curve</div>
        )}
        <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)', marginTop: '4px' }}>
          <span>LOW: ${minEq.toFixed(0)}</span>
          <span>PEAK: ${maxEq.toFixed(0)}</span>
        </div>
      </Card>

      <Card title="MONTE CARLO STRESS FAN">
        <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)', marginBottom: '6px' }}>
          {Number(mc.num_simulations || 0)} permutation paths
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '8px', fontSize: 'var(--text-body-sm)' }}>
          <div>
            <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)' }}>VAR 95% MAX DD</div>
            <strong style={{ color: 'var(--color-ochre)' }}>{Number(mc.var_95_drawdown_pct || 0).toFixed(2)}%</strong>
          </div>
          <div>
            <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)' }}>VAR 99% MAX DD</div>
            <strong style={{ color: 'var(--color-loss)' }}>{Number(mc.var_99_drawdown_pct || 0).toFixed(2)}%</strong>
          </div>
          <div>
            <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)' }}>P5 / P50 / P95 EQUITY</div>
            <strong>
              ${Number(eqDist.p5 || 0).toFixed(0)} / ${Number(eqDist.median_p50 || 0).toFixed(0)} / ${Number(eqDist.p95 || 0).toFixed(0)}
            </strong>
          </div>
          <div>
            <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)' }}>RUIN PROB</div>
            <strong>{Number(mc.ruin_probability_pct || 0).toFixed(2)}%</strong>
          </div>
        </div>
      </Card>

      <Card title="CSCV BACKTEST OVERFIT (PBO)">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '6px' }}>
          <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)' }}>Rust C-ABI Combinatorial Symmetric CV</span>
          {pboVal !== null ? (
            <Badge variant={isOverfit ? 'warn' : 'active'}>{isOverfit ? 'OVERFIT RISK' : 'PASS'}</Badge>
          ) : (
            <Badge variant="neutral">NEED &gt;=8 TRADES</Badge>
          )}
        </div>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', fontSize: 'var(--text-body-sm)' }}>
          <div>
            <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)' }}>OVERFIT PROB (PBO)</div>
            <strong style={{ fontSize: 'var(--text-title-md)' }}>
              {pboVal !== null ? `${(pboVal * 100).toFixed(1)}%` : '—'}
            </strong>
          </div>
          <div>
            <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)' }}>MEDIAN OOS RANK</div>
            <strong>
              {typeof pbo.median_oos_rank === 'number' ? `${(pbo.median_oos_rank * 100).toFixed(1)}%` : '—'}
            </strong>
          </div>
          <div>
            <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)' }}>SPLITS</div>
            <strong>{Number(pbo.n_combinations || 0)}</strong>
          </div>
        </div>
      </Card>
    </div>
  );
};
