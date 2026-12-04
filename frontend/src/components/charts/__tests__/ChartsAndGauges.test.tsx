import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { sounds } from '../../../lib/soundEffects';

const RechartsDataCtx = React.createContext<Array<Record<string, unknown>>>([]);

vi.mock('recharts', () => {
  const ChartShell = ({ data, children }: { data?: Array<Record<string, unknown>>; children?: React.ReactNode }) => (
    <RechartsDataCtx.Provider value={data || []}>
      <svg data-testid="recharts-chart">{children}</svg>
    </RechartsDataCtx.Provider>
  );

  return {
    ResponsiveContainer: ({ children }: { children?: React.ReactNode }) => (
      <div data-testid="responsive-container">{children}</div>
    ),
    BarChart: ChartShell,
    LineChart: ChartShell,
    AreaChart: ChartShell,
    Bar: ({ dataKey }: { dataKey?: string }) => <g data-testid={`bar-${dataKey}`} />,
    Line: ({ dot }: { dot?: React.ReactElement }) => {
      const data = React.useContext(RechartsDataCtx);
      const DotComp = dot?.type as React.FC<{ cx?: number; cy?: number; payload?: unknown }> | undefined;
      return (
        <g>
          {data.map((row, idx) => (
            DotComp ? <DotComp key={idx} cx={10 + idx * 10} cy={20 + idx * 10} payload={row} /> : null
          ))}
          {DotComp && <DotComp cx={40} cy={40} payload={{}} />}
        </g>
      );
    },
    Area: ({ dot }: { dot?: React.ReactElement }) => {
      const data = React.useContext(RechartsDataCtx);
      const DotComp = dot?.type as React.FC<{ cx?: number; cy?: number; payload?: unknown }> | undefined;
      return (
        <g data-testid="recharts-area">
          {data.map((row, idx) => (
            DotComp ? <DotComp key={idx} cx={10 + idx * 10} cy={20 + idx * 10} payload={row} /> : null
          ))}
          {DotComp && <DotComp cx={40} cy={40} payload={{}} />}
        </g>
      );
    },
    XAxis: ({ tickFormatter }: { tickFormatter?: (v: unknown) => string }) => (
      <g data-testid="xaxis">
        <text>
          {tickFormatter ? `${tickFormatter(0)}|${tickFormatter(1)}|${tickFormatter('2026-11-24')}|${tickFormatter('not-a-date')}|${tickFormatter(null as never)}` : null}
        </text>
      </g>
    ),
    YAxis: ({ domain, tickFormatter }: { domain?: ((d: [number, number]) => [number, number]) | [number, number]; tickFormatter?: (v: number) => string }) => (
      <g data-testid="yaxis">
        <text>
          {typeof domain === 'function'
            ? JSON.stringify([domain([NaN, NaN]), domain([10000, 10000]), domain([9500, 10500])])
            : JSON.stringify(domain)}
          {tickFormatter ? `|${tickFormatter(NaN)}|${tickFormatter(500)}|${tickFormatter(10500)}` : ''}
        </text>
      </g>
    ),
    Tooltip: ({ content }: { content?: React.ReactNode | ((props: { active?: boolean; payload?: unknown[]; label?: string }) => React.ReactNode) }) => {
      const data = React.useContext(RechartsDataCtx);
      const renderTip = (props: { active?: boolean; payload?: unknown[]; label?: string }) => {
        if (typeof content === 'function') return content(props);
        if (React.isValidElement(content)) {
          return React.cloneElement(content as React.ReactElement<Record<string, unknown>>, props);
        }
        return null;
      };
      return (
        <foreignObject data-testid="tooltip-probe">
          <div>
            {renderTip({ active: false, payload: [] })}
            {renderTip({ active: true, payload: [] })}
            {data.some((r) => 'close' in r) && renderTip({ active: true, payload: [{ payload: undefined }] })}
            {data.map((row, idx) => (
              <React.Fragment key={idx}>
                {renderTip({
                  active: true,
                  label: typeof row.symbol === 'string' ? row.symbol : 'EURUSD',
                  payload: [
                    { dataKey: 'buy', value: 5, payload: row },
                    { dataKey: 'sell', value: [1, 2], payload: row },
                    { dataKey: 'unknown_key', value: 0, payload: row },
                    { dataKey: undefined as never, value: 0, payload: row },
                  ],
                })}
              </React.Fragment>
            ))}
          </div>
        </foreignObject>
      );
    },
    ReferenceLine: () => <g data-testid="ref-line" />,
    CartesianGrid: () => <g data-testid="grid" />,
  };
});

import { DecisionDistChart } from '../DecisionDistribution';
import { EquityChart } from '../EquityChart';
import { FactorHeatmap } from '../FactorHeatmap';
import { VixSparkline } from '../VixSparkline';
import { WinRateGauge } from '../WinRateGauge';

