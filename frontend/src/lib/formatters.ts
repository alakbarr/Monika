import { format, formatDistanceToNow, parseISO } from 'date-fns';
import { useDashboardStore } from '../store/dashboardStore';

function safeNum(val: unknown): number | null {
  if (val === null || val === undefined || val === '') return null;
  const n = typeof val === 'number' ? val : Number(val);
  return Number.isFinite(n) ? n : null;
}

const TWO_DECIMAL_INSTRUMENT_TOKENS = [
  'JPY',
  'XAU',
  'XAG',
  'BTC',
  'ETH',
  'XTI',
  'XBR',
  'US30',
  'NAS',
  'SPX',
  'DE40',
  'UK100',
  'DXY',
  'VIX',
] as const;

function isTwoDecimalInstrument(symbol?: string, absVal = 0): boolean {
  if (absVal >= 100) return true;
  if (!symbol) return false;
  const upper = symbol.toUpperCase();
  return TWO_DECIMAL_INSTRUMENT_TOKENS.some((tok) => upper.includes(tok));
}

export function pipSize(symbol?: string): number {
  const s = (symbol || '').toUpperCase();
  if (
    s.includes('BTC') ||
    s.includes('ETH') ||
    s.includes('US30') ||
    s.includes('NAS') ||
    s.includes('SPX') ||
    s.includes('US500') ||
    s.includes('DE40') ||
    s.includes('GER40') ||
    s.includes('UK100')
  ) {
    return 1.0;
  }
  if (s.includes('XAU')) return 0.1;
  if (s.includes('JPY') || s.includes('XAG')) return 0.01;
  return 0.0001;
}

export function pipMultiplier(symbol?: string): number {
  return 1 / pipSize(symbol);
}

