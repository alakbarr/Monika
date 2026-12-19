import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { OrderTicketForm } from '../../ui/OrderTicketForm';
import { PendingOrdersTab } from '../terminal/PendingOrdersTab';
import { RiskStatusStrip } from '../terminal/RiskStatusStrip';
import { TerminalWorkspace } from '../TerminalWorkspace';
import { ClosedTradesHistoryPanel } from '../ClosedTradesHistoryPanel';
import { QuantTearsheetCard } from '../performance/QuantTearsheetCard';
import { PerformancePanel } from '../PerformancePanel';
import { api, clearStoredToken, setStoredToken } from '../../../lib/api';
import { sounds } from '../../../lib/soundEffects';
import { useDashboardStore } from '../../../store/dashboardStore';

vi.mock('../../charts/CandlestickChart', () => ({
  CandlestickChart: ({ draftOrderOverlay }: { draftOrderOverlay?: { entry?: number | null } | null }) => (
    <div data-testid="mock-candlestick">
      Candlestick:{draftOrderOverlay?.entry ?? 'none'}
    </div>
  ),
}));

vi.mock('../PositionsTable', () => ({
  PositionsTable: () => <div data-testid="mock-positions-table">PositionsTable</div>,
}));

vi.mock('../signals/OrderAuditTrailCard', () => ({
  OrderAuditTrailCard: ({ orders }: { orders: unknown[] }) => (
    <div data-testid="mock-audit-card">AuditCount:{orders.length}</div>
  ),
}));