describe('Charts, gauges, and FactorHeatmap coverage', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(sounds, 'playClick').mockImplementation(() => {});
  });

  it('DecisionDistChart renders legend, bars, and tooltip variants safely', () => {
    render(
      <DecisionDistChart
        data={{
          EURUSD: { buy: 4, sell: 2, wait: 3, avoid: 1, trade_rate_pct: 60 } as never,
          GBPUSD: { buy: 0, sell: 0, wait: 0, avoid: 0, trade_rate_pct: 0 } as never,
        }}
      />,
    );
    expect(screen.getByText('Long (Buy)')).toBeInTheDocument();
    expect(screen.getAllByText('EURUSD').length).toBeGreaterThan(0);

    render(<DecisionDistChart data={undefined as never} />);
  });

  it('EquityChart renders rising and falling curves, dots, yDomain branches, and tooltips', () => {
    render(
      <EquityChart
        startEquity={10000}
        data={[
          { index: 0, equity: 10250, symbol: 'EURUSD', exit_reason: 'tp_hit' },
          { index: 1, equity: 9900, exit_reason: 'sl_hit' },
          { index: 2, equity: 9900, exit_reason: 'manual_close' },
        ]}
      />,
    );
    expect(screen.getByText('$10250.00')).toBeInTheDocument();
    expect(screen.getByText('Baseline · EURUSD')).toBeInTheDocument();
    expect(screen.getByText('Trade #1')).toBeInTheDocument();

    render(
      <EquityChart
        startEquity={10000}
        data={[{ index: 0, equity: 10500 }]}
      />,
    );
    render(<EquityChart startEquity={10000} data={null as never} />);
  });

  it('VixSparkline renders empty fallback, sparkline without axes, with axes, and invalid numeric fallback', () => {
    render(<VixSparkline data={[]} height={60} />);
    expect(screen.getByText(/No VIX historical data available/i)).toBeInTheDocument();

    render(
      <VixSparkline
        showAxes={true}
        data={[
          { date: '2026-11-23', close: 18.5 } as never,
          { date: '2026-11-24', close: 31.2 } as never,
        ]}
      />,
    );
    expect(screen.getByText('VIX 18.50')).toBeInTheDocument();

    render(
      <VixSparkline
        showAxes={false}
        data={[{ date: 'bad-date', close: null } as never, { date: 12345 as never, close: 15 }]}
      />,
    );
    render(<VixSparkline data={[{ date: '2026-11-24', close: null } as never]} />);
    render(<VixSparkline data={[{ date: '2026-11-24', close: Infinity } as never]} />);
  });

  it('WinRateGauge renders SVG Donut Ring across gain/warn/loss/zero/NaN states', () => {
    render(<WinRateGauge winRate={64.2} />);
    expect(screen.getByText('WIN RATE')).toBeInTheDocument();
    expect(screen.getByText('64.2')).toBeInTheDocument();
    render(<WinRateGauge winRate={48.0} />);
    render(<WinRateGauge winRate={0} />);
    render(<WinRateGauge winRate={Number.NaN} />);
  });

  it('FactorHeatmap covers matrix & ranked list modes, significance filtering, static fallback badge, and IC/assessment tones', () => {
    const factors = {
      dxy_confirms: { win_rate: 50, total: 10, wins: 5, assessment: 'NEUTRAL' },
      fundamental_bias: { win_rate: 0.72, total: 20, wins: 14, assessment: 'STRONG_PREDICTOR', p_value: 0.012, significant: true },
      custom_bear_alpha: { win_rate: 32, total: 10, wins: 3, assessment: 'NEGATIVE_PREDICTOR', significant: false },
      no_assessment_alpha: { win_rate: 48, total: 5, wins: 2, assessment: '' },
    };

    const { rerender } = render(<FactorHeatmap data={factors} />);
    expect(screen.getByText('Fundamental Macro Bias')).toBeInTheDocument();
    expect(screen.getAllByText('custom_bear_alpha')).toHaveLength(2);
    expect(screen.getByText('p=0.012')).toBeInTheDocument();

    // Filter FDR significant factors only
    fireEvent.click(screen.getByRole('button', { name: /ALL FACTORS/i }));
    expect(screen.getByRole('button', { name: /SHOWING SIGNIFICANT ONLY \(FDR\)/i })).toBeInTheDocument();
    expect(screen.queryByText('no_assessment_alpha')).not.toBeInTheDocument();

    // Switch to Ranked List view and back to Matrix view
    fireEvent.click(screen.getByRole('button', { name: /RANKED LIST/i }));
    expect(screen.getByText(/72\.0% \(14\/20\)/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /SHOWING SIGNIFICANT ONLY \(FDR\)/i }));
    expect(screen.getByText('custom_bear_alpha')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /2D MATRIX/i }));

    // Static fallback badge (total === 0) and empty state after filter
    rerender(
      <FactorHeatmap
        data={{
          d1_trend: { win_rate: 0.5, total: 0, wins: 0, assessment: 'UNVERIFIED' },
          vix_ok: { win_rate: 60, total: 0, wins: 0, assessment: 'UNVERIFIED' },
          near_fvg: { win_rate: 0.4, total: 0, wins: 0, assessment: 'UNVERIFIED' },
        }}
      />,
    );
    expect(screen.getByText(/STATIC BASELINE ESTIMATE/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /ALL FACTORS/i }));
    expect(screen.getByText('No factors matching filter criteria.')).toBeInTheDocument();

    rerender(<FactorHeatmap data={undefined as never} isLive={false} />);
    expect(screen.getByText(/STATIC BASELINE ESTIMATE/i)).toBeInTheDocument();
    expect(screen.getByText(/No confluence factor attribution recorded/i)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /2D MATRIX/i })).not.toBeInTheDocument();
  });
});
