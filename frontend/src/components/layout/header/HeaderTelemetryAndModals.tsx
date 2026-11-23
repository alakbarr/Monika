import React from 'react';
import { ConfirmModal } from '../../ui/ConfirmModal';
import type { HealthStatusResponse } from '../../../types/openapi';

interface HeaderTelemetryStripProps {
  health: HealthStatusResponse | null;
  wsConnected: boolean;
  utcTimeStr: string;
}

export const HeaderTelemetryStrip: React.FC<HeaderTelemetryStripProps> = ({
  health,
  wsConnected,
  utcTimeStr,
}) => (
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
      <span>
        {(() => {
          const rec = health as unknown as Record<string, unknown> | null;
          const rawEngine = String(rec?.db_engine ?? rec?.database_engine ?? rec?.db_type ?? '');
          const engine = rawEngine.trim().toLowerCase();
          if (engine.includes('sqlite')) return 'SQLITE';
          if (engine.includes('postgres')) return 'PGSQL';
          if (engine) return engine.toUpperCase();
          return health?.db_connected ? 'DB' : 'PGSQL';
        })()}
      </span>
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
);

interface HeaderActionModalsProps {
  actionError: string | null;
  onDismissError: () => void;
  killModalOpen: boolean;
  resumeModalOpen: boolean;
  openPositionsCount: number;
  onConfirmKill: () => void;
  onCancelKill: () => void;
  onConfirmResume: () => void;
  onCancelResume: () => void;
}

export const HeaderActionModals: React.FC<HeaderActionModalsProps> = ({
  actionError,
  onDismissError,
  killModalOpen,
  resumeModalOpen,
  openPositionsCount,
  onConfirmKill,
  onCancelKill,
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
