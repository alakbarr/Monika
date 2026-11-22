// ==============================================================================
// File: src/components/panels/RiskPanel.tsx
// Description: Comprehensive Quantitative Risk Cockpit with Analog VU Meters & Circuit Breakers
// ==============================================================================

import React, { useState, useEffect } from 'react';
import { Card } from '../ui/Card';
import { Badge } from '../ui/Badge';
import { VuMeter } from '../ui/VuMeter';
import { TypewriterButton } from '../ui/TypewriterButton';
import { ConfirmModal } from '../ui/ConfirmModal';
import { useDashboardStore } from '../../store/dashboardStore';
import { fmt } from '../../lib/formatters';
import { sounds } from '../../lib/soundEffects';
import { api } from '../../lib/api';
import type { RiskScorecardResponse, CorrelationMatrixResponse } from '../../types/openapi';
import { Power, CheckCircle, XCircle } from 'lucide-react';

export const RiskPanel: React.FC = () => {
  const { overview, riskState, positions, fetchAll } = useDashboardStore();
  const [toggling, setToggling] = useState(false);
  const [toggleMsg, setToggleMsg] = useState<{ type: 'ok' | 'err'; text: string } | null>(null);
  const [showKillConfirm, setShowKillConfirm] = useState(false);
  const [showResumeConfirm, setShowResumeConfirm] = useState(false);

  // Scorecard & Correlation state
  const [scorecard, setScorecard] = useState<RiskScorecardResponse | null>(null);
  const [scorecardSymbol, setScorecardSymbol] = useState<string>('EURUSD');
  const [correlation, setCorrelation] = useState<CorrelationMatrixResponse | null>(null);
  const [scorecardLoading, setScorecardLoading] = useState<boolean>(false);

  useEffect(() => {
    let mounted = true;
    const fetchRiskDeep = async () => {
      try {
        setScorecardLoading(true);
        const [sc, corr] = await Promise.all([
          api.riskScorecard(scorecardSymbol).catch(() => null),
          api.riskCorrelationMatrix().catch(() => null),
        ]);
        if (mounted) {
          if (sc) setScorecard(sc);
          if (corr) setCorrelation(corr);
        }
      } finally {
        if (mounted) setScorecardLoading(false);
      }
    };
    fetchRiskDeep();
    const interval = setInterval(fetchRiskDeep, 30_000);
    return () => {
      mounted = false;
      clearInterval(interval);
    };
  }, [scorecardSymbol]);

  // Derived risk metrics from live backend risk state with fail-closed integrity
  const isTelemetryOffline = !riskState || !overview;
  const openPositions = positions.filter((p) => p.status === 'open');
  const maxRiskPerTrade = riskState?.max_risk_pct ?? 1.0;
  const totalOpenRiskPct = riskState?.total_open_risk_pct ?? (openPositions.length * maxRiskPerTrade);
  const dailyDrawdownPct = Math.abs(riskState?.daily_pnl_pct ?? overview?.daily_pnl_pct ?? 0.0);
  const marginUsagePct = riskState?.margin_usage_pct ?? null;
  const consecutiveLosses = riskState?.consecutive_losses ?? 0;
  const maxConsecutiveLosses = riskState?.max_consecutive_losses ?? 3;
  const maxDailyDrawdown = riskState?.max_daily_drawdown_pct ?? 3.0;
  const maxPositions = riskState?.max_positions ?? 5;
  const avgSpread = riskState?.avg_spread_pips ?? null;
  const avgRR = riskState?.avg_rr_ratio ?? null;

  const isPaused = overview?.trading_paused ?? riskState?.trading_paused ?? false;

  const executeResumeTrading = async () => {
    setShowResumeConfirm(false);
    setToggling(true);
    setToggleMsg(null);
    try {
      await api.ensureLocalSession();
      await api.resumeTrading();
      setToggleMsg({ type: 'ok', text: 'System successfully restored. Trade execution resumed.' });
      await fetchAll();
    } catch (err: unknown) {
      setToggleMsg({ type: 'err', text: `Failed to resume system: ${err instanceof Error ? err.message : String(err)}` });
    } finally {
      setToggling(false);
    }
  };

  const executeEmergencyKill = async () => {
    setShowKillConfirm(false);
    setToggling(true);
    setToggleMsg(null);
    try {
      await api.ensureLocalSession();
      await api.emergencyKill();
      setToggleMsg({
        type: 'ok',
        text: 'CRITICAL: Emergency kill switch activated! Daemon position liquidation dispatched and incoming orders blocked.',
      });
      await fetchAll();
    } catch (err: unknown) {
      setToggleMsg({ type: 'err', text: `EMERGENCY KILL FAILED: ${err instanceof Error ? err.message : String(err)}` });
    } finally {
      setToggling(false);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '20px', fontFamily: 'var(--font-precision)' }}>
      {/* Top Swiss Liquid Glass Masthead & Circuit Breaker Console */}
      <div
        className="liquid-glass-panel swiss-crosshair"
        style={{
          padding: '18px 22px',
          background: isPaused ? 'var(--color-loss-dim)' : 'var(--color-glass-surface)',
          border: `1px solid ${isPaused ? 'var(--color-ledger-red)' : 'var(--color-glass-border)'}`,
          borderRadius: 'var(--radius-card)',
          boxShadow: 'var(--shadow-glass-panel)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: '16px',
        }}
      >
        <div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '10px', marginBottom: '4px' }}>
            <span className="editorial-kicker">I. MECHANICAL FORTRESS &amp; CIRCUIT BREAKERS</span>
            <Badge variant={isPaused ? 'error' : isTelemetryOffline ? 'warn' : 'profit'}>
              {isPaused ? 'CIRCUIT TRIPPED · HALTED' : isTelemetryOffline ? 'TELEMETRY OFFLINE · RISK UNVERIFIED' : 'GUARDIAN ARMED · NOMINAL'}
            </Badge>
          </div>
          <h2
            style={{
              margin: 0,
              fontFamily: 'var(--font-display)',
              fontSize: '24px',
              fontWeight: 400,
              color: 'var(--color-ink)',
            }}
          >
            Autonomous Risk Gate &amp; Exposure Surveillance
          </h2>
          <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)', marginTop: 4 }}>
            {isPaused
              ? overview?.pause_reason || 'Order execution halted by emergency risk mitigation protocol.'
              : 'All deterministic risk gates (VaR, Consecutive Drawdown, Slippage, Margin) enforcing fail-closed protection.'}
          </div>
        </div>

        {/* Synchronized Circuit Breaker Action Buttons (EMERGENCY HALT permanently mounted) */}
        <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexWrap: 'wrap' }}>
          {isPaused && (
            <TypewriterButton
              variant="primary"
              onClick={() => {
                sounds.playClick('toggle');
                setShowResumeConfirm(true);
              }}
              disabled={toggling}
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: '8px',
                padding: '8px 18px',
                fontSize: '12px',
              }}
            >
              <Power size={15} />
              RESUME TRADING
            </TypewriterButton>
          )}
          <TypewriterButton
            id="risk-emergency-halt-btn"
            variant="danger"
            onClick={() => {
              sounds.playClick('toggle');
              setShowKillConfirm(true);
            }}
            disabled={toggling}
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: '8px',
              padding: '8px 18px',
              fontSize: '12px',
            }}
          >
            <Power size={15} />
            EMERGENCY HALT
          </TypewriterButton>
        </div>
      </div>

      {/* Fail-Closed Telemetry Offline Alert Banner */}
      {isTelemetryOffline && (
        <div
          role="alert"
          style={{
            padding: '12px 16px',
            background: 'rgba(239, 68, 68, 0.12)',
            border: '1px solid var(--color-ledger-red)',
            borderRadius: 'var(--radius-card)',
            color: 'var(--color-ledger-red)',
            fontWeight: 700,
            fontSize: '12px',
            letterSpacing: '0.04em',
            display: 'flex',
            alignItems: 'center',
            gap: '8px',
          }}
        >
          <span>■ TELEMETRY OFFLINE — RISK UNVERIFIED</span>
        </div>
      )}

      {toggleMsg && (
        <div
          role={toggleMsg.type === 'err' ? 'alert' : 'status'}
          style={{
            padding: '10px 14px',
            background: toggleMsg.type === 'err' ? 'var(--color-loss-bg)' : 'var(--color-paper)',
            border: `1px solid ${toggleMsg.type === 'err' ? 'var(--color-ledger-red)' : 'var(--color-win-yellow)'}`,
            borderRadius: 'var(--radius-sm)',
            fontSize: 'var(--text-xs)',
            fontWeight: toggleMsg.type === 'err' ? 700 : 400,
            color: toggleMsg.type === 'err' ? 'var(--color-ledger-red)' : 'var(--color-ink)',
          }}
        >
          {toggleMsg.type === 'err' ? '■ ' : 'ℹ '}
          {toggleMsg.text}
        </div>
      )}

      {/* Cluster Meter VU Analog */}
      <Card
        title="ANALOG BAROMETERS & PORTFOLIO EXPOSURE METRICS"
        variant="coral"
      >
        {isTelemetryOffline ? (
          <div
            style={{
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))',
              gap: '16px',
              padding: '10px 0',
              width: '100%',
            }}
          >
            {[
              { label: 'PORTFOLIO HEAT', val: '—', sub: 'UNVERIFIED' },
              { label: 'DAILY DRAWDOWN', val: '—', sub: 'UNVERIFIED' },
              { label: 'MARGIN LEVEL', val: '—', sub: 'UNVERIFIED' },
              { label: 'KELLY FRACTION', val: '—', sub: 'UNVERIFIED' },
            ].map((m) => (
              <div
                key={m.label}
                style={{
                  display: 'flex',
                  flexDirection: 'column',
                  gap: '8px',
                  padding: '14px 16px',
                  border: '1px solid var(--color-rule)',
                  background: 'var(--color-canvas)',
                  fontFamily: 'var(--font-mono)',
                }}
              >
                <span
                  style={{
                    fontSize: 'var(--text-xs)',
                    fontWeight: 600,
                    color: 'var(--color-ink-muted)',
                    textTransform: 'uppercase',
                    letterSpacing: '0.08em',
                  }}
                >
                  {m.label}
                </span>
                <div style={{ display: 'flex', alignItems: 'baseline', gap: '8px' }}>
                  <span
                    className="tabular-nums"
                    style={{
                      fontSize: 'var(--text-title-md)',
                      fontWeight: 700,
                      color: 'var(--color-warn)',
                    }}
                  >
                    {m.val}
                  </span>
                  <Badge variant="warn" size="sm">{m.sub}</Badge>
                </div>
              </div>
            ))}
          </div>
        ) : (
          <div
            style={{
              display: 'flex',
              justifyContent: 'space-around',
              alignItems: 'center',
              flexWrap: 'wrap',
              gap: '20px',
              padding: '10px 0',
            }}
          >
            <VuMeter
              label="PORTFOLIO HEAT"
              value={totalOpenRiskPct}
              min={0}
              max={10}
              unit="%"
              warnThreshold={5.0}
              critThreshold={7.5}
              width={180}
            />

            <VuMeter
              label="DAILY DRAWDOWN"
              value={dailyDrawdownPct}
              min={0}
              max={5}
              unit="%"
              warnThreshold={2.0}
              critThreshold={3.0}
              width={180}
            />

            <VuMeter
              label="MARGIN USAGE"
              value={marginUsagePct}
              min={0}
              max={100}
              unit="%"
              warnThreshold={60}
              critThreshold={80}
              width={180}
            />

            <VuMeter
              label="VOLATILITY (VIX)"
              value={overview?.vix}
              min={10}
              max={40}
              unit=" pts"
              warnThreshold={20}
              critThreshold={30}
              width={180}
            />
          </div>
        )}
      </Card>

      {/* Grid: Quantitative Limits & Risk State */}
      <div style={{ display: 'grid', gridTemplateColumns: 'minmax(320px, 1fr) 1.4fr', gap: '20px' }}>
        {/* Left: Quantitative Policy Rules Table */}
        <Card
          title="RISK TOLERANCE PROTOCOLS (SOP)"
          variant="salmon"
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: '10px', fontSize: 'var(--text-body-sm)' }}>
            {[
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
                status: isTelemetryOffline ? 'UNVERIFIED' : dailyDrawdownPct > (maxDailyDrawdown * 0.8) ? 'WARN' : 'OK',
              },
              {
                rule: 'Max Concurrent Positions',
                limit: `${maxPositions} Positions`,
                current: isTelemetryOffline ? '—' : `${openPositions.length} Positions`,
                status: isTelemetryOffline ? 'UNVERIFIED' : openPositions.length >= maxPositions ? 'MAX' : 'OK',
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
            ].map((item, idx) => (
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
                  <div style={{ fontWeight: 700, color: 'var(--color-ink)', fontSize: '12px' }}>
                    {item.rule}
                  </div>
                  <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)' }}>
                    SOP Threshold: {item.limit}
                  </div>
                </div>
                <div style={{ textAlign: 'right' }}>
                  <div className="tabular-nums" style={{ fontWeight: 800, fontSize: '12px', color: 'var(--color-ink)' }}>
                    {item.current}
                  </div>
                  <Badge variant={item.status === 'OK' ? 'profit' : item.status === 'WARN' || item.status === 'UNVERIFIED' ? 'warn' : 'error'} size="sm">
                    {item.status}
                  </Badge>
                </div>
              </div>
            ))}
          </div>
        </Card>

        {/* Right: Risk State & Position Guardian Overview */}
        <Card
          title="GUARDIAN SURVEILLANCE & LEDGER AUDIT"
          variant="yellow"
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
            {riskState ? (
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(110px, 1fr))', gap: '10px' }}>
                <div style={{ padding: '10px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', borderRadius: '2px' }}>
                  <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)', textTransform: 'uppercase' }}>Current P&L</div>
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
                    <div className="tabular-nums" style={{ fontSize: '16px', fontWeight: 800, color: 'var(--color-ink)' }}>
                      {fmt.usd(riskState.margin_free)}
                    </div>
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
                  <div className="tabular-nums" style={{ fontSize: '13px', fontWeight: 700, color: 'var(--color-ink)', marginTop: '2px' }}>
                    {riskState.date}
                  </div>
                </div>
              </div>
            ) : (
              <div style={{ color: 'var(--color-ink-soft)', textAlign: 'center', padding: '12px' }}>
                Loading risk ledger parameters...
              </div>
            )}

            <div style={{ marginTop: '6px' }}>
              <div style={{ fontSize: '11px', fontWeight: 'bold', textTransform: 'uppercase', marginBottom: '8px', color: 'var(--color-ink)' }}>
                ACTIVE GUARDIAN SURVEILLANCE LOG
              </div>
              <div
                style={{
                  border: '1px solid var(--color-rule)',
                  borderRadius: '2px',
                  background: 'var(--color-paper)',
                  padding: '10px 12px',
                  fontSize: '11px',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: '6px',
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', color: 'var(--color-ink)' }}>
                  <span>{isTelemetryOffline ? '—' : isPaused ? '×' : '✓'} Position Guardian (Trailing Stop & Breakeven)</span>
                  <span
                    className="tabular-nums"
                    style={{
                      color: isTelemetryOffline
                        ? 'var(--color-warn)'
                        : isPaused
                        ? 'var(--color-ledger-red)'
                        : 'var(--color-ledger-green)',
                    }}
                  >
                    {isTelemetryOffline ? 'UNVERIFIED' : isPaused ? 'HALTED / CIRCUIT BREAKER' : 'ACTIVE (2m interval)'}
                  </span>
                </div>
                <div style={{ display: 'flex', justifyContent: 'space-between', color: 'var(--color-ink)' }}>
                  <span>{isTelemetryOffline ? '—' : isPaused ? '×' : '✓'} Exposure Gatekeeper</span>
                  <span
                    className="tabular-nums"
                    style={{
                      color: isTelemetryOffline
                        ? 'var(--color-warn)'
                        : isPaused
                        ? 'var(--color-ledger-red)'
                        : 'var(--color-ledger-green)',
                    }}
                  >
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
                  <span
                    className="tabular-nums"
                    style={{
                      color: isTelemetryOffline
                        ? 'var(--color-warn)'
                        : isPaused
                        ? 'var(--color-ledger-red)'
                        : 'var(--color-ledger-green)',
                    }}
                  >
                    {isTelemetryOffline ? 'UNVERIFIED' : isPaused ? 'CIRCUIT TRIPPED' : 'NOMINAL'}
                  </span>
                </div>
              </div>
            </div>
          </div>
        </Card>
      </div>

      {/* 22-Point Risk Gate Scorecard & Correlation Matrix Grid */}
      <div style={{ display: 'grid', gridTemplateColumns: '1.4fr 1fr', gap: '20px' }}>
        {/* Risk Gate Scorecard */}
        <Card
          title={`22-POINT DETERMINISTIC RISK GATE SCORECARD · ${scorecardSymbol}`}
          variant="salmon"
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '8px' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                <span style={{ fontSize: '11px', fontWeight: 'bold', color: 'var(--color-ink-muted)' }}>SYMBOL:</span>
                {['EURUSD', 'GBPUSD', 'USDJPY', 'XAUUSD', 'BTCUSD'].map((s) => (
                  <button
                    key={s}
                    type="button"
                    className="touch-target-expand"
                    onClick={() => setScorecardSymbol(s)}
                    style={{
                      padding: '2px 7px',
                      background: scorecardSymbol === s ? 'var(--color-ink)' : 'transparent',
                      color: scorecardSymbol === s ? 'var(--color-on-inverted)' : 'var(--color-ink)',
                      border: '1px solid var(--color-rule)',
                      borderRadius: 'var(--radius-xs)',
                      fontSize: '11px',
                      fontWeight: 700,
                      cursor: 'pointer',
                    }}
                  >
                    {s}
                  </button>
                ))}
              </div>
              {scorecard && (
                <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                  <span style={{ fontSize: '11px', color: 'var(--color-ink-soft)' }}>
                    Pass Rate:{' '}
                    <strong>
                      {scorecard.passed_count ?? 0}/{scorecard.total_checks ?? 0} (
                      {scorecard.pass_rate_pct != null ? `${scorecard.pass_rate_pct}%` : 'UNVERIFIED'})
                    </strong>
                  </span>
                  <Badge
                    variant={
                      scorecard.pass_rate_pct == null
                        ? 'error'
                        : scorecard.pass_rate_pct >= 90
                        ? 'profit'
                        : scorecard.pass_rate_pct >= 70
                        ? 'warn'
                        : 'error'
                    }
                    size="sm"
                  >
                    {scorecard.pass_rate_pct == null
                      ? 'BLOCKED (UNVERIFIED)'
                      : scorecard.pass_rate_pct >= 90
                      ? 'CLEAR'
                      : scorecard.pass_rate_pct >= 70
                      ? 'CAUTION'
                      : 'BLOCKED'}
                  </Badge>
                </div>
              )}
            </div>

            {scorecard && scorecard.checks ? (
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(240px, 1fr))', gap: '8px', maxHeight: '340px', overflowY: 'auto' }}>
                {Object.entries(scorecard.checks).map(([checkName, rawCheckVal]) => {
                  const checkVal = (rawCheckVal ?? {}) as { passed?: boolean; reason?: string };
                  return (
                  <div
                    key={checkName}
                    style={{
                      padding: '6px 8px',
                      background: 'var(--color-paper)',
                      border: `1px solid ${checkVal.passed ? 'var(--color-rule)' : 'var(--color-loss)'}`,
                      borderRadius: '2px',
                      fontSize: '11px',
                    }}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '2px' }}>
                      <span style={{ fontWeight: 700, color: 'var(--color-ink)' }}>{checkName}</span>
                      {checkVal.passed ? (
                        <span style={{ color: 'var(--color-ledger-green)', display: 'flex', alignItems: 'center', gap: '2px' }}>
                          <CheckCircle size={12} /> PASS
                        </span>
                      ) : (
                        <span style={{ color: 'var(--color-ledger-red)', display: 'flex', alignItems: 'center', gap: '2px' }}>
                          <XCircle size={12} /> FAIL
                        </span>
                      )}
                    </div>
                    <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }} title={checkVal.reason || ''}>
                      {checkVal.reason || ''}
                    </div>
                  </div>
                  );
                })}
              </div>
            ) : (
              <div style={{ color: 'var(--color-ink-soft)', textAlign: 'center', padding: '16px', fontSize: '12px' }}>
                {scorecardLoading ? 'Evaluating 22-point deterministic rules...' : 'Scorecard unavailable'}
              </div>
            )}
          </div>
        </Card>

        {/* Dynamic Correlation Matrix */}
        <Card
          title="PORTFOLIO CORRELATION & COVARIANCE HEATMAP"
          variant="yellow"
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
            {correlation && Array.isArray(correlation.symbols) ? (
              <>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: '11px' }}>
                  <span>Portfolio Heat: <strong className="tabular-nums">{correlation.portfolio_heat != null ? correlation.portfolio_heat.toFixed(2) : '—'}</strong></span>
                  <Badge variant={correlation.status === 'normal' ? 'profit' : 'warn'} size="sm">
                    {(correlation.status || 'unverified').toUpperCase()}
                  </Badge>
                </div>

                {/* Matrix Heatmap Table */}
                <div style={{ overflowX: 'auto' }}>
                  <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '11px', textAlign: 'center' }}>
                    <thead>
                      <tr>
                        <th style={{ textAlign: 'left', padding: '4px' }}>SYM</th>
                        {correlation.symbols.map((s) => (
                          <th key={s} style={{ padding: '4px' }}>{s}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {(correlation.symbols ?? []).map((rSym) => (
                        <tr key={rSym} style={{ borderBottom: '1px solid var(--color-rule)' }}>
                          <td style={{ textAlign: 'left', padding: '4px', fontWeight: 'bold' }}>{rSym}</td>
                          {(correlation.symbols ?? []).map((cSym) => {
                            const val = correlation.matrix?.[rSym]?.[cSym] ?? 0;
                            const isSelf = rSym === cSym;
                            const isHigh = Math.abs(val) >= 0.65;
                            const isMed = Math.abs(val) >= 0.40;
                            const bg = isSelf
                              ? 'transparent'
                              : isHigh
                              ? 'rgba(239, 68, 68, 0.2)'
                              : isMed
                              ? 'rgba(234, 179, 8, 0.15)'
                              : 'transparent';
                            const color = isSelf
                              ? 'var(--color-ink-muted)'
                              : isHigh
                              ? 'var(--color-ledger-red)'
                              : isMed
                              ? 'var(--color-brass)'
                              : 'var(--color-ink)';
                            return (
                              <td key={cSym} style={{ padding: '4px', background: bg, color, fontWeight: isHigh ? 'bold' : 'normal' }}>
                                {isSelf ? '1.0' : Number(val).toFixed(2)}
                              </td>
                            );
                          })}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                {/* Correlated pairs warning list */}
                {Array.isArray(correlation.correlated_pairs) && correlation.correlated_pairs.length > 0 && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: '4px', fontSize: '11px' }}>
                    <span style={{ fontWeight: 'bold', color: 'var(--color-brass)' }}>CORRELATED RISK PAIRS</span>
                    {correlation.correlated_pairs.slice(0, 3).map((rawCp, idx) => {
                      const cp = rawCp as { pair?: string; correlation?: number };
                      return (
                      <div key={idx} style={{ display: 'flex', justifyContent: 'space-between', padding: '2px 4px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', borderRadius: '2px' }}>
                        <span>{cp.pair ?? '—'}</span>
                        <span className="tabular-nums" style={{ color: 'var(--color-ledger-red)', fontWeight: 'bold' }}>r = {Number(cp.correlation ?? 0).toFixed(2)}</span>
                      </div>
                      );
                    })}
                  </div>
                )}
              </>
            ) : (
              <div style={{ color: 'var(--color-ink-soft)', textAlign: 'center', padding: '16px', fontSize: '12px' }}>
                {scorecardLoading ? 'Loading correlation matrix...' : 'Correlation matrix unavailable (UNVERIFIED)'}
              </div>
            )}
          </div>
        </Card>
      </div>

      {/* Emergency Kill Confirmation Dialog */}
      <ConfirmModal
        isOpen={showKillConfirm}
        title="EMERGENCY SYSTEM HALT"
        actionSummary="ACTIVATE EMERGENCY KILL SWITCH & LIQUIDATE POSITIONS"
        details={
          <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', fontSize: 'var(--text-body-sm)' }}>
            <p style={{ margin: 0, fontWeight: 'bold', color: 'var(--color-ledger-red)' }}>
              WARNING: This is a fail-safe capital preservation command.
            </p>
            <ul style={{ margin: 0, paddingLeft: '20px' }}>
              <li>Emergency market order close will be dispatched to MT5 for all open positions.</li>
              <li>Pending orders, conditional triggers, and analysis cycles will be aborted.</li>
              <li>System state will transition to PAUSED until manually reset.</li>
            </ul>
          </div>
        }
        confirmLabel="YES, ENGAGE KILL SWITCH"
        cancelLabel="ABORT / CANCEL"
        danger={true}
        onConfirm={executeEmergencyKill}
        onCancel={() => setShowKillConfirm(false)}
      />

      {/* Resume Trading Confirmation Dialog */}
      <ConfirmModal
        isOpen={showResumeConfirm}
        title="RESUME TRADING EXECUTION"
        actionSummary="RESTORE AUTOMATED TRADING & RE-ARM RISK GATES"
        details={
          <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', fontSize: 'var(--text-body-sm)' }}>
            <p style={{ margin: 0, fontWeight: 'bold', color: 'var(--color-gain)' }}>
              Are you sure you want to resume trade execution?
            </p>
            <ul style={{ margin: 0, paddingLeft: '20px' }}>
              <li>Autonomous risk gate monitors will be re-armed to active surveillance.</li>
              <li>Strategy analysis cycles will resume order dispatch to MT5 broker.</li>
            </ul>
          </div>
        }
        confirmLabel="YES, RESUME EXECUTION"
        cancelLabel="ABORT / STAY HALTED"
        danger={false}
        onConfirm={executeResumeTrading}
        onCancel={() => setShowResumeConfirm(false)}
      />
    </div>
  );
};
