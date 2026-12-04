import { describe, expect, it } from 'vitest';
import {
  cleanDisplayText,
  formatCftcMarket,
  formatIndicatorValue,
  humanizeSlug,
  parseCleanList,
  parseFomcMeetingTimestamp,
  parsePriceLevels,
  parseThesisPayload,
  splitPhasedRationale,
} from '../editorialFormatters';

describe('editorialFormatters', () => {
  it('cleanDisplayText normalizes escaped unicode, wrappers, and underscores', () => {
    expect(cleanDisplayText(null)).toBe('');
    expect(cleanDisplayText(undefined)).toBe('');
    expect(cleanDisplayText(42)).toBe('42');
    expect(cleanDisplayText('["EMA_200\\u2014TREND\\u2013LINE\\u00a0\\"OK\\""]')).toBe(
      'EMA 200 — TREND – LINE "OK"',
    );
    expect(cleanDisplayText('{ \'SHORT_OPTION_B\' }')).toBe('SHORT OPTION B');
    expect(cleanDisplayText('_leading_and_trailing_')).toBe('leading and trailing');
    expect(cleanDisplayText('foo__bar')).toBe('foo__bar');
  });

  it('humanizeSlug expands trading acronyms and title-cases words', () => {
    expect(humanizeSlug(null)).toBe('—');
    expect(humanizeSlug(undefined)).toBe('—');
    expect(humanizeSlug('   ')).toBe('—');
    expect(humanizeSlug('rsi_neutral')).toBe('RSI Neutral');
    expect(humanizeSlug('technical_macro-conflict choch fvg usd')).toBe(
      'Technical Macro Conflict CHoCH FVG USD',
    );
  });

  it('splitPhasedRationale handles empty, phased, short, and multi-sentence narratives', () => {
    expect(splitPhasedRationale('')).toEqual([]);
    expect(splitPhasedRationale('   ')).toEqual([]);

    const phased = splitPhasedRationale(
      'Phase 1: DXY softens. Phase 2 - Sweep completed. PHASE 3: Delta positive. Phase 4: SL below low. Phase 5: High confluence. Phase 6: Extra check.',
    );
    expect(phased.map((p) => p.phaseLabel)).toEqual([
      'Phase 1: Macro & Regime Anchor',
      'Phase 2: Dealing Range & Structure',
      'Phase 3: Order Flow & Microstructure',
      'Phase 4: Execution & Invalidation Gates',
      'Phase 5: Confluence & Capital Allocation',
      'Phase 6',
    ]);
    expect(phased[0].phaseNumber).toBe(1);
    expect(phased[0].body).toBe('DXY softens.');

    expect(splitPhasedRationale('Single thesis sentence. Second sentence.')).toEqual([
      { phaseLabel: 'Analytical Narrative', body: 'Single thesis sentence. Second sentence.' },
    ]);

    const chunked = splitPhasedRationale(
      'First point is clear. Second point confirms. Third point adds depth. Fourth point concludes! Fifth check?',
    );
    expect(chunked).toEqual([
      { phaseLabel: 'Executive Thesis', body: 'First point is clear. Second point confirms.' },
      { phaseLabel: 'Analytical Detail §2', body: 'Third point adds depth. Fourth point concludes!' },
      { phaseLabel: 'Analytical Detail §3', body: 'Fifth check?' },
    ]);
  });

  it('parseThesisPayload safely parses objects and JSON strings', () => {
    expect(parseThesisPayload(null)).toBeNull();
    expect(parseThesisPayload([1, 2])).toBeNull();
    expect(parseThesisPayload(99)).toBeNull();
    expect(parseThesisPayload({ thesis: 'long' })).toEqual({ thesis: 'long' });
    expect(parseThesisPayload('  {"thesis":"short"}  ')).toEqual({ thesis: 'short' });
    expect(parseThesisPayload('[1,2]')).toBeNull();
    expect(parseThesisPayload('{invalid json}')).toBeNull();
  });

  it('parseCleanList unpacks arrays, JSON arrays, delimited strings, and scalars', () => {
    expect(parseCleanList(null)).toEqual([]);
    expect(parseCleanList(['EMA_20', '', null])).toEqual(['EMA 20']);
    expect(parseCleanList('["RSI_14", "FVG_ZONE"]')).toEqual(['RSI 14', 'FVG ZONE']);
    expect(parseCleanList('[malformed_a, malformed_b]')).toEqual(['malformed a', 'malformed b']);
    expect(parseCleanList('item_one, item_two; item_three\nitem_four')).toEqual([
      'item one',
      'item two',
      'item three',
      'item four',
    ]);
    expect(parseCleanList(123)).toEqual(['123']);
  });

  it('parsePriceLevels formats numeric levels and cleans non-numeric text', () => {
    expect(parsePriceLevels(null)).toEqual([]);
    expect(parsePriceLevels([2650.5, 'OB_ZONE'], 'XAUUSD')).toEqual(['2,650.50', 'OB ZONE']);
    expect(parsePriceLevels('[1.085, 1.0925]', 'EURUSD')).toEqual(['1.08500', '1.09250']);
    expect(parsePriceLevels('[2640, invalid_zone]', 'XAUUSD')).toEqual(['2,640.00', 'invalid zone']);
    expect(parsePriceLevels('100, 105.5', 'USDJPY')).toEqual(['100.00', '105.50']);
    expect(parsePriceLevels(123)).toEqual([]);
  });

  it('formatIndicatorValue handles numbers, JSON strings, composite objects, generic objects, and edge values', () => {
    expect(formatIndicatorValue('rsi_14', { value: null, direction: 'rising' })).toEqual({
      label: 'RSI 14',
      primary: '—',
      direction: 'rising',
    });
    expect(formatIndicatorValue('ema_200', { value: undefined, direction: 'falling' })).toEqual({
      label: 'EMA 200',
      primary: '—',
      direction: 'falling',
    });
    expect(formatIndicatorValue('atr', { value: Number.NaN, direction: 'flat' })).toEqual({
      label: 'ATR',
      primary: '—',
      direction: 'flat',
    });
    expect(formatIndicatorValue('price_level', { value: 2650.123, direction: 'unknown' })).toEqual({
      label: 'Price Level',
      primary: '2650.12',
      direction: undefined,
    });
    expect(formatIndicatorValue('adx', 24.56789)).toEqual({
      label: 'ADX',
      primary: '24.5679',
      direction: undefined,
    });
    expect(formatIndicatorValue('spread', 0.001234)).toEqual({
      label: 'Spread',
      primary: '0.00123',
      direction: undefined,
    });

    // JSON string recursion & fallback plain string
    expect(formatIndicatorValue('stochastic', '{"k": 82.34, "d": 76.12}')).toEqual({
      label: 'Stochastic',
      primary: 'K: 82.3',
      sub: 'D: 76.1',
      direction: undefined,
    });
    expect(formatIndicatorValue('raw_array_str', '[1, 2]')).toEqual({
      label: 'Raw Array Str',
      primary: '0: 1',
      sub: '1: 2',
      direction: undefined,
    });
    expect(formatIndicatorValue('broken_json', '{bad')).toEqual({
      label: 'Broken Json',
      primary: 'bad',
      direction: undefined,
    });
    expect(formatIndicatorValue('regime_state', 'BULLISH_TREND')).toEqual({
      label: 'Regime State',
      primary: 'BULLISH TREND',
      direction: undefined,
    });

    // Order flow snapshot (+ / - / missing fields)
    expect(
      formatIndicatorValue('cvd', { cvd_session_delta: 1250.4, order_book_imbalance: 0.625, vpin: 0.456 }),
    ).toEqual({
      label: 'CVD',
      primary: `CVD +${(1250).toLocaleString()}`,
      sub: 'Imb: 62.5% · VPIN: 0.46',
      direction: undefined,
    });
    expect(
      formatIndicatorValue('cvd', { cvd_session_delta: -300, order_book_imbalance: null }),
    ).toEqual({
      label: 'CVD',
      primary: 'CVD -300',
      sub: 'Imb: —',
      direction: undefined,
    });
    expect(formatIndicatorValue('vpin_only', { vpin: 0.33 })).toEqual({
      label: 'Vpin Only',
      primary: 'CVD —',
      sub: 'Imb: — · VPIN: 0.33',
      direction: undefined,
    });

    // Bollinger bands (numbers vs FX <10 4dp vs missing)
    expect(
      formatIndicatorValue('bollinger', { upper: 2660.123, middle: 2650.5, lower: 2640.899 }),
    ).toEqual({
      label: 'Bollinger',
      primary: 'M 2650.50',
      sub: 'U: 2660.12 · L: 2640.90',
      direction: undefined,
    });
    expect(
      formatIndicatorValue('bbands', { upper: 1.09943, middle: null, lower: 1.08841 }),
    ).toEqual({
      label: 'Bollinger Bands',
      primary: 'U 1.0994',
      sub: 'L: 1.0884',
      direction: undefined,
    });
    expect(formatIndicatorValue('bollinger', { upper: null, middle: null, lower: null })).toEqual({
      label: 'Bollinger',
      primary: 'U —',
      sub: 'L: —',
      direction: undefined,
    });

    // MACD (numbers vs missing)
    expect(formatIndicatorValue('macd', { macd: 0.00124, signal: 0.001, hist: -0.00024 })).toEqual({
      label: 'MACD',
      primary: 'M 0.0012',
      sub: 'Sig: 0.0010 · Hist: -0.0002',
      direction: undefined,
    });
    expect(formatIndicatorValue('macd', { macd: null, signal: null, hist: null })).toEqual({
      label: 'MACD',
      primary: 'M —',
      sub: 'Sig: — · Hist: —',
      direction: undefined,
    });

    // Stochastic missing fields
    expect(formatIndicatorValue('stochastic', { k: null, d: null })).toEqual({
      label: 'Stochastic',
      primary: 'K: —',
      sub: 'D: —',
      direction: undefined,
    });

    // Generic object (filters timestamp/symbol/mode, +DI/-DI labels, integer vs float vs string, empty fallback)
    expect(
      formatIndicatorValue('adx_14', {
        adx: 35.14,
        plus_di: 9.47,
        minus_di: 36.14,
      }),
    ).toEqual({
      label: 'ADX 14',
      primary: 'ADX: 35.14',
      sub: '+DI: 9.47 · -DI: 36.14',
      direction: undefined,
    });
    expect(
      formatIndicatorValue('session_info', {
        timestamp: '2024-01-01',
        symbol: 'EURUSD',
        mode: 'live',
        bar_count: 15,
        ratio: 1.2345,
        bias: 'LONG_ONLY',
      }),
    ).toEqual({
      label: 'Session Info',
      primary: 'Bar Count: 15',
      sub: 'Ratio: 1.23 · Bias: LONG ONLY',
      direction: undefined,
    });
    expect(formatIndicatorValue('empty_obj', {})).toEqual({
      label: 'Empty Obj',
      primary: 'Active',
      sub: undefined,
      direction: undefined,
    });

    // Boolean fallback
    expect(formatIndicatorValue('flag', true)).toEqual({
      label: 'Flag',
      primary: 'true',
      direction: undefined,
    });
  });

  it('cleans UTF-8 mojibake, rounds raw float noise, sorts FOMC dates chronologically, and maps CFTC codes', () => {
    expect(cleanDisplayText('Impact â€¢ VIX=18.459999084472656 â€” spread 0.00018')).toBe(
      'Impact • VIX=18.46 — spread 0.00018',
    );
    expect(parseFomcMeetingTimestamp('9 Dec26')).toBeLessThan(parseFomcMeetingTimestamp('27 Jan27'));
    expect(parseFomcMeetingTimestamp('17 Mar 2027')).toBeLessThan(parseFomcMeetingTimestamp('15 Sep27'));
    expect(parseFomcMeetingTimestamp('2026-12-09')).toBeLessThan(parseFomcMeetingTimestamp('2027-01-27'));
    expect(parseFomcMeetingTimestamp('9 Foo26')).toBe(Number.MAX_SAFE_INTEGER);
    expect(parseFomcMeetingTimestamp(null)).toBe(Number.MAX_SAFE_INTEGER);
    expect(parseFomcMeetingTimestamp('not-a-date')).toBe(Number.MAX_SAFE_INTEGER);

    expect(formatCftcMarket('088691')).toEqual({ name: 'Gold (COMEX)', code: '088691' });
    expect(formatCftcMarket('13874a')).toEqual({ name: 'E-mini S&P 500', code: '13874a' });
    expect(formatCftcMarket('eur_fx')).toEqual({ name: 'EUR Fx', code: 'eur_fx' });
  });
});
