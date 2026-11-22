import React, { useEffect, useState, useCallback, useMemo } from 'react';
import { Card } from '../ui/Card';
import { Skeleton } from '../ui/Skeleton';
import { TypewriterButton } from '../ui/TypewriterButton';
import { api } from '../../lib/api';
import type { MT5SignalItem, OrderLogItem, TradeTriggerItem } from '../../types/openapi';
import { Radio, Zap, CheckCircle2, Clock, RefreshCw, Timer } from 'lucide-react';
import { DecisionDossierModal } from './DecisionDossierModal';
import { ConfirmModal } from '../ui/ConfirmModal';
import { isSignalExpired, type AggregatedSignalGroup } from './signals/signalConditionParser';
import { OrderAuditTrailCard } from './signals/OrderAuditTrailCard';
import { ConditionalTriggersCard } from './signals/ConditionalTriggersCard';
import { Mt5SignalsHistoryCard } from './signals/Mt5SignalsHistoryCard';

export const SignalsTriggersPanel: React.FC = () => {
  const [panelTab, setPanelTab] = useState<'signals' | 'orders'>('signals');
  const [loading, setLoading] = useState<boolean>(true);
  const [refreshing, setRefreshing] = useState<boolean>(false);
  const [signals, setSignals] = useState<MT5SignalItem[]>([]);
  const [triggers, setTriggers] = useState<TradeTriggerItem[]>([]);
  const [orders, setOrders] = useState<OrderLogItem[]>([]);
  const [signalsMeta, setSignalsMeta] = useState<{ total: number; executed: number }>({ total: 0, executed: 0 });
  const [triggersMeta, setTriggersMeta] = useState<{ total: number; fired: number; pending: number }>({
    total: 0,
    fired: 0,
    pending: 0,
  });
  const [triggerStatusFilter, setTriggerStatusFilter] = useState<string>('all');
  const [signalStatusFilter, setSignalStatusFilter] = useState<string>('all');
  const [orderActionFilter, setOrderActionFilter] = useState<string>('all');
  const [approvingId, setApprovingId] = useState<number | null>(null);
  const [confirmTriggerId, setConfirmTriggerId] = useState<number | null>(null);
  const [approveMsg, setApproveMsg] = useState<string | null>(null);
  const [dossierTarget, setDossierTarget] = useState<{ id?: number | string; symbol?: string; ticket?: number } | null>(null);
  const [selectedSignalId, setSelectedSignalId] = useState<number | null>(null);

  const fetchData = useCallback(async (isRefresh = false) => {
    if (isRefresh) setRefreshing(true);
    else setLoading(true);
    try {
      const [signalsRes, triggersRes, ordersRes] = await Promise.allSettled([
        api.mt5Signals(100),
        api.triggers(undefined, 100),
        api.orders(100),
      ]);
      if (signalsRes.status === 'fulfilled') {
        const items = signalsRes.value.items || [];
        setSignals(items);
        setSignalsMeta({
          total: signalsRes.value.total ?? items.length,
          executed: signalsRes.value.executed_count ?? items.filter((s) => s.status?.toLowerCase() === 'executed').length,
        });
      }
      if (triggersRes.status === 'fulfilled') {
        const items = triggersRes.value.items || [];
        setTriggers(items);
        setTriggersMeta({
          total: triggersRes.value.total ?? items.length,
          fired: items.filter((t) => t.status?.toLowerCase() === 'fired').length,
          pending: items.filter((t) => t.status?.toLowerCase() === 'pending').length,
        });
      }
      if (ordersRes.status === 'fulfilled') {
        setOrders(ordersRes.value || []);
      }
    } catch (err) {
      console.error('Failed to load signals & triggers data:', err);
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    fetchData();
  }, [fetchData]);

  const handleApproveTrigger = async (id: number) => {
    setApprovingId(id);
    setApproveMsg(null);
    try {
      await api.approveTrade(id);
      setApproveMsg(`Trigger #${id} approved successfully for MT5 order execution.`);
      await fetchData(true);
    } catch (err: unknown) {
      setApproveMsg(`Failed to approve trigger #${id}: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setApprovingId(null);
    }
  };

  const totalSignals = signalsMeta.total ?? signals.length;
  const executedSignals = signalsMeta.executed ?? signals.filter((s) => s.status?.toLowerCase() === 'executed').length;
  const fillRatePct = totalSignals > 0 ? ((executedSignals / totalSignals) * 100).toFixed(1) : null;
  const pendingTriggers = triggersMeta.pending || triggers.filter((t) => t.status?.toLowerCase() === 'pending').length;
  const firedTriggers = triggersMeta.fired || triggers.filter((t) => t.status?.toLowerCase() === 'fired').length;

  const avgLatencyText = useMemo(() => {
    const latencies: number[] = [];
    for (const s of signals) {
      if (s.status?.toLowerCase() === 'executed' && s.created_at && s.executed_at) {
        const diff = new Date(s.executed_at).getTime() - new Date(s.created_at).getTime();
        if (diff >= 0 && diff < 300_000) latencies.push(diff);
      }
    }
    if (latencies.length === 0) return '—';
    const avg = latencies.reduce((a, b) => a + b, 0) / latencies.length;
    return avg < 1000 ? `${Math.round(avg)} ms` : `${(avg / 1000).toFixed(2)} s`;
  }, [signals]);

  const filteredTriggers = triggers.filter(
    (t) => triggerStatusFilter === 'all' || t.status?.toLowerCase() === triggerStatusFilter.toLowerCase()
  );
  const filteredSignals = signals.filter((s) => {
    if (signalStatusFilter === 'all') return true;
    const st = s.status?.toLowerCase();
    if (signalStatusFilter === 'failed' || signalStatusFilter === 'rejected') return st === 'failed' || st === 'rejected';
    return st === signalStatusFilter.toLowerCase();
  });

  const { expiredSignals, aggregatedSignals } = useMemo(() => {
    const active: MT5SignalItem[] = [];
    const expired: MT5SignalItem[] = [];
    for (const s of filteredSignals) {
      if (isSignalExpired(s)) expired.push(s);
      else active.push(s);
    }
    const groups: { [key: string]: AggregatedSignalGroup } = {};
    for (const s of active) {
      const key = `${s.symbol.toUpperCase()}_${(s.action || '').toUpperCase()}_${(s.status || '').toUpperCase()}_${s.mt5_ticket || ''}`;
      if (!groups[key]) {
        groups[key] = { primary: s, items: [s], count: 1, firstCreatedAt: s.created_at ?? null, lastCreatedAt: s.created_at ?? null };
      } else {
        groups[key].items.push(s);
        groups[key].count += 1;
        if (s.created_at) {
          if (!groups[key].firstCreatedAt || new Date(s.created_at).getTime() < new Date(groups[key].firstCreatedAt!).getTime()) {
            groups[key].firstCreatedAt = s.created_at;
          }
          if (!groups[key].lastCreatedAt || new Date(s.created_at).getTime() > new Date(groups[key].lastCreatedAt!).getTime()) {
            groups[key].lastCreatedAt = s.created_at;
          }
        }
      }
    }
    return { expiredSignals: expired, aggregatedSignals: Object.values(groups) };
  }, [filteredSignals]);

  const handleSignalsKeyDown = (e: React.KeyboardEvent) => {
    if (aggregatedSignals.length === 0) return;
    const currentIndex = aggregatedSignals.findIndex((g) => g.primary.id === selectedSignalId);
    if (e.key === 'j' || e.key === 'ArrowDown') {
      e.preventDefault();
      const nextIndex = currentIndex < aggregatedSignals.length - 1 ? currentIndex + 1 : 0;
      setSelectedSignalId(aggregatedSignals[nextIndex].primary.id);
    } else if (e.key === 'k' || e.key === 'ArrowUp') {
      e.preventDefault();
      const prevIndex = currentIndex > 0 ? currentIndex - 1 : aggregatedSignals.length - 1;
      setSelectedSignalId(aggregatedSignals[prevIndex].primary.id);
    } else if (e.key === 'Escape') {
      setSelectedSignalId(null);
    }
  };

  if (loading) {
    return (
      <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: '16px' }}>
          {[1, 2, 3, 4].map((i) => (
            <Card key={i}>
              <Skeleton height="90px" />
            </Card>
          ))}
        </div>
        <Card>
          <Skeleton height="320px" />
        </Card>
        <Card>
          <Skeleton height="320px" />
        </Card>
      </div>
    );
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
      <div
        className="liquid-glass-panel"
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: '16px',
          padding: '16px 20px',
          borderLeft: '3px solid var(--color-brass)',
        }}
      >
        <div>
          <span className="editorial-kicker">I. EXECUTION ROUTING &amp; CONDITIONAL TRIGGERS</span>
          <h2
            style={{
              fontFamily: 'var(--font-display)',
              fontSize: 'var(--text-title-lg)',
              fontWeight: 400,
              margin: '2px 0 0 0',
              color: 'var(--color-ink)',
              letterSpacing: '-0.02em',
            }}
          >
            MT5 Signal Telegraph &amp; Conditional Trigger Ledger
          </h2>
        </div>

        <button
          onClick={() => fetchData(true)}
          disabled={refreshing}
          className="typewriter-btn"
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: '6px',
            padding: '6px 14px',
            background: 'var(--color-surface)',
            border: '1px solid var(--color-border)',
            borderRadius: '2px',
            color: 'var(--color-ink)',
            fontSize: '11px',
            textTransform: 'uppercase',
            letterSpacing: '0.04em',
            cursor: refreshing ? 'not-allowed' : 'pointer',
            fontFamily: 'var(--font-precision)',
          }}
        >
          <RefreshCw size={12} className={refreshing ? 'spin-anim' : ''} />
          {refreshing ? 'REFRESHING...' : 'REFRESH'}
        </button>
      </div>

      <div style={{ display: 'flex', gap: '8px', borderBottom: '1px solid var(--color-rule)', paddingBottom: '8px' }}>
        <TypewriterButton size="sm" variant={panelTab === 'signals' ? 'primary' : 'secondary'} onClick={() => setPanelTab('signals')}>
          <Radio size={12} /> SIGNALS & TRIGGERS ({signals.length + triggers.length})
        </TypewriterButton>
        <TypewriterButton size="sm" variant={panelTab === 'orders' ? 'primary' : 'secondary'} onClick={() => setPanelTab('orders')}>
          <CheckCircle2 size={12} /> ORDER AUDIT TRAIL ({orders.length})
        </TypewriterButton>
      </div>

      {panelTab === 'orders' ? (
        <OrderAuditTrailCard orders={orders} orderActionFilter={orderActionFilter} onFilterChange={setOrderActionFilter} />
      ) : (
        <>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: '16px' }}>
            <Card className="ledger-card">
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
                <div>
                  <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', textTransform: 'uppercase', letterSpacing: '0.05em' }}>
                    Signal Fill Rate
                  </div>
                  <div
                    style={{
                      fontSize: '24px',
                      fontWeight: 700,
                      color: fillRatePct === null ? 'var(--color-ink-muted)' : Number(fillRatePct) >= 80 ? 'var(--color-profit)' : 'var(--color-warning)',
                      marginTop: '4px',
                      fontFamily: 'var(--font-precision)',
                    }}
                  >
                    {fillRatePct !== null ? `${fillRatePct}%` : '—'}
                  </div>
                </div>
                <div style={{ color: 'var(--color-profit)' }}>
                  <CheckCircle2 size={18} />
                </div>
              </div>
              <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', marginTop: '8px', fontFamily: 'var(--font-precision)' }}>
                {executedSignals} of {totalSignals} signals filled in MT5
              </div>
            </Card>

            <Card className="ledger-card">
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
                <div>
                  <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', textTransform: 'uppercase', letterSpacing: '0.05em' }}>
                    Avg Fill Latency
                  </div>
                  <div style={{ fontSize: '24px', fontWeight: 700, color: 'var(--color-ink)', marginTop: '4px', fontFamily: 'var(--font-precision)' }}>
                    {avgLatencyText}
                  </div>
                </div>
                <div style={{ color: 'var(--color-brass)' }}>
                  <Timer size={18} />
                </div>
              </div>
              <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', marginTop: '8px', fontFamily: 'var(--font-precision)' }}>
                Time from signal creation to broker execution
              </div>
            </Card>

            <Card className="ledger-card">
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
                <div>
                  <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', textTransform: 'uppercase', letterSpacing: '0.05em' }}>
                    Active Pending Triggers
                  </div>
                  <div style={{ fontSize: '24px', fontWeight: 700, color: 'var(--color-warning)', marginTop: '4px', fontFamily: 'var(--font-precision)' }}>
                    {pendingTriggers}
                  </div>
                </div>
                <div style={{ color: 'var(--color-warning)' }}>
                  <Clock size={18} />
                </div>
              </div>
              <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', marginTop: '8px', fontFamily: 'var(--font-precision)' }}>
                Awaiting conditional price or macro triggers
              </div>
            </Card>

            <Card className="ledger-card">
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
                <div>
                  <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', textTransform: 'uppercase', letterSpacing: '0.05em' }}>
                    Fired Triggers
                  </div>
                  <div style={{ fontSize: '24px', fontWeight: 700, color: 'var(--color-profit)', marginTop: '4px', fontFamily: 'var(--font-precision)' }}>
                    {firedTriggers}
                  </div>
                </div>
                <div style={{ color: 'var(--color-profit)' }}>
                  <Zap size={18} />
                </div>
              </div>
              <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', marginTop: '8px', fontFamily: 'var(--font-precision)' }}>
                Successfully converted to execution
              </div>
            </Card>
          </div>

          <ConditionalTriggersCard
            filteredTriggers={filteredTriggers}
            triggerStatusFilter={triggerStatusFilter}
            onFilterChange={setTriggerStatusFilter}
            approveMsg={approveMsg}
            approvingId={approvingId}
            onConfirmApprove={(id) => setConfirmTriggerId(id)}
            onOpenDossier={setDossierTarget}
          />

          <Mt5SignalsHistoryCard
            filteredCount={filteredSignals.length}
            signalStatusFilter={signalStatusFilter}
            onFilterChange={setSignalStatusFilter}
            aggregatedSignals={aggregatedSignals}
            expiredSignals={expiredSignals}
            selectedSignalId={selectedSignalId}
            onSelectSignal={setSelectedSignalId}
            onKeyDown={handleSignalsKeyDown}
            onOpenDossier={setDossierTarget}
          />
        </>
      )}

      <DecisionDossierModal
        isOpen={Boolean(dossierTarget)}
        onClose={() => setDossierTarget(null)}
        analysisId={dossierTarget?.id}
        symbol={dossierTarget?.symbol}
        ticket={dossierTarget?.ticket}
      />

      <ConfirmModal
        isOpen={confirmTriggerId !== null}
        title="CONFIRM TRADE TRIGGER APPROVAL"
        actionSummary={`Approve TradeTrigger #${confirmTriggerId ?? ''} for RiskGate validation and execution?`}
        danger={true}
        confirmLabel="APPROVE & EXECUTE"
        cancelLabel="CANCEL"
        onConfirm={() => {
          if (confirmTriggerId !== null) {
            const id = confirmTriggerId;
            setConfirmTriggerId(null);
            handleApproveTrigger(id);
          }
        }}
        onCancel={() => setConfirmTriggerId(null)}
      />
    </div>
  );
};
