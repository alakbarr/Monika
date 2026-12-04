import React, { useState, useEffect } from 'react';
import { Badge } from '../ui/Badge';
import { VuMeter } from '../ui/VuMeter';
import { ConfirmModal } from '../ui/ConfirmModal';
import { useDashboardStore } from '../../store/dashboardStore';
import { sounds } from '../../lib/soundEffects';
import { api } from '../../lib/api';
import type { RiskScorecardResponse, CorrelationMatrixResponse } from '../../types/openapi';
import { Power, ShieldAlert, ShieldCheck } from 'lucide-react';
import { RiskProtocolsAndGuardianRow } from './risk/RiskProtocolsAndGuardianRow';
import { RiskScorecardAndMatrixRow } from './risk/RiskScorecardAndMatrixRow';

export const RiskPanel: React.FC = () => {
  const { overview, riskState, positions, fetchAll } = useDashboardStore();
  const [toggling, setToggling] = useState(false);
  const [toggleMsg, setToggleMsg] = useState<{ type: 'ok' | 'err'; text: string } | null>(null);
  const [showKillConfirm, setShowKillConfirm] = useState(false);
  const [showResumeConfirm, setShowResumeConfirm] = useState(false);

  const [scorecard, setScorecard] = useState<RiskScorecardResponse | null>(null);
  const [scorecardSymbol, setScorecardSymbol] = useState<string>('');
  const [correlation, setCorrelation] = useState<CorrelationMatrixResponse | null>(null);
  const [scorecardLoading, setScorecardLoading] = useState<boolean>(false);

  useEffect(() => {
    let mounted = true;
    const fetchRiskDeep = async () => {
      try {
        setScorecardLoading(true);
        const [sc, corr] = await Promise.all([
          api.riskScorecard(scorecardSymbol || undefined).catch(() => null),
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

  const isTelemetryOffline = !riskState || !overview;
  const openPositions = positions.filter((p) => p.status === 'open');
  const openSymbols = Array.from(
    new Set(openPositions.map((p) => p.symbol).filter((s): s is string => Boolean(s)))
  );
  const maxRiskPerTrade = riskState?.max_risk_pct ?? 1.0;
  const totalOpenRiskPct = riskState?.total_open_risk_pct ?? openPositions.length * maxRiskPerTrade;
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
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px', fontFamily: 'var(--font-sans)' }}>
      {/* Hero Control Strip */}
      <section
        className="ws-surface"
        style={{
          borderColor: isPaused ? 'var(--color-loss)' : undefined,
          background: isPaused ? 'var(--color-loss-bg)' : undefined,
        }}
      >
        <div className="ws-section-head" style={{ padding: '14px 18px', borderBottom: 'none' }}>
          <div style={{ display: 'flex', flexDirection: 'column', gap: '4px', minWidth: 0, flex: '1 1 320px' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexWrap: 'wrap' }}>
              <span
                style={{
                  fontFamily: 'var(--font-mono)',
                  fontSize: '11px',
                  fontWeight: 600,
                  letterSpacing: '0.06em',
                  color: 'var(--color-ink-muted)',
                  textTransform: 'uppercase',
                }}
              >
                I. MECHANICAL FORTRESS &amp; CIRCUIT BREAKERS
              </span>
              <Badge variant={isPaused ? 'error' : isTelemetryOffline ? 'warn' : 'profit'}>
                {isPaused ? 'CIRCUIT TRIPPED · HALTED' : isTelemetryOffline ? 'TELEMETRY OFFLINE · RISK UNVERIFIED' : 'GUARDIAN ARMED · NOMINAL'}
              </Badge>
            </div>
            <h2
              style={{
                margin: 0,
                fontFamily: 'var(--font-display)',
                fontSize: '21px',
                fontWeight: 600,
                color: 'var(--color-ink)',
                letterSpacing: '-0.015em',
              }}
            >
              Autonomous Risk Gate &amp; Exposure Surveillance
            </h2>
            <div className="ws-section-sub">
              {isPaused
                ? overview?.pause_reason || 'Order execution halted by emergency risk mitigation protocol.'
                : 'All deterministic risk gates (VaR, Consecutive Drawdown, Slippage, Margin) enforcing fail-closed protection.'}
            </div>
          </div>

          <div className="ws-toolbar-group" style={{ flexShrink: 0 }}>
            {isPaused && (
              <button
                type="button"
                className="ws-btn-primary"
                onClick={() => {
                  sounds.playClick('toggle');
                  setShowResumeConfirm(true);
                }}
                disabled={toggling}
              >
                <Power size={14} />
                <span>RESUME TRADING</span>
              </button>
            )}
            <button
              id="risk-emergency-halt-btn"
              type="button"
              className="ws-btn-danger"
              onClick={() => {
                sounds.playClick('toggle');
                setShowKillConfirm(true);
              }}
              disabled={toggling}
            >
              <Power size={14} />
              <span>EMERGENCY HALT</span>
            </button>
          </div>
        </div>
      </section>

      {isTelemetryOffline && (
        <div
          role="alert"
          className="ws-surface"
          style={{
            padding: '11px 16px',
            background: 'var(--color-loss-bg)',
            borderColor: 'var(--color-loss-border)',
            color: 'var(--color-loss)',
            fontFamily: 'var(--font-mono)',
            fontWeight: 700,
            fontSize: '12px',
            letterSpacing: '0.04em',
            display: 'flex',
            alignItems: 'center',
            gap: '8px',
          }}
        >
          <ShieldAlert size={15} />
          <span>■ TELEMETRY OFFLINE — RISK UNVERIFIED</span>
        </div>
      )}

      {toggleMsg && (
        <div
          role={toggleMsg.type === 'err' ? 'alert' : 'status'}
          className="ws-surface"
          style={{
            padding: '10px 14px',
            background: toggleMsg.type === 'err' ? 'var(--color-loss-bg)' : 'var(--color-gain-bg)',
            borderColor: toggleMsg.type === 'err' ? 'var(--color-loss-border)' : 'var(--color-gain-border)',
            fontSize: '12px',
            fontFamily: 'var(--font-sans)',
            fontWeight: 600,
            color: toggleMsg.type === 'err' ? 'var(--color-loss)' : 'var(--color-gain)',
            display: 'flex',
            alignItems: 'center',
            gap: '8px',
          }}
        >
          {toggleMsg.type === 'err' ? <ShieldAlert size={14} /> : <ShieldCheck size={14} />}
          <span>{toggleMsg.text}</span>
        </div>
      )}

      {/* Analog Barometers & Portfolio Exposure Metrics */}
      <section className="ws-surface">
        <div className="ws-section-head">
          <span className="ws-section-title">ANALOG BAROMETERS &amp; PORTFOLIO EXPOSURE METRICS</span>
          <span className="ws-section-sub">Real-time fail-closed exposure ceilings</span>
        </div>
        <div className="ws-section-body">
          {isTelemetryOffline ? (
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: '12px' }}>
              {[
                { label: 'PORTFOLIO HEAT', val: '—', sub: 'UNVERIFIED' },
                { label: 'DAILY DRAWDOWN', val: '—', sub: 'UNVERIFIED' },
                { label: 'MARGIN LEVEL', val: '—', sub: 'UNVERIFIED' },
                { label: 'KELLY FRACTION', val: '—', sub: 'UNVERIFIED' },
              ].map((m) => (
                <div key={m.label} className="ws-mini-card" style={{ display: 'flex', flexDirection: 'column', gap: '8px', fontFamily: 'var(--font-mono)' }}>
                  <span style={{ fontSize: '11px', fontWeight: 600, color: 'var(--color-ink-muted)', textTransform: 'uppercase', letterSpacing: '0.06em' }}>{m.label}</span>
                  <div style={{ display: 'flex', alignItems: 'baseline', gap: '8px' }}>
                    <span className="tabular-nums" style={{ fontSize: '18px', fontWeight: 700, color: 'var(--color-warn)' }}>{m.val}</span>
                    <Badge variant="warn" size="sm">{m.sub}</Badge>
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: '12px' }}>
              <VuMeter label="PORTFOLIO HEAT" value={totalOpenRiskPct} min={0} max={10} unit="%" warnThreshold={5.0} critThreshold={7.5} width={180} />
              <VuMeter label="DAILY DRAWDOWN" value={dailyDrawdownPct} min={0} max={5} unit="%" warnThreshold={2.0} critThreshold={3.0} width={180} />
              <VuMeter label="MARGIN USAGE" value={marginUsagePct} min={0} max={100} unit="%" warnThreshold={60} critThreshold={80} width={180} />
              <VuMeter label="VOLATILITY (VIX)" value={overview?.vix} min={10} max={40} unit=" pts" warnThreshold={20} critThreshold={30} width={180} />
            </div>
          )}
        </div>
      </section>

      <RiskProtocolsAndGuardianRow
        isTelemetryOffline={isTelemetryOffline}
        isPaused={isPaused}
        maxRiskPerTrade={maxRiskPerTrade}
        maxDailyDrawdown={maxDailyDrawdown}
        dailyDrawdownPct={dailyDrawdownPct}
        maxPositions={maxPositions}
        openPositionsCount={openPositions.length}
        consecutiveLosses={consecutiveLosses}
        maxConsecutiveLosses={maxConsecutiveLosses}
        avgSpread={avgSpread}
        avgRR={avgRR}
        riskState={riskState}
      />

      <RiskScorecardAndMatrixRow
        scorecardSymbol={scorecardSymbol || scorecard?.symbol || ''}
        setScorecardSymbol={setScorecardSymbol}
        scorecard={scorecard}
        correlation={correlation}
        scorecardLoading={scorecardLoading}
        activeSymbols={openSymbols}
      />

      <ConfirmModal
        isOpen={showKillConfirm}
        title="EMERGENCY SYSTEM HALT"
        actionSummary="ACTIVATE EMERGENCY KILL SWITCH & LIQUIDATE POSITIONS"
        details={
          <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', fontSize: 'var(--text-body-sm)' }}>
            <p style={{ margin: 0, fontWeight: 'bold', color: 'var(--color-ledger-red)' }}>WARNING: This is a fail-safe capital preservation command.</p>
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

      <ConfirmModal
        isOpen={showResumeConfirm}
        title="RESUME TRADING EXECUTION"
        actionSummary="RESTORE AUTOMATED TRADING & RE-ARM RISK GATES"
        details={
          <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', fontSize: 'var(--text-body-sm)' }}>
            <p style={{ margin: 0, fontWeight: 'bold', color: 'var(--color-gain)' }}>Are you sure you want to resume trade execution?</p>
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
