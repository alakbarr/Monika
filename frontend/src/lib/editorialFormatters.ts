// ==============================================================================
// File: src/lib/editorialFormatters.ts
// Description: Pure human-centered typography and text parsing helpers
// ==============================================================================

import { fmt } from './formatters';

/**
 * Clean unescaped unicode, strip bracket/quote artifacts, and replace technical underscores with spaces.
 * e.g. "EMA_200" -> "EMA 200", "BEARISH_ABSORPTION" -> "BEARISH ABSORPTION",
 * "SHORT_OPTION_B" -> "SHORT OPTION B", "CVD_session" -> "CVD session",
 * "extreme_long" -> "extreme long", "DISCOUNT_ACCUMULATION_ZONE" -> "DISCOUNT ACCUMULATION ZONE"
 */
export function cleanDisplayText(text: unknown): string {
  if (text === null || text === undefined) return '';
  let str = typeof text === 'string' ? text : String(text);

  // Fix common UTF-8 double-encoded mojibake punctuation (e.g. â€¢ -> •)
  str = str
    .replace(/â€¢/g, '•')
    .replace(/â€”/g, '—')
    .replace(/â€“/g, '–')
    .replace(/â€™/g, '’')
    .replace(/â€œ/g, '“')
    .replace(/â€\u009d/g, '”')
    .replace(/\\u2014/g, ' — ')
    .replace(/\\u2013/g, ' – ')
    .replace(/\\u00a0/g, ' ')
    .replace(/\\"/g, '"');

  // Round overly-long floating-point noise (>=6 decimals with integer >=1, e.g. VIX=18.459999084472656 -> 18.46)
  str = str.replace(/\b([1-9]\d*\.\d{6,})\b/g, (m) => Number(m).toFixed(2));

  // Strip JSON bracket/quote wrappers if raw arrays or objects leaked
  str = str
    .replace(/^\[\s*["']?/, '')
    .replace(/["']?\s*\]$/, '')
    .replace(/^\{\s*["']?/, '')
    .replace(/["']?\s*\}$/, '');

  // Replace underscores between alphanumeric words (EMA_200 -> EMA 200, BEARISH_ABSORPTION -> BEARISH ABSORPTION)
  while (str.includes('_')) {
    const next = str.replace(/([A-Za-z0-9])_([A-Za-z0-9])/g, '$1 $2');
    if (next === str) break;
    str = next;
  }

  // Also replace any leading or trailing underscores on words
  str = str.replace(/\b_([A-Za-z0-9])/g, '$1').replace(/([A-Za-z0-9])_\b/g, '$1');

  return str.trim();
}

/**
 * Humanize slugs into title-cased labels without underscores.
 * e.g. "rsi_neutral" -> "RSI Neutral", "technical_macro_conflict" -> "Technical Macro Conflict"
 */
export function humanizeSlug(slug: unknown): string {
  if (slug === null || slug === undefined) return '—';
  const raw = String(slug).trim();
  if (!raw) return '—';

  const ACRONYMS: Record<string, string> = {
    rsi: 'RSI',
    ema: 'EMA',
    sma: 'SMA',
    atr: 'ATR',
    adx: 'ADX',
    obv: 'OBV',
    macd: 'MACD',
    bbands: 'Bollinger Bands',
    stoch: 'Stochastic',
    ac120: 'AC120',
    di: 'DI',
    cvd: 'CVD',
    dxy: 'DXY',
    vix: 'VIX',
    fvg: 'FVG',
    ob: 'OB',
    bos: 'BOS',
    choch: 'CHoCH',
    sl: 'SL',
    tp: 'TP',
    rr: 'R:R',
    sr: 'SR',
    smc: 'SMC',
    ok: 'OK',
    tips: 'TIPS',
    cftc: 'CFTC',
    fomc: 'FOMC',
    eia: 'EIA',
    api: 'API',
    usd: 'USD',
    eur: 'EUR',
    gbp: 'GBP',
    jpy: 'JPY',
    aud: 'AUD',
    btc: 'BTC',
    eth: 'ETH',
  };

  return raw
    .split(/[-_\s]+/)
    .filter(Boolean)
    .map((w) => {
      const lower = w.toLowerCase();
      if (ACRONYMS[lower]) return ACRONYMS[lower];
      return w.charAt(0).toUpperCase() + w.slice(1).toLowerCase();
    })
    .join(' ');
}

export interface PhasedItem {
  phaseLabel: string;
  phaseNumber?: number;
  body: string;
}

/**
 * Splits monolithic narrative text containing Phase 1, Phase 2, etc. into modular phases.
 * If no phase markers exist, splits lengthy paragraphs into 2-3 sentence chunks.
 */
export function splitPhasedRationale(text: string): PhasedItem[] {
  if (!text || !text.trim()) return [];

  const cleaned = cleanDisplayText(text);

  // Regex to detect "Phase 1:", "PHASE 1:", "Phase 1 -", etc.
  const phaseRegex = /(?:^|\s)(?:Phase|PHASE)\s*(\d+)[\s:–—-]+/gi;
  const matches: { index: number; phaseNum: number; fullMatch: string }[] = [];

  let match: RegExpExecArray | null;
  while ((match = phaseRegex.exec(cleaned)) !== null) {
    matches.push({
      index: match.index,
      phaseNum: parseInt(match[1], 10),
      fullMatch: match[0],
    });
  }

  if (matches.length > 0) {
    const items: PhasedItem[] = [];
    for (let i = 0; i < matches.length; i++) {
      const current = matches[i];
      const startBodyIndex = current.index + current.fullMatch.length;
      const endBodyIndex = i + 1 < matches.length ? matches[i + 1].index : cleaned.length;
      const body = cleaned.substring(startBodyIndex, endBodyIndex).trim();

      const phaseTitles: Record<number, string> = {
        1: 'Macro & Regime Anchor',
        2: 'Dealing Range & Structure',
        3: 'Order Flow & Microstructure',
        4: 'Execution & Invalidation Gates',
        5: 'Confluence & Capital Allocation',
      };

      const title = phaseTitles[current.phaseNum]
        ? `Phase ${current.phaseNum}: ${phaseTitles[current.phaseNum]}`
        : `Phase ${current.phaseNum}`;

      items.push({
        phaseLabel: title,
        phaseNumber: current.phaseNum,
        body,
      });
    }
    return items;
  }

  // Fallback: If no Phase X pattern exists, break long monolithic text into smaller 2-3 sentence paragraphs
  const sentences = cleaned
    .split(/(?<=[.!?])\s+(?=[A-Z0-9])/)
    .map((s) => s.trim())
    .filter(Boolean);

  if (sentences.length <= 3) {
    return [
      {
        phaseLabel: 'Analytical Narrative',
        body: cleaned,
      },
    ];
  }

  const items: PhasedItem[] = [];
  const chunkSize = 2; // 2 sentences per paragraph to ensure human comfort
  for (let i = 0; i < sentences.length; i += chunkSize) {
    const chunk = sentences.slice(i, i + chunkSize).join(' ');
    items.push({
      phaseLabel: i === 0 ? 'Executive Thesis' : `Analytical Detail §${Math.floor(i / chunkSize) + 1}`,
      body: chunk,
    });
  }

  return items;
}

/**
 * Safely parse potential JSON objects or strings
 */
export function parseThesisPayload(content: unknown): Record<string, unknown> | null {
  if (!content) return null;
  if (typeof content === 'object' && !Array.isArray(content)) {
    return content as Record<string, unknown>;
  }
  if (typeof content === 'string') {
    const trimmed = content.trim();
    if (trimmed.startsWith('{') && trimmed.endsWith('}')) {
      try {
        const parsed = JSON.parse(trimmed);
        if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
          return parsed as Record<string, unknown>;
        }
      } catch {
        // Not JSON
      }
    }
  }
  return null;
}

/**
 * Parse an array or string list safely without bracket leakage.
 */
export function parseCleanList(val: unknown): string[] {
  if (!val) return [];
  if (Array.isArray(val)) {
    return val.map((item) => cleanDisplayText(item)).filter(Boolean);
  }
  if (typeof val === 'string') {
    const trimmed = val.trim();
    if (trimmed.startsWith('[') && trimmed.endsWith(']')) {
      try {
        const parsed = JSON.parse(trimmed);
        if (Array.isArray(parsed)) {
          return parsed.map((item) => cleanDisplayText(item)).filter(Boolean);
        }
      } catch {
        // Fall through
      }
    }
    // Clean stringified commas or bullet points
    return trimmed
      .split(/(?:,\s*|\n+|;\s*)/)
      .map((s) => cleanDisplayText(s))
      .filter(Boolean);
  }
  return [cleanDisplayText(val)];
}

/**
 * Parse numeric levels without brackets.
 */
export function parsePriceLevels(val: unknown, symbol?: string): string[] {
  if (!val) return [];
  let rawList: unknown[] = [];
  if (Array.isArray(val)) {
    rawList = val;
  } else if (typeof val === 'string') {
    const trimmed = val.trim();
    if (trimmed.startsWith('[') && trimmed.endsWith(']')) {
      try {
        const parsed = JSON.parse(trimmed);
        if (Array.isArray(parsed)) rawList = parsed;
      } catch {
        rawList = trimmed.replace(/\[|\]/g, '').split(/,\s*/);
      }
    } else {
      rawList = trimmed.replace(/\[|\]/g, '').split(/,\s*/);
    }
  }

  return rawList
    .map((item) => {
      const num = Number(item);
      if (Number.isFinite(num)) {
        return fmt.price(num, symbol);
      }
      return cleanDisplayText(item);
    })
    .filter(Boolean);
}

export interface FormattedIndicator {
  label: string;
  primary: string;
  sub?: string;
  direction?: 'rising' | 'falling' | 'flat';
}

/**
 * Format raw technical indicator metrics without [object Object] artifacts,
 * unpacking composite objects (CVD, Bollinger, MACD, Stochastic) and stripping underscores.
 */
export function formatIndicatorValue(k: string, v: unknown): FormattedIndicator {
  const cleanLabel = humanizeSlug(k);
  const entry = (v !== null && typeof v === 'object' && 'value' in v) ? (v as Record<string, unknown>).value : v;
  const rawDir = v !== null && typeof v === 'object' && 'direction' in v ? (v as Record<string, unknown>).direction : undefined;
  const direction = (rawDir === 'rising' || rawDir === 'falling' || rawDir === 'flat') ? rawDir : undefined;

  if (entry === null || entry === undefined) {
    return { label: cleanLabel, primary: '—', direction };
  }

  if (typeof entry === 'number') {
    if (!Number.isFinite(entry)) return { label: cleanLabel, primary: '—', direction };
    const decimals = Math.abs(entry) >= 100 ? 2 : Math.abs(entry) >= 1 ? 4 : 5;
    return { label: cleanLabel, primary: entry.toFixed(decimals), direction };
  }

  if (typeof entry === 'string') {
    if (entry.startsWith('{') || entry.startsWith('[')) {
      try {
        const parsed = JSON.parse(entry);
        return formatIndicatorValue(k, parsed);
      } catch {
        // Fallback to string display
      }
    }
    return { label: cleanLabel, primary: cleanDisplayText(entry), direction };
  }

  if (typeof entry === 'object') {
    const obj = entry as Record<string, unknown>;

    // Special case: Order Flow Snapshot
    if ('cvd_session_delta' in obj || 'order_book_imbalance' in obj || 'vpin' in obj) {
      const cvdDelta = typeof obj.cvd_session_delta === 'number'
        ? `${obj.cvd_session_delta >= 0 ? '+' : ''}${Math.round(obj.cvd_session_delta).toLocaleString()}`
        : '—';
      const imb = typeof obj.order_book_imbalance === 'number'
        ? `${(obj.order_book_imbalance * 100).toFixed(1)}%`
        : '—';
      const vpin = typeof obj.vpin === 'number' ? obj.vpin.toFixed(2) : null;
      return {
        label: cleanLabel,
        primary: `CVD ${cvdDelta}`,
        sub: `Imb: ${imb}${vpin ? ` · VPIN: ${vpin}` : ''}`,
        direction,
      };
    }

    // Special case: Bollinger Bands
    if ('upper' in obj || 'middle' in obj || 'lower' in obj) {
      const sample = [obj.upper, obj.middle, obj.lower].find((n): n is number => typeof n === 'number');
      const dec = sample != null && Math.abs(sample) < 10 ? 4 : 2;
      const u = typeof obj.upper === 'number' ? obj.upper.toFixed(dec) : '—';
      const m = typeof obj.middle === 'number' ? obj.middle.toFixed(dec) : '—';
      const l = typeof obj.lower === 'number' ? obj.lower.toFixed(dec) : '—';
      return {
        label: cleanLabel,
        primary: m !== '—' ? `M ${m}` : `U ${u}`,
        sub: m !== '—' ? `U: ${u} · L: ${l}` : `L: ${l}`,
        direction,
      };
    }

    // Special case: MACD
    if ('macd' in obj || 'signal' in obj || 'hist' in obj) {
      const m = typeof obj.macd === 'number' ? obj.macd.toFixed(4) : '—';
      const s = typeof obj.signal === 'number' ? obj.signal.toFixed(4) : '—';
      const h = typeof obj.hist === 'number' ? obj.hist.toFixed(4) : '—';
      return {
        label: cleanLabel,
        primary: `M ${m}`,
        sub: `Sig: ${s} · Hist: ${h}`,
        direction,
      };
    }

    // Special case: Stochastic
    if ('k' in obj || 'd' in obj) {
      const kVal = typeof obj.k === 'number' ? obj.k.toFixed(1) : '—';
      const dVal = typeof obj.d === 'number' ? obj.d.toFixed(1) : '—';
      return {
        label: cleanLabel,
        primary: `K: ${kVal}`,
        sub: `D: ${dVal}`,
        direction,
      };
    }

    // Generic key-value object
    const items = Object.entries(obj)
      .filter(([subK]) => !['timestamp', 'symbol', 'mode'].includes(subK))
      .slice(0, 3)
      .map(([subK, subV]) => {
        const subLabel =
          subK === 'plus_di' ? '+DI' : subK === 'minus_di' ? '-DI' : humanizeSlug(subK);
        const subVal = typeof subV === 'number' ? (Number.isInteger(subV) ? String(subV) : subV.toFixed(2)) : cleanDisplayText(subV);
        return `${subLabel}: ${subVal}`;
      });

    return {
      label: cleanLabel,
      primary: items[0] || 'Active',
      sub: items.slice(1).join(' · ') || undefined,
      direction,
    };
  }

  return { label: cleanLabel, primary: String(entry), direction };
}

const MONTH_INDEX: Record<string, number> = {
  jan: 0,
  feb: 1,
  mar: 2,
  apr: 3,
  may: 4,
  jun: 5,
  jul: 6,
  aug: 7,
  sep: 8,
  oct: 9,
  nov: 10,
  dec: 11,
};

/**
 * Parse FOMC meeting date strings (e.g. "9 Dec26", "17 Mar 27", "2026-12-09") into UTC timestamps
 * so FOMC schedules sort chronologically instead of alphabetically.
 */
export function parseFomcMeetingTimestamp(label?: string | null): number {
  if (!label) return Number.MAX_SAFE_INTEGER;
  const trimmed = label.trim();
  const shortMatch = trimmed.match(/^(\d{1,2})\s+([A-Za-z]{3})\s*(\d{2,4})$/);
  if (shortMatch) {
    const day = parseInt(shortMatch[1], 10);
    const month = MONTH_INDEX[shortMatch[2].toLowerCase()];
    const rawYear = parseInt(shortMatch[3], 10);
    const year = rawYear < 100 ? 2000 + rawYear : rawYear;
    if (month !== undefined) {
      return Date.UTC(year, month, day);
    }
  }
  const parsed = Date.parse(trimmed);
  return Number.isFinite(parsed) ? parsed : Number.MAX_SAFE_INTEGER;
}

const CFTC_MARKET_NAMES: Record<string, string> = {
  '088691': 'Gold (COMEX)',
  '084691': 'Silver (COMEX)',
  '067651': 'WTI Crude Oil',
  '099741': 'Euro FX',
  '096742': 'British Pound',
  '097741': 'Japanese Yen',
  '232741': 'Australian Dollar',
  '090741': 'Canadian Dollar',
  '092741': 'Swiss Franc',
  '112741': 'New Zealand Dollar',
  '13874A': 'E-mini S&P 500',
  '133741': 'Bitcoin (CME)',
  '209742': 'Nasdaq-100 E-mini',
  '098662': 'US Dollar Index',
};

/**
 * Map raw CFTC market codes (e.g. "088691") into human-readable instrument labels.
 */
export function formatCftcMarket(code: string): { name: string; code: string } {
  const cleanCode = code.trim();
  const mapped = CFTC_MARKET_NAMES[cleanCode.toUpperCase()];
  return {
    name: mapped ?? humanizeSlug(cleanCode),
    code: cleanCode,
  };
}
