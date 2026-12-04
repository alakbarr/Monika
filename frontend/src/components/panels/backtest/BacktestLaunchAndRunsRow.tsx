import React from 'react';
import { Skeleton } from '../../ui/Skeleton';
import { Play, Layers, Activity, TrendingUp } from 'lucide-react';
import type { BacktestRunItem } from '../../../types/openapi';

interface BacktestLaunchAndRunsRowProps {
  formDays: number;
  setFormDays: (v: number) => void;
  formMode: string;
  setFormMode: (v: string) => void;
  formEquity: number;
  setFormEquity: (v: number) => void;
  formStepHours: number;
  setFormStepHours: (v: number) => void;
  launching: boolean;
  launchMsg: { type: 'ok' | 'err'; text: string } | null;
  onLaunch: (e: React.FormEvent) => void;
  runs: BacktestRunItem[];
  loading: boolean;
  selectedRunId: number | null;
  onSelectRun: (id: number) => void;
}

const fieldLabelStyle: React.CSSProperties = {
  display: 'block',
  fontSize: '11px',
  fontWeight: 600,
  color: 'var(--color-ink-muted)',
  marginBottom: '4px',
};

const PIPELINE_STEPS = [
  { step: '01 · PIT INGESTION', title: 'Causal Bar & Tick Slice', desc: 'Strict bar-close cutoffs prevent future leak.' },
  { step: '02 · DIALECTIC GRAPH', title: 'Multi-Agent Committee', desc: 'Bull/Bear debate + Judge thesis synthesis.' },
  { step: '03 · MECHANICAL FORTRESS', title: 'Deterministic RiskGate', desc: 'Decimal lot sizing, drawdown & RoR guard.' },
  { step: '04 · QUANT TEARSHEET', title: 'Out-of-Sample Attribution', desc: 'Sortino, Calmar, CVaR 95% & Wilson CI.' },
];