export const fmt = {
  // Currency (canonical sign before currency symbol: +$1,234.56 / −$25.50 / $0.00)
  usd: (raw: unknown, showSign = false, decimals = 2) => {
    const val = safeNum(raw);
    if (val === null) return '—';
    const threshold = 0.5 * Math.pow(10, -decimals);
    if (Math.abs(val) < threshold) {
      return `$${(0).toFixed(decimals)}`;
    }
    const formatted = new Intl.NumberFormat('en-US', {
      style: 'currency',
      currency: 'USD',
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    }).format(Math.abs(val));
    if (val < 0) return `−${formatted}`;
    return showSign ? `+${formatted}` : formatted;
  },

  // Percentage (canonical sign: +1.25% / −0.45% / 0.00%)
  pct: (raw: unknown, showSign = false, decimals = 2) => {
    const val = safeNum(raw);
    if (val === null) return '—';
    const threshold = 0.5 * Math.pow(10, -decimals);
    if (Math.abs(val) < threshold) return `${(0).toFixed(decimals)}%`;
    if (val < 0) return `−${Math.abs(val).toFixed(decimals)}%`;
    const sign = showSign && val > 0 ? '+' : '';
    return `${sign}${val.toFixed(decimals)}%`;
  },

  // Price (instrument-aware decimals matching institutional conventions)
  price: (raw: unknown, symbol?: string) => {
    const val = safeNum(raw);
    if (val === null) return '—';
    const decimals = isTwoDecimalInstrument(symbol, Math.abs(val)) ? 2 : 5;
    return new Intl.NumberFormat('en-US', {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    }).format(val);
  },

  // Large numbers (K, M, B) supporting negative values
  compact: (raw: unknown) => {
    const val = safeNum(raw);
    if (val === null) return '—';
    const absVal = Math.abs(val);
    const sign = val < 0 ? '−' : '';
    if (absVal >= 1_000_000_000) return `${sign}${(absVal / 1_000_000_000).toFixed(1)}B`;
    if (absVal >= 1_000_000) return `${sign}${(absVal / 1_000_000).toFixed(1)}M`;
    if (absVal >= 1_000) return `${sign}${(absVal / 1_000).toFixed(1)}K`;
    return `${sign}${absVal.toFixed(0)}`;
  },

  // Lots (canonical 2-decimal volume)
  lots: (raw: unknown) => {
    const val = safeNum(raw);
    if (val === null) return '—';
    return val.toFixed(2);
  },

  // General numeric formatting with configurable decimals and grouping
  num: (raw: unknown, decimals = 2) => {
    const val = safeNum(raw);
    if (val === null) return '—';
    return new Intl.NumberFormat('en-US', {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    }).format(val);
  },

  // Smart Money Concepts (SMC) condition formatter
  smcCondition: (raw: unknown, triggerType?: string): string => {
    return formatSmcCondition(raw, triggerType);
  },

  // Date/time with dynamic UTC / LOCAL selection
  time: (iso: string | null | undefined) => {
    if (!iso) return '—';
    try {
      const d = parseISO(iso);
      if (isNaN(d.getTime())) return '—';
      const tz = useDashboardStore.getState().timeZoneDisplay;
      if (tz === 'LOCAL') {
        return `${format(d, 'HH:mm:ss')} LOC`;
      }
      return `${d.toISOString().slice(11, 19)} UTC`;
    } catch {
      return '—';
    }
  },

  // Institutional UTC Formatter (Decision D-02: YYYY-MM-DD HH:mm:ss UTC or HH:mm:ss UTC)
  utc: (iso: string | number | Date | null | undefined, includeDate = true) => {
    if (!iso) return '—';
    try {
      const d = typeof iso === 'string' ? parseISO(iso) : new Date(iso);
      if (isNaN(d.getTime())) return '—';
      const year = d.getUTCFullYear();
      const month = String(d.getUTCMonth() + 1).padStart(2, '0');
      const day = String(d.getUTCDate()).padStart(2, '0');
      const time = d.toISOString().slice(11, 19);
      return includeDate ? `${year}-${month}-${day} ${time} UTC` : `${time} UTC`;
    } catch {
      return '—';
    }
  },

  // Local Time Tooltip for title attribute (Decision D-02)
  localTooltip: (iso: string | number | Date | null | undefined) => {
    if (!iso) return '';
    try {
      const d = typeof iso === 'string' ? parseISO(iso) : new Date(iso);
      if (isNaN(d.getTime())) return '';
      return `${d.toLocaleString()} (Local)`;
    } catch {
      return '';
    }
  },

  datetime: (iso: string | null | undefined) => {
    if (!iso) return '—';
    try {
      const d = parseISO(iso);
      if (isNaN(d.getTime())) return '—';
      const tz = useDashboardStore.getState().timeZoneDisplay;
      if (tz === 'LOCAL') {
        return `${format(d, 'yyyy-MM-dd HH:mm')} LOC`;
      }
      return `${d.toISOString().slice(0, 16).replace('T', ' ')} UTC`;
    } catch {
      return '—';
    }
  },

  ago: (iso: string | null | undefined) => {
    if (!iso) return '—';
    try {
      const d = parseISO(iso);
      if (isNaN(d.getTime())) return '—';
      return formatDistanceToNow(d, { addSuffix: true });
    } catch {
      return '—';
    }
  },

  relativeTime: (iso: string | null | undefined) => {
    if (!iso) return '—';
    try {
      const d = parseISO(iso);
      if (isNaN(d.getTime())) return '—';
      const diffSec = Math.floor((Date.now() - d.getTime()) / 1000);
      if (diffSec < 60) return `${diffSec}s ago`;
      if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
      if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
      return `${Math.floor(diffSec / 86400)}d ago`;
    } catch {
      return '—';
    }
  },

  shortDate: (iso: string | null | undefined) => {
    if (!iso) return '—';
    try {
      const d = parseISO(iso);
      if (isNaN(d.getTime())) return '—';
      return format(d, 'MMM dd');
    } catch {
      return '—';
    }
  },

  r: (raw: unknown) => {
    const val = safeNum(raw);
    if (val === null) return '—';
    const sign = val >= 0 ? '+' : '';
    return `${sign}${val.toFixed(2)}R`;
  },

  hours: (raw: unknown) => {
    const h = safeNum(raw);
    if (h === null) return '—';
    if (h < 1) return `${Math.round(h * 60)}m`;
    if (h < 24) return `${h.toFixed(1)}h`;
    return `${(h / 24).toFixed(1)}d`;
  },
};

const TRIGGER_TYPE_MAP: Record<string, string> = {
  fvg_retest: 'FVG Retest',
  liquidity_sweep: 'Liquidity Sweep',
  breakout_confirmation: 'Breakout Confirm',
  breakout_confirm: 'Breakout Confirm',
  mean_reversion: 'Mean Reversion',
  order_block: 'Order Block',
  ob_retest: 'OB Retest',
  bos: 'BOS',
  choch: 'CHoCH',
  fair_value_gap: 'Fair Value Gap',
  price_level: 'Price Level',
  time_stop: 'Time Stop',
  force_close: 'Time Stop',
  cancel_pending: 'TTL Expiry',
  indicator: 'Indicator',
  news: 'Macro Catalyst',
  time: 'Time Reval',
};

/**
 * Format SMC trigger payloads into clean institutional labels.
 *
 * Converts trigger type slugs (`fvg_retest` -> `"FVG Retest"`, `liquidity_sweep` -> `"Liquidity Sweep"`)
 * and JSON string/object conditions into human summaries:
 * e.g. `"FVG Retest · 2,648.00–2,652.00 (M15)"` or `"Liquidity Sweep @ 2,650.00"`.
 */
