import React from 'react';
import { Badge } from '../../ui/Badge';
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
  <div
    className="liquid-glass-panel"
    style={{
      display: 'flex',
      alignItems: 'center',
      justifyContent: 'space-between',
      padding: '16px 20px',
      flexWrap: 'wrap',
      gap: '12px',
      borderLeft: '3px solid var(--color-brass)',
    }}
  >
    <div>
      <span className="editorial-kicker">I. HOT-RELOADABLE GOVERNANCE · SYSTEM SETTINGS</span>
      <div style={{ display: 'flex', alignItems: 'center', gap: '10px', marginTop: '2px' }}>
        <h2
          style={{
            fontFamily: 'var(--font-display)',
            fontSize: 'var(--text-title-lg)',
            fontWeight: 400,
            margin: 0,
            color: 'var(--color-ink)',
            letterSpacing: '-0.02em',
          }}
        >
          System Configuration &amp; Parameter Vault
        </h2>
        <Badge variant={isAdmin ? 'profit' : 'neutral'} size="sm">
          ROLE: {(userRole || 'VIEWER').toUpperCase()}
        </Badge>
        {hasChanges && (
          <Badge variant="warn" size="sm">
            UNSAVED CHANGES
          </Badge>
        )}
      </div>
      <p style={{ fontSize: '12px', color: 'var(--color-text-muted)', margin: '4px 0 0 0', fontFamily: 'var(--font-precision)' }}>
        Real-time validation against TradingAgentConfig schema with automated backup (.bak) & hot-reload.
      </p>
    </div>

    <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
      <button
        onClick={onReset}
        disabled={!hasChanges || saving}
        className="typewriter-btn"
        style={{
          display: 'flex',
          alignItems: 'center',
          gap: '6px',
          padding: '6px 14px',
          background: 'transparent',
          border: '1px solid var(--color-border)',
          borderRadius: '2px',
          color: hasChanges ? 'var(--color-ink)' : 'var(--color-ink-muted)',
          cursor: hasChanges ? 'pointer' : 'not-allowed',
          fontSize: '11px',
          textTransform: 'uppercase',
          letterSpacing: '0.04em',
          fontFamily: 'var(--font-precision)',
        }}
      >
        <RotateCcw size={12} />
        Reset Changes
      </button>

      <button
        onClick={onOpenDiffModal}
        disabled={!hasChanges || !isAdmin || saving}
        className="typewriter-btn"
        style={{
          display: 'flex',
          alignItems: 'center',
          gap: '6px',
          padding: '6px 16px',
          background: hasChanges && isAdmin ? 'var(--color-brass)' : 'var(--color-surface)',
          border: '1px solid var(--color-border)',
          borderRadius: '2px',
          color: hasChanges && isAdmin ? 'var(--color-paper-dark)' : 'var(--color-ink-muted)',
          fontWeight: 700,
          fontSize: '11px',
          cursor: hasChanges && isAdmin ? 'pointer' : 'not-allowed',
          textTransform: 'uppercase',
          letterSpacing: '0.04em',
          fontFamily: 'var(--font-precision)',
        }}
      >
        <Save size={12} />
        {saving ? 'Saving...' : 'Review & Save'}
      </button>
    </div>
  </div>
);