export const BacktestLaunchAndRunsRow: React.FC<BacktestLaunchAndRunsRowProps> = ({
  formDays,
  setFormDays,
  formMode,
  setFormMode,
  formEquity,
  setFormEquity,
  formStepHours,
  setFormStepHours,
  launching,
  launchMsg,
  onLaunch,
  runs,
  loading,
  selectedRunId,
  onSelectRun,
}) => (
  <div className="ws-lab-split">
    <div className="ws-surface">
      <div className="ws-section-head">
        <div style={{ display: 'flex', alignItems: 'center', gap: '7px' }}>
          <Play size={13} color="var(--color-gain)" />
          <span className="ws-section-title">LAUNCH NEW SIMULATION</span>
        </div>
      </div>

      <div className="ws-section-body">
        <form onSubmit={onLaunch} style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(135px, 1fr))', gap: '10px' }}>
            <div>
              <label htmlFor="backtest-lookback" style={fieldLabelStyle}>LOOKBACK WINDOW (DAYS)</label>
              <input
                id="backtest-lookback"
                type="number"
                className="ws-field-control ws-field-control--full tabular-nums"
                min={1}
                max={365}
                value={formDays}
                onChange={(e) => setFormDays(Number(e.target.value))}
              />
            </div>

            <div>
              <label htmlFor="backtest-mode" style={fieldLabelStyle}>SIMULATION MODE</label>
              <select
                id="backtest-mode"
                className="ws-field-control ws-field-control--full"
                value={formMode}
                onChange={(e) => setFormMode(e.target.value)}
              >
                <option value="full">Full Simulation (Point-in-Time)</option>
                <option value="replay">Tick Replay Mode</option>
                <option value="walk_forward">Walk-Forward Purged</option>
              </select>
            </div>

            <div>
              <label htmlFor="backtest-equity" style={fieldLabelStyle}>INITIAL EQUITY ($)</label>
              <input
                id="backtest-equity"
                type="number"
                className="ws-field-control ws-field-control--full tabular-nums"
                min={100}
                step={500}
                value={formEquity}
                onChange={(e) => setFormEquity(Number(e.target.value))}
              />
            </div>

            <div>
              <label htmlFor="backtest-step" style={fieldLabelStyle}>STEP (HOURS)</label>
              <input
                id="backtest-step"
                type="number"
                className="ws-field-control ws-field-control--full tabular-nums"
                min={1}
                max={24}
                value={formStepHours}
                onChange={(e) => setFormStepHours(Number(e.target.value))}
              />
            </div>
          </div>

          {launchMsg && (
            <div
              style={{
                padding: '8px 10px',
                borderRadius: '8px',
                fontSize: '12px',
                background: launchMsg.type === 'ok' ? 'var(--color-gain-bg)' : 'var(--color-loss-bg)',
                color: launchMsg.type === 'ok' ? 'var(--color-gain)' : 'var(--color-loss)',
                border: `1px solid ${launchMsg.type === 'ok' ? 'var(--color-gain-border)' : 'var(--color-loss-border)'}`,
              }}
            >
              {launchMsg.text}
            </div>
          )}

          <button type="submit" className="ws-btn-primary" disabled={launching} style={{ width: '100%' }}>
            <Play size={12} /> {launching ? 'QUEUING BACKTEST...' : 'START BACKTEST RUN'}
          </button>
        </form>
      </div>
    </div>

    <div className="ws-surface">
      <div className="ws-section-head">
        <span className="ws-section-title">HISTORICAL BACKTEST RUNS ({runs.length})</span>
        <span className="ws-section-sub">Click a run to inspect trade ledger</span>
      </div>

      {loading ? (
        <div className="ws-section-body">
          <Skeleton height="180px" />
        </div>
      ) : runs.length === 0 ? (
        <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              flexWrap: 'wrap',
              gap: '10px',
              paddingBottom: '12px',
              borderBottom: '1px solid var(--color-rule-soft)',
            }}
          >
            <div>
              <div style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', fontWeight: 600, color: 'var(--color-warn)', letterSpacing: '0.06em' }}>
                ARCHITECTURAL SIMULATION BLUEPRINT · STANDBY
              </div>
              <div style={{ fontSize: '12px', color: 'var(--color-ink-muted)', marginTop: '4px' }}>
                No historical replay runs recorded yet. Select a preset below or configure parameters on the left.
              </div>
            </div>
            <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>0 RUNS IN LEDGER</span>
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: '10px' }}>
            {PIPELINE_STEPS.map((stage) => (
              <div key={stage.step} className="ws-mini-card">
                <div style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', fontWeight: 600, color: 'var(--color-warn)' }}>
                  {stage.step}
                </div>
                <div style={{ fontSize: '12.5px', fontWeight: 600, color: 'var(--color-ink)', marginTop: '4px' }}>
                  {stage.title}
                </div>
                <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', marginTop: '2px', lineHeight: 1.4 }}>
                  {stage.desc}
                </div>
              </div>
            ))}
          </div>

          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '8px', paddingTop: '2px' }}>
            <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontWeight: 600, letterSpacing: '0.05em' }}>
              LOAD SIMULATION PRESET:
            </span>
            <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
              <button
                type="button"
                className="ws-btn-subtle"
                onClick={() => { setFormDays(7); setFormMode('full'); setFormStepHours(4); }}
              >
                <Layers size={11} /> 7D RAPID REPLAY (4H STEP)
              </button>
              <button
                type="button"
                className="ws-btn-subtle"
                onClick={() => { setFormDays(30); setFormMode('full'); setFormStepHours(6); }}
              >
                <Activity size={11} /> 30D INSTITUTIONAL STANDARD
              </button>
              <button
                type="button"
                className="ws-btn-subtle"
                onClick={() => { setFormDays(90); setFormMode('walk_forward'); setFormStepHours(12); }}
              >
                <TrendingUp size={11} /> 90D WALK-FORWARD STRESS TEST
              </button>
            </div>
          </div>
        </div>
      ) : (
        <div style={{ overflowX: 'auto' }}>
          <table className="ws-clean-table tabular-nums">
            <thead>
              <tr>
                <th style={{ textAlign: 'left' }}>ID / MODE</th>
                <th style={{ textAlign: 'left' }}>PERIOD</th>
                <th style={{ textAlign: 'left' }}>EQUITY</th>
                <th style={{ textAlign: 'right' }}>WIN RATE</th>
                <th style={{ textAlign: 'right' }}>SHARPE</th>
                <th style={{ textAlign: 'right' }}>MAX DD</th>
                <th style={{ textAlign: 'right' }}>TRADES</th>
              </tr>
            </thead>
            <tbody>
              {runs.map((r) => {
                const isSelected = selectedRunId === r.id;
                const initialEq = r.initial_equity ?? 0;
                const finalEq = r.final_equity != null ? r.final_equity : initialEq;
                const pnl = finalEq - initialEq;
                const winRate = r.win_rate_pct ?? r.win_rate;
                return (
                  <tr
                    key={r.id}
                    onClick={() => onSelectRun(r.id)}
                    style={{
                      cursor: 'pointer',
                      background: isSelected ? 'var(--color-well-hover)' : 'transparent',
                    }}
                  >
                    <td>
                      <div style={{ fontFamily: 'var(--font-mono)', fontWeight: 700, marginBottom: '2px' }}>#{r.id}</div>
                      <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>{r.mode.toUpperCase()}</span>
                    </td>
                    <td style={{ fontFamily: 'var(--font-mono)', fontSize: '11.5px', color: 'var(--color-ink-secondary)', whiteSpace: 'nowrap' }}>
                      {r.start_date ? r.start_date.slice(0, 10) : '—'} → {r.end_date ? r.end_date.slice(0, 10) : '—'}
                    </td>
                    <td>
                      <div style={{ fontFamily: 'var(--font-mono)', fontWeight: 700, color: pnl >= 0 ? 'var(--color-gain)' : 'var(--color-loss)' }}>
                        {r.final_equity != null ? `$${r.final_equity.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}` : 'In Progress'}
                      </div>
                      <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Start: ${initialEq.toLocaleString()}</div>
                    </td>
                    <td style={{ textAlign: 'right', fontFamily: 'var(--font-mono)', fontWeight: 600 }}>
                      {winRate != null ? `${winRate.toFixed(1)}%` : '—'}
                    </td>
                    <td style={{ textAlign: 'right', fontFamily: 'var(--font-mono)' }}>
                      {r.sharpe_ratio != null ? r.sharpe_ratio.toFixed(2) : '—'}
                    </td>
                    <td style={{ textAlign: 'right', fontFamily: 'var(--font-mono)', color: 'var(--color-loss)' }}>
                      {r.max_drawdown_pct != null ? `${r.max_drawdown_pct.toFixed(1)}%` : '—'}
                    </td>
                    <td style={{ textAlign: 'right', fontFamily: 'var(--font-mono)', fontWeight: 600 }}>
                      {r.total_trades ?? '—'}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  </div>
);
