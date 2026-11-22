import React from 'react';
import { SegmentedProgressBar } from '../../ui/SegmentedProgressBar';
import { fmt, vixSentiment } from '../../../lib/formatters';
import type { OverviewResponse, RiskStateResponse } from '../../../types/openapi';

interface CockpitTelemetryRibbonProps {
  loading: boolean;
  hasVerifiedSnapshot: boolean;
  dailyPnl: number;
  overview: OverviewResponse | null;
  riskState: RiskStateResponse | null;
  totalTrades: number;
  winRate: number;
  winRateDisplay: string;
  triggeringCycle: boolean;
  onTriggerCycle: () => void;
}

export const CockpitTelemetryRibbon: React.FC<CockpitTelemetryRibbonProps> = ({
  loading,
  hasVerifiedSnapshot,
  dailyPnl,
  overview,
  riskState,
  totalTrades,
  winRate,
  winRateDisplay,
  triggeringCycle,
  onTriggerCycle,
}) => {
  const vix = overview?.vix ?? null;
  const vixS = vix != null ? vixSentiment(vix) : { label: 'N/A', color: 'var(--color-ink-soft)' };
  const ddPct = Math.abs(overview?.drawdown_pct ?? 0);
  const maxDdCap = riskState?.max_daily_drawdown_pct ?? 3.0;

  return (
    <div className="cockpit-bar" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(175px, 1fr))' }}>
      <div className="cockpit-item swiss-crosshair" style={{ background: 'var(--bg-well)', border: '1px solid var(--border-subtle)', padding: '6px 12px' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <span className="editorial-kicker">NET DAILY P&amp;L</span>
          <span
            style={{
              fontFamily: 'var(--font-mono)',
              fontSize: '11px',
              fontWeight: 600,
              color: !hasVerifiedSnapshot
                ? 'var(--text-muted)'
                : Math.abs(dailyPnl) < 0.005
                  ? 'var(--color-ink-soft)'
                  : dailyPnl > 0
                    ? 'var(--color-profit)'
                    : 'var(--color-loss)',
            }}
          >
            {!hasVerifiedSnapshot ? 'UNVERIFIED' : Math.abs(dailyPnl) < 0.005 ? 'FLAT' : dailyPnl > 0 ? 'PROFIT' : 'LOSS'}
          </span>
        </div>
        <div
          className="tabular-nums"
          style={{
            fontFamily: 'var(--font-mono)',
            fontSize: '28px',
            fontWeight: 800,
            fontVariantNumeric: 'tabular-nums',
            color: !hasVerifiedSnapshot
              ? 'var(--text-muted)'
              : Math.abs(dailyPnl) < 0.005
                ? 'var(--color-ink)'
                : dailyPnl > 0
                  ? 'var(--color-profit)'
                  : 'var(--color-loss)',
          }}
        >
          {loading ? '…' : !hasVerifiedSnapshot ? '—' : fmt.usd(dailyPnl, true)}
        </div>
        <div className="tabular-nums" style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-soft)' }}>
          Session Return: {!hasVerifiedSnapshot ? '—' : overview?.daily_pnl_pct != null ? `${overview.daily_pnl_pct.toFixed(2)}%` : '—'}
        </div>
      </div>

      <div className="cockpit-item swiss-crosshair">
        <span className="editorial-kicker">MARGIN TELEMETRY</span>
        <div className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', fontSize: '18px', fontWeight: 600, color: riskState?.margin_free != null ? 'var(--color-ink)' : 'var(--text-muted)' }}>
          {riskState?.margin_free != null ? fmt.usd(riskState.margin_free, false) : hasVerifiedSnapshot ? '—' : 'UNVERIFIED'}
        </div>
        <div className="tabular-nums" style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-soft)' }}>
          Level: {riskState?.margin_level_pct != null ? `${riskState.margin_level_pct.toFixed(0)}%` : '—'} · Used:{' '}
          {riskState?.margin_usage_pct != null ? `${riskState.margin_usage_pct.toFixed(1)}%` : '—'}
        </div>
      </div>

      <div className="cockpit-item swiss-crosshair">
        <SegmentedProgressBar
          value={hasVerifiedSnapshot ? ddPct : 0}
          max={maxDdCap}
          label="DRAWDOWN VS CAP"
          valueDisplay={hasVerifiedSnapshot ? `${ddPct.toFixed(2)}% / ${maxDdCap.toFixed(1)}%` : '—'}
        />
        <div className="tabular-nums" style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-soft)' }}>
          Max DD: {hasVerifiedSnapshot ? fmt.usd(overview?.current_drawdown ?? 0) : '—'} (Hard Gate {maxDdCap.toFixed(1)}%)
        </div>
      </div>

      <div className="cockpit-item swiss-crosshair">
        <SegmentedProgressBar value={totalTrades > 0 ? winRate : 0} max={100} label="WIN RATE BENCHMARK" valueDisplay={winRateDisplay} />
        <div className="tabular-nums" style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-soft)' }}>
          SOP Gate: ≥55.0% ({totalTrades}/50 Paper Trades)
        </div>
      </div>

      <div className="cockpit-item swiss-crosshair">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <span className="editorial-kicker">VIX REGIME</span>
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: '4px', fontFamily: 'var(--font-mono)', fontSize: '11px', fontWeight: 600, color: vixS.color }}>
            <span style={{ width: 5, height: 5, background: vixS.color, display: 'inline-block' }} />
            {vixS.label.toUpperCase()}
          </span>
        </div>
        <div className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', fontSize: '18px', fontWeight: 600, color: 'var(--color-ink)' }}>
          {vix != null ? vix.toFixed(2) : '—'}
        </div>
        <div style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-soft)' }}>S&amp;P 500 Implied Volatility</div>
      </div>

      <div className="cockpit-item swiss-crosshair">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <span className="editorial-kicker">EXECUTION ENGINE</span>
          <button
            type="button"
            onClick={onTriggerCycle}
            disabled={triggeringCycle}
            style={{ padding: '2px 6px', fontFamily: 'var(--font-mono)', fontSize: '11px', fontWeight: 600, color: 'var(--color-ink)', background: 'transparent', border: '1px solid var(--color-border-strong)', borderRadius: '2px', cursor: triggeringCycle ? 'wait' : 'pointer' }}
            title="Trigger immediate autonomous analysis cycle"
          >
            {triggeringCycle ? 'RUNNING…' : '+ RUN CYCLE'}
          </button>
        </div>
        <div style={{ display: 'flex', alignItems: 'baseline', gap: '8px' }}>
          <span className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', fontSize: '18px', fontWeight: 600, color: 'var(--color-ink)' }}>
            {overview?.open_positions_count ?? 0}
          </span>
          <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-soft)' }}>OPEN POSITIONS</span>
        </div>
        <div style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', fontWeight: 600, color: !hasVerifiedSnapshot ? 'var(--text-muted)' : overview?.trading_paused ? 'var(--color-loss)' : 'var(--color-profit)' }}>
          {!hasVerifiedSnapshot ? '■ OFFLINE · UNVERIFIED' : overview?.trading_paused ? '■ HALTED' : '■ ACTIVE ENGINE'}
        </div>
      </div>
    </div>
  );
};
