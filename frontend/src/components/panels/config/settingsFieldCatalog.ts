import {
  APP_IDENTITY_SECTION,
  ENGINE_DATA_SECTIONS,
  LLM_RUNTIME_SECTION,
  MCP_GLOBAL_SECTION,
} from './engineDataCatalog';
import type { SettingsFieldDef, SettingsSectionDef, SettingsTabId } from './settingsCatalogTypes';
import { TRADE_RISK_SECTIONS } from './tradeRiskCatalog';

export {
  APP_IDENTITY_SECTION,
  ENGINE_DATA_SECTIONS,
  LLM_RUNTIME_SECTION,
  MCP_GLOBAL_SECTION,
  TRADE_RISK_SECTIONS,
};

export const ALL_SETTINGS_SECTIONS: SettingsSectionDef[] = [
  ...TRADE_RISK_SECTIONS,
  ...ENGINE_DATA_SECTIONS,
  LLM_RUNTIME_SECTION,
  MCP_GLOBAL_SECTION,
  APP_IDENTITY_SECTION,
];

export interface FieldSearchEntry {
  id: string;
  path: string;
  label: string;
  description: string;
  tab: SettingsTabId;
  tabLabel: string;
  sectionId: string;
  sectionLabel: string;
  groupTitle: string;
  advanced: boolean;
  keywords: string;
}

const TAB_LABELS: Record<SettingsTabId, string> = {
  settings_trade_risk: 'Trade & Risk',
  settings_engine_data: 'Engine & Data',
  settings_llm: 'LLM',
  settings_budget: 'Budget',
  settings_plugins_mcp: 'Plugins & MCP',
  settings_credential: 'Credential',
  settings_app: 'App',
};

export const FIELD_LABEL_BY_PATH: Record<string, string> = {
  'trading.strategy_profile': 'Active Strategy Profile',
  'trading.asset_universe': 'Permitted Asset Universe',
  'trading.symbols': 'Active Symbols',
  'trading.restricted_assets': 'Restricted Assets Denylist',
  'execution.max_spread_multiplier': 'Per-Symbol Max Spread Multipliers',
  'paper_trading.enabled': 'Paper Trading Enabled (Capital Shield)',
  'trading.paper_trading.enabled': 'Paper Trading Enabled (Capital Shield)',
};

export const ALL_FIELD_SEARCH_ENTRIES: FieldSearchEntry[] = [];

for (const sec of ALL_SETTINGS_SECTIONS) {
  for (const grp of sec.groups) {
    for (const f of grp.fields) {
      const dotPath = f.path.join('.');
      FIELD_LABEL_BY_PATH[dotPath] = f.label;
      for (const sp of f.syncPaths || []) {
        FIELD_LABEL_BY_PATH[sp.join('.')] = f.label;
      }
      ALL_FIELD_SEARCH_ENTRIES.push({
        id: f.id,
        path: dotPath,
        label: f.label,
        description: f.description,
        tab: sec.tab,
        tabLabel: TAB_LABELS[sec.tab],
        sectionId: sec.id,
        sectionLabel: sec.label,
        groupTitle: grp.title,
        advanced: Boolean(grp.advanced),
        keywords: `${f.label} ${f.description} ${dotPath} ${sec.label} ${grp.title} ${(f.keywords || []).join(' ')}`.toLowerCase(),
      });
    }
  }
}

export function getAllCatalogPaths(): Set<string> {
  const paths = new Set<string>();
  for (const sec of ALL_SETTINGS_SECTIONS) {
    for (const grp of sec.groups) {
      for (const f of grp.fields) {
        paths.add(f.path.join('.'));
        for (const sp of f.syncPaths || []) {
          paths.add(sp.join('.'));
        }
      }
    }
  }
  return paths;
}

export function getSectionFieldPaths(sec: SettingsSectionDef): Set<string> {
  const paths = new Set<string>();
  for (const grp of sec.groups) {
    for (const f of grp.fields) {
      paths.add(f.path.join('.'));
      for (const sp of f.syncPaths || []) {
        paths.add(sp.join('.'));
      }
    }
  }
  return paths;
}

export const INTERNAL_EXCLUDED_PATHS: ReadonlySet<string> = new Set([
  '_config_version',
  'cost_tracking',
  'llm.daily_token_budget',
  'execution.expected_trade_mode',
  'execution.force_live_override',
  'trading.force_live_override',
  'trading.min_paper_trades_before_live',
  'trading.min_paper_win_rate_pct',
  'paper_trading.min_trades_for_live',
  'paper_trading.min_win_rate_for_live',
  'trading.paper_trading.min_trades_for_live',
  'trading.paper_trading.min_win_rate_for_live',
  'trading.edge_strategy.custom_profile_certification_hmac',
  'trading.previous_strategy_profile',
  'trading.symbols',
  'trading.risk.daily_drawdown_limit',
  'trading.risk.strategy_min_rr_overrides',
  'trading.risk.max_risk_per_trade_pct',
  'trading.risk.max_risk_per_trade_percent',
  'trading.risk.risk_per_trade_pct',
  'search.brave_api_key',
  'search.tavily_api_key',
  'telegram.chat_id',
  'benchmark.candidates',
  'strategies',
  'trading.edge_strategy.strategies',
  // Internal MT5 subprocess isolation & incremental OHLCV sync invariants
  'trading.mt5.process_isolation',
  'trading.mt5.critical_preempt_grace_seconds',
  'trading.mt5.incremental_ohlcv_sync',
  'trading.mt5.w1_cold_start_bars',
  'trading.mt5.incremental_min_bars',
  'trading.mt5.incremental_overlap_bars',
  // Host-managed MT5 login credential alias, legacy magic alias & internal runtime state file
  'trading.mt5.login',
  'trading.mt5.magic',
  'trading.schedule.news_watcher_state_file',
  'trading.timesfm.sizing.strategy_profiles',
  // Internal rollback/restore state field managed by profile switcher
  'trading.previous_decision_mode',
]);

export function findFieldDefById(id: string): SettingsFieldDef | undefined {
  for (const sec of ALL_SETTINGS_SECTIONS) {
    for (const grp of sec.groups) {
      const hit = grp.fields.find((f) => f.id === id);
      if (hit) return hit;
    }
  }
  return undefined;
}
