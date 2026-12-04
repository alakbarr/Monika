import React, { useEffect, useState, useCallback } from 'react';
import { Badge } from '../ui/Badge';
import { TypewriterButton } from '../ui/TypewriterButton';
import { api } from '../../lib/api';
import type {
  BacktestRunDetailsResponse,
  BacktestRunItem,
  CustomBacktestAnalyticsResponse,
  CustomStrategyItem,
  IndicatorCatalogItem,
} from '../../types/openapi';
import { RotateCw } from 'lucide-react';
import { BacktestAnalyticsStrip } from './backtest/BacktestAnalyticsStrip';
import { BacktestLaunchAndRunsRow } from './backtest/BacktestLaunchAndRunsRow';
import { BacktestMetricsAndTradesView } from './backtest/BacktestMetricsAndTradesView';
import { CustomStrategyStudio } from './backtest/CustomStrategyStudio';

export const BacktestPanel: React.FC = () => {
  const [labTab, setLabTab] = useState<'runs' | 'studio'>('runs');
  const [indicators, setIndicators] = useState<IndicatorCatalogItem[]>([]);
  const [customStrategies, setCustomStrategies] = useState<CustomStrategyItem[]>([]);
  const [runAnalytics, setRunAnalytics] = useState<CustomBacktestAnalyticsResponse | null>(null);
  const [runs, setRuns] = useState<BacktestRunItem[]>([]);
  const [selectedRunId, setSelectedRunId] = useState<number | null>(null);
  const [runDetails, setRunDetails] = useState<BacktestRunDetailsResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [detailsLoading, setDetailsLoading] = useState<boolean>(false);
  const [launching, setLaunching] = useState<boolean>(false);
  const [launchMsg, setLaunchMsg] = useState<{ type: 'ok' | 'err'; text: string } | null>(null);

  const [formDays, setFormDays] = useState<number>(30);
  const [formMode, setFormMode] = useState<string>('full');
  const [formEquity, setFormEquity] = useState<number>(10000);
  const [formStepHours, setFormStepHours] = useState<number>(6);

  const fetchRuns = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api.backtestRuns(30, 0);
      setRuns(res.runs || []);
      if (res.runs && res.runs.length > 0 && selectedRunId === null) {
        setSelectedRunId(res.runs[0].id);
      }
    } catch (err: unknown) {
      console.error('Failed to load backtest runs:', err);
    } finally {
      setLoading(false);
    }
  }, [selectedRunId]);

  const fetchRunDetails = useCallback(async (runId: number) => {
    setDetailsLoading(true);
    try {
      const res = await api.backtestRunDetails(runId);
      setRunDetails(res);
    } catch (err: unknown) {
      console.error(`Failed to load details for run #${runId}:`, err);
    } finally {
      setDetailsLoading(false);
    }
  }, []);

  const fetchLabMetadata = useCallback(async () => {
    const [indRes, stratRes] = await Promise.all([
      api.backtestIndicators?.().catch(() => null),
      api.customStrategies?.().catch(() => null),
    ]);
    if (indRes?.indicators) {
      setIndicators(indRes.indicators);
    }
    if (stratRes?.strategies) {
      setCustomStrategies(stratRes.strategies);
    }
  }, []);

  useEffect(() => {
    fetchRuns();
    fetchLabMetadata();
  }, [fetchRuns, fetchLabMetadata]);

  useEffect(() => {
    if (selectedRunId !== null) {
      fetchRunDetails(selectedRunId);
      api.backtestRunAnalytics?.(selectedRunId).then(setRunAnalytics).catch(() => setRunAnalytics(null));
    }
  }, [selectedRunId, fetchRunDetails]);

  const equityCurve = React.useMemo(() => {
    if (!runDetails || !runDetails.trades || runDetails.trades.length === 0) return [];
    const startEq = runDetails.run.initial_equity;
    if (startEq == null || startEq <= 0) return [];
    let curr = startEq;
    const points: Array<{ index: number; equity: number; symbol?: string; exit_reason?: string }> = [
      { index: 0, equity: curr, symbol: 'START' },
    ];
    const sortedTrades = [...runDetails.trades].sort((a, b) => {
      const ta = a.entry_time ? new Date(a.entry_time).getTime() : 0;
      const tb = b.entry_time ? new Date(b.entry_time).getTime() : 0;
      return ta - tb;
    });
    sortedTrades.forEach((t, i) => {
      curr = curr * (1 + (t.pnl_pct || 0) / 100);
      points.push({ index: i + 1, equity: Number(curr.toFixed(2)), symbol: t.symbol, exit_reason: t.exit_reason });
    });
    return points;
  }, [runDetails]);

  const quantMetrics = React.useMemo(() => {
    if (!runDetails || !runDetails.trades || runDetails.trades.length === 0) return null;
    const run = runDetails.run;
    const initialEq = run.initial_equity;
    if (initialEq == null || initialEq <= 0) return null;
    const trades = runDetails.trades;
    const returns = trades.map((t) => (t.pnl_pct || 0) / 100);
    const n = trades.length;

    const meanReturn = returns.reduce((a, b) => a + b, 0) / n;
    const negativeReturns = returns.filter((r) => r < 0);
    const downsideVariance = negativeReturns.length > 0 ? negativeReturns.reduce((acc, r) => acc + Math.pow(r, 2), 0) / n : 0;
    const downsideDev = Math.sqrt(downsideVariance);
    const sortino = downsideDev > 0 ? (meanReturn / downsideDev) * Math.sqrt(252) : null;

    const finalEq = run.final_equity != null ? run.final_equity : initialEq;
    const totalReturnPct = ((finalEq - initialEq) / initialEq) * 100;
    const calmar = run.max_drawdown_pct != null && run.max_drawdown_pct > 0 ? totalReturnPct / run.max_drawdown_pct : null;

    const sortedReturns = [...returns].sort((a, b) => a - b);
    const worstReturns = sortedReturns.slice(0, Math.max(1, Math.floor(n * 0.05)));
    const cvar95 = (worstReturns.reduce((a, b) => a + b, 0) / worstReturns.length) * 100;

    const p = trades.filter((t) => (t.pnl_pct || 0) > 0).length / n;
    const z = 1.95996;
    const denominator = 1 + (z * z) / n;
    const centerAdjusted = p + (z * z) / (2 * n);
    const margin = z * Math.sqrt((p * (1 - p) + (z * z) / (4 * n)) / n);
    const wilsonLow = Math.max(0, (centerAdjusted - margin) / denominator) * 100;
    const wilsonHigh = Math.min(1, (centerAdjusted + margin) / denominator) * 100;

    const winningTrades = trades.filter((t) => (t.pnl_pct || 0) > 0);
    const avgWin = winningTrades.length > 0 ? winningTrades.reduce((a, t) => a + Number(t.pnl_pct), 0) / winningTrades.length : 0;
    const avgLoss = negativeReturns.length > 0 ? Math.abs(negativeReturns.reduce((a, r) => a + r * 100, 0) / negativeReturns.length) : 0;
    const payoffRatio = avgLoss > 0 ? avgWin / avgLoss : 0;
    const expectancy = p * avgWin - (1 - p) * avgLoss;

    return {
      sortino: sortino !== null ? sortino.toFixed(2) : '—',
      calmar: calmar !== null ? calmar.toFixed(2) : '—',
      cvar95: `${cvar95.toFixed(2)}%`,
      wilsonLow: wilsonLow.toFixed(1),
      wilsonHigh: wilsonHigh.toFixed(1),
      payoffRatio: payoffRatio.toFixed(2),
      expectancy: `${expectancy >= 0 ? '+' : ''}${expectancy.toFixed(2)}%`,
    };
  }, [runDetails]);

  const handleLaunchBacktest = async (e: React.FormEvent) => {
    e.preventDefault();
    setLaunching(true);
    setLaunchMsg(null);
    try {
      const res = await api.triggerBacktest({ days: formDays, mode: formMode, initial_equity: formEquity, step_hours: formStepHours });
      setLaunchMsg({ type: 'ok', text: res.message || 'Backtest queued successfully.' });
      setTimeout(() => fetchRuns(), 2000);
    } catch (err: unknown) {
      setLaunchMsg({ type: 'err', text: err instanceof Error ? err.message : 'Failed to trigger backtest.' });
    } finally {
      setLaunching(false);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px', fontFamily: 'var(--font-precision)' }}>
      <div className="liquid-glass-panel" style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '16px 20px', flexWrap: 'wrap', gap: '12px', borderLeft: '3px solid var(--color-brass)' }}>
        <div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
            <span className="editorial-kicker">I. QUANTITATIVE SIMULATION LAB · ZERO LOOK-AHEAD REPLAY</span>
            <Badge variant="warn" size="sm">[ HISTORICAL SANDBOX SIMULATION ]</Badge>
          </div>
          <h2 style={{ fontFamily: 'var(--font-display)', fontSize: 'var(--text-title-lg)', fontWeight: 400, margin: '2px 0 0 0', color: 'var(--color-ink)', letterSpacing: '-0.02em' }}>
            Point-in-Time Historical Replay Engine
          </h2>
        </div>
        <div style={{ display: 'flex', gap: '8px', alignItems: 'center', flexWrap: 'wrap' }}>
          <TypewriterButton size="sm" variant={labTab === 'runs' ? 'primary' : 'secondary'} onClick={() => setLabTab('runs')}>
            SYSTEM BACKTEST &amp; RUNS
          </TypewriterButton>
          <TypewriterButton size="sm" variant={labTab === 'studio' ? 'primary' : 'secondary'} onClick={() => setLabTab('studio')}>
            STRATEGY STUDIO ({customStrategies.length})
          </TypewriterButton>
          <TypewriterButton size="sm" onClick={() => fetchRuns()} disabled={loading}>
            <RotateCw size={12} className={loading ? 'animate-spin' : ''} /> REFRESH RUNS
          </TypewriterButton>
        </div>
      </div>

      {labTab === 'studio' ? (
        <CustomStrategyStudio
          indicators={indicators}
          strategies={customStrategies}
          onRefreshStrategies={async () => {
            await fetchLabMetadata();
          }}
          onCustomBacktestQueued={(stratName) => {
            setLaunchMsg({ type: 'ok', text: `Custom strategy backtest queued: ${stratName}` });
            setTimeout(() => {
              fetchRuns();
            }, 1500);
          }}
        />
      ) : (
        <>
          <BacktestLaunchAndRunsRow
            formDays={formDays}
            setFormDays={setFormDays}
            formMode={formMode}
            setFormMode={setFormMode}
            formEquity={formEquity}
            setFormEquity={setFormEquity}
            formStepHours={formStepHours}
            setFormStepHours={setFormStepHours}
            launching={launching}
            launchMsg={launchMsg}
            onLaunch={handleLaunchBacktest}
            runs={runs}
            loading={loading}
            selectedRunId={selectedRunId}
            onSelectRun={setSelectedRunId}
          />

          {selectedRunId !== null && (
            <>
              <BacktestMetricsAndTradesView
                selectedRunId={selectedRunId}
                runDetails={runDetails}
                detailsLoading={detailsLoading}
                equityCurve={equityCurve}
                quantMetrics={quantMetrics}
              />
              <BacktestAnalyticsStrip analytics={runAnalytics} />
            </>
          )}
        </>
      )}
    </div>
  );
};