export function formatSmcCondition(raw: unknown, triggerType?: string): string {
  const resolveSlug = (slug?: string): string => {
    if (!slug) return '';
    const norm = slug.trim().toLowerCase();
    if (TRIGGER_TYPE_MAP[norm]) return TRIGGER_TYPE_MAP[norm];
    return norm
      .split(/[-_]/)
      .filter(Boolean)
      .map((w) => w.charAt(0).toUpperCase() + w.slice(1))
      .join(' ');
  };

  let obj: Record<string, unknown> | null = null;
  let rawStr = '';

  if (raw !== null && raw !== undefined) {
    if (typeof raw === 'object' && !Array.isArray(raw)) {
      obj = raw as Record<string, unknown>;
    } else {
      rawStr = String(raw).trim();
      if (rawStr.startsWith('{') || rawStr.startsWith('[')) {
        try {
          const parsed = JSON.parse(rawStr);
          if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
            obj = parsed as Record<string, unknown>;
          }
        } catch {
          // not valid JSON, treat as raw string
        }
      }
    }
  }

  // If no parsed JSON object
  if (!obj) {
    if (rawStr) {
      const lower = rawStr.toLowerCase();
      if (TRIGGER_TYPE_MAP[lower]) {
        return TRIGGER_TYPE_MAP[lower];
      }
      return rawStr;
    }
    if (triggerType) {
      return resolveSlug(triggerType);
    }
    return '—';
  }

  // Flatten nested condition if passed as { condition: { ... } }
  if (obj.condition && typeof obj.condition === 'object' && !Array.isArray(obj.condition)) {
    obj = { ...(obj.condition as Record<string, unknown>), ...obj };
  }

  const effTrigger =
    (typeof obj.trigger_type === 'string' && obj.trigger_type) ||
    (typeof obj.type === 'string' && obj.type) ||
    (typeof obj.triggerType === 'string' && obj.triggerType) ||
    triggerType;

  const typeLabel = resolveSlug(effTrigger);
  const symbol = typeof obj.symbol === 'string' ? obj.symbol.toUpperCase() : undefined;
  const tf = obj.timeframe || obj.tf;
  const tfStr = tf ? ` (${String(tf).toUpperCase()})` : '';

  // Extract zone
  let zoneStr = '';
  if (Array.isArray(obj.zone) && obj.zone.length >= 2) {
    const z0 = fmt.price(obj.zone[0], symbol);
    const z1 = fmt.price(obj.zone[1], symbol);
    zoneStr = `${z0}–${z1}`;
  } else if (typeof obj.zone === 'string' && obj.zone.trim()) {
    zoneStr = obj.zone.trim();
  }

  // Extract single level / price / target / threshold
  const singlePriceVal = obj.level ?? obj.price ?? obj.target ?? obj.threshold;
  let priceStr = '';
  if (singlePriceVal !== undefined && singlePriceVal !== null && singlePriceVal !== '') {
    priceStr = fmt.price(singlePriceVal, symbol);
  }

  // Case 1: Zone summary
  if (zoneStr) {
    const base = typeLabel ? `${typeLabel} · ${zoneStr}` : zoneStr;
    return `${base}${tfStr}`;
  }

  // Case 2: Level / Price summary
  if (priceStr) {
    const dir = typeof obj.direction === 'string' ? obj.direction.toLowerCase() : '';
    let connector = '@';
    if (dir.includes('above')) connector = 'crosses above';
    else if (dir.includes('below')) connector = 'crosses below';

    const base = typeLabel ? `${typeLabel} ${connector} ${priceStr}` : `${connector} ${priceStr}`;
    return `${base}${tfStr}`;
  }

  // Case 3: Textual description or detail
  const desc = obj.description || obj.condition || obj.detail || obj.reason;
  if (typeof desc === 'string' && desc.trim()) {
    const base = typeLabel ? `${typeLabel} · ${desc.trim()}` : desc.trim();
    return `${base}${tfStr}`;
  }

  // Case 4: Label only
  if (typeLabel) {
    return `${typeLabel}${tfStr}`;
  }

  return '—';
}

export function profitColor(val: number | null | undefined): string {
  if (!val) return '';
  return val > 0 ? 'text-profit' : val < 0 ? 'text-loss' : 'text-secondary';
}

export function directionColor(direction: string): string {
  return direction === 'buy' ? 'text-profit' : 'text-loss';
}

export function assessmentColor(assessment: string): string {
  switch (assessment) {
    case 'STRONG_PREDICTOR': return 'var(--color-profit)';
    case 'MODERATE': return 'var(--color-primary)';
    case 'WEAK_PREDICTOR': return 'var(--color-warn)';
    case 'NEGATIVE_PREDICTOR': return 'var(--color-loss)';
    default: return 'var(--color-text-secondary)';
  }
}

export function vixSentiment(vix: number | null | undefined): { label: string; color: string } {
  const v = safeNum(vix);
  if (v === null) return { label: 'Unknown', color: 'var(--color-ink-soft)' };
  if (v < 15) return { label: 'Low', color: 'var(--color-profit)' };
  if (v < 20) return { label: 'Moderate', color: 'var(--color-primary)' };
  if (v < 30) return { label: 'Elevated', color: 'var(--color-warn)' };
  return { label: 'Extreme', color: 'var(--color-loss)' };
}
