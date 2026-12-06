// ==============================================================================
// File: src/lib/chartWorkspaceHelpers.ts
// Description: Chart Workspace Configuration Normalization, Preset Mapping,
// and Live WebSocket Tick Candle Merging Helpers.
// (Indicator & Pivot Point computations reside on the Backend Rust/Polars SSOT.)
// ==============================================================================

import type {
  ChartOscillatorsConfig,
  ChartOverlaysConfig,
  ChartPresetId,
  ChartWorkspaceConfig,
  CustomChartIndicatorEntry,
} from '../types/ui';
import workspacePresetsJson from '../data/workspace_presets.json';

export const TIMEFRAME_SECONDS: Record<string, number> = {
  M1: 60,
  M5: 300,
  M15: 900,
  M30: 1800,
  H1: 3600,
  H4: 14400,
  D1: 86400,
  W1: 604800,
  MN1: 2592000,
};

export const CHART_PRESETS: Record<ChartPresetId, ChartWorkspaceConfig> =
  workspacePresetsJson as Record<ChartPresetId, ChartWorkspaceConfig>;

export const DEFAULT_CHART_WORKSPACE_CONFIG: ChartWorkspaceConfig =
  CHART_PRESETS.smc_institutional;

export interface ClientCandle {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume?: number;
}

export interface ServerIndicatorPoint {
  time: number;
  value: number;
  direction?: number;
  bullish?: boolean;
  color?: string;
}

export interface ChartPivotPoints {
  pivot?: number | null;
  r1?: number | null;
  r2?: number | null;
  r3?: number | null;
  s1?: number | null;
  s2?: number | null;
  s3?: number | null;
}

