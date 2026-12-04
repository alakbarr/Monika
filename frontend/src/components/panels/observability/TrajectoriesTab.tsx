import React from 'react';
import { Badge } from '../../ui/Badge';
import { Skeleton } from '../../ui/Skeleton';
import { FileText, CornerDownRight } from 'lucide-react';
import type { TradeTrajectoryItem } from '../../../types/ui';

const renderTrajectoryStage = (stageData: unknown) => {
  const entries = stageData && typeof stageData === 'object' ? Object.entries(stageData as Record<string, unknown>) : [];
  if (entries.length === 0) {
    return (
      <div className="ws-mini-card" style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
        — No structured telemetry recorded for this stage —
      </div>
    );
  }
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))', gap: '8px' }}>
        {entries.map(([k, v]) => {
          const isObj = typeof v === 'object' && v !== null;
          return (
            <div key={k} className="ws-mini-card" style={{ padding: '9px 11px', display: 'flex', flexDirection: 'column', gap: '4px' }}>
              <span style={{ fontSize: '10.5px', fontWeight: 600, color: 'var(--color-ink-muted)', textTransform: 'uppercase', letterSpacing: '0.05em', fontFamily: 'var(--font-mono)' }}>
                {k.replace(/_/g, ' ')}
              </span>
              {isObj ? (
                <div style={{ display: 'flex', flexDirection: 'column', gap: '3px', fontSize: '11.5px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink)' }}>
                  {Object.entries(v).map(([sk, sv]) => (
                    <div key={sk} style={{ display: 'flex', justifyContent: 'space-between', gap: '6px' }}>
                      <span style={{ color: 'var(--color-ink-secondary)' }}>{sk}:</span>
                      <span className="tabular-nums" style={{ fontWeight: 600, textAlign: 'right', wordBreak: 'break-word' }}>
                        {typeof sv === 'object' && sv !== null ? JSON.stringify(sv) : String(sv ?? '—')}
                      </span>
                    </div>
                  ))}
                </div>
              ) : (
                <span style={{ fontSize: '12px', fontWeight: 700, fontFamily: 'var(--font-mono)', color: 'var(--color-ink)', wordBreak: 'break-word' }}>
                  {String(v ?? '—')}
                </span>
              )}
            </div>
          );
        })}
      </div>
      <details style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
        <summary style={{ cursor: 'pointer', fontWeight: 600, color: 'var(--color-ink-secondary)' }}>
          [INSPECT RAW JSON PAYLOAD ▸]
        </summary>
        <pre
          style={{
            margin: '6px 0 0 0',
            padding: '10px 12px',
            background: 'var(--color-well-sunken)',
            border: '1px solid var(--color-rule-soft)',
            borderRadius: '8px',
            fontSize: '11px',
            whiteSpace: 'pre-wrap',
            maxHeight: '160px',
            overflowY: 'auto',
            color: 'var(--color-ink)',
          }}
        >
          <code>{JSON.stringify(stageData, null, 2)}</code>
        </pre>
      </details>
    </div>
  );
};

interface TrajectoriesTabProps {
  trajectories: TradeTrajectoryItem[];
  trajLoading: boolean;
  selectedTraj: TradeTrajectoryItem | null;
  onSelectTraj: (traj: TradeTrajectoryItem) => void;
}

