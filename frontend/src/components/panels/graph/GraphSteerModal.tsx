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
    <div className="retro-modal-scrim" style={{ zIndex: 1000 }} onClick={onClose}>
      <div
        className="editorial-section swiss-crosshair"
        style={{
          background: 'var(--color-paper-raised)',
          border: '1px solid var(--color-rule-strong)',
          width: '520px',
          maxWidth: '90vw',
          padding: '20px',
          display: 'flex',
          flexDirection: 'column',
          gap: '16px',
        }}
        onClick={(e) => e.stopPropagation()}
      >
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', borderBottom: '1px solid var(--color-rule)', paddingBottom: '12px' }}>
          <div>
            <div className="editorial-kicker">OPERATOR OVERRIDE</div>
            <div style={{ fontFamily: 'var(--font-display)', fontSize: '20px', color: 'var(--color-ink)', marginTop: '2px' }}>
              Steer Pipeline Directive
            </div>
          </div>
          <button onClick={onClose} className="editorial-btn editorial-btn--ghost" style={{ padding: '4px 8px' }}>
            <X size={16} />
          </button>
        </div>

        <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
          <label className="editorial-kicker">DIRECTIVE INSTRUCTION / MESSAGE</label>
          <textarea
            value={steerMessage}
            onChange={(e) => setSteerMessage(e.target.value)}
            placeholder="e.g. Prioritize risk containment on EURUSD. Invalidate bullish confluence if DXY breaks above 104.50."
            rows={4}
            style={{ width: '100%', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', padding: '10px', color: 'var(--color-ink)', fontSize: '12px', fontFamily: 'var(--font-precision)', resize: 'vertical', outline: 'none' }}
          />
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '12px' }}>
          <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
            <label className="editorial-kicker">DELIVERY MODE</label>
            <select
              value={steerMode}
              onChange={(e) => setSteerMode(e.target.value)}
              style={{ background: 'var(--color-paper)', border: '1px solid var(--color-rule)', padding: '8px', color: 'var(--color-ink)', fontSize: '12px', fontFamily: 'var(--font-precision)', outline: 'none' }}
            >
              <option value="steer">steer (Cycle State Injection)</option>
              <option value="follow_up">follow_up (Direct Agent Follow-up)</option>
            </select>
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
            <label className="editorial-kicker">SYMBOLS (OPTIONAL COMMA-SEP)</label>
            <input
              type="text"
              value={steerSymbols}
              onChange={(e) => setSteerSymbols(e.target.value)}
              placeholder="EURUSD, XAUUSD"
              style={{ background: 'var(--color-paper)', border: '1px solid var(--color-rule)', padding: '8px 10px', color: 'var(--color-ink)', fontSize: '12px', fontFamily: 'var(--font-precision)', outline: 'none' }}
            />
          </div>
        </div>

        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '10px', marginTop: '8px' }}>
          <button onClick={onClose} className="editorial-btn editorial-btn--ghost">CANCEL</button>
          <button onClick={onSend} disabled={steerLoading || !steerMessage.trim()} className="editorial-btn editorial-btn--accent">
            {steerLoading ? <Loader2 size={13} style={{ animation: 'spin 1s linear infinite' }} /> : <Send size={13} />}
            <span>DISPATCH STEER</span>
          </button>
        </div>
      </div>
    </div>
  );
};
