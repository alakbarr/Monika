// ==============================================================================
// File: src/components/charts/indicator_studio/tabs/ExecutionTab.tsx
// Description: Indicator Studio Tab for AI & Execution Overlays (TimesFM Cone, Active Positions, Latest AI Proposals)
// ==============================================================================

import React from 'react';
import type { ChartWorkspaceConfig } from '../../../../types/ui';

interface ExecutionTabProps {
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

export const ExecutionTab: React.FC<ExecutionTabProps> = ({ activeConfig, commitConfig }) => (
  <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
    <div className="ws-mini-card" style={rowFlexStyle}>
      <label className="ws-switch" style={{ fontWeight: 600 }}>
        <input
          type="checkbox"
          checked={activeConfig.overlays.timesfm_cone}
          onChange={(e) => commitConfig((p) => { p.overlays.timesfm_cone = e.target.checked; return p; })}
        />
        <span className="ws-switch-track" />
        <span>TimesFM Foundation Model Quantile Cone (q10/q50/q90)</span>
      </label>
      <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Zero-Shot Forecast</span>
    </div>

    <div className="ws-mini-card" style={rowFlexStyle}>
      <label className="ws-switch" style={{ fontWeight: 600 }}>
        <input
          type="checkbox"
          checked={activeConfig.overlays.show_positions}
          onChange={(e) => commitConfig((p) => { p.overlays.show_positions = e.target.checked; return p; })}
        />
        <span className="ws-switch-track" />
        <span>Active Live & Paper Positions (Entry / SL / TP Lines)</span>
      </label>
      <span className="ws-pill ws-pill--gain">Realtime Execution</span>
    </div>

    <div className="ws-mini-card" style={rowFlexStyle}>
      <label className="ws-switch" style={{ fontWeight: 600 }}>
        <input
          type="checkbox"
          checked={activeConfig.overlays.show_ai_proposals}
          onChange={(e) => commitConfig((p) => { p.overlays.show_ai_proposals = e.target.checked; return p; })}
        />
        <span className="ws-switch-track" />
        <span>Latest Stage 2 AI Trade Proposal (Hypothesis Levels)</span>
      </label>
      <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Dialectical Decision</span>
    </div>
  </div>
);
