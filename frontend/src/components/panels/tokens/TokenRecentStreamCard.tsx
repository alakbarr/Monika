import React from 'react';
import { fmt } from '../../../lib/formatters';
import type { TokenRecentLog } from '../../../types/ui';
import { CheckCircle2, AlertTriangle, History } from 'lucide-react';

export const TokenRecentStreamCard: React.FC<{ recentLogs: TokenRecentLog[] }> = ({ recentLogs }) => (
  <div className="ws-surface">
    <div className="ws-section-head">
      <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
        <History size={14} color="var(--color-ink-muted)" />
        <span className="ws-section-title">Recent Token Audit Stream</span>
        <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>{recentLogs.length} events</span>
      </div>
    </div>

    <div style={{ overflowX: 'auto', maxHeight: '420px', overflowY: 'auto' }}>
      <table className="ws-clean-table tabular-nums">
        <thead>
          <tr style={{ position: 'sticky', top: 0, zIndex: 1 }}>
            <th style={{ textAlign: 'left' }}>Time</th>
            <th style={{ textAlign: 'left' }}>Role / Model</th>
            <th style={{ textAlign: 'left' }}>Symbol</th>
            <th style={{ textAlign: 'left' }}>Tokens (In / Out / Cache)</th>
            <th style={{ textAlign: 'left' }}>Latency</th>
            <th style={{ textAlign: 'left' }}>Status</th>
            <th style={{ textAlign: 'right' }}>Cost</th>
          </tr>
        </thead>
        <tbody>
          {recentLogs.length > 0 ? (
            recentLogs.map((log) => (
              <tr key={log.id}>
                <td style={{ color: 'var(--color-ink-muted)', whiteSpace: 'nowrap', fontFamily: 'var(--font-mono)', fontSize: '11.5px' }}>
                  {log.timestamp ? new Date(log.timestamp).toLocaleTimeString() : '—'}
                </td>
                <td>
                  <div style={{ fontFamily: 'var(--font-mono)', fontWeight: 700, color: 'var(--color-ink)' }}>{log.task_role || log.task_name || 'unknown'}</div>
                  <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>{log.provider} • {log.model_name}</div>
                </td>
                <td style={{ fontFamily: 'var(--font-mono)', color: 'var(--color-ink)', fontWeight: 700 }}>{log.symbol || '—'}</td>
                <td style={{ fontFamily: 'var(--font-mono)' }}>
                  <span>{fmt.num(log.input_tokens, 0)}</span> / <span style={{ color: 'var(--color-ink)' }}>{fmt.num(log.output_tokens, 0)}</span>
                  {(log.cached_tokens ?? 0) > 0 && <span style={{ color: 'var(--color-gain)', marginLeft: '4px' }}>(⚡{fmt.num(log.cached_tokens, 0)})</span>}
                </td>
                <td style={{ fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>{(log.execution_time_ms ?? 0).toFixed(0)} ms</td>
                <td>
                  {(() => {
                    const st = (log.status || '').toLowerCase();
                    if (st === 'success' || st === 'ok' || st === 'completed') {
                      return <span className="ws-pill ws-pill--gain"><CheckCircle2 size={10} /> OK</span>;
                    }
                    if (!st) return <span className="ws-pill">UNVERIFIED</span>;
                    return <span className="ws-pill ws-pill--loss"><AlertTriangle size={10} /> {log.status}</span>;
                  })()}
                </td>
                <td style={{ textAlign: 'right', fontFamily: 'var(--font-mono)', color: 'var(--color-warn)', fontWeight: 700 }}>
                  ${(log.cost_estimate ?? 0).toFixed(5)}
                </td>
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
  </div>
);
