// ==============================================================================
// File: src/components/charts/indicator_studio/tabs/OscillatorsTab.tsx
// Description: Indicator Studio Tab for Oscillators (Volume MA, RSI, MACD, Stochastic, ATR, ADX, Yang-Zhang Volatility, CVD)
// ==============================================================================

import React from 'react';
import type { ChartWorkspaceConfig } from '../../../../types/ui';

interface OscillatorsTabProps {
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

export const OscillatorsTab: React.FC<OscillatorsTabProps> = ({ activeConfig, commitConfig }) => (
  <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
    <div className="ws-mini-card" style={rowFlexStyle}>
      <label className="ws-switch" style={{ fontWeight: 600 }}>
        <input
          type="checkbox"
          checked={activeConfig.oscillators.volume.enabled}
          onChange={(e) => commitConfig((p) => { p.oscillators.volume.enabled = e.target.checked; return p; })}
        />
        <span className="ws-switch-track" />
        <span>Volume + Moving Average</span>
      </label>
      <div style={{ display: 'flex', alignItems: 'center', gap: '5px' }}>
        <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>MA Period</span>
        <input
          type="number"
          value={activeConfig.oscillators.volume.ma_period}
          onChange={(e) => commitConfig((p) => { p.oscillators.volume.ma_period = Number(e.target.value) || 20; return p; })}
          style={numInputStyle}
        />
      </div>
    </div>

    <div className="ws-mini-card" style={rowFlexStyle}>
      <label className="ws-switch" style={{ fontWeight: 600 }}>
        <input
          type="checkbox"
          checked={activeConfig.oscillators.rsi.enabled}
          onChange={(e) => commitConfig((p) => { p.oscillators.rsi.enabled = e.target.checked; return p; })}
        />
        <span className="ws-switch-track" />
        <span>Relative Strength Index (RSI)</span>
      </label>
      <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '5px' }}>
          <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Period</span>
          <input
            type="number"
            value={activeConfig.oscillators.rsi.period}
            onChange={(e) => commitConfig((p) => { p.oscillators.rsi.period = Number(e.target.value) || 14; return p; })}
            style={numInputStyle}
          />
        </div>
        <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
          OB/OS: {activeConfig.oscillators.rsi.overbought}/{activeConfig.oscillators.rsi.oversold}
        </span>
      </div>
    </div>

    <div className="ws-mini-card" style={rowFlexStyle}>
      <label className="ws-switch" style={{ fontWeight: 600 }}>
        <input
          type="checkbox"
          checked={activeConfig.oscillators.macd.enabled}
          onChange={(e) => commitConfig((p) => { p.oscillators.macd.enabled = e.target.checked; return p; })}
        />
        <span className="ws-switch-track" />
        <span>MACD (Moving Average Convergence Divergence)</span>
      </label>
      <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
        (12, 26, 9)
      </span>
    </div>

    <div className="ws-mini-card" style={rowFlexStyle}>
      <label className="ws-switch" style={{ fontWeight: 600 }}>
        <input
          type="checkbox"
          checked={activeConfig.oscillators.stochastic.enabled}
          onChange={(e) => commitConfig((p) => { p.oscillators.stochastic.enabled = e.target.checked; return p; })}
        />
        <span className="ws-switch-track" />
        <span>Stochastic Oscillator (%K, %D)</span>
      </label>
      <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
        (14, 3)
      </span>
    </div>

    <div className="ws-mini-card" style={rowFlexStyle}>
      <label className="ws-switch" style={{ fontWeight: 600 }}>
        <input
          type="checkbox"
          checked={activeConfig.oscillators.adx.enabled}
          onChange={(e) => commitConfig((p) => { p.oscillators.adx.enabled = e.target.checked; return p; })}
        />
        <span className="ws-switch-track" />
        <span>Average Directional Index (ADX + DI)</span>
      </label>
      <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Trend Strength</span>
    </div>

    <div className="ws-mini-card" style={rowFlexStyle}>
      <label className="ws-switch" style={{ fontWeight: 600 }}>
        <input
          type="checkbox"
          checked={activeConfig.oscillators.atr.enabled}
          onChange={(e) => commitConfig((p) => { p.oscillators.atr.enabled = e.target.checked; return p; })}
        />
        <span className="ws-switch-track" />
        <span>Average True Range (ATR 14)</span>
      </label>
      <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Volatility Budget</span>
    </div>

    <div className="ws-mini-card" style={rowFlexStyle}>
      <label className="ws-switch" style={{ fontWeight: 600 }}>
        <input
          type="checkbox"
          checked={activeConfig.oscillators.cvd_volatility.enabled}
          onChange={(e) => commitConfig((p) => { p.oscillators.cvd_volatility.enabled = e.target.checked; return p; })}
        />
        <span className="ws-switch-track" />
        <span>Cumulative Delta / Advanced Volatility</span>
      </label>
      <select
        className="ws-select"
        value={activeConfig.oscillators.cvd_volatility.mode}
        onChange={(e) =>
          commitConfig((p) => {
            p.oscillators.cvd_volatility.mode = e.target.value as 'cvd' | 'yz_vol' | 'ac1' | 'yang_zhang';
            return p;
          })
        }
        style={{ height: '26px', fontSize: '11.5px', background: 'var(--color-canvas)' }}
      >
        <option value="cvd">CVD (Cumulative Volume Delta)</option>
        <option value="yz_vol">Yang-Zhang Volatility %</option>
        <option value="ac1">AC1 Autocorrelation (Chop)</option>
      </select>
    </div>
  </div>
);
