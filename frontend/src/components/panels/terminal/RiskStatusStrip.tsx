import React from 'react';
import { useDashboardStore } from '../../../store/dashboardStore';

export const RiskStatusStrip: React.FC<{ pendingCount: number }> = ({ pendingCount }) => {
  const { overview, riskState, positions } = useDashboardStore();
  const openCount = positions.filter((p) => p.status === 'open').length;
  const maxPositions = riskState?.max_positions ?? 5;
  const ddPct = Math.abs(riskState?.daily_pnl_pct ?? overview?.daily_pnl_pct ?? 0);
  const maxDdPct = riskState?.max_daily_drawdown_pct ?? 3.0;
  const openRiskPct = riskState?.total_open_risk_pct ?? 0;
  const paused = overview?.trading_paused ?? riskState?.trading_paused ?? false;
  const isLiveMode = overview?.is_live === true || overview?.is_paper === false;

  return (
    <div className="ws-kpi-strip" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))' }}>
      <div className="ws-kpi-cell" style={{ padding: '10px 16px', gap: '4px' }}>
        <div className="ws-kpi-label">Execution Gate</div>
        <div style={{ display: 'flex', alignItems: 'center', gap: '6px', marginTop: '1px' }}>
          <span className={`ws-pill ${paused ? 'ws-pill--loss' : 'ws-pill--gain'}`}>
            <span
              style={{
                width: '6px',
                height: '6px',
                borderRadius: '50%',
                background: paused ? 'var(--color-loss)' : 'var(--color-gain)',
              }}
            />
            {paused ? 'HALTED' : 'ARMED'}
          </span>
          {isLiveMode && <span className="ws-pill ws-pill--loss">LIVE</span>}
        </div>
      </div>

      <div className="ws-kpi-cell" style={{ padding: '10px 16px', gap: '3px' }}>
        <div className="ws-kpi-label">Exposure Slots</div>
        <div className="ws-kpi-val" style={{ fontSize: '14px' }}>
          {openCount} Open + {pendingCount} Pending{' '}
          <span style={{ color: 'var(--color-ink-muted)', fontWeight: 500 }}>/ {maxPositions} Max</span>
        </div>
      </div>

      <div className="ws-kpi-cell" style={{ padding: '10px 16px', gap: '3px' }}>
        <div className="ws-kpi-label">Daily Drawdown</div>
        <div
          className="ws-kpi-val"
          style={{
            fontSize: '14px',
            color: ddPct >= maxDdPct * 0.8 ? 'var(--color-loss)' : 'var(--color-ink)',
          }}
        >
          {ddPct.toFixed(2)}%{' '}
          <span style={{ color: 'var(--color-ink-muted)', fontWeight: 500 }}>/ {maxDdPct.toFixed(1)}%</span>
        </div>
      </div>

      <div className="ws-kpi-cell" style={{ padding: '10px 16px', gap: '3px' }}>
        <div className="ws-kpi-label">Open Risk Heat</div>
        <div className="ws-kpi-val" style={{ fontSize: '14px' }}>
          {openRiskPct.toFixed(2)}%
        </div>
      </div>
    </div>
  );
};
