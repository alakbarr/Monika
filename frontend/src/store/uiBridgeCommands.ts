// ==============================================================================
// File: src/store/uiBridgeCommands.ts
// Description: Allowlisted AI-to-UI Bridge Command Dispatcher (No eval / No DOM injection)
// ==============================================================================

import type { ChartWorkspaceConfig } from '../types/ui';
import { TIMEFRAME_SECONDS } from '../lib/chartWorkspaceHelpers';
import { resolveTab } from './chartConfigStoreHelpers';

export const UI_REFRESH_DRAWINGS_EVENT = 'monika:refresh-drawings';

export interface UiStateSnapshot {
  theme: 'light' | 'dark';
  active_tab: string;
  selected_symbol: string | null;
  chart_timeframe: string;
  indicators: string[];
}

export interface UiCommandResult {
  ok: boolean;
  state: UiStateSnapshot;
  snapshot?: Record<string, unknown>;
  error?: string;
}

export interface UiStoreHandles {
  theme: 'light' | 'dark';
  activeTab: string;
  selectedSymbol: string | null;
  chartConfigs: {
    global: ChartWorkspaceConfig;
    symbols: Record<string, ChartWorkspaceConfig>;
    loadedFromServer: boolean;
  };
  setTheme: (theme: 'light' | 'dark') => void;
  setActiveTab: (tab: string) => void;
  setSelectedSymbol: (symbol: string | null) => void;
  setChartGlobalConfig: (config: ChartWorkspaceConfig) => void;
}

const VALID_TABS = new Set<string>([
  'chat',
  'sessions',
  'subagents',
  'memories',
  'skills',
  'macro',
  'asset_analysis',
  'trade_signals',
  'news',
  'twitter',
  'vix',
  'fedwatch',
  'sentiment',
  'calendar_cot',
  'trading_terminal',
  'performance_metrics',
  'trade_history',
  'strategy_backtest',
  'llm_benchmark',
  'settings_trade_risk',
  'settings_engine_data',
  'settings_app',
  'settings_llm',
  'settings_budget',
  'settings_plugins_mcp',
  'settings_credential',
  'sys_risk_monitor',
  'sys_dag',
  'sys_observability',
  'sys_diagnostics',
  'sys_pty',
]);

const INDICATOR_ALIASES: Record<string, string> = {
  bb: 'bollinger',
  smc: 'smc_bos',
  fvg: 'smc_fvg',
  order_blocks: 'smc_order_blocks',
  liquidity: 'smc_liquidity',
};

function readActiveIndicators(cfg: ChartWorkspaceConfig): string[] {
  const list: string[] = [];
  const ov = cfg.overlays;
  const osc = cfg.oscillators;
  if (ov.ema.enabled) list.push('ema');
  if (ov.sma.enabled) list.push('sma');
  if (ov.bollinger.enabled) list.push('bollinger');
  if (ov.smc_order_blocks) list.push('smc_order_blocks');
  if (ov.smc_fvg) list.push('smc_fvg');
  if (ov.smc_bos) list.push('smc_bos');
  if (ov.smc_liquidity) list.push('smc_liquidity');
  if (osc.rsi.enabled) list.push('rsi');
  if (osc.macd.enabled) list.push('macd');
  if (osc.volume.enabled) list.push('volume');
  return list;
}

export function buildUiSnapshot(handles: UiStoreHandles): UiStateSnapshot {
  const cfg = handles.chartConfigs.global;
  return {
    theme: handles.theme,
    active_tab: handles.activeTab,
    selected_symbol: handles.selectedSymbol,
    chart_timeframe: cfg.timeframe,
    indicators: readActiveIndicators(cfg),
  };
}

function applyIndicatorToggle(
  cfg: ChartWorkspaceConfig,
  rawName: string,
  explicitEnabled?: boolean,
): ChartWorkspaceConfig | null {
  const key = INDICATOR_ALIASES[rawName.toLowerCase()] || rawName.toLowerCase();
  const next: ChartWorkspaceConfig = JSON.parse(JSON.stringify(cfg)) as ChartWorkspaceConfig;
  const ov = next.overlays;
  const osc = next.oscillators;

  const toggleBool = (curr: boolean) => (typeof explicitEnabled === 'boolean' ? explicitEnabled : !curr);

  if (key === 'ema' || key === 'sma' || key === 'bollinger') {
    ov[key].enabled = toggleBool(ov[key].enabled);
    return next;
  }
  if (key === 'smc_order_blocks' || key === 'smc_fvg' || key === 'smc_bos' || key === 'smc_liquidity') {
    ov[key] = toggleBool(ov[key]);
    return next;
  }
  if (key === 'rsi' || key === 'macd' || key === 'volume') {
    osc[key].enabled = toggleBool(osc[key].enabled);
    return next;
  }
  return null;
}

function syncChartGlobalIndicators(
  cfg: ChartWorkspaceConfig,
  desiredIndicators: string[],
): ChartWorkspaceConfig {
  const wanted = new Set(desiredIndicators.map((item) => INDICATOR_ALIASES[item.toLowerCase()] || item.toLowerCase()));
  const next: ChartWorkspaceConfig = JSON.parse(JSON.stringify(cfg)) as ChartWorkspaceConfig;
  next.overlays.ema.enabled = wanted.has('ema');
  next.overlays.sma.enabled = wanted.has('sma');
  next.overlays.bollinger.enabled = wanted.has('bollinger');
  next.overlays.smc_order_blocks = wanted.has('smc_order_blocks');
  next.overlays.smc_fvg = wanted.has('smc_fvg');
  next.overlays.smc_bos = wanted.has('smc_bos');
  next.overlays.smc_liquidity = wanted.has('smc_liquidity');
  next.oscillators.rsi.enabled = wanted.has('rsi');
  next.oscillators.macd.enabled = wanted.has('macd');
  next.oscillators.volume.enabled = wanted.has('volume');
  return next;
}

