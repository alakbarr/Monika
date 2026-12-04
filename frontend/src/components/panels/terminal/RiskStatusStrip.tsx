import React from 'react';
import { Badge } from '../../ui/Badge';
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
  const modeLabel = isLiveMode ? 'LIVE' : 'PAPER';

  return (
    <div
      style={{
        display: 'grid',
        gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))',
        gap: '10px',
        padding: '10px 14px',
        background: 'var(--color-paper-raised)',
        border: '1px solid var(--color-rule)',
        borderRadius: '2px',
        fontFamily: 'var(--font-precision)',
        fontSize: '11px',
      }}
    >
      <div>
        <div style={{ color: 'var(--color-ink-muted)' }}>EXECUTION GATE</div>
        <div style={{ marginTop: '3px', display: 'flex', alignItems: 'center', gap: '6px' }}>
          <Badge variant={paused ? 'loss' : 'profit'}>{paused ? 'HALTED' : 'ARMED'}</Badge>
          <Badge variant={modeLabel === 'LIVE' ? 'loss' : 'warn'}>{modeLabel}</Badge>
        </div>
      </div>
      <div>
        <div style={{ color: 'var(--color-ink-muted)' }}>EXPOSURE SLOTS</div>
        <div style={{ marginTop: '3px', fontWeight: 700, color: 'var(--color-ink)' }}>
          {openCount} Open + {pendingCount} Pending / {maxPositions} Max
        </div>
      </div>
      <div>
        <div style={{ color: 'var(--color-ink-muted)' }}>DAILY DRAWDOWN</div>
        <div style={{ marginTop: '3px', fontWeight: 700, color: ddPct >= maxDdPct * 0.8 ? 'var(--color-loss)' : 'var(--color-ink)' }}>
          {ddPct.toFixed(2)}% / {maxDdPct.toFixed(1)}%
        </div>
      </div>
      <div>
        <div style={{ color: 'var(--color-ink-muted)' }}>OPEN RISK HEAT</div>
        <div style={{ marginTop: '3px', fontWeight: 700, color: 'var(--color-ink)' }}>
          {openRiskPct.toFixed(2)}%
        </div>
      </div>
    </div>
  );
};
