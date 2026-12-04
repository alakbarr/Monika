import React from 'react';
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

const getSignedTone = (raw: string): string => {
  const num = parseFloat(raw);
  if (Number.isNaN(num) || num === 0) return 'var(--color-ink)';
  return num > 0 ? 'var(--color-gain)' : 'var(--color-loss)';
};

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
        <div className="ws-lab-metrics-grid">
          <div className="ws-surface">
            <div className="ws-section-head">
              <div style={{ display: 'flex', alignItems: 'center', gap: '7px' }}>
                <TrendingUp size={13} color="var(--color-gain)" />
                <span className="ws-section-title">Simulated Equity Curve — Run #{selectedRunId}</span>
              </div>
            </div>
            <div className="ws-section-body">
              <EquityChart data={equityCurve} startEquity={runDetails.run.initial_equity ?? 0} height={170} />
            </div>
          </div>

          {quantMetrics && (
            <div className="ws-surface">
              <div className="ws-section-head">
                <div style={{ display: 'flex', alignItems: 'center', gap: '7px' }}>
                  <BarChart2 size={13} color="var(--color-gain)" />
                  <span className="ws-section-title">Institutional Quant Metrics</span>
                </div>
              </div>
              <div className="ws-section-body">
                <div className="tabular-nums" style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: '10px' }}>
                  <div className="ws-mini-card">
                    <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>SORTINO (ANN.)</div>
                    <div style={{ fontFamily: 'var(--font-mono)', fontSize: '15px', fontWeight: 700, marginTop: '4px', color: getSignedTone(quantMetrics.sortino) }}>
                      {quantMetrics.sortino}
                    </div>
                    <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Downside penalty</div>
                  </div>

                  <div className="ws-mini-card">
                    <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>CALMAR RATIO</div>
                    <div style={{ fontFamily: 'var(--font-mono)', fontSize: '15px', fontWeight: 700, marginTop: '4px', color: 'var(--color-ink)' }}>
                      {quantMetrics.calmar}
                    </div>
                    <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Return / Max DD</div>
                  </div>

                  <div className="ws-mini-card">
                    <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>CVaR (95%)</div>
                    <div style={{ fontFamily: 'var(--font-mono)', fontSize: '15px', fontWeight: 700, marginTop: '4px', color: 'var(--color-loss)' }}>
                      {quantMetrics.cvar95}
                    </div>
                    <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Tail expected shortfall</div>
                  </div>

                  <div className="ws-mini-card">
                    <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>WILSON 95% CI</div>
                    <div style={{ fontFamily: 'var(--font-mono)', fontSize: '15px', fontWeight: 700, marginTop: '4px', color: 'var(--color-ink)' }}>
                      {quantMetrics.wilsonLow}% - {quantMetrics.wilsonHigh}%
                    </div>
                    <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>True WR confidence</div>
                  </div>

                  <div className="ws-mini-card">
                    <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>PAYOFF RATIO</div>
                    <div style={{ fontFamily: 'var(--font-mono)', fontSize: '15px', fontWeight: 700, marginTop: '4px', color: 'var(--color-ink)' }}>
                      {quantMetrics.payoffRatio}x
                    </div>
                    <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Avg Win / Avg Loss</div>
                  </div>

                  <div className="ws-mini-card">
                    <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>EXPECTANCY</div>
                    <div style={{ fontFamily: 'var(--font-mono)', fontSize: '15px', fontWeight: 700, marginTop: '4px', color: getSignedTone(quantMetrics.expectancy) }}>
                      {quantMetrics.expectancy}
                    </div>
                    <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Per trade edge</div>
                  </div>
                </div>
              </div>
            </div>
          )}
        </div>
      )}

      <div className="ws-surface">
        <div className="ws-section-head">
          <div style={{ display: 'flex', alignItems: 'center', gap: '7px' }}>
            <Activity size={13} color="var(--color-gain)" />
            <span className="ws-section-title">Execution Trades Ledger — Run #{selectedRunId}</span>
          </div>
          {runDetails && (
            <span className="ws-section-sub" style={{ fontFamily: 'var(--font-mono)' }}>
              Total Trades: {runDetails.trades_count}
            </span>
          )}
        </div>

        {detailsLoading ? (
          <div className="ws-section-body">
            <Skeleton height="150px" />
          </div>
        ) : !runDetails || trades.length === 0 ? (
          <div style={{ textAlign: 'center', padding: '28px 16px', fontSize: '12px', color: 'var(--color-ink-muted)' }}>
            No trades executed during this backtest simulation.
          </div>
        ) : (
          <div style={{ overflowX: 'auto' }}>
            <table className="ws-clean-table tabular-nums">
              <thead>
                <tr>
                  <th style={{ textAlign: 'left' }}>SYMBOL / DIR</th>
                  <th style={{ textAlign: 'left' }}>ENTRY</th>
                  <th style={{ textAlign: 'left' }}>EXIT</th>
                  <th style={{ textAlign: 'right' }}>PNL (PIPS / %)</th>
                  <th style={{ textAlign: 'right' }}>LOTS</th>
                  <th style={{ textAlign: 'left' }}>EXIT REASON</th>
                  <th style={{ textAlign: 'left' }}>RATIONALE</th>
                </tr>
              </thead>
              <tbody>
                {trades.map((t: BacktestTradeItem) => {
                  const pnlPct = t.pnl_pct ?? 0;
                  const pnlPips = t.pnl_pips ?? 0;
                  const isWin = pnlPct >= 0;
                  return (
                    <tr key={t.id}>
                      <td>
                        <div style={{ fontFamily: 'var(--font-mono)', fontWeight: 700, marginBottom: '2px' }}>{t.symbol}</div>
                        <span className={`ws-pill ${t.direction === 'buy' ? 'ws-pill--gain' : 'ws-pill--loss'}`}>
                          {t.direction.toUpperCase()}
                        </span>
                      </td>
                      <td>
                        <div style={{ fontFamily: 'var(--font-mono)' }}>{fmt.price(t.entry_price, t.symbol)}</div>
                        <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                          {t.entry_time ? t.entry_time.slice(0, 16).replace('T', ' ') : '—'}
                        </div>
                      </td>
                      <td>
                        <div style={{ fontFamily: 'var(--font-mono)' }}>{t.exit_price != null ? fmt.price(t.exit_price, t.symbol) : '—'}</div>
                        <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                          {t.exit_time ? t.exit_time.slice(0, 16).replace('T', ' ') : '—'}
                        </div>
                      </td>
                      <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                        <span style={{ fontFamily: 'var(--font-mono)', fontWeight: 700, color: isWin ? 'var(--color-gain)' : 'var(--color-loss)' }}>
                          {isWin ? '+' : ''}{pnlPct.toFixed(2)}% ({pnlPips.toFixed(1)} pips)
                        </span>
                      </td>
                      <td style={{ textAlign: 'right', fontFamily: 'var(--font-mono)' }}>{t.executed_lots ?? '—'}</td>
                      <td style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)' }}>{t.exit_reason || '—'}</td>
                      <td style={{ fontSize: '11.5px', color: 'var(--color-ink-secondary)', maxWidth: '300px' }}>{t.rationale || '—'}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </>
  );
};
