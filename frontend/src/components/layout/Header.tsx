import React, { useState, useEffect } from 'react';
import { useDashboardStore, deriveExecutionMode } from '../../store/dashboardStore';
import { useCockpitEquity } from '../panels/cockpit/useCockpitEquity';
import { ThemeToggle } from '../ui/ThemeToggle';
import { AudioToggleIcon } from '../ui/Icons';
import { MonikaInfiniteIcon } from '../ui/MonikaInfiniteIcon';
import { sounds } from '../../lib/soundEffects';
import { api } from '../../lib/api';
import { Menu, KeyRound, Plus, OctagonAlert, Pause, Play } from 'lucide-react';
import { HeaderTelemetryStrip, HeaderActionModals } from './header/HeaderTelemetryAndModals';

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
  const { overview, health, wsConnected, riskState, paperStats, userRole, positions, fetchAll } = useDashboardStore();
  const [utcNow, setUtcNow] = useState<Date>(() => new Date());
  const [soundMuted, setSoundMuted] = useState<boolean>(() => sounds.getMuted());
  const [killModalOpen, setKillModalOpen] = useState(false);
  const [pauseModalOpen, setPauseModalOpen] = useState(false);
  const [resumeModalOpen, setResumeModalOpen] = useState(false);
  const [actionBusy, setActionBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  const { hasVerifiedEquity, displayedEquity, dailyPnl } = useCockpitEquity(
    overview,
    paperStats,
    riskState,
    positions,
    null,
  );
  const dailyDrawdownPct = overview?.drawdown_pct ?? overview?.daily_pnl_pct ?? null;

  useEffect(() => {
    const timer = setInterval(() => setUtcNow(new Date()), 1000);
    return () => clearInterval(timer);
  }, []);

  useEffect(() => sounds.subscribe((s) => setSoundMuted(s.muted)), []);

  const handleToggleSound = () => {
    const nextMuted = sounds.toggleMute();
    setSoundMuted(nextMuted);
    if (!nextMuted) sounds.playClick('toggle');
  };

  const isLiveMode = deriveExecutionMode(overview, riskState) === 'LIVE';
  const isPaper = !isLiveMode;
  const totalPaperTrades = paperStats?.total_trades ?? 0;

  const isPaused = Boolean(overview?.trading_paused ?? riskState?.trading_paused ?? false);
  const pauseReason = overview?.pause_reason || riskState?.reason || '';
  const isKilled =
    isPaused &&
    (pauseReason.toLowerCase().includes('kill') ||
      pauseReason.toLowerCase().includes('halt') ||
      pauseReason.toLowerCase().includes('emergency') ||
      overview?.agent_status === 'error');

  const openPositionsCount =
    positions?.filter((p) => p.status === 'open').length ?? overview?.open_positions_count ?? 0;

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

          <span aria-hidden="true" style={{ color: 'var(--color-ink-muted)', userSelect: 'none' }}>/</span>

          <div
            className={`monika-mode-pill ${isPaper ? 'monika-mode-pill--paper' : 'monika-mode-pill--live'}`}
            title={
              isPaper ? `Paper Trading Active — Graduation Gate: ${totalPaperTrades}/50 Trades` : 'LIVE MARKET EXECUTION ACTIVE'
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

        <HeaderTelemetryStrip
          health={health}
          wsConnected={wsConnected}
          utcTimeStr={utcTimeStr}
          hasVerifiedEquity={hasVerifiedEquity}
          displayedEquity={displayedEquity}
          dailyPnl={dailyPnl}
          dailyDrawdownPct={dailyDrawdownPct}
        />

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

          {!isPaused && (
            <button
              id="pause-trading-btn"
              type="button"
              disabled={actionBusy}
              onClick={() => setPauseModalOpen(true)}
              className="editorial-btn"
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
              <Pause size={12} />
              <span>PAUSE</span>
            </button>
          )}

          {isPaused && !isKilled && (
            <button
              type="button"
              disabled={actionBusy}
              onClick={() => setResumeModalOpen(true)}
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
              onClick={() => setResumeModalOpen(true)}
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

          <button
            id="emergency-halt-btn"
            type="button"
            disabled={actionBusy}
            onClick={() => setKillModalOpen(true)}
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
