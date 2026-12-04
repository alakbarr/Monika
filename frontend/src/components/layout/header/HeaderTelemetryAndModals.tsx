import React from 'react';
import { ConfirmModal } from '../../ui/ConfirmModal';
import type { HealthStatusResponse } from '../../../types/openapi';

interface HeaderTelemetryStripProps {
  health: HealthStatusResponse | null;
  wsConnected: boolean;
  clockTimeStr: string;
  clockTooltip: string;
  hasVerifiedEquity: boolean;
  displayedEquity: number;
  openPositionsCount: number;
  floatingPnlUsd: number;
  floatingPnlPct: number | null;
}

export const HeaderTelemetryStrip: React.FC<HeaderTelemetryStripProps> = ({
  health,
  wsConnected,
  clockTimeStr,
  clockTooltip,
  hasVerifiedEquity,
  displayedEquity,
  openPositionsCount,
  floatingPnlUsd,
  floatingPnlPct,
}) => {
  const equityLabel = hasVerifiedEquity
    ? `${displayedEquity < 0 ? '-' : ''}$${Math.abs(displayedEquity).toLocaleString('en-US', {
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
      })}`
    : 'UNVERIFIED';

  const normalizedFloatingPct =
    floatingPnlPct !== null && Math.abs(floatingPnlPct) < 0.005 ? 0 : floatingPnlPct;
  const floatingPctLabel =
    normalizedFloatingPct !== null
      ? `${normalizedFloatingPct > 0 ? '+' : ''}${normalizedFloatingPct.toFixed(2)}%`
      : null;
  const floatingPnlColor =
    normalizedFloatingPct !== null && normalizedFloatingPct < 0
      ? 'var(--color-loss)'
      : normalizedFloatingPct !== null && normalizedFloatingPct > 0
        ? 'var(--color-gain)'
        : 'var(--color-ink-muted)';
  const floatingUsdLabel = `${floatingPnlUsd >= 0 ? '+' : '-'}$${Math.abs(floatingPnlUsd).toFixed(2)}`;

  const dbEngineLabel = (() => {
    const rec = health as unknown as Record<string, unknown> | null;
    const rawEngine = String(rec?.db_engine ?? rec?.database_engine ?? rec?.db_type ?? '');
    const engine = rawEngine.trim().toLowerCase();
    if (engine.includes('sqlite')) return 'SQLITE';
    if (engine.includes('postgres')) return 'PGSQL';
    if (engine) return engine.toUpperCase();
    return health?.db_connected ? 'DB' : 'PGSQL';
  })();

  return (
    <div
      className="header-metrics-center header-telemetry-strip"
      style={{
        display: 'flex',
        alignItems: 'center',
        gap: '14px',
        fontFamily: 'var(--font-mono)',
        fontSize: '11px',
        color: 'var(--color-ink-muted)',
        flexWrap: 'wrap',
      }}
    >
      <div
        className="tabular-nums header-safety-equity"
        style={{
          display: 'inline-flex',
          alignItems: 'center',
          gap: '9px',
          padding: '3px 10px',
          background: hasVerifiedEquity ? 'var(--color-well)' : 'var(--color-loss-bg)',
          border: `1px solid ${hasVerifiedEquity ? 'var(--color-rule)' : 'var(--color-loss-border)'}`,
          borderRadius: '999px',
          color: hasVerifiedEquity ? 'var(--color-ink)' : 'var(--color-loss)',
          fontWeight: 600,
        }}
      >
        <span
          className="monika-tooltip"
          data-tooltip={
            hasVerifiedEquity
              ? 'Verified Account Equity'
              : 'Account Equity Telemetry Offline (Fail-Closed)'
          }
        >
          {equityLabel}
        </span>

        <span
          className="monika-tooltip"
          data-tooltip={`${openPositionsCount} Active Open Position${openPositionsCount === 1 ? '' : 's'}`}
          style={{
            color: openPositionsCount > 0 ? 'var(--color-ink)' : 'var(--color-ink-muted)',
            borderLeft: '1px solid var(--color-rule)',
            paddingLeft: '9px',
          }}
        >
          {openPositionsCount} POS
        </span>

        {floatingPctLabel !== null && (
          <span
            className="monika-tooltip"
            data-tooltip={`Floating P&L: ${floatingUsdLabel} (${floatingPctLabel})`}
            style={{
              color: floatingPnlColor,
              borderLeft: '1px solid var(--color-rule)',
              paddingLeft: '9px',
            }}
          >
            {floatingPctLabel}
          </span>
        )}
      </div>

      <span
        className="header-status-cluster monika-tooltip"
        data-tooltip={health?.mt5_connected ? 'MT5 Connected' : 'MT5 Disconnected'}
        style={{ display: 'inline-flex', alignItems: 'center', gap: '5px' }}
      >
        <span
          style={{
            color: health?.mt5_connected ? 'var(--color-gain)' : 'var(--color-loss)',
            fontSize: '10px',
            lineHeight: 1,
          }}
          aria-hidden="true"
        >
          {health?.mt5_connected ? '●' : '○'}
        </span>
        <span>MT5</span>
      </span>

      <span
        className="header-status-cluster monika-tooltip"
        data-tooltip={health?.db_connected ? `${dbEngineLabel} Connected` : `${dbEngineLabel} Disconnected`}
        style={{ display: 'inline-flex', alignItems: 'center', gap: '5px' }}
      >
        <span
          style={{
            color: health?.db_connected ? 'var(--color-gain)' : 'var(--color-loss)',
            fontSize: '10px',
            lineHeight: 1,
          }}
          aria-hidden="true"
        >
          {health?.db_connected ? '●' : '○'}
        </span>
        <span>{dbEngineLabel}</span>
      </span>

      <span
        className="header-status-cluster monika-tooltip"
        data-tooltip={wsConnected ? 'WebSocket Live Stream' : 'HTTP Polling Mode'}
        style={{ display: 'inline-flex', alignItems: 'center', gap: '5px' }}
      >
        <span
          style={{
            color: wsConnected ? 'var(--color-gain)' : 'var(--color-warn)',
            fontSize: '10px',
            lineHeight: 1,
          }}
          aria-hidden="true"
        >
          {wsConnected ? '●' : '◐'}
        </span>
        <span>{wsConnected ? 'STREAM' : 'POLL'}</span>
      </span>

      <span
        className="tabular-nums header-clock monika-tooltip monika-tooltip--right"
        data-tooltip={clockTooltip}
        style={{ color: 'var(--color-ink-secondary)', fontSize: '11px', cursor: 'default' }}
      >
        {clockTimeStr}
      </span>
    </div>
  );
};

