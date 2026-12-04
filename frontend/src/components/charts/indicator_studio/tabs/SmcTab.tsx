// ==============================================================================
// File: src/components/charts/indicator_studio/tabs/SmcTab.tsx
// Description: Indicator Studio Tab for SMC & Market Structure (Order Blocks, FVGs, Liquidity Pools, Structure Breaks, Volume Profile)
// ==============================================================================

import React from 'react';
import type { ChartWorkspaceConfig } from '../../../../types/ui';

interface SmcTabProps {
  activeConfig: ChartWorkspaceConfig;
  commitConfig: (mutator: (prev: ChartWorkspaceConfig) => ChartWorkspaceConfig) => void;
}

const rowFlexStyle: React.CSSProperties = {
  display: 'flex',
  alignItems: 'center',
  justifyContent: 'space-between',
  gap: '12px',
  flexWrap: 'wrap',
};

export const SmcTab: React.FC<SmcTabProps> = ({ activeConfig, commitConfig }) => (
  <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
    <div className="ws-mini-card" style={rowFlexStyle}>
      <label className="ws-switch" style={{ fontWeight: 600 }}>
        <input
          type="checkbox"
          checked={activeConfig.overlays.smc_order_blocks}
          onChange={(e) => commitConfig((p) => { p.overlays.smc_order_blocks = e.target.checked; return p; })}
        />
        <span className="ws-switch-track" />
        <span>Institutional Order Blocks (OB)</span>
      </label>
      <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Bullish / Bearish Blocks</span>
    </div>

    <div className="ws-mini-card" style={rowFlexStyle}>
      <label className="ws-switch" style={{ fontWeight: 600 }}>
        <input
          type="checkbox"
          checked={activeConfig.overlays.smc_fvg}
          onChange={(e) => commitConfig((p) => { p.overlays.smc_fvg = e.target.checked; return p; })}
        />
        <span className="ws-switch-track" />
        <span>Fair Value Gaps (FVG / Imbalances)</span>
      </label>
      <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Liquidity Inefficiencies</span>
    </div>

    <div className="ws-mini-card" style={rowFlexStyle}>
      <label className="ws-switch" style={{ fontWeight: 600 }}>
        <input
          type="checkbox"
          checked={activeConfig.overlays.smc_bos}
          onChange={(e) => commitConfig((p) => { p.overlays.smc_bos = e.target.checked; return p; })}
        />
        <span className="ws-switch-track" />
        <span>Market Structure Breaks (BOS / CHoCH)</span>
      </label>
      <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Trend Shifts & Continuations</span>
    </div>

    <div className="ws-mini-card" style={rowFlexStyle}>
      <label className="ws-switch" style={{ fontWeight: 600 }}>
        <input
          type="checkbox"
          checked={activeConfig.overlays.smc_liquidity}
          onChange={(e) => commitConfig((p) => { p.overlays.smc_liquidity = e.target.checked; return p; })}
        />
        <span className="ws-switch-track" />
        <span>Liquidity Pools (EQH / EQL Sweep Targets)</span>
      </label>
      <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Stop Clusters</span>
    </div>

    <div className="ws-mini-card" style={rowFlexStyle}>
      <label className="ws-switch" style={{ fontWeight: 600 }}>
        <input
          type="checkbox"
          checked={activeConfig.overlays.volume_profile}
          onChange={(e) => commitConfig((p) => { p.overlays.volume_profile = e.target.checked; return p; })}
        />
        <span className="ws-switch-track" />
        <span>Volume Profile (POC / VAH / VAL)</span>
      </label>
      <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Point of Control & Value Area</span>
    </div>
  </div>
);
