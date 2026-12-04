import React, { useCallback, useEffect, useState } from 'react';
import { CandlestickChart } from '../charts/CandlestickChart';
import { OrderTicketForm } from '../ui/OrderTicketForm';
import { PositionsTable } from './PositionsTable';
import { OrderAuditTrailCard } from './signals/OrderAuditTrailCard';
import { PendingOrdersTab } from './terminal/PendingOrdersTab';
import { RiskStatusStrip } from './terminal/RiskStatusStrip';
import { Card } from '../ui/Card';
import { TypewriterButton } from '../ui/TypewriterButton';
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
    <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
      <RiskStatusStrip pendingCount={pendingOrders.length} />

      <div
        className="terminal-chart-order-grid"
        style={{
          display: 'grid',
          gridTemplateColumns: 'minmax(0, 1fr) minmax(320px, 380px)',
          gap: '18px',
          alignItems: 'start',
        }}
      >
        <CandlestickChart
          initialSymbol={activeSymbol}
          height={540}
          draftOrderOverlay={draftOverlay}
        />

        <Card
          header={
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <span>DESK ORDER TICKET</span>
              <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>{activeSymbol}</span>
            </div>
          }
        >
          <OrderTicketForm
            initialSymbol={activeSymbol}
            isOpen={true}
            variant="docked"
            onSelectSymbol={setSelectedSymbol}
            onDraftChange={setDraftOverlay}
            onOrderSuccess={() => void handleOrderSuccess()}
          />
        </Card>
      </div>

      <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
        <div
          role="tablist"
          aria-label="Terminal Order Ledger"
          style={{
            display: 'flex',
            gap: '8px',
            borderBottom: '1px solid var(--color-rule)',
            paddingBottom: '8px',
            flexWrap: 'wrap',
          }}
        >
          <TypewriterButton
            size="sm"
            variant={ledgerTab === 'open' ? 'primary' : 'secondary'}
            onClick={() => setLedgerTab('open')}
          >
            ACTIVE POSITIONS
          </TypewriterButton>
          <TypewriterButton
            size="sm"
            variant={ledgerTab === 'pending' ? 'primary' : 'secondary'}
            onClick={() => setLedgerTab('pending')}
          >
            PENDING ORDERS ({pendingOrders.length})
          </TypewriterButton>
          <TypewriterButton
            size="sm"
            variant={ledgerTab === 'audit' ? 'primary' : 'secondary'}
            onClick={() => setLedgerTab('audit')}
          >
            ORDER AUDIT LOG ({auditOrders.length})
          </TypewriterButton>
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