export function executeUiBridgeCommand(
  handles: UiStoreHandles,
  rawCommand: Record<string, unknown>,
  onUpdatedSnapshot: () => UiStateSnapshot,
): UiCommandResult {
  const action = String(rawCommand.action || '').trim();

  if (action === 'set_theme') {
    if (rawCommand.theme !== 'light' && rawCommand.theme !== 'dark') {
      return { ok: false, state: buildUiSnapshot(handles), error: 'Invalid theme; expected light or dark.' };
    }
    handles.setTheme(rawCommand.theme);
    return { ok: true, state: onUpdatedSnapshot() };
  }

  if (action === 'navigate_tab') {
    if (typeof rawCommand.tab !== 'string' || !rawCommand.tab.trim()) {
      return { ok: false, state: buildUiSnapshot(handles), error: 'navigate_tab requires a non-empty string tab.' };
    }
    const resolved = resolveTab(rawCommand.tab);
    if (!VALID_TABS.has(resolved)) {
      return { ok: false, state: buildUiSnapshot(handles), error: `Unsupported dashboard tab '${rawCommand.tab}'.` };
    }
    handles.setActiveTab(resolved);
    return { ok: true, state: onUpdatedSnapshot() };
  }

  if (action === 'set_chart_view') {
    const sym = typeof rawCommand.symbol === 'string' ? rawCommand.symbol.trim().toUpperCase() : '';
    const tf = typeof rawCommand.timeframe === 'string' ? rawCommand.timeframe.trim().toUpperCase() : '';
    if (!sym && !tf) {
      return { ok: false, state: buildUiSnapshot(handles), error: 'set_chart_view requires symbol or timeframe.' };
    }
    if (sym) {
      handles.setSelectedSymbol(sym);
    }
    if (tf) {
      if (!(tf in TIMEFRAME_SECONDS)) {
        return { ok: false, state: buildUiSnapshot(handles), error: `Invalid chart timeframe '${tf}'.` };
      }
      handles.setChartGlobalConfig({
        ...handles.chartConfigs.global,
        timeframe: tf as ChartWorkspaceConfig['timeframe'],
      });
    }
    return { ok: true, state: onUpdatedSnapshot() };
  }

  if (action === 'toggle_indicator') {
    const ind = typeof rawCommand.indicator === 'string' ? rawCommand.indicator.trim() : '';
    const explicit = typeof rawCommand.enabled === 'boolean' ? rawCommand.enabled : undefined;
    const updatedCfg = applyIndicatorToggle(handles.chartConfigs.global, ind, explicit);
    if (!updatedCfg) {
      return { ok: false, state: buildUiSnapshot(handles), error: `Unsupported indicator '${ind}'.` };
    }
    handles.setChartGlobalConfig(updatedCfg);
    return { ok: true, state: onUpdatedSnapshot() };
  }

  if (action === 'refresh_drawings') {
    window.dispatchEvent(
      new CustomEvent(UI_REFRESH_DRAWINGS_EVENT, {
        detail: { symbol: rawCommand.symbol, timeframe: rawCommand.timeframe },
      }),
    );
    return { ok: true, state: buildUiSnapshot(handles) };
  }

  if (action === 'capture_chart_canvas') {
    const canvas = document.querySelector('canvas');
    if (!canvas) {
      return { ok: false, state: buildUiSnapshot(handles), error: 'No chart canvas element mounted.' };
    }
    let dataUrl = '';
    if (typeof canvas.toDataURL === 'function') {
      dataUrl = canvas.toDataURL('image/png');
    }
    return {
      ok: true,
      state: buildUiSnapshot(handles),
      snapshot: {
        width: canvas.width,
        height: canvas.height,
        data_url_prefix: dataUrl.slice(0, 64),
      },
    };
  }

  if (action === 'get_ui_state') {
    return { ok: true, state: buildUiSnapshot(handles) };
  }

  if (action === 'hydrate_preferences') {
    const prefs = rawCommand.preferences as Record<string, unknown> | undefined;
    if (prefs) {
      if (prefs.theme === 'light' || prefs.theme === 'dark') {
        handles.setTheme(prefs.theme);
      }
      if (typeof prefs.active_tab === 'string' && VALID_TABS.has(resolveTab(prefs.active_tab))) {
        handles.setActiveTab(resolveTab(prefs.active_tab));
      }
      if (typeof prefs.selected_symbol === 'string' && prefs.selected_symbol.trim()) {
        handles.setSelectedSymbol(prefs.selected_symbol.trim().toUpperCase());
      }
      let nextCfg = handles.chartConfigs.global;
      if (typeof prefs.chart_timeframe === 'string' && prefs.chart_timeframe in TIMEFRAME_SECONDS) {
        nextCfg = { ...nextCfg, timeframe: prefs.chart_timeframe as ChartWorkspaceConfig['timeframe'] };
      }
      if (Array.isArray(prefs.indicators)) {
        nextCfg = syncChartGlobalIndicators(nextCfg, prefs.indicators.map(String));
      }
      handles.setChartGlobalConfig(nextCfg);
    }
    return { ok: true, state: onUpdatedSnapshot() };
  }

  return { ok: false, state: buildUiSnapshot(handles), error: `Unknown UI command '${action}'.` };
}
