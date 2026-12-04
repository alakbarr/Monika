import React from 'react';
import type { ChartWorkspaceConfig } from '../../../../types/ui';

interface OverlaysSecondaryRowsProps {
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

const rowFlexStyle: React.CSSProperties = {
  display: 'flex',
  alignItems: 'center',
  justifyContent: 'space-between',
  gap: '12px',
  flexWrap: 'wrap',
};

export const OverlaysSecondaryRows: React.FC<OverlaysSecondaryRowsProps> = ({ activeConfig, commitConfig }) => (
  <>
    <div className="ws-mini-card" style={rowFlexStyle}>
      <label className="ws-switch" style={{ fontWeight: 600 }}>
        <input
          type="checkbox"
          checked={activeConfig.overlays.donchian.enabled}
          onChange={(e) => commitConfig((p) => { p.overlays.donchian.enabled = e.target.checked; return p; })}
        />
        <span className="ws-switch-track" />
        <span>Donchian Channels (DC)</span>
      </label>
      <div style={{ display: 'flex', alignItems: 'center', gap: '5px' }}>
        <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Window</span>
        <input
          type="number"
          value={activeConfig.overlays.donchian.window}
          onChange={(e) => commitConfig((p) => { p.overlays.donchian.window = Number(e.target.value) || 20; return p; })}
          style={numInputStyle}
        />
      </div>
    </div>

    <div className="ws-mini-card" style={rowFlexStyle}>
      <label className="ws-switch" style={{ fontWeight: 600 }}>
        <input
          type="checkbox"
          checked={activeConfig.overlays.vwap.enabled}
          onChange={(e) => commitConfig((p) => { p.overlays.vwap.enabled = e.target.checked; return p; })}
        />
        <span className="ws-switch-track" />
        <span>Volume-Weighted Average Price (VWAP)</span>
      </label>
      <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Institutional Benchmark</span>
    </div>

    <div className="ws-mini-card" style={rowFlexStyle}>
      <label className="ws-switch" style={{ fontWeight: 600 }}>
        <input
          type="checkbox"
          checked={activeConfig.overlays.supertrend.enabled}
          onChange={(e) => commitConfig((p) => { p.overlays.supertrend.enabled = e.target.checked; return p; })}
        />
        <span className="ws-switch-track" />
        <span>Supertrend Indicator</span>
      </label>
      <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '5px' }}>
          <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Period</span>
          <input
            type="number"
            value={activeConfig.overlays.supertrend.period}
            onChange={(e) => commitConfig((p) => { p.overlays.supertrend.period = Number(e.target.value) || 10; return p; })}
            style={numInputStyle}
          />
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: '5px' }}>
          <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Multiplier</span>
          <input
            type="number"
            step="0.5"
            value={activeConfig.overlays.supertrend.multiplier}
            onChange={(e) => commitConfig((p) => { p.overlays.supertrend.multiplier = Number(e.target.value) || 3.0; return p; })}
            style={numInputStyle}
          />
        </div>
      </div>
    </div>

    <div className="ws-mini-card" style={rowFlexStyle}>
      <label className="ws-switch" style={{ fontWeight: 600 }}>
        <input
          type="checkbox"
          checked={activeConfig.overlays.ichimoku.enabled}
          onChange={(e) => commitConfig((p) => { p.overlays.ichimoku.enabled = e.target.checked; return p; })}
        />
        <span className="ws-switch-track" />
        <span>Ichimoku Kinko Hyo</span>
      </label>
      <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>(9, 26, 52)</span>
    </div>

    <div className="ws-mini-card" style={rowFlexStyle}>
      <label className="ws-switch" style={{ fontWeight: 600 }}>
        <input
          type="checkbox"
          checked={activeConfig.overlays.pivot_points.enabled}
          onChange={(e) => commitConfig((p) => { p.overlays.pivot_points.enabled = e.target.checked; return p; })}
        />
        <span className="ws-switch-track" />
        <span>Pivot Points</span>
      </label>
      <select
        className="ws-select"
        value={activeConfig.overlays.pivot_points.method}
        onChange={(e) => commitConfig((p) => { p.overlays.pivot_points.method = e.target.value as 'classic' | 'fibonacci' | 'camarilla'; return p; })}
        style={{ height: '26px', fontSize: '11.5px', background: 'var(--color-canvas)' }}
      >
        <option value="classic">Classic (Standard Floor)</option>
        <option value="fibonacci">Fibonacci Golden Ratio</option>
        <option value="camarilla">Camarilla (Reversal)</option>
        <option value="woodie">Woodie (Weighted Close)</option>
      </select>
    </div>
  </>
);
