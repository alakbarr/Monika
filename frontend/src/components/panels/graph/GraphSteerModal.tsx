import React from 'react';
import { Loader2, Send, X } from 'lucide-react';

interface GraphSteerModalProps {
  isOpen: boolean;
  onClose: () => void;
  steerMessage: string;
  setSteerMessage: (v: string) => void;
  steerMode: string;
  setSteerMode: (v: string) => void;
  steerSymbols: string;
  setSteerSymbols: (v: string) => void;
  steerLoading: boolean;
  onSend: () => void;
}

export const GraphSteerModal: React.FC<GraphSteerModalProps> = ({
  isOpen,
  onClose,
  steerMessage,
  setSteerMessage,
  steerMode,
  setSteerMode,
  steerSymbols,
  setSteerSymbols,
  steerLoading,
  onSend,
}) => {
  if (!isOpen) return null;
  return (
    <div className="retro-modal-scrim" style={{ zIndex: 10000, padding: '16px' }} onClick={onClose}>
      <div
        role="dialog"
        aria-modal="true"
        className="ws-surface"
        style={{
          width: '540px',
          maxWidth: '92vw',
          borderRadius: '14px',
          boxShadow: 'var(--shadow-modal)',
          display: 'flex',
          flexDirection: 'column',
        }}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="ws-section-head" style={{ padding: '14px 18px' }}>
          <div>
            <div style={{ fontFamily: 'var(--font-mono)', fontSize: '10.5px', fontWeight: 600, color: 'var(--color-ink-muted)', letterSpacing: '0.06em' }}>
              OPERATOR OVERRIDE
            </div>
            <div style={{ fontFamily: 'var(--font-display)', fontSize: '19px', fontWeight: 600, color: 'var(--color-ink)', marginTop: '2px' }}>
              Steer Pipeline Directive
            </div>
          </div>
          <button type="button" onClick={onClose} className="ws-icon-btn" aria-label="Close">
            <X size={15} />
          </button>
        </div>

        <div className="ws-section-body" style={{ padding: '16px 18px', display: 'flex', flexDirection: 'column', gap: '14px' }}>
          <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
            <label style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', fontWeight: 600, color: 'var(--color-ink-muted)' }}>
              DIRECTIVE INSTRUCTION / MESSAGE
            </label>
            <textarea
              className="ws-field-control ws-field-control--full"
              value={steerMessage}
              onChange={(e) => setSteerMessage(e.target.value)}
              placeholder="e.g. Prioritize risk containment on EURUSD. Invalidate bullish confluence if DXY breaks above 104.50."
              rows={4}
              style={{ resize: 'vertical' }}
            />
          </div>

          <div className="ws-sys-kpi-2x2" style={{ gap: '12px' }}>
            <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
              <label style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', fontWeight: 600, color: 'var(--color-ink-muted)' }}>
                DELIVERY MODE
              </label>
              <select
                className="ws-field-control ws-field-control--full"
                value={steerMode}
                onChange={(e) => setSteerMode(e.target.value)}
              >
                <option value="steer">steer (Cycle State Injection)</option>
                <option value="follow_up">follow_up (Direct Agent Follow-up)</option>
              </select>
            </div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
              <label style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', fontWeight: 600, color: 'var(--color-ink-muted)' }}>
                SYMBOLS (OPTIONAL COMMA-SEP)
              </label>
              <input
                type="text"
                className="ws-field-control ws-field-control--full"
                value={steerSymbols}
                onChange={(e) => setSteerSymbols(e.target.value)}
                placeholder="EURUSD, XAUUSD"
              />
            </div>
          </div>

          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '10px', marginTop: '4px' }}>
            <button type="button" onClick={onClose} className="ws-btn-subtle">
              CANCEL
            </button>
            <button type="button" onClick={onSend} disabled={steerLoading || !steerMessage.trim()} className="ws-btn-primary">
              {steerLoading ? <Loader2 size={13} style={{ animation: 'spin 1s linear infinite' }} /> : <Send size={13} />}
              <span>DISPATCH STEER</span>
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};
