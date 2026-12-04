import React from 'react';
import { BarChart, Bar, XAxis, YAxis, Tooltip, ResponsiveContainer } from 'recharts';
import type { DecisionDistributionSymbolStats } from '../../types/openapi';

interface DecisionDistChartProps {
  data: Record<string, DecisionDistributionSymbolStats>;
}

const DECISION_COLORS: Record<string, string> = {
  buy: 'var(--color-gain)',
  sell: 'var(--color-loss)',
  wait: 'var(--color-warn)',
  avoid: 'var(--color-ink-muted)',
};

export const DecisionDistChart: React.FC<DecisionDistChartProps> = ({ data }) => {
  const chartData = Object.entries(data || {}).map(([symbol, stats]) => ({
    symbol,
    buy: stats.buy || 0,
    sell: stats.sell || 0,
    wait: stats.wait || 0,
    avoid: stats.avoid || 0,
    trade_rate: stats.trade_rate_pct,
  }));

  return (
    <div>
      <div
        style={{
          display: 'flex',
          gap: '14px',
          marginBottom: '10px',
          fontSize: '11px',
          color: 'var(--color-ink-muted)',
          justifyContent: 'flex-end',
          alignItems: 'center',
          flexWrap: 'wrap',
        }}
      >
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: '5px' }}>
          <span style={{ width: 8, height: 8, background: 'var(--color-gain)', display: 'inline-block', borderRadius: 2 }} />
          Long (Buy)
        </span>
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: '5px' }}>
          <span style={{ width: 8, height: 8, background: 'var(--color-loss)', display: 'inline-block', borderRadius: 2 }} />
          Short (Sell)
        </span>
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: '5px' }}>
          <span style={{ width: 8, height: 8, background: 'var(--color-warn)', display: 'inline-block', borderRadius: 2 }} />
          Wait (Hold)
        </span>
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: '5px' }}>
          <span style={{ width: 8, height: 8, background: 'var(--color-ink-muted)', display: 'inline-block', borderRadius: 2 }} />
          Neutral / Avoid
        </span>
      </div>

      <ResponsiveContainer width="100%" height={180}>
        <BarChart data={chartData} barSize={14} barGap={2}>
          <XAxis
            dataKey="symbol"
            tick={{ fill: 'var(--color-ink-muted)', fontSize: 11, fontFamily: 'var(--font-mono)' }}
            axisLine={{ stroke: 'var(--color-rule-soft)' }}
            tickLine={false}
          />
          <YAxis hide />
          <Tooltip
            content={({ active, payload, label }) => {
              if (!active || !payload?.length) return null;
              return (
                <div
                  style={{
                    background: 'var(--color-canvas)',
                    border: '1px solid var(--color-rule)',
                    borderRadius: '8px',
                    padding: '8px 11px',
                    fontSize: '11.5px',
                    fontFamily: 'var(--font-mono)',
                    boxShadow: '0 4px 12px rgba(0,0,0,0.12)',
                  }}
                >
                  <div style={{ fontWeight: 700, marginBottom: '5px', color: 'var(--color-ink)' }}>
                    {label}
                  </div>
                  {payload.map((p) => {
                    const dk = String(p.dataKey ?? '');
                    const val = Array.isArray(p.value) ? p.value.join('–') : p.value;
                    return (
                      <div
                        key={dk}
                        style={{
                          display: 'flex',
                          justifyContent: 'space-between',
                          gap: '16px',
                          color: DECISION_COLORS[dk] || 'var(--color-ink-muted)',
                        }}
                      >
                        <span style={{ textTransform: 'uppercase' }}>{dk}</span>
                        <span className="tabular-nums" style={{ fontWeight: 700 }}>{val}</span>
                      </div>
                    );
                  })}
                </div>
              );
            }}
          />
          <Bar dataKey="buy" stackId="a" fill="var(--color-gain)" />
          <Bar dataKey="sell" stackId="a" fill="var(--color-loss)" />
          <Bar dataKey="wait" stackId="a" fill="var(--color-warn)" />
          <Bar dataKey="avoid" stackId="a" fill="var(--color-ink-muted)" radius={[3, 3, 0, 0]} />
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
};
