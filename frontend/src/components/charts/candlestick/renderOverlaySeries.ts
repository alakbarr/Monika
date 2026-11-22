import { LineSeries, type IChartApi, type Time } from 'lightweight-charts';
import type { getChartPalette } from '../../../theme/tokens';
import type { ServerIndicatorPoint } from '../../../lib/chartWorkspaceHelpers';
import type { ChartWorkspaceConfig } from '../../../types/ui';

type ChartPalette = ReturnType<typeof getChartPalette>;

export function renderOverlaySeries(
  chart: IChartApi,
  overlays: ChartWorkspaceConfig['overlays'],
  serverSeries: Record<string, ServerIndicatorPoint[]>,
  palette: ChartPalette
): void {
  if (overlays.ema?.enabled && Array.isArray(overlays.ema.periods)) {
    for (const p of overlays.ema.periods) {
      const pts = serverSeries[`ema_${p}`];
      if (pts && pts.length > 0) {
        const color =
          p <= 9
            ? palette.ema9
            : p <= 20
            ? palette.ema20
            : p <= 21
            ? palette.ema21
            : p <= 50
            ? palette.ema50
            : p <= 100
            ? palette.ema100
            : palette.ema200;
        const s = chart.addSeries(LineSeries, { color, lineWidth: 1 }, 0);
        s.setData(pts.map((pt) => ({ time: pt.time as Time, value: pt.value })));
      }
    }
  }

  if (overlays.sma?.enabled && Array.isArray(overlays.sma.periods)) {
    for (const p of overlays.sma.periods) {
      const pts = serverSeries[`sma_${p}`];
      if (pts && pts.length > 0) {
        const color = p <= 20 ? palette.sma20 : p <= 50 ? palette.sma50 : palette.sma200;
        const s = chart.addSeries(LineSeries, { color, lineWidth: 1 }, 0);
        s.setData(pts.map((pt) => ({ time: pt.time as Time, value: pt.value })));
      }
    }
  }

  if (overlays.wma?.enabled && Array.isArray(overlays.wma.periods)) {
    for (const p of overlays.wma.periods) {
      const pts = serverSeries[`wma_${p}`];
      if (pts && pts.length > 0) {
        const s = chart.addSeries(LineSeries, { color: palette.wma20, lineWidth: 1 }, 0);
        s.setData(pts.map((pt) => ({ time: pt.time as Time, value: pt.value })));
      }
    }
  }

  if (overlays.bollinger?.enabled) {
    if (serverSeries['bb_upper']) {
      const up = chart.addSeries(LineSeries, { color: palette.bbUpper, lineWidth: 1 }, 0);
      up.setData(serverSeries['bb_upper'].map((p) => ({ time: p.time as Time, value: p.value })));
    }
    if (serverSeries['bb_mid']) {
      const mid = chart.addSeries(LineSeries, { color: palette.bbMid, lineWidth: 1, lineStyle: 2 }, 0);
      mid.setData(serverSeries['bb_mid'].map((p) => ({ time: p.time as Time, value: p.value })));
    }
    if (serverSeries['bb_lower']) {
      const low = chart.addSeries(LineSeries, { color: palette.bbLower, lineWidth: 1 }, 0);
      low.setData(serverSeries['bb_lower'].map((p) => ({ time: p.time as Time, value: p.value })));
    }
  }

  if (overlays.keltner?.enabled) {
    if (serverSeries['kc_upper']) {
      const up = chart.addSeries(LineSeries, { color: palette.kcUpper, lineWidth: 1 }, 0);
      up.setData(serverSeries['kc_upper'].map((p) => ({ time: p.time as Time, value: p.value })));
    }
    if (serverSeries['kc_mid']) {
      const mid = chart.addSeries(LineSeries, { color: palette.kcMid, lineWidth: 1, lineStyle: 2 }, 0);
      mid.setData(serverSeries['kc_mid'].map((p) => ({ time: p.time as Time, value: p.value })));
    }
    if (serverSeries['kc_lower']) {
      const low = chart.addSeries(LineSeries, { color: palette.kcLower, lineWidth: 1 }, 0);
      low.setData(serverSeries['kc_lower'].map((p) => ({ time: p.time as Time, value: p.value })));
    }
  }

  if (overlays.donchian?.enabled) {
    if (serverSeries['dc_upper']) {
      const up = chart.addSeries(LineSeries, { color: palette.dcUpper, lineWidth: 1 }, 0);
      up.setData(serverSeries['dc_upper'].map((p) => ({ time: p.time as Time, value: p.value })));
    }
    if (serverSeries['dc_mid']) {
      const mid = chart.addSeries(LineSeries, { color: palette.dcMid, lineWidth: 1, lineStyle: 2 }, 0);
      mid.setData(serverSeries['dc_mid'].map((p) => ({ time: p.time as Time, value: p.value })));
    }
    if (serverSeries['dc_lower']) {
      const low = chart.addSeries(LineSeries, { color: palette.dcLower, lineWidth: 1 }, 0);
      low.setData(serverSeries['dc_lower'].map((p) => ({ time: p.time as Time, value: p.value })));
    }
  }

  if (overlays.vwap?.enabled && serverSeries['vwap']) {
    const vwapSeries = chart.addSeries(LineSeries, { color: palette.vwapColor, lineWidth: 2 }, 0);
    vwapSeries.setData(serverSeries['vwap'].map((p) => ({ time: p.time as Time, value: p.value })));
  }

  if (overlays.supertrend?.enabled && serverSeries['supertrend'] && serverSeries['supertrend'].length > 0) {
    const bullData: Array<{ time: Time; value?: number }> = [];
    const bearData: Array<{ time: Time; value?: number }> = [];
    for (const pt of serverSeries['supertrend']) {
      const isBull = (pt.direction ?? 1) >= 0;
      if (isBull) {
        bullData.push({ time: pt.time as Time, value: pt.value });
        bearData.push({ time: pt.time as Time });
      } else {
        bullData.push({ time: pt.time as Time });
        bearData.push({ time: pt.time as Time, value: pt.value });
      }
    }
    if (bullData.some((d) => d.value !== undefined)) {
      const stBull = chart.addSeries(LineSeries, { color: palette.supertrendBull, lineWidth: 2 }, 0);
      stBull.setData(bullData);
    }
    if (bearData.some((d) => d.value !== undefined)) {
      const stBear = chart.addSeries(LineSeries, { color: palette.supertrendBear, lineWidth: 2 }, 0);
      stBear.setData(bearData);
    }
  }

  if (overlays.ichimoku?.enabled) {
    if (serverSeries['ichimoku_tenkan']) {
      const s = chart.addSeries(LineSeries, { color: palette.ichimokuTenkan, lineWidth: 1 }, 0);
      s.setData(serverSeries['ichimoku_tenkan'].map((p) => ({ time: p.time as Time, value: p.value })));
    }
    if (serverSeries['ichimoku_kijun']) {
      const s = chart.addSeries(LineSeries, { color: palette.ichimokuKijun, lineWidth: 1 }, 0);
      s.setData(serverSeries['ichimoku_kijun'].map((p) => ({ time: p.time as Time, value: p.value })));
    }
    if (serverSeries['ichimoku_senkou_a']) {
      const s = chart.addSeries(LineSeries, { color: palette.ichimokuSenkouA, lineWidth: 1, lineStyle: 2 }, 0);
      s.setData(serverSeries['ichimoku_senkou_a'].map((p) => ({ time: p.time as Time, value: p.value })));
    }
    if (serverSeries['ichimoku_senkou_b']) {
      const s = chart.addSeries(LineSeries, { color: palette.ichimokuSenkouB, lineWidth: 1, lineStyle: 2 }, 0);
      s.setData(serverSeries['ichimoku_senkou_b'].map((p) => ({ time: p.time as Time, value: p.value })));
    }
  }
}
