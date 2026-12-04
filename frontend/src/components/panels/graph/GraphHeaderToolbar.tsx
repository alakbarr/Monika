import React from 'react';
import { Loader2, Compass, Sparkles } from 'lucide-react';
import type { GraphCycleItem, GraphStateResponse } from '../../../types/openapi';
import { GraphControls } from './GraphControls';
import { Badge } from '../../ui/Badge';

interface GraphHeaderToolbarProps {
  graphData: GraphStateResponse | null;
  loading: boolean;
  selectedCycle: string;
  onSelectCycle: (cycleId: string) => void;
  selectedSymbol: string;
  onSelectSymbol: (sym: string) => void;
  onOpenSteer: () => void;
  onZoom: (factor: number) => void;
  onReset: () => void;
  onTriggerCycle: () => void;
  triggering: boolean;
  layoutMode: 'compact' | 'wide';
  onChangeLayoutMode: (mode: 'compact' | 'wide') => void;
  autoFit: boolean;
  onToggleAutoFit: () => void;
  triggerMsg: string | null;
}

export const GraphHeaderToolbar: React.FC<GraphHeaderToolbarProps> = ({
  graphData,
  loading,
  selectedCycle,
  onSelectCycle,
  selectedSymbol,
  onSelectSymbol,
  onOpenSteer,
  onZoom,
  onReset,
  onTriggerCycle,
  triggering,
  layoutMode,
  onChangeLayoutMode,
  autoFit,
  onToggleAutoFit,
  triggerMsg,
}) => (
  <>
    <section className="ws-surface">
      <div className="ws-section-head" style={{ padding: '14px 18px' }}>
        <div style={{ display: 'flex', flexDirection: 'column', gap: '3px', minWidth: 0 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
            <span
              style={{
                fontFamily: 'var(--font-mono)',
                fontSize: '11px',
                fontWeight: 600,
                letterSpacing: '0.06em',
                color: 'var(--color-ink-muted)',
              }}
            >
              I. ARCHITECTURAL TOPOLOGY
            </span>
            {graphData && (
              <Badge
                variant={
                  graphData.status === 'completed'
                    ? 'profit'
                    : graphData.status === 'running'
                      ? 'warn'
                      : 'neutral'
                }
                size="sm"
                dot={false}
              >
                {graphData.status?.toUpperCase() || 'IDLE'}
              </Badge>
            )}
          </div>
          <h2
            style={{
              fontFamily: 'var(--font-display)',
              fontSize: '21px',
              fontWeight: 600,
              margin: 0,
              color: 'var(--color-ink)',
              letterSpacing: '-0.015em',
            }}
          >
            LangGraph 5-Stage Architectural Pipeline
          </h2>
        </div>

        {graphData && (
          <div className="ws-kpi-strip" style={{ display: 'inline-flex', width: 'auto', borderRadius: '9px' }}>
            <div className="ws-kpi-cell" style={{ padding: '7px 14px' }}>
              <span className="ws-kpi-label" style={{ fontSize: '10.5px', fontFamily: 'var(--font-mono)' }}>DURATION</span>
              <span className="ws-kpi-val tabular-nums" style={{ fontSize: '14px' }}>
                {((graphData.total_duration_ms ?? 0) / 1000).toFixed(2)}s
              </span>
            </div>
            <div className="ws-kpi-cell" style={{ padding: '7px 14px' }}>
              <span className="ws-kpi-label" style={{ fontSize: '10.5px', fontFamily: 'var(--font-mono)' }}>TOKENS</span>
              <span className="ws-kpi-val tabular-nums" style={{ fontSize: '14px' }}>
                {((graphData.total_tokens?.total ?? 0) / 1000).toFixed(1)}k
              </span>
            </div>
            <div className="ws-kpi-cell" style={{ padding: '7px 14px' }}>
              <span className="ws-kpi-label" style={{ fontSize: '10.5px', fontFamily: 'var(--font-mono)' }}>EST. COST</span>
              <span className="ws-kpi-val tabular-nums" style={{ fontSize: '14px', color: 'var(--color-gain)' }}>
                ${(graphData.total_tokens?.cost_usd ?? 0).toFixed(4)}
              </span>
            </div>
          </div>
        )}
      </div>

      <div className="ws-section-body ws-toolbar" style={{ padding: '10px 18px' }}>
        <div className="ws-toolbar-group">
          <span style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', fontWeight: 600, color: 'var(--color-ink-muted)' }}>CYCLE</span>
          <select
            className="ws-select"
            value={selectedCycle}
            onChange={(e) => onSelectCycle(e.target.value)}
          >
            {(graphData?.available_cycles || []).map((c: GraphCycleItem) => {
              const rawLabel = c.label || c.cycle_id;
              const displayLabel = /\([^)]+\)\s*$/.test(rawLabel)
                ? `${rawLabel} · ${c.status}`
                : `${rawLabel} (${c.status})`;
              return (
                <option key={c.cycle_id} value={c.cycle_id}>
                  {displayLabel}
                </option>
              );
            })}
          </select>

          <span style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', fontWeight: 600, color: 'var(--color-ink-muted)', marginLeft: '4px' }}>
            INSTRUMENT
          </span>
          <select
            className="ws-select"
            value={selectedSymbol}
            onChange={(e) => onSelectSymbol(e.target.value)}
          >
            <option value="">ALL ASSETS (AGGREGATE)</option>
            {(graphData?.available_symbols || []).map((sym: string) => (
              <option key={sym} value={sym}>{sym}</option>
            ))}
          </select>

          {loading && <Loader2 size={14} color="var(--color-ink-muted)" style={{ animation: 'spin 1s linear infinite' }} />}
        </div>

        <div className="ws-toolbar-group">
          <button
            type="button"
            onClick={onOpenSteer}
            title="Inject operator directive into current or next cycle"
            className="ws-btn-subtle"
          >
            <Compass size={13} />
            <span>STEER DIRECTIVE</span>
          </button>
          <GraphControls
            onZoom={onZoom}
            onReset={onReset}
            onTriggerCycle={onTriggerCycle}
            triggering={triggering}
            layoutMode={layoutMode}
            onChangeLayoutMode={onChangeLayoutMode}
            autoFit={autoFit}
            onToggleAutoFit={onToggleAutoFit}
          />
        </div>
      </div>
    </section>

    {triggerMsg && (
      <div
        className="ws-surface"
        style={{
          padding: '10px 14px',
          color: 'var(--color-ink)',
          fontSize: '12px',
          display: 'flex',
          alignItems: 'center',
          gap: '8px',
          fontFamily: 'var(--font-mono)',
        }}
      >
        <Sparkles size={14} color="var(--color-warn)" />
        <span>{triggerMsg}</span>
      </div>
    )}
  </>
);
