import React, { useState, useEffect } from 'react';
import { Card } from '../ui/Card';
import { Badge } from '../ui/Badge';
import { VuMeter } from '../ui/VuMeter';
import { TypewriterButton } from '../ui/TypewriterButton';
import { ConfirmModal } from '../ui/ConfirmModal';
import { useDashboardStore } from '../../store/dashboardStore';
import { sounds } from '../../lib/soundEffects';
import { api } from '../../lib/api';
import type { RiskScorecardResponse, CorrelationMatrixResponse } from '../../types/openapi';
import { Power } from 'lucide-react';
import { RiskProtocolsAndGuardianRow } from './risk/RiskProtocolsAndGuardianRow';
import { RiskScorecardAndMatrixRow } from './risk/RiskScorecardAndMatrixRow';

export const RiskPanel: React.FC = () => {
  const { overview, riskState, positions, fetchAll } = useDashboardStore();
  const [toggling, setToggling] = useState(false);
  const [toggleMsg, setToggleMsg] = useState<{ type: 'ok' | 'err'; text: string } | null>(null);
  const [showKillConfirm, setShowKillConfirm] = useState(false);
  const [showResumeConfirm, setShowResumeConfirm] = useState(false);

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

  const isTelemetryOffline = !riskState || !overview;
  const openPositions = positions.filter((p) => p.status === 'open');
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
    <div style={{ display: 'flex', flexDirection: 'column', gap: '20px', fontFamily: 'var(--font-precision)' }}>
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
          <h2 style={{ margin: 0, fontFamily: 'var(--font-display)', fontSize: '24px', fontWeight: 400, color: 'var(--color-ink)' }}>
            Autonomous Risk Gate &amp; Exposure Surveillance
          </h2>
          <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)', marginTop: 4 }}>
            {isPaused
              ? overview?.pause_reason || 'Order execution halted by emergency risk mitigation protocol.'
              : 'All deterministic risk gates (VaR, Consecutive Drawdown, Slippage, Margin) enforcing fail-closed protection.'}
          </div>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexWrap: 'wrap' }}>
          {isPaused && (
            <TypewriterButton
              variant="primary"
              onClick={() => {
                sounds.playClick('toggle');
                setShowResumeConfirm(true);
              }}
              disabled={toggling}
              style={{ display: 'inline-flex', alignItems: 'center', gap: '8px', padding: '8px 18px', fontSize: '12px' }}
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
            style={{ display: 'inline-flex', alignItems: 'center', gap: '8px', padding: '8px 18px', fontSize: '12px' }}
          >
            <Power size={15} />
            EMERGENCY HALT
          </TypewriterButton>
        </div>
      </div>

      {isTelemetryOffline && (
        <div role="alert" style={{ padding: '12px 16px', background: 'rgba(239, 68, 68, 0.12)', border: '1px solid var(--color-ledger-red)', borderRadius: 'var(--radius-card)', color: 'var(--color-ledger-red)', fontWeight: 700, fontSize: '12px', letterSpacing: '0.04em', display: 'flex', alignItems: 'center', gap: '8px' }}>
          <span>■ TELEMETRY OFFLINE — RISK UNVERIFIED</span>
        </div>
      )}

      {toggleMsg && (
        <div role={toggleMsg.type === 'err' ? 'alert' : 'status'} style={{ padding: '10px 14px', background: toggleMsg.type === 'err' ? 'var(--color-loss-bg)' : 'var(--color-paper)', border: `1px solid ${toggleMsg.type === 'err' ? 'var(--color-ledger-red)' : 'var(--color-win-yellow)'}`, borderRadius: 'var(--radius-sm)', fontSize: 'var(--text-xs)', fontWeight: toggleMsg.type === 'err' ? 700 : 400, color: toggleMsg.type === 'err' ? 'var(--color-ledger-red)' : 'var(--color-ink)' }}>
          {toggleMsg.type === 'err' ? '■ ' : 'ℹ '}
          {toggleMsg.text}
        </div>
      )}

      <Card title="ANALOG BAROMETERS & PORTFOLIO EXPOSURE METRICS" variant="coral">
        {isTelemetryOffline ? (
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: '16px', padding: '10px 0', width: '100%' }}>
            {[
              { label: 'PORTFOLIO HEAT', val: '—', sub: 'UNVERIFIED' },
              { label: 'DAILY DRAWDOWN', val: '—', sub: 'UNVERIFIED' },
              { label: 'MARGIN LEVEL', val: '—', sub: 'UNVERIFIED' },
              { label: 'KELLY FRACTION', val: '—', sub: 'UNVERIFIED' },
            ].map((m) => (
              <div key={m.label} style={{ display: 'flex', flexDirection: 'column', gap: '8px', padding: '14px 16px', border: '1px solid var(--color-rule)', background: 'var(--color-canvas)', fontFamily: 'var(--font-mono)' }}>
                <span style={{ fontSize: 'var(--text-xs)', fontWeight: 600, color: 'var(--color-ink-muted)', textTransform: 'uppercase', letterSpacing: '0.08em' }}>{m.label}</span>
                <div style={{ display: 'flex', alignItems: 'baseline', gap: '8px' }}>
                  <span className="tabular-nums" style={{ fontSize: 'var(--text-title-md)', fontWeight: 700, color: 'var(--color-warn)' }}>{m.val}</span>
                  <Badge variant="warn" size="sm">{m.sub}</Badge>
                </div>
              </div>
            ))}
          </div>
        ) : (
          <div style={{ display: 'flex', justifyContent: 'space-around', alignItems: 'center', flexWrap: 'wrap', gap: '20px', padding: '10px 0' }}>
            <VuMeter label="PORTFOLIO HEAT" value={totalOpenRiskPct} min={0} max={10} unit="%" warnThreshold={5.0} critThreshold={7.5} width={180} />
            <VuMeter label="DAILY DRAWDOWN" value={dailyDrawdownPct} min={0} max={5} unit="%" warnThreshold={2.0} critThreshold={3.0} width={180} />
            <VuMeter label="MARGIN USAGE" value={marginUsagePct} min={0} max={100} unit="%" warnThreshold={60} critThreshold={80} width={180} />
            <VuMeter label="VOLATILITY (VIX)" value={overview?.vix} min={10} max={40} unit=" pts" warnThreshold={20} critThreshold={30} width={180} />
          </div>
        )}
      </Card>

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
        scorecardSymbol={scorecardSymbol}
        setScorecardSymbol={setScorecardSymbol}
        scorecard={scorecard}
        correlation={correlation}
        scorecardLoading={scorecardLoading}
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
