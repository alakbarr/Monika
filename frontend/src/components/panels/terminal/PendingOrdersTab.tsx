import React, { useState } from 'react';
import { EmptyState } from '../../ui/EmptyState';
import { api } from '../../../lib/api';
import { fmt } from '../../../lib/formatters';
import type { PendingOrderItem } from '../../../types/openapi';
import { Edit2, RefreshCw, XCircle } from 'lucide-react';

interface PendingOrdersTabProps {
  orders: PendingOrderItem[];
  loading: boolean;
  onRefresh: () => Promise<void> | void;
}

const inputStyle: React.CSSProperties = {
  width: '100%',
  height: '30px',
  padding: '0 9px',
  background: 'var(--color-canvas)',
  border: '1px solid var(--color-rule-soft)',
  borderRadius: '8px',
  color: 'var(--color-ink)',
  fontFamily: 'var(--font-mono)',
  fontSize: '12px',
  boxSizing: 'border-box',
};

export const PendingOrdersTab: React.FC<PendingOrdersTabProps> = ({
  orders,
  loading,
  onRefresh,
}) => {
  const [editingOrder, setEditingOrder] = useState<PendingOrderItem | null>(null);
  const [editTrigger, setEditTrigger] = useState('');
  const [editSl, setEditSl] = useState('');
  const [editTp, setEditTp] = useState('');
  const [editExpiration, setEditExpiration] = useState('');
  const [clearExp, setClearExp] = useState(false);
  const [busyTicket, setBusyTicket] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null);

  const openModify = (order: PendingOrderItem) => {
    setEditingOrder(order);
    setEditTrigger(String(order.trigger_price));
    setEditSl(order.sl != null ? String(order.sl) : '');
    setEditTp(order.tp != null ? String(order.tp) : '');
    setEditExpiration(order.expiration_utc ? order.expiration_utc.slice(0, 16) : '');
    setClearExp(false);
    setFeedback(null);
  };

  const handleConfirmModify = async (e: React.FormEvent) => {
    e.preventDefault();
    const ticket = editingOrder?.ticket as number;
    setBusyTicket(String(ticket));
    setFeedback(null);
    try {
      const triggerVal = editTrigger.trim() === '' ? undefined : Number(editTrigger);
      const slVal = editSl.trim() === '' ? undefined : Number(editSl);
      const tpVal = editTp.trim() === '' ? undefined : Number(editTp);
      const expIso =
        !clearExp && editExpiration.trim() !== ''
          ? new Date(`${editExpiration.trim()}Z`).toISOString()
          : undefined;
      const res = await api.modifyPendingOrder(ticket, {
        trigger_price: triggerVal !== undefined && !Number.isNaN(triggerVal) ? triggerVal : undefined,
        sl: slVal !== undefined && !Number.isNaN(slVal) ? slVal : undefined,
        tp: tpVal !== undefined && !Number.isNaN(tpVal) ? tpVal : undefined,
        expiration_utc: expIso,
        clear_expiration: clearExp || undefined,
      });
      setFeedback({
        kind: 'ok',
        text: res.message || `Updated pending order #${ticket}.`,
      });
      setEditingOrder(null);
      await onRefresh();
    } catch (err) {
      setFeedback({
        kind: 'err',
        text: err instanceof Error ? err.message : 'Failed to modify pending order.',
      });
    } finally {
      setBusyTicket(null);
    }
  };

  const handleCancelOrder = async (ticket: number) => {
    setBusyTicket(String(ticket));
    setFeedback(null);
    try {
      const res = await api.cancelPendingOrder(ticket, 'Manual cancellation via Terminal');
      setFeedback({
        kind: 'ok',
        text: res.message || `Cancelled pending order #${ticket}.`,
      });
      await onRefresh();
    } catch (err) {
      setFeedback({
        kind: 'err',
        text: err instanceof Error ? err.message : 'Failed to cancel pending order.',
      });
    } finally {
      setBusyTicket(null);
    }
  };

  return (
    <div className="ws-surface">
      <div className="ws-section-head">
        <div className="ws-toolbar-group">
          <span className="ws-section-title">Active Pending Limit / Stop Orders</span>
          <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>
            {orders.length}
          </span>
        </div>
        <button
          type="button"
          className="ws-icon-btn"
          disabled={loading}
          onClick={() => void onRefresh()}
          aria-label={loading ? 'Refreshing pending orders' : 'Refresh pending orders'}
          title="Refresh pending orders"
        >
          <RefreshCw size={13} className={loading ? 'animate-spin' : ''} />
        </button>
      </div>

      {feedback && (
        <div
          role="status"
          style={{
            margin: '12px 16px 0',
            padding: '8px 12px',
            borderRadius: '8px',
            border: `1px solid ${feedback.kind === 'ok' ? 'var(--color-gain-border)' : 'var(--color-loss-border)'}`,
            color: feedback.kind === 'ok' ? 'var(--color-gain)' : 'var(--color-loss)',
            background: feedback.kind === 'ok' ? 'var(--color-gain-bg)' : 'var(--color-loss-bg)',
            fontSize: '12px',
          }}
        >
          {feedback.text}
        </div>
      )}

      {editingOrder && (
        <form
          onSubmit={handleConfirmModify}
          className="ws-mini-card"
          style={{
            margin: '14px 16px',
            borderColor: 'var(--color-rule-strong)',
            display: 'flex',
            flexDirection: 'column',
            gap: '10px',
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px' }}>
            <strong style={{ fontSize: '12px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink)' }}>
              MODIFY PENDING #{editingOrder.ticket} — {editingOrder.symbol} ({editingOrder.order_type.toUpperCase()})
            </strong>
            <button type="button" className="ws-btn-subtle" onClick={() => setEditingOrder(null)}>
              Close
            </button>
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: '8px' }}>
            <label style={{ fontSize: '11px' }}>
              <span style={{ display: 'block', color: 'var(--color-ink-muted)', marginBottom: '4px' }}>Trigger Price</span>
              <input
                type="number"
                step="0.00001"
                aria-label="Modify Trigger Price"
                value={editTrigger}
                onChange={(e) => setEditTrigger(e.target.value)}
                style={inputStyle}
              />
            </label>
            <label style={{ fontSize: '11px' }}>
              <span style={{ display: 'block', color: 'var(--color-ink-muted)', marginBottom: '4px' }}>Stop Loss</span>
              <input
                type="number"
                step="0.00001"
                aria-label="Modify Stop Loss"
                value={editSl}
                onChange={(e) => setEditSl(e.target.value)}
                style={inputStyle}
              />
            </label>
            <label style={{ fontSize: '11px' }}>
              <span style={{ display: 'block', color: 'var(--color-ink-muted)', marginBottom: '4px' }}>Take Profit</span>
              <input
                type="number"
                step="0.00001"
                aria-label="Modify Take Profit"
                value={editTp}
                onChange={(e) => setEditTp(e.target.value)}
                style={inputStyle}
              />
            </label>
            <label style={{ fontSize: '11px' }}>
              <span style={{ display: 'block', color: 'var(--color-ink-muted)', marginBottom: '4px' }}>Expiration UTC</span>
              <input
                type="datetime-local"
                aria-label="Modify Expiration UTC"
                disabled={clearExp}
                value={editExpiration}
                onChange={(e) => setEditExpiration(e.target.value)}
                style={inputStyle}
              />
            </label>
          </div>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '8px' }}>
            <label className="ws-switch" style={{ fontSize: '11.5px' }}>
              <input type="checkbox" checked={clearExp} onChange={(e) => setClearExp(e.target.checked)} />
              <span className="ws-switch-track" />
              <span>Clear GTD Expiration (GTC)</span>
            </label>
            <button
              type="submit"
              disabled={busyTicket !== null}
              style={{
                height: '30px',
                padding: '0 14px',
                borderRadius: '8px',
                border: 'none',
                background: 'var(--color-ink)',
                color: 'var(--color-on-inverted)',
                fontFamily: 'var(--font-sans)',
                fontSize: '11.5px',
                fontWeight: 600,
                cursor: busyTicket !== null ? 'not-allowed' : 'pointer',
                opacity: busyTicket !== null ? 0.5 : 1,
              }}
            >
              {busyTicket ? 'SAVING...' : 'SAVE & RE-VALIDATE'}
            </button>
          </div>
        </form>
      )}

      {orders.length === 0 ? (
        <EmptyState
          title="No active pending orders"
          message="Limit and Stop orders will appear here after RiskGate approval until filled, expired, or cancelled."
        />
      ) : (
        <div style={{ overflowX: 'auto' }}>
          <table className="ws-clean-table">
            <thead>
              <tr>
                <th scope="col" style={{ textAlign: 'left' }}>Ticket</th>
                <th scope="col" style={{ textAlign: 'left' }}>Instrument</th>
                <th scope="col" style={{ textAlign: 'left' }}>Type</th>
                <th scope="col" style={{ textAlign: 'right' }}>Lots</th>
                <th scope="col" style={{ textAlign: 'right' }}>Trigger</th>
                <th scope="col" style={{ textAlign: 'right' }}>SL / TP</th>
                <th scope="col" style={{ textAlign: 'left' }}>GTD / Status</th>
                <th scope="col" style={{ textAlign: 'right' }}>Actions</th>
              </tr>
            </thead>
            <tbody>
              {orders.map((ord) => {
                const hasTicket = ord.ticket != null;
                const isBusy = busyTicket === String(ord.ticket);
                return (
                  <tr key={ord.id}>
                    <td style={{ fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                      {ord.ticket ?? '—'}
                    </td>
                    <td>
                      <div style={{ display: 'inline-flex', alignItems: 'center', gap: '6px' }}>
                        <strong style={{ fontFamily: 'var(--font-mono)' }}>{ord.symbol}</strong>
                        <span className={`ws-pill ${ord.is_paper ? 'ws-pill--warn' : 'ws-pill--info'}`} style={{ fontSize: '10px', padding: '1px 6px' }}>
                          {ord.is_paper ? 'PAPER' : 'LIVE'}
                        </span>
                      </div>
                    </td>
                    <td>
                      <span className={`ws-pill ${ord.direction.toUpperCase() === 'BUY' ? 'ws-pill--gain' : 'ws-pill--loss'}`}>
                        {ord.order_type.toUpperCase()}
                      </span>
                    </td>
                    <td className="tabular-nums" style={{ textAlign: 'right', fontFamily: 'var(--font-mono)' }}>
                      {ord.volume}
                    </td>
                    <td className="tabular-nums" style={{ textAlign: 'right', fontFamily: 'var(--font-mono)' }}>
                      {fmt.price(ord.trigger_price, ord.symbol)}
                    </td>
                    <td className="tabular-nums" style={{ textAlign: 'right', fontFamily: 'var(--font-mono)', fontSize: '11.5px' }}>
                      <span style={{ color: 'var(--color-loss)' }}>{fmt.price(ord.sl, ord.symbol)}</span>
                      {' / '}
                      <span style={{ color: 'var(--color-gain)' }}>{fmt.price(ord.tp, ord.symbol)}</span>
                    </td>
                    <td style={{ fontSize: '11.5px', fontFamily: 'var(--font-mono)' }}>
                      <div>{ord.status.toUpperCase()}</div>
                      <div style={{ color: 'var(--color-ink-muted)', fontSize: '11px' }}>
                        {ord.expiration_utc ? new Date(ord.expiration_utc).toISOString().slice(0, 16) : 'GTC'}
                      </div>
                    </td>
                    <td style={{ textAlign: 'right' }}>
                      <div style={{ display: 'inline-flex', gap: '6px' }}>
                        <button
                          type="button"
                          className="ws-btn-subtle"
                          disabled={!hasTicket || isBusy}
                          onClick={() => openModify(ord)}
                        >
                          <Edit2 size={11} /> MODIFY
                        </button>
                        <button
                          type="button"
                          className="ws-btn-subtle"
                          disabled={!hasTicket || isBusy}
                          onClick={() => void handleCancelOrder(ord.ticket as number)}
                          style={{
                            borderColor: 'var(--color-loss-border)',
                            background: 'var(--color-loss-bg)',
                            color: 'var(--color-loss)',
                          }}
                        >
                          <XCircle size={11} /> CANCEL
                        </button>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
};
