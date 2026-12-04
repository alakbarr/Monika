// ==============================================================================
// File: src/components/charts/candlestick/ChartStatusBar.tsx
// Description: Status bar for SMC telemetry, order blocks, and AI model projections.
// ==============================================================================

import React from 'react';
import type { ActivePositionOverlay, AiProposalOverlay } from '../../../types/ui';

interface ChartStatusBarProps {
  symbol: string;
  structureData: {
    order_blocks?: Array<unknown>;
    fair_value_gaps?: Array<unknown>;
    structure_breaks?: Array<unknown>;
    breaks?: Array<unknown>;
    liquidity_pools?: Array<unknown>;
    timesfm_cone?: { drift?: number } | null;
  } | null;
  activePositions: ActivePositionOverlay[];
  latestAiProposal: AiProposalOverlay | null;
}

export const ChartStatusBar: React.FC<ChartStatusBarProps> = ({
  symbol,
  structureData,
  activePositions,
  latestAiProposal,
}) => {
  const symbolPosCount = activePositions.filter(
    (p) => p.symbol.toUpperCase() === symbol.toUpperCase()
  ).length;

  return (
    <div
      style={{
        display: 'flex',
        justifyContent: 'space-between',
        alignItems: 'center',
        flexWrap: 'wrap',
        gap: '8px',
        borderTop: '1px solid var(--color-rule-soft)',
        background: 'var(--color-well)',
        padding: '8px 14px',
        flexShrink: 0,
      }}
    >
      <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
        <span
          style={{
            color: 'var(--color-ink-muted)',
            fontSize: '11px',
            fontWeight: 600,
            fontFamily: 'var(--font-sans)',
            marginRight: '2px',
          }}
        >
          SMC Telemetry
        </span>
        <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>
          {structureData?.order_blocks?.length || 0} OBS
        </span>
        <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>
          {structureData?.fair_value_gaps?.length || 0} FVGS
        </span>
        <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>
          {structureData?.structure_breaks?.length || structureData?.breaks?.length || 0} BREAKS
        </span>
        {structureData?.liquidity_pools && (
          <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>
            {structureData.liquidity_pools.length} LIQ POOLS
          </span>
        )}
        {structureData?.timesfm_cone && typeof structureData.timesfm_cone.drift === 'number' && (
          <span className="ws-pill ws-pill--warn" style={{ fontFamily: 'var(--font-mono)' }}>
            TIMESFM {structureData.timesfm_cone.drift >= 0 ? '▲ BULL' : '▼ BEAR'} (
            {(structureData.timesfm_cone.drift * 100).toFixed(2)}%)
          </span>
        )}
      </div>

      <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
        {symbolPosCount > 0 && (
          <span className="ws-pill ws-pill--gain" style={{ fontFamily: 'var(--font-mono)' }}>
            {symbolPosCount} POS ACTIVE
          </span>
        )}
        {latestAiProposal && latestAiProposal.symbol.toUpperCase() === symbol.toUpperCase() && (
          <span className="ws-pill ws-pill--warn" style={{ fontFamily: 'var(--font-mono)' }}>
            AI {latestAiProposal.decision.toUpperCase()}
            {latestAiProposal.confidence ? ` (${(latestAiProposal.confidence * 100).toFixed(0)}%)` : ''}
          </span>
        )}
      </div>
    </div>
  );
};
