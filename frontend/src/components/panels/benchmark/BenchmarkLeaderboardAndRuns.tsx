import React, { useEffect } from 'react';
import { EmptyState } from '../../ui/EmptyState';
import { StatusIndicator } from '../../ui/StatusIndicator';
import type {
  BenchmarkComparisonItem,
  BenchmarkLeaderboardItem,
  BenchmarkRunDetailResponse,
  BenchmarkRunItem,
} from '../../../types/openapi';

export const BenchmarkLeaderboardTab: React.FC<{ leaderboard: BenchmarkLeaderboardItem[] }> = ({ leaderboard }) => (
  <div className="ws-surface">
    <div className="ws-section-head">
      <span className="ws-section-title">Aggregate Model Leaderboard (All Tasks)</span>
      <span className="ws-section-sub" style={{ fontFamily: 'var(--font-mono)' }}>
        {leaderboard.length} Candidates Registered
      </span>
    </div>

    {leaderboard.length === 0 ? (
      <div className="ws-section-body">
        <EmptyState
          title="No Leaderboard Rankings Yet"
          message="Run an LLM benchmark evaluation in Per-Role Lab to populate cross-task rankings."
        />
      </div>
    ) : (
      <div style={{ overflowX: 'auto' }}>
        <table className="ws-clean-table tabular-nums">
          <thead>
            <tr>
              <th style={{ textAlign: 'left' }}>Rank</th>
              <th style={{ textAlign: 'left' }}>Model</th>
              <th style={{ textAlign: 'left' }}>Average Score</th>
              <th style={{ textAlign: 'right' }}>Pass Rate</th>
              <th style={{ textAlign: 'right' }}>Avg Latency</th>
              <th style={{ textAlign: 'right' }}>Avg Cost</th>
              <th style={{ textAlign: 'right' }}>Total Tasks</th>
            </tr>
          </thead>
          <tbody>
            {leaderboard.map((row, idx) => {
              const scoreVal = row.avg_score ?? 0;
              const scoreTone =
                scoreVal >= 0.8 ? 'ws-pill--gain' : scoreVal >= 0.5 ? 'ws-pill--warn' : 'ws-pill--loss';
              return (
                <tr key={row.model_name}>
                  <td style={{ fontFamily: 'var(--font-mono)', fontWeight: 700 }}>#{idx + 1}</td>
                  <td style={{ fontFamily: 'var(--font-mono)', fontWeight: 600 }}>{row.model_name}</td>
                  <td>
                    <span className={`ws-pill ${scoreTone}`} style={{ fontFamily: 'var(--font-mono)' }}>
                      {(scoreVal * 10).toFixed(1)} / 10
                    </span>
                  </td>
                  <td style={{ textAlign: 'right', fontFamily: 'var(--font-mono)' }}>{row.pass_rate_pct ?? 0}%</td>
                  <td style={{ textAlign: 'right', fontFamily: 'var(--font-mono)' }}>{row.avg_latency_s ?? 0}s</td>
                  <td style={{ textAlign: 'right', fontFamily: 'var(--font-mono)' }}>${(row.avg_cost_usd ?? 0).toFixed(4)}</td>
                  <td style={{ textAlign: 'right', fontFamily: 'var(--font-mono)' }}>{row.total_tasks ?? 0}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    )}
  </div>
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
  <div className="ws-lab-history-grid">
    <div className="ws-surface">
      <div className="ws-section-head">
        <span className="ws-section-title">Markdown Run Report #{selectedRunId || 'Latest'}</span>
      </div>
      {loadingRun ? (
        <div style={{ padding: '24px', textAlign: 'center', fontSize: '12px', color: 'var(--color-ink-muted)' }}>
          Loading run report...
        </div>
      ) : runDetail && runDetail.report_markdown ? (
        <pre
          style={{
            padding: '16px',
            margin: 0,
            whiteSpace: 'pre-wrap',
            fontFamily: 'var(--font-mono)',
            fontSize: '12px',
            lineHeight: 1.5,
            color: 'var(--color-ink)',
            maxHeight: '480px',
            overflowY: 'auto',
          }}
        >
          {runDetail.report_markdown}
        </pre>
      ) : (
        <div className="ws-section-body">
          <EmptyState title="Select Run" message="Select a benchmark run from the list to view its report." />
        </div>
      )}
    </div>

    <div className="ws-surface">
      <div className="ws-section-head">
        <span className="ws-section-title">Benchmark Execution History</span>
      </div>
      {runs.length === 0 ? (
        <div className="ws-section-body">
          <EmptyState
            compact
            title="No Benchmark Runs"
            message="Completed or active benchmark runs will appear here."
          />
        </div>
      ) : (
        <div style={{ maxHeight: '480px', overflowY: 'auto', padding: '8px', display: 'flex', flexDirection: 'column', gap: '4px' }}>
          {runs.map((r) => (
            <button
              key={r.id}
              type="button"
              onClick={() => onSelectRun(r.id)}
              className={`ws-sidebar-item ${selectedRunId === r.id ? 'ws-sidebar-item--active' : ''}`}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', width: '100%', fontWeight: 700, fontSize: '12.5px' }}>
                <span style={{ fontFamily: 'var(--font-mono)' }}>Run #{r.id}</span>
                <StatusIndicator status={r.is_running ? 'connecting' : 'connected'} label={r.is_running ? 'RUNNING' : 'COMPLETED'} />
              </div>
              <div style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)' }}>
                {r.tasks_count} tasks · {r.models_count} models
              </div>
              <div style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                {r.started_at ? new Date(r.started_at).toLocaleString() : '-'}
              </div>
            </button>
          ))}
        </div>
      )}
    </div>
  </div>
);

export const BenchmarkDetailModal: React.FC<{ detail: BenchmarkComparisonItem; onClose: () => void }> = ({ detail, onClose }) => {
  useEffect(() => {
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        onClose();
      }
    };
    window.addEventListener('keydown', handleKey);
    return () => window.removeEventListener('keydown', handleKey);
  }, [onClose]);

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={`Result Detail ${detail.model_name}`}
      onClick={(e) => {
        if (e.target === e.currentTarget) {
          onClose();
        }
      }}
      style={{
        position: 'fixed',
        inset: 0,
        background: 'rgba(0, 0, 0, 0.55)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        zIndex: 10000,
        padding: '20px',
      }}
    >
      <div
        className="ws-surface"
        style={{
          width: '100%',
          maxWidth: '700px',
          maxHeight: '85vh',
          display: 'flex',
          flexDirection: 'column',
          boxShadow: 'var(--shadow-modal)',
        }}
      >
        <div className="ws-section-head" style={{ flexShrink: 0 }}>
          <span className="ws-section-title" style={{ fontFamily: 'var(--font-mono)' }}>
            Result Detail: {detail.model_name} on {detail.task_id}
          </span>
          <button
            type="button"
            className="ws-icon-btn"
            aria-label="Close detail modal"
            onClick={onClose}
            style={{ fontWeight: 700 }}
          >
            ✕
          </button>
        </div>

        <div
          data-testid="benchmark-detail-scroll-body"
          style={{
            flex: 1,
            minHeight: 0,
            overflowY: 'auto',
            padding: '16px',
          }}
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
            <div className="tabular-nums" style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: '10px' }}>
              <div className="ws-mini-card">
                <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Score</div>
                <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '13.5px' }}>
                  {detail.score != null ? (detail.score * 10).toFixed(1) : '-'} / 10
                </strong>
              </div>
              <div className="ws-mini-card">
                <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Speed</div>
                <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '13.5px' }}>
                  {detail.latency_s?.toFixed(2)}s
                </strong>
              </div>
              <div className="ws-mini-card">
                <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Router</div>
                <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '13.5px' }}>
                  {detail.provider_route?.toUpperCase()}
                </strong>
              </div>
              <div className="ws-mini-card">
                <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Cost (Cold)</div>
                <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '13.5px' }}>
                  ${detail.cost_usd_no_cache?.toFixed(5)}
                </strong>
              </div>
              <div className="ws-mini-card">
                <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Cost (Cached)</div>
                <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '13.5px' }}>
                  ${detail.cost_usd_with_cache?.toFixed(5)}
                </strong>
              </div>
              <div className="ws-mini-card">
                <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Tokens</div>
                <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '13px' }}>
                  {detail.input_tokens} in / {detail.output_tokens} out
                </strong>
              </div>
            </div>

            {detail.error && (
              <div
                style={{
                  padding: '10px 12px',
                  background: 'var(--color-loss-bg)',
                  border: '1px solid var(--color-loss-border)',
                  color: 'var(--color-loss)',
                  borderRadius: '8px',
                  fontSize: '12px',
                }}
              >
                <strong>Error:</strong> {detail.error}
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
};
