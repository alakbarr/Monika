import React from 'react';
import { Badge } from '../../ui/Badge';
import { BookOpen, Zap, Clock, ChevronRight, GitBranch } from 'lucide-react';
import type { PlaybookNode, PromptCacheData, ToolStat } from './types';
import { HarnessTelemetryCard } from './HarnessTelemetryCard';

interface OverviewMetricsTabProps {
  cacheMetrics: PromptCacheData | null;
  playbookTree: PlaybookNode | null;
  toolLatencies: ToolStat[];
}

export const OverviewMetricsTab: React.FC<OverviewMetricsTabProps> = ({
  cacheMetrics,
  playbookTree,
  toolLatencies,
}) => (
  <>
    <section className="ws-surface">
      <div className="ws-section-head">
        <span className="ws-section-title">
          <Zap size={16} color="var(--color-gain)" />
          <span>PROMPT CACHE EFFICIENCY &amp; HIT RATE LEDGER</span>
        </span>
      </div>
      <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
        <div className="ws-kpi-strip">
          <div className="ws-kpi-cell">
            <span className="ws-kpi-label">Overall Cache Hit Rate</span>
            <span
              className="ws-kpi-val tabular-nums"
              style={{
                fontSize: '22px',
                color: (cacheMetrics?.overall_hit_rate_pct || 0) >= 80 ? 'var(--color-gain)' : 'var(--color-ink)',
              }}
            >
              {cacheMetrics?.overall_hit_rate_pct?.toFixed(1) || 0}%
            </span>
          </div>
          <div className="ws-kpi-cell">
            <span className="ws-kpi-label">Total Cached Tokens</span>
            <span className="ws-kpi-val tabular-nums" style={{ fontSize: '20px' }}>
              {cacheMetrics?.total_cached_tokens?.toLocaleString('en-US') || 0}
            </span>
          </div>
          <div className="ws-kpi-cell">
            <span className="ws-kpi-label">Total Input Tokens</span>
            <span className="ws-kpi-val tabular-nums" style={{ fontSize: '20px' }}>
              {cacheMetrics?.total_input_tokens?.toLocaleString('en-US') || 0}
            </span>
          </div>
        </div>

        {cacheMetrics?.cycles && cacheMetrics.cycles.length > 0 && (
          <div>
            <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', marginBottom: '8px', textTransform: 'uppercase', letterSpacing: '0.05em', fontFamily: 'var(--font-mono)', fontWeight: 600 }}>
              RECENT CYCLE HIT RATE TREND
            </div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
              {cacheMetrics.cycles.slice(0, 5).map((c) => (
                <div
                  key={c.cycle_id}
                  className="ws-mini-card"
                  style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '8px 12px' }}
                >
                  <span style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', color: 'var(--color-ink)' }}>{c.cycle_id}</span>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
                    <div style={{ width: '130px', height: '6px', background: 'var(--color-canvas)', border: '1px solid var(--color-rule-soft)', borderRadius: '999px', overflow: 'hidden' }}>
                      <div style={{ width: `${Math.min(100, c.hit_rate_pct)}%`, height: '100%', background: c.hit_rate_pct >= 80 ? 'var(--color-gain)' : 'var(--color-warn)' }} />
                    </div>
                    <span className="tabular-nums" style={{ width: '46px', textAlign: 'right', fontWeight: 600, fontSize: '12px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink)' }}>
                      {c.hit_rate_pct}%
                    </span>
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>
    </section>

    <section className="ws-surface">
      <div className="ws-section-head">
        <span className="ws-section-title">
          <GitBranch size={16} color="var(--color-warn)" />
          <span>AUTONOMOUS MICRO-PLAYBOOK LINEAGE TREE</span>
        </span>
      </div>
      <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
        {playbookTree?.children && playbookTree.children.length > 0 ? (
          playbookTree.children.map((group) => (
            <div key={group.name} className="ws-mini-card" style={{ padding: '12px 14px' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '8px', fontWeight: 700, fontSize: '13px', marginBottom: '10px', color: 'var(--color-warn)', fontFamily: 'var(--font-mono)' }}>
                <BookOpen size={15} />
                <span>{group.name}</span>
                <Badge variant="neutral" dot={false}>{group.children?.length || 0} PLAYBOOKS</Badge>
              </div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: '6px', paddingLeft: '14px' }}>
                {group.children?.map((p, idx) => (
                  <div
                    key={idx}
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      padding: '7px 10px',
                      background: 'var(--color-canvas)',
                      border: '1px solid var(--color-rule-soft)',
                      borderRadius: '8px',
                      fontSize: '12.5px',
                    }}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                      <ChevronRight size={14} color="var(--color-ink-muted)" />
                      <span style={{ fontWeight: 500, color: 'var(--color-ink)' }}>{p.name}</span>
                      {p.win_rate !== undefined && p.win_rate > 0 && (
                        <span className="tabular-nums" style={{ color: 'var(--color-gain)', fontSize: '12px', fontFamily: 'var(--font-mono)' }}>
                          ({p.win_rate.toFixed(0)}% WR)
                        </span>
                      )}
                    </div>
                    <Badge variant={p.status === 'active' || p.status === 'golden' ? 'profit' : p.status === 'stale' ? 'warn' : 'neutral'} dot={false}>
                      {p.status?.toUpperCase() || 'ACTIVE'}
                    </Badge>
                  </div>
                ))}
              </div>
            </div>
          ))
        ) : (
          <div style={{ color: 'var(--color-ink-muted)', fontSize: '12.5px', textAlign: 'center', padding: '20px', fontFamily: 'var(--font-mono)' }}>
            No active or compiled micro-playbooks found.
          </div>
        )}
      </div>
    </section>

    <section className="ws-surface">
      <div className="ws-section-head">
        <span className="ws-section-title">
          <Clock size={16} color="var(--color-warn)" />
          <span>TOOL HANDLER EXECUTION LATENCY DISTRIBUTION</span>
        </span>
      </div>
      <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
        {toolLatencies.length > 0 ? (
          toolLatencies.map((tool) => (
            <div key={tool.tool_name} className="ws-mini-card" style={{ padding: '10px 12px' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '6px', flexWrap: 'wrap', gap: '8px' }}>
                <span style={{ fontFamily: 'var(--font-mono)', fontSize: '12.5px', fontWeight: 700, color: 'var(--color-ink)' }}>{tool.tool_name}</span>
                <div className="tabular-nums" style={{ display: 'flex', gap: '12px', fontSize: '11.5px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
                  <span>calls: <b>{tool.call_count}</b></span>
                  <span>avg: <b>{tool.avg_ms}ms</b></span>
                  <span>p90: <b>{tool.p90_ms}ms</b></span>
                </div>
              </div>
              <div style={{ display: 'flex', height: '7px', borderRadius: '999px', overflow: 'hidden', gap: '1px', background: 'var(--color-canvas)', border: '1px solid var(--color-rule-soft)' }}>
                {Object.entries(tool.buckets || {}).map(([bucket, count]) => {
                  const pct = tool.call_count > 0 ? (count / tool.call_count) * 100 : 0;
                  if (pct <= 0) return null;
                  const color = bucket === '<50ms' ? 'var(--color-gain)' : bucket === '50-200ms' ? 'var(--color-warn)' : bucket === '200-500ms' ? 'var(--color-warn)' : 'var(--color-loss)';
                  return <div key={bucket} title={`${bucket}: ${count} calls (${pct.toFixed(1)}%)`} style={{ width: `${pct}%`, background: color }} />;
                })}
              </div>
            </div>
          ))
        ) : (
          <div style={{ color: 'var(--color-ink-muted)', fontSize: '12.5px', textAlign: 'center', padding: '20px', fontFamily: 'var(--font-mono)' }}>
            No tool latency telemetry recorded in current session.
          </div>
        )}
      </div>
    </section>

    <HarnessTelemetryCard />
  </>
);
