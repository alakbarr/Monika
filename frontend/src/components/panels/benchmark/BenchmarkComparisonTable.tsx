import React from 'react';
import { Card } from '../../ui/Card';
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
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: '12px' }}>
          <Card>
            <div style={{ fontSize: '11px', fontWeight: 'bold', color: 'var(--color-ink-soft)' }}>HIGHEST ACCURACY / QUALITY</div>
            <div style={{ fontSize: 'var(--text-title-sm)', fontWeight: 'bold', margin: '4px 0', color: 'var(--color-moss)' }}>
              {bestScoreModel.model_name}
            </div>
            <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)' }}>
              Score: <strong>{bestScoreModel?.score ? (bestScoreModel.score * 10).toFixed(1) : '-'} / 10</strong> ({bestScoreModel?.provider_route})
            </div>
          </Card>

          <Card>
            <div style={{ fontSize: '11px', fontWeight: 'bold', color: 'var(--color-ink-soft)' }}>FASTEST / LOWEST LATENCY</div>
            <div style={{ fontSize: 'var(--text-title-sm)', fontWeight: 'bold', margin: '4px 0', color: 'var(--color-ochre)' }}>
              {fastestModel.model_name}
            </div>
            <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)' }}>
              Latency: <strong>{fastestModel?.latency_s?.toFixed(2) || '-'}s</strong> ({fastestModel?.provider_route})
            </div>
          </Card>

          <Card>
            <div style={{ fontSize: '11px', fontWeight: 'bold', color: 'var(--color-ink-soft)' }}>LOWEST COST (CACHE HIT)</div>
            <div style={{ fontSize: 'var(--text-title-sm)', fontWeight: 'bold', margin: '4px 0', color: 'var(--color-ink)' }}>
              {cheapestModel.model_name}
            </div>
            <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)' }}>
              Cached: <strong>${cheapestModel?.cost_usd_with_cache?.toFixed(5) || '0.00000'}</strong> (Cold: ${cheapestModel?.cost_usd_no_cache?.toFixed(5)})
            </div>
          </Card>
        </div>
      )}

      <Card>
        <div style={{ padding: '8px 14px', borderBottom: '1px solid var(--color-rule)', display: 'flex', justifyContent: 'space-between', fontWeight: 'bold' }}>
          <span>Model Evaluation Results for Role: <code>{selectedTask}</code></span>
          <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)' }}>{taskComparisons.length} Evaluations Stored in DB</span>
        </div>

        {loadingComparisons ? (
          <div style={{ padding: '30px', textAlign: 'center', color: 'var(--color-ink-soft)' }}>Loading model evaluation comparisons...</div>
        ) : taskComparisons.length === 0 ? (
          <EmptyState
            title="No Evaluation Results for This Role"
            message={`Select candidate models and router above, then click "Run Benchmark (${selectedTask})" to execute live evaluation.`}
          />
        ) : (
          <div style={{ overflowX: 'auto' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 'var(--text-body-sm)', textAlign: 'left' }}>
              <thead>
                <tr style={{ background: 'var(--color-table-header)', borderBottom: '1px solid var(--color-rule)' }}>
                  <th style={{ padding: '10px 14px' }}>Rank</th>
                  <th style={{ padding: '10px 14px' }}>Model</th>
                  <th style={{ padding: '10px 14px' }}>Router / Provider</th>
                  <th style={{ padding: '10px 14px' }}>Quality / Score</th>
                  <th style={{ padding: '10px 14px' }}>Speed (Latency)</th>
                  <th style={{ padding: '10px 14px' }}>Cost (No Cache)</th>
                  <th style={{ padding: '10px 14px' }}>Cost (With Cache)</th>
                  <th style={{ padding: '10px 14px' }}>Input / Output Tok</th>
                  <th style={{ padding: '10px 14px' }}>Actions</th>
                </tr>
              </thead>
              <tbody>
                {taskComparisons.map((row, idx) => {
                  const scoreVal = row.score ?? null;
                  const score10 = scoreVal !== null ? (scoreVal * 10).toFixed(1) : '-';
                  const isBestScore = bestScoreModel && row.id === bestScoreModel.id;
                  const isFastest = fastestModel && row.id === fastestModel.id;

                  return (
                    <tr key={row.id} style={{ borderBottom: '1px solid var(--color-rule-soft)', background: idx % 2 === 0 ? 'transparent' : 'var(--color-paper-subtle)' }}>
                      <td style={{ padding: '10px 14px', fontWeight: 'bold' }}>#{idx + 1}</td>
                      <td style={{ padding: '10px 14px', fontFamily: 'var(--font-precision)', fontWeight: 600 }}>
                        {row.model_name}
                        {isBestScore && <span style={{ marginLeft: '6px', fontSize: '11px', background: 'var(--color-moss-subtle)', color: 'var(--color-moss)', padding: '2px 4px', borderRadius: '3px' }}>★ TOP QUALITY</span>}
                        {isFastest && <span style={{ marginLeft: '6px', fontSize: '11px', background: 'var(--color-ochre-subtle)', color: 'var(--color-ochre)', padding: '2px 4px', borderRadius: '3px' }}>FASTEST</span>}
                      </td>
                      <td style={{ padding: '10px 14px' }}>
                        <span style={{ padding: '2px 6px', borderRadius: '4px', fontSize: '11px', fontWeight: 'bold', background: 'var(--color-paper-highlight)', border: '1px solid var(--color-rule-soft)' }}>
                          {(row.provider_route || row.provider || 'direct').toUpperCase()}
                        </span>
                      </td>
                      <td style={{ padding: '10px 14px' }}>
                        {row.error ? (
                          <span style={{ color: 'var(--color-coral)', fontWeight: 'bold', fontSize: '12px' }}>ERROR</span>
                        ) : (
                          <span
                            style={{
                              padding: '3px 8px',
                              borderRadius: '4px',
                              fontWeight: 'bold',
                              background: (row.score || 0) >= 0.75 ? 'var(--color-moss-subtle)' : (row.score || 0) >= 0.5 ? 'var(--color-ochre-subtle)' : 'var(--color-coral-subtle)',
                              color: (row.score || 0) >= 0.75 ? 'var(--color-moss)' : (row.score || 0) >= 0.5 ? 'var(--color-ochre)' : 'var(--color-coral)',
                            }}
                          >
                            {score10} / 10
                          </span>
                        )}
                      </td>
                      <td style={{ padding: '10px 14px', fontFamily: 'var(--font-precision)' }}><strong>{row.latency_s?.toFixed(2) || '0.00'}s</strong></td>
                      <td style={{ padding: '10px 14px', fontFamily: 'var(--font-precision)', color: 'var(--color-ink-soft)' }}>${row.cost_usd_no_cache?.toFixed(5) || '0.00000'}</td>
                      <td style={{ padding: '10px 14px', fontFamily: 'var(--font-precision)', fontWeight: 'bold', color: 'var(--color-ink)' }}>${row.cost_usd_with_cache?.toFixed(5) || '0.00000'}</td>
                      <td style={{ padding: '10px 14px', fontSize: '11px', fontFamily: 'var(--font-precision)', color: 'var(--color-ink-soft)' }}>
                        {row.input_tokens?.toLocaleString()} / {row.output_tokens?.toLocaleString()}
                      </td>
                      <td style={{ padding: '10px 14px', display: 'flex', gap: '6px', flexWrap: 'wrap' }}>
                        <button
                          onClick={() => onSelectDetail(row)}
                          style={{ padding: '3px 8px', fontSize: '11px', borderRadius: '3px', border: '1px solid var(--color-rule)', background: 'var(--color-paper)', cursor: 'pointer' }}
                        >
                          Detail
                        </button>
                        {!row.error && onApplyWinner && (
                          <button
                            type="button"
                            disabled={applyingModel === row.model_name}
                            onClick={() => onApplyWinner(selectedTask, row.model_name)}
                            style={{
                              padding: '3px 8px',
                              fontSize: '11px',
                              fontWeight: 'bold',
                              borderRadius: '3px',
                              border: '1px solid var(--color-moss)',
                              background: 'var(--color-moss-subtle)',
                              color: 'var(--color-ink)',
                              cursor: 'pointer',
                            }}
                          >
                            {applyingModel === row.model_name ? 'Applying...' : 'Assign Role'}
                          </button>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </>
  );
};
