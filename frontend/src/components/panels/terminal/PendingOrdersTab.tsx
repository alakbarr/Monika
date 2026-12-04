import React, { useState } from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import { TypewriterButton } from '../../ui/TypewriterButton';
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
    <Card
      header={
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <span>ACTIVE PENDING LIMIT / STOP ORDERS ({orders.length})</span>
          <TypewriterButton
            size="sm"
            variant="secondary"
            disabled={loading}
            onClick={() => void onRefresh()}
          >
            <RefreshCw size={12} /> {loading ? 'LOADING...' : 'REFRESH'}
          </TypewriterButton>
        </div>
      }
    >
      {feedback && (
        <div
          role="status"
          style={{
            marginBottom: '12px',
            padding: '8px 12px',
            borderRadius: '2px',
            border: `1px solid ${feedback.kind === 'ok' ? 'var(--color-profit)' : 'var(--color-loss)'}`,
            color: feedback.kind === 'ok' ? 'var(--color-profit)' : 'var(--color-loss)',
            background: feedback.kind === 'ok' ? 'var(--color-profit-bg)' : 'var(--color-loss-bg)',
            fontSize: '12px',
          }}
        >
          {feedback.text}
        </div>
      )}

      {editingOrder && (
        <form
          onSubmit={handleConfirmModify}
          style={{
            marginBottom: '16px',
            padding: '12px',
            background: 'var(--color-paper-sunken)',
            border: '1px solid var(--color-brass)',
            borderRadius: '2px',
            display: 'flex',
            flexDirection: 'column',
            gap: '10px',
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <strong style={{ fontSize: '12px', fontFamily: 'var(--font-precision)' }}>
              MODIFY PENDING #{editingOrder.ticket} — {editingOrder.symbol} ({editingOrder.order_type.toUpperCase()})
            </strong>
            <TypewriterButton type="button" size="sm" variant="secondary" onClick={() => setEditingOrder(null)}>
              CLOSE
            </TypewriterButton>
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: '8px' }}>
            <label style={{ fontSize: '11px' }}>
              <span style={{ display: 'block', color: 'var(--color-ink-muted)', marginBottom: '3px' }}>TRIGGER PRICE</span>
              <input
                type="number"
                step="0.00001"
                aria-label="Modify Trigger Price"
                value={editTrigger}
                onChange={(e) => setEditTrigger(e.target.value)}
                style={{ width: '100%', padding: '5px 8px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)' }}
              />
            </label>
            <label style={{ fontSize: '11px' }}>
              <span style={{ display: 'block', color: 'var(--color-ink-muted)', marginBottom: '3px' }}>STOP LOSS</span>
              <input
                type="number"
                step="0.00001"
                aria-label="Modify Stop Loss"
                value={editSl}
                onChange={(e) => setEditSl(e.target.value)}
                style={{ width: '100%', padding: '5px 8px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)' }}
              />
            </label>
            <label style={{ fontSize: '11px' }}>
              <span style={{ display: 'block', color: 'var(--color-ink-muted)', marginBottom: '3px' }}>TAKE PROFIT</span>
              <input
                type="number"
                step="0.00001"
                aria-label="Modify Take Profit"
                value={editTp}
                onChange={(e) => setEditTp(e.target.value)}
                style={{ width: '100%', padding: '5px 8px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)' }}
              />
            </label>
            <label style={{ fontSize: '11px' }}>
              <span style={{ display: 'block', color: 'var(--color-ink-muted)', marginBottom: '3px' }}>EXPIRATION UTC</span>
              <input
                type="datetime-local"
                aria-label="Modify Expiration UTC"
                disabled={clearExp}
                value={editExpiration}
                onChange={(e) => setEditExpiration(e.target.value)}
                style={{ width: '100%', padding: '5px 8px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)' }}
              />
            </label>
          </div>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '8px' }}>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: '6px', fontSize: '11px' }}>
              <input type="checkbox" checked={clearExp} onChange={(e) => setClearExp(e.target.checked)} />
              <span>Clear GTD Expiration (GTC)</span>
            </label>
            <TypewriterButton type="submit" size="sm" variant="primary" disabled={busyTicket !== null}>
              {busyTicket ? 'SAVING...' : 'SAVE & RE-VALIDATE'}
            </TypewriterButton>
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
          <table className="ledger-table" style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12px' }}>
            <thead>
              <tr>
                <th scope="col">Ticket</th>
                <th scope="col">Instrument</th>
                <th scope="col">Type</th>
                <th scope="col" style={{ textAlign: 'right' }}>Lots</th>
                <th scope="col" style={{ textAlign: 'right' }}>Trigger</th>
                <th scope="col" style={{ textAlign: 'right' }}>SL / TP</th>
                <th scope="col">GTD / Status</th>
                <th scope="col" style={{ textAlign: 'right' }}>Actions</th>
              </tr>
            </thead>
            <tbody>
              {orders.map((ord) => {
                const hasTicket = ord.ticket != null;
                const isBusy = busyTicket === String(ord.ticket);
                return (
                  <tr key={ord.id}>
                    <td style={{ fontFamily: 'var(--font-precision)' }}>
                      {ord.ticket ?? '—'}
                    </td>
                    <td>
                      <strong>{ord.symbol}</strong>{' '}
                      <Badge variant={ord.is_paper ? 'warn' : 'active'}>
                        {ord.is_paper ? 'PAPER' : 'LIVE'}
                      </Badge>
                    </td>
                    <td>
                      <Badge variant={ord.direction.toUpperCase() === 'BUY' ? 'profit' : 'loss'}>
                        {ord.order_type.toUpperCase()}
                      </Badge>
                    </td>
                    <td style={{ textAlign: 'right' }}>{ord.volume}</td>
                    <td style={{ textAlign: 'right', fontFamily: 'var(--font-precision)' }}>
                      {fmt.price(ord.trigger_price, ord.symbol)}
                    </td>
                    <td style={{ textAlign: 'right', fontFamily: 'var(--font-precision)', fontSize: '11px' }}>
                      <span>{fmt.price(ord.sl, ord.symbol)}</span>
                      {' / '}
                      <span>{fmt.price(ord.tp, ord.symbol)}</span>
                    </td>
                    <td style={{ fontSize: '11px' }}>
                      <div>{ord.status.toUpperCase()}</div>
                      <div style={{ color: 'var(--color-ink-muted)' }}>
                        {ord.expiration_utc ? new Date(ord.expiration_utc).toISOString().slice(0, 16) : 'GTC'}
                      </div>
                    </td>
                    <td style={{ textAlign: 'right' }}>
                      <div style={{ display: 'inline-flex', gap: '6px' }}>
                        <TypewriterButton
                          size="sm"
                          variant="secondary"
                          disabled={!hasTicket || isBusy}
                          onClick={() => openModify(ord)}
                        >
                          <Edit2 size={11} /> MODIFY
                        </TypewriterButton>
                        <TypewriterButton
                          size="sm"
                          variant="danger"
                          disabled={!hasTicket || isBusy}
                          onClick={() => void handleCancelOrder(ord.ticket as number)}
                        >
                          <XCircle size={11} /> CANCEL
                        </TypewriterButton>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
};
