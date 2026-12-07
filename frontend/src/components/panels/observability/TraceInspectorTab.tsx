import React from 'react';
import { Badge } from '../../ui/Badge';
import { Skeleton } from '../../ui/Skeleton';
import { AlertTriangle, Eye } from 'lucide-react';
import type { SlowLlmSpanItem } from '../../../types/openapi';
import type { TraceSpanItem } from '../../../types/ui';
import { TraceWaterfallTimeline } from './TraceWaterfallTimeline';

interface TraceInspectorTabProps {
  traces: TraceSpanItem[];
  slowLlm: SlowLlmSpanItem[];
  tracesLoading: boolean;
  filterKind: string;
  setFilterKind: (v: string) => void;
  filterStatus: string;
  setFilterStatus: (v: string) => void;
  filterMinDuration: string;
  setFilterMinDuration: (v: string) => void;
  filterProvider: string;
  setFilterProvider: (v: string) => void;
  filterModel: string;
  setFilterModel: (v: string) => void;
  fetchTraces: () => void;
  selectedTraceId: string | null;
  setSelectedTraceId: (v: string | null) => void;
  traceTreeData: unknown;
  onInspectTrace: (traceId: string) => void;
  providerOptions?: string[];
}

const DEFAULT_TRACE_PROVIDERS = ['gemini', 'anthropic', 'openai', 'groq', 'openrouter', 'opencode', 'antigravity'];

