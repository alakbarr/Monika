import React from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import { Skeleton } from '../../ui/Skeleton';
import { TypewriterButton } from '../../ui/TypewriterButton';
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
  <div style={{ display: 'grid', gridTemplateColumns: 'minmax(320px, 380px) 1fr', gap: '16px' }}>
    <Card
      header={
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          <Play size={14} color="var(--color-profit)" />
          <span>LAUNCH NEW SIMULATION</span>
        </div>
      }
    >
      <form onSubmit={onLaunch} style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: '10px' }}>
          <div>
            <label htmlFor="backtest-lookback" style={{ fontSize: 'var(--text-xs)', fontWeight: 700, color: 'var(--color-ink-muted)' }}>LOOKBACK WINDOW (DAYS)</label>
            <input
              id="backtest-lookback"
              type="number"
              min={1}
              max={365}
              value={formDays}
              onChange={(e) => setFormDays(Number(e.target.value))}
              style={{ width: '100%', padding: '8px 10px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', borderRadius: '2px', color: 'var(--color-ink)', fontSize: 'var(--text-body-sm)', marginTop: '4px' }}
            />
          </div>
          <div>
            <label htmlFor="backtest-mode" style={{ fontSize: 'var(--text-xs)', fontWeight: 700, color: 'var(--color-ink-muted)' }}>SIMULATION MODE</label>
            <select
              id="backtest-mode"
              value={formMode}
              onChange={(e) => setFormMode(e.target.value)}
              style={{ width: '100%', padding: '8px 10px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', borderRadius: '2px', color: 'var(--color-ink)', fontSize: 'var(--text-body-sm)', marginTop: '4px' }}
            >
              <option value="full">Full Simulation (Point-in-Time)</option>
              <option value="replay">Tick Replay Mode</option>
              <option value="walk_forward">Walk-Forward Purged</option>
            </select>
          </div>
          <div>
            <label htmlFor="backtest-equity" style={{ fontSize: 'var(--text-xs)', fontWeight: 700, color: 'var(--color-ink-muted)' }}>INITIAL EQUITY ($)</label>
            <input
              id="backtest-equity"
              type="number"
              min={100}
              step={500}
              value={formEquity}
              onChange={(e) => setFormEquity(Number(e.target.value))}
              style={{ width: '100%', padding: '8px 10px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', borderRadius: '2px', color: 'var(--color-ink)', fontSize: 'var(--text-body-sm)', marginTop: '4px' }}
            />
          </div>
          <div>
            <label htmlFor="backtest-step" style={{ fontSize: 'var(--text-xs)', fontWeight: 700, color: 'var(--color-ink-muted)' }}>STEP (HOURS)</label>
            <input
              id="backtest-step"
              type="number"
              min={1}
              max={24}
              value={formStepHours}
              onChange={(e) => setFormStepHours(Number(e.target.value))}
              style={{ width: '100%', padding: '8px 10px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', borderRadius: '2px', color: 'var(--color-ink)', fontSize: 'var(--text-body-sm)', marginTop: '4px' }}
            />
          </div>
        </div>

        {launchMsg && (
          <div style={{ padding: '8px 12px', borderRadius: '2px', fontSize: 'var(--text-xs)', background: launchMsg.type === 'ok' ? 'var(--color-profit-bg)' : 'var(--color-loss-bg)', color: launchMsg.type === 'ok' ? 'var(--color-profit)' : 'var(--color-loss)', border: `1px solid ${launchMsg.type === 'ok' ? 'var(--color-profit)' : 'var(--color-loss)'}` }}>
            {launchMsg.text}
          </div>
        )}

        <TypewriterButton type="submit" variant="primary" disabled={launching} style={{ marginTop: '8px' }}>
          <Play size={12} /> {launching ? 'QUEUING BACKTEST...' : 'START BACKTEST RUN'}
        </TypewriterButton>
      </form>
    </Card>

    <Card
      header={
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
          <span>HISTORICAL BACKTEST RUNS ({runs.length})</span>
          <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)' }}>Click a run to inspect trade ledger</span>
        </div>
      }
    >
      {loading ? (
        <Skeleton height="180px" />
      ) : runs.length === 0 ? (
        <div style={{ padding: '16px', display: 'flex', flexDirection: 'column', gap: '16px' }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '10px', paddingBottom: '12px', borderBottom: '1px solid var(--color-rule)' }}>
            <div>
              <div style={{ fontSize: '11px', fontWeight: 700, color: 'var(--color-brass)', letterSpacing: '0.08em' }}>ARCHITECTURAL SIMULATION BLUEPRINT · STANDBY</div>
              <div style={{ fontSize: '12px', color: 'var(--color-ink-soft)', marginTop: '4px' }}>
                No historical replay runs recorded yet. Select an institutional preset below or configure custom parameters on the left.
              </div>
            </div>
            <Badge variant="neutral">0 RUNS IN LEDGER</Badge>
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: '10px' }}>
            {[
              { step: '01 · PIT INGESTION', title: 'Causal Bar & Tick Slice', desc: 'Strict bar-close cutoffs prevent future leak.' },
              { step: '02 · DIALECTIC GRAPH', title: 'Multi-Agent Committee', desc: 'Bull/Bear debate + Judge thesis synthesis.' },
              { step: '03 · MECHANICAL FORTRESS', title: 'Deterministic RiskGate', desc: 'Decimal lot sizing, drawdown & RoR guard.' },
              { step: '04 · QUANT TEARSHEET', title: 'Out-of-Sample Attribution', desc: 'Sortino, Calmar, CVaR 95% & Wilson CI.' },
            ].map((stage) => (
              <div key={stage.step} style={{ padding: '10px 12px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', borderRadius: 'var(--radius-sm)' }}>
                <div style={{ fontSize: '11px', fontWeight: 700, color: 'var(--color-brass)', letterSpacing: '0.06em' }}>{stage.step}</div>
                <div style={{ fontSize: '12px', fontWeight: 700, color: 'var(--color-ink)', marginTop: '4px' }}>{stage.title}</div>
                <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', marginTop: '2px', lineHeight: 1.4 }}>{stage.desc}</div>
              </div>
            ))}
          </div>

          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '10px', paddingTop: '4px' }}>
            <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontWeight: 700, letterSpacing: '0.06em' }}>LOAD SIMULATION PRESET:</span>
            <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
              <TypewriterButton size="sm" onClick={() => { setFormDays(7); setFormMode('full'); setFormStepHours(4); }}>
                <Layers size={11} /> 7D RAPID REPLAY (4H STEP)
              </TypewriterButton>
              <TypewriterButton size="sm" onClick={() => { setFormDays(30); setFormMode('full'); setFormStepHours(6); }}>
                <Activity size={11} /> 30D INSTITUTIONAL STANDARD
              </TypewriterButton>
              <TypewriterButton size="sm" onClick={() => { setFormDays(90); setFormMode('walk_forward'); setFormStepHours(12); }}>
                <TrendingUp size={11} /> 90D WALK-FORWARD STRESS TEST
              </TypewriterButton>
            </div>
          </div>
        </div>
      ) : (
        <div style={{ overflowX: 'auto' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 'var(--text-body-sm)' }}>
            <thead>
              <tr style={{ borderBottom: '1px solid var(--color-rule)', textAlign: 'left', color: 'var(--color-ink-muted)' }}>
                <th style={{ padding: '8px' }}>ID / MODE</th>
                <th style={{ padding: '8px' }}>PERIOD</th>
                <th style={{ padding: '8px' }}>EQUITY</th>
                <th style={{ padding: '8px' }}>WIN RATE</th>
                <th style={{ padding: '8px' }}>SHARPE</th>
                <th style={{ padding: '8px' }}>MAX DD</th>
                <th style={{ padding: '8px' }}>TRADES</th>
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
                    style={{ borderBottom: '1px solid var(--color-rule)', cursor: 'pointer', background: isSelected ? 'var(--color-paper-raised)' : 'transparent' }}
                  >
                    <td style={{ padding: '8px' }}>
                      <div style={{ fontWeight: 700 }}>#{r.id}</div>
                      <Badge variant="neutral">{r.mode.toUpperCase()}</Badge>
                    </td>
                    <td style={{ padding: '8px', fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)' }}>
                      {r.start_date ? r.start_date.slice(0, 10) : '—'} → {r.end_date ? r.end_date.slice(0, 10) : '—'}
                    </td>
                    <td style={{ padding: '8px' }}>
                      <div style={{ fontWeight: 700, color: pnl >= 0 ? 'var(--color-profit)' : 'var(--color-loss)' }}>
                        {r.final_equity != null ? `$${r.final_equity.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}` : 'In Progress'}
                      </div>
                      <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)' }}>Start: ${initialEq.toLocaleString()}</div>
                    </td>
                    <td style={{ padding: '8px', fontWeight: 700 }}>
                      {winRate != null ? `${winRate.toFixed(1)}%` : '—'}
                    </td>
                    <td style={{ padding: '8px' }}>{r.sharpe_ratio != null ? r.sharpe_ratio.toFixed(2) : '—'}</td>
                    <td style={{ padding: '8px', color: 'var(--color-loss)' }}>{r.max_drawdown_pct != null ? `${r.max_drawdown_pct.toFixed(1)}%` : '—'}</td>
                    <td style={{ padding: '8px', fontWeight: 700 }}>{r.total_trades ?? '—'}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  </div>
);
