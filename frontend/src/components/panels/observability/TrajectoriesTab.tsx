import React from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import { Skeleton } from '../../ui/Skeleton';
import { FileText, CornerDownRight } from 'lucide-react';
import type { TradeTrajectoryItem } from '../../../types/ui';

const renderTrajectoryStage = (stageData: unknown) => {
  const entries = stageData && typeof stageData === 'object' ? Object.entries(stageData as Record<string, unknown>) : [];
  if (entries.length === 0) {
    return (
      <div style={{ padding: '10px 12px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', borderRadius: '2px', fontSize: '11px', color: 'var(--color-ink-muted)' }}>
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
            <div key={k} style={{ padding: '8px 10px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', borderRadius: '2px', display: 'flex', flexDirection: 'column', gap: '4px' }}>
              <span style={{ fontSize: '11px', fontWeight: 700, color: 'var(--color-ink-muted)', textTransform: 'uppercase', letterSpacing: '0.06em' }}>
                {k.replace(/_/g, ' ')}
              </span>
              {isObj ? (
                <div style={{ display: 'flex', flexDirection: 'column', gap: '3px', fontSize: '11px', color: 'var(--color-ink)' }}>
                  {Object.entries(v).map(([sk, sv]) => (
                    <div key={sk} style={{ display: 'flex', justifyContent: 'space-between', gap: '6px' }}>
                      <span style={{ color: 'var(--color-ink-soft)' }}>{sk}:</span>
                      <span style={{ fontWeight: 700, textAlign: 'right', wordBreak: 'break-word' }}>
                        {typeof sv === 'object' && sv !== null ? JSON.stringify(sv) : String(sv ?? '—')}
                      </span>
                    </div>
                  ))}
                </div>
              ) : (
                <span style={{ fontSize: '12px', fontWeight: 700, color: 'var(--color-ink)', wordBreak: 'break-word' }}>
                  {String(v ?? '—')}
                </span>
              )}
            </div>
          );
        })}
      </div>
      <details style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>
        <summary style={{ cursor: 'pointer', fontWeight: 700, color: 'var(--color-ink-soft)' }}>
          [INSPECT RAW JSON PAYLOAD ▸]
        </summary>
        <pre style={{ margin: '6px 0 0 0', padding: '8px 10px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', borderRadius: '2px', fontSize: '11px', whiteSpace: 'pre-wrap', maxHeight: '140px', overflowY: 'auto' }}>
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
  <div style={{ display: 'grid', gridTemplateColumns: selectedTraj ? '1fr 1.2fr' : '1fr', gap: '16px' }}>
    <Card header={<span>RECORDED TRADE TRAJECTORIES ({trajectories.length})</span>}>
      {trajLoading ? (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
          <Skeleton height="60px" />
          <Skeleton height="60px" />
          <Skeleton height="60px" />
        </div>
      ) : trajectories.length === 0 ? (
        <div style={{ padding: '32px', textAlign: 'center', color: 'var(--color-ink-muted)', fontSize: '13px' }}>
          No trade trajectories recorded in logs yet.
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', maxHeight: '680px', overflowY: 'auto' }}>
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
                  padding: '10px 14px',
                  background: isSelected ? 'var(--color-surface-active, rgba(232, 185, 74, 0.08))' : 'var(--color-surface)',
                  border: isSelected ? '1px solid var(--color-brass)' : '1px solid var(--color-rule)',
                  borderRadius: '2px',
                  cursor: 'pointer',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: '6px',
                  transition: 'all 0.15s ease',
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                    <span style={{ fontWeight: 800, fontSize: '13px', color: 'var(--color-ink)' }}>{traj.symbol}</span>
                    <Badge variant={isBuy ? 'profit' : isSell ? 'loss' : 'neutral'}>{decisionStr}</Badge>
                    {traj.ticket && <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>#{traj.ticket}</span>}
                  </div>
                  {traj.pnl_pct !== null && traj.pnl_pct !== undefined ? (
                    <span style={{ fontWeight: 700, fontSize: '12px', color: traj.pnl_pct >= 0 ? 'var(--color-profit)' : 'var(--color-loss)' }}>
                      {traj.pnl_pct >= 0 ? `+${traj.pnl_pct.toFixed(2)}%` : `${traj.pnl_pct.toFixed(2)}%`}
                    </span>
                  ) : (
                    <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>OPEN</span>
                  )}
                </div>

                <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                  <span>{traj.timestamp ? new Date(traj.timestamp).toLocaleString() : '—'}</span>
                  {traj.mae_points !== null && traj.mae_points !== undefined && (
                    <span>MAE: {traj.mae_points}pt | MFE: {traj.mfe_points}pt</span>
                  )}
                </div>

                {traj.reflection_tags && traj.reflection_tags.length > 0 && (
                  <div style={{ display: 'flex', gap: '4px', flexWrap: 'wrap', marginTop: '2px' }}>
                    {traj.reflection_tags.map((t: string) => (
                      <span key={t} style={{ fontSize: '11px', padding: '1px 5px', background: 'var(--color-bg)', border: '1px solid var(--color-rule)', borderRadius: '2px', color: 'var(--color-ink-soft)' }}>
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
    </Card>

    {selectedTraj && (
      <Card
        header={
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <FileText size={16} color="var(--color-brass)" />
              <span>TRAJECTORY TRACE: {selectedTraj.symbol} #{selectedTraj.ticket || 'UNFILLED'}</span>
            </div>
            <Badge variant={(selectedTraj.decision ?? '').includes('BUY') ? 'profit' : 'loss'}>
              {selectedTraj.decision ?? 'WAIT'}
            </Badge>
          </div>
        }
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: '14px', maxHeight: '680px', overflowY: 'auto' }}>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: '8px', padding: '8px 12px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', borderRadius: '2px', fontSize: '12px' }}>
            <div>
              <span style={{ color: 'var(--color-ink-muted)', display: 'block', fontSize: '11px' }}>TIMESTAMP</span>
              <b>{selectedTraj.timestamp ? new Date(selectedTraj.timestamp).toLocaleString() : '—'}</b>
            </div>
            <div>
              <span style={{ color: 'var(--color-ink-muted)', display: 'block', fontSize: '11px' }}>PNL REALIZED</span>
              <b style={{ color: (selectedTraj.pnl_pct || 0) >= 0 ? 'var(--color-profit)' : 'var(--color-loss)' }}>
                {selectedTraj.pnl_pct !== null && selectedTraj.pnl_pct !== undefined ? `${selectedTraj.pnl_pct.toFixed(2)}%` : 'PENDING'}
              </b>
            </div>
            <div>
              <span style={{ color: 'var(--color-ink-muted)', display: 'block', fontSize: '11px' }}>MAE / MFE</span>
              <b>{selectedTraj.mae_points ?? '-'} / {selectedTraj.mfe_points ?? '-'}</b>
            </div>
          </div>

          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '12px', fontWeight: 800, color: 'var(--color-brass)', marginBottom: '6px' }}>
              <CornerDownRight size={13} /> STAGE 1: FUNDAMENTAL MACRO BRIEF
            </div>
            {renderTrajectoryStage(selectedTraj.fundamental_brief)}
          </div>
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '12px', fontWeight: 800, color: 'var(--color-brass)', marginBottom: '6px' }}>
              <CornerDownRight size={13} /> STAGE 2: SPECIALIST PIPELINE OUTPUTS
            </div>
            {renderTrajectoryStage(selectedTraj.specialist_outputs)}
          </div>
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '12px', fontWeight: 800, color: 'var(--color-brass)', marginBottom: '6px' }}>
              <CornerDownRight size={13} /> STAGE 3: DIALECTIC DEBATE VERDICT
            </div>
            {renderTrajectoryStage(selectedTraj.debate_verdict)}
          </div>
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '12px', fontWeight: 800, color: 'var(--color-brass)', marginBottom: '6px' }}>
              <CornerDownRight size={13} /> STAGE 4 &amp; 5: RISK GATE &amp; EXECUTION
            </div>
            {renderTrajectoryStage({ risk: selectedTraj.risk_decision, execution: selectedTraj.execution_details })}
          </div>
        </div>
      </Card>
    )}
  </div>
);
