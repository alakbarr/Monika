import React from 'react';
import { Card } from '../../ui/Card';
import { EmptyState } from '../../ui/EmptyState';
import { StatusIndicator } from '../../ui/StatusIndicator';
import type {
  BenchmarkComparisonItem,
  BenchmarkLeaderboardItem,
  BenchmarkRunDetailResponse,
  BenchmarkRunItem,
} from '../../../types/openapi';

export const BenchmarkLeaderboardTab: React.FC<{ leaderboard: BenchmarkLeaderboardItem[] }> = ({ leaderboard }) => (
  <Card>
    <div style={{ padding: '8px 14px', borderBottom: '1px solid var(--color-rule)', display: 'flex', justifyContent: 'space-between', fontWeight: 'bold' }}>
      <span>Aggregate Model Leaderboard (All Tasks)</span>
      <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)' }}>{leaderboard.length} Candidates Registered</span>
    </div>
    <div style={{ overflowX: 'auto' }}>
      <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 'var(--text-body-sm)', textAlign: 'left' }}>
        <thead>
          <tr style={{ background: 'var(--color-table-header)', borderBottom: '1px solid var(--color-rule)' }}>
            <th style={{ padding: '10px 14px' }}>Rank</th>
            <th style={{ padding: '10px 14px' }}>Model</th>
            <th style={{ padding: '10px 14px' }}>Average Score</th>
            <th style={{ padding: '10px 14px' }}>Pass Rate</th>
            <th style={{ padding: '10px 14px' }}>Avg Latency</th>
            <th style={{ padding: '10px 14px' }}>Avg Cost</th>
            <th style={{ padding: '10px 14px' }}>Total Tasks</th>
          </tr>
        </thead>
        <tbody>
          {leaderboard.map((row, idx) => (
            <tr key={row.model_name} style={{ borderBottom: '1px solid var(--color-rule-soft)' }}>
              <td style={{ padding: '10px 14px', fontWeight: 'bold' }}>#{idx + 1}</td>
              <td style={{ padding: '10px 14px', fontFamily: 'var(--font-precision)', fontWeight: 600 }}>{row.model_name}</td>
              <td style={{ padding: '10px 14px' }}>
                <span style={{ padding: '2px 8px', borderRadius: '4px', fontWeight: 'bold', background: (row.avg_score ?? 0) >= 0.8 ? 'var(--color-moss-subtle)' : (row.avg_score ?? 0) >= 0.5 ? 'var(--color-ochre-subtle)' : 'var(--color-coral-subtle)' }}>
                  {((row.avg_score ?? 0) * 10).toFixed(1)} / 10
                </span>
              </td>
              <td style={{ padding: '10px 14px' }}>{row.pass_rate_pct ?? 0}%</td>
              <td style={{ padding: '10px 14px' }}>{row.avg_latency_s ?? 0}s</td>
              <td style={{ padding: '10px 14px' }}>${(row.avg_cost_usd ?? 0).toFixed(4)}</td>
              <td style={{ padding: '10px 14px' }}>{row.total_tasks ?? 0}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  </Card>
);

interface BenchmarkRunHistoryTabProps {
  runs: BenchmarkRunItem[];
  selectedRunId: number | null;
  runDetail: BenchmarkRunDetailResponse | null;
  loadingRun: boolean;
  onSelectRun: (runId: number) => void;
}

export const BenchmarkRunHistoryTab: React.FC<BenchmarkRunHistoryTabProps> = ({
  runs,
  selectedRunId,
  runDetail,
  loadingRun,
  onSelectRun,
}) => (
  <div style={{ display: 'grid', gridTemplateColumns: '1fr 340px', gap: '16px' }}>
    <Card>
      <div style={{ padding: '8px 14px', borderBottom: '1px solid var(--color-rule)', fontWeight: 'bold' }}>
        <span>Markdown Run Report #{selectedRunId || 'Latest'}</span>
      </div>
      {loadingRun ? (
        <div style={{ padding: '20px', textAlign: 'center' }}>Loading run report...</div>
      ) : runDetail && runDetail.report_markdown ? (
        <pre style={{ padding: '16px', margin: 0, whiteSpace: 'pre-wrap', fontFamily: 'var(--font-precision)', fontSize: 'var(--text-body-sm)', maxHeight: '450px', overflowY: 'auto' }}>
          {runDetail.report_markdown}
        </pre>
      ) : (
        <EmptyState title="Select Run" message="Select a benchmark run from the list to view its report." />
      )}
    </Card>

    <Card>
      <div style={{ padding: '8px 14px', borderBottom: '1px solid var(--color-rule)', fontWeight: 'bold' }}>
        <span>Benchmark Execution History</span>
      </div>
      <div style={{ maxHeight: '450px', overflowY: 'auto' }}>
        {runs.map((r) => (
          <div
            key={r.id}
            onClick={() => onSelectRun(r.id)}
            style={{ padding: '10px 14px', borderBottom: '1px solid var(--color-rule-soft)', cursor: 'pointer', background: selectedRunId === r.id ? 'var(--color-paper-highlight)' : 'transparent' }}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', fontWeight: 'bold', fontSize: 'var(--text-body-sm)' }}>
              <span>Run #{r.id}</span>
              <StatusIndicator status={r.is_running ? 'connecting' : 'connected'} label={r.is_running ? 'RUNNING' : 'COMPLETED'} />
            </div>
            <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)', marginTop: '2px' }}>
              {r.tasks_count} tasks · {r.models_count} models
            </div>
            <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)' }}>
              {r.started_at ? new Date(r.started_at).toLocaleString() : '-'}
            </div>
          </div>
        ))}
      </div>
    </Card>
  </div>
);

