import React from 'react';
import { ZoomIn, ZoomOut, Maximize2, RotateCcw, Play, LayoutGrid, StretchHorizontal } from 'lucide-react';

interface GraphControlsProps {
  onZoom: (factor: number) => void;
  onReset: () => void;
  onTriggerCycle: () => void;
  triggering: boolean;
  layoutMode: 'compact' | 'wide';
  onChangeLayoutMode: (mode: 'compact' | 'wide') => void;
  autoFit: boolean;
  onToggleAutoFit: () => void;
}

export const GraphControls: React.FC<GraphControlsProps> = ({
  onZoom,
  onReset,
  onTriggerCycle,
  triggering,
  layoutMode,
  onChangeLayoutMode,
  autoFit,
  onToggleAutoFit,
}) => {
  return (
    <div className="ws-toolbar-group">
      {/* Layout Mode Switcher */}
      <div className="ws-seg-group">
        <button
          type="button"
          onClick={() => onChangeLayoutMode('compact')}
          title="Compact Architectural Schematic"
          className={`ws-seg-btn ${layoutMode === 'compact' ? 'ws-seg-btn--active' : ''}`}
          style={{ display: 'inline-flex', alignItems: 'center', gap: '5px' }}
        >
          <LayoutGrid size={12} />
          <span>COMPACT</span>
        </button>
        <button
          type="button"
          onClick={() => onChangeLayoutMode('wide')}
          title="Linear Architectural Flow"
          className={`ws-seg-btn ${layoutMode === 'wide' ? 'ws-seg-btn--active' : ''}`}
          style={{ display: 'inline-flex', alignItems: 'center', gap: '5px' }}
        >
          <StretchHorizontal size={12} />
          <span>LINEAR</span>
        </button>
      </div>

      {/* Auto-Fit Toggle & Viewport Controls */}
      <div className="ws-seg-group">
        <button
          type="button"
          onClick={onToggleAutoFit}
          title={autoFit ? 'Auto-Fit Enabled' : 'Auto-Fit Disabled'}
          className={`ws-seg-btn ${autoFit ? 'ws-seg-btn--active' : ''}`}
          style={{ display: 'inline-flex', alignItems: 'center', gap: '5px' }}
        >
          <Maximize2 size={12} />
          <span>{autoFit ? 'AUTO-FIT' : 'FIT'}</span>
        </button>
        <button
          type="button"
          onClick={() => onZoom(1.15)}
          title="Zoom In"
          aria-label="Zoom In"
          className="ws-seg-btn"
          style={{ padding: '0 8px', display: 'inline-flex', alignItems: 'center', justifyContent: 'center' }}
        >
          <ZoomIn size={13} />
        </button>
        <button
          type="button"
          onClick={() => onZoom(0.85)}
          title="Zoom Out"
          aria-label="Zoom Out"
          className="ws-seg-btn"
          style={{ padding: '0 8px', display: 'inline-flex', alignItems: 'center', justifyContent: 'center' }}
        >
          <ZoomOut size={13} />
        </button>
        <button
          type="button"
          onClick={onReset}
          title="Reset Viewport"
          aria-label="Reset Viewport"
          className="ws-seg-btn"
          style={{ padding: '0 8px', display: 'inline-flex', alignItems: 'center', justifyContent: 'center' }}
        >
          <RotateCcw size={13} />
        </button>
      </div>

      {/* Run Cycle Action Button */}
      <button
        type="button"
        onClick={onTriggerCycle}
        disabled={triggering}
        className="ws-btn-primary"
      >
        <Play size={11} fill="currentColor" />
        <span>{triggering ? 'DISPATCHING...' : 'RUN CYCLE'}</span>
      </button>
    </div>
  );
};
