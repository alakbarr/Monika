import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Check, Fingerprint, RefreshCw, X } from 'lucide-react';
import { api } from '../../lib/api';
import { fmt } from '../../lib/formatters';
import { getNativeBridge } from '../../lib/nativeBridge';
import { useNodeRegistry } from '../../lib/nodeRegistry';
import { useDashboardStore } from '../../store/dashboardStore';
import type { TradeTriggerItem } from '../../types/openapi';
import { parseTriggerCondition } from '../panels/signals/signalConditionParser';
import { ConfirmModal } from '../ui/ConfirmModal';

export const MobilePositionsApprovals: React.FC = () => {
  const { positions, fetchQuick } = useDashboardStore();
  const { activeNodeId, zeroNodeIdle } = useNodeRegistry();

  const [triggers, setTriggers] = useState<TradeTriggerItem[]>([]);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const busyKeyRef = useRef<string | null>(null);
  const [confirmApproveTrigger, setConfirmApproveTrigger] = useState<TradeTriggerItem | null>(null);
  const [confirmCloseTicket, setConfirmCloseTicket] = useState<number | null>(null);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);

  const loadApprovals = useCallback(async () => {
    if (zeroNodeIdle) return;
    try {
      const res = await api.triggers('pending', 20);
      setTriggers(res.items ?? []);
    } catch {
      // ignore background trigger error
    }
  }, [zeroNodeIdle]);

  useEffect(() => {
    void loadApprovals();
  }, [loadApprovals, activeNodeId]);

  const executeApproval = async (trigger: TradeTriggerItem) => {
    const key = `approve:${trigger.id}`;
    if (busyKeyRef.current !== null) return;
    busyKeyRef.current = key;
    setBusyKey(key);
    setMessage(null);
    try {
      const cond = parseTriggerCondition(trigger.trigger_type, trigger.condition);
      await api.ensureLocalSession();
      await api.approveTrade(trigger.id);
      setMessage({
        ok: true,
        text: `Approved trade trigger #${trigger.id}${cond.symbol ? ` (${cond.symbol})` : ''}.`,
      });
      await Promise.all([loadApprovals(), fetchQuick()]);
    } catch (err) {
      setMessage({ ok: false, text: err instanceof Error ? err.message : 'Trade approval failed.' });
    } finally {
      busyKeyRef.current = null;
      setBusyKey(null);
    }
  };

  const handleRequestApproval = async (trigger: TradeTriggerItem) => {
    const bridge = getNativeBridge();
    const cond = parseTriggerCondition(trigger.trigger_type, trigger.condition);
    if (bridge.getPlatform() === 'tauri-android') {
      const verified = await bridge.authenticateBiometric(
        `Approve trigger #${trigger.id}${cond.symbol ? ` (${cond.symbol})` : ''}`,
      );
      if (!verified) {
        setMessage({ ok: false, text: 'Biometric verification cancelled or failed (fail-closed).' });
        return;
      }
      await executeApproval(trigger);
      return;
    }
    setConfirmApproveTrigger(trigger);
  };

  const handleBreakeven = async (ticket: number) => {
    const key = `be:${ticket}`;
    if (busyKeyRef.current !== null) return;
    busyKeyRef.current = key;
    setBusyKey(key);
    setMessage(null);
    try {
      await api.ensureLocalSession();
      await api.breakevenPosition(ticket);
      setMessage({ ok: true, text: `Breakeven requested for #${ticket}.` });
      await fetchQuick();
    } catch (err) {
      setMessage({ ok: false, text: err instanceof Error ? err.message : 'Breakeven failed.' });
    } finally {
      busyKeyRef.current = null;
      setBusyKey(null);
    }
  };

  const handleClosePosition = async (ticket: number) => {
    const key = `close:${ticket}`;
    if (busyKeyRef.current !== null) return;
    busyKeyRef.current = key;
    setConfirmCloseTicket(null);
    setBusyKey(key);
    setMessage(null);
    try {
      await api.ensureLocalSession();
      await api.closePosition({ ticket, reason: 'Mobile Remote Close' });
      setMessage({ ok: true, text: `Closed position #${ticket}.` });
      await fetchQuick();
    } catch (err) {
      setMessage({ ok: false, text: err instanceof Error ? err.message : 'Close position failed.' });
    } finally {
      busyKeyRef.current = null;
      setBusyKey(null);
    }
  };

  const openPositions = positions.filter((p) => p.status === 'open');
  const approveSummary = confirmApproveTrigger
    ? parseTriggerCondition(confirmApproveTrigger.trigger_type, confirmApproveTrigger.condition)
    : null;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
      <section className="ws-surface" aria-label="Pending Trade Approvals">
        <div className="ws-section-head">
          <div className="ws-toolbar-group">
            <Fingerprint size={14} color="var(--color-warn)" />
            <span className="ws-section-title">PENDING HITL APPROVALS ({triggers.length})</span>
          </div>
          <button type="button" aria-label="Refresh triggers" className="ws-icon-btn" onClick={() => void loadApprovals()}>
            <RefreshCw size={12} />
          </button>
        </div>

        <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
          {triggers.length === 0 ? (
            <div style={{ fontSize: '12px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
              No pending trade approvals.
            </div>
          ) : (
            triggers.map((trig) => {
              const parsed = parseTriggerCondition(trig.trigger_type, trig.condition);
              return (
                <div
                  key={trig.id}
                  style={{
                    padding: '10px',
                    border: '1px solid var(--color-rule)',
                    borderRadius: 'var(--radius-sm)',
                    display: 'flex',
                    justifyContent: 'space-between',
                    alignItems: 'center',
                    gap: '8px',
                    flexWrap: 'wrap',
                  }}
                >
                  <div style={{ display: 'flex', flexDirection: 'column', gap: '2px' }}>
                    <strong style={{ fontSize: '13px', fontFamily: 'var(--font-mono)' }}>
                      {parsed.symbol || trig.trigger_type} · {parsed.badgeLabel}
                    </strong>
                    <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                      {parsed.headline}
                    </span>
                  </div>
                  <button
                    type="button"
                    className="ws-btn-primary"
                    style={{ minHeight: '44px' }}
                    disabled={busyKey === `approve:${trig.id}`}
                    onClick={() => void handleRequestApproval(trig)}
                  >
                    <Check size={14} />
                    <span>Approve</span>
                  </button>
                </div>
              );
            })
          )}
        </div>
      </section>

      <section className="ws-surface" aria-label="Open Positions">
        <div className="ws-section-head">
          <span className="ws-section-title">OPEN POSITIONS ({openPositions.length})</span>
        </div>

        <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
          {openPositions.length === 0 ? (
            <div style={{ fontSize: '12px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
              No open broker positions.
            </div>
          ) : (
            openPositions.map((pos) => {
              const ticket = pos.mt5_ticket ?? pos.id;
              const pnl = pos.floating_pnl ?? pos.pnl ?? 0;
              return (
                <div
                  key={pos.id}
                  style={{
                    padding: '10px',
                    border: '1px solid var(--color-rule-soft)',
                    borderRadius: 'var(--radius-sm)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: '8px',
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                    <span style={{ fontWeight: 700, fontFamily: 'var(--font-mono)' }}>
                      {pos.symbol} {pos.direction.toUpperCase()} {fmt.lots(pos.volume)}
                    </span>
                    <span
                      className="tabular-nums"
                      style={{
                        fontWeight: 700,
                        fontFamily: 'var(--font-mono)',
                        color: pnl >= 0 ? 'var(--color-gain)' : 'var(--color-loss)',
                      }}
                    >
                      {fmt.usd(pnl, true, 2)}
                    </span>
                  </div>
                  <div style={{ display: 'flex', gap: '8px' }}>
                    <button
                      type="button"
                      className="ws-btn-subtle"
                      style={{ flex: 1, minHeight: '40px', justifyContent: 'center' }}
                      disabled={busyKey === `be:${ticket}`}
                      onClick={() => void handleBreakeven(ticket)}
                    >
                      Breakeven
                    </button>
                    <button
                      type="button"
                      className="ws-btn-danger"
                      style={{ flex: 1, minHeight: '40px', justifyContent: 'center' }}
                      disabled={busyKey === `close:${ticket}`}
                      onClick={() => setConfirmCloseTicket(ticket)}
                    >
                      <X size={13} /> Close
                    </button>
                  </div>
                </div>
              );
            })
          )}
        </div>
      </section>

      {message && (
        <div
          role={message.ok ? 'status' : 'alert'}
          style={{
            padding: '10px',
            borderRadius: 'var(--radius-sm)',
            border: `1px solid ${message.ok ? 'var(--color-gain-border)' : 'var(--color-loss-border)'}`,
            background: message.ok ? 'var(--color-gain-bg)' : 'var(--color-loss-bg)',
            color: message.ok ? 'var(--color-gain)' : 'var(--color-loss)',
            fontSize: '12px',
            fontFamily: 'var(--font-mono)',
          }}
        >
          {message.text}
        </div>
      )}

      <ConfirmModal
        isOpen={confirmApproveTrigger !== null}
        title="Confirm HITL Trade Approval"
        actionSummary={
          confirmApproveTrigger
            ? `Approve trigger #${confirmApproveTrigger.id} (${approveSummary?.symbol || confirmApproveTrigger.trigger_type})?`
            : ''
        }
        details={approveSummary?.headline}
        confirmLabel="Approve Trade"
        onConfirm={() => {
          const target = confirmApproveTrigger!;
          setConfirmApproveTrigger(null);
          void executeApproval(target);
        }}
        onCancel={() => setConfirmApproveTrigger(null)}
      />

      <ConfirmModal
        isOpen={confirmCloseTicket !== null}
        title="Confirm Close Position"
        actionSummary={`Close open position ticket #${confirmCloseTicket ?? ''}?`}
        confirmLabel="Close Position"
        danger={true}
        onConfirm={() => void handleClosePosition(confirmCloseTicket!)}
        onCancel={() => setConfirmCloseTicket(null)}
      />
    </div>
  );
};
