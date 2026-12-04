import React from 'react';
import { EmptyState } from '../../ui/EmptyState';
import type { BenchmarkComparisonItem } from '../../../types/openapi';

interface BenchmarkComparisonTableProps {
  selectedTask: string;
  taskComparisons: BenchmarkComparisonItem[];
  loadingComparisons: boolean;
  onSelectDetail: (row: BenchmarkComparisonItem) => void;
  onApplyWinner?: (taskRole: string, modelId: string) => void;
  applyingModel?: string | null;
}

export const BenchmarkComparisonTable: React.FC<BenchmarkComparisonTableProps> = ({
  selectedTask,
  taskComparisons,
  loadingComparisons,
  onSelectDetail,
  onApplyWinner,
  applyingModel,
}) => {
  const validComparisons = taskComparisons.filter(
    (c): c is BenchmarkComparisonItem & { score: number } => !c.error && c.score != null
  );
  const bestScoreModel = [...validComparisons].sort((a, b) => b.score - a.score)[0];
  const fastestModel = [...validComparisons].sort((a, b) => (a.latency_s ?? 999) - (b.latency_s ?? 999))[0];
  const cheapestModel = [...validComparisons].sort((a, b) => (a.cost_usd_with_cache ?? 999) - (b.cost_usd_with_cache ?? 999))[0];

  return (
    <>
      {validComparisons.length > 0 && (
        <div className="ws-kpi-strip tabular-nums">
          <div className="ws-kpi-cell">
            <span className="ws-kpi-label">HIGHEST ACCURACY / QUALITY</span>
            <span className="ws-kpi-val" style={{ fontSize: '15px', color: 'var(--color-gain)' }}>
              {bestScoreModel.model_name}
            </span>
            <span className="ws-kpi-sub">
              Score: <strong>{bestScoreModel?.score ? (bestScoreModel.score * 10).toFixed(1) : '-'} / 10</strong> ({bestScoreModel?.provider_route})
            </span>
          </div>

          <div className="ws-kpi-cell">
            <span className="ws-kpi-label">FASTEST / LOWEST LATENCY</span>
            <span className="ws-kpi-val" style={{ fontSize: '15px', color: 'var(--color-warn)' }}>
              {fastestModel.model_name}
            </span>
            <span className="ws-kpi-sub">
              Latency: <strong>{fastestModel?.latency_s?.toFixed(2) || '-'}s</strong> ({fastestModel?.provider_route})
            </span>
          </div>

          <div className="ws-kpi-cell">
            <span className="ws-kpi-label">LOWEST COST (CACHE HIT)</span>
            <span className="ws-kpi-val" style={{ fontSize: '15px', color: 'var(--color-ink)' }}>
              {cheapestModel.model_name}
            </span>
            <span className="ws-kpi-sub">
              Cached: <strong>${cheapestModel?.cost_usd_with_cache?.toFixed(5) || '0.00000'}</strong> (Cold: ${cheapestModel?.cost_usd_no_cache?.toFixed(5)})
            </span>
          </div>
        </div>
      )}

      <div className="ws-surface">
        <div className="ws-section-head">
          <span className="ws-section-title">
            Model Evaluation Results for Role: <code style={{ fontFamily: 'var(--font-mono)' }}>{selectedTask}</code>
          </span>
          <span className="ws-section-sub" style={{ fontFamily: 'var(--font-mono)' }}>
            {taskComparisons.length} Evaluations Stored in DB
          </span>
        </div>

        {loadingComparisons ? (
          <div style={{ padding: '30px', textAlign: 'center', fontSize: '12px', color: 'var(--color-ink-muted)' }}>
            Loading model evaluation comparisons...
          </div>
        ) : taskComparisons.length === 0 ? (
          <div className="ws-section-body">
            <EmptyState
              title="No Evaluation Results for This Role"
              message={`Select candidate models and router above, then click "Run Benchmark (${selectedTask})" to execute live evaluation.`}
            />
          </div>
        ) : (
          <div style={{ overflowX: 'auto' }}>
            <table className="ws-clean-table tabular-nums">
              <thead>
                <tr>
                  <th style={{ textAlign: 'left' }}>Rank</th>
                  <th style={{ textAlign: 'left' }}>Model</th>
                  <th style={{ textAlign: 'left' }}>Router / Provider</th>
                  <th style={{ textAlign: 'left' }}>Quality / Score</th>
                  <th style={{ textAlign: 'right' }}>Speed (Latency)</th>
                  <th style={{ textAlign: 'right' }}>Cost (No Cache)</th>
                  <th style={{ textAlign: 'right' }}>Cost (With Cache)</th>
                  <th style={{ textAlign: 'right' }}>Input / Output Tok</th>
                  <th style={{ textAlign: 'left' }}>Actions</th>
                </tr>
              </thead>
              <tbody>
                {taskComparisons.map((row, idx) => {
                  const scoreVal = row.score ?? null;
                  const score10 = scoreVal !== null ? (scoreVal * 10).toFixed(1) : '-';
                  const isBestScore = bestScoreModel && row.id === bestScoreModel.id;
                  const isFastest = fastestModel && row.id === fastestModel.id;
                  const scoreTone =
                    (row.score || 0) >= 0.75
                      ? 'ws-pill--gain'
                      : (row.score || 0) >= 0.5
                        ? 'ws-pill--warn'
                        : 'ws-pill--loss';

                  return (
                    <tr key={row.id}>
                      <td style={{ fontFamily: 'var(--font-mono)', fontWeight: 700 }}>#{idx + 1}</td>
                      <td style={{ fontFamily: 'var(--font-mono)', fontWeight: 600 }}>
                        <span>{row.model_name}</span>
                        {isBestScore && (
                          <span className="ws-pill ws-pill--gain" style={{ marginLeft: '6px' }}>★ TOP QUALITY</span>
                        )}
                        {isFastest && (
                          <span className="ws-pill ws-pill--warn" style={{ marginLeft: '6px' }}>FASTEST</span>
                        )}
                      </td>
                      <td>
                        <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>
                          {(row.provider_route || row.provider || 'direct').toUpperCase()}
                        </span>
                      </td>
                      <td>
                        {row.error ? (
                          <span className="ws-pill ws-pill--loss">ERROR</span>
                        ) : (
                          <span className={`ws-pill ${scoreTone}`} style={{ fontFamily: 'var(--font-mono)' }}>
                            {score10} / 10
                          </span>
                        )}
                      </td>
                      <td style={{ textAlign: 'right', fontFamily: 'var(--font-mono)' }}>
                        <strong>{row.latency_s?.toFixed(2) || '0.00'}s</strong>
                      </td>
                      <td style={{ textAlign: 'right', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                        ${row.cost_usd_no_cache?.toFixed(5) || '0.00000'}
                      </td>
                      <td style={{ textAlign: 'right', fontFamily: 'var(--font-mono)', fontWeight: 700, color: 'var(--color-ink)' }}>
                        ${row.cost_usd_with_cache?.toFixed(5) || '0.00000'}
                      </td>
                      <td style={{ textAlign: 'right', fontSize: '11.5px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                        {row.input_tokens != null
                          ? `${row.input_tokens.toLocaleString()} / ${(row.output_tokens ?? 0).toLocaleString()}`
                          : '—'}
                      </td>
                      <td>
                        <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap' }}>
                          <button type="button" className="ws-btn-subtle" onClick={() => onSelectDetail(row)}>
                            Detail
                          </button>
                          {!row.error && onApplyWinner && (
                            <button
                              type="button"
                              className="ws-btn-subtle"
                              disabled={applyingModel === row.model_name}
                              onClick={() => onApplyWinner(selectedTask, row.model_name)}
                              style={{
                                borderColor: 'var(--color-gain-border)',
                                background: 'var(--color-gain-bg)',
                                color: 'var(--color-gain)',
                                fontWeight: 600,
                              }}
                            >
                              {applyingModel === row.model_name ? 'Applying...' : 'Assign Role'}
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </>
  );
};