interface HeaderActionModalsProps {
  actionError: string | null;
  onDismissError: () => void;
  killModalOpen: boolean;
  pauseModalOpen: boolean;
  resumeModalOpen: boolean;
  openPositionsCount: number;
  onConfirmKill: () => void;
  onCancelKill: () => void;
  onConfirmPause: () => void;
  onCancelPause: () => void;
  onConfirmResume: () => void;
  onCancelResume: () => void;
}

export const HeaderActionModals: React.FC<HeaderActionModalsProps> = ({
  actionError,
  onDismissError,
  killModalOpen,
  pauseModalOpen,
  resumeModalOpen,
  openPositionsCount,
  onConfirmKill,
  onCancelKill,
  onConfirmPause,
  onCancelPause,
  onConfirmResume,
  onCancelResume,
}) => (
  <>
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
          onClick={onDismissError}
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
      onConfirm={onConfirmKill}
      onCancel={onCancelKill}
    />

    <ConfirmModal
      isOpen={pauseModalOpen}
      title="Pause Autonomous Trading"
      actionSummary="Pause new autonomous entries while keeping existing positions monitored?"
      details="This dispatches a pause command (POST /api/v1/actions/pause) to halt new order submissions without closing existing positions."
      confirmLabel="Pause Trading"
      cancelLabel="Cancel"
      onConfirm={onConfirmPause}
      onCancel={onCancelPause}
    />

    <ConfirmModal
      isOpen={resumeModalOpen}
      title="Resume Autonomous Trading"
      actionSummary="Unlock RiskGate and resume automated trading?"
      details="This dispatches a resume command (POST /api/v1/actions/resume-trading) to clear the pause flag and re-enable automated execution cycles."
      confirmLabel="Resume Trading"
      cancelLabel="Cancel"
      onConfirm={onConfirmResume}
      onCancel={onCancelResume}
    />
  </>
);
