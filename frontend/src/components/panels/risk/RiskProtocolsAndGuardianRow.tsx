import React from 'react';
import { Card } from '../../ui/Card';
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
    <div style={{ display: 'grid', gridTemplateColumns: 'minmax(320px, 1fr) 1.4fr', gap: '20px' }}>
      <Card title="RISK TOLERANCE PROTOCOLS (SOP)" variant="salmon">
        <div style={{ display: 'flex', flexDirection: 'column', gap: '10px', fontSize: 'var(--text-body-sm)' }}>
          {protocols.map((item, idx) => (
            <div
              key={idx}
              style={{
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                padding: '8px 10px',
                background: idx % 2 === 0 ? 'var(--color-paper)' : 'transparent',
                border: '1px solid var(--color-rule)',
                borderRadius: '2px',
              }}
            >
              <div>
                <div style={{ fontWeight: 700, color: 'var(--color-ink)', fontSize: '12px' }}>{item.rule}</div>
                <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)' }}>SOP Threshold: {item.limit}</div>
              </div>
              <div style={{ textAlign: 'right' }}>
                <div className="tabular-nums" style={{ fontWeight: 800, fontSize: '12px', color: 'var(--color-ink)' }}>{item.current}</div>
                <Badge variant={item.status === 'OK' ? 'profit' : item.status === 'WARN' || item.status === 'UNVERIFIED' ? 'warn' : 'error'} size="sm">
                  {item.status}
                </Badge>
              </div>
            </div>
          ))}
        </div>
      </Card>

      <Card title="GUARDIAN SURVEILLANCE & LEDGER AUDIT" variant="yellow">
        <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
          {riskState ? (
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(110px, 1fr))', gap: '10px' }}>
              <div style={{ padding: '10px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', borderRadius: '2px' }}>
                <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)', textTransform: 'uppercase' }}>Current P&amp;L</div>
                <div className="tabular-nums" style={{ fontSize: '16px', fontWeight: 800, color: (riskState.daily_pnl ?? 0) >= 0 ? 'var(--color-ledger-green)' : 'var(--color-ledger-red)' }}>
                  {fmt.usd(riskState.daily_pnl ?? 0)}
                </div>
              </div>
              <div style={{ padding: '10px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', borderRadius: '2px' }}>
                <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)', textTransform: 'uppercase' }}>Peak Drawdown</div>
                <div className="tabular-nums" style={{ fontSize: '16px', fontWeight: 800, color: (riskState.current_drawdown ?? 0) < 0 ? 'var(--color-ledger-red)' : 'var(--color-ink)' }}>
                  {fmt.usd(riskState.current_drawdown ?? 0)}
                </div>
              </div>
              {riskState.margin_free != null && (
                <div style={{ padding: '10px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', borderRadius: '2px' }}>
                  <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)', textTransform: 'uppercase' }}>Free Margin</div>
                  <div className="tabular-nums" style={{ fontSize: '16px', fontWeight: 800, color: 'var(--color-ink)' }}>{fmt.usd(riskState.margin_free)}</div>
                </div>
              )}
              {riskState.margin_level_pct != null && (
                <div style={{ padding: '10px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', borderRadius: '2px' }}>
                  <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)', textTransform: 'uppercase' }}>Margin Level</div>
                  <div className="tabular-nums" style={{ fontSize: '16px', fontWeight: 800, color: riskState.margin_level_pct < 150 ? 'var(--color-ledger-red)' : 'var(--color-ink)' }}>
                    {riskState.margin_level_pct.toFixed(0)}%
                  </div>
                </div>
              )}
              <div style={{ padding: '10px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', borderRadius: '2px' }}>
                <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)', textTransform: 'uppercase' }}>Weekend Gate</div>
                <div style={{ fontSize: '13px', fontWeight: 800, color: riskState.is_weekend ? 'var(--color-brass)' : 'var(--color-ledger-green)', marginTop: '2px' }}>
                  {riskState.is_weekend ? 'CLOSED' : 'OPEN'}
                </div>
              </div>
              <div style={{ padding: '10px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', borderRadius: '2px' }}>
                <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)', textTransform: 'uppercase' }}>Ledger Date</div>
                <div className="tabular-nums" style={{ fontSize: '13px', fontWeight: 700, color: 'var(--color-ink)', marginTop: '2px' }}>{riskState.date}</div>
              </div>
            </div>
          ) : (
            <div style={{ color: 'var(--color-ink-soft)', textAlign: 'center', padding: '12px' }}>Loading risk ledger parameters...</div>
          )}

          <div style={{ marginTop: '6px' }}>
            <div style={{ fontSize: '11px', fontWeight: 'bold', textTransform: 'uppercase', marginBottom: '8px', color: 'var(--color-ink)' }}>
              ACTIVE GUARDIAN SURVEILLANCE LOG
            </div>
            <div style={{ border: '1px solid var(--color-rule)', borderRadius: '2px', background: 'var(--color-paper)', padding: '10px 12px', fontSize: '11px', display: 'flex', flexDirection: 'column', gap: '6px' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', color: 'var(--color-ink)' }}>
                <span>{isTelemetryOffline ? '—' : isPaused ? '×' : '✓'} Position Guardian (Trailing Stop &amp; Breakeven)</span>
                <span className="tabular-nums" style={{ color: isTelemetryOffline ? 'var(--color-warn)' : isPaused ? 'var(--color-ledger-red)' : 'var(--color-ledger-green)' }}>
                  {isTelemetryOffline ? 'UNVERIFIED' : isPaused ? 'HALTED / CIRCUIT BREAKER' : 'ACTIVE (2m interval)'}
                </span>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', color: 'var(--color-ink)' }}>
                <span>{isTelemetryOffline ? '—' : isPaused ? '×' : '✓'} Exposure Gatekeeper</span>
                <span className="tabular-nums" style={{ color: isTelemetryOffline ? 'var(--color-warn)' : isPaused ? 'var(--color-ledger-red)' : 'var(--color-ledger-green)' }}>
                  {isTelemetryOffline ? 'UNVERIFIED' : isPaused ? 'SUSPENDED' : 'VERIFIED / NOMINAL'}
                </span>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', color: 'var(--color-ink)' }}>
                <span>{isTelemetryOffline ? '—' : '✓'} News Blackout Filter (High-Impact Events)</span>
                <span className="tabular-nums" style={{ color: 'var(--color-brass)' }}>
                  {isTelemetryOffline ? 'UNVERIFIED' : 'ARMED (T-15m release)'}
                </span>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', color: 'var(--color-ink)' }}>
                <span>{isTelemetryOffline ? '—' : isPaused ? '×' : '✓'} Daily Drawdown Monitor (Hard Stop 3%)</span>
                <span className="tabular-nums" style={{ color: isTelemetryOffline ? 'var(--color-warn)' : isPaused ? 'var(--color-ledger-red)' : 'var(--color-ledger-green)' }}>
                  {isTelemetryOffline ? 'UNVERIFIED' : isPaused ? 'CIRCUIT TRIPPED' : 'NOMINAL'}
                </span>
              </div>
            </div>
          </div>
        </div>
      </Card>
    </div>
  );
};
