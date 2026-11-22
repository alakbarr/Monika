import React from 'react';
import type { ChartWorkspaceConfig } from '../../../../types/ui';

interface OverlaysSecondaryRowsProps {
  activeConfig: ChartWorkspaceConfig;
  commitConfig: (mutator: (prev: ChartWorkspaceConfig) => ChartWorkspaceConfig) => void;
}

const numInputStyle: React.CSSProperties = {
  width: '50px',
  padding: '2px 4px',
  fontSize: '11px',
  fontFamily: 'var(--font-mono)',
  background: 'var(--color-canvas)',
  border: '1px solid var(--color-rule)',
  color: 'var(--color-ink)',
};

const rowBoxStyle: React.CSSProperties = {
  padding: '12px 14px',
  background: 'var(--color-well)',
  border: '1px solid var(--color-rule)',
  display: 'flex',
  alignItems: 'center',
  justifyContent: 'space-between',
  gap: '12px',
  flexWrap: 'wrap',
};

const labelStyle: React.CSSProperties = {
  display: 'flex',
  alignItems: 'center',
  gap: '8px',
  cursor: 'pointer',
  fontFamily: 'var(--font-mono)',
  fontSize: '12px',
  fontWeight: 600,
  color: 'var(--color-ink)',
};

export const OverlaysSecondaryRows: React.FC<OverlaysSecondaryRowsProps> = ({ activeConfig, commitConfig }) => (
  <>
    <div style={rowBoxStyle}>
      <label style={labelStyle}>
        <input
          type="checkbox"
          checked={activeConfig.overlays.donchian.enabled}
          onChange={(e) => commitConfig((p) => { p.overlays.donchian.enabled = e.target.checked; return p; })}
          style={{ accentColor: 'var(--color-ink)', cursor: 'pointer' }}
        />
        <span>Donchian Channels (DC)</span>
      </label>
      <div style={{ display: 'flex', alignItems: 'center', gap: '4px' }}>
        <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>Window:</span>
        <input
          type="number"
          value={activeConfig.overlays.donchian.window}
          onChange={(e) => commitConfig((p) => { p.overlays.donchian.window = Number(e.target.value) || 20; return p; })}
          style={numInputStyle}
        />
      </div>
    </div>

    <div style={rowBoxStyle}>
      <label style={labelStyle}>
        <input
          type="checkbox"
          checked={activeConfig.overlays.vwap.enabled}
          onChange={(e) => commitConfig((p) => { p.overlays.vwap.enabled = e.target.checked; return p; })}
          style={{ accentColor: 'var(--color-ink)', cursor: 'pointer' }}
        />
        <span>Volume-Weighted Average Price (VWAP)</span>
      </label>
      <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>Institutional Benchmark</span>
    </div>

    <div style={rowBoxStyle}>
      <label style={labelStyle}>
        <input
          type="checkbox"
          checked={activeConfig.overlays.supertrend.enabled}
          onChange={(e) => commitConfig((p) => { p.overlays.supertrend.enabled = e.target.checked; return p; })}
          style={{ accentColor: 'var(--color-ink)', cursor: 'pointer' }}
        />
        <span>Supertrend Indicator</span>
      </label>
      <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '4px' }}>
          <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>Period:</span>
          <input
            type="number"
            value={activeConfig.overlays.supertrend.period}
            onChange={(e) => commitConfig((p) => { p.overlays.supertrend.period = Number(e.target.value) || 10; return p; })}
            style={{ ...numInputStyle, width: '45px' }}
          />
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: '4px' }}>
          <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>Multiplier:</span>
          <input
            type="number"
            step="0.5"
            value={activeConfig.overlays.supertrend.multiplier}
            onChange={(e) => commitConfig((p) => { p.overlays.supertrend.multiplier = Number(e.target.value) || 3.0; return p; })}
            style={{ ...numInputStyle, width: '45px' }}
          />
        </div>
      </div>
    </div>

    <div style={rowBoxStyle}>
      <label style={labelStyle}>
        <input
          type="checkbox"
          checked={activeConfig.overlays.ichimoku.enabled}
          onChange={(e) => commitConfig((p) => { p.overlays.ichimoku.enabled = e.target.checked; return p; })}
          style={{ accentColor: 'var(--color-ink)', cursor: 'pointer' }}
        />
        <span>Ichimoku Kinko Hyo</span>
      </label>
      <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>(9, 26, 52)</span>
    </div>

    <div style={rowBoxStyle}>
      <label style={labelStyle}>
        <input
          type="checkbox"
          checked={activeConfig.overlays.pivot_points.enabled}
          onChange={(e) => commitConfig((p) => { p.overlays.pivot_points.enabled = e.target.checked; return p; })}
          style={{ accentColor: 'var(--color-ink)', cursor: 'pointer' }}
        />
        <span>Pivot Points</span>
      </label>
      <select
        value={activeConfig.overlays.pivot_points.method}
        onChange={(e) => commitConfig((p) => { p.overlays.pivot_points.method = e.target.value as 'classic' | 'fibonacci' | 'camarilla'; return p; })}
        style={{ padding: '3px 8px', fontSize: '11px', fontFamily: 'var(--font-mono)', background: 'var(--color-canvas)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)' }}
      >
        <option value="classic">Classic (Standard Floor)</option>
        <option value="fibonacci">Fibonacci Golden Ratio</option>
        <option value="camarilla">Camarilla (Reversal)</option>
        <option value="woodie">Woodie (Weighted Close)</option>
      </select>
    </div>
  </>
);
