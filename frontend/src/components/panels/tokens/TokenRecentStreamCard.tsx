import React from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import { fmt } from '../../../lib/formatters';
import type { TokenRecentLog } from '../../../types/ui';
import { CheckCircle2, AlertTriangle, History } from 'lucide-react';

export const TokenRecentStreamCard: React.FC<{ recentLogs: TokenRecentLog[] }> = ({ recentLogs }) => (
  <Card
    className="ledger-card"
    header={
      <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
        <History size={16} color="var(--color-ink)" />
        <span style={{ fontWeight: 600, textTransform: 'uppercase', letterSpacing: '0.04em', fontSize: '12px' }}>Recent Token Audit Stream</span>
        <Badge variant="neutral">{recentLogs.length} events</Badge>
      </div>
    }
  >
    <div style={{ overflowX: 'auto', maxHeight: '420px', overflowY: 'auto' }}>
      <table className="ledger-table" style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12px' }}>
        <thead>
          <tr style={{ position: 'sticky', top: 0, zIndex: 1 }}>
            <th>Time</th>
            <th>Role / Model</th>
            <th>Symbol</th>
            <th>Tokens (In / Out / Cache)</th>
            <th>Latency</th>
            <th>Status</th>
            <th style={{ textAlign: 'right' }}>Cost</th>
          </tr>
        </thead>
        <tbody>
          {recentLogs.length > 0 ? (
            recentLogs.map((log) => (
              <tr key={log.id}>
                <td style={{ color: 'var(--color-ink-muted)', whiteSpace: 'nowrap' }}>
                  {log.timestamp ? new Date(log.timestamp).toLocaleTimeString() : '—'}
                </td>
                <td>
                  <div style={{ fontWeight: 600, color: 'var(--color-ink)' }}>{log.task_role || log.task_name || 'unknown'}</div>
                  <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>{log.provider} • {log.model_name}</div>
                </td>
                <td style={{ color: 'var(--color-ink)', fontWeight: 600 }}>{log.symbol || '—'}</td>
                <td>
                  <span>{fmt.num(log.input_tokens, 0)}</span> / <span style={{ color: 'var(--color-ink)' }}>{fmt.num(log.output_tokens, 0)}</span>
                  {(log.cached_tokens ?? 0) > 0 && <span style={{ color: 'var(--color-profit)', marginLeft: '4px' }}>(⚡{fmt.num(log.cached_tokens ?? 0, 0)})</span>}
                </td>
                <td style={{ color: 'var(--color-ink-muted)' }}>{(log.execution_time_ms ?? 0).toFixed(0)} ms</td>
                <td>
                  {(() => {
                    const st = (log.status || '').toLowerCase();
                    if (st === 'success' || st === 'ok' || st === 'completed') {
                      return <Badge variant="profit" size="sm"><CheckCircle2 size={10} style={{ marginRight: 3 }} /> OK</Badge>;
                    }
                    if (!st) return <Badge variant="neutral" size="sm">UNVERIFIED</Badge>;
                    return <Badge variant="loss" size="sm"><AlertTriangle size={10} style={{ marginRight: 3 }} /> {log.status}</Badge>;
                  })()}
                </td>
                <td style={{ textAlign: 'right', color: 'var(--color-brass)', fontWeight: 600 }}>${(log.cost_estimate ?? 0).toFixed(5)}</td>
              </tr>
            ))
          ) : (
            <tr>
              <td colSpan={7} style={{ padding: '24px', textAlign: 'center', color: 'var(--color-ink-muted)' }}>No recent token events found.</td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  </Card>
);
