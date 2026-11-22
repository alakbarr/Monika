import React from 'react';
import { Loader2, Compass, Sparkles } from 'lucide-react';
import type { GraphCycleItem, GraphStateResponse } from '../../../types/openapi';
import { GraphControls } from './GraphControls';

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
    <div
      className="editorial-section swiss-crosshair"
      style={{
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
        background: 'var(--color-paper-raised)',
        padding: '14px 18px',
        border: '1px solid var(--color-rule)',
        flexWrap: 'wrap',
        gap: '12px',
      }}
    >
      <div>
        <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
          <span className="editorial-kicker">I. ARCHITECTURAL TOPOLOGY</span>
          {graphData && (
            <span
              style={{
                fontSize: '11px',
                fontFamily: 'var(--font-precision)',
                fontWeight: 600,
                padding: '1px 6px',
                letterSpacing: '0.06em',
                color:
                  graphData.status === 'completed'
                    ? 'var(--color-ledger-green)'
                    : graphData.status === 'running'
                      ? 'var(--color-brass)'
                      : 'var(--color-ink-muted)',
                border: `1px solid ${
                  graphData.status === 'completed'
                    ? 'var(--color-ledger-green)'
                    : graphData.status === 'running'
                      ? 'var(--color-brass)'
                      : 'var(--color-rule)'
                }`,
              }}
            >
              {graphData.status?.toUpperCase() || 'IDLE'}
            </span>
          )}
        </div>
        <h2 style={{ fontFamily: 'var(--font-display)', fontSize: '22px', fontWeight: 400, margin: '2px 0 0 0', color: 'var(--color-ink)' }}>
          LangGraph 5-Stage Architectural Pipeline
        </h2>

        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', marginTop: 8, flexWrap: 'wrap' }}>
          <span className="editorial-kicker">CYCLE</span>
          <select
            value={selectedCycle}
            onChange={(e) => onSelectCycle(e.target.value)}
            style={{ background: 'var(--color-paper)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)', padding: '3px 8px', fontSize: '11px', fontFamily: 'var(--font-precision)', cursor: 'pointer', outline: 'none' }}
          >
            {(graphData?.available_cycles || []).map((c: GraphCycleItem) => (
              <option key={c.cycle_id} value={c.cycle_id}>
                {c.label || c.cycle_id} ({c.status})
              </option>
            ))}
          </select>

          <span className="editorial-kicker" style={{ marginLeft: '6px' }}>INSTRUMENT</span>
          <select
            value={selectedSymbol}
            onChange={(e) => onSelectSymbol(e.target.value)}
            style={{ background: 'var(--color-paper)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)', padding: '3px 8px', fontSize: '11px', fontFamily: 'var(--font-precision)', cursor: 'pointer', outline: 'none' }}
          >
            <option value="">ALL ASSETS (AGGREGATE)</option>
            {(graphData?.available_symbols || []).map((sym: string) => (
              <option key={sym} value={sym}>{sym}</option>
            ))}
          </select>

          {loading && <Loader2 size={13} color="var(--color-ink-muted)" style={{ animation: 'spin 1s linear infinite' }} />}
        </div>
      </div>

      {graphData && (
        <div style={{ display: 'flex', alignItems: 'center', border: '1px solid var(--color-rule)', background: 'var(--color-paper)' }}>
          <div style={{ padding: '6px 12px', borderRight: '1px solid var(--color-rule)' }}>
            <span className="editorial-kicker" style={{ display: 'block' }}>DURATION</span>
            <span className="tabular-nums" style={{ fontSize: '12px', fontWeight: 600, fontFamily: 'var(--font-precision)', color: 'var(--color-ink)' }}>
              {((graphData.total_duration_ms ?? 0) / 1000).toFixed(2)}s
            </span>
          </div>
          <div style={{ padding: '6px 12px', borderRight: '1px solid var(--color-rule)' }}>
            <span className="editorial-kicker" style={{ display: 'block' }}>TOKENS</span>
            <span className="tabular-nums" style={{ fontSize: '12px', fontWeight: 600, fontFamily: 'var(--font-precision)', color: 'var(--color-ink)' }}>
              {((graphData.total_tokens?.total ?? 0) / 1000).toFixed(1)}k
            </span>
          </div>
          <div style={{ padding: '6px 12px' }}>
            <span className="editorial-kicker" style={{ display: 'block' }}>EST. COST</span>
            <span className="tabular-nums" style={{ fontSize: '12px', fontWeight: 600, fontFamily: 'var(--font-precision)', color: 'var(--color-ledger-green)' }}>
              ${(graphData.total_tokens?.cost_usd ?? 0).toFixed(4)}
            </span>
          </div>
        </div>
      )}

      <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
        <button onClick={onOpenSteer} title="Inject operator directive into current or next cycle" className="editorial-btn editorial-btn--ghost">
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

    {triggerMsg && (
      <div style={{ padding: '8px 14px', background: 'var(--color-paper-raised)', border: '1px solid var(--color-rule-strong)', color: 'var(--color-ink)', fontSize: '12px', display: 'flex', alignItems: 'center', gap: '8px', fontFamily: 'var(--font-precision)' }}>
        <Sparkles size={14} color="var(--color-accent)" />
        {triggerMsg}
      </div>
    )}
  </>
);
