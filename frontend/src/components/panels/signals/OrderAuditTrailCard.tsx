import React from 'react';
import type { OrderLogItem } from '../../../types/openapi';
import { fmt } from '../../../lib/formatters';

interface OrderAuditTrailCardProps {
  orders: OrderLogItem[];
  orderActionFilter: string;
  onFilterChange: (val: string) => void;
}

function actionPillClass(action?: string | null): string {
  const lower = (action || '').toLowerCase();
  if (lower === 'place') return 'ws-pill ws-pill--gain';
  if (lower === 'close') return 'ws-pill ws-pill--warn';
  return 'ws-pill';
}

export const OrderAuditTrailCard: React.FC<OrderAuditTrailCardProps> = ({
  orders,
  orderActionFilter,
  onFilterChange,
}) => (
  <div className="ws-surface">
    <div className="ws-section-head">
      <div className="ws-section-title">
        <span>Order Log Audit Trail</span>
        <span className="ws-pill tabular-nums" style={{ fontFamily: 'var(--font-mono)' }}>{orders.length}</span>
      </div>

      <div className="ws-toolbar-group">
        <select
          aria-label="Filter order audit by action"
          className="ws-select"
          value={orderActionFilter}
          onChange={(e) => onFilterChange(e.target.value)}
        >
          <option value="all">All Actions</option>
          <option value="place">Place</option>
          <option value="modify">Modify</option>
          <option value="close">Close</option>
        </select>
      </div>
    </div>

    <div style={{ overflowX: 'auto', maxHeight: '520px', overflowY: 'auto' }}>
      <table className="ws-clean-table">
        <thead>
          <tr>
            <th scope="col" style={{ textAlign: 'left' }}>ID</th>
            <th scope="col" style={{ textAlign: 'left' }}>Action</th>
            <th scope="col" style={{ textAlign: 'left' }}>Symbol</th>
            <th scope="col" style={{ textAlign: 'left' }}>Requested / Approved</th>
            <th scope="col" style={{ textAlign: 'left' }}>Params</th>
            <th scope="col" style={{ textAlign: 'left' }}>Result</th>
            <th scope="col" style={{ textAlign: 'right' }}>Timestamp</th>
          </tr>
        </thead>
        <tbody>
          {orders
            .filter((o) => orderActionFilter === 'all' || o.action?.toLowerCase() === orderActionFilter.toLowerCase())
            .map((o) => (
              <tr key={o.id}>
                <td className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                  #{o.id}
                </td>
                <td>
                  <span className={actionPillClass(o.action)}>
                    {o.action?.toUpperCase() ?? 'N/A'}
                  </span>
                </td>
                <td style={{ fontFamily: 'var(--font-mono)', fontWeight: 700 }}>{o.symbol}</td>
                <td style={{ fontSize: '12px' }}>
                  <div>{o.requested_by || 'system'}</div>
                  {o.approved_by && (
                    <span className="ws-pill ws-pill--warn" style={{ marginTop: '3px' }}>
                      {o.approved_by}
                    </span>
                  )}
                </td>
                <td style={{ maxWidth: '240px' }}>
                  {o.params ? (
                    <details>
                      <summary className="ws-btn-subtle" style={{ listStyle: 'none', display: 'inline-flex' }}>
                        Payload
                      </summary>
                      <pre
                        style={{
                          margin: '6px 0 0 0',
                          padding: '8px 10px',
                          background: 'var(--color-well)',
                          border: '1px solid var(--color-rule-soft)',
                          borderRadius: '8px',
                          fontFamily: 'var(--font-mono)',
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
                <td style={{ maxWidth: '260px' }}>
                  {o.result ? (
                    <details>
                      <summary className="ws-btn-subtle" style={{ listStyle: 'none', display: 'inline-flex' }}>
                        Result
                      </summary>
                      <pre
                        style={{
                          margin: '6px 0 0 0',
                          padding: '8px 10px',
                          background: 'var(--color-well)',
                          border: '1px solid var(--color-rule-soft)',
                          borderRadius: '8px',
                          fontFamily: 'var(--font-mono)',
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
                <td className="tabular-nums" style={{ textAlign: 'right', fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-ink-muted)', whiteSpace: 'nowrap' }}>
                  <span title={fmt.localTooltip(o.timestamp)}>{fmt.utc(o.timestamp)}</span>
                </td>
              </tr>
            ))}
        </tbody>
      </table>
    </div>
  </div>
);
