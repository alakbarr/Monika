import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  assessmentColor,
  directionColor,
  fmt,
  formatSmcCondition,
  pipMultiplier,
  pipSize,
  profitColor,
  vixSentiment,
} from '../formatters';
import { useDashboardStore } from '../../store/dashboardStore';

describe('formatters', () => {
  beforeEach(() => {
    useDashboardStore.setState({ timeZoneDisplay: 'UTC' });
  });

  afterEach(() => {
    vi.restoreAllMocks();
    useDashboardStore.setState({ timeZoneDisplay: 'UTC' });
  });

  it('computes pipSize and pipMultiplier per instrument class', () => {
    expect(pipSize('BTCUSD')).toBe(1.0);
    expect(pipSize('US30')).toBe(1.0);
    expect(pipSize('XAUUSD')).toBe(0.1);
    expect(pipSize('USDJPY')).toBe(0.01);
    expect(pipSize('XAGUSD')).toBe(0.01);
    expect(pipSize('EURUSD')).toBe(0.0001);
    expect(pipSize(undefined)).toBe(0.0001);
    expect(pipMultiplier('EURUSD')).toBe(10000);
    expect(pipMultiplier('XAUUSD')).toBe(10);
  });

  it('formats usd, pct, price, compact, lots, num, r, and hours', () => {
    expect(fmt.usd(null)).toBe('—');
    expect(fmt.usd('')).toBe('—');
    expect(fmt.usd('abc')).toBe('—');
    expect(fmt.usd(0.001)).toBe('$0.00');
    expect(fmt.usd(-25.5)).toBe('−$25.50');
    expect(fmt.usd(1234.56)).toBe('$1,234.56');
    expect(fmt.usd('1234.56', true)).toBe('+$1,234.56');

    expect(fmt.pct(undefined)).toBe('—');
    expect(fmt.pct(0.0001)).toBe('0.00%');
    expect(fmt.pct(-0.45)).toBe('−0.45%');
    expect(fmt.pct(1.25, true)).toBe('+1.25%');
    expect(fmt.pct(1.25, false)).toBe('1.25%');

    expect(fmt.price(null)).toBe('—');
    expect(fmt.price(2650.123, 'XAUUSD')).toBe('2,650.12');
    expect(fmt.price(151.234)).toBe('151.23');
    expect(fmt.price(1.08543, 'EURUSD')).toBe('1.08543');
    expect(fmt.price(0.91234)).toBe('0.91234');

    expect(fmt.compact(null)).toBe('—');
    expect(fmt.compact(2_500_000_000)).toBe('2.5B');
    expect(fmt.compact(-3_400_000)).toBe('−3.4M');
    expect(fmt.compact(12_500)).toBe('12.5K');
    expect(fmt.compact(420)).toBe('420');

    expect(fmt.lots(null)).toBe('—');
    expect(fmt.lots(0.1)).toBe('0.10');

    expect(fmt.num(null)).toBe('—');
    expect(fmt.num(1234.5, 1)).toBe('1,234.5');

    expect(fmt.r(null)).toBe('—');
    expect(fmt.r(1.5)).toBe('+1.50R');
    expect(fmt.r(-0.75)).toBe('-0.75R');

    expect(fmt.hours(null)).toBe('—');
    expect(fmt.hours(0.5)).toBe('30m');
    expect(fmt.hours(5.25)).toBe('5.3h');
    expect(fmt.hours(48)).toBe('2.0d');
  });

  it('formats time, utc, localTooltip, datetime, ago, relativeTime, and shortDate', () => {
    const iso = '2025-05-10T14:30:45.000Z';

    expect(fmt.time(null)).toBe('—');
    expect(fmt.time('not-iso')).toBe('—');
    expect(fmt.time(iso)).toBe('14:30:45 UTC');

    expect(fmt.datetime(null)).toBe('—');
    expect(fmt.datetime('not-iso')).toBe('—');
    expect(fmt.datetime(iso)).toBe('2025-05-10 14:30 UTC');

    useDashboardStore.setState({ timeZoneDisplay: 'LOCAL' });
    expect(fmt.time(iso)).toMatch(/^\d{2}:\d{2}:\d{2} LOC$/);
    expect(fmt.datetime(iso)).toMatch(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2} LOC$/);

    // Trigger catch blocks in time / datetime / utc / localTooltip / ago / relativeTime / shortDate
    expect(fmt.time(123 as unknown as string)).toBe('—');
    expect(fmt.datetime(123 as unknown as string)).toBe('—');
    expect(fmt.ago(123 as unknown as string)).toBe('—');
    expect(fmt.relativeTime(123 as unknown as string)).toBe('—');
    expect(fmt.shortDate(123 as unknown as string)).toBe('—');

    const badDateObj = {
      valueOf() {
        throw new Error('bad date');
      },
    } as unknown as Date;
    expect(fmt.utc(badDateObj)).toBe('—');
    expect(fmt.localTooltip(badDateObj)).toBe('');

    expect(fmt.utc(null)).toBe('—');
    expect(fmt.utc('bad')).toBe('—');
    expect(fmt.utc(iso)).toBe('2025-05-10 14:30:45 UTC');
    expect(fmt.utc(new Date(iso), false)).toBe('14:30:45 UTC');

    expect(fmt.localTooltip(null)).toBe('');
    expect(fmt.localTooltip('bad')).toBe('');
    expect(fmt.localTooltip(iso)).toContain('(Local)');
    expect(fmt.localTooltip(Date.parse(iso))).toContain('(Local)');

    expect(fmt.ago(null)).toBe('—');
    expect(fmt.ago('bad')).toBe('—');
    expect(fmt.ago(iso)).toContain('ago');

    expect(fmt.relativeTime(null)).toBe('—');
    expect(fmt.relativeTime('bad')).toBe('—');
    vi.spyOn(Date, 'now').mockReturnValue(Date.parse('2025-05-10T14:31:15.000Z'));
    expect(fmt.relativeTime(iso)).toBe('30s ago');
    vi.spyOn(Date, 'now').mockReturnValue(Date.parse('2025-05-10T14:40:45.000Z'));
    expect(fmt.relativeTime(iso)).toBe('10m ago');
    vi.spyOn(Date, 'now').mockReturnValue(Date.parse('2025-05-10T17:30:45.000Z'));
    expect(fmt.relativeTime(iso)).toBe('3h ago');
    vi.spyOn(Date, 'now').mockReturnValue(Date.parse('2025-05-12T14:30:45.000Z'));
    expect(fmt.relativeTime(iso)).toBe('2d ago');

    expect(fmt.shortDate(null)).toBe('—');
    expect(fmt.shortDate('bad')).toBe('—');
    expect(fmt.shortDate(iso)).toBe('May 10');
  });

  it('formatSmcCondition & fmt.smcCondition handle slugs, JSON strings, nested conditions, zones, levels, and descriptions', () => {
    expect(fmt.smcCondition(null)).toBe('—');
    expect(formatSmcCondition(null, 'custom_sweep-entry')).toBe('Custom Sweep Entry');
    expect(formatSmcCondition('fvg_retest')).toBe('FVG Retest');
    expect(formatSmcCondition('Plain text trigger')).toBe('Plain text trigger');
    expect(formatSmcCondition('{bad json')).toBe('{bad json');

    expect(
      formatSmcCondition(
        JSON.stringify({
          trigger_type: 'fvg_retest',
          symbol: 'XAUUSD',
          timeframe: 'm15',
          zone: [2648, 2652],
        }),
      ),
    ).toBe('FVG Retest · 2,648.00–2,652.00 (M15)');

    expect(formatSmcCondition({ zone: '2648-2652' })).toBe('2648-2652');

    expect(
      formatSmcCondition({
        condition: { type: 'liquidity_sweep', tf: 'h1', price: 2650, symbol: 'XAUUSD' },
        direction: 'cross_above',
      }),
    ).toBe('Liquidity Sweep crosses above 2,650.00 (H1)');

    expect(
      formatSmcCondition({
        triggerType: 'price_level',
        threshold: 1.09,
        direction: 'break_below',
      }),
    ).toBe('Price Level crosses below 1.09000');

    expect(formatSmcCondition({ level: 1.08 })).toBe('@ 1.08000');
    expect(formatSmcCondition({ trigger_type: 'news', description: 'CPI release' })).toBe(
      'Macro Catalyst · CPI release',
    );
    expect(formatSmcCondition({ detail: 'Manual watch' })).toBe('Manual watch');
    expect(formatSmcCondition({ trigger_type: 'bos', tf: 'H4' })).toBe('BOS (H4)');
    expect(formatSmcCondition({})).toBe('—');
  });

  it('maps profitColor, directionColor, assessmentColor, and vixSentiment', () => {
    expect(profitColor(null)).toBe('');
    expect(profitColor(0)).toBe('');
    expect(profitColor(10)).toBe('text-profit');
    expect(profitColor(-5)).toBe('text-loss');

    expect(directionColor('buy')).toBe('text-profit');
    expect(directionColor('sell')).toBe('text-loss');

    expect(assessmentColor('STRONG_PREDICTOR')).toBe('var(--color-profit)');
    expect(assessmentColor('MODERATE')).toBe('var(--color-primary)');
    expect(assessmentColor('WEAK_PREDICTOR')).toBe('var(--color-warn)');
    expect(assessmentColor('NEGATIVE_PREDICTOR')).toBe('var(--color-loss)');
    expect(assessmentColor('OTHER')).toBe('var(--color-text-secondary)');

    expect(vixSentiment(null)).toEqual({ label: 'Unknown', color: 'var(--color-ink-soft)' });
    expect(vixSentiment(12)).toEqual({ label: 'Low', color: 'var(--color-profit)' });
    expect(vixSentiment(18)).toEqual({ label: 'Moderate', color: 'var(--color-primary)' });
    expect(vixSentiment(25)).toEqual({ label: 'Elevated', color: 'var(--color-warn)' });
    expect(vixSentiment(35)).toEqual({ label: 'Extreme', color: 'var(--color-loss)' });
  });
});
