import type { MT5SignalItem } from '../../../types/openapi';
import { fmt } from '../../../lib/formatters';

export interface AggregatedSignalGroup {
  primary: MT5SignalItem;
  items: MT5SignalItem[];
  count: number;
  firstCreatedAt: string | null;
  lastCreatedAt: string | null;
}

export interface ParsedConditionSummary {
  symbol?: string;
  badgeLabel: string;
  badgeColor: string;
  badgeBg: string;
  badgeBorder: string;
  headline: string;
  subDetail?: string;
  fireAtFormatted?: string;
  rawJson: string;
}

export const isSignalExpired = (s: MT5SignalItem): boolean => {
  const st = s.status?.toLowerCase();
  if (st === 'expired') return true;
  if (s.error_message?.toLowerCase().includes('expired')) return true;
  if (st === 'pending' && s.created_at) {
    const ageMs = Date.now() - new Date(s.created_at).getTime();
    if (ageMs > 24 * 60 * 60 * 1000) return true;
  }
  return false;
};

export const formatLatency = (created?: string | null, executed?: string | null): string => {
  if (!created || !executed) return '—';
  const diff = new Date(executed).getTime() - new Date(created).getTime();
  if (diff < 0) return '—';
  if (diff < 1000) return `${diff}ms`;
  return `${(diff / 1000).toFixed(2)}s`;
};

const resolveStrategyName = (rawSlug?: string | null): string => {
  if (!rawSlug) return 'System Default';
  const slug = rawSlug.trim().toLowerCase();
  const knownMap: Record<string, string> = {
    xti_pairs_readiness: 'XTI Pairs Readiness',
    smc_fvg: 'SMC Fair Value Gap',
    tri_convergent_alpha: 'Tri-Convergent Alpha',
    session_breakout: 'Session Breakout',
    macro_trend: 'Macro Trend',
    mean_reversion: 'Mean Reversion',
    momentum: 'Momentum Factor',
  };
  if (knownMap[slug]) return knownMap[slug];

  return slug
    .split('_')
    .map((w) => {
      const up = w.toUpperCase();
      if (['SMC', 'FVG', 'XTI', 'XBR', 'ADR', 'POC', 'SL', 'TP', 'RSI', 'EMA', 'ATR', 'MACD', 'NFP'].includes(up)) {
        return up;
      }
      return w.charAt(0).toUpperCase() + w.slice(1);
    })
    .join(' ');
};

const formatDurationMinutes = (minutes: number): string => {
  if (minutes < 60) return `${minutes}m`;
  const hours = minutes / 60;
  if (hours < 24) {
    const rem = minutes % 60;
    return rem === 0 ? `${hours}h` : `${Math.floor(hours)}h ${rem}m`;
  }
  const days = (minutes / 1440).toFixed(1).replace(/\.0$/, '');
  return `${minutes.toLocaleString()}m (~${days}d)`;
};

const formatUtcSchedule = (isoString?: string | null): string | undefined => {
  if (!isoString) return undefined;
  try {
    const d = new Date(isoString);
    if (isNaN(d.getTime())) return undefined;
    const day = String(d.getUTCDate()).padStart(2, '0');
    const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
    const month = months[d.getUTCMonth()];
    const hours = String(d.getUTCHours()).padStart(2, '0');
    const mins = String(d.getUTCMinutes()).padStart(2, '0');
    return `${day} ${month}, ${hours}:${mins} UTC`;
  } catch {
    return undefined;
  }
};

