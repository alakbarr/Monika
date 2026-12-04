import React from 'react';
import { Workflow } from 'lucide-react';
import type { GraphNodeItem as GraphNode, GraphStateResponse } from '../../../types/openapi';
import { GraphEdge } from './GraphEdge';
import { GraphNodeComponent } from './GraphNode';
import { STAGE_ZONES_COMPACT } from './graphUtils';

interface GraphCanvasSvgProps {
  containerRef: React.RefObject<HTMLDivElement | null>;
  graphData: GraphStateResponse | null;
  loading: boolean;
  layoutMode: 'compact' | 'wide';
  transform: { x: number; y: number; k: number };
  isPanning: boolean;
  autoFit: boolean;
  nodePositions: Record<string, { x: number; y: number }>;
  nodeWidth: number;
  nodeHeight: number;
  selectedNodeId: string | null;
  onSelectNode: (id: string) => void;
  onMouseDown: (e: React.MouseEvent<HTMLDivElement>) => void;
  onMouseMove: (e: React.MouseEvent<HTMLDivElement>) => void;
  onMouseUp: () => void;
  onMouseLeave: () => void;
}

export const GraphCanvasSvg: React.FC<GraphCanvasSvgProps> = ({
  containerRef,
  graphData,
  loading,
  layoutMode,
  transform,
  isPanning,
  autoFit,
  nodePositions,
  nodeWidth,
  nodeHeight,
  selectedNodeId,
  onSelectNode,
  onMouseDown,
  onMouseMove,
  onMouseUp,
  onMouseLeave,
}) => {
  const nodes = graphData?.nodes ?? [];

  return (
    <div
      ref={containerRef}
      onMouseDown={onMouseDown}
      onMouseMove={onMouseMove}
      onMouseUp={onMouseUp}
      onMouseLeave={onMouseLeave}
      className="ws-surface dag-drafting-canvas"
      style={{
        position: 'relative',
        minHeight: '440px',
        height: '100%',
        overflow: 'hidden',
        cursor: isPanning ? 'grabbing' : autoFit ? 'default' : 'grab',
        userSelect: 'none',
      }}
    >
      <div
        style={{
          position: 'absolute',
          inset: 0,
          backgroundImage: 'radial-gradient(circle, var(--color-dag-grid) 1px, transparent 1px)',
          backgroundSize: '24px 24px',
          pointerEvents: 'none',
        }}
      />

      <svg width="100%" height="100%" style={{ display: 'block', overflow: 'visible' }}>
        <defs>
          <marker id="arrow-done" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5" markerHeight="5" orient="auto-start-reverse">
            <path d="M 0 1 L 10 5 L 0 9 z" fill="var(--color-ledger-green)" />
          </marker>
          <marker id="arrow-running" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5" markerHeight="5" orient="auto-start-reverse">
            <path d="M 0 1 L 10 5 L 0 9 z" fill="var(--color-brass)" />
          </marker>
          <marker id="arrow-pending" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5" markerHeight="5" orient="auto-start-reverse">
            <path d="M 0 1 L 10 5 L 0 9 z" fill="var(--color-ink-soft)" opacity="0.6" />
          </marker>
          <marker id="arrow-skipped" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5" markerHeight="5" orient="auto-start-reverse">
            <path d="M 0 1 L 10 5 L 0 9 z" fill="var(--color-ink-muted)" opacity="0.5" />
          </marker>
        </defs>

        <g transform={`translate(${transform.x}, ${transform.y}) scale(${transform.k})`}>
          {graphData && graphData.nodes && graphData.nodes.length > 0 && layoutMode === 'compact' && (
            <>
              {STAGE_ZONES_COMPACT.map((zone) => (
                <g key={zone.id}>
                  <rect
                    x={zone.x}
                    y={zone.y}
                    width={zone.width}
                    height={zone.height}
                    rx="4"
                    fill={zone.id === 'stage-3' || zone.isFortress ? 'var(--color-subgraph-bg)' : 'transparent'}
                    stroke={zone.isFortress ? 'var(--color-brass)' : 'var(--color-rule-strong)'}
                    strokeWidth={zone.isFortress ? '1.15' : '1'}
                    strokeDasharray="4 4"
                  />
                  <line
                    x1={zone.x}
                    y1={zone.y + 34}
                    x2={zone.x + zone.width}
                    y2={zone.y + 34}
                    stroke={zone.isFortress ? 'var(--color-brass)' : 'var(--color-rule)'}
                    strokeWidth="1"
                    strokeDasharray="2 2"
                  />
                  <text x={zone.x + 12} y={zone.y + 16} fill={zone.isFortress ? 'var(--color-brass)' : 'var(--color-ink)'} fontSize="10.5" fontWeight="600" letterSpacing="0.08em" fontFamily="var(--font-precision)">
                    {zone.title}
                  </text>
                  <text x={zone.x + 12} y={zone.y + 28} fill="var(--color-ink-muted)" fontSize="10" letterSpacing="0.06em" fontFamily="var(--font-precision)">
                    {zone.subtitle}
                  </text>
                </g>
              ))}

              <g>
                <line x1={630} y1={188} x2={630} y2={336} stroke="var(--color-brass)" strokeWidth="1.15" strokeDasharray="3 3" markerStart="url(#arrow-running)" markerEnd="url(#arrow-running)" />
                <rect x={562} y={252} width={136} height={20} rx="4" fill="var(--color-paper-raised)" stroke="var(--color-brass)" strokeWidth="0.9" />
                <text x={630} y={265} textAnchor="middle" fill="var(--color-brass)" fontSize="10" fontWeight="600" letterSpacing="0.06em" fontFamily="var(--font-precision)">
                  REBUTTAL LOOP (≤2x)
                </text>
              </g>

              <g transform="translate(1298, 78)">
                <rect x="0" y="0" width={nodeWidth} height={nodeHeight} rx="4" fill="var(--color-paper-raised)" stroke="var(--color-rule)" strokeWidth="1" strokeDasharray="3 3" />
                <text x="10" y="22" fill="var(--color-ink-muted)" fontSize="10" fontWeight="600" letterSpacing="0.08em" fontFamily="var(--font-precision)">
                  SAFETY INVARIANT · §1
                </text>
                <text x="10" y="44" fill="var(--color-ink)" fontSize="13.5" fontWeight="600" fontFamily="var(--font-display)">
                  AI Proposes, Fortress Disposes
                </text>
                <text x="10" y="63" fill="var(--color-ink-soft)" fontSize="10.5" fontFamily="var(--font-precision)">
                  Zero direct LLM socket access.
                </text>
                <line x1="10" y1="75" x2={nodeWidth - 10} y2="75" stroke="var(--color-rule)" strokeWidth="1" />
                <text x="10" y="92" fill="var(--color-ledger-green)" fontSize="9.5" fontWeight="700" letterSpacing="0.02em" fontFamily="var(--font-precision)">
                  FAIL-CLOSED · RISK GATE GUARDED
                </text>
              </g>
            </>
          )}

          {graphData && graphData.nodes && graphData.nodes.length > 0 && layoutMode === 'wide' && (
            <>
              <rect x="885" y="60" width="560" height="415" rx="4" fill="var(--color-subgraph-bg)" stroke="var(--color-rule-strong)" strokeWidth="1" strokeDasharray="4 4" />
              <text x="900" y="82" fill="var(--color-ink-muted)" fontSize="11" fontWeight="600" letterSpacing="0.1em" fontFamily="var(--font-precision)">
                STAGE III — DIALECTIC ARBITRATION (BULL / BEAR / JUDGE)
              </text>
            </>
          )}

          {(graphData?.edges ?? []).map((rawEdge, idx) => {
            const edge = rawEdge as { from: string; to: string };
            const srcPos = nodePositions[edge.from];
            const dstPos = nodePositions[edge.to];
            if (!srcPos || !dstPos) return null;
            const srcNode = nodes.find((n) => n.id === edge.from);
            const dstNode = nodes.find((n) => n.id === edge.to);
            return (
              <GraphEdge
                key={`${edge.from}-${edge.to}-${idx}`}
                fromId={edge.from}
                toId={edge.to}
                srcPos={srcPos}
                dstPos={dstPos}
                srcNode={srcNode}
                dstNode={dstNode}
                nodeWidth={nodeWidth}
                nodeHeight={nodeHeight}
              />
            );
          })}

          {(graphData?.nodes ?? []).map((node: GraphNode) => (
            <GraphNodeComponent
              key={node.id}
              node={node}
              isSelected={selectedNodeId === node.id}
              onSelect={onSelectNode}
              pos={nodePositions[node.id] || { x: 100, y: 100 }}
              nodeWidth={nodeWidth}
              nodeHeight={nodeHeight}
              totalDurationMs={graphData?.total_duration_ms || 0}
            />
          ))}
        </g>
      </svg>

      {(!graphData?.nodes || graphData.nodes.length === 0) && !loading && (
        <div style={{ position: 'absolute', inset: 0, display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: '10px', color: 'var(--color-ink-muted)', pointerEvents: 'none' }}>
          <Workflow size={28} color="var(--color-ink-muted)" />
          <div style={{ fontFamily: 'var(--font-display)', fontSize: '19px', fontWeight: 600, color: 'var(--color-ink)' }}>No Active Pipeline Cycle</div>
          <div style={{ fontSize: '12px', maxWidth: '340px', textAlign: 'center', lineHeight: 1.5 }}>
            The trading pipeline is currently idle. Trigger a manual cycle above or wait for the next scheduled 8-hour graph run.
          </div>
        </div>
      )}

      <div
        className="ws-pill"
        style={{
          position: 'absolute',
          top: 12,
          right: 12,
          background: 'var(--color-canvas)',
          borderColor: 'var(--color-rule)',
          padding: '5px 12px',
          gap: '12px',
          fontSize: '10.5px',
          fontFamily: 'var(--font-mono)',
          letterSpacing: '0.05em',
          color: 'var(--color-ink-secondary)',
          pointerEvents: 'none',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: '5px' }}><span style={{ width: 6, height: 6, borderRadius: '50%', background: 'var(--color-gain)' }} /><span>COMPLETED</span></div>
        <div style={{ display: 'flex', alignItems: 'center', gap: '5px' }}><span style={{ width: 6, height: 6, borderRadius: '50%', background: 'var(--color-warn)' }} /><span>RUNNING</span></div>
        <div style={{ display: 'flex', alignItems: 'center', gap: '5px' }}><span style={{ width: 6, height: 6, borderRadius: '50%', background: 'var(--color-loss)' }} /><span>FAILED</span></div>
        <div style={{ display: 'flex', alignItems: 'center', gap: '5px' }}><span style={{ width: 6, height: 6, borderRadius: '50%', background: 'var(--color-ink-muted)' }} /><span>PENDING</span></div>
      </div>
    </div>
  );
};
