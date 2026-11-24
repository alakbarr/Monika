import React from 'react';
import { ConfirmModal } from '../../ui/ConfirmModal';
import { fmt } from '../../../lib/formatters';
import type { PositionItem as Position } from '../../../types/openapi';

interface PositionModalsProps {
  editingPos: Position | null;
  editSl: string;
  setEditSl: (v: string) => void;
  editTp: string;
  setEditTp: (v: string) => void;
  isModifying: boolean;
  onConfirmModify: (pos: Position) => void;
  onCancelModify: () => void;
  closingPos: Position | null;
  closePercentage: number;
  setClosePercentage: (v: number) => void;
  closeVolume: string;
  setCloseVolume: (v: string) => void;
  isClosing: boolean;
  onConfirmClose: (pos: Position) => void;
  onCancelClose: () => void;
  openPositions: Position[];
  batchCloseConfirmOpen: boolean;
  isBatchClosing: boolean;
  onConfirmBatchClose: () => void;
  onCancelBatchClose: () => void;
}

export const PositionModals: React.FC<PositionModalsProps> = ({
  editingPos,
  editSl,
  setEditSl,
  editTp,
  setEditTp,
  isModifying,
  onConfirmModify,
  onCancelModify,
  closingPos,
  closePercentage,
  setClosePercentage,
  closeVolume,
  setCloseVolume,
  isClosing,
  onConfirmClose,
  onCancelClose,
  openPositions,
  batchCloseConfirmOpen,
  isBatchClosing,
  onConfirmBatchClose,
  onCancelBatchClose,
}) => (
  <>
    {editingPos && (
      <ConfirmModal
        isOpen={true}
        title="MODIFY POSITION SL / TP"
        actionSummary={`MODIFY: ${editingPos.symbol} (#${editingPos.mt5_ticket || editingPos.id})`}
        details={
          <div style={{ display: 'flex', flexDirection: 'column', gap: '10px', fontSize: '12px' }}>
            <div><strong>Symbol:</strong> {editingPos.symbol} ({editingPos.direction.toUpperCase()})</div>
            <div><strong>Entry:</strong> {fmt.price(editingPos.entry_price, editingPos.symbol)}</div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
              <label style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', fontWeight: 600 }}>STOP LOSS (SL):</label>
              <input
                type="number"
                step="any"
                value={editSl}
                onChange={(e) => setEditSl(e.target.value)}
                placeholder="Leave empty or set 0 to remove"
                style={{ padding: '6px 8px', fontFamily: 'var(--font-mono)', fontSize: '12px', border: '1px solid var(--color-border)', borderRadius: '2px', background: 'var(--color-surface-well)', color: 'var(--color-ink)' }}
              />
            </div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
              <label style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', fontWeight: 600 }}>TAKE PROFIT (TP):</label>
              <input
                type="number"
                step="any"
                value={editTp}
                onChange={(e) => setEditTp(e.target.value)}
                placeholder="Leave empty or set 0 to remove"
                style={{ padding: '6px 8px', fontFamily: 'var(--font-mono)', fontSize: '12px', border: '1px solid var(--color-border)', borderRadius: '2px', background: 'var(--color-surface-well)', color: 'var(--color-ink)' }}
              />
            </div>
          </div>
        }
        confirmLabel={isModifying ? 'UPDATING…' : 'UPDATE SL/TP'}
        cancelLabel="CANCEL"
        danger={false}
        onConfirm={() => onConfirmModify(editingPos)}
        onCancel={onCancelModify}
      />
    )}

    {closingPos && (
      <ConfirmModal
        isOpen={true}
        title={closePercentage < 100 ? `PARTIAL CLOSE (${closePercentage}%)` : 'CLOSE POSITION ORDER'}
        actionSummary={`CLOSE: ${closingPos.symbol} (${closingPos.direction.toUpperCase()})`}
        details={
          <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', fontSize: '12px' }}>
            <div><strong>Ticket:</strong> #{closingPos.mt5_ticket || closingPos.id}</div>
            <div><strong>Total Open Volume:</strong> {fmt.lots(closingPos.volume)} lots</div>
            <div><strong>Entry:</strong> {fmt.price(closingPos.entry_price, closingPos.symbol)}</div>
            <div><strong>Current Floating P&amp;L:</strong> {closingPos.pnl !== null ? fmt.usd(closingPos.pnl) : '—'}</div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px', margin: '4px 0' }}>
              <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', fontWeight: 600 }}>PORTION:</span>
              {[25, 50, 100].map((pct) => (
                <button
                  key={pct}
                  type="button"
                  onClick={() => {
                    setClosePercentage(pct);
                    setCloseVolume(((closingPos.volume * pct) / 100).toFixed(2));
                  }}
                  style={{
                    padding: '3px 8px',
                    fontSize: '11px',
                    fontFamily: 'var(--font-mono)',
                    fontWeight: closePercentage === pct ? 600 : 500,
                    background: closePercentage === pct ? 'var(--color-ink)' : 'transparent',
                    color: closePercentage === pct ? 'var(--color-surface)' : 'var(--color-ink)',
                    border: '1px solid var(--color-border)',
                    borderRadius: '2px',
                    cursor: 'pointer',
                  }}
                >
                  {pct}%
                </button>
              ))}
            </div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
              <label style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', fontWeight: 600 }}>VOLUME TO CLOSE (LOTS):</label>
              <input
                type="number"
                step="0.01"
                min="0.01"
                max={closingPos.volume}
                value={closeVolume}
                onChange={(e) => setCloseVolume(e.target.value)}
                style={{ padding: '6px 8px', fontFamily: 'var(--font-mono)', fontSize: '12px', border: '1px solid var(--color-border)', borderRadius: '2px', background: 'var(--color-surface-well)', color: 'var(--color-ink)' }}
              />
            </div>
            <p style={{ margin: '4px 0 0', color: 'var(--color-loss)', fontSize: '11px' }}>
              {closePercentage < 100
                ? `Submitting partial liquidation order for ${closeVolume || ((closingPos.volume * closePercentage) / 100).toFixed(2)} lots to MT5.`
                : 'This will submit a market close order to MT5 and liquidate this ticket immediately.'}
            </p>
          </div>
        }
        confirmLabel={isClosing ? 'CLOSING…' : closePercentage < 100 ? `CLOSE ${closePercentage}%` : 'CONFIRM CLOSE'}
        cancelLabel="KEEP OPEN"
        danger={true}
        onConfirm={() => onConfirmClose(closingPos)}
        onCancel={onCancelClose}
      />
    )}

    <ConfirmModal
      isOpen={batchCloseConfirmOpen}
      title="EMERGENCY CLOSE ALL POSITIONS"
      actionSummary={`LIQUIDATE ALL ${openPositions.length} ACTIVE POSITIONS NOW`}
      details={
        <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', fontSize: '12px' }}>
          <p style={{ margin: 0, color: 'var(--color-loss)', fontWeight: 600 }}>
            Are you sure you want to execute a batch market liquidation on all {openPositions.length} open tickets?
          </p>
          <div style={{ background: 'var(--color-surface-well)', padding: '8px', border: '1px solid var(--color-border)', maxHeight: '120px', overflowY: 'auto' }}>
            {openPositions.map((p) => (
              <div key={p.id} style={{ display: 'flex', justifyContent: 'space-between', fontSize: '11px', fontFamily: 'var(--font-mono)', padding: '2px 0' }}>
                <span>#{p.mt5_ticket || p.id} {p.symbol} ({p.direction.toUpperCase()}) {p.volume}L</span>
                <span className="tabular-nums">{p.pnl !== null && p.pnl !== undefined ? fmt.usd(p.pnl) : '—'}</span>
              </div>
            ))}
          </div>
          <p style={{ margin: 0, fontSize: '11px', color: 'var(--color-ink-soft)' }}>
            This action calls the broker liquidation gateway to cleanly close all positions.
          </p>
        </div>
      }
      confirmLabel={isBatchClosing ? 'LIQUIDATING…' : 'CONFIRM EMERGENCY CLOSE ALL'}
      cancelLabel="ABORT"
      danger={true}
      onConfirm={onConfirmBatchClose}
      onCancel={onCancelBatchClose}
    />
  </>
);
