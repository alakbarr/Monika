import React, { useCallback, useEffect, useRef } from 'react';
import { OrderTicketForm } from './OrderTicketForm';
import { X } from 'lucide-react';

interface ManualOrderDrawerProps {
  isOpen: boolean;
  onClose: () => void;
  initialSymbol?: string;
  onOrderSuccess?: () => void;
}

export const ManualOrderDrawer: React.FC<ManualOrderDrawerProps> = ({
  isOpen,
  onClose,
  initialSymbol = 'EURUSD',
  onOrderSuccess,
}) => {
  const closeTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    return () => {
      if (closeTimerRef.current) clearTimeout(closeTimerRef.current);
    };
  }, []);

  useEffect(() => {
    if (!isOpen) return;
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', handleKey);
    return () => window.removeEventListener('keydown', handleKey);
  }, [isOpen, onClose]);

  const handleSuccess = useCallback(() => {
    onOrderSuccess?.();
    if (closeTimerRef.current) clearTimeout(closeTimerRef.current);
    closeTimerRef.current = setTimeout(() => {
      onClose();
    }, 1500);
  }, [onClose, onOrderSuccess]);

  if (!isOpen) return null;

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Manual Order Ticket"
      className="editorial-modal-scrim"
      style={{
        zIndex: 9999,
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: '16px',
      }}
      onClick={onClose}
    >
      <div
        className="editorial-dialog-surface"
        style={{
          width: '100%',
          maxWidth: '490px',
          padding: '22px',
          display: 'flex',
          flexDirection: 'column',
          gap: '16px',
          position: 'relative',
          maxHeight: '92vh',
          overflowY: 'auto',
        }}
        onClick={(e) => e.stopPropagation()}
      >
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            borderBottom: '1px solid var(--color-rule)',
            paddingBottom: '10px',
          }}
        >
          <div>
            <span className="editorial-kicker">DESK EXECUTION TICKET</span>
            <h2
              style={{
                fontFamily: 'var(--font-display)',
                fontSize: 'var(--text-title-md)',
                fontWeight: 400,
                color: 'var(--color-ink)',
                margin: 0,
              }}
            >
              Manual Order Ticket
            </h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close order drawer"
            style={{
              background: 'none',
              border: 'none',
              color: 'var(--color-ink-muted)',
              cursor: 'pointer',
              padding: '4px',
            }}
          >
            <X size={18} />
          </button>
        </div>

        <OrderTicketForm
          initialSymbol={initialSymbol}
          isOpen={isOpen}
          variant="drawer"
          onCancel={onClose}
          onOrderSuccess={handleSuccess}
        />
      </div>
    </div>
  );
};
