import React, { useCallback, useEffect, useState } from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import { TypewriterButton } from '../../ui/TypewriterButton';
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
    <Card
      header={
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', width: '100%', flexWrap: 'wrap', gap: '8px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', fontFamily: 'var(--font-precision)', fontWeight: 700, fontSize: 'var(--text-body-md)' }}>
            <Cpu size={17} color="var(--color-brass)" />
            <span>RECURSIVE HARNESS TELEMETRY (8-COMPONENT TREE)</span>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <Badge variant={tree?.status === 'ok' ? 'profit' : 'neutral'}>
              {tree?.total_components ?? 0} COMPONENTS · {library?.total_domains ?? 0} DOMAINS
            </Badge>
            <TypewriterButton size="sm" disabled={!canRunCycle || busy} onClick={handleRunCycle}>
              <RotateCw size={12} /> {busy ? 'RUNNING...' : 'RUN HARNESS CYCLE'}
            </TypewriterButton>
          </div>
        </div>
      }
    >
      <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: '10px' }}>
          <div style={{ padding: '10px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', borderRadius: '2px' }}>
            <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>SURFACE</div>
            <div style={{ fontSize: '14px', fontWeight: 700 }}>{tree?.surface_name || 'monika_agent'}</div>
          </div>
          <div style={{ padding: '10px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', borderRadius: '2px' }}>
            <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>ALWAYS-ON CHARS</div>
            <div style={{ fontSize: '14px', fontWeight: 700 }}>
              {tree?.always_on_chars ?? 0} / {tree?.always_on_max_chars ?? 0}
            </div>
          </div>
          <div style={{ padding: '10px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', borderRadius: '2px' }}>
            <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>PROPOSAL LIBRARY</div>
            <div style={{ fontSize: '14px', fontWeight: 700 }}>{library?.total_domains ?? 0} domains tracked</div>
          </div>
        </div>

        {tree?.components && tree.components.length > 0 && (
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px' }}>
            {tree.components.slice(0, 8).map((comp, idx) => (
              <Badge key={`hc-${idx}`} variant="neutral" size="sm">
                {String(comp.name || comp.id || `component_${idx + 1}`)}
              </Badge>
            ))}
          </div>
        )}

        {lastCycle && (
          <div style={{ padding: '10px 12px', background: 'var(--color-gain-bg)', border: '1px solid var(--color-profit)', borderRadius: '2px', fontSize: '12px', fontFamily: 'var(--font-mono)' }}>
            Run #{lastCycle.run_id} ({lastCycle.domain}) → {lastCycle.chosen_candidate} · Score {Number(lastCycle.composite_score ?? 0).toFixed(3)} · Modified: {lastCycle.was_modified ? 'YES' : 'NO'}
          </div>
        )}
      </div>
    </Card>
  );
};
