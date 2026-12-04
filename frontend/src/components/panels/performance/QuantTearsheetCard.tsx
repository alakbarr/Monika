import React from 'react';
import { fmt } from '../../../lib/formatters';
import type { QuantTearsheetResponse } from '../../../types/openapi';

interface QuantTearsheetCardProps {
  tearsheet: QuantTearsheetResponse | null;
}

const signedColor = (v: number): string =>
  v > 0 ? 'var(--color-gain)' : v < 0 ? 'var(--color-loss)' : 'var(--color-ink-muted)';

export const QuantTearsheetCard: React.FC<QuantTearsheetCardProps> = ({ tearsheet }) => {
  if (!tearsheet) {
    return (
      <div className="ws-surface">
        <div className="ws-section-head">
          <span className="ws-section-title">Quantitative Tearsheet</span>
          <span className="ws-section-sub">All closed paper trades (incl. manual/operational exits)</span>
        </div>
        <div
          style={{
            padding: '20px',
            textAlign: 'center',
            color: 'var(--color-ink-muted)',
            fontSize: '12px',
          }}
        >
          No quantitative tearsheet metrics computed yet.
        </div>
      </div>
    );
  }

  const metrics: Array<{ label: string; value: string; accent?: string }> = [
    {
      label: 'Total Net PnL',
      value: fmt.usd(tearsheet.total_net_pnl, false, 2),
      accent: signedColor(tearsheet.total_net_pnl),
    },
    {
      label: 'Annualized Return',
      value: fmt.pct(tearsheet.annualized_return_pct, false, 2),
      accent: signedColor(tearsheet.annualized_return_pct),
    },
    { label: 'Annualized Sharpe', value: fmt.num(tearsheet.annualized_sharpe, 2) },
    { label: 'Annualized Sortino', value: fmt.num(tearsheet.annualized_sortino, 2) },
    { label: 'Calmar Ratio', value: fmt.num(tearsheet.calmar_ratio, 2) },
    { label: 'Max Drawdown', value: fmt.pct(tearsheet.max_drawdown_pct, false, 2), accent: 'var(--color-loss)' },
    { label: 'Profit Factor', value: fmt.num(tearsheet.profit_factor, 2) },
    { label: 'Payoff Ratio', value: fmt.num(tearsheet.payoff_ratio, 2) },
    { label: 'Gain-to-Pain', value: fmt.num(tearsheet.gain_to_pain_ratio, 2) },
    { label: 'Expectancy (R / USD)', value: `${fmt.num(tearsheet.expectancy_r, 2)}R / ${fmt.usd(tearsheet.expectancy_usd, false, 2)}` },
    { label: 'Win / Loss Count', value: `${tearsheet.winning_trades}W / ${tearsheet.losing_trades}L (${tearsheet.total_trades})` },
    { label: 'Equity (Init → Final)', value: `${fmt.usd(tearsheet.initial_equity, false, 2)} → ${fmt.usd(tearsheet.final_equity, false, 2)}` },
  ];

  return (
    <div className="ws-surface">
      <div className="ws-section-head">
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
          <span className="ws-section-title">Quantitative Tearsheet</span>
          <span className="ws-section-sub">All closed paper trades (incl. non-TP/SL exits)</span>
        </div>
        <span
          className={`ws-pill ${tearsheet.profit_factor >= 1.25 ? 'ws-pill--gain' : ''}`}
          style={{ fontFamily: 'var(--font-mono)' }}
        >
          All-Trades WR {fmt.pct(tearsheet.win_rate_pct, false, 1)} · DD {fmt.pct(tearsheet.current_drawdown_pct, false, 2)}
        </span>
      </div>
      <div className="ws-section-body">
        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(175px, 1fr))',
            gap: '10px',
          }}
        >
          {metrics.map((m) => (
            <div key={m.label} className="ws-mini-card">
              <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>{m.label}</div>
              <div
                className="tabular-nums"
                style={{
                  marginTop: '3px',
                  fontSize: '14px',
                  fontWeight: 700,
                  fontFamily: 'var(--font-mono)',
                  color: m.accent || 'var(--color-ink)',
                }}
              >
                {m.value}
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
};
