import React from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import { Skeleton } from '../../ui/Skeleton';
import { TypewriterButton } from '../../ui/TypewriterButton';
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
}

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
}) => (
  <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
    <Card header={<span>TRACE SPAN SEARCH &amp; FILTER</span>}>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: '10px' }}>
        <div>
          <label style={{ fontSize: 'var(--text-xs)', fontWeight: 700, color: 'var(--color-ink-muted)' }}>SPAN KIND</label>
          <select
            value={filterKind}
            onChange={(e) => setFilterKind(e.target.value)}
            style={{ width: '100%', padding: '6px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)', fontSize: 'var(--text-xs)', marginTop: '4px' }}
          >
            <option value="">All Kinds</option>
            <option value="llm">LLM Calls</option>
            <option value="tool">Tool Handlers</option>
            <option value="node">Graph Nodes</option>
            <option value="cycle">Cycle</option>
          </select>
        </div>

        <div>
          <label style={{ fontSize: 'var(--text-xs)', fontWeight: 700, color: 'var(--color-ink-muted)' }}>STATUS</label>
          <select
            value={filterStatus}
            onChange={(e) => setFilterStatus(e.target.value)}
            style={{ width: '100%', padding: '6px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)', fontSize: 'var(--text-xs)', marginTop: '4px' }}
          >
            <option value="">All Statuses</option>
            <option value="OK">OK Only</option>
            <option value="ERROR">Errors Only</option>
          </select>
        </div>

        <div>
          <label style={{ fontSize: 'var(--text-xs)', fontWeight: 700, color: 'var(--color-ink-muted)' }}>MIN DURATION (MS)</label>
          <input
            type="number"
            placeholder="e.g. 5000"
            value={filterMinDuration}
            onChange={(e) => setFilterMinDuration(e.target.value)}
            onBlur={fetchTraces}
            style={{ width: '100%', padding: '6px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)', fontSize: 'var(--text-xs)', marginTop: '4px' }}
          />
        </div>

        <div>
          <label style={{ fontSize: 'var(--text-xs)', fontWeight: 700, color: 'var(--color-ink-muted)' }}>PROVIDER</label>
          <select
            value={filterProvider}
            onChange={(e) => setFilterProvider(e.target.value)}
            style={{ width: '100%', padding: '6px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)', fontSize: 'var(--text-xs)', marginTop: '4px' }}
          >
            <option value="">All Providers</option>
            <option value="gemini">Gemini</option>
            <option value="anthropic">Anthropic</option>
            <option value="openai">OpenAI</option>
            <option value="groq">Groq</option>
            <option value="openrouter">OpenRouter</option>
          </select>
        </div>

        <div>
          <label style={{ fontSize: 'var(--text-xs)', fontWeight: 700, color: 'var(--color-ink-muted)' }}>MODEL</label>
          <input
            type="text"
            placeholder="e.g. flash, claude"
            value={filterModel}
            onChange={(e) => setFilterModel(e.target.value)}
            onBlur={fetchTraces}
            style={{ width: '100%', padding: '6px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)', fontSize: 'var(--text-xs)', marginTop: '4px' }}
          />
        </div>
      </div>
    </Card>

    {slowLlm.length > 0 && (
      <Card
        variant="yellow"
        header={
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <AlertTriangle size={14} color="var(--color-brass)" />
            <span>SLOW LLM INVOCATION ALERTS (&gt;15s) — {slowLlm.length} SPANS</span>
          </div>
        }
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
          {slowLlm.map((s, idx) => (
            <div key={idx} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '8px 12px', background: 'var(--color-paper-raised)', border: '1px solid var(--color-rule)', borderRadius: '2px', fontSize: 'var(--text-xs)' }}>
              <div>
                <div style={{ fontWeight: 800 }}>{s.name}</div>
                <div style={{ color: 'var(--color-ink-soft)' }}>
                  {s.provider} / {s.model} {s.cycle_id ? `· Cycle: ${s.cycle_id}` : ''}
                </div>
              </div>
              <div style={{ textAlign: 'right' }}>
                <div style={{ fontWeight: 800, color: 'var(--color-loss)' }}>{((s.duration_ms ?? 0) / 1000).toFixed(1)}s</div>
                {s.cost_usd != null && <div style={{ color: 'var(--color-ink-soft)' }}>${s.cost_usd.toFixed(4)}</div>}
              </div>
            </div>
          ))}
        </div>
      </Card>
    )}

    <Card header={<span>TRACE SPANS ({traces.length})</span>}>
      {tracesLoading ? (
        <Skeleton height="160px" />
      ) : traces.length === 0 ? (
        <div style={{ textAlign: 'center', padding: '24px', color: 'var(--color-ink-muted)' }}>
          No trace spans found matching current filters.
        </div>
      ) : (
        <div style={{ overflowX: 'auto' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 'var(--text-xs)' }}>
            <thead>
              <tr style={{ borderBottom: '1px solid var(--color-rule)', textAlign: 'left', color: 'var(--color-ink-muted)' }}>
                <th style={{ padding: '6px' }}>NAME / SPAN</th>
                <th style={{ padding: '6px' }}>KIND</th>
                <th style={{ padding: '6px' }}>DURATION</th>
                <th style={{ padding: '6px' }}>STATUS</th>
                <th style={{ padding: '6px' }}>START TIME</th>
                <th style={{ padding: '6px' }}>ACTION</th>
              </tr>
            </thead>
            <tbody>
              {traces.map((span) => {
                const isErr = span.status === 'ERROR';
                return (
                  <tr key={span.span_id} style={{ borderBottom: '1px solid var(--color-rule)' }}>
                    <td style={{ padding: '6px' }}>
                      <div style={{ fontWeight: 700 }}>{span.name}</div>
                      <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)' }}>{span.span_id}</div>
                    </td>
                    <td style={{ padding: '6px' }}>
                      <Badge variant="neutral">{span.kind.toUpperCase()}</Badge>
                    </td>
                    <td style={{ padding: '6px', fontWeight: 700 }}>
                      {span.duration_ms >= 1000 ? `${(span.duration_ms / 1000).toFixed(2)}s` : `${Math.round(span.duration_ms)}ms`}
                    </td>
                    <td style={{ padding: '6px' }}>
                      <Badge variant={isErr ? 'warn' : 'active'}>{span.status}</Badge>
                    </td>
                    <td style={{ padding: '6px', color: 'var(--color-ink-soft)' }}>
                      {span.start_time ? span.start_time.slice(11, 19) : '—'}
                    </td>
                    <td style={{ padding: '6px' }}>
                      <TypewriterButton size="sm" onClick={() => onInspectTrace(span.trace_id)}>
                        <Eye size={10} /> Inspect
                      </TypewriterButton>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Card>

    {selectedTraceId && (
      <Card
        header={
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <span>TRACE HIERARCHY TREE — {selectedTraceId}</span>
            <TypewriterButton size="sm" onClick={() => setSelectedTraceId(null)}>✕ Close</TypewriterButton>
          </div>
        }
      >
        <TraceWaterfallTimeline data={traceTreeData || { trace_id: selectedTraceId, status: 'loading...' }} />
      </Card>
    )}
  </div>
);
