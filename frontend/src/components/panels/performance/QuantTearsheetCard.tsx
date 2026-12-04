import React from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import { fmt } from '../../../lib/formatters';
import type { QuantTearsheetResponse } from '../../../types/openapi';

interface QuantTearsheetCardProps {
  tearsheet: QuantTearsheetResponse | null;
}

export const QuantTearsheetCard: React.FC<QuantTearsheetCardProps> = ({ tearsheet }) => {
  if (!tearsheet) {
    return (
      <Card title="III. INSTITUTIONAL QUANT TEARSHEET" variant="yellow">
        <div
          style={{
            padding: '20px',
            textAlign: 'center',
            color: 'var(--color-ink-muted)',
            fontFamily: 'var(--font-precision)',
            fontSize: '12px',
          }}
        >
          No quantitative tearsheet metrics computed yet.
        </div>
      </Card>
    );
  }

  const metrics: Array<{ label: string; value: string; accent?: string }> = [
    {
      label: 'TOTAL NET PNL',
      value: fmt.usd(tearsheet.total_net_pnl, false, 2),
      accent: tearsheet.total_net_pnl >= 0 ? 'var(--color-profit)' : 'var(--color-loss)',
    },
    {
      label: 'ANNUALIZED RETURN',
      value: fmt.pct(tearsheet.annualized_return_pct, false, 2),
      accent: tearsheet.annualized_return_pct >= 0 ? 'var(--color-profit)' : 'var(--color-loss)',
    },
    { label: 'ANNUALIZED SHARPE', value: fmt.num(tearsheet.annualized_sharpe, 2) },
    { label: 'ANNUALIZED SORTINO', value: fmt.num(tearsheet.annualized_sortino, 2) },
    { label: 'CALMAR RATIO', value: fmt.num(tearsheet.calmar_ratio, 2) },
    { label: 'MAX DRAWDOWN', value: fmt.pct(tearsheet.max_drawdown_pct, false, 2), accent: 'var(--color-loss)' },
    { label: 'PROFIT FACTOR', value: fmt.num(tearsheet.profit_factor, 2) },
    { label: 'PAYOFF RATIO', value: fmt.num(tearsheet.payoff_ratio, 2) },
    { label: 'GAIN-TO-PAIN', value: fmt.num(tearsheet.gain_to_pain_ratio, 2) },
    { label: 'EXPECTANCY (R / USD)', value: `${fmt.num(tearsheet.expectancy_r, 2)}R / ${fmt.usd(tearsheet.expectancy_usd, false, 2)}` },
    { label: 'WIN / LOSS COUNT', value: `${tearsheet.winning_trades}W / ${tearsheet.losing_trades}L (${tearsheet.total_trades})` },
    { label: 'EQUITY (INIT → FINAL)', value: `${fmt.usd(tearsheet.initial_equity, false, 2)} → ${fmt.usd(tearsheet.final_equity, false, 2)}` },
  ];

  return (
    <Card
      variant="yellow"
      header={
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '8px' }}>
          <span>III. INSTITUTIONAL QUANT TEARSHEET</span>
          <Badge variant={tearsheet.profit_factor >= 1.25 ? 'profit' : 'neutral'}>
            WR {fmt.pct(tearsheet.win_rate_pct, false, 1)} · DD {fmt.pct(tearsheet.current_drawdown_pct, false, 2)}
          </Badge>
        </div>
      }
    >
      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit, minmax(175px, 1fr))',
          gap: '10px',
        }}
      >
        {metrics.map((m) => (
          <div
            key={m.label}
            style={{
              padding: '10px 12px',
              background: 'var(--color-paper-sunken)',
              border: '1px solid var(--color-rule)',
              borderRadius: '2px',
            }}
          >
            <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-precision)' }}>
              {m.label}
            </div>
            <div
              style={{
                marginTop: '4px',
                fontSize: '14px',
                fontWeight: 700,
                fontFamily: 'var(--font-precision)',
                color: m.accent || 'var(--color-ink)',
              }}
            >
              {m.value}
            </div>
          </div>
        ))}
      </div>
    </Card>
  );
};
