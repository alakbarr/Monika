import React, { useEffect, useState, useCallback } from 'react';
import { Badge } from '../ui/Badge';
import { Skeleton } from '../ui/Skeleton';
import { Zap, Search, RotateCw, ShieldCheck, FileText } from 'lucide-react';
import { api } from '../../lib/api';
import type { SlowLlmSpanItem, CycleLineageResponse } from '../../types/openapi';
import type { TraceSpanItem, TradeTrajectoryItem } from '../../types/ui';
import type { PlaybookNode, PromptCacheCycle, PromptCacheData, ToolStat } from './observability/types';
import { TraceInspectorTab } from './observability/TraceInspectorTab';
import { TrajectoriesTab } from './observability/TrajectoriesTab';
import { LineageTab } from './observability/LineageTab';
import { OverviewMetricsTab } from './observability/OverviewMetricsTab';

export const ObservabilityPanel: React.FC = () => {
  const [activeTab, setActiveTab] = useState<'overview' | 'traces' | 'trajectories' | 'lineage'>('overview');
  const [playbookTree, setPlaybookTree] = useState<PlaybookNode | null>(null);
  const [cacheMetrics, setCacheMetrics] = useState<PromptCacheData | null>(null);
  const [toolLatencies, setToolLatencies] = useState<ToolStat[]>([]);
  const [loading, setLoading] = useState<boolean>(true);

  const [traces, setTraces] = useState<TraceSpanItem[]>([]);
  const [tracesLoaded, setTracesLoaded] = useState<boolean>(false);
  const [slowLlm, setSlowLlm] = useState<SlowLlmSpanItem[]>([]);
  const [tracesLoading, setTracesLoading] = useState<boolean>(false);
  const [filterKind, setFilterKind] = useState<string>('');
  const [filterStatus, setFilterStatus] = useState<string>('');
  const [filterMinDuration, setFilterMinDuration] = useState<string>('');
  const [filterProvider, setFilterProvider] = useState<string>('');
  const [filterModel, setFilterModel] = useState<string>('');
  const [selectedTraceId, setSelectedTraceId] = useState<string | null>(null);
  const [traceTreeData, setTraceTreeData] = useState<unknown | null>(null);

  const [trajectories, setTrajectories] = useState<TradeTrajectoryItem[]>([]);
  const [trajectoriesLoaded, setTrajectoriesLoaded] = useState<boolean>(false);
  const [trajLoading, setTrajLoading] = useState<boolean>(false);
  const [selectedTraj, setSelectedTraj] = useState<TradeTrajectoryItem | null>(null);

  const [lineageCycleId, setLineageCycleId] = useState<string>('');
  const [availableCycles, setAvailableCycles] = useState<string[]>([]);
  const [lineageData, setLineageData] = useState<CycleLineageResponse | null>(null);
  const [lineageLoading, setLineageLoading] = useState<boolean>(false);
  const [selectedSeq, setSelectedSeq] = useState<number | null>(null);
  const [providerOptions, setProviderOptions] = useState<string[]>([
    'gemini',
    'anthropic',
    'openai',
    'groq',
    'openrouter',
    'opencode',
    'antigravity',
  ]);

  const fetchOverviewData = useCallback(async () => {
    try {
      const [treeRes, cacheRes, toolsRes, graphRes, provRes] = await Promise.all([
        api.playbookTree().catch(() => null),
        api.promptCacheMetrics(10).catch(() => null),
        api.toolLatencies().catch(() => null),
        api.graphState().catch(() => null),
        api.configProviders?.().catch(() => null),
      ]);
      if (provRes?.providers?.length) {
        const merged = Array.from(new Set(['gemini', 'anthropic', 'openai', 'groq', 'openrouter', ...provRes.providers.map((p) => p.id)])).sort();
        setProviderOptions(merged);
      }
      if (treeRes) {
        setPlaybookTree({
          name: treeRes.name ?? 'Trading Playbooks',
          type: treeRes.type ?? 'root',
          children: (treeRes.children ?? []) as unknown as PlaybookNode[],
        });
      }
      if (cacheRes) {
        setCacheMetrics({
          overall_hit_rate_pct: cacheRes.overall_hit_rate_pct ?? 0,
          total_cached_tokens: cacheRes.total_cached_tokens ?? 0,
          total_input_tokens: cacheRes.total_input_tokens ?? 0,
          total_cache_creation_tokens: cacheRes.total_cache_creation_tokens ?? 0,
          cycles: (cacheRes.cycles ?? []) as unknown as PromptCacheCycle[],
        });
      }
      if (toolsRes?.tools) setToolLatencies(toolsRes.tools as unknown as ToolStat[]);
      if (graphRes?.available_cycles && Array.isArray(graphRes.available_cycles)) {
        const cids = graphRes.available_cycles.map((c) => c.cycle_id);
        if (cids.length > 0) {
          setAvailableCycles(cids);
          setLineageCycleId(cids[0]);
        }
      }
    } catch (err) {
      console.error('Failed to load observability data:', err);
    } finally {
      setLoading(false);
    }
  }, []);

  const fetchTraces = useCallback(async () => {
    setTracesLoading(true);
    try {
      const [searchRes, slowRes] = await Promise.all([
        api.searchTraces({
          kind: filterKind || undefined,
          status: filterStatus || undefined,
          min_duration_ms: filterMinDuration ? Number(filterMinDuration) : undefined,
          provider: filterProvider || undefined,
          model: filterModel || undefined,
          limit: 100,
        }).catch(() => ({ count: 0, spans: [] })),
        api.slowLlmCalls(15000, 20).catch(() => ({ threshold_ms: 15000, count: 0, spans: [] })),
      ]);
      setTraces((searchRes.spans || []) as unknown as TraceSpanItem[]);
      setSlowLlm(slowRes.spans || []);
    } catch (err) {
      console.error('Failed to fetch traces:', err);
    } finally {
      setTracesLoaded(true);
      setTracesLoading(false);
    }
  }, [filterKind, filterStatus, filterMinDuration, filterProvider, filterModel]);

  const fetchTrajectories = useCallback(async () => {
    setTrajLoading(true);
    try {
      const res = await api.tradeTrajectories(50);
      const trajList = (res.trajectories || []) as unknown as TradeTrajectoryItem[];
      setTrajectories(trajList);
      if (trajList.length > 0 && !selectedTraj) {
        setSelectedTraj(trajList[0]);
      }
    } catch (err) {
      console.error('Failed to load trajectories:', err);
    } finally {
      setTrajectoriesLoaded(true);
      setTrajLoading(false);
    }
  }, [selectedTraj]);

  const fetchLineage = useCallback(async (cycleId?: string, seq?: number) => {
    const cid = cycleId || lineageCycleId;
    if (!cid) return;
    setLineageLoading(true);
    try {
      const res = await api.cycleLineage(cid, seq);
      setLineageData(res);
    } catch (err) {
      console.error('Failed to load decision lineage:', err);
      setLineageData(null);
    } finally {
      setLineageLoading(false);
    }
  }, [lineageCycleId]);

  useEffect(() => {
    fetchOverviewData();
  }, [fetchOverviewData]);

  useEffect(() => {
    if (activeTab === 'traces') {
      fetchTraces();
    } else if (activeTab === 'trajectories') {
      fetchTrajectories();
    } else if (activeTab === 'lineage') {
      fetchLineage();
    }
  }, [activeTab, fetchTraces, fetchTrajectories, fetchLineage]);

  const handleInspectTrace = async (traceId: string) => {
    setSelectedTraceId(traceId);
    try {
      const res = await api.traceTree(traceId);
      setTraceTreeData(res);
    } catch (err) {
      console.error(`Failed to fetch trace tree for ${traceId}:`, err);
      setTraceTreeData(null);
    }
  };

  if (loading) {
    return (
      <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
        <section className="ws-surface">
          <div className="ws-section-body"><Skeleton height="200px" /></div>
        </section>
        <section className="ws-surface">
          <div className="ws-section-body"><Skeleton height="200px" /></div>
        </section>
      </div>
    );
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px', fontFamily: 'var(--font-sans)' }}>
      <section className="ws-surface">
        <div className="ws-section-head" style={{ padding: '14px 18px' }}>
          <div style={{ minWidth: 0 }}>
            <span
              style={{
                fontFamily: 'var(--font-mono)',
                fontSize: '11px',
                fontWeight: 600,
                letterSpacing: '0.06em',
                color: 'var(--color-ink-muted)',
              }}
            >
              I. TELEMETRY WATERFALL &amp; CRYPTOGRAPHIC LINEAGE
            </span>
            <h2
              style={{
                fontFamily: 'var(--font-display)',
                fontSize: '21px',
                fontWeight: 600,
                margin: '2px 0 0 0',
                color: 'var(--color-ink)',
                letterSpacing: '-0.015em',
              }}
            >
              Span Telemetry, Trade Trajectories &amp; SHA-256 Provenance
            </h2>
          </div>
          <Badge variant="neutral" dot={false}>CRYPTOGRAPHIC AUDIT CHAIN</Badge>
        </div>

        <div className="ws-section-body ws-toolbar" style={{ padding: '10px 18px' }}>
          <div className="ws-seg-group" style={{ flexWrap: 'wrap' }}>
            <button
              type="button"
              className={`ws-seg-btn ${activeTab === 'overview' ? 'ws-seg-btn--active' : ''}`}
              style={{ display: 'inline-flex', alignItems: 'center', gap: '6px' }}
              onClick={() => setActiveTab('overview')}
            >
              <Zap size={12} />
              <span>METRICS &amp; PLAYBOOKS</span>
            </button>
            <button
              type="button"
              className={`ws-seg-btn ${activeTab === 'traces' ? 'ws-seg-btn--active' : ''}`}
              style={{ display: 'inline-flex', alignItems: 'center', gap: '6px' }}
              onClick={() => setActiveTab('traces')}
            >
              <Search size={12} />
              <span>{tracesLoaded ? `TRACE INSPECTOR (${traces.length})` : 'TRACE INSPECTOR'}</span>
            </button>
            <button
              type="button"
              className={`ws-seg-btn ${activeTab === 'trajectories' ? 'ws-seg-btn--active' : ''}`}
              style={{ display: 'inline-flex', alignItems: 'center', gap: '6px' }}
              onClick={() => setActiveTab('trajectories')}
            >
              <FileText size={12} />
              <span>{trajectoriesLoaded ? `TRAJECTORY BROWSER (${trajectories.length})` : 'TRAJECTORY BROWSER'}</span>
            </button>
            <button
              type="button"
              className={`ws-seg-btn ${activeTab === 'lineage' ? 'ws-seg-btn--active' : ''}`}
              style={{ display: 'inline-flex', alignItems: 'center', gap: '6px' }}
              onClick={() => setActiveTab('lineage')}
            >
              <ShieldCheck size={12} />
              <span>DECISION LINEAGE &amp; SHA-256</span>
            </button>
          </div>

          <div className="ws-toolbar-group">
            {activeTab === 'traces' && (
              <button type="button" className="ws-btn-subtle" onClick={fetchTraces} disabled={tracesLoading}>
                <RotateCw size={12} className={tracesLoading ? 'animate-spin' : ''} />
                <span>REFRESH TRACES</span>
              </button>
            )}
            {activeTab === 'trajectories' && (
              <button type="button" className="ws-btn-subtle" onClick={fetchTrajectories} disabled={trajLoading}>
                <RotateCw size={12} className={trajLoading ? 'animate-spin' : ''} />
                <span>REFRESH TRAJECTORIES</span>
              </button>
            )}
            {activeTab === 'lineage' && (
              <button
                type="button"
                className="ws-btn-subtle"
                onClick={() => fetchLineage(lineageCycleId, selectedSeq || undefined)}
                disabled={lineageLoading}
              >
                <RotateCw size={12} className={lineageLoading ? 'animate-spin' : ''} />
                <span>REFRESH LINEAGE</span>
              </button>
            )}
          </div>
        </div>
      </section>

      {activeTab === 'traces' ? (
        <TraceInspectorTab
          traces={traces}
          slowLlm={slowLlm}
          tracesLoading={tracesLoading}
          filterKind={filterKind}
          setFilterKind={setFilterKind}
          filterStatus={filterStatus}
          setFilterStatus={setFilterStatus}
          filterMinDuration={filterMinDuration}
          setFilterMinDuration={setFilterMinDuration}
          filterProvider={filterProvider}
          setFilterProvider={setFilterProvider}
          filterModel={filterModel}
          setFilterModel={setFilterModel}
          fetchTraces={fetchTraces}
          selectedTraceId={selectedTraceId}
          setSelectedTraceId={setSelectedTraceId}
          traceTreeData={traceTreeData}
          onInspectTrace={handleInspectTrace}
          providerOptions={providerOptions}
        />
      ) : activeTab === 'trajectories' ? (
        <TrajectoriesTab
          trajectories={trajectories}
          trajLoading={trajLoading}
          selectedTraj={selectedTraj}
          onSelectTraj={setSelectedTraj}
        />
      ) : activeTab === 'lineage' ? (
        <LineageTab
          availableCycles={availableCycles}
          lineageCycleId={lineageCycleId}
          setLineageCycleId={setLineageCycleId}
          lineageData={lineageData}
          lineageLoading={lineageLoading}
          selectedSeq={selectedSeq}
          setSelectedSeq={setSelectedSeq}
          fetchLineage={fetchLineage}
        />
      ) : (
        <OverviewMetricsTab cacheMetrics={cacheMetrics} playbookTree={playbookTree} toolLatencies={toolLatencies} />
      )}
    </div>
  );
};