export const TraceInspectorTab: React.FC<TraceInspectorTabProps> = ({
  traces,
  slowLlm,
  tracesLoading,
  filterKind,
  setFilterKind,
  filterStatus,
  setFilterStatus,
  filterMinDuration,
  setFilterMinDuration,
  filterProvider,
  setFilterProvider,
  filterModel,
  setFilterModel,
  fetchTraces,
  selectedTraceId,
  setSelectedTraceId,
  traceTreeData,
  onInspectTrace,
  providerOptions = DEFAULT_TRACE_PROVIDERS,
}) => (
  <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
    <section className="ws-surface">
      <div className="ws-section-head">
        <span className="ws-section-title">TRACE SPAN SEARCH &amp; FILTER</span>
      </div>
      <div className="ws-section-body">
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: '12px' }}>
          <div style={{ display: 'flex', flexDirection: 'column', gap: '5px' }}>
            <label style={{ fontSize: '11px', fontWeight: 600, color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>SPAN KIND</label>
            <select
              className="ws-field-control ws-field-control--full"
              value={filterKind}
              onChange={(e) => setFilterKind(e.target.value)}
            >
              <option value="">All Kinds</option>
              <option value="llm">LLM Calls</option>
              <option value="tool">Tool Handlers</option>
              <option value="node">Graph Nodes</option>
              <option value="cycle">Cycle</option>
            </select>
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: '5px' }}>
            <label style={{ fontSize: '11px', fontWeight: 600, color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>STATUS</label>
            <select
              className="ws-field-control ws-field-control--full"
              value={filterStatus}
              onChange={(e) => setFilterStatus(e.target.value)}
            >
              <option value="">All Statuses</option>
              <option value="OK">OK Only</option>
              <option value="ERROR">Errors Only</option>
            </select>
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: '5px' }}>
            <label style={{ fontSize: '11px', fontWeight: 600, color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>MIN DURATION (MS)</label>
            <input
              type="number"
              className="ws-field-control ws-field-control--full"
              placeholder="e.g. 5000"
              value={filterMinDuration}
              onChange={(e) => setFilterMinDuration(e.target.value)}
              onBlur={fetchTraces}
            />
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: '5px' }}>
            <label style={{ fontSize: '11px', fontWeight: 600, color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>PROVIDER</label>
            <select
              className="ws-field-control ws-field-control--full"
              value={filterProvider}
              onChange={(e) => setFilterProvider(e.target.value)}
            >
              <option value="">All Providers</option>
              {providerOptions.map((prov) => (
                <option key={prov} value={prov}>
                  {prov}
                </option>
              ))}
            </select>
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: '5px' }}>
            <label style={{ fontSize: '11px', fontWeight: 600, color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>MODEL</label>
            <input
              type="text"
              className="ws-field-control ws-field-control--full"
              placeholder="e.g. flash, claude"
              value={filterModel}
              onChange={(e) => setFilterModel(e.target.value)}
              onBlur={fetchTraces}
            />
          </div>
        </div>
      </div>
    </section>

    {slowLlm.length > 0 && (
      <section className="ws-surface" style={{ borderColor: 'var(--color-warn-border)' }}>
        <div className="ws-section-head">
          <span className="ws-section-title">
            <AlertTriangle size={14} color="var(--color-warn)" />
            <span>SLOW LLM INVOCATION ALERTS (&gt;15s) — {slowLlm.length} SPANS</span>
          </span>
        </div>
        <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
          {slowLlm.map((s, idx) => (
            <div
              key={idx}
              className="ws-mini-card"
              style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: '12px' }}
            >
              <div>
                <div style={{ fontWeight: 700, fontFamily: 'var(--font-mono)' }}>{s.name}</div>
                <div style={{ color: 'var(--color-ink-secondary)', fontSize: '11.5px', marginTop: '2px' }}>
                  {s.provider} / {s.model} {s.cycle_id ? `· Cycle: ${s.cycle_id}` : ''}
                </div>
              </div>
              <div className="tabular-nums" style={{ textAlign: 'right', fontFamily: 'var(--font-mono)' }}>
                <div style={{ fontWeight: 700, color: 'var(--color-loss)' }}>{((s.duration_ms ?? 0) / 1000).toFixed(1)}s</div>
                {s.cost_usd != null && <div style={{ color: 'var(--color-ink-muted)', fontSize: '11px' }}>${s.cost_usd.toFixed(4)}</div>}
              </div>
            </div>
          ))}
        </div>
      </section>
    )}

    <section className="ws-surface">
      <div className="ws-section-head">
        <span className="ws-section-title">TRACE SPANS ({traces.length})</span>
      </div>
      <div className="ws-section-body" style={{ padding: tracesLoading || traces.length === 0 ? '16px' : 0 }}>
        {tracesLoading ? (
          <Skeleton height="160px" />
        ) : traces.length === 0 ? (
          <div style={{ textAlign: 'center', padding: '16px', color: 'var(--color-ink-muted)', fontSize: '12.5px' }}>
            No trace spans found matching current filters.
          </div>
        ) : (
          <div style={{ overflowX: 'auto' }}>
            <table className="ws-clean-table" style={{ fontSize: '12px' }}>
              <thead>
                <tr style={{ textAlign: 'left' }}>
                  <th>NAME / SPAN</th>
                  <th>KIND</th>
                  <th>DURATION</th>
                  <th>STATUS</th>
                  <th>START TIME</th>
                  <th style={{ textAlign: 'right' }}>ACTION</th>
                </tr>
              </thead>
              <tbody>
                {traces.map((span) => {
                  const isErr = span.status === 'ERROR';
                  return (
                    <tr key={span.span_id}>
                      <td>
                        <div style={{ fontWeight: 600, fontFamily: 'var(--font-mono)' }}>{span.name}</div>
                        <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>{span.span_id}</div>
                      </td>
                      <td>
                        <Badge variant="neutral" dot={false}>{span.kind.toUpperCase()}</Badge>
                      </td>
                      <td className="tabular-nums" style={{ fontWeight: 600, fontFamily: 'var(--font-mono)' }}>
                        {span.duration_ms >= 1000 ? `${(span.duration_ms / 1000).toFixed(2)}s` : `${Math.round(span.duration_ms)}ms`}
                      </td>
                      <td>
                        <Badge variant={isErr ? 'error' : 'active'}>{span.status}</Badge>
                      </td>
                      <td className="tabular-nums" style={{ color: 'var(--color-ink-secondary)', fontFamily: 'var(--font-mono)' }}>
                        {span.start_time ? span.start_time.slice(11, 19) : '—'}
                      </td>
                      <td style={{ textAlign: 'right' }}>
                        <button type="button" className="ws-btn-subtle" onClick={() => onInspectTrace(span.trace_id)}>
                          <Eye size={11} />
                          <span>Inspect</span>
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </section>

    {selectedTraceId && (
      <section className="ws-surface">
        <div className="ws-section-head">
          <span className="ws-section-title">TRACE HIERARCHY TREE — {selectedTraceId}</span>
          <button type="button" className="ws-btn-subtle" onClick={() => setSelectedTraceId(null)}>
            ✕ Close
          </button>
        </div>
        <div className="ws-section-body">
          <TraceWaterfallTimeline data={traceTreeData || { trace_id: selectedTraceId, status: 'loading...' }} />
        </div>
      </section>
    )}
  </div>
);
