import React from 'react';
import { SlidersHorizontal, X } from 'lucide-react';

export interface DiffItem {
  path: string;
  oldVal: unknown;
  newVal: unknown;
}

interface ConfigDiffModalProps {
  isOpen: boolean;
  onClose: () => void;
  onConfirm: () => void;
  saving: boolean;
  diffItems: DiffItem[];
  targetConfig: Record<string, unknown>;
}

export const ConfigDiffModal: React.FC<ConfigDiffModalProps> = ({
  isOpen,
  onClose,
  onConfirm,
  saving,
  diffItems,
  targetConfig,
}) => {
  React.useEffect(() => {
    if (!isOpen) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !saving) {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isOpen, saving, onClose]);

  if (!isOpen) return null;

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="config-diff-title"
      onClick={(e) => {
        if (e.target === e.currentTarget && !saving) {
          onClose();
        }
      }}
      style={{
        position: 'fixed',
        inset: 0,
        background: 'rgba(0, 0, 0, 0.55)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        zIndex: 10000,
        padding: '20px',
      }}
    >
      <div
        className="ws-surface"
        style={{
          width: '100%',
          maxWidth: '680px',
          maxHeight: '85vh',
          display: 'flex',
          flexDirection: 'column',
          boxShadow: 'var(--shadow-modal)',
        }}
      >
        <div id="config-diff-title" className="ws-section-head" style={{ flexShrink: 0 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <SlidersHorizontal size={16} color="var(--color-warn)" />
            <h3 style={{ margin: 0, fontSize: '13.5px', fontWeight: 700, color: 'var(--color-ink)' }}>
              Confirm Configuration Changes &amp; Hot-Reload
            </h3>
          </div>
          <button
            type="button"
            className="ws-icon-btn"
            aria-label="Close configuration diff modal"
            onClick={onClose}
            style={{ borderColor: 'transparent', background: 'transparent' }}
          >
            <X size={16} />
          </button>
        </div>

        <div
          data-testid="config-diff-scroll-body"
          style={{
            flex: 1,
            minHeight: 0,
            overflowY: 'auto',
            padding: '16px 20px',
          }}
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '8px' }}>
              <p style={{ fontSize: '12px', color: 'var(--color-ink-muted)', margin: 0 }}>
                Applying these changes creates a timestamped <code>.bak</code> backup and hot-reloads active RiskGates.
              </p>
              <span className={`ws-pill ${diffItems.length > 0 ? 'ws-pill--warn' : ''}`} style={{ fontFamily: 'var(--font-mono)' }}>
                {diffItems.length} FIELD(S) CHANGED
              </span>
            </div>

            {diffItems.length > 0 ? (
              <div
                style={{
                  background: 'var(--color-well)',
                  border: '1px solid var(--color-rule-soft)',
                  borderRadius: '10px',
                  maxHeight: '260px',
                  overflowY: 'auto',
                }}
              >
                <table className="ws-clean-table" style={{ fontSize: '11.5px' }}>
                  <thead>
                    <tr>
                      <th style={{ textAlign: 'left' }}>Config Path</th>
                      <th style={{ textAlign: 'left', color: 'var(--color-loss)' }}>Current Value</th>
                      <th style={{ textAlign: 'left', color: 'var(--color-gain)' }}>New Value</th>
                    </tr>
                  </thead>
                  <tbody>
                    {diffItems.map((item) => (
                      <tr key={item.path}>
                        <td style={{ fontFamily: 'var(--font-mono)', fontWeight: 600 }}>{item.path}</td>
                        <td style={{ fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)', textDecoration: 'line-through' }}>
                          {item.oldVal === undefined ? '—' : JSON.stringify(item.oldVal)}
                        </td>
                        <td style={{ fontFamily: 'var(--font-mono)', color: 'var(--color-gain)', fontWeight: 700 }}>
                          {item.newVal === undefined ? '—' : JSON.stringify(item.newVal)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <div style={{ padding: '16px', textAlign: 'center', color: 'var(--color-ink-muted)', fontSize: '12px' }}>
                No structural differences detected from original configuration.
              </div>
            )}

            <details style={{ marginTop: '4px' }}>
              <summary style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)', cursor: 'pointer' }}>
                View Full Target JSON Payload Preview
              </summary>
              <div
                style={{
                  marginTop: '6px',
                  background: 'var(--color-well)',
                  border: '1px solid var(--color-rule-soft)',
                  borderRadius: '8px',
                  padding: '10px',
                  fontFamily: 'var(--font-mono)',
                  fontSize: '11px',
                  maxHeight: '160px',
                  overflowY: 'auto',
                  color: 'var(--color-ink)',
                }}
              >
                <pre style={{ margin: 0, whiteSpace: 'pre-wrap' }}>
                  {JSON.stringify(targetConfig, null, 2)}
                </pre>
              </div>
            </details>
          </div>
        </div>

        <div
          style={{
            padding: '12px 20px',
            borderTop: '1px solid var(--color-rule-soft)',
            display: 'flex',
            justifyContent: 'flex-end',
            gap: '8px',
            flexShrink: 0,
            background: 'var(--color-canvas)',
          }}
        >
          <button type="button" onClick={onClose} className="ws-btn-subtle">
            Cancel
          </button>
          <button type="button" onClick={onConfirm} disabled={saving} className="ws-btn-primary">
            {saving ? 'Writing...' : 'Confirm & Hot-Reload'}
          </button>
        </div>
      </div>
    </div>
  );
};
