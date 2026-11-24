import React from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import { Skeleton } from '../../ui/Skeleton';
import { EquityChart } from '../../charts/EquityChart';
import { fmt } from '../../../lib/formatters';
import { Activity, TrendingUp, BarChart2 } from 'lucide-react';
import type { BacktestRunDetailsResponse, BacktestTradeItem } from '../../../types/openapi';

export interface QuantMetricsSummary {
  sortino: string;
  calmar: string;
  cvar95: string;
  wilsonLow: string;
  wilsonHigh: string;
  payoffRatio: string;
  expectancy: string;
}

export const BacktestMetricsAndTradesView: React.FC<{
  selectedRunId: number;
  runDetails: BacktestRunDetailsResponse | null;
  detailsLoading: boolean;
  equityCurve: Array<{ index: number; equity: number; symbol?: string; exit_reason?: string }>;
  quantMetrics: QuantMetricsSummary | null;
}> = ({ selectedRunId, runDetails, detailsLoading, equityCurve, quantMetrics }) => {
  const trades = runDetails?.trades ?? [];
  return (
  <>
    {runDetails && trades.length > 0 && (
      <div style={{ display: 'grid', gridTemplateColumns: 'minmax(340px, 1.2fr) 1fr', gap: '16px' }}>
        <Card
          header={
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <TrendingUp size={14} color="var(--color-profit)" />
              <span>SIMULATED EQUITY CURVE — RUN #{selectedRunId}</span>
            </div>
          }
        >
          <div style={{ padding: '8px 0' }}>
            <EquityChart data={equityCurve} startEquity={runDetails.run.initial_equity ?? 0} height={170} />
          </div>
        </Card>

        {quantMetrics && (
          <Card
            header={
              <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                <BarChart2 size={14} color="var(--color-profit)" />
                <span>INSTITUTIONAL QUANT METRICS</span>
              </div>
            }
          >
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: '10px' }}>
              <div style={{ padding: '10px', background: 'var(--color-surface)', borderRadius: '2px', border: '1px solid var(--color-rule)' }}>
                <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontWeight: 700 }}>SORTINO (ANN.)</div>
                <div style={{ fontSize: 'var(--text-title-sm)', fontWeight: 800, marginTop: '4px', color: 'var(--color-profit)' }}>{quantMetrics.sortino}</div>
                <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)' }}>Downside penalty</div>
              </div>
              <div style={{ padding: '10px', background: 'var(--color-surface)', borderRadius: '2px', border: '1px solid var(--color-rule)' }}>
                <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontWeight: 700 }}>CALMAR RATIO</div>
                <div style={{ fontSize: 'var(--text-title-sm)', fontWeight: 800, marginTop: '4px' }}>{quantMetrics.calmar}</div>
                <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)' }}>Return / Max DD</div>
              </div>
              <div style={{ padding: '10px', background: 'var(--color-surface)', borderRadius: '2px', border: '1px solid var(--color-rule)' }}>
                <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontWeight: 700 }}>CVaR (95%)</div>
                <div style={{ fontSize: 'var(--text-title-sm)', fontWeight: 800, marginTop: '4px', color: 'var(--color-loss)' }}>{quantMetrics.cvar95}</div>
                <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)' }}>Tail expected shortfall</div>
              </div>
              <div style={{ padding: '10px', background: 'var(--color-surface)', borderRadius: '2px', border: '1px solid var(--color-rule)' }}>
                <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontWeight: 700 }}>WILSON 95% CI</div>
                <div style={{ fontSize: 'var(--text-title-sm)', fontWeight: 800, marginTop: '4px' }}>{quantMetrics.wilsonLow}% - {quantMetrics.wilsonHigh}%</div>
                <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)' }}>True WR confidence</div>
              </div>
              <div style={{ padding: '10px', background: 'var(--color-surface)', borderRadius: '2px', border: '1px solid var(--color-rule)' }}>
                <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontWeight: 700 }}>PAYOFF RATIO</div>
                <div style={{ fontSize: 'var(--text-title-sm)', fontWeight: 800, marginTop: '4px' }}>{quantMetrics.payoffRatio}x</div>
                <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)' }}>Avg Win / Avg Loss</div>
              </div>
              <div style={{ padding: '10px', background: 'var(--color-surface)', borderRadius: '2px', border: '1px solid var(--color-rule)' }}>
                <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontWeight: 700 }}>EXPECTANCY</div>
                <div style={{ fontSize: 'var(--text-title-sm)', fontWeight: 800, marginTop: '4px', color: 'var(--color-profit)' }}>{quantMetrics.expectancy}</div>
                <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)' }}>Per trade edge</div>
              </div>
            </div>
          </Card>
        )}
      </div>
    )}

    <Card
      header={
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <Activity size={14} color="var(--color-profit)" />
            <span>[ EXECUTION TRADES LEDGER — RUN #{selectedRunId} ]</span>
          </div>
          {runDetails && <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)' }}>Total Trades: {runDetails.trades_count}</span>}
        </div>
      }
    >
      {detailsLoading ? (
        <Skeleton height="150px" />
      ) : !runDetails || trades.length === 0 ? (
        <div style={{ textAlign: 'center', padding: '30px', color: 'var(--color-ink-soft)' }}>— No trades executed during this backtest simulation —</div>
      ) : (
        <div style={{ overflowX: 'auto' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 'var(--text-body-sm)' }}>
            <thead>
              <tr style={{ borderBottom: '1px solid var(--color-rule)', textAlign: 'left', color: 'var(--color-ink-muted)' }}>
                <th style={{ padding: '8px' }}>SYMBOL / DIR</th>
                <th style={{ padding: '8px' }}>ENTRY</th>
                <th style={{ padding: '8px' }}>EXIT</th>
                <th style={{ padding: '8px' }}>PNL (PIPS / %)</th>
                <th style={{ padding: '8px' }}>LOTS</th>
                <th style={{ padding: '8px' }}>EXIT REASON</th>
                <th style={{ padding: '8px' }}>RATIONALE</th>
              </tr>
            </thead>
            <tbody>
              {trades.map((t: BacktestTradeItem) => {
                const pnlPct = t.pnl_pct ?? 0;
                const pnlPips = t.pnl_pips ?? 0;
                const isWin = pnlPct >= 0;
                return (
                  <tr key={t.id} style={{ borderBottom: '1px solid var(--color-rule)' }}>
                    <td style={{ padding: '8px' }}>
                      <div style={{ fontWeight: 800 }}>{t.symbol}</div>
                      <Badge variant={t.direction === 'buy' ? 'active' : 'warn'}>{t.direction.toUpperCase()}</Badge>
                    </td>
                    <td style={{ padding: '8px' }}>
                      <div>{fmt.price(t.entry_price, t.symbol)}</div>
                      <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)' }}>{t.entry_time ? t.entry_time.slice(0, 16).replace('T', ' ') : '—'}</div>
                    </td>
                    <td style={{ padding: '8px' }}>
                      <div>{fmt.price(t.exit_price, t.symbol)}</div>
                      <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)' }}>{t.exit_time ? t.exit_time.slice(0, 16).replace('T', ' ') : '—'}</div>
                    </td>
                    <td style={{ padding: '8px' }}>
                      <div style={{ fontWeight: 800, color: isWin ? 'var(--color-profit)' : 'var(--color-loss)' }}>
                        {isWin ? '+' : ''}{pnlPct.toFixed(2)}% ({pnlPips.toFixed(1)} pips)
                      </div>
                    </td>
                    <td style={{ padding: '8px' }}>{t.executed_lots}</td>
                    <td style={{ padding: '8px', fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)' }}>{t.exit_reason}</td>
                    <td style={{ padding: '8px', fontSize: 'var(--text-xs)', maxWidth: '300px' }}>{t.rationale || '—'}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  </>
  );
};