export const parseTriggerCondition = (triggerType: string, condition: unknown): ParsedConditionSummary => {
  const rawJson =
    typeof condition === 'object' && condition !== null ? JSON.stringify(condition, null, 2) : String(condition || '—');

  let condObj: Record<string, unknown> = {};
  if (typeof condition === 'object' && condition !== null) {
    condObj = condition as Record<string, unknown>;
  } else if (typeof condition === 'string') {
    try {
      condObj = JSON.parse(condition) as Record<string, unknown>;
    } catch {
      condObj = { detail: condition };
    }
  }

  const type = String(triggerType || condObj.type || '').toLowerCase();
  const symbol = condObj.symbol ? String(condObj.symbol).toUpperCase() : undefined;
  const fireAtRaw = condObj.fire_at;
  const fireAtFormatted = formatUtcSchedule(
    typeof fireAtRaw === 'string' || typeof fireAtRaw === 'number' ? String(fireAtRaw) : undefined
  );

  if (type === 'force_close' || (typeof condObj.reason === 'string' && condObj.reason.includes('max_hold'))) {
    const reasonStr = String(condObj.reason || '');
    const match = reasonStr.match(/^([a-z0-9_]+)\s+max_hold_minutes=(\d+)/i);
    const strategySlug = match ? match[1] : reasonStr.split(' ')[0];
    const holdMins = match ? parseInt(match[2], 10) : undefined;
    const strategyName = resolveStrategyName(strategySlug);
    const holdFormatted = holdMins ? formatDurationMinutes(holdMins) : '';

    return {
      symbol,
      badgeLabel: 'Time Stop',
      badgeColor: 'var(--color-on-win-coral)',
      badgeBg: 'var(--color-win-coral)',
      badgeBorder: 'var(--color-rule)',
      headline: holdFormatted ? `Max Hold Limit Reached (${holdFormatted})` : 'Max Hold Limit Reached',
      subDetail: `↳ Strategy: ${strategyName}${reasonStr.includes('force_session_close=True') ? ' • Session Force Close' : ''}`,
      fireAtFormatted,
      rawJson,
    };
  }

  if (type === 'cancel_pending' || (typeof condObj.reason === 'string' && condObj.reason.includes('ttl_minutes'))) {
    const reasonStr = String(condObj.reason || '');
    const match = reasonStr.match(/^([a-z0-9_]+)\s+ttl_minutes=(\d+)/i);
    const strategySlug = match ? match[1] : reasonStr.split(' ')[0];
    const ttlMins = match ? parseInt(match[2], 10) : undefined;
    const strategyName = resolveStrategyName(strategySlug);
    const ttlFormatted = ttlMins ? formatDurationMinutes(ttlMins) : '';

    return {
      symbol,
      badgeLabel: 'TTL Expired',
      badgeColor: 'var(--color-on-win-yellow)',
      badgeBg: 'var(--color-win-yellow)',
      badgeBorder: 'var(--color-rule)',
      headline: ttlFormatted ? `Order Validity Expired (TTL: ${ttlFormatted})` : 'Order Validity Expired',
      subDetail: `↳ Strategy: ${strategyName}`,
      fireAtFormatted,
      rawJson,
    };
  }

  if (type === 'price_level' || (condObj.price !== undefined && condObj.price !== null)) {
    const priceVal = typeof condObj.price === 'number' ? condObj.price : parseFloat(String(condObj.price ?? ''));
    const priceStr = !isNaN(priceVal) ? priceVal.toFixed(5).replace(/(\.\d\d\d)0+$/, '$1') : '';
    const dir = String(condObj.direction || '').toLowerCase();
    const dirLabel = dir.includes('above') ? 'Crosses Above' : dir.includes('below') ? 'Crosses Below' : 'Reaches';
    const detail = condObj.detail ? String(condObj.detail) : '';

    return {
      symbol,
      badgeLabel: 'Price Level',
      badgeColor: 'var(--color-win-blue)',
      badgeBg: 'var(--color-info-dim)',
      badgeBorder: 'var(--color-win-blue)',
      headline: priceStr ? `Price ${dirLabel} ${priceStr}` : 'Price Level Milestone',
      subDetail: detail ? `↳ ${detail}` : undefined,
      fireAtFormatted,
      rawJson,
    };
  }

  if (type === 'indicator') {
    const detail = condObj.detail ? String(condObj.detail) : 'Wait for indicator confirmation';
    return {
      symbol,
      badgeLabel: 'Indicator',
      badgeColor: 'var(--color-ink-soft)',
      badgeBg: 'var(--color-paper-raised)',
      badgeBorder: 'var(--color-rule)',
      headline: 'Structural Indicator Signal',
      subDetail: `↳ ${detail}`,
      fireAtFormatted,
      rawJson,
    };
  }

  if (type === 'time') {
    const detail = condObj.detail ? String(condObj.detail) : 'Scheduled re-evaluation';
    return {
      symbol,
      badgeLabel: 'Time Reval',
      badgeColor: 'var(--color-on-win-yellow)',
      badgeBg: 'var(--color-win-yellow)',
      badgeBorder: 'var(--color-rule)',
      headline: 'Scheduled Thesis Re-evaluation',
      subDetail: `↳ ${detail}`,
      fireAtFormatted,
      rawJson,
    };
  }

  if (type === 'news') {
    const detail = condObj.detail ? String(condObj.detail) : 'Macro event catalyst';
    return {
      symbol,
      badgeLabel: 'Macro Catalyst',
      badgeColor: 'var(--color-on-win-green)',
      badgeBg: 'var(--color-win-green)',
      badgeBorder: 'var(--color-rule)',
      headline: 'Macro Event / News Re-evaluation',
      subDetail: `↳ ${detail}`,
      fireAtFormatted,
      rawJson,
    };
  }

  const smcHeadline = fmt.smcCondition(condition ?? condObj, triggerType);
  const fallbackDetail = condObj.detail || condObj.reason || rawJson;
  return {
    symbol,
    badgeLabel: triggerType || 'Trigger',
    badgeColor: 'var(--color-ink-soft)',
    badgeBg: 'var(--color-paper-raised)',
    badgeBorder: 'var(--color-rule)',
    headline: smcHeadline || String(fallbackDetail).slice(0, 50),
    subDetail: smcHeadline
      ? condObj.detail
        ? `↳ ${condObj.detail}`
        : undefined
      : String(fallbackDetail).length > 50
      ? `↳ ${String(fallbackDetail).slice(50, 120)}...`
      : undefined,
    fireAtFormatted,
    rawJson,
  };
};
