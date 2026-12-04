import React, { useCallback, useEffect, useState } from 'react';
import { Badge } from '../../ui/Badge';
import { api } from '../../../lib/api';
import { useDashboardStore } from '../../../store/dashboardStore';
import type { HarnessCycleResponse, HarnessLibraryResponse, HarnessTreeResponse } from '../../../types/openapi';
import { Cpu, RotateCw } from 'lucide-react';

export const HarnessTelemetryCard: React.FC = () => {
  const userRole = useDashboardStore((s) => s.userRole);
  const canRunCycle = userRole === 'operator' || userRole === 'admin';
  const [tree, setTree] = useState<HarnessTreeResponse | null>(null);
  const [library, setLibrary] = useState<HarnessLibraryResponse | null>(null);
  const [lastCycle, setLastCycle] = useState<HarnessCycleResponse | null>(null);
  const [busy, setBusy] = useState(false);

  const loadHarness = useCallback(async () => {
    const [tRes, lRes] = await Promise.all([
      api.harnessTree().catch(() => null),
      api.harnessLibrary().catch(() => null),
    ]);
    if (tRes) setTree(tRes);
    if (lRes) setLibrary(lRes);
  }, []);

  useEffect(() => {
    loadHarness();
  }, [loadHarness]);

  const handleRunCycle = async () => {
    setBusy(true);
    try {
      const cycleRes = await api.triggerHarnessCycle();
      setLastCycle(cycleRes);
      await loadHarness();
    } catch {
      // Keep existing telemetry if trigger fails or unauthorized
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="ws-surface">
      <div className="ws-section-head">
        <span className="ws-section-title">
          <Cpu size={16} color="var(--color-warn)" />
          <span>RECURSIVE HARNESS TELEMETRY (8-COMPONENT TREE)</span>
        </span>
        <div className="ws-toolbar-group">
          <Badge variant={tree?.status === 'ok' ? 'profit' : 'neutral'} dot={false}>
            {tree?.total_components ?? 0} COMPONENTS · {library?.total_domains ?? 0} DOMAINS
          </Badge>
          <button type="button" className="ws-btn-subtle" disabled={!canRunCycle || busy} onClick={handleRunCycle}>
            <RotateCw size={12} className={busy ? 'animate-spin' : ''} />
            <span>{busy ? 'RUNNING...' : 'RUN HARNESS CYCLE'}</span>
          </button>
        </div>
      </div>

      <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
        <div className="ws-kpi-strip">
          <div className="ws-kpi-cell">
            <span className="ws-kpi-label" style={{ fontFamily: 'var(--font-mono)' }}>SURFACE</span>
            <span className="ws-kpi-val" style={{ fontSize: '14px' }}>{tree?.surface_name || 'monika_agent'}</span>
          </div>
          <div className="ws-kpi-cell">
            <span className="ws-kpi-label" style={{ fontFamily: 'var(--font-mono)' }}>ALWAYS-ON CHARS</span>
            <span className="ws-kpi-val tabular-nums" style={{ fontSize: '14px' }}>
              {tree?.always_on_chars ?? 0} / {tree?.always_on_max_chars ?? 0}
            </span>
          </div>
          <div className="ws-kpi-cell">
            <span className="ws-kpi-label" style={{ fontFamily: 'var(--font-mono)' }}>PROPOSAL LIBRARY</span>
            <span className="ws-kpi-val" style={{ fontSize: '14px' }}>{library?.total_domains ?? 0} domains tracked</span>
          </div>
        </div>

        {tree?.components && tree.components.length > 0 && (
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px' }}>
            {tree.components.slice(0, 8).map((comp, idx) => (
              <span key={`hc-${idx}`} className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>
                {String(comp.name || comp.id || `component_${idx + 1}`)}
              </span>
            ))}
          </div>
        )}

        {lastCycle && (
          <div
            style={{
              padding: '10px 12px',
              background: 'var(--color-gain-bg)',
              border: '1px solid var(--color-gain-border)',
              borderRadius: '8px',
              fontSize: '12px',
              fontFamily: 'var(--font-mono)',
              color: 'var(--color-ink)',
            }}
          >
            Run #{lastCycle.run_id} ({lastCycle.domain}) → {lastCycle.chosen_candidate} · Score {Number(lastCycle.composite_score ?? 0).toFixed(3)} · Modified: {lastCycle.was_modified ? 'YES' : 'NO'}
          </div>
        )}
      </div>
    </section>
  );
};
