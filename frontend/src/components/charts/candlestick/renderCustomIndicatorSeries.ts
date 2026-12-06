import { LineSeries, type IChartApi, type Time } from 'lightweight-charts';
import type { ServerIndicatorPoint } from '../../../lib/chartWorkspaceHelpers';
import type { getChartPalette } from '../../../theme/tokens';
import type { CustomChartIndicatorEntry } from '../../../types/ui';

type ChartPalette = ReturnType<typeof getChartPalette>;

export function renderCustomIndicatorSeries(
  chart: IChartApi,
  customEntries: CustomChartIndicatorEntry[] | undefined,
  serverSeries: Record<string, ServerIndicatorPoint[]>,
  palette: ChartPalette,
  startPaneIndex = 1
): number {
  if (!Array.isArray(customEntries) || customEntries.length === 0) {
    return 0;
  }

  const linePalette = [palette.yzVolLine, palette.atrLine, palette.rsiLine, palette.macdLine];
  let nextPaneIndex = startPaneIndex;

  customEntries.forEach((entry, idx) => {
    if (!entry.enabled || !entry.slug) return;
    const baseKey = `custom_${entry.slug}`;
    const mainPoints = serverSeries[baseKey] || [];
    const upperPoints = serverSeries[`${baseKey}__upper`] || [];
    const lowerPoints = serverSeries[`${baseKey}__lower`] || [];

    const isOverlay = entry.render_mode === 'overlay';
    const paneIdx = isOverlay ? 0 : nextPaneIndex++;
    const priceScaleId = isOverlay ? 'right' : `custom_${entry.slug}_scale_${paneIdx}`;
    const mainColor = linePalette[idx % linePalette.length];

    const mainSeries = chart.addSeries(
      LineSeries,
      { color: mainColor, lineWidth: 2, priceScaleId },
      paneIdx
    );
    if (mainPoints.length > 0) {
      mainSeries.setData(mainPoints.map((p) => ({ time: p.time as Time, value: p.value })));
    }

    if (upperPoints.length > 0) {
      const upperSeries = chart.addSeries(
        LineSeries,
        { color: palette.ichimokuSenkouA, lineWidth: 1, lineStyle: 2, priceScaleId },
        paneIdx
      );
      upperSeries.setData(upperPoints.map((p) => ({ time: p.time as Time, value: p.value })));
    }

    if (lowerPoints.length > 0) {
      const lowerSeries = chart.addSeries(
        LineSeries,
        { color: palette.ichimokuSenkouB, lineWidth: 1, lineStyle: 2, priceScaleId },
        paneIdx
      );
      lowerSeries.setData(lowerPoints.map((p) => ({ time: p.time as Time, value: p.value })));
    }

    if (entry.render_mode === 'probability_band') {
      mainSeries.createPriceLine({
        price: 0.8,
        color: palette.ichimokuSenkouA,
        lineWidth: 1,
        lineStyle: 2,
        title: '0.80 High Prob',
      });
      mainSeries.createPriceLine({
        price: 0.5,
        color: palette.borderScale,
        lineWidth: 1,
        lineStyle: 3,
        title: '0.50 Neutral',
      });
      mainSeries.createPriceLine({
        price: 0.2,
        color: palette.ichimokuSenkouB,
        lineWidth: 1,
        lineStyle: 2,
        title: '0.20 Low Prob',
      });
    }
  });

  return nextPaneIndex - startPaneIndex;
}
