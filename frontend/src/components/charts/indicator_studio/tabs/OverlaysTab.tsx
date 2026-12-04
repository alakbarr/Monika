import React from 'react';
import type { ChartWorkspaceConfig } from '../../../../types/ui';
import { OverlaysSecondaryRows } from './OverlaysSecondaryRows';

interface OverlaysTabProps {
  activeConfig: ChartWorkspaceConfig;
  commitConfig: (mutator: (prev: ChartWorkspaceConfig) => ChartWorkspaceConfig) => void;
}

const numInputStyle: React.CSSProperties = {
  width: '54px',
  height: '26px',
  padding: '0 7px',
  fontSize: '11.5px',
  fontFamily: 'var(--font-mono)',
  background: 'var(--color-canvas)',
  border: '1px solid var(--color-rule-soft)',
  borderRadius: '7px',
  color: 'var(--color-ink)',
};

export const OverlaysTab: React.FC<OverlaysTabProps> = ({ activeConfig, commitConfig }) => {
  const togglePeriodChip = (type: 'ema' | 'sma' | 'wma', period: number) => {
    commitConfig((prev) => {
      const currentPeriods = prev.overlays[type].periods;
      if (currentPeriods.includes(period)) {
        prev.overlays[type].periods = currentPeriods.filter((p) => p !== period);
      } else {
        prev.overlays[type].periods = [...currentPeriods, period].sort((a, b) => a - b);
      }
      return prev;
    });
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
      <div className="ws-mini-card" style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '10px' }}>
          <label className="ws-switch" style={{ fontWeight: 600 }}>
            <input
              type="checkbox"
              checked={activeConfig.overlays.ema.enabled}
              onChange={(e) => commitConfig((p) => { p.overlays.ema.enabled = e.target.checked; return p; })}
            />
            <span className="ws-switch-track" />
            <span>Exponential Moving Averages (EMA)</span>
          </label>
          <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
            {activeConfig.overlays.ema.periods.join(', ') || 'None selected'}
          </span>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap', paddingLeft: '38px' }}>
          <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Periods:</span>
          {[9, 20, 21, 50, 100, 200].map((period) => {
            const isChipActive = activeConfig.overlays.ema.periods.includes(period);
            return (
              <button
                key={period}
                type="button"
                onClick={() => togglePeriodChip('ema', period)}
                disabled={!activeConfig.overlays.ema.enabled}
                className={`ws-chip ${isChipActive ? 'ws-chip--active' : ''}`}
                style={{
                  height: '22px',
                  minHeight: '22px',
                  padding: '0 8px',
                  fontFamily: 'var(--font-mono)',
                  opacity: activeConfig.overlays.ema.enabled ? 1 : 0.45,
                  cursor: activeConfig.overlays.ema.enabled ? 'pointer' : 'not-allowed',
                }}
              >
                {period}
              </button>
            );
          })}
        </div>
      </div>

      <div className="ws-mini-card" style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '10px' }}>
          <label className="ws-switch" style={{ fontWeight: 600 }}>
            <input
              type="checkbox"
              checked={activeConfig.overlays.sma.enabled}
              onChange={(e) => commitConfig((p) => { p.overlays.sma.enabled = e.target.checked; return p; })}
            />
            <span className="ws-switch-track" />
            <span>Simple Moving Averages (SMA)</span>
          </label>
          <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
            {activeConfig.overlays.sma.periods.join(', ') || 'None selected'}
          </span>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap', paddingLeft: '38px' }}>
          <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Periods:</span>
          {[20, 50, 100, 200].map((period) => {
            const isChipActive = activeConfig.overlays.sma.periods.includes(period);
            return (
              <button
                key={period}
                type="button"
                onClick={() => togglePeriodChip('sma', period)}
                disabled={!activeConfig.overlays.sma.enabled}
                className={`ws-chip ${isChipActive ? 'ws-chip--active' : ''}`}
                style={{
                  height: '22px',
                  minHeight: '22px',
                  padding: '0 8px',
                  fontFamily: 'var(--font-mono)',
                  opacity: activeConfig.overlays.sma.enabled ? 1 : 0.45,
                  cursor: activeConfig.overlays.sma.enabled ? 'pointer' : 'not-allowed',
                }}
              >
                {period}
              </button>
            );
          })}
        </div>
      </div>

      <div className="ws-mini-card" style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '12px', flexWrap: 'wrap' }}>
        <label className="ws-switch" style={{ fontWeight: 600 }}>
          <input
            type="checkbox"
            checked={activeConfig.overlays.bollinger.enabled}
            onChange={(e) => commitConfig((p) => { p.overlays.bollinger.enabled = e.target.checked; return p; })}
          />
          <span className="ws-switch-track" />
          <span>Bollinger Bands (BB)</span>
        </label>
        <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '5px' }}>
            <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Period</span>
            <input
              type="number"
              min="5"
              max="200"
              value={activeConfig.overlays.bollinger.period}
              onChange={(e) => commitConfig((p) => { p.overlays.bollinger.period = Number(e.target.value) || 20; return p; })}
              style={numInputStyle}
            />
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '5px' }}>
            <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>StdDev</span>
            <input
              type="number"
              step="0.1"
              min="0.5"
              max="5"
              value={activeConfig.overlays.bollinger.std_dev}
              onChange={(e) => commitConfig((p) => { p.overlays.bollinger.std_dev = Number(e.target.value) || 2.0; return p; })}
              style={numInputStyle}
            />
          </div>
        </div>
      </div>

      <div className="ws-mini-card" style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '12px', flexWrap: 'wrap' }}>
        <label className="ws-switch" style={{ fontWeight: 600 }}>
          <input
            type="checkbox"
            checked={activeConfig.overlays.keltner.enabled}
            onChange={(e) => commitConfig((p) => { p.overlays.keltner.enabled = e.target.checked; return p; })}
          />
          <span className="ws-switch-track" />
          <span>Keltner Channels (KC)</span>
        </label>
        <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '5px' }}>
            <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Win</span>
            <input
              type="number"
              value={activeConfig.overlays.keltner.window}
              onChange={(e) => commitConfig((p) => { p.overlays.keltner.window = Number(e.target.value) || 20; return p; })}
              style={numInputStyle}
            />
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '5px' }}>
            <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Mult</span>
            <input
              type="number"
              step="0.1"
              value={activeConfig.overlays.keltner.multiplier}
              onChange={(e) => commitConfig((p) => { p.overlays.keltner.multiplier = Number(e.target.value) || 1.5; return p; })}
              style={numInputStyle}
            />
          </div>
        </div>
      </div>

      <OverlaysSecondaryRows activeConfig={activeConfig} commitConfig={commitConfig} />
    </div>
  );
};
