import React, { useState, useEffect } from 'react';
import { useDashboardStore, deriveExecutionMode } from '../../store/dashboardStore';
import { useCockpitEquity } from '../panels/cockpit/useCockpitEquity';
import { MonikaInfiniteIcon } from '../ui/MonikaInfiniteIcon';
import { sounds } from '../../lib/soundEffects';
import { api } from '../../lib/api';
import { Menu, Plus, OctagonAlert, Pause, Play } from 'lucide-react';
import { HeaderTelemetryStrip, HeaderActionModals } from './header/HeaderTelemetryAndModals';
import { NodeSwitcherBar } from '../nodes/NodeSwitcherBar';

interface HeaderProps {
  onOpenMobileNav?: () => void;
  onOpenManualOrder?: () => void;
  onOpenAddNode?: () => void;
  onOpenSyncVps?: () => void;
  onOpenSetup?: () => void;
}

const pad2 = (value: number): string => String(value).padStart(2, '0');

export const Header: React.FC<HeaderProps> = ({
  onOpenMobileNav,
  onOpenManualOrder,
  onOpenAddNode,
  onOpenSyncVps,
  onOpenSetup,
}) => {
  const { overview, health, wsConnected, riskState, paperStats, positions, timeZoneDisplay, fetchAll } =
    useDashboardStore();
  const [clockNow, setClockNow] = useState<Date>(() => new Date());
  const [killModalOpen, setKillModalOpen] = useState(false);
  const [pauseModalOpen, setPauseModalOpen] = useState(false);
  const [resumeModalOpen, setResumeModalOpen] = useState(false);
  const [actionBusy, setActionBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  const { hasVerifiedEquity, displayedEquity } = useCockpitEquity(
    overview,
    paperStats,
    riskState,
    positions,
    null,
  );

  useEffect(() => {
    const timer = setInterval(() => setClockNow(new Date()), 1000);
    return () => clearInterval(timer);
  }, []);

  const isLiveMode = deriveExecutionMode(overview, riskState) === 'LIVE';
  const isPaper = !isLiveMode;
  const totalPaperTrades = paperStats?.total_trades ?? 0;

  const isHaltedByOverview = Boolean(overview?.kill_switch || overview?.agent_status === 'halted');
  const isPaused = Boolean(isHaltedByOverview || overview?.trading_paused || riskState?.trading_paused);
  const pauseReason = overview?.pause_reason || riskState?.reason || '';
  const isKilled =
    isHaltedByOverview ||
    (isPaused &&
      (pauseReason.toLowerCase().includes('kill') ||
        pauseReason.toLowerCase().includes('halt') ||
        pauseReason.toLowerCase().includes('emergency') ||
        overview?.agent_status === 'error'));

  const openPositions = (positions ?? []).filter((p) => p.status === 'open');
  const openPositionsCount =
    positions != null ? openPositions.length : (overview?.open_positions_count ?? 0);
  const floatingPnlUsd = openPositions.reduce(
    (acc, p) => acc + (p.floating_pnl ?? p.pnl ?? 0),
    0,
  );
  const baseBalance =
    overview?.account_balance != null && overview.account_balance > 0
      ? overview.account_balance
      : riskState?.account_balance != null && riskState.account_balance > 0
        ? riskState.account_balance
        : displayedEquity > 0
          ? displayedEquity
          : 0;
  const floatingPnlPct =
    hasVerifiedEquity && baseBalance > 0 ? (floatingPnlUsd / baseBalance) * 100 : null;

  const confirmEmergencyKill = async () => {
    setKillModalOpen(false);
    setActionBusy(true);
    setActionError(null);
    try {
      await api.ensureLocalSession();
      await api.emergencyKill();
      sounds.playAlert();
      await fetchAll();
    } catch (err: unknown) {
      sounds.playAlert();
      const msg =
        err instanceof Error ? err.message : 'Backend unreachable or unauthorized. Check API key / terminal immediately!';
      setActionError(`EMERGENCY HALT FAILED: ${msg}`);
    } finally {
      setActionBusy(false);
    }
  };

  const confirmPauseTrading = async () => {
    setPauseModalOpen(false);
    setActionBusy(true);
    setActionError(null);
    try {
      await api.ensureLocalSession();
      await api.pauseTrading();
      sounds.playClick('toggle');
      await fetchAll();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Unable to pause trading.';
      setActionError(`PAUSE TRADING FAILED: ${msg}`);
    } finally {
      setActionBusy(false);
    }
  };

  const confirmResumeTrading = async () => {
    setResumeModalOpen(false);
    setActionBusy(true);
    setActionError(null);
    try {
      await api.ensureLocalSession();
      await api.resumeTrading();
      sounds.playClick('bell');
      await fetchAll();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Unable to resume trading.';
      setActionError(`RESUME TRADING FAILED: ${msg}`);
    } finally {
      setActionBusy(false);
    }
  };

  const isLocalTz = timeZoneDisplay === 'LOCAL';
  const clockTimeStr = isLocalTz
    ? `${pad2(clockNow.getHours())}:${pad2(clockNow.getMinutes())}:${pad2(clockNow.getSeconds())}`
    : clockNow.toISOString().slice(11, 19);
  const localTzName = isLocalTz
    ? Intl.DateTimeFormat().resolvedOptions().timeZone || 'Local'
    : 'UTC';
  const clockTooltip = isLocalTz
    ? `Timezone: Local (${localTzName})`
    : 'Timezone: UTC (Coordinated Universal Time)';

  return (
    <>
      <header
        className="liquid-glass-chrome"
        style={{
          minHeight: 'var(--header-height)',
          height: 'auto',
          background: 'var(--color-glass-chrome)',
          backdropFilter: 'var(--glass-blur-chrome)',
          WebkitBackdropFilter: 'var(--glass-blur-chrome)',
          borderBottom: '1px solid var(--color-glass-border)',
          boxShadow: 'var(--shadow-glass-chrome)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          padding: '8px 20px',
          position: 'sticky',
          top: 0,
          zIndex: 200,
          gap: '10px 16px',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: '12px', minWidth: 0 }}>
          {onOpenMobileNav && (
            <button
              id="mobile-nav-toggle"
              type="button"
              onClick={onOpenMobileNav}
              aria-label="Open navigation menu"
              style={{
                display: 'none',
                alignItems: 'center',
                justifyContent: 'center',
                width: '30px',
                height: '30px',
                background: 'transparent',
                border: '1px solid var(--color-rule)',
                borderRadius: 'var(--radius-sm)',
                color: 'var(--color-ink)',
                cursor: 'pointer',
              }}
            >
              <Menu size={15} />
            </button>
          )}

          <div style={{ display: 'flex', alignItems: 'center', gap: '9px' }}>
            <MonikaInfiniteIcon size={19} />
            <span
              style={{
                fontFamily: 'var(--font-editorial)',
                fontSize: '20px',
                color: 'var(--color-ink)',
                letterSpacing: '-0.02em',
                lineHeight: 1,
              }}
            >
              Monika
            </span>
          </div>

          <span aria-hidden="true" style={{ color: 'var(--color-ink-muted)', userSelect: 'none' }}>/</span>

          <div
            className={`monika-mode-pill monika-tooltip ${isPaper ? 'monika-mode-pill--paper' : 'monika-mode-pill--live'}`}
            data-tooltip={
              isPaper
                ? `Paper Trading Active — Graduation Gate: ${totalPaperTrades}/50 Trades`
                : 'LIVE MARKET EXECUTION ACTIVE'
            }
          >
            <span>{isPaper ? '◆ PAPER' : '■ LIVE'}</span>
            {isPaper && (
              <span
                className="tabular-nums"
                style={{
                  opacity: 0.85,
                  paddingLeft: '4px',
                  borderLeft: '1px solid var(--color-warn-border)',
                }}
              >
                {totalPaperTrades}/50
              </span>
            )}
          </div>

          {isPaused && !isKilled && (
            <span
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: '5px',
                padding: '3px 8px',
                fontSize: '11px',
                fontFamily: 'var(--font-mono)',
                fontWeight: 600,
                color: 'var(--color-warn)',
                background: 'var(--color-warn-bg)',
                border: '1px solid var(--color-warn-border)',
                borderRadius: 'var(--radius-xs)',
                letterSpacing: '0.06em',
              }}
            >
              ⏸ PAUSED
            </span>
          )}

          {isKilled && (
            <span
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: '5px',
                padding: '3px 8px',
                fontSize: '11px',
                fontFamily: 'var(--font-mono)',
                fontWeight: 600,
                color: 'var(--color-loss)',
                background: 'var(--color-loss-bg)',
                border: '1px solid var(--color-loss-border)',
                borderRadius: 'var(--radius-xs)',
                letterSpacing: '0.06em',
              }}
            >
              ■ HALTED
            </span>
          )}

          <NodeSwitcherBar
            onOpenAddNode={onOpenAddNode}
            onOpenSyncVps={onOpenSyncVps}
            onOpenSetup={onOpenSetup}
          />
        </div>

        <HeaderTelemetryStrip
          health={health}
          wsConnected={wsConnected}
          clockTimeStr={clockTimeStr}
          clockTooltip={clockTooltip}
          hasVerifiedEquity={hasVerifiedEquity}
          displayedEquity={displayedEquity}
          openPositionsCount={openPositionsCount}
          floatingPnlUsd={floatingPnlUsd}
          floatingPnlPct={floatingPnlPct}
        />

        <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexShrink: 0 }}>
          {onOpenManualOrder && (
            <button
              type="button"
              onClick={onOpenManualOrder}
              aria-label="New Order"
              data-tooltip="New Order"
              className="editorial-btn header-icon-btn monika-tooltip"
            >
              <Plus size={15} />
            </button>
          )}

          {!isPaused && (
            <button
              id="pause-trading-btn"
              type="button"
              disabled={actionBusy}
              onClick={() => setPauseModalOpen(true)}
              aria-label="Pause Trading"
              data-tooltip="Pause Trading"
              className="editorial-btn header-icon-btn monika-tooltip"
            >
              <Pause size={14} />
            </button>
          )}

          {isPaused && (
            <button
              type="button"
              disabled={actionBusy}
              onClick={() => setResumeModalOpen(true)}
              aria-label="Resume Trading"
              data-tooltip="Resume Trading"
              className="editorial-btn editorial-btn-primary header-icon-btn monika-tooltip"
            >
              <Play size={14} />
            </button>
          )}

          <button
            id="emergency-halt-btn"
            type="button"
            disabled={actionBusy}
            onClick={() => setKillModalOpen(true)}
            aria-label="Emergency Halt"
            data-tooltip="Emergency Halt — Liquidate & Stop"
            className="editorial-btn editorial-btn-danger header-icon-btn monika-tooltip monika-tooltip--right"
          >
            <OctagonAlert size={15} />
          </button>
        </div>
      </header>

      <HeaderActionModals
        actionError={actionError}
        onDismissError={() => setActionError(null)}
        killModalOpen={killModalOpen}
        pauseModalOpen={pauseModalOpen}
        resumeModalOpen={resumeModalOpen}
        openPositionsCount={openPositionsCount}
        onConfirmKill={confirmEmergencyKill}
        onCancelKill={() => setKillModalOpen(false)}
        onConfirmPause={confirmPauseTrading}
        onCancelPause={() => setPauseModalOpen(false)}
        onConfirmResume={confirmResumeTrading}
        onCancelResume={() => setResumeModalOpen(false)}
      />
    </>
  );
};
