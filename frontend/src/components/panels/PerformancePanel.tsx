import React, { useEffect, useState } from 'react';
import { WinRateGauge } from '../charts/WinRateGauge';
import { FactorHeatmap } from '../charts/FactorHeatmap';
import { DecisionDistChart } from '../charts/DecisionDistribution';
import { EquityChart } from '../charts/EquityChart';
import { Skeleton } from '../ui/Skeleton';
import { useDashboardStore } from '../../store/dashboardStore';
import { api } from '../../lib/api';
import { fmt } from '../../lib/formatters';
import type { QuantTearsheetResponse } from '../../types/openapi';
import { PaperGraduationCard } from './performance/PaperGraduationCard';
import { PerformanceBySymbolTable } from './performance/PerformanceBySymbolTable';
import { QuantTearsheetCard } from './performance/QuantTearsheetCard';

export const PerformancePanel: React.FC = () => {
  const { paperStats, factorAnalysis, decisionDist, overview, loading } = useDashboardStore();
  const [tearsheet, setTearsheet] = useState<QuantTearsheetResponse | null>(null);

  useEffect(() => {
    let active = true;
    api
      .tearsheetLatest()
      .then((res) => {
        if (active) setTearsheet(res);
      })
      .catch(() => {
        if (active) setTearsheet(null);
      });
    return () => {
      active = false;
    };
  }, [paperStats?.total_trades]);

  const verifiedPaperBaseEquity =
    overview?.account_balance != null && overview.account_balance > 0 ? overview.account_balance : 100;

  const equityPoints = React.useMemo(() => {
    if (!paperStats?.recent_20 || paperStats.recent_20.length === 0) return [];
    let eq = verifiedPaperBaseEquity;
    const points: Array<{ index: number; equity: number; symbol?: string; exit_reason?: string }> = [
      { index: 0, equity: eq, symbol: 'START' },
    ];
    paperStats.recent_20.forEach((t, i) => {
      eq = eq * (1 + Number(t.pnl_pct ?? 0) / 100);
      points.push({
        index: i + 1,
        equity: Number(eq.toFixed(2)),
        symbol: typeof t.symbol === 'string' ? t.symbol : undefined,
        exit_reason: typeof t.exit_reason === 'string' ? t.exit_reason : undefined,
      });
    });
    return points;
  }, [paperStats, verifiedPaperBaseEquity]);

  if (loading) {
    return (
      <div style={{ display: 'grid', gap: '16px' }}>
        {[1, 2, 3].map((i) => (
          <div key={i} className="ws-surface" style={{ padding: '20px', height: '180px' }}>
            <Skeleton height="20px" width="40%" />
            <div style={{ height: '16px' }} />
            <Skeleton height="120px" />
          </div>
        ))}
      </div>
    );
  }

  const totalTrades = paperStats?.total_trades ?? 0;
  const winRate = paperStats?.win_rate_pct ?? 0;
  const hasEdge = paperStats?.has_positive_edge ?? false;
  const targetTrades = 50;
  const targetWinRate = 55.0;

  const tradeProgress = Math.min(100, Math.round((totalTrades / targetTrades) * 100));
  const tradesPassed = totalTrades >= targetTrades;
  const winRatePassed = winRate >= targetWinRate;
  const edgePassed = hasEdge;
  const isGraduated = tradesPassed && winRatePassed && edgePassed;

  const lastEquity = equityPoints.length > 0 ? equityPoints[equityPoints.length - 1].equity : verifiedPaperBaseEquity;
  const equityReturnPct = ((lastEquity - verifiedPaperBaseEquity) / verifiedPaperBaseEquity) * 100;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <PaperGraduationCard
        paperStats={paperStats}
        totalTrades={totalTrades}
        targetTrades={targetTrades}
        targetWinRate={targetWinRate}
        tradeProgress={tradeProgress}
        winRate={winRate}
        tradesPassed={tradesPassed}
        winRatePassed={winRatePassed}
        edgePassed={edgePassed}
        isGraduated={isGraduated}
      />

      <QuantTearsheetCard tearsheet={tearsheet} />

      <div style={{ display: 'grid', gridTemplateColumns: 'minmax(250px, 280px) minmax(0, 1fr)', gap: '16px' }}>
        <div className="ws-surface" style={{ display: 'flex', flexDirection: 'column' }}>
          <div className="ws-section-head">
            <span className="ws-section-title">Overall Win Rate</span>
            {paperStats && (
              <span className={`ws-pill ${winRate >= targetWinRate ? 'ws-pill--gain' : winRate >= 45 ? 'ws-pill--warn' : 'ws-pill--loss'}`}>
                {winRate >= targetWinRate ? 'Above Target' : 'Below Target'}
              </span>
            )}
          </div>
          <div
            style={{
              flex: 1,
              display: 'flex',
              flexDirection: 'column',
              alignItems: 'center',
              justifyContent: 'center',
              padding: '18px 16px',
            }}
          >
            {paperStats ? (
              <>
                <WinRateGauge winRate={paperStats.win_rate_pct ?? 0} />
                <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', marginTop: '6px' }}>
                  Target benchmark ≥ {targetWinRate.toFixed(1)}%
                </div>
              </>
            ) : (
              <div style={{ color: 'var(--color-ink-muted)', padding: '40px', fontSize: '12px' }}>
                No data
              </div>
            )}
          </div>
        </div>

        <div className="ws-surface" style={{ display: 'flex', flexDirection: 'column' }}>
          <div className="ws-section-head">
            <span className="ws-section-title">Paper Trading Audit Ledger</span>
            <span className="ws-section-sub">Market-exit statistics</span>
          </div>
          {paperStats ? (
            <div
              style={{
                flex: 1,
                display: 'grid',
                gridTemplateColumns: 'repeat(4, minmax(0, 1fr))',
              }}
            >
              {[
                { label: 'Total Trades', value: paperStats.total_trades },
                {
                  label: 'Win Rate',
                  value: fmt.pct(paperStats.win_rate_pct ?? 0),
                  color: (paperStats.win_rate_pct ?? 0) >= 45 ? 'var(--color-gain)' : 'var(--color-loss)',
                },
                { label: 'Avg Win', value: fmt.pct(paperStats.avg_win_pct, true), color: 'var(--color-gain)' },
                { label: 'Avg Loss', value: fmt.pct(-(paperStats.avg_loss_pct ?? 0), true), color: 'var(--color-loss)' },
                { label: 'Avg R:R', value: paperStats.avg_rr_achieved != null ? paperStats.avg_rr_achieved.toFixed(2) : '0.00' },
                {
                  label: 'Expectancy',
                  value: fmt.r(paperStats.expectancy_per_trade_R),
                  color: paperStats.has_positive_edge ? 'var(--color-gain)' : 'var(--color-loss)',
                },
                { label: 'Avg Win Hold', value: fmt.hours(paperStats.avg_win_hold_hours) },
                { label: 'Avg Loss Hold', value: fmt.hours(paperStats.avg_loss_hold_hours) },
              ].map(({ label, value, color }, idx) => (
                <div
                  key={label}
                  style={{
                    padding: '14px 16px',
                    borderRight: (idx + 1) % 4 === 0 ? 'none' : '1px solid var(--color-rule-soft)',
                    borderBottom: idx < 4 ? '1px solid var(--color-rule-soft)' : 'none',
                    display: 'flex',
                    flexDirection: 'column',
                    justifyContent: 'center',
                    gap: '4px',
                  }}
                >
                  <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>{label}</div>
                  <div
                    className="tabular-nums"
                    style={{
                      fontSize: '16px',
                      fontWeight: 700,
                      fontFamily: 'var(--font-mono)',
                      color: color || 'var(--color-ink)',
                    }}
                  >
                    {value}
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <div style={{ color: 'var(--color-ink-muted)', fontSize: '12px', padding: '24px' }}>
              No paper trading data available.
            </div>
          )}
        </div>
      </div>

      {equityPoints.length > 1 && (
        <div className="ws-surface">
          <div className="ws-section-head">
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
              <span className="ws-section-title">Out-of-Sample Simulated Equity Curve</span>
              <span className="ws-section-sub">
                Last 20 paper trades ·{' '}
                {overview?.account_balance != null && overview.account_balance > 0 ? 'Verified account base' : 'Normalized index base 100.0'}
              </span>
            </div>
            <span
              className={`ws-pill ${equityReturnPct >= 0 ? 'ws-pill--gain' : 'ws-pill--loss'}`}
              style={{ fontFamily: 'var(--font-mono)' }}
            >
              {fmt.usd(verifiedPaperBaseEquity, false, 0)} → {fmt.usd(lastEquity, false, 0)} ({fmt.pct(equityReturnPct, true)})
            </span>
          </div>
          <div className="ws-section-body" style={{ padding: '12px 16px 8px' }}>
            <EquityChart data={equityPoints} startEquity={verifiedPaperBaseEquity} height={175} />
          </div>
        </div>
      )}

      {paperStats?.by_symbol && (
        <PerformanceBySymbolTable
          bySymbol={paperStats.by_symbol as Record<string, { trades: number; wins: number; win_rate: number; pnl_pct: number }>}
        />
      )}

      {factorAnalysis && !factorAnalysis.insufficient_data && factorAnalysis.factor_effectiveness && (
        <div className="ws-surface">
          <div className="ws-section-head">
            <span className="ws-section-title">Confluence Factor Effectiveness</span>
            <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>
              {factorAnalysis.total_trades_analyzed} Trades · {factorAnalysis.days_analyzed}d
            </span>
          </div>
          <div className="ws-section-body">
            <FactorHeatmap
              data={
                factorAnalysis.factor_effectiveness as Record<
                  string,
                  { win_rate: number; total: number; wins: number; assessment: string; p_value?: number; significant?: boolean }
                >
              }
            />
          </div>
        </div>
      )}

      {decisionDist && (
        <div className="ws-surface">
          <div className="ws-section-head">
            <span className="ws-section-title">Trading Decision Distribution</span>
            <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>30D</span>
          </div>
          <div className="ws-section-body">
            <DecisionDistChart data={decisionDist} />
            {paperStats?.session_buckets && (
              <div style={{ marginTop: '20px', display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(180px, 1fr))', gap: '10px' }}>
                {Object.entries(paperStats.session_buckets as Record<string, { total: number; wins: number; label: string }>)
                  .filter(([, d]) => d.total >= 2)
                  .map(([key, data]) => {
                    const wr = (data.wins / data.total) * 100;
                    return (
                      <div key={key} className="ws-mini-card">
                        <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', marginBottom: '4px', lineHeight: 1.3 }}>
                          {data.label}
                        </div>
                        <div
                          className="tabular-nums"
                          style={{
                            fontFamily: 'var(--font-mono)',
                            fontWeight: 700,
                            fontSize: '16px',
                            color: wr >= 55 ? 'var(--color-gain)' : wr >= 44 ? 'var(--color-warn)' : 'var(--color-loss)',
                            marginBottom: '2px',
                          }}
                        >
                          {wr.toFixed(0)}%
                        </div>
                        <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
                          {data.wins}W / {data.total} trades
                        </div>
                      </div>
                    );
                  })}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
};