export function normalizeChartWorkspaceConfig(
  raw?: Partial<ChartWorkspaceConfig> | null
): ChartWorkspaceConfig {
  const fallback = DEFAULT_CHART_WORKSPACE_CONFIG;
  if (!raw) return JSON.parse(JSON.stringify(fallback)) as ChartWorkspaceConfig;

  const overlaysRaw: Partial<ChartOverlaysConfig> = raw.overlays || {};
  const oscillatorsRaw: Partial<ChartOscillatorsConfig> = raw.oscillators || {};

  const normalized: ChartWorkspaceConfig = {
    preset_id: raw.preset_id || fallback.preset_id,
    timeframe: raw.timeframe || fallback.timeframe,
    vision_sync_enabled:
      typeof raw.vision_sync_enabled === 'boolean'
        ? raw.vision_sync_enabled
        : fallback.vision_sync_enabled,
    scope: raw.scope || 'global',
    symbol: raw.symbol,
    overlays: {
      ema: {
        enabled: Boolean(overlaysRaw.ema?.enabled ?? fallback.overlays.ema.enabled),
        periods: Array.isArray(overlaysRaw.ema?.periods)
          ? overlaysRaw.ema.periods
          : fallback.overlays.ema.periods,
      },
      sma: {
        enabled: Boolean(overlaysRaw.sma?.enabled ?? fallback.overlays.sma.enabled),
        periods: Array.isArray(overlaysRaw.sma?.periods)
          ? overlaysRaw.sma.periods
          : fallback.overlays.sma.periods,
      },
      wma: {
        enabled: Boolean(overlaysRaw.wma?.enabled ?? fallback.overlays.wma.enabled),
        periods: Array.isArray(overlaysRaw.wma?.periods)
          ? overlaysRaw.wma.periods
          : fallback.overlays.wma.periods,
      },
      bollinger: {
        enabled: Boolean(overlaysRaw.bollinger?.enabled ?? fallback.overlays.bollinger.enabled),
        period: Number(overlaysRaw.bollinger?.period ?? fallback.overlays.bollinger.period) || 20,
        std_dev: Number(overlaysRaw.bollinger?.std_dev ?? fallback.overlays.bollinger.std_dev) || 2,
      },
      keltner: {
        enabled: Boolean(overlaysRaw.keltner?.enabled ?? fallback.overlays.keltner.enabled),
        window: Number(overlaysRaw.keltner?.window ?? fallback.overlays.keltner.window) || 20,
        window_atr:
          Number(overlaysRaw.keltner?.window_atr ?? fallback.overlays.keltner.window_atr) || 10,
        multiplier:
          Number(overlaysRaw.keltner?.multiplier ?? fallback.overlays.keltner.multiplier) || 2.0,
      },
      donchian: {
        enabled: Boolean(overlaysRaw.donchian?.enabled ?? fallback.overlays.donchian.enabled),
        window: Number(overlaysRaw.donchian?.window ?? fallback.overlays.donchian.window) || 20,
      },
      vwap: {
        enabled: Boolean(overlaysRaw.vwap?.enabled ?? fallback.overlays.vwap.enabled),
        window: overlaysRaw.vwap?.window ?? fallback.overlays.vwap.window,
      },
      supertrend: {
        enabled: Boolean(overlaysRaw.supertrend?.enabled ?? fallback.overlays.supertrend.enabled),
        period: Number(overlaysRaw.supertrend?.period ?? fallback.overlays.supertrend.period) || 10,
        multiplier:
          Number(overlaysRaw.supertrend?.multiplier ?? fallback.overlays.supertrend.multiplier) || 3,
      },
      ichimoku: {
        enabled: Boolean(overlaysRaw.ichimoku?.enabled ?? fallback.overlays.ichimoku.enabled),
        tenkan: Number(overlaysRaw.ichimoku?.tenkan ?? fallback.overlays.ichimoku.tenkan) || 9,
        kijun: Number(overlaysRaw.ichimoku?.kijun ?? fallback.overlays.ichimoku.kijun) || 26,
        senkou_b:
          Number(overlaysRaw.ichimoku?.senkou_b ?? fallback.overlays.ichimoku.senkou_b) || 52,
      },
      pivot_points: {
        enabled: Boolean(
          overlaysRaw.pivot_points?.enabled ?? fallback.overlays.pivot_points.enabled
        ),
        method: overlaysRaw.pivot_points?.method || fallback.overlays.pivot_points.method,
      },
      smc_order_blocks: Boolean(
        overlaysRaw.smc_order_blocks ?? fallback.overlays.smc_order_blocks
      ),
      smc_fvg: Boolean(overlaysRaw.smc_fvg ?? fallback.overlays.smc_fvg),
      smc_bos: Boolean(overlaysRaw.smc_bos ?? fallback.overlays.smc_bos),
      smc_liquidity: Boolean(overlaysRaw.smc_liquidity ?? fallback.overlays.smc_liquidity),
      volume_profile: Boolean(overlaysRaw.volume_profile ?? fallback.overlays.volume_profile),
      timesfm_cone: Boolean(overlaysRaw.timesfm_cone ?? fallback.overlays.timesfm_cone),
      show_positions: Boolean(overlaysRaw.show_positions ?? fallback.overlays.show_positions),
      show_ai_proposals: Boolean(
        overlaysRaw.show_ai_proposals ?? fallback.overlays.show_ai_proposals
      ),
    },
    oscillators: {
      volume: {
        enabled: Boolean(oscillatorsRaw.volume?.enabled ?? fallback.oscillators.volume.enabled),
        ma_period:
          Number(oscillatorsRaw.volume?.ma_period ?? fallback.oscillators.volume.ma_period) || 20,
      },
      rsi: {
        enabled: Boolean(oscillatorsRaw.rsi?.enabled ?? fallback.oscillators.rsi.enabled),
        period: Number(oscillatorsRaw.rsi?.period ?? fallback.oscillators.rsi.period) || 14,
        overbought:
          Number(oscillatorsRaw.rsi?.overbought ?? fallback.oscillators.rsi.overbought) || 70,
        oversold:
          Number(oscillatorsRaw.rsi?.oversold ?? fallback.oscillators.rsi.oversold) || 30,
      },
      macd: {
        enabled: Boolean(oscillatorsRaw.macd?.enabled ?? fallback.oscillators.macd.enabled),
        fast: Number(oscillatorsRaw.macd?.fast ?? fallback.oscillators.macd.fast) || 12,
        slow: Number(oscillatorsRaw.macd?.slow ?? fallback.oscillators.macd.slow) || 26,
        signal: Number(oscillatorsRaw.macd?.signal ?? fallback.oscillators.macd.signal) || 9,
      },
      stochastic: {
        enabled: Boolean(
          oscillatorsRaw.stochastic?.enabled ?? fallback.oscillators.stochastic.enabled
        ),
        k_period:
          Number(oscillatorsRaw.stochastic?.k_period ?? fallback.oscillators.stochastic.k_period) ||
          14,
        d_period:
          Number(oscillatorsRaw.stochastic?.d_period ?? fallback.oscillators.stochastic.d_period) ||
          3,
      },
      adx: {
        enabled: Boolean(oscillatorsRaw.adx?.enabled ?? fallback.oscillators.adx.enabled),
        period: Number(oscillatorsRaw.adx?.period ?? fallback.oscillators.adx.period) || 14,
      },
      atr: {
        enabled: Boolean(oscillatorsRaw.atr?.enabled ?? fallback.oscillators.atr.enabled),
        period: Number(oscillatorsRaw.atr?.period ?? fallback.oscillators.atr.period) || 14,
      },
      cvd_volatility: {
        enabled: Boolean(
          oscillatorsRaw.cvd_volatility?.enabled ?? fallback.oscillators.cvd_volatility.enabled
        ),
        mode: oscillatorsRaw.cvd_volatility?.mode || fallback.oscillators.cvd_volatility.mode,
        window:
          Number(
            oscillatorsRaw.cvd_volatility?.window ?? fallback.oscillators.cvd_volatility.window
          ) || 20,
      },
    },
  };

  if (typeof raw.pane_count === 'number' && Number.isFinite(raw.pane_count)) {
    const clamped = Math.max(1, Math.min(3, Math.trunc(raw.pane_count)));
    normalized.pane_count = clamped as 1 | 2 | 3;
  }
  if (Array.isArray(raw.pane_oscillators)) {
    const cleaned = raw.pane_oscillators
      .map((item) => String(item).trim())
      .filter((item) => item.length > 0)
      .slice(0, 2);
    normalized.pane_oscillators = cleaned;
  }

  if (Array.isArray(raw.custom_indicators)) {
    const cleanedCustom: CustomChartIndicatorEntry[] = [];
    const seen = new Set<string>();
    for (const item of raw.custom_indicators) {
      if (!item || typeof item !== 'object') continue;
      const rawId = typeof item.id === 'string' ? item.id.trim() : '';
      const rawSlug = typeof item.slug === 'string' ? item.slug.trim().toLowerCase() : '';
      const slug = rawSlug || rawId.toLowerCase();
      const id = rawId || slug;
      if (!id || seen.has(id)) continue;
      seen.add(id);
      const mode: CustomChartIndicatorEntry['render_mode'] =
        item.render_mode === 'overlay' || item.render_mode === 'probability_band'
          ? item.render_mode
          : 'oscillator';
      cleanedCustom.push({
        id,
        slug,
        name: typeof item.name === 'string' && item.name.trim() ? item.name.trim() : slug,
        render_mode: mode,
        enabled: Boolean(item.enabled ?? true),
      });
    }
    normalized.custom_indicators = cleanedCustom;
  }

  return normalized;
}

