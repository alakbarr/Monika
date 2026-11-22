import React from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import type { OrderLogItem } from '../../../types/openapi';
import { fmt } from '../../../lib/formatters';

interface OrderAuditTrailCardProps {
  orders: OrderLogItem[];
  orderActionFilter: string;
  onFilterChange: (val: string) => void;
}

export const OrderAuditTrailCard: React.FC<OrderAuditTrailCardProps> = ({
  orders,
  orderActionFilter,
  onFilterChange,
}) => (
  <Card
    header={
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <span>ORDER LOG AUDIT TRAIL ({orders.length})</span>
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>ACTION:</span>
          <select
            value={orderActionFilter}
            onChange={(e) => onFilterChange(e.target.value)}
            style={{
              background: 'var(--color-surface)',
              border: '1px solid var(--color-rule)',
              color: 'var(--color-ink)',
              padding: '2px 8px',
              fontSize: '11px',
              borderRadius: '2px',
            }}
          >
            <option value="all">All Actions</option>
            <option value="place">Place</option>
            <option value="modify">Modify</option>
            <option value="close">Close</option>
          </select>
        </div>
      </div>
    }
  >
    <div style={{ overflowX: 'auto', maxHeight: '520px', overflowY: 'auto' }}>
      <table className="ledger-table" style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12px' }}>
        <thead>
          <tr style={{ position: 'sticky', top: 0, zIndex: 1 }}>
            <th scope="col">ID</th>
            <th scope="col">ACTION</th>
            <th scope="col">SYMBOL</th>
            <th scope="col">REQUESTED / APPROVED</th>
            <th scope="col">PARAMS</th>
            <th scope="col">RESULT</th>
            <th
              scope="col"
              style={{
                textAlign: 'right',
                position: 'sticky',
                right: 0,
                background: 'var(--bg-surface, var(--color-surface))',
                zIndex: 2,
                boxShadow: '-1px 0 0 var(--border-subtle, var(--color-rule))',
              }}
            >
              TIMESTAMP
            </th>
          </tr>
        </thead>
        <tbody>
          {orders
            .filter((o) => orderActionFilter === 'all' || o.action?.toLowerCase() === orderActionFilter.toLowerCase())
            .map((o) => (
              <tr key={o.id} style={{ borderBottom: '1px solid var(--color-rule)' }}>
                <td style={{ color: 'var(--color-ink-muted)' }}>#{o.id}</td>
                <td>
                  <Badge variant={o.action === 'place' ? 'active' : o.action === 'close' ? 'warn' : 'neutral'}>
                    {o.action?.toUpperCase() ?? 'N/A'}
                  </Badge>
                </td>
                <td style={{ fontWeight: 700 }}>{o.symbol}</td>
                <td style={{ fontSize: '11px' }}>
                  <div>By: {o.requested_by || 'system'}</div>
                  {o.approved_by && <div style={{ color: 'var(--color-brass)' }}>Appr: {o.approved_by}</div>}
                </td>
                <td style={{ maxWidth: '240px', fontSize: '11px', fontFamily: 'var(--font-precision)' }}>
                  {o.params ? (
                    <details style={{ cursor: 'pointer' }}>
                      <summary style={{ fontSize: '11px', fontFamily: 'var(--font-precision)', fontWeight: 700, color: 'var(--color-win-blue)' }}>
                        [PAYLOAD ▸]
                      </summary>
                      <pre
                        style={{
                          margin: '4px 0 0 0',
                          padding: '4px 6px',
                          background: 'var(--color-paper-sunken)',
                          border: '1px solid var(--color-rule)',
                          borderRadius: '2px',
                          fontSize: '11px',
                          maxHeight: '140px',
                          overflowY: 'auto',
                          whiteSpace: 'pre-wrap',
                          wordBreak: 'break-all',
                        }}
                      >
                        {typeof o.params === 'object' ? JSON.stringify(o.params, null, 2) : String(o.params)}
                      </pre>
                    </details>
                  ) : (
                    <span style={{ color: 'var(--color-ink-muted)' }}>—</span>
                  )}
                </td>
                <td style={{ maxWidth: '260px', fontSize: '11px', fontFamily: 'var(--font-precision)' }}>
                  {o.result ? (
                    <details style={{ cursor: 'pointer' }}>
                      <summary style={{ fontSize: '11px', fontFamily: 'var(--font-precision)', fontWeight: 700, color: 'var(--color-win-blue)' }}>
                        [RESULT ▸]
                      </summary>
                      <pre
                        style={{
                          margin: '4px 0 0 0',
                          padding: '4px 6px',
                          background: 'var(--color-paper-sunken)',
                          border: '1px solid var(--color-rule)',
                          borderRadius: '2px',
                          fontSize: '11px',
                          maxHeight: '140px',
                          overflowY: 'auto',
                          whiteSpace: 'pre-wrap',
                          wordBreak: 'break-all',
                        }}
                      >
                        {typeof o.result === 'object' ? JSON.stringify(o.result, null, 2) : String(o.result)}
                      </pre>
                    </details>
                  ) : (
                    <span style={{ color: 'var(--color-ink-muted)' }}>—</span>
                  )}
                </td>
                <td style={{ textAlign: 'right', fontSize: '11px', color: 'var(--color-ink-muted)', whiteSpace: 'nowrap' }}>
                  <span title={fmt.localTooltip(o.timestamp)}>{fmt.utc(o.timestamp)}</span>
                </td>
              </tr>
            ))}
        </tbody>
      </table>
    </div>
  </Card>
);