export const TrajectoriesTab: React.FC<TrajectoriesTabProps> = ({
  trajectories,
  trajLoading,
  selectedTraj,
  onSelectTraj,
}) => (
  <div className={selectedTraj ? 'ws-sys-split-grid' : undefined} style={selectedTraj ? undefined : { display: 'grid', gridTemplateColumns: '1fr', gap: '16px' }}>
    <section
      className="ws-surface"
      style={{
        display: 'flex',
        flexDirection: 'column',
        maxHeight: 'clamp(420px, calc(100vh - 280px), 680px)',
      }}
    >
      <div className="ws-section-head" style={{ flexShrink: 0 }}>
        <span className="ws-section-title">RECORDED TRADE TRAJECTORIES ({trajectories.length})</span>
      </div>
      <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', padding: '14px 16px' }}>
        {trajLoading ? (
          <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
            <Skeleton height="60px" />
            <Skeleton height="60px" />
            <Skeleton height="60px" />
          </div>
        ) : trajectories.length === 0 ? (
          <div style={{ padding: '28px', textAlign: 'center', color: 'var(--color-ink-muted)', fontSize: '12.5px' }}>
            No trade trajectories recorded in logs yet.
          </div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', paddingBottom: '12px' }}>
            {trajectories.map((traj, idx) => {
              const isSelected = selectedTraj?.ticket === traj.ticket && selectedTraj?.timestamp === traj.timestamp;
              const decisionStr = traj.decision ?? 'WAIT';
              const isBuy = decisionStr.includes('BUY');
              const isSell = decisionStr.includes('SELL');
              return (
                <div
                  key={idx}
                  onClick={() => onSelectTraj(traj)}
                  style={{
                    padding: '10px 12px',
                    background: isSelected ? 'var(--color-canvas)' : 'var(--color-well)',
                    border: `1px solid ${isSelected ? 'var(--color-rule-strong)' : 'var(--color-rule-soft)'}`,
                    borderRadius: '9px',
                    boxShadow: isSelected ? '0 1px 4px rgba(0, 0, 0, 0.08)' : 'none',
                    cursor: 'pointer',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: '6px',
                    transition: 'border-color 120ms ease, background 120ms ease',
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                      <span style={{ fontWeight: 700, fontSize: '13px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink)' }}>{traj.symbol}</span>
                      <Badge variant={isBuy ? 'profit' : isSell ? 'loss' : 'neutral'}>{decisionStr}</Badge>
                      {traj.ticket && <span className="tabular-nums" style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>#{traj.ticket}</span>}
                    </div>
                    {traj.pnl_pct !== null && traj.pnl_pct !== undefined ? (
                      <span className="tabular-nums" style={{ fontWeight: 700, fontSize: '12px', fontFamily: 'var(--font-mono)', color: traj.pnl_pct >= 0 ? 'var(--color-gain)' : 'var(--color-loss)' }}>
                        {traj.pnl_pct >= 0 ? `+${traj.pnl_pct.toFixed(2)}%` : `${traj.pnl_pct.toFixed(2)}%`}
                      </span>
                    ) : (
                      <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>OPEN</span>
                    )}
                  </div>

                  <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
                    <span>{traj.timestamp ? new Date(traj.timestamp).toLocaleString() : '—'}</span>
                    {traj.mae_points !== null && traj.mae_points !== undefined && (
                      <span>MAE: {traj.mae_points}pt | MFE: {traj.mfe_points}pt</span>
                    )}
                  </div>

                  {traj.reflection_tags && traj.reflection_tags.length > 0 && (
                    <div style={{ display: 'flex', gap: '4px', flexWrap: 'wrap', marginTop: '2px' }}>
                      {traj.reflection_tags.map((t: string) => (
                        <span key={t} className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>
                          #{t}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </section>

    {selectedTraj && (
      <section
        className="ws-surface"
        style={{
          display: 'flex',
          flexDirection: 'column',
          maxHeight: 'clamp(420px, calc(100vh - 280px), 680px)',
        }}
      >
        <div className="ws-section-head" style={{ flexShrink: 0 }}>
          <span className="ws-section-title">
            <FileText size={15} color="var(--color-warn)" />
            <span>TRAJECTORY TRACE: {selectedTraj.symbol} #{selectedTraj.ticket || 'UNFILLED'}</span>
          </span>
          <Badge variant={(selectedTraj.decision ?? '').includes('BUY') ? 'profit' : 'loss'}>
            {selectedTraj.decision ?? 'WAIT'}
          </Badge>
        </div>

        <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', padding: '14px 16px' }}>
          <div style={{ display: 'flex', flexDirection: 'column', gap: '14px', paddingBottom: '20px' }}>
            <div className="ws-kpi-strip">
              <div className="ws-kpi-cell" style={{ padding: '10px 12px' }}>
                <span className="ws-kpi-label" style={{ fontFamily: 'var(--font-mono)' }}>TIMESTAMP</span>
                <span className="ws-kpi-val tabular-nums" style={{ fontSize: '12.5px' }}>
                  {selectedTraj.timestamp ? new Date(selectedTraj.timestamp).toLocaleString() : '—'}
                </span>
              </div>
              <div className="ws-kpi-cell" style={{ padding: '10px 12px' }}>
                <span className="ws-kpi-label" style={{ fontFamily: 'var(--font-mono)' }}>PNL REALIZED</span>
                <span
                  className="ws-kpi-val tabular-nums"
                  style={{ fontSize: '12.5px', color: (selectedTraj.pnl_pct || 0) >= 0 ? 'var(--color-gain)' : 'var(--color-loss)' }}
                >
                  {selectedTraj.pnl_pct !== null && selectedTraj.pnl_pct !== undefined ? `${selectedTraj.pnl_pct.toFixed(2)}%` : 'PENDING'}
                </span>
              </div>
              <div className="ws-kpi-cell" style={{ padding: '10px 12px' }}>
                <span className="ws-kpi-label" style={{ fontFamily: 'var(--font-mono)' }}>MAE / MFE</span>
                <span className="ws-kpi-val tabular-nums" style={{ fontSize: '12.5px' }}>
                  {selectedTraj.mae_points ?? '-'} / {selectedTraj.mfe_points ?? '-'}
                </span>
              </div>
            </div>

            <div>
              <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '11.5px', fontWeight: 700, fontFamily: 'var(--font-mono)', color: 'var(--color-warn)', marginBottom: '6px' }}>
                <CornerDownRight size={13} /> STAGE 1: FUNDAMENTAL MACRO BRIEF
              </div>
              {renderTrajectoryStage(selectedTraj.fundamental_brief)}
            </div>
            <div>
              <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '11.5px', fontWeight: 700, fontFamily: 'var(--font-mono)', color: 'var(--color-warn)', marginBottom: '6px' }}>
                <CornerDownRight size={13} /> STAGE 2: SPECIALIST PIPELINE OUTPUTS
              </div>
              {renderTrajectoryStage(selectedTraj.specialist_outputs)}
            </div>
            <div>
              <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '11.5px', fontWeight: 700, fontFamily: 'var(--font-mono)', color: 'var(--color-warn)', marginBottom: '6px' }}>
                <CornerDownRight size={13} /> STAGE 3: DIALECTIC DEBATE VERDICT
              </div>
              {renderTrajectoryStage(selectedTraj.debate_verdict)}
            </div>
            <div>
              <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '11.5px', fontWeight: 700, fontFamily: 'var(--font-mono)', color: 'var(--color-warn)', marginBottom: '6px' }}>
                <CornerDownRight size={13} /> STAGE 4 &amp; 5: RISK GATE &amp; EXECUTION
              </div>
              {renderTrajectoryStage({ risk: selectedTraj.risk_decision, execution: selectedTraj.execution_details })}
            </div>
          </div>
        </div>
      </section>
    )}
  </div>
);
