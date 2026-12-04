import React from 'react';
import { AreaChart, Area, XAxis, YAxis, Tooltip, ResponsiveContainer, ReferenceLine } from 'recharts';
import { format, parseISO } from 'date-fns';
import type { VixDataPoint } from '../../types/openapi';
import { vixSentiment } from '../../lib/formatters';

interface VixSparklineProps {
  data: VixDataPoint[];
  height?: number;
  showAxes?: boolean;
}

const safeDateFormat = (dateStr: string | null | undefined, pattern: string): string => {
  if (!dateStr) return '—';
  try {
    const d = parseISO(dateStr);
    return isNaN(d.getTime()) ? '—' : format(d, pattern);
  } catch {
    return '—';
  }
};

function deduplicateDailyVix(points: VixDataPoint[]): VixDataPoint[] {
  const byDay = new Map<string, VixDataPoint>();
  points.forEach((pt, idx) => {
    const dayKey = typeof pt.date === 'string' && pt.date ? pt.date.slice(0, 10) : `idx-${idx}`;
    byDay.set(dayKey, pt);
  });
  return Array.from(byDay.values());
}

const CustomTooltip = ({ active, payload }: { active?: boolean; payload?: Array<{ payload?: VixDataPoint }> }) => {
  if (!active || !payload?.length || !payload[0]?.payload) return null;
  const d = payload[0].payload as VixDataPoint;
  if (!d || d.close == null) return null;
  const s = vixSentiment(d.close);
  return (
    <div
      className="ws-surface"
      style={{
        padding: '6px 10px',
        fontFamily: 'var(--font-mono)',
        boxShadow: '0 4px 12px rgba(0,0,0,0.08)',
      }}
    >
      <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>
        {safeDateFormat(d.date, 'dd MMM')}
      </div>
      <div className="tabular-nums" style={{ fontSize: '13px', color: 'var(--color-ink)', fontWeight: 700 }}>
        VIX {d.close.toFixed(2)}
      </div>
      <div style={{ fontSize: '11px', color: s.color, fontWeight: 600 }}>{s.label}</div>
    </div>
  );
};

export const VixSparkline: React.FC<VixSparklineProps> = ({
  data,
  height = 80,
  showAxes = false,
}) => {
  if (!data || data.length === 0) {
    return (
      <div
        style={{
          height,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          color: 'var(--color-ink-muted)',
          fontSize: '12px',
        }}
      >
        No VIX historical data available.
      </div>
    );
  }

  const series = deduplicateDailyVix(data);
  const closes = series.map((d) => d.close).filter((c): c is number => typeof c === 'number' && !isNaN(c));
  const max = closes.length > 0 ? Math.max(...closes) : 25;
  const min = closes.length > 0 ? Math.min(...closes) : 12;
  const yDomain = isFinite(min) && isFinite(max)
    ? [Math.floor(min) - 2, Math.ceil(max) + 2]
    : [10, 35];
  const latest = series[series.length - 1];
  const s = latest && latest.close != null ? vixSentiment(latest.close) : { color: 'var(--color-ink)' };

  return (
    <ResponsiveContainer width="100%" height={height}>
      <AreaChart data={series} margin={{ top: 6, right: 6, left: 0, bottom: 0 }}>
        <defs>
          <linearGradient id="vixGradient" x1="0" y1="0" x2="0" y2="1">
            <stop offset="5%" stopColor={s.color} stopOpacity={0.14} />
            <stop offset="95%" stopColor={s.color} stopOpacity={0} />
          </linearGradient>
        </defs>
        {showAxes && (
          <XAxis
            dataKey="date"
            tickFormatter={(v) => safeDateFormat(v, 'dd MMM')}
            minTickGap={34}
            tick={{ fill: 'var(--color-ink-muted)', fontSize: 10.5, fontFamily: 'var(--font-mono)' }}
            axisLine={{ stroke: 'var(--color-rule-soft)' }}
            tickLine={false}
          />
        )}
        {showAxes && (
          <YAxis
            domain={yDomain}
            tick={{ fill: 'var(--color-ink-muted)', fontSize: 10.5, fontFamily: 'var(--font-mono)' }}
            axisLine={{ stroke: 'var(--color-rule-soft)' }}
            tickLine={false}
            width={28}
          />
        )}
        <Tooltip content={<CustomTooltip />} />
        <ReferenceLine y={20} stroke="var(--color-warn)" strokeDasharray="3 3" strokeWidth={1} />
        <ReferenceLine y={30} stroke="var(--color-loss)" strokeDasharray="3 3" strokeWidth={1} />
        <Area
          type="monotone"
          dataKey="close"
          stroke={s.color}
          strokeWidth={1.75}
          fill="url(#vixGradient)"
          dot={false}
          activeDot={{ r: 3.5, fill: s.color, stroke: 'var(--color-canvas)', strokeWidth: 1.5 }}
        />
      </AreaChart>
    </ResponsiveContainer>
  );
};