export const BenchmarkDetailModal: React.FC<{ detail: BenchmarkComparisonItem; onClose: () => void }> = ({ detail, onClose }) => (
  <div style={{ position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.5)', display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 1000, padding: '20px' }}>
    <div className="win-window ledger-card" style={{ background: 'var(--color-paper-raised)', border: '1px solid var(--color-rule)', borderRadius: 'var(--radius-card)', width: '100%', maxWidth: '700px', maxHeight: '80vh', display: 'flex', flexDirection: 'column', boxShadow: 'var(--shadow-modal)', overflow: 'hidden' }}>
      <div className="win-titlebar" style={{ padding: '8px 14px', borderBottom: '1px solid var(--color-rule)', display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontWeight: 'bold' }}>
        <span>Result Detail: {detail.model_name} on {detail.task_id}</span>
        <button onClick={onClose} style={{ background: 'none', border: 'none', cursor: 'pointer', fontWeight: 'bold' }}>✕</button>
      </div>
      <div style={{ padding: '16px', overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: '12px' }}>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: '8px' }}>
          <div><strong>Score:</strong> {detail.score != null ? (detail.score * 10).toFixed(1) : '-'} / 10</div>
          <div><strong>Speed:</strong> {detail.latency_s?.toFixed(2)}s</div>
          <div><strong>Router:</strong> {detail.provider_route?.toUpperCase()}</div>
          <div><strong>Cost (Cold):</strong> ${detail.cost_usd_no_cache?.toFixed(5)}</div>
          <div><strong>Cost (Cached):</strong> ${detail.cost_usd_with_cache?.toFixed(5)}</div>
          <div><strong>Tokens:</strong> {detail.input_tokens} in / {detail.output_tokens} out</div>
        </div>
        {detail.error && (
          <div style={{ padding: '8px 12px', background: 'var(--color-coral-subtle)', color: 'var(--color-coral)', borderRadius: '4px', fontSize: 'var(--text-xs)' }}>
            <strong>Error:</strong> {detail.error}
          </div>
        )}
      </div>
    </div>
  </div>
);
