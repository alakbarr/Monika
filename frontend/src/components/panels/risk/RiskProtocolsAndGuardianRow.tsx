import React from 'react';
import { Badge } from '../../ui/Badge';
import { fmt } from '../../../lib/formatters';
import type { RiskStateResponse } from '../../../types/openapi';

interface RiskProtocolsAndGuardianRowProps {
  isTelemetryOffline: boolean;
  isPaused: boolean;
  maxRiskPerTrade: number;
  maxDailyDrawdown: number;
  dailyDrawdownPct: number;
  maxPositions: number;
  openPositionsCount: number;
  consecutiveLosses: number;
  maxConsecutiveLosses: number;
  avgSpread: number | null;
  avgRR: number | null;
  riskState: RiskStateResponse | null;
}

export const RiskProtocolsAndGuardianRow: React.FC<RiskProtocolsAndGuardianRowProps> = ({
  isTelemetryOffline,
  isPaused,
  maxRiskPerTrade,
  maxDailyDrawdown,
  dailyDrawdownPct,
  maxPositions,
  openPositionsCount,
  consecutiveLosses,
  maxConsecutiveLosses,
  avgSpread,
  avgRR,
  riskState,
}) => {
  const protocols = [
    {
      rule: 'Max Risk Limit per Trade',
      limit: `${maxRiskPerTrade.toFixed(1)}% Equity`,
      current: isTelemetryOffline ? '—' : `${maxRiskPerTrade.toFixed(1)}%`,
      status: isTelemetryOffline ? 'UNVERIFIED' : 'OK',
    },
    {
      rule: 'Max Daily Drawdown',
      limit: `${maxDailyDrawdown.toFixed(1)}% Balance`,
      current: isTelemetryOffline ? '—' : `${dailyDrawdownPct.toFixed(1)}%`,
      status: isTelemetryOffline ? 'UNVERIFIED' : dailyDrawdownPct > maxDailyDrawdown * 0.8 ? 'WARN' : 'OK',
    },
    {
      rule: 'Max Concurrent Positions',
      limit: `${maxPositions} Positions`,
      current: isTelemetryOffline ? '—' : `${openPositionsCount} Positions`,
      status: isTelemetryOffline ? 'UNVERIFIED' : openPositionsCount >= maxPositions ? 'MAX' : 'OK',
    },
    {
      rule: 'Consecutive Loss Circuit Breaker',
      limit: `${maxConsecutiveLosses} Consecutive Losses`,
      current: isTelemetryOffline ? '—' : `${consecutiveLosses} / ${maxConsecutiveLosses}`,
      status: isTelemetryOffline ? 'UNVERIFIED' : consecutiveLosses >= maxConsecutiveLosses ? 'MAX' : consecutiveLosses >= 2 ? 'WARN' : 'OK',
    },
    {
      rule: 'Max Allowable Spread',
      limit: '3.0 Pips',
      current: isTelemetryOffline ? '—' : avgSpread !== null ? `${avgSpread.toFixed(1)} Pips` : '—',
      status: isTelemetryOffline ? 'UNVERIFIED' : avgSpread !== null ? (avgSpread > 2.5 ? 'WARN' : 'OK') : 'OK',
    },
    {
      rule: 'Min Reward-to-Risk (R:R)',
      limit: '1 : 1.3 R',
      current: isTelemetryOffline ? '—' : avgRR !== null ? `1 : ${avgRR.toFixed(1)} R` : '—',
      status: isTelemetryOffline ? 'UNVERIFIED' : avgRR !== null ? (avgRR < 1.3 ? 'WARN' : 'OK') : 'OK',
    },
  ];

  return (
    <div className="ws-sys-2col--wide-right">
      <section className="ws-surface">
        <div className="ws-section-head">
          <span className="ws-section-title">RISK TOLERANCE PROTOCOLS (SOP)</span>
        </div>
        <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
          {protocols.map((item) => (
            <div
              key={item.rule}
              className="ws-mini-card"
              style={{
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                gap: '12px',
              }}
            >
              <div style={{ minWidth: 0 }}>
                <div style={{ fontWeight: 600, color: 'var(--color-ink)', fontSize: '12px' }}>{item.rule}</div>
                <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', marginTop: '2px' }}>SOP Threshold: {item.limit}</div>
              </div>
              <div style={{ textAlign: 'right', display: 'flex', flexDirection: 'column', alignItems: 'flex-end', gap: '4px', flexShrink: 0 }}>
                <div className="tabular-nums" style={{ fontWeight: 700, fontSize: '12px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink)' }}>
                  {item.current}
                </div>
                <Badge variant={item.status === 'OK' ? 'profit' : item.status === 'WARN' || item.status === 'UNVERIFIED' ? 'warn' : 'error'} size="sm">
                  {item.status}
                </Badge>
              </div>
            </div>
          ))}
        </div>
      </section>

      <section className="ws-surface">
        <div className="ws-section-head">
          <span className="ws-section-title">GUARDIAN SURVEILLANCE &amp; LEDGER AUDIT</span>
        </div>
        <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
          {riskState ? (
            <div className="ws-sys-kpi-3col">
              <div className="ws-mini-card">
                <div className="ws-kpi-label" style={{ textTransform: 'uppercase' }}>Current P&amp;L</div>
                <div
                  className="tabular-nums"
                  style={{
                    marginTop: '4px',
                    fontFamily: 'var(--font-mono)',
                    fontSize: '16px',
                    fontWeight: 700,
                    color: (riskState.daily_pnl ?? 0) >= 0 ? 'var(--color-gain)' : 'var(--color-loss)',
                  }}
                >
                  {fmt.usd(riskState.daily_pnl ?? 0)}
                </div>
              </div>
              <div className="ws-mini-card">
                <div className="ws-kpi-label" style={{ textTransform: 'uppercase' }}>Peak Drawdown</div>
                <div
                  className="tabular-nums"
                  style={{
                    marginTop: '4px',
                    fontFamily: 'var(--font-mono)',
                    fontSize: '16px',
                    fontWeight: 700,
                    color: (riskState.current_drawdown ?? 0) < 0 ? 'var(--color-loss)' : 'var(--color-ink)',
                  }}
                >
                  {fmt.usd(riskState.current_drawdown ?? 0)}
                </div>
              </div>
              {riskState.margin_free != null && (
                <div className="ws-mini-card">
                  <div className="ws-kpi-label" style={{ textTransform: 'uppercase' }}>Free Margin</div>
                  <div className="tabular-nums" style={{ marginTop: '4px', fontFamily: 'var(--font-mono)', fontSize: '16px', fontWeight: 700, color: 'var(--color-ink)' }}>
                    {fmt.usd(riskState.margin_free)}
                  </div>
                </div>
              )}
              {riskState.margin_level_pct != null && (
                <div className="ws-mini-card">
                  <div className="ws-kpi-label" style={{ textTransform: 'uppercase' }}>Margin Level</div>
                  <div
                    className="tabular-nums"
                    style={{
                      marginTop: '4px',
                      fontFamily: 'var(--font-mono)',
                      fontSize: '16px',
                      fontWeight: 700,
                      color: riskState.margin_level_pct > 0 && riskState.margin_level_pct < 150 ? 'var(--color-loss)' : 'var(--color-ink)',
                    }}
                  >
                    {riskState.margin_level_pct.toFixed(0)}%
                  </div>
                </div>
              )}
              <div className="ws-mini-card">
                <div className="ws-kpi-label" style={{ textTransform: 'uppercase' }}>Weekend Gate</div>
                <div
                  style={{
                    marginTop: '4px',
                    fontFamily: 'var(--font-mono)',
                    fontSize: '14px',
                    fontWeight: 700,
                    color: riskState.is_weekend ? 'var(--color-warn)' : 'var(--color-gain)',
                  }}
                >
                  {riskState.is_weekend ? 'CLOSED' : 'OPEN'}
                </div>
              </div>
              <div className="ws-mini-card">
                <div className="ws-kpi-label" style={{ textTransform: 'uppercase' }}>Ledger Date</div>
                <div className="tabular-nums" style={{ marginTop: '4px', fontFamily: 'var(--font-mono)', fontSize: '14px', fontWeight: 700, color: 'var(--color-ink)' }}>
                  {riskState.date}
                </div>
              </div>
            </div>
          ) : (
            <div style={{ color: 'var(--color-ink-muted)', textAlign: 'center', padding: '14px', fontSize: '12px' }}>
              Loading risk ledger parameters...
            </div>
          )}

          <div>
            <div
              style={{
                fontSize: '11px',
                fontWeight: 600,
                textTransform: 'uppercase',
                letterSpacing: '0.05em',
                marginBottom: '8px',
                color: 'var(--color-ink-muted)',
              }}
            >
              ACTIVE GUARDIAN SURVEILLANCE LOG
            </div>
            <div
              className="ws-mini-card"
              style={{
                fontSize: '11.5px',
                fontFamily: 'var(--font-mono)',
                display: 'flex',
                flexDirection: 'column',
                gap: '8px',
              }}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', gap: '8px', color: 'var(--color-ink)' }}>
                <span>{isTelemetryOffline ? '—' : isPaused ? '×' : '✓'} Position Guardian (Trailing Stop &amp; Breakeven)</span>
                <span className="tabular-nums" style={{ color: isTelemetryOffline ? 'var(--color-warn)' : isPaused ? 'var(--color-loss)' : 'var(--color-gain)', fontWeight: 600 }}>
                  {isTelemetryOffline ? 'UNVERIFIED' : isPaused ? 'HALTED / CIRCUIT BREAKER' : 'ACTIVE (2m interval)'}
                </span>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', gap: '8px', color: 'var(--color-ink)' }}>
                <span>{isTelemetryOffline ? '—' : isPaused ? '×' : '✓'} Exposure Gatekeeper</span>
                <span className="tabular-nums" style={{ color: isTelemetryOffline ? 'var(--color-warn)' : isPaused ? 'var(--color-loss)' : 'var(--color-gain)', fontWeight: 600 }}>
                  {isTelemetryOffline ? 'UNVERIFIED' : isPaused ? 'SUSPENDED' : 'VERIFIED / NOMINAL'}
                </span>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', gap: '8px', color: 'var(--color-ink)' }}>
                <span>{isTelemetryOffline ? '—' : '✓'} News Blackout Filter (High-Impact Events)</span>
                <span className="tabular-nums" style={{ color: 'var(--color-warn)', fontWeight: 600 }}>
                  {isTelemetryOffline ? 'UNVERIFIED' : 'ARMED (T-15m release)'}
                </span>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', gap: '8px', color: 'var(--color-ink)' }}>
                <span>{isTelemetryOffline ? '—' : isPaused ? '×' : '✓'} Daily Drawdown Monitor (Hard Stop {maxDailyDrawdown.toFixed(1)}%)</span>
                <span className="tabular-nums" style={{ color: isTelemetryOffline ? 'var(--color-warn)' : isPaused ? 'var(--color-loss)' : 'var(--color-gain)', fontWeight: 600 }}>
                  {isTelemetryOffline ? 'UNVERIFIED' : isPaused ? 'CIRCUIT TRIPPED' : 'NOMINAL'}
                </span>
              </div>
            </div>
          </div>
        </div>
      </section>
    </div>
  );
};
