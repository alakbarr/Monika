import React, { useState } from 'react';
import { sounds } from '../../lib/soundEffects';
import { LayoutGrid, ListFilter, Sparkles } from 'lucide-react';

interface FactorHeatmapProps {
  data: Record<string, {
    win_rate: number;
    total: number;
    wins: number;
    assessment: string;
    p_value?: number;
    significant?: boolean;
  }>;
  isLive?: boolean;
}

const FACTOR_LABELS: Record<string, string> = {
  fundamental_bias: 'Fundamental Macro Bias',
  dxy_confirms: 'DXY Confluence Alignment',
  d1_trend: 'Daily (D1) Trend Direction',
  rsi_neutral: 'RSI Momentum Neutrality',
  near_fvg: 'Fair Value Gap (FVG) Zone',
  near_order_block: 'Institutional Order Block',
  in_ote_zone: 'OTE Fibonacci Retracement',
  near_sr_zone: 'Key Support / Resistance',
  cot_aligned: 'COT Institutional Positioning',
  vix_ok: 'CBOE VIX Volatility Regime',
  post_event_entry: 'Post-Macro Event Timing',
  session_prime: 'London / NY Prime Session',
};

const getAssessmentTone = (assessment: string): string => {
  if (assessment === 'STRONG_PREDICTOR') return 'ws-pill--gain';
  if (assessment === 'NEGATIVE_PREDICTOR') return 'ws-pill--loss';
  return 'ws-pill--warn';
};

