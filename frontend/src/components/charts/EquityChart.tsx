import React, { useId } from 'react';
import {
  AreaChart,
  Area,
  XAxis,
  YAxis,
  Tooltip,
  ResponsiveContainer,
  ReferenceLine,
  CartesianGrid,
} from 'recharts';

interface EquityPoint {
  index: number;
  equity: number;
  symbol?: string;
  exit_reason?: string;
}

interface EquityChartProps {
  data: EquityPoint[];
  startEquity: number;
  height?: number;
}

const formatCompactCurrency = (v: number): string => {
  if (!Number.isFinite(v)) return '';
  if (Math.abs(v) >= 1000) return `$${(v / 1000).toFixed(1)}k`;
  return `$${v.toFixed(0)}`;
};

const CustomDot = (props: { cx?: number; cy?: number; payload?: EquityPoint }) => {
  const { cx, cy, payload } = props;
  if (!payload?.exit_reason) return null;
  const reason = payload.exit_reason;
  const color =
    reason === 'tp_hit'
      ? 'var(--color-gain)'
      : reason === 'sl_hit'
        ? 'var(--color-loss)'
        : 'var(--color-ink-muted)';
  return (
    <circle
      cx={cx}
      cy={cy}
      r={2.8}
      fill={color}
      stroke="var(--color-canvas)"
      strokeWidth={1.2}
    />
  );
};

export const EquityChart: React.FC<EquityChartProps> = ({
  data,
  startEquity,
  height = 165,
}) => {
  const gradId = useId();
  const safeData = Array.isArray(data) ? data : [];
  const isUp = safeData.length > 0 && safeData[safeData.length - 1].equity >= startEquity;
  const lineColor = isUp ? 'var(--color-gain)' : 'var(--color-loss)';

  const yDomain = ([dataMin, dataMax]: [number, number]): [number, number] => {
    if (!Number.isFinite(dataMin) || !Number.isFinite(dataMax)) {
      const pad = Math.max(100, Math.abs(startEquity) * 0.01);
      return [startEquity - pad, startEquity + pad];
    }
    if (dataMin === dataMax) {
      const pad = Math.max(100, Math.abs(dataMin) * 0.01);
      return [dataMin - pad, dataMax + pad];
    }
    return [dataMin, dataMax];
  };

  return (
    <ResponsiveContainer width="100%" height={height}>
      <AreaChart data={safeData} margin={{ top: 8, right: 10, left: 2, bottom: 2 }}>
        <defs>
          <linearGradient id={gradId} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={lineColor} stopOpacity={0.22} />
            <stop offset="100%" stopColor={lineColor} stopOpacity={0.0} />
          </linearGradient>
        </defs>
        <CartesianGrid stroke="var(--color-rule-soft)" strokeDasharray="3 3" vertical={false} />
        <XAxis
          dataKey="index"
          tickFormatter={(v) => (v === 0 ? 'Start' : `#${v}`)}
          tick={{ fill: 'var(--color-ink-muted)', fontSize: 10.5, fontFamily: 'var(--font-mono)' }}
          axisLine={{ stroke: 'var(--color-rule-soft)' }}
          tickLine={false}
        />
        <YAxis
          domain={yDomain}
          width={56}
          tickFormatter={formatCompactCurrency}
          tick={{ fill: 'var(--color-ink-muted)', fontSize: 10.5, fontFamily: 'var(--font-mono)' }}
          axisLine={false}
          tickLine={false}
        />
        <Tooltip
          content={({ active, payload }) => {
            if (!active || !payload?.length) return null;
            const d = payload[0].payload as EquityPoint;
            return (
              <div
                style={{
                  background: 'var(--color-canvas)',
                  border: '1px solid var(--color-rule)',
                  borderRadius: '8px',
                  padding: '6px 10px',
                  fontSize: '11.5px',
                  fontFamily: 'var(--font-mono)',
                  boxShadow: '0 4px 12px rgba(0,0,0,0.12)',
                }}
              >
                <div style={{ color: 'var(--color-ink-muted)', marginBottom: '2px' }}>
                  {d.index === 0 ? 'Baseline' : `Trade #${d.index}`}
                  {d.symbol ? ` · ${d.symbol}` : ''}
                </div>
                <div
                  className="tabular-nums"
                  style={{
                    fontWeight: 700,
                    color: d.equity >= startEquity ? 'var(--color-gain)' : 'var(--color-loss)',
                  }}
                >
                  ${d.equity.toFixed(2)}
                </div>
              </div>
            );
          }}
        />
        <ReferenceLine
          y={startEquity}
          stroke="var(--color-rule)"
          strokeDasharray="4 3"
          strokeWidth={1}
        />
        <Area
          type="monotone"
          dataKey="equity"
          stroke={lineColor}
          strokeWidth={2}
          fill={`url(#${gradId})`}
          dot={<CustomDot />}
          activeDot={{ r: 3.5, fill: lineColor, stroke: 'var(--color-canvas)', strokeWidth: 1.5 }}
        />
      </AreaChart>
    </ResponsiveContainer>
  );
};
