import React from 'react';
import { Card } from '../../ui/Card';
import type { BenchmarkQuadrantResponse } from '../../../types/openapi';

interface BenchmarkQuadrantCardProps {
  quadrant: BenchmarkQuadrantResponse | null;
}

export const BenchmarkQuadrantCard: React.FC<BenchmarkQuadrantCardProps> = ({ quadrant }) => {
  const points = (quadrant?.points || []).filter((p) => !p.is_error);
  if (!quadrant || points.length === 0) {
    return null;
  }

  const maxCost = Math.max(...points.map((p) => Number(p.cost_usd || 0)), 0.0001);

  return (
    <Card title="COST VS QUALITY & LATENCY QUADRANT">
      <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)', marginBottom: '8px' }}>
        Run #{quadrant.run_id} · Top-left offers maximum quality per USD
      </div>
      <div style={{ display: 'grid', gridTemplateColumns: 'minmax(260px, 1fr) 260px', gap: '14px', alignItems: 'center' }}>
        <svg viewBox="0 0 340 160" width="100%" height="160" aria-label="Benchmark Cost Quality Quadrant">
          <line x1="36" y1="14" x2="36" y2="134" stroke="var(--color-rule)" strokeWidth="1" />
          <line x1="36" y1="134" x2="324" y2="134" stroke="var(--color-rule)" strokeWidth="1" />
          <text x="6" y="20" fontSize="9" fill="var(--color-ink-muted)">10.0</text>
          <text x="12" y="136" fontSize="9" fill="var(--color-ink-muted)">0.0</text>
          <text x="150" y="152" fontSize="9" fill="var(--color-ink-muted)">COST (USD) →</text>
          {points.map((pt, idx) => {
            const modelName = String(pt.model_name || 'unknown');
            const taskId = String(pt.task_id || '');
            const costUsd = Number(pt.cost_usd || 0);
            const score = Math.max(0, Math.min(1, Number(pt.overall_score || 0)));
            const latency = Number(pt.latency_s || 0);
            const x = 44 + (costUsd / maxCost) * 265;
            const y = 128 - score * 108;
            const r = Math.max(4, Math.min(10, 4 + latency));
            return (
              <g key={`${modelName}-${taskId}-${idx}`}>
                <circle cx={x} cy={y} r={r} fill="var(--color-moss)" fillOpacity="0.65" stroke="var(--color-ink)" strokeWidth="0.8">
                  <title>{`${modelName} (${taskId}): ${(score * 10).toFixed(1)}/10 · $${costUsd.toFixed(5)} · ${latency.toFixed(2)}s`}</title>
                </circle>
              </g>
            );
          })}
        </svg>

        <div style={{ maxHeight: '150px', overflowY: 'auto', fontSize: 'var(--text-xs)', display: 'flex', flexDirection: 'column', gap: '4px' }}>
          {points.slice(0, 8).map((pt, idx) => {
            const modelName = String(pt.model_name || 'unknown');
            return (
              <div key={`${modelName}-${idx}`} style={{ display: 'flex', justifyContent: 'space-between', borderBottom: '1px solid var(--color-rule-soft)', paddingBottom: '2px' }}>
                <span style={{ fontFamily: 'var(--font-precision)', fontWeight: 600 }}>{modelName}</span>
                <span>{(Number(pt.overall_score || 0) * 10).toFixed(1)} · ${Number(pt.cost_usd || 0).toFixed(4)}</span>
              </div>
            );
          })}
        </div>
      </div>
    </Card>
  );
};
