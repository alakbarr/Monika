import React from 'react';
import { RotateCcw, Save } from 'lucide-react';

interface ConfigEditorMastheadProps {
  isAuthenticated: boolean;
  hasChanges: boolean;
  changeCount?: number;
  saving: boolean;
  activeProfileLabel?: string;
  paperEnabled?: boolean;
  onReset: () => void;
  onOpenDiffModal: () => void;
}

export const ConfigEditorMasthead: React.FC<ConfigEditorMastheadProps> = ({
  isAuthenticated,
  hasChanges,
  changeCount = 0,
  saving,
  activeProfileLabel,
  paperEnabled = true,
  onReset,
  onOpenDiffModal,
}) => (
  <div className="ws-toolbar">
    <div className="ws-toolbar-group" style={{ flexWrap: 'wrap' }}>
      <span className={`ws-pill ${isAuthenticated ? 'ws-pill--gain' : ''}`} style={{ fontFamily: 'var(--font-mono)' }}>
        {isAuthenticated ? 'SESSION: OWNER' : 'AUTH REQUIRED'}
      </span>
      <span
        className={`ws-pill ${paperEnabled ? '' : 'ws-pill--loss'}`}
        style={{ fontFamily: 'var(--font-mono)' }}
      >
        {paperEnabled ? 'MODE: PAPER SAFE' : 'MODE: LIVE BROKER'}
      </span>
      {activeProfileLabel && (
        <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>
          PROFILE: {activeProfileLabel}
        </span>
      )}
      {hasChanges && (
        <span className="ws-pill ws-pill--warn" style={{ fontFamily: 'var(--font-mono)' }}>
          {changeCount > 0 ? `${changeCount} UNSAVED` : 'UNSAVED CHANGES'}
        </span>
      )}
      <span className="ws-section-sub">
        Auto-backup &amp; instant RiskGate hot-reload
      </span>
    </div>

    <div className="ws-toolbar-group">
      <button
        type="button"
        onClick={onReset}
        disabled={!hasChanges || saving}
        className="ws-btn-subtle"
      >
        <RotateCcw size={12} />
        Reset Changes
      </button>

      <button
        type="button"
        onClick={onOpenDiffModal}
        disabled={!hasChanges || !isAuthenticated || saving}
        className="ws-btn-primary"
      >
        <Save size={12} />
        {saving ? 'Saving...' : 'Review & Save'}
      </button>
    </div>
  </div>
);