export const FactorHeatmap: React.FC<FactorHeatmapProps> = ({ data, isLive }) => {
  const [viewMode, setViewMode] = useState<'matrix' | 'list'>('matrix');
  const [filterSignificantOnly, setFilterSignificantOnly] = useState<boolean>(false);

  const rawEntries = Object.entries(data || {});

  const filtered = rawEntries.filter(([, stats]) => {
    if (filterSignificantOnly) {
      return stats.assessment === 'STRONG_PREDICTOR' || stats.assessment === 'NEGATIVE_PREDICTOR' || stats.significant;
    }
    return true;
  });

  const sorted = [...filtered].sort(([, a], [, b]) => {
    const wrA = a.win_rate <= 1 && a.total > 0 ? a.win_rate * 100 : a.win_rate;
    const wrB = b.win_rate <= 1 && b.total > 0 ? b.win_rate * 100 : b.win_rate;
    return wrB - wrA;
  });

  const computeIC = (winRatePct: number): number => {
    const p = winRatePct / 100;
    return Math.max(-1, Math.min(1, 2 * (p - 0.5)));
  };

  const isStaticFallback =
    isLive === false || (isLive === undefined && rawEntries.length > 0 && rawEntries.every(([, s]) => s.total === 0));

  if (rawEntries.length === 0) {
    return (
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: '8px',
          fontSize: '12px',
          color: 'var(--color-ink-muted)',
        }}
      >
        <span>No confluence factor attribution recorded for current sample yet.</span>
        {isStaticFallback && (
          <span className="ws-pill ws-pill--warn" style={{ fontFamily: 'var(--font-mono)' }}>
            [ STATIC BASELINE ESTIMATE — NOT LIVE ROLLING CORRELATION ]
          </span>
        )}
      </div>
    );
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
      <div className="ws-toolbar">
        <div className="ws-toolbar-group">
          <div className="ws-seg-group" style={{ padding: '2px' }}>
            <button
              type="button"
              onClick={() => { sounds.playClick('toggle'); setViewMode('matrix'); }}
              className={`ws-seg-btn ${viewMode === 'matrix' ? 'ws-seg-btn--active' : ''}`}
              style={{ height: '24px', display: 'inline-flex', alignItems: 'center', gap: '4px', fontSize: '11.5px' }}
            >
              <LayoutGrid size={12} /> 2D MATRIX
            </button>
            <button
              type="button"
              onClick={() => { sounds.playClick('toggle'); setViewMode('list'); }}
              className={`ws-seg-btn ${viewMode === 'list' ? 'ws-seg-btn--active' : ''}`}
              style={{ height: '24px', display: 'inline-flex', alignItems: 'center', gap: '4px', fontSize: '11.5px' }}
            >
              <ListFilter size={12} /> RANKED LIST
            </button>
          </div>

          {isStaticFallback && (
            <span className="ws-pill ws-pill--warn" style={{ fontFamily: 'var(--font-mono)' }}>
              [ STATIC BASELINE ESTIMATE — NOT LIVE ROLLING CORRELATION ]
            </span>
          )}
        </div>

        <button
          type="button"
          onClick={() => {
            sounds.playClick('toggle');
            setFilterSignificantOnly(!filterSignificantOnly);
          }}
          className={`ws-chip ${filterSignificantOnly ? 'ws-chip--active' : ''}`}
          style={{ display: 'inline-flex', alignItems: 'center', gap: '5px' }}
        >
          <Sparkles size={12} />
          <span>{filterSignificantOnly ? 'SHOWING SIGNIFICANT ONLY (FDR)' : 'ALL FACTORS'}</span>
        </button>
      </div>

      {sorted.length === 0 ? (
        <div style={{ padding: '14px', textAlign: 'center', color: 'var(--color-ink-muted)', fontSize: '12px' }}>
          No factors matching filter criteria.
        </div>
      ) : viewMode === 'matrix' ? (
        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fill, minmax(215px, 1fr))',
            gap: '10px',
          }}
        >
          {sorted.map(([factor, stats]) => {
            const winRatePct = stats.win_rate <= 1 && stats.total > 0 ? stats.win_rate * 100 : stats.win_rate;
            const ic = computeIC(winRatePct);
            const isHigh = winRatePct >= 55;
            const isLow = winRatePct < 45;

            const bgHeat = isHigh
              ? 'var(--color-gain-bg)'
              : isLow
                ? 'var(--color-loss-bg)'
                : 'var(--color-warn-bg)';

            const borderColor = isHigh
              ? 'var(--color-gain-border)'
              : isLow
                ? 'var(--color-loss-border)'
                : 'var(--color-warn-border)';

            const textBadgeColor = isHigh
              ? 'var(--color-gain)'
              : isLow
                ? 'var(--color-loss)'
                : 'var(--color-warn)';

            return (
              <div
                key={factor}
                style={{
                  background: bgHeat,
                  border: `1px solid ${borderColor}`,
                  borderRadius: '10px',
                  padding: '11px 12px',
                  display: 'flex',
                  flexDirection: 'column',
                  justifyContent: 'space-between',
                  gap: '8px',
                }}
              >
                <div>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '6px', marginBottom: '3px' }}>
                    <span style={{ fontSize: '12px', fontWeight: 600, color: 'var(--color-ink)', lineHeight: 1.3 }}>
                      {FACTOR_LABELS[factor] || factor}
                    </span>
                    {stats.significant && (
                      <span title="Statistically significant via Benjamini-Hochberg FDR test" style={{ cursor: 'help' }}>
                        <Sparkles size={12} color="var(--color-warn)" />
                      </span>
                    )}
                  </div>
                  <div style={{ fontSize: '10.5px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
                    <code>{factor}</code>
                  </div>
                </div>

                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-end', borderTop: '1px solid var(--color-rule-soft)', paddingTop: '6px' }}>
                  <div>
                    <span className="tabular-nums" style={{ fontSize: '18px', fontWeight: 700, fontFamily: 'var(--font-mono)', color: textBadgeColor }}>
                      {winRatePct.toFixed(1)}%
                    </span>
                    <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)', display: 'block', fontFamily: 'var(--font-mono)' }}>
                      {stats.wins}/{stats.total} trades
                    </span>
                  </div>

                  <div style={{ textAlign: 'right', fontFamily: 'var(--font-mono)' }}>
                    <div style={{ fontSize: '11px', fontWeight: 700, color: ic >= 0 ? 'var(--color-gain)' : 'var(--color-loss)' }}>
                      IC: {ic >= 0 ? `+${ic.toFixed(2)}` : ic.toFixed(2)}
                    </div>
                    {stats.p_value != null && (
                      <div style={{ fontSize: '10.5px', color: 'var(--color-ink-muted)' }}>
                        p={stats.p_value.toFixed(3)}
                      </div>
                    )}
                  </div>
                </div>

                {stats.assessment && (
                  <div>
                    <span className={`ws-pill ${getAssessmentTone(stats.assessment)}`} style={{ fontSize: '10px' }}>
                      {stats.assessment.replace('_', ' ')}
                    </span>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
          {sorted.map(([factor, stats]) => {
            const winRatePct = stats.win_rate <= 1 && stats.total > 0 ? stats.win_rate * 100 : stats.win_rate;
            const ic = computeIC(winRatePct);
            const isHigh = winRatePct >= 55;
            const isMed = winRatePct >= 45;
            const color = isHigh
              ? 'var(--color-gain)'
              : isMed
                ? 'var(--color-warn)'
                : 'var(--color-loss)';
            const barWidth = `${Math.min(100, Math.max(0, winRatePct))}%`;

            return (
              <div key={factor}>
                <div
                  style={{
                    display: 'flex',
                    justifyContent: 'space-between',
                    alignItems: 'center',
                    marginBottom: '4px',
                    gap: '8px',
                    flexWrap: 'wrap',
                  }}
                >
                  <span style={{ fontSize: '12px', color: 'var(--color-ink)', fontWeight: 600, display: 'inline-flex', alignItems: 'center', gap: '8px' }}>
                    {FACTOR_LABELS[factor] || factor}
                    {stats.assessment && (
                      <span className={`ws-pill ${getAssessmentTone(stats.assessment)}`} style={{ fontSize: '10px' }}>
                        {stats.assessment.replace('_', ' ')}
                      </span>
                    )}
                  </span>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '10px', fontFamily: 'var(--font-mono)' }}>
                    <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                      IC: {ic >= 0 ? `+${ic.toFixed(2)}` : ic.toFixed(2)}
                    </span>
                    <span className="tabular-nums" style={{ fontSize: '12px', color, fontWeight: 700 }}>
                      {winRatePct.toFixed(1)}% ({stats.wins}/{stats.total})
                    </span>
                  </div>
                </div>
                <div
                  style={{
                    height: '6px',
                    background: 'var(--color-well)',
                    border: '1px solid var(--color-rule-soft)',
                    borderRadius: '999px',
                    overflow: 'hidden',
                  }}
                >
                  <div
                    style={{
                      height: '100%',
                      width: barWidth,
                      background: color,
                      borderRadius: '999px',
                      transition: 'width 200ms ease-out',
                    }}
                  />
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
};