export function resolveChartPanes(config: ChartWorkspaceConfig): {
  paneCount: 1 | 2 | 3;
  activeOscillators: string[];
} {
  const osc = config.oscillators;
  const enabledList: string[] = [];
  if (osc.volume?.enabled) enabledList.push('volume');
  if (osc.rsi?.enabled) enabledList.push('rsi');
  if (osc.macd?.enabled) enabledList.push('macd');
  if (osc.stochastic?.enabled) enabledList.push('stochastic');
  if (osc.adx?.enabled) enabledList.push('adx');
  if (osc.atr?.enabled) enabledList.push('atr');
  if (osc.cvd_volatility?.enabled) enabledList.push('cvd');

  if (config.pane_count === undefined && config.pane_oscillators === undefined) {
    const derivedCount: 1 | 2 | 3 =
      enabledList.length === 0 ? 1 : enabledList.length === 1 ? 2 : 3;
    return { paneCount: derivedCount, activeOscillators: enabledList };
  }

  const paneCount: 1 | 2 | 3 =
    config.pane_count === 1 || config.pane_count === 2 || config.pane_count === 3
      ? config.pane_count
      : enabledList.length === 0
        ? 1
        : enabledList.length === 1
          ? 2
          : 3;

  const targetOscCount = paneCount - 1;
  if (targetOscCount === 0) {
    return { paneCount: 1, activeOscillators: [] };
  }

  const baseOrder = Array.isArray(config.pane_oscillators) && config.pane_oscillators.length > 0
    ? [...config.pane_oscillators]
    : [...enabledList];
  const fallbackPool = ['volume', 'rsi', 'macd', 'stochastic', 'adx', 'atr', 'cvd'];
  const selected: string[] = [];
  for (const id of [...baseOrder, ...enabledList, ...fallbackPool]) {
    if (!selected.includes(id)) {
      selected.push(id);
    }
    if (selected.length >= targetOscCount) break;
  }
  return { paneCount, activeOscillators: selected.slice(0, targetOscCount) };
}

