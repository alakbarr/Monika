import React, { useCallback, useEffect, useState } from 'react';
import { CandlestickChart } from '../charts/CandlestickChart';
import { OrderTicketForm } from '../ui/OrderTicketForm';
import { PositionsTable } from './PositionsTable';
import { OrderAuditTrailCard } from './signals/OrderAuditTrailCard';
import { PendingOrdersTab } from './terminal/PendingOrdersTab';
import { RiskStatusStrip } from './terminal/RiskStatusStrip';
import { api } from '../../lib/api';
import { useDashboardStore } from '../../store/dashboardStore';
import type { OrderLogItem, PendingOrderItem } from '../../types/openapi';
import type { DraftOrderOverlay } from '../../types/ui';

type LedgerTab = 'open' | 'pending' | 'audit';

export const TerminalWorkspace: React.FC = () => {
  const { selectedSymbol, setSelectedSymbol, fetchAll } = useDashboardStore();
  const [ledgerTab, setLedgerTab] = useState<LedgerTab>('open');
  const [pendingOrders, setPendingOrders] = useState<PendingOrderItem[]>([]);
  const [pendingLoading, setPendingLoading] = useState(false);
  const [auditOrders, setAuditOrders] = useState<OrderLogItem[]>([]);
  const [auditFilter, setAuditFilter] = useState('all');
  const [draftOverlay, setDraftOverlay] = useState<DraftOrderOverlay | null>(null);

  const loadTerminalOrders = useCallback(async () => {
    setPendingLoading(true);
    try {
      const [pendingRes, logRes] = await Promise.allSettled([
        api.pendingOrders(),
        api.orders(100),
      ]);
      if (pendingRes.status === 'fulfilled') {
        setPendingOrders(pendingRes.value.items ?? []);
      }
      if (logRes.status === 'fulfilled') {
        setAuditOrders(logRes.value ?? []);
      }
    } finally {
      setPendingLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadTerminalOrders();
  }, [loadTerminalOrders]);

  const handleOrderSuccess = useCallback(async () => {
    await Promise.all([fetchAll(), loadTerminalOrders()]);
  }, [fetchAll, loadTerminalOrders]);

  const activeSymbol = selectedSymbol || 'EURUSD';

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <RiskStatusStrip pendingCount={pendingOrders.length} />

      <div
        className="terminal-chart-order-grid"
        style={{
          display: 'grid',
          gridTemplateColumns: 'minmax(0, 1fr) minmax(320px, 360px)',
          gap: '16px',
          alignItems: 'start',
        }}
      >
        <CandlestickChart
          initialSymbol={activeSymbol}
          height={540}
          draftOrderOverlay={draftOverlay}
        />

        <div className="ws-surface">
          <div className="ws-section-head">
            <span className="ws-section-title">Order Ticket</span>
            <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>
              {activeSymbol}
            </span>
          </div>
          <div className="ws-section-body" style={{ padding: '12px 14px' }}>
            <OrderTicketForm
              initialSymbol={activeSymbol}
              isOpen={true}
              variant="docked"
              onSelectSymbol={setSelectedSymbol}
              onDraftChange={setDraftOverlay}
              onOrderSuccess={() => void handleOrderSuccess()}
            />
          </div>
        </div>
      </div>

      <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '10px' }}>
          <div className="ws-seg-group" role="tablist" aria-label="Terminal Order Ledger">
            <button
              type="button"
              className={`ws-seg-btn ${ledgerTab === 'open' ? 'ws-seg-btn--active' : ''}`}
              onClick={() => setLedgerTab('open')}
            >
              Active Positions
            </button>
            <button
              type="button"
              className={`ws-seg-btn ${ledgerTab === 'pending' ? 'ws-seg-btn--active' : ''}`}
              onClick={() => setLedgerTab('pending')}
            >
              Pending Orders ({pendingOrders.length})
            </button>
            <button
              type="button"
              className={`ws-seg-btn ${ledgerTab === 'audit' ? 'ws-seg-btn--active' : ''}`}
              onClick={() => setLedgerTab('audit')}
            >
              Order Audit Log ({auditOrders.length})
            </button>
          </div>
        </div>

        {ledgerTab === 'open' && <PositionsTable />}
        {ledgerTab === 'pending' && (
          <PendingOrdersTab
            orders={pendingOrders}
            loading={pendingLoading}
            onRefresh={loadTerminalOrders}
          />
        )}
        {ledgerTab === 'audit' && (
          <OrderAuditTrailCard
            orders={auditOrders}
            orderActionFilter={auditFilter}
            onFilterChange={setAuditFilter}
          />
        )}
      </div>
    </div>
  );
};
