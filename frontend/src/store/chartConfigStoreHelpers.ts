import type {
  OverviewResponse,
  PositionItem,
  RiskStateResponse,
} from '../types/openapi';
import type { ChartWorkspaceConfig } from '../types/ui';
import {
  DEFAULT_CHART_WORKSPACE_CONFIG,
  normalizeChartWorkspaceConfig,
} from '../lib/chartWorkspaceHelpers';

const CHART_CONFIGS_STORAGE_KEY = 'monika_chart_configs_v1';

export function getInitialChartConfigs(): {
  global: ChartWorkspaceConfig;
  symbols: Record<string, ChartWorkspaceConfig>;
  loadedFromServer: boolean;
} {
  let global = DEFAULT_CHART_WORKSPACE_CONFIG;
  const symbols: Record<string, ChartWorkspaceConfig> = {};

  if (typeof window !== 'undefined') {
    try {
      const stored = localStorage.getItem(CHART_CONFIGS_STORAGE_KEY);
      if (stored) {
        const parsed = JSON.parse(stored) as {
          global?: Partial<ChartWorkspaceConfig>;
          symbols?: Record<string, Partial<ChartWorkspaceConfig>>;
        };
        if (parsed.global) {
          global = normalizeChartWorkspaceConfig(parsed.global);
        }
        if (parsed.symbols && typeof parsed.symbols === 'object') {
          for (const [sym, cfg] of Object.entries(parsed.symbols)) {
            symbols[sym] = normalizeChartWorkspaceConfig(cfg);
          }
        }
      }
    } catch {
      // storage unreadable or corrupt
    }
  }

  return {
    global,
    symbols,
    loadedFromServer: false,
  };
}

export function persistChartConfigsLocally(data: {
  global: ChartWorkspaceConfig;
  symbols: Record<string, ChartWorkspaceConfig>;
}): void {
  if (typeof window !== 'undefined') {
    try {
      localStorage.setItem(CHART_CONFIGS_STORAGE_KEY, JSON.stringify(data));
    } catch {
      // storage unavailable
    }
  }
}

const TAB_ALIASES: Record<string, string> = {
  // Workspace IDs -> default tabs
  brief_data: 'macro',
  terminal: 'trading_terminal',
  performance: 'performance_metrics',
  lab: 'strategy_backtest',
  settings: 'settings_trade_risk',
  system_obs: 'sys_risk_monitor',
  // Legacy 5-chapter & 23-view deep-link aliases
  capital: 'trading_terminal',
  overview: 'trading_terminal',
  positions: 'trading_terminal',
  journal: 'asset_analysis',
  debates: 'asset_analysis',
  analysis: 'asset_analysis',
  brief: 'macro',
  signals: 'trade_signals',
  market: 'vix',
  market_intel: 'vix',
  memory: 'memories',
  risk: 'sys_risk_monitor',
  graph: 'sys_dag',
  observability: 'sys_observability',
  system: 'sys_diagnostics',
  edge: 'performance_metrics',
  backtest: 'strategy_backtest',
  benchmark: 'llm_benchmark',
  tokens: 'settings_budget',
  atelier: 'settings_trade_risk',
  config: 'settings_trade_risk',
  plugins: 'settings_plugins_mcp',
};

export function resolveTab(raw: string | null | undefined): string {
  if (!raw) return 'chat';
  if (TAB_ALIASES[raw]) return TAB_ALIASES[raw];
  return raw;
}

/**
 * Canonical execution mode derivation across Header, CockpitBar, and panels.
 * Fails closed to 'PAPER' unless live telemetry explicitly confirms LIVE and non-paper.
 */
export function deriveExecutionMode(
  overview?: OverviewResponse | null,
  _riskState?: RiskStateResponse | null,
): 'LIVE' | 'PAPER' {
  if (overview?.is_live === true && overview?.is_paper === false) {
    return 'LIVE';
  }
  return 'PAPER';
}

export function applyTickBatchToState(
  ticksToApply: Record<string, Record<string, unknown>>,
  currentPositions: PositionItem[],
  currentMarketQuotes: Record<string, { price: number; changePct: number }>,
  currentLastTicks: Record<string, { bid: number; ask: number; spread: number; timestamp: string }>,
): {
  positions: PositionItem[];
  marketQuotes: Record<string, { price: number; changePct: number }>;
  lastTickBySymbol: Record<string, { bid: number; ask: number; spread: number; timestamp: string }>;
} {
  let positions = currentPositions;
  const marketQuotes = { ...currentMarketQuotes };
  const lastTickBySymbol = { ...currentLastTicks };

  for (const [s, t] of Object.entries(ticksToApply)) {
    const bid = typeof t.bid === 'number' ? t.bid : Number(t.bid) || 0;
    const ask = typeof t.ask === 'number' ? t.ask : Number(t.ask) || bid;
    const spread = typeof t.spread === 'number' ? t.spread : Math.max(0, ask - bid);
    const timestamp = (t.timestamp as string) || (t.time as string) || new Date().toISOString();

    lastTickBySymbol[s] = { bid, ask, spread, timestamp };

    const floatingPnl =
      typeof t.floating_pnl === 'number'
        ? t.floating_pnl
        : t.floating_pnl != null
          ? Number(t.floating_pnl)
          : undefined;

    const tickTicket = t.ticket ? Number(t.ticket) : t.mt5_ticket ? Number(t.mt5_ticket) : undefined;

    positions = positions.map((p) => {
      if (p.symbol !== s) return p;
      if (tickTicket !== undefined && p.mt5_ticket !== tickTicket && p.id !== tickTicket) {
        return p;
      }
      const isSell = (p.direction || '').toUpperCase() === 'SELL';
      const markPrice = isSell ? (ask > 0 ? ask : bid) : (bid > 0 ? bid : ask);
      const posPnl = tickTicket !== undefined && floatingPnl !== undefined ? floatingPnl : p.pnl;
      return {
        ...p,
        price_current: markPrice > 0 ? markPrice : p.price_current,
        current_price: markPrice > 0 ? markPrice : p.current_price,
        floating_pnl: posPnl !== null ? posPnl : undefined,
        pnl: posPnl,
      };
    });

    const existingQuote = marketQuotes[s];
    const rawChange = t.change_pct ?? t.changePct ?? t.pct_change;
    const changePct =
      typeof rawChange === 'number'
        ? rawChange
        : rawChange != null
          ? Number(rawChange) || 0
          : existingQuote?.changePct ?? 0;

    marketQuotes[s] = { price: bid, changePct };
  }

  return { positions, marketQuotes, lastTickBySymbol };
}
