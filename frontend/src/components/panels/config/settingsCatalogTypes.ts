export type SettingsTabId =
  | 'settings_trade_risk'
  | 'settings_engine_data'
  | 'settings_llm'
  | 'settings_budget'
  | 'settings_plugins_mcp'
  | 'settings_credential'
  | 'settings_app';

export type SettingsFieldKind =
  | 'boolean'
  | 'number'
  | 'nullable_number'
  | 'select'
  | 'text'
  | 'tags'
  | 'kv_map'
  | 'secret_link'
  | 'readonly_guard';

export interface SelectOptionDef {
  value: string;
  label: string;
  hint?: string;
}

export interface SettingsFieldDef {
  id: string;
  path: string[];
  label: string;
  description: string;
  kind: SettingsFieldKind;
  defaultVal?: unknown;
  min?: number;
  max?: number;
  step?: number;
  isInteger?: boolean;
  unit?: string;
  rangeText?: string;
  placeholder?: string;
  options?: SelectOptionDef[];
  tagValueType?: 'string' | 'number';
  mapValueType?: 'number' | 'integer' | 'string' | 'json';
  mapValueSchema?: 'decay_weight_array';
  mapKeyPlaceholder?: string;
  mapValPlaceholder?: string;
  credentialKey?: string;
  badge?: string;
  keywords?: string[];
  /** Optional sibling path kept in sync on write (e.g. scheduler.cycle_interval_hours <-> trading.schedule.analysis_cycle_hours). */
  syncPaths?: string[][];
}

export interface SettingsGroupDef {
  id: string;
  title: string;
  description: string;
  advanced?: boolean;
  fields: SettingsFieldDef[];
}

export interface SettingsSectionDef {
  id: string;
  tab: SettingsTabId;
  label: string;
  shortDesc: string;
  title: string;
  subtitle: string;
  groups: SettingsGroupDef[];
}

export interface ConfigDiffItem {
  path: string;
  label: string;
  oldVal: unknown;
  newVal: unknown;
}

export function getAtPath(obj: Record<string, unknown>, path: string[], fallback: unknown = undefined): unknown {
  let curr: unknown = obj;
  for (const key of path) {
    if (curr === undefined || curr === null || typeof curr !== 'object') return fallback;
    curr = (curr as Record<string, unknown>)[key];
  }
  return curr !== undefined ? curr : fallback;
}

export function setAtPath(obj: Record<string, unknown>, path: string[], val: unknown): Record<string, unknown> {
  const copy = JSON.parse(JSON.stringify(obj)) as Record<string, unknown>;
  let curr = copy;
  for (let i = 0; i < path.length - 1; i++) {
    const k = path[i];
    if (!curr[k] || typeof curr[k] !== 'object' || Array.isArray(curr[k])) {
      curr[k] = {};
    }
    curr = curr[k] as Record<string, unknown>;
  }
  curr[path[path.length - 1]] = val;
  return copy;
}

const isPlainRecord = (v: unknown): v is Record<string, unknown> =>
  typeof v === 'object' && v !== null && !Array.isArray(v);

export function computeConfigDiff(
  initial: Record<string, unknown>,
  current: Record<string, unknown>,
  labelMap: Record<string, string> = {},
): ConfigDiffItem[] {
  const diffs: ConfigDiffItem[] = [];
  const walk = (o1: Record<string, unknown>, o2: Record<string, unknown>, prefix = '') => {
    const keys = Array.from(new Set([...Object.keys(o1), ...Object.keys(o2)]));
    for (const k of keys) {
      const p = prefix ? `${prefix}.${k}` : k;
      const v1 = o1[k];
      const v2 = o2[k];
      if (v1 === undefined && v2 !== undefined) {
        if (isPlainRecord(v2) && Object.keys(v2).length > 0) {
          walk({}, v2, p);
        } else {
          diffs.push({ path: p, label: labelMap[p] || p, oldVal: undefined, newVal: v2 });
        }
      } else if (v1 !== undefined && v2 === undefined) {
        diffs.push({ path: p, label: labelMap[p] || p, oldVal: v1, newVal: undefined });
      } else if (isPlainRecord(v1) && isPlainRecord(v2)) {
        walk(v1, v2, p);
      } else if (JSON.stringify(v1) !== JSON.stringify(v2)) {
        diffs.push({ path: p, label: labelMap[p] || p, oldVal: v1, newVal: v2 });
      }
    }
  };
  walk(initial, current);
  return diffs;
}
