import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  applyTickBatchToState,
  deriveExecutionMode,
  getInitialChartConfigs,
  persistChartConfigsLocally,
  resolveTab,
} from '../chartConfigStoreHelpers';
import { DEFAULT_CHART_WORKSPACE_CONFIG } from '../../lib/chartWorkspaceHelpers';
import type { OverviewResponse, PositionItem, RiskStateResponse } from '../../types/openapi';

describe('chartConfigStoreHelpers', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    localStorage.clear();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('loads and persists chart configs cleanly with corrupt-JSON, error, and SSR fallbacks', () => {
    expect(getInitialChartConfigs()).toEqual({
      global: DEFAULT_CHART_WORKSPACE_CONFIG,
      symbols: {},
      loadedFromServer: false,
    });

    localStorage.setItem('monika_chart_configs_v1', '{invalid-json');
    expect(getInitialChartConfigs()).toEqual({
      global: DEFAULT_CHART_WORKSPACE_CONFIG,
      symbols: {},
      loadedFromServer: false,
    });

    localStorage.setItem(
      'monika_chart_configs_v1',
      JSON.stringify({
        global: { timeframe: 'M15' },
        symbols: { XAUUSD: { timeframe: 'H1', scope: 'symbol', symbol: 'XAUUSD' } },
      }),
    );
    const loaded = getInitialChartConfigs();
    expect(loaded.global.timeframe).toBe('M15');
    expect(loaded.symbols.XAUUSD.timeframe).toBe('H1');
    expect(loaded.loadedFromServer).toBe(false);

    // Partial stored object without global or symbols
    localStorage.setItem('monika_chart_configs_v1', JSON.stringify({}));
    expect(getInitialChartConfigs().global).toEqual(DEFAULT_CHART_WORKSPACE_CONFIG);

    persistChartConfigsLocally({ global: loaded.global, symbols: loaded.symbols });
    expect(localStorage.getItem('monika_chart_configs_v1')).toContain('M15');

    const spySet = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('quota exceeded');
    });
    expect(() =>
      persistChartConfigsLocally({ global: loaded.global, symbols: loaded.symbols }),
    ).not.toThrow();
    spySet.mockRestore();

    const originalWindow = globalThis.window;
    vi.stubGlobal('window', undefined);
    try {
      expect(getInitialChartConfigs()).toEqual({
        global: DEFAULT_CHART_WORKSPACE_CONFIG,
        symbols: {},
        loadedFromServer: false,
      });
      expect(() =>
        persistChartConfigsLocally({ global: loaded.global, symbols: loaded.symbols }),
      ).not.toThrow();
    } finally {
      vi.stubGlobal('window', originalWindow);
    }
  });

  it('resolves workspace aliases, legacy aliases, empty values, and direct tab IDs', () => {
    expect(resolveTab(null)).toBe('chat');
    expect(resolveTab(undefined)).toBe('chat');
    expect(resolveTab('')).toBe('chat');
    expect(resolveTab('capital')).toBe('trading_terminal');
    expect(resolveTab('journal')).toBe('asset_analysis');
    expect(resolveTab('risk')).toBe('sys_risk_monitor');
    expect(resolveTab('lab')).toBe('strategy_backtest');
    expect(resolveTab('atelier')).toBe('settings_trade_risk');
    expect(resolveTab('positions')).toBe('trading_terminal');
    expect(resolveTab('sessions')).toBe('sessions');
  });

  it('deriveExecutionMode fails closed to PAPER unless live=true and paper=false', () => {
    expect(deriveExecutionMode(null, null)).toBe('PAPER');
    expect(deriveExecutionMode(undefined, undefined)).toBe('PAPER');
    expect(deriveExecutionMode({ is_live: true, is_paper: true } as OverviewResponse)).toBe('PAPER');
    expect(deriveExecutionMode({ is_live: false, is_paper: false } as OverviewResponse)).toBe('PAPER');
    expect(
      deriveExecutionMode(
        { is_live: true, is_paper: false } as OverviewResponse,
        {} as RiskStateResponse,
      ),
    ).toBe('LIVE');
  });

  it('applyTickBatchToState marks BUY at bid, SELL at ask, respects ticket filters, and updates quotes', () => {
    const positions: PositionItem[] = [
      {
        id: 1,
        mt5_ticket: 101,
        symbol: 'EURUSD',
        direction: 'BUY',
        volume: 0.1,
        price_open: 1.08,
        price_current: 1.081,
        current_price: 1.081,
        pnl: 10,
      } as unknown as PositionItem,
      {
        id: 2,
        mt5_ticket: 202,
        symbol: 'EURUSD',
        direction: 'SELL',
        volume: 0.1,
        price_open: 1.09,
        price_current: 1.089,
        current_price: 1.089,
        pnl: 10,
      } as unknown as PositionItem,
      {
        id: 3,
        mt5_ticket: 303,
        symbol: 'XAUUSD',
        direction: '',
        volume: 0.1,
        price_open: 2600,
        price_current: 2605,
        current_price: 2605,
        pnl: null,
      } as unknown as PositionItem,
    ];

    // Symbol-wide tick updates both BUY (to bid) and SELL (to ask)
    const batch1 = applyTickBatchToState(
      {
        EURUSD: {
          bid: 1.085,
          ask: 1.086,
          spread: 0.001,
          timestamp: '2025-01-01T00:00:00Z',
          change_pct: 0.25,
        },
        XAUUSD: {
          bid: '2610.5',
          ask: 'bad',
          time: '2025-01-01T00:00:01Z',
          changePct: 'bad-num',
        },
      },
      positions,
      { GBPUSD: { price: 1.25, changePct: 0.1 } },
      {},
    );

    expect(batch1.positions[0].price_current).toBe(1.085); // BUY uses bid
    expect(batch1.positions[1].price_current).toBe(1.086); // SELL uses ask
    expect(batch1.positions[2].price_current).toBe(2610.5);
    expect(batch1.positions[2].floating_pnl).toBeUndefined();
    expect(batch1.lastTickBySymbol.XAUUSD).toEqual({
      bid: 2610.5,
      ask: 2610.5,
      spread: 0,
      timestamp: '2025-01-01T00:00:01Z',
    });
    expect(batch1.marketQuotes.EURUSD).toEqual({ price: 1.085, changePct: 0.25 });
    expect(batch1.marketQuotes.XAUUSD).toEqual({ price: 2610.5, changePct: 0 });

    // Ticket-scoped ticks (mt5_ticket, id, floating_pnl string/number, bid/ask zero fallbacks)
    const batch2 = applyTickBatchToState(
      {
        EURUSD: {
          ticket: 101,
          bid: 0,
          ask: 1.088,
          floating_pnl: '42.5',
          pct_change: 0.5,
        },
        XAUUSD: {
          mt5_ticket: 3, // matches p.id
          bid: 0,
          ask: 0,
          floating_pnl: 99,
        },
      },
      batch1.positions,
      batch1.marketQuotes,
      batch1.lastTickBySymbol,
    );

    // BUY with bid=0 falls back to ask=1.088 and receives floating_pnl
    expect(batch2.positions[0].price_current).toBe(1.088);
    expect(batch2.positions[0].pnl).toBe(42.5);
    expect(batch2.positions[0].floating_pnl).toBe(42.5);
    // Ticket 202 was not targeted by ticket=101 tick
    expect(batch2.positions[1].price_current).toBe(1.086);
    expect(batch2.positions[1].pnl).toBe(10);
    // XAUUSD ticket matched p.id=3, bid/ask=0 kept existing price_current=2610.5, updated pnl
    expect(batch2.positions[2].price_current).toBe(2610.5);
    expect(batch2.positions[2].pnl).toBe(99);
    expect(batch2.marketQuotes.EURUSD.changePct).toBe(0.5);
    expect(batch2.marketQuotes.XAUUSD.changePct).toBe(0);

    // SELL with ask=0 falls back to bid, and non-matching change preserves existingQuote.changePct
    const batch3 = applyTickBatchToState(
      {
        EURUSD: {
          ticket: 202,
          bid: 1.087,
          ask: 0,
          floating_pnl: null,
        },
      },
      batch2.positions,
      { EURUSD: { price: 1.085, changePct: 0.77 } },
      batch2.lastTickBySymbol,
    );
    expect(batch3.positions[1].price_current).toBe(1.087);
    expect(batch3.marketQuotes.EURUSD).toEqual({ price: 1.087, changePct: 0.77 });
    // Unparseable bid fallback to 0
    const batch4 = applyTickBatchToState(
      {
        GBPUSD: {
          bid: 'not-a-number',
        },
      },
      batch3.positions,
      batch3.marketQuotes,
      batch3.lastTickBySymbol,
    );
    expect(batch4.lastTickBySymbol.GBPUSD.bid).toBe(0);
    expect(batch4.marketQuotes.GBPUSD).toEqual({ price: 0, changePct: 0 });
  });
});