describe('Fase 4B Terminal Workspace, Pending Orders, Closed Trade History & Quant Tearsheet', () => {
  const origCreateObjectUrl = URL.createObjectURL;
  const origRevokeObjectUrl = URL.revokeObjectURL;

  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(sounds, 'playClick').mockImplementation(() => {});
    useDashboardStore.setState({
      loading: false,
      isAuthenticated: true,
      selectedSymbol: 'EURUSD',
      positions: [],
      marketQuotes: { EURUSD: { price: 1.085, changePct: 0.1 } },
      overview: { daily_pnl_pct: -0.5, trading_paused: false, is_paper: true } as never,
      riskState: { max_positions: 5, max_daily_drawdown_pct: 3.0, total_open_risk_pct: 0.8 } as never,
      paperStats: {
        total_trades: 12,
        win_rate_pct: 66.7,
        has_positive_edge: true,
        recent_20: [],
      } as never,
      factorAnalysis: null,
      decisionDist: null,
      fetchAll: vi.fn().mockResolvedValue(undefined),
    });
  });

  afterEach(() => {
    vi.useRealTimers();
    URL.createObjectURL = origCreateObjectUrl;
    URL.revokeObjectURL = origRevokeObjectUrl;
  });

  it('OrderTicketForm covers docked pending BUY_LIMIT / SELL_STOP orders, GTD ISO UTC, and validation blocking', async () => {
    vi.useFakeTimers();
    const onSelectSymbol = vi.fn();
    const onDraftChange = vi.fn();
    const onOrderSuccess = vi.fn();

    let resolveSlowPreview!: (v: unknown) => void;
    const previewSpy = vi
      .spyOn(api, 'previewManualOrder')
      .mockImplementationOnce(
        () => new Promise((r) => { resolveSlowPreview = r; }) as never
      )
      .mockResolvedValue({
        risk_gate_allowed: true,
        preview_token: 'tok-pending-1',
        expires_at: '2099-01-01T00:00:00Z',
        entry_price: 1.08,
        estimated_risk_usd: 25,
        estimated_reward_usd: 75,
        rr_ratio: 3.0,
      } as never);
    const submitSpy = vi.spyOn(api, 'submitManualOrder').mockResolvedValue({
      status: 'ok',
      ticket: 9001,
    } as never);

    const { rerender, container, unmount } = render(
      <OrderTicketForm
        initialSymbol="EURUSD"
        isOpen={true}
        variant="docked"
        onSelectSymbol={onSelectSymbol}
        onDraftChange={onDraftChange}
        onOrderSuccess={onOrderSuccess}
      />
    );

    // Click symbol pill GBPUSD (calls onSelectSymbol) and TP 60p while direction === 'BUY' + verify Evaluating... state
    fireEvent.click(screen.getByRole('button', { name: 'GBPUSD' }));
    expect(onSelectSymbol).toHaveBeenCalledWith('GBPUSD');
    await act(async () => {
      vi.advanceTimersByTime(400);
    });
    expect(screen.getByText('Evaluating...')).toBeInTheDocument();
    await act(async () => {
      resolveSlowPreview({
        risk_gate_allowed: true,
        preview_token: 'tok-pending-0',
        expires_at: '2099-01-01T00:00:00Z',
        entry_price: 1.26,
      });
      await Promise.resolve();
    });
    fireEvent.click(screen.getByRole('button', { name: 'EURUSD' }));
    fireEvent.click(screen.getByRole('button', { name: '60p' }));

    // Switch to Limit mode -> missing trigger price clears preview & waits for trigger input
    fireEvent.change(screen.getByLabelText('Order Execution Type'), { target: { value: 'limit' } });
    await act(async () => {
      vi.advanceTimersByTime(400);
    });
    expect(screen.getByText(/Enter trigger price for preview/i)).toBeInTheDocument();

    // Enter trigger price + GTD expiration UTC -> triggers preview & submits pending buy_limit
    const numInputs = container.querySelectorAll('input[type="number"]');
    fireEvent.change(numInputs[1], { target: { value: '1.08' } });
    fireEvent.change(numInputs[2], { target: { value: '1.075' } });
    fireEvent.change(numInputs[3], { target: { value: '1.095' } });
    fireEvent.change(screen.getByLabelText('GTD Expiration UTC'), { target: { value: '2026-12-31T12:00' } });

    await act(async () => {
      vi.advanceTimersByTime(400);
    });
    expect(previewSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        order_type: 'buy_limit',
        price: 1.08,
        expiration_utc: '2026-12-31T12:00:00.000Z',
      }),
      expect.objectContaining({
        signal: expect.any(AbortSignal),
      })
    );

    const submitBtn = screen.getByRole('button', { name: /SUBMIT BUY LIMIT 0\.1 LOTS/i });
    expect(submitBtn).toBeEnabled();
    await act(async () => {
      fireEvent.click(submitBtn);
      await Promise.resolve();
    });
    expect(submitSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        order_type: 'buy_limit',
        price: 1.08,
        expiration_utc: '2026-12-31T12:00:00.000Z',
      })
    );
    expect(screen.getByText(/Pending BUY_LIMIT placed! Ticket: 9001/i)).toBeInTheDocument();
    expect(onOrderSuccess).toHaveBeenCalled();

    // Switch to SELL + Stop mode + invalid GTD timestamp + empty comment fallback
    fireEvent.click(screen.getByRole('button', { name: 'SELL' }));
    fireEvent.change(screen.getByLabelText('Order Execution Type'), { target: { value: 'stop' } });
    fireEvent.change(screen.getByLabelText('GTD Expiration UTC'), { target: { value: '' } });
    fireEvent.change(container.querySelectorAll('input[type="text"]')[1], { target: { value: '   ' } });
    await act(async () => {
      vi.advanceTimersByTime(400);
    });
    await act(async () => {
      fireEvent.submit(container.querySelector('form')!);
      await Promise.resolve();
    });
    expect(submitSpy).toHaveBeenLastCalledWith(
      expect.objectContaining({
        order_type: 'sell_stop',
        comment: 'Manual trade',
      })
    );

    // Trigger symbol text change, TP pip button, and deferred submit EXECUTING... state
    fireEvent.change(container.querySelectorAll('input[type="text"]')[0], { target: { value: 'GBPUSD' } });
    expect(onSelectSymbol).toHaveBeenCalledWith('GBPUSD');
    fireEvent.change(screen.getByLabelText('Order Execution Type'), { target: { value: 'market' } });
    fireEvent.change(numInputs[1], { target: { value: '' } });
    await act(async () => {
      vi.advanceTimersByTime(400);
    });
    expect(onDraftChange).toHaveBeenCalledWith(expect.objectContaining({ entry: 1.08 }));
    fireEvent.click(screen.getByRole('button', { name: '60p' }));

    let resolveSubmit!: (v: unknown) => void;
    submitSpy.mockReturnValueOnce(new Promise((r) => { resolveSubmit = r; }) as never);
    fireEvent.submit(container.querySelector('form')!);
    expect(screen.getByRole('button', { name: 'EXECUTING...' })).toBeDisabled();
    await act(async () => {
      resolveSubmit({ status: 'ok', ticket: 9002 });
      await Promise.resolve();
    });

    // Rerender closed emits null draft
    rerender(
      <OrderTicketForm
        initialSymbol="EURUSD"
        isOpen={false}
        variant="docked"
        onDraftChange={onDraftChange}
      />
    );
    expect(onDraftChange).toHaveBeenLastCalledWith(null);
    unmount();

    // Docked mode without authenticated session/token suppresses unauthenticated 403 preview until UNLOCK / token set
    clearStoredToken();
    useDashboardStore.setState({ isAuthenticated: false });
    const authEventSpy = vi.fn();
    window.addEventListener('monika:auth-error', authEventSpy);
    const prevCalls = previewSpy.mock.calls.length;
    render(<OrderTicketForm initialSymbol="EURUSD" isOpen={true} variant="docked" />);
    await act(async () => {
      vi.advanceTimersByTime(400);
    });
    expect(previewSpy.mock.calls.length).toBe(prevCalls);
    fireEvent.click(screen.getByRole('button', { name: 'UNLOCK ORDER DESK' }));
    expect(authEventSpy).toHaveBeenCalledTimes(1);
    window.removeEventListener('monika:auth-error', authEventSpy);
    act(() => {
      setStoredToken('op-session-tok', 'memory');
    });
    await act(async () => {
      vi.advanceTimersByTime(400);
      await Promise.resolve();
    });
    expect(previewSpy.mock.calls.length).toBeGreaterThan(prevCalls);
    clearStoredToken();
  });

  it('PendingOrdersTab and RiskStatusStrip cover list, empty state, modify with Clear GTD, cancel, and error handling', async () => {
    const onRefresh = vi.fn().mockResolvedValue(undefined);
    const { rerender } = render(<PendingOrdersTab orders={[]} loading={false} onRefresh={onRefresh} />);
    expect(screen.getByText('No active pending orders')).toBeInTheDocument();

    const modifySpy = vi
      .spyOn(api, 'modifyPendingOrder')
      .mockResolvedValueOnce({ status: 'ok', message: 'Order modified OK' })
      .mockRejectedValueOnce(new Error('Modify failed'))
      .mockRejectedValueOnce('raw modify err');
    const cancelSpy = vi
      .spyOn(api, 'cancelPendingOrder')
      .mockResolvedValueOnce({ status: 'ok', message: 'Cancelled OK' })
      .mockRejectedValueOnce(new Error('Cancel failed'))
      .mockRejectedValueOnce('raw cancel err');

    rerender(
      <PendingOrdersTab
        loading={false}
        onRefresh={onRefresh}
        orders={[
          {
            id: 'ord-1',
            client_order_id: 'c-1',
            ticket: 8801,
            symbol: 'EURUSD',
            direction: 'buy',
            order_type: 'buy_limit',
            volume: 0.25,
            trigger_price: 1.08,
            sl: 1.075,
            tp: 1.095,
            expiration_utc: '2026-12-31T10:00:00Z',
            status: 'pending',
            is_paper: true,
          },
          {
            id: 'ord-2',
            client_order_id: 'c-2',
            ticket: null,
            symbol: 'XAUUSD',
            direction: 'sell',
            order_type: 'sell_stop',
            volume: 0.1,
            trigger_price: 2640,
            sl: null,
            tp: null,
            expiration_utc: null,
            status: 'submitted',
            is_paper: false,
          },
        ]}
      />
    );

    // Open modify on first order, update trigger & clear expiration, then submit
    const modifyBtns = screen.getAllByRole('button', { name: /MODIFY/i });
    expect(modifyBtns[1]).toBeDisabled();
    fireEvent.click(modifyBtns[0]);
    fireEvent.change(screen.getByLabelText('Modify Trigger Price'), { target: { value: '1.081' } });
    fireEvent.change(screen.getByLabelText('Modify Stop Loss'), { target: { value: '1.076' } });
    fireEvent.change(screen.getByLabelText('Modify Take Profit'), { target: { value: '1.096' } });
    fireEvent.change(screen.getByLabelText('Modify Expiration UTC'), { target: { value: '2027-01-01T12:00' } });
    fireEvent.click(screen.getByLabelText(/Clear GTD Expiration/i));
    fireEvent.click(screen.getByRole('button', { name: /SAVE & RE-VALIDATE/i }));
    await waitFor(() => expect(modifySpy).toHaveBeenCalledTimes(1));
    expect(await screen.findByText('Order modified OK')).toBeInTheDocument();

    // Reopen modify -> close button & error paths
    fireEvent.click(screen.getAllByRole('button', { name: /MODIFY/i })[0]);
    fireEvent.click(screen.getByRole('button', { name: 'Close' }));
    fireEvent.click(screen.getAllByRole('button', { name: /MODIFY/i })[0]);
    fireEvent.click(screen.getByRole('button', { name: /SAVE & RE-VALIDATE/i }));
    expect(await screen.findByText('Modify failed')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /SAVE & RE-VALIDATE/i }));
    expect(await screen.findByText('Failed to modify pending order.')).toBeInTheDocument();

    // Cancel success + errors + Refresh
    const cancelBtns = screen.getAllByRole('button', { name: /CANCEL/i });
    fireEvent.click(cancelBtns[0]);
    await waitFor(() => expect(cancelSpy).toHaveBeenCalledTimes(1));
    expect(await screen.findByText('Cancelled OK')).toBeInTheDocument();

    fireEvent.click(cancelBtns[0]);
    expect(await screen.findByText('Cancel failed')).toBeInTheDocument();
    fireEvent.click(cancelBtns[0]);
    expect(await screen.findByText('Failed to cancel pending order.')).toBeInTheDocument();

    // Click enabled REFRESH before loading={true} test
    fireEvent.click(screen.getByRole('button', { name: 'Refresh pending orders' }));
    expect(onRefresh).toHaveBeenCalled();

    // Cancel with fallback message + modify with empty inputs / null fields + loading state
    modifySpy.mockResolvedValueOnce({ status: 'ok' } as never);
    cancelSpy.mockResolvedValueOnce({ status: 'ok' } as never);
    rerender(
      <PendingOrdersTab
        loading={true}
        onRefresh={onRefresh}
        orders={[
          {
            id: 'ord-3',
            client_order_id: 'c-3',
            ticket: 8803,
            symbol: 'USDJPY',
            direction: 'buy',
            order_type: 'buy_limit',
            volume: 0.1,
            trigger_price: 150.0,
            sl: null,
            tp: null,
            expiration_utc: null,
            status: 'pending',
            is_paper: true,
          },
        ]}
      />
    );
    expect(screen.getByRole('button', { name: 'Refreshing pending orders' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: /MODIFY/i }));
    fireEvent.change(screen.getByLabelText('Modify Trigger Price'), { target: { value: '' } });
    fireEvent.click(screen.getByRole('button', { name: /SAVE & RE-VALIDATE/i }));
    expect(await screen.findByText('Updated pending order #8803.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /CANCEL/i }));
    expect(await screen.findByText('Cancelled pending order #8803.')).toBeInTheDocument();

    // RiskStatusStrip: HALTED + LIVE (both is_live and is_paper:false) + high DD (>80%) AND null fallbacks
    useDashboardStore.setState({
      positions: [{ id: 1, status: 'open' } as never],
      overview: { trading_paused: true, is_live: true, daily_pnl_pct: -2.8 } as never,
      riskState: { max_positions: 3, max_daily_drawdown_pct: 3.0, total_open_risk_pct: 1.5 } as never,
    });
    const { container: stripContainer, rerender: rerenderStrip } = render(<RiskStatusStrip pendingCount={2} />);
    expect(screen.getByText('HALTED')).toBeInTheDocument();
    expect(screen.getAllByText('LIVE').length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/1 Open \+ 2 Pending/)).toBeInTheDocument();

    useDashboardStore.setState({ overview: { is_paper: false } as never });
    rerenderStrip(<RiskStatusStrip pendingCount={0} />);
    expect(screen.getAllByText('LIVE').length).toBeGreaterThanOrEqual(1);

    useDashboardStore.setState({ overview: null, riskState: null, positions: [] });
    rerenderStrip(<RiskStatusStrip pendingCount={0} />);
    expect(screen.getByText('ARMED')).toBeInTheDocument();
    expect(stripContainer.textContent).not.toContain('PAPER');
  });

  it('TerminalWorkspace switches ledger tabs, executes onOrderSuccess, and handles pending/audit failures gracefully', async () => {
    vi.spyOn(api, 'previewManualOrder').mockResolvedValue({
      risk_gate_allowed: true,
      preview_token: 'tok-term-1',
      expires_at: '2099-01-01T00:00:00Z',
    } as never);
    vi.spyOn(api, 'submitManualOrder').mockResolvedValueOnce({ status: 'ok', ticket: 777 } as never);
    vi.spyOn(api, 'pendingOrders')
      .mockResolvedValueOnce({
        items: [
          {
            id: 'p-1',
            client_order_id: 'c1',
            ticket: 12,
            symbol: 'EURUSD',
            direction: 'buy',
            order_type: 'buy_limit',
            volume: 0.1,
            trigger_price: 1.07,
            status: 'pending',
          },
        ],
      })
      .mockResolvedValueOnce({} as never)
      .mockRejectedValueOnce(new Error('pending err'));
    vi.spyOn(api, 'orders')
      .mockResolvedValueOnce([{ id: 1, action: 'place', symbol: 'EURUSD', status: 'ok' } as never])
      .mockResolvedValueOnce(null as never)
      .mockRejectedValueOnce(new Error('orders err'));

    vi.useFakeTimers();
    useDashboardStore.setState({ selectedSymbol: '' });
    const { rerender } = render(<TerminalWorkspace />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
      vi.advanceTimersByTime(400);
      await Promise.resolve();
    });
    expect(screen.getByText('Pending Orders (1)')).toBeInTheDocument();
    expect(screen.getByTestId('mock-candlestick')).toBeInTheDocument();
    expect(screen.getByTestId('mock-positions-table')).toBeInTheDocument();

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /SUBMIT BUY 0\.1 LOTS/i }));
      await Promise.resolve();
      await Promise.resolve();
    });

    fireEvent.click(screen.getByRole('button', { name: /Pending Orders \(0\)/i }));
    expect(screen.getByText('Active Pending Limit / Stop Orders')).toBeInTheDocument();

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Refresh pending orders' }));
      await Promise.resolve();
      await Promise.resolve();
    });

    fireEvent.click(screen.getByRole('button', { name: /Order Audit Log \(0\)/i }));
    expect(screen.getByTestId('mock-audit-card')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Active Positions' }));
    expect(screen.getByTestId('mock-positions-table')).toBeInTheDocument();
    rerender(<TerminalWorkspace />);
    vi.useRealTimers();
  });

  it('ClosedTradesHistoryPanel covers filters, pagination, fail-closed null PnL, CSV export, errors & Dossier modal', async () => {
    const createUrlMock = vi.fn(() => 'blob:mock-csv');
    const revokeUrlMock = vi.fn();
    URL.createObjectURL = createUrlMock;
    URL.revokeObjectURL = revokeUrlMock;
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});

    const historySpy = vi
      .spyOn(api, 'tradeHistory')
      .mockResolvedValueOnce({
        total: 30,
        items: [
          {
            id: 'pos:1',
            record_type: 'position',
            mode: 'paper',
            symbol: 'EURUSD',
            direction: 'buy',
            volume: 0.1,
            entry_price: 1.08,
            exit_price: 1.085,
            pnl_usd: 50,
            pnl_pct: 0.5,
            mae_pips: 5,
            mfe_pips: 50,
            exit_reason: 'tp',
            source_category: 'ai',
            strategy_id: 'smc_v1',
            analysis_id: 77,
            ticket: 501,
            closed_at: '2026-12-01T10:00:00Z',
          },
          {
            id: 'pos:2',
            record_type: 'paper_trade_record',
            mode: 'live',
            symbol: 'XAUUSD',
            direction: 'sell',
            volume: null,
            entry_price: null,
            exit_price: null,
            pnl_usd: null,
            pnl_pct: -0.4,
            mae_pips: null,
            mfe_pips: null,
            exit_reason: null,
            source_category: 'quant',
            strategy_id: null,
            analysis_id: null,
            ticket: null,
            closed_at: null,
          },
          {
            id: 'pos:3',
            record_type: 'position',
            mode: 'live',
            symbol: 'GBPUSD',
            direction: 'sell',
            volume: 0.2,
            entry_price: 1.26,
            exit_price: 1.27,
            pnl_usd: -40,
            pnl_pct: null,
            exit_reason: 'sl_hit',
            source_category: 'manual',
            closed_at: '2026-12-02T10:00:00Z',
          },
          {
            id: 'pos:4',
            record_type: 'position',
            mode: 'paper',
            symbol: 'USDJPY',
            direction: 'buy',
            pnl_usd: 0,
            pnl_pct: 1.5,
            exit_reason: 'data_healing',
            source_category: 'ai',
          },
          {
            id: 'pos:5',
            record_type: 'position',
            mode: 'paper',
            symbol: 'AUDUSD',
            direction: 'buy',
            pnl_usd: null,
            pnl_pct: null,
            exit_reason: 'closed',
            source_category: 'manual',
          },
        ],
      })
      .mockResolvedValueOnce({ total: 30, items: [] })
      .mockRejectedValueOnce(new Error('History DB offline'))
      .mockRejectedValueOnce('raw history err')
      .mockResolvedValue({});

    const exportSpy = vi
      .spyOn(api, 'exportTradeHistoryCsv')
      .mockResolvedValueOnce('id,symbol\npos:1,EURUSD\n')
      .mockRejectedValueOnce(new Error('Export forbidden'))
      .mockRejectedValueOnce('raw export err');

    vi.spyOn(api, 'decisionDossier').mockResolvedValue({
      symbol: 'EURUSD',
      decision: 'BUY',
      confidence: 80,
      market_regime: 'trending',
    } as never);

    render(<ClosedTradesHistoryPanel />);
    await waitFor(() => expect(screen.getByText('Closed Trade History (30)')).toBeInTheDocument());

    // Fail-closed null PnL never fakes $0.00; profit & loss values render cleanly
    expect(screen.getByText('$50.00')).toBeInTheDocument();
    expect(screen.getByText('−$40.00')).toBeInTheDocument();
    expect(screen.getByText('$0.00')).toBeInTheDocument();
    expect(screen.getByText('TP Hit')).toBeInTheDocument();
    expect(screen.getByText('SL Hit')).toBeInTheDocument();
    expect(screen.getByText('Data Healing')).toBeInTheDocument();

    // Open Dossier & close
    fireEvent.click(screen.getAllByRole('button', { name: /DOSSIER/i })[0]);
    await waitFor(() => expect(api.decisionDossier).toHaveBeenCalled());
    fireEvent.keyDown(window, { key: 'Escape' });

    // CSV export success & error branches
    fireEvent.click(screen.getByRole('button', { name: /EXPORT CSV/i }));
    await waitFor(() => expect(createUrlMock).toHaveBeenCalled());
    expect(exportSpy).toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: /EXPORT CSV/i }));
    expect(await screen.findByText('Export forbidden')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /EXPORT CSV/i }));
    expect(await screen.findByText('CSV export failed.')).toBeInTheDocument();

    // Filters & pagination (NEXT + PREV) & non-Error / empty fallbacks & reset
    fireEvent.click(screen.getByRole('button', { name: /NEXT/i }));
    await waitFor(() => expect(historySpy).toHaveBeenCalledTimes(2));
    fireEvent.click(screen.getByRole('button', { name: /PREV/i }));
    await waitFor(() => expect(screen.getByText('History DB offline')).toBeInTheDocument());

    fireEvent.change(screen.getByLabelText('Filter Mode'), { target: { value: 'paper' } });
    await waitFor(() => expect(screen.getByText('Unable to load closed trades.')).toBeInTheDocument());

    fireEvent.change(screen.getByLabelText('Filter Source'), { target: { value: 'quant' } });
    fireEvent.change(screen.getByLabelText('Filter Symbol'), { target: { value: 'eurusd' } });
    fireEvent.change(screen.getByLabelText('Filter Strategy ID'), { target: { value: 'ibs' } });
    fireEvent.change(screen.getByLabelText('Date From'), { target: { value: '2026-01-01' } });
    fireEvent.change(screen.getByLabelText('Date To'), { target: { value: '2026-12-31' } });
    fireEvent.click(screen.getByRole('button', { name: 'RESET FILTERS' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'REFRESH' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: 'REFRESH' }));
  });

  it('QuantTearsheetCard and PerformancePanel render populated tearsheet profit/loss variants cleanly', async () => {
    vi.spyOn(api, 'tearsheetLatest').mockResolvedValueOnce({
      annualized_return_pct: 24.5,
      annualized_sharpe: 1.85,
      annualized_sortino: 2.4,
      calmar_ratio: 1.9,
      current_drawdown_pct: 1.2,
      expectancy_r: 0.45,
      expectancy_usd: 45.0,
      final_equity: 12450,
      gain_to_pain_ratio: 2.1,
      generated_at: '2026-12-03T00:00:00Z',
      initial_equity: 10000,
      losing_trades: 4,
      max_drawdown_pct: 5.5,
      payoff_ratio: 1.8,
      profit_factor: 2.05,
      total_net_pnl: 2450,
      total_return_pct: 24.5,
      total_trades: 12,
      win_rate_pct: 66.7,
      winning_trades: 8,
    });

    render(<PerformancePanel />);
    await waitFor(() => expect(screen.getByText('$2,450.00')).toBeInTheDocument());
    expect(screen.getByText('8W / 4L (12)')).toBeInTheDocument();

    // Negative tearsheet variant (profit_factor < 1.25 neutral badge, negative net PnL & return)
    render(
      <QuantTearsheetCard
        tearsheet={{
          annualized_return_pct: -8.5,
          annualized_sharpe: -0.4,
          annualized_sortino: -0.5,
          calmar_ratio: -0.8,
          current_drawdown_pct: 6.1,
          expectancy_r: -0.2,
          expectancy_usd: -20,
          final_equity: 9200,
          gain_to_pain_ratio: 0.6,
          generated_at: '2026-12-03T00:00:00Z',
          initial_equity: 10000,
          losing_trades: 7,
          max_drawdown_pct: 10.2,
          payoff_ratio: 0.7,
          profit_factor: 0.85,
          total_net_pnl: -800,
          total_return_pct: -8.0,
          total_trades: 10,
          win_rate_pct: 30,
          winning_trades: 3,
        }}
      />
    );
    expect(screen.getByText('−$800.00')).toBeInTheDocument();
    expect(screen.getByText('−8.50%')).toBeInTheDocument();

    render(
      <QuantTearsheetCard
        tearsheet={{
          annualized_return_pct: 0,
          annualized_sharpe: 0,
          annualized_sortino: 0,
          calmar_ratio: 0,
          current_drawdown_pct: 0,
          expectancy_r: 0,
          expectancy_usd: 0,
          final_equity: 10000,
          gain_to_pain_ratio: 0,
          generated_at: '2026-12-03T00:00:00Z',
          initial_equity: 10000,
          losing_trades: 0,
          max_drawdown_pct: 0,
          payoff_ratio: 0,
          profit_factor: 1.0,
          total_net_pnl: 0,
          total_return_pct: 0,
          total_trades: 0,
          win_rate_pct: 0,
          winning_trades: 0,
        }}
      />
    );
    expect(screen.getByText('$0.00')).toBeInTheDocument();
  });
});
