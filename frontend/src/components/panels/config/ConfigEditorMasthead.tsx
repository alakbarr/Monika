import React from 'react';
import { RotateCcw, Save } from 'lucide-react';

interface ConfigEditorMastheadProps {
  userRole: string | null;
  isAdmin: boolean;
  hasChanges: boolean;
  saving: boolean;
  onReset: () => void;
  onOpenDiffModal: () => void;
}

export const ConfigEditorMasthead: React.FC<ConfigEditorMastheadProps> = ({
  userRole,
  isAdmin,
  hasChanges,
  saving,
  onReset,
  onOpenDiffModal,
}) => (
  <div className="ws-toolbar">
    <div className="ws-toolbar-group">
      <span className={`ws-pill ${isAdmin ? 'ws-pill--gain' : ''}`} style={{ fontFamily: 'var(--font-mono)' }}>
        ROLE: {(userRole || 'VIEWER').toUpperCase()}
      </span>
      {hasChanges && (
        <span className="ws-pill ws-pill--warn" style={{ fontFamily: 'var(--font-mono)' }}>
          UNSAVED CHANGES
        </span>
      )}
      <span className="ws-section-sub">
        TradingAgentConfig schema · auto backup (.bak) &amp; hot-reload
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
        disabled={!hasChanges || !isAdmin || saving}
        className="ws-btn-primary"
      >
        <Save size={12} />
        {saving ? 'Saving...' : 'Review & Save'}
      </button>
    </div>
  </div>
);
