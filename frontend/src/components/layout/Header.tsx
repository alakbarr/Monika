import React, { useState, useEffect } from 'react';
import { useDashboardStore } from '../../store/dashboardStore';
import { ThemeToggle } from '../ui/ThemeToggle';
import { ConfirmModal } from '../ui/ConfirmModal';
import { AudioToggleIcon } from '../ui/Icons';
import { MonikaInfiniteIcon } from '../ui/MonikaInfiniteIcon';
import { sounds } from '../../lib/soundEffects';
import { api } from '../../lib/api';
import { Menu, KeyRound, Plus, OctagonAlert, Play } from 'lucide-react';

interface HeaderProps {
  onOpenMobileNav?: () => void;
  onOpenAuthModal?: () => void;
  onOpenManualOrder?: () => void;
}

export const Header: React.FC<HeaderProps> = ({
  onOpenMobileNav,
  onOpenAuthModal,
  onOpenManualOrder,
}) => {
  const { overview, health, wsConnected, riskState, paperStats, userRole, positions, fetchAll } =
    useDashboardStore();
  const [utcNow, setUtcNow] = useState<Date>(() => new Date());
  const [soundMuted, setSoundMuted] = useState<boolean>(() => sounds.getMuted());
  const [killModalOpen, setKillModalOpen] = useState(false);
  const [resumeModalOpen, setResumeModalOpen] = useState(false);
  const [actionBusy, setActionBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  useEffect(() => {
    const timer = setInterval(() => setUtcNow(new Date()), 1000);
    return () => clearInterval(timer);
  }, []);

  const handleToggleSound = () => {
    const nextMuted = sounds.toggleMute();
    setSoundMuted(nextMuted);
    if (!nextMuted) sounds.playClick('toggle');
  };

  // UX-041 / D-05: Strict derivation of live execution mode. Fails closed to PAPER.
  const isLiveMode = Boolean(
    (overview as any)?.paper_trading === false ||
    (overview as any)?.mode === 'live' ||
    (overview as any)?.trading_mode === 'LIVE' ||
    (overview?.is_live === true && overview?.is_paper === false)
  );
  const isPaper = !isLiveMode;
  const totalPaperTrades = paperStats?.total_trades ?? 0;

  // L0 Pause vs. Halt Separation (UX-041, egm-design)
  const isPaused = Boolean(overview?.trading_paused ?? riskState?.trading_paused ?? false);
  const pauseReason = overview?.pause_reason || riskState?.reason || '';
  const isKilled = isPaused && (
    pauseReason.toLowerCase().includes('kill') ||
    pauseReason.toLowerCase().includes('halt') ||
    pauseReason.toLowerCase().includes('emergency') ||
    overview?.agent_status === 'error'
  );

  const openPositionsCount =
    positions?.filter((p) => p.status === 'open').length ??
    positions?.length ??
    overview?.open_positions_count ??
    0;

  const handleEmergencyHalt = () => {
    setKillModalOpen(true);
  };

  const handleResume = () => {
    setResumeModalOpen(true);
  };

  const confirmEmergencyKill = async () => {
    setKillModalOpen(false);
    setActionBusy(true);
    setActionError(null);
    try {
      await api.ensureLocalSession();
      await api.emergencyKill();
      sounds.playAlert();
      await fetchAll();
    } catch (err: any) {
      sounds.playAlert();
      setActionError(
        `EMERGENCY HALT FAILED: ${err?.message || 'Backend unreachable or unauthorized. Check API key / terminal immediately!'}`
      );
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
    } catch (err: any) {
      setActionError(`RESUME TRADING FAILED: ${err?.message || 'Unable to resume trading.'}`);
    } finally {
      setActionBusy(false);
    }
  };

  const utcTimeStr = utcNow.toISOString().slice(11, 19) + ' UTC';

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
        {/* Left: Brand Identity & L0 Mode Pill */}
        <div style={{ display: 'flex', alignItems: 'center', gap: '14px', minWidth: 0 }}>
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
                width: '32px',
                height: '32px',
                background: 'transparent',
                border: '1px solid var(--color-rule)',
                color: 'var(--color-ink)',
                cursor: 'pointer',
              }}
            >
              <Menu size={16} />
            </button>
          )}

          <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
            <MonikaInfiniteIcon size={20} />
            <span
              style={{
                fontFamily: 'var(--font-editorial)',
                fontSize: '21px',
                color: 'var(--color-ink)',
                letterSpacing: '-0.02em',
                lineHeight: 1,
              }}
            >
              Monika
            </span>
          </div>

          <span style={{ color: 'var(--color-rule)', userSelect: 'none' }}>/</span>

          {/* Unmistakable Paper vs Live Mode Badge + Graduation Gate Progress (UX-041, D-05) */}
          <div
            className={`monika-mode-pill ${isPaper ? 'monika-mode-pill--paper' : 'monika-mode-pill--live'}`}
            title={
              isPaper
                ? `Paper Trading Active — Graduation Gate: ${totalPaperTrades}/50 Trades`
                : 'LIVE MARKET EXECUTION ACTIVE'
            }
          >
            <span
              style={{
                width: 6,
                height: 6,
                background: isPaper ? 'var(--color-warn)' : 'var(--color-on-inverted)',
                display: 'inline-block',
              }}
            />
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
                letterSpacing: '0.06em',
              }}
            >
              ■ HALTED
            </span>
          )}
        </div>

        {/* Center: Whisper Telemetry Strip (UX-047, UX-048) */}
        <div
          className="header-metrics-center header-telemetry-strip"
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: '16px',
            fontFamily: 'var(--font-mono)',
            fontSize: '11px',
            color: 'var(--color-ink-muted)',
          }}
        >
          <span className="header-status-cluster" style={{ display: 'inline-flex', alignItems: 'center', gap: '6px' }}>
            <span
              style={{
                color: health?.mt5_connected ? 'var(--color-gain)' : 'var(--color-loss)',
                fontSize: '11px',
                lineHeight: 1,
              }}
              aria-hidden="true"
            >
              {health?.mt5_connected ? '●' : '○'}
            </span>
            <span>MT5 {health?.mt5_connected ? 'SYNC' : 'OFFLINE'}</span>
          </span>

          <span className="header-status-cluster" style={{ display: 'inline-flex', alignItems: 'center', gap: '6px' }}>
            <span
              style={{
                color: health?.db_connected ? 'var(--color-gain)' : 'var(--color-loss)',
                fontSize: '11px',
                lineHeight: 1,
              }}
              aria-hidden="true"
            >
              {health?.db_connected ? '●' : '○'}
            </span>
            <span>PGSQL</span>
          </span>

          <span className="header-status-cluster" style={{ display: 'inline-flex', alignItems: 'center', gap: '6px' }}>
            <span
              style={{
                color: wsConnected ? 'var(--color-gain)' : 'var(--color-warn)',
                fontSize: '11px',
                lineHeight: 1,
              }}
              aria-hidden="true"
            >
              {wsConnected ? '●' : '◐'}
            </span>
            <span>{wsConnected ? 'STREAM' : 'POLL'}</span>
          </span>

          <span className="tabular-nums header-clock" style={{ color: 'var(--color-ink-secondary)', fontSize: '11px' }}>
            {utcTimeStr}
          </span>
        </div>

        {/* Right: Utility Controls, Manual Order & Guarded Emergency Halt */}
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexShrink: 0 }}>
          <button
            type="button"
            onClick={handleToggleSound}
            title={soundMuted ? 'Unmute acoustic feedback' : 'Mute acoustic feedback'}
            aria-label={soundMuted ? 'Unmute sound' : 'Mute sound'}
            style={{
              height: '28px',
              width: '28px',
              display: 'inline-flex',
              alignItems: 'center',
              justifyContent: 'center',
              background: 'transparent',
              border: '1px solid var(--color-rule)',
              borderRadius: 'var(--radius-xs)',
              color: 'var(--color-ink-muted)',
              cursor: 'pointer',
            }}
          >
            <AudioToggleIcon size={14} muted={soundMuted} />
          </button>

          {onOpenAuthModal && (
            <button
              type="button"
              onClick={onOpenAuthModal}
              title={`Authenticated Role: ${(userRole || 'viewer').toUpperCase()} — Click to configure API key`}
              style={{
                height: '28px',
                minHeight: '24px',
                padding: '0 9px',
                display: 'inline-flex',
                alignItems: 'center',
                gap: '5px',
                background: 'transparent',
                border: '1px solid var(--color-rule)',
                borderRadius: 'var(--radius-xs)',
                fontFamily: 'var(--font-mono)',
                fontSize: '11px',
                fontWeight: 600,
                color: 'var(--color-ink-secondary)',
                textTransform: 'uppercase',
                letterSpacing: '0.05em',
                cursor: 'pointer',
              }}
            >
              <KeyRound size={12} />
              <span>{userRole || 'viewer'}</span>
            </button>
          )}

          <ThemeToggle />

          {onOpenManualOrder && (
            <button
              type="button"
              onClick={onOpenManualOrder}
              className="editorial-btn"
              style={{
                height: '28px',
                minHeight: '24px',
                padding: '0 11px',
                display: 'inline-flex',
                alignItems: 'center',
                gap: '5px',
                fontFamily: 'var(--font-mono)',
                fontSize: '11px',
                fontWeight: 600,
              }}
            >
              <Plus size={13} />
              <span>NEW ORDER</span>
            </button>
          )}

          {/* L0 Pause vs. Halt Separation (UX-041, egm-design) */}
          {isPaused && !isKilled && (
            <button
              type="button"
              disabled={actionBusy}
              onClick={handleResume}
              className="editorial-btn editorial-btn-primary"
              style={{
                height: '28px',
                minHeight: '24px',
                padding: '0 10px',
                display: 'inline-flex',
                alignItems: 'center',
                gap: '5px',
                fontFamily: 'var(--font-mono)',
                fontSize: '11px',
                fontWeight: 600,
                letterSpacing: '0.04em',
                cursor: 'pointer',
              }}
            >
              <Play size={12} />
              <span>RESUME</span>
            </button>
          )}

          {isKilled && (
            <button
              type="button"
              disabled={actionBusy}
              onClick={handleResume}
              className="editorial-btn editorial-btn-primary"
              style={{
                height: '28px',
                minHeight: '24px',
                padding: '0 10px',
                display: 'inline-flex',
                alignItems: 'center',
                gap: '5px',
                fontFamily: 'var(--font-mono)',
                fontSize: '11px',
                fontWeight: 600,
                letterSpacing: '0.04em',
                cursor: 'pointer',
              }}
            >
              <Play size={12} />
              <span>RESUME TRADING</span>
            </button>
          )}

          {/* Non-Negotiable L0 Safety Control: Emergency Halt Permanently Mounted (D-04) */}
          <button
            id="emergency-halt-btn"
            type="button"
            disabled={actionBusy}
            onClick={handleEmergencyHalt}
            className="editorial-btn editorial-btn-danger"
            style={{
              height: '28px',
              minHeight: '24px',
              padding: '0 12px',
              display: 'inline-flex',
              alignItems: 'center',
              gap: '6px',
              fontFamily: 'var(--font-mono)',
              fontSize: '11px',
              fontWeight: 600,
              letterSpacing: '0.06em',
              cursor: 'pointer',
            }}
          >
            <OctagonAlert size={13} />
            <span>EMERGENCY HALT</span>
          </button>
        </div>
      </header>

      {actionError && (
        <div
          role="alert"
          style={{
            background: 'var(--color-loss-bg)',
            borderBottom: '2px solid var(--color-ledger-red)',
            color: 'var(--color-ledger-red)',
            padding: '10px 20px',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: '12px',
            fontFamily: 'var(--font-mono)',
            fontSize: '12px',
            fontWeight: 700,
          }}
        >
          <span>■ {actionError}</span>
          <button
            type="button"
            onClick={() => setActionError(null)}
            style={{
              background: 'transparent',
              border: '1px solid var(--color-ledger-red)',
              color: 'var(--color-ledger-red)',
              padding: '2px 8px',
              cursor: 'pointer',
              fontFamily: 'var(--font-mono)',
              fontSize: '11px',
            }}
          >
            DISMISS
          </button>
        </div>
      )}

      <ConfirmModal
        isOpen={killModalOpen}
        title="Emergency Circuit Breaker"
        actionSummary={`Execute immediate liquidation of ${openPositionsCount} open position(s) & halt autonomous trading?`}
        details={`This dispatches an emergency kill command to the Mechanical Fortress (POST /api/v1/actions/emergency-kill), liquidating ${openPositionsCount} open position(s) and locking the RiskGate until manually resumed.`}
        confirmLabel="Liquidate & Halt Now"
        cancelLabel="Cancel"
        danger
        onConfirm={confirmEmergencyKill}
        onCancel={() => setKillModalOpen(false)}
      />

      <ConfirmModal
        isOpen={resumeModalOpen}
        title="Resume Autonomous Trading"
        actionSummary="Unlock RiskGate and resume automated trading?"
        details="This dispatches a resume command (POST /api/v1/actions/resume-trading) to clear the pause flag and re-enable automated execution cycles."
        confirmLabel="Resume Trading"
        cancelLabel="Cancel"
        onConfirm={confirmResumeTrading}
        onCancel={() => setResumeModalOpen(false)}
      />
    </>
  );
};