export function countCustomIndicators(config: ChartWorkspaceConfig): number {
  return Array.isArray(config.custom_indicators)
    ? config.custom_indicators.filter((c) => Boolean(c.enabled)).length
    : 0;
}

export function countActiveIndicators(config: ChartWorkspaceConfig): {
  overlaysCount: number;
  oscillatorsCount: number;
  smcCount: number;
  total: number;
} {
  let overlaysCount = 0;
  const o = config.overlays;
  if (o.ema?.enabled) overlaysCount += o.ema.periods?.length || 0;
  if (o.sma?.enabled) overlaysCount += o.sma.periods?.length || 0;
  if (o.wma?.enabled) overlaysCount += o.wma.periods?.length || 0;
  if (o.bollinger?.enabled) overlaysCount += 1;
  if (o.keltner?.enabled) overlaysCount += 1;
  if (o.donchian?.enabled) overlaysCount += 1;
  if (o.vwap?.enabled) overlaysCount += 1;
  if (o.supertrend?.enabled) overlaysCount += 1;
  if (o.ichimoku?.enabled) overlaysCount += 1;
  if (o.pivot_points?.enabled) overlaysCount += 1;
  if (o.timesfm_cone) overlaysCount += 1;
  if (o.show_positions) overlaysCount += 1;
  if (o.show_ai_proposals) overlaysCount += 1;

  let smcCount = 0;
  if (o.smc_order_blocks) smcCount += 1;
  if (o.smc_fvg) smcCount += 1;
  if (o.smc_bos) smcCount += 1;
  if (o.smc_liquidity) smcCount += 1;
  if (o.volume_profile) smcCount += 1;

  let oscillatorsCount = 0;
  const osc = config.oscillators;
  if (osc.volume?.enabled) oscillatorsCount += 1;
  if (osc.rsi?.enabled) oscillatorsCount += 1;
  if (osc.macd?.enabled) oscillatorsCount += 1;
  if (osc.stochastic?.enabled) oscillatorsCount += 1;
  if (osc.adx?.enabled) oscillatorsCount += 1;
  if (osc.atr?.enabled) oscillatorsCount += 1;
  if (osc.cvd_volatility?.enabled) oscillatorsCount += 1;

  const customCount = countCustomIndicators(config);

  return {
    overlaysCount,
    oscillatorsCount,
    smcCount,
    total: overlaysCount + oscillatorsCount + smcCount + customCount,
  };
}

/**
 * Merges an incoming live tick into the candle array without client indicator drift.
 */
export function mergeRealtimeTickIntoCandles(
  candles: ClientCandle[],
  tickPrice: number,
  tickTimestampIsoOrSec?: string | number,
  timeframe = 'H4'
): ClientCandle[] {
  if (typeof tickPrice !== 'number' || isNaN(tickPrice) || tickPrice <= 0) {
    return candles;
  }

  const tfSec = TIMEFRAME_SECONDS[timeframe] || 14400;

  let tickSec: number;
  if (typeof tickTimestampIsoOrSec === 'number') {
    tickSec = tickTimestampIsoOrSec > 1e11 ? Math.floor(tickTimestampIsoOrSec / 1000) : tickTimestampIsoOrSec;
  } else if (typeof tickTimestampIsoOrSec === 'string') {
    const parsed = Date.parse(tickTimestampIsoOrSec);
    tickSec = !isNaN(parsed) ? Math.floor(parsed / 1000) : Math.floor(Date.now() / 1000);
  } else {
    tickSec = Math.floor(Date.now() / 1000);
  }

  const barStartSec = Math.floor(tickSec / tfSec) * tfSec;

  if (!candles || candles.length === 0) {
    return [
      {
        time: barStartSec,
        open: tickPrice,
        high: tickPrice,
        low: tickPrice,
        close: tickPrice,
        volume: 1,
      },
    ];
  }

  const last = candles[candles.length - 1];
  const lastTime = typeof last.time === 'number' ? last.time : Number(last.time);

  if (lastTime === barStartSec) {
    const updatedLast: ClientCandle = {
      ...last,
      high: Math.max(last.high, tickPrice),
      low: Math.min(last.low, tickPrice),
      close: tickPrice,
      volume: (last.volume || 0) + 1,
    };
    return [...candles.slice(0, -1), updatedLast];
  } else if (barStartSec > lastTime) {
    const newCandle: ClientCandle = {
      time: barStartSec,
      open: tickPrice,
      high: tickPrice,
      low: tickPrice,
      close: tickPrice,
      volume: 1,
    };
    return [...candles, newCandle];
  }

  return candles;
}
