import React, { useState } from 'react';
import { Lock, ShieldCheck, ShieldAlert } from 'lucide-react';
import { ConfirmModal } from '../../ui/ConfirmModal';

interface PaperConfigSectionProps {
  canEdit: boolean;
  getFieldValue: (path: string[], fallback?: unknown) => unknown;
  updateField: (path: string[], val: unknown, syncPaths?: string[][]) => void;
}

export const PaperConfigSection: React.FC<PaperConfigSectionProps> = ({
  canEdit,
  getFieldValue,
  updateField,
}) => {
  const [showLiveConfirm, setShowLiveConfirm] = useState(false);

  const isEnabled = Boolean(
    getFieldValue(['paper_trading', 'enabled'], true) && getFieldValue(['trading', 'paper_trading', 'enabled'], true),
  );
  const minTrades = Number(
    getFieldValue(['paper_trading', 'min_trades_for_live'], getFieldValue(['trading', 'min_paper_trades_before_live'], 50)),
  );
  const rawWinRate = getFieldValue(['paper_trading', 'min_win_rate_for_live'], null);
  const minWinRatePct =
    rawWinRate !== null && rawWinRate !== ''
      ? Number(rawWinRate) <= 1
        ? Math.round(Number(rawWinRate) * 100)
        : Number(rawWinRate)
      : Number(getFieldValue(['trading', 'min_paper_win_rate_pct'], 55));

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
      <div
        style={{
          padding: '14px 16px',
          borderRadius: '12px',
          border: `1px solid ${isEnabled ? 'var(--color-gain-border)' : 'var(--color-loss-border)'}`,
          background: isEnabled ? 'var(--color-gain-bg)' : 'var(--color-loss-bg)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: '14px',
          flexWrap: 'wrap',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: '10px', minWidth: 0 }}>
          {isEnabled ? (
            <ShieldCheck size={18} color="var(--color-gain)" style={{ flexShrink: 0 }} />
          ) : (
            <ShieldAlert size={18} color="var(--color-loss)" style={{ flexShrink: 0 }} />
          )}
          <div>
            <div style={{ fontSize: '13px', fontWeight: 700, color: 'var(--color-ink)' }}>
              {isEnabled ? 'Capital Shield Active — Paper Trading Safe Mode' : 'Capital Shield Disarmed — Live Broker Routing'}
            </div>
            <div style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)', marginTop: '2px' }}>
              {isEnabled
                ? 'Orders execute synthetically with zero real-money broker risk until you graduate and switch to Live.'
                : 'Live mode requires passing the FR-5.3 Paper Graduation Gate and explicit host CLI confirmation.'}
            </div>
          </div>
        </div>

        <label htmlFor="paper_enabled" className="ws-switch" style={{ fontSize: '12.5px', fontWeight: 600 }}>
          <input
            type="checkbox"
            id="paper_enabled"
            disabled={!canEdit}
            checked={isEnabled}
            onChange={(e) => {
              if (!e.target.checked && isEnabled) {
                setShowLiveConfirm(true);
              } else {
                updateField(['paper_trading', 'enabled'], e.target.checked, [['trading', 'paper_trading', 'enabled']]);
              }
            }}
          />
          <span className="ws-switch-track" aria-hidden="true" />
          <span>Enable Paper Trading (Mandatory Safety Layer)</span>
        </label>
      </div>

      <div
        style={{
          padding: '10px 14px',
          borderRadius: '10px',
          border: '1px solid var(--color-rule-soft)',
          background: 'var(--color-well)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: '10px',
          flexWrap: 'wrap',
          fontSize: '11.5px',
          color: 'var(--color-ink-muted)',
        }}
      >
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: '6px' }}>
          <Lock size={12} />
          <span>
            <strong style={{ color: 'var(--color-ink)' }}>FR-5.3 Graduation Gate (Read-Only):</strong> Requires &ge; {minTrades} closed paper trades &amp; &ge; {minWinRatePct}% win rate before switching to Live.
          </span>
        </span>
      </div>

      <ConfirmModal
        isOpen={showLiveConfirm}
        title="S0 CAPITAL SHIELD — LIVE EXECUTION CONFIRMATION"
        actionSummary="WARNING: Disabling paper_trading.enabled will route orders to LIVE broker execution. Confirm switch to LIVE mode?"
        danger={true}
        confirmLabel="DISARM SHIELD & SWITCH TO LIVE"
        cancelLabel="KEEP PAPER TRADING SAFE"
        onConfirm={() => {
          updateField(['paper_trading', 'enabled'], false, [['trading', 'paper_trading', 'enabled']]);
          setShowLiveConfirm(false);
        }}
        onCancel={() => setShowLiveConfirm(false)}
      />
    </div>
  );
};
