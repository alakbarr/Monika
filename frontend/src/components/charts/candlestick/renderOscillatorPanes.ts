import { HistogramSeries, LineSeries, type IChartApi, type Time } from 'lightweight-charts';
import type { getChartPalette } from '../../../theme/tokens';
import type { ServerIndicatorPoint } from '../../../lib/chartWorkspaceHelpers';
import type { ChartWorkspaceConfig } from '../../../types/ui';

type ChartPalette = ReturnType<typeof getChartPalette>;
export type OscillatorPaneId = 'volume' | 'rsi' | 'macd' | 'stochastic' | 'adx' | 'atr' | 'cvd';

export function renderOscillatorPanes(
  chart: IChartApi,
  activeOscillatorList: OscillatorPaneId[],
  activeConfig: ChartWorkspaceConfig,
  serverSeries: Record<string, ServerIndicatorPoint[]>,
  palette: ChartPalette
): void {
  let currentPaneIndex = 1;

  for (const oscName of activeOscillatorList) {
    const paneIdx = currentPaneIndex++;

    if (oscName === 'volume') {
      const volSeries = chart.addSeries(
        HistogramSeries,
        { priceFormat: { type: 'volume' }, priceScaleId: `vol_scale_${paneIdx}` },
        paneIdx
      );
      if (serverSeries['volume']) {
        volSeries.setData(
          serverSeries['volume'].map((p) => ({
            time: p.time as Time,
            value: p.value,
            color: p.bullish === false ? palette.volDown : p.color || palette.volUp,
          }))
        );
      }
      if (serverSeries['volume_ma'] && serverSeries['volume_ma'].length > 0) {
        const maSeries = chart.addSeries(
          LineSeries,
          { color: palette.volMa, lineWidth: 1, priceScaleId: `vol_scale_${paneIdx}` },
          paneIdx
        );
        maSeries.setData(serverSeries['volume_ma'].map((p) => ({ time: p.time as Time, value: p.value })));
      }
    } else if (oscName === 'rsi') {
      const rsiSeries = chart.addSeries(
        LineSeries,
        { color: palette.rsiLine, lineWidth: 2, priceScaleId: `rsi_scale_${paneIdx}` },
        paneIdx
      );
      if (serverSeries['rsi']) {
        rsiSeries.setData(serverSeries['rsi'].map((p) => ({ time: p.time as Time, value: p.value })));
      }
      const ob = activeConfig.oscillators.rsi.overbought || 70;
      const os = activeConfig.oscillators.rsi.oversold || 30;
      rsiSeries.createPriceLine({ price: ob, color: palette.rsiBand, lineWidth: 1, lineStyle: 2, title: `OB ${ob}` });
      rsiSeries.createPriceLine({ price: 50, color: palette.borderScale, lineWidth: 1, lineStyle: 3, title: '50' });
      rsiSeries.createPriceLine({ price: os, color: palette.rsiBand, lineWidth: 1, lineStyle: 2, title: `OS ${os}` });
    } else if (oscName === 'macd') {
      const histSeries = chart.addSeries(HistogramSeries, { priceScaleId: `macd_scale_${paneIdx}` }, paneIdx);
      if (serverSeries['macd_hist']) {
        histSeries.setData(
          serverSeries['macd_hist'].map((p) => ({
            time: p.time as Time,
            value: p.value,
            color: p.value >= 0 ? palette.macdHistBull : palette.macdHistBear,
          }))
        );
      }
      const macdLine = chart.addSeries(
        LineSeries,
        { color: palette.macdLine, lineWidth: 2, priceScaleId: `macd_scale_${paneIdx}` },
        paneIdx
      );
      if (serverSeries['macd_line']) {
        macdLine.setData(serverSeries['macd_line'].map((p) => ({ time: p.time as Time, value: p.value })));
      }
      const sigLine = chart.addSeries(
        LineSeries,
        { color: palette.macdSignal, lineWidth: 1, priceScaleId: `macd_scale_${paneIdx}` },
        paneIdx
      );
      if (serverSeries['macd_signal']) {
        sigLine.setData(serverSeries['macd_signal'].map((p) => ({ time: p.time as Time, value: p.value })));
      }
      histSeries.createPriceLine({ price: 0, color: palette.borderScale, lineWidth: 1, lineStyle: 3 });
    } else if (oscName === 'stochastic') {
      const kSeries = chart.addSeries(
        LineSeries,
        { color: palette.stochK, lineWidth: 2, priceScaleId: `stoch_scale_${paneIdx}` },
        paneIdx
      );
      if (serverSeries['stoch_k']) {
        kSeries.setData(serverSeries['stoch_k'].map((p) => ({ time: p.time as Time, value: p.value })));
      }
      const dSeries = chart.addSeries(
        LineSeries,
        { color: palette.stochD, lineWidth: 1, priceScaleId: `stoch_scale_${paneIdx}` },
        paneIdx
      );
      if (serverSeries['stoch_d']) {
        dSeries.setData(serverSeries['stoch_d'].map((p) => ({ time: p.time as Time, value: p.value })));
      }
      kSeries.createPriceLine({ price: 80, color: palette.borderScale, lineWidth: 1, lineStyle: 2, title: '80' });
      kSeries.createPriceLine({ price: 20, color: palette.borderScale, lineWidth: 1, lineStyle: 2, title: '20' });
    } else if (oscName === 'adx') {
      const adxSeries = chart.addSeries(
        LineSeries,
        { color: palette.adxLine, lineWidth: 2, priceScaleId: `adx_scale_${paneIdx}` },
        paneIdx
      );
      if (serverSeries['adx']) {
        adxSeries.setData(serverSeries['adx'].map((p) => ({ time: p.time as Time, value: p.value })));
      }
      const pDi = chart.addSeries(
        LineSeries,
        { color: palette.plusDi, lineWidth: 1, priceScaleId: `adx_scale_${paneIdx}` },
        paneIdx
      );
      if (serverSeries['plus_di']) {
        pDi.setData(serverSeries['plus_di'].map((p) => ({ time: p.time as Time, value: p.value })));
      }
      const mDi = chart.addSeries(
        LineSeries,
        { color: palette.minusDi, lineWidth: 1, priceScaleId: `adx_scale_${paneIdx}` },
        paneIdx
      );
      if (serverSeries['minus_di']) {
        mDi.setData(serverSeries['minus_di'].map((p) => ({ time: p.time as Time, value: p.value })));
      }
      adxSeries.createPriceLine({ price: 25, color: palette.borderScale, lineWidth: 1, lineStyle: 2, title: '25' });
    } else if (oscName === 'atr') {
      const atrSeries = chart.addSeries(
        LineSeries,
        { color: palette.atrLine, lineWidth: 2, priceScaleId: `atr_scale_${paneIdx}` },
        paneIdx
      );
      if (serverSeries['atr']) {
        atrSeries.setData(serverSeries['atr'].map((p) => ({ time: p.time as Time, value: p.value })));
      }
    } else if (oscName === 'cvd') {
      const mode = activeConfig.oscillators.cvd_volatility?.mode || 'cvd';
      const key = mode === 'yz_vol' ? 'yz_vol' : mode === 'ac1' ? 'ac1' : 'cvd';
      const cvdSeries = chart.addSeries(
        LineSeries,
        {
          color: mode === 'yz_vol' ? palette.yzVolLine : palette.cvdBull,
          lineWidth: 2,
          priceScaleId: `cvd_scale_${paneIdx}`,
        },
        paneIdx
      );
      if (serverSeries[key]) {
        cvdSeries.setData(serverSeries[key].map((p) => ({ time: p.time as Time, value: p.value })));
      }
      if (mode === 'cvd' || mode === 'ac1') {
        cvdSeries.createPriceLine({ price: 0, color: palette.borderScale, lineWidth: 1, lineStyle: 3 });
      }
    }
  }
}
