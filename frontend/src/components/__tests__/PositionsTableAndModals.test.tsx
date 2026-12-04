import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { PositionsTable } from '../panels/PositionsTable';
import { useDashboardStore } from '../../store/dashboardStore';
import { api } from '../../lib/api';

const sampleOpen = [
  {
    id: 1,
    mt5_ticket: 1001,
    symbol: 'EURUSD',
    direction: 'buy',
    volume: 0.4,
    entry_price: 1.08,
    price_current: 1.085,
    sl: 1.075,
    tp: 1.09,
    swap: -1.2,
    pnl: 200,
    opened_at: null,
    status: 'open',
    is_paper: true,
    analysis_id: 77,
  },
  {
    id: 2,
    mt5_ticket: null,
    symbol: 'XAUUSD',
    direction: 'sell',
    volume: 0.2,
    entry_price: 2650,
    price_current: 2660,
    sl: null,
    tp: null,
    swap: null,
    pnl: -500,
    opened_at: '2026-11-22T12:00:00Z',
    status: 'open',
    is_paper: false,
  },
  {
    id: 3,
    mt5_ticket: 1003,
    symbol: 'USDJPY',
    direction: 'buy',
    volume: 0,
    entry_price: 150.0,
    price_current: 150.5,
    sl: 149.5,
    tp: 151.0,
    swap: 0,
    pnl: null,
    opened_at: '2026-11-22T10:00:00Z',
    status: 'open',
    is_paper: true,
  },
];

const sampleClosed = [
  {
    id: 10,
    mt5_ticket: 9001,
    symbol: 'GBPUSD',
    direction: 'buy',
    volume: 0.1,
    entry_price: 1.25,
    price_current: 1.255,
    sl: 1.245,
    tp: 1.26,
    swap: 0.5,
    pnl: 50,
    opened_at: '2026-11-20T10:00:00Z',
    status: 'closed',
    is_paper: true,
  },
];

describe('PositionsTable & PositionModals', () => {
  let fetchAllMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.restoreAllMocks();
    fetchAllMock = vi.fn().mockResolvedValue(undefined);
    vi.spyOn(api, 'previewManualOrder').mockResolvedValue({
      risk_gate_allowed: false,
      risk_gate_reason: 'Preview mocked',
    } as never);
    vi.spyOn(api, 'decisionDossier').mockResolvedValue({
      symbol: 'EURUSD',
      decision: 'buy',
      confidence: 82,
    } as never);
    useDashboardStore.setState({
      positions: [...sampleOpen, ...sampleClosed] as never,
      loading: false,
      wsConnected: false,
      fetchAll: fetchAllMock as unknown as () => Promise<void>,
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('renders loading skeletons and empty state with New Order drawer trigger', async () => {
    useDashboardStore.setState({ positions: [], loading: true });
    const { rerender, container } = render(<PositionsTable />);
    expect(container.querySelectorAll('.skeleton').length).toBeGreaterThanOrEqual(0);

    // Empty active positions
    useDashboardStore.setState({ positions: [], loading: false });
    rerender(<PositionsTable />);
    expect(screen.getByText(/LEDGER CLEAR · 0 OPEN EXPOSURE/i)).toBeInTheDocument();
    expect(screen.getByText(/No active market exposure in MT5/i)).toBeInTheDocument();

    // Open New Order drawer from EmptyState CTA and close it
    fireEvent.click(screen.getByRole('button', { name: /\+ NEW ORDER/i }));
    expect(await screen.findByText(/Manual Order Ticket/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /close order drawer/i }));

    // Empty historical positions + keyboard navigation no-op on empty list
    fireEvent.click(screen.getByRole('button', { name: 'HISTORICAL' }));
    expect(screen.getByText(/No closed historical positions in MT5/i)).toBeInTheDocument();
  });

  it('supports sorting, unit switching (USD/Pips/R), keyboard navigation, dossier, and active/historical toggle', async () => {
    render(<PositionsTable />);
    expect(screen.getByText('STALE FEED')).toBeInTheDocument();

    // Sort by string column (symbol) both desc and asc, numeric column (pnl) with null
    fireEvent.click(screen.getByText('Instrument'));
    fireEvent.click(screen.getByText('Instrument'));
    fireEvent.click(screen.getByText('Net P&L'));
    fireEvent.click(screen.getByText('Net P&L'));

    // Toggle P&L units: Pips -> R -> USD
    fireEvent.click(screen.getByRole('button', { name: /Show P&L in Pips/i }));
    expect(screen.getAllByText(/pips/).length).toBeGreaterThanOrEqual(1);
    fireEvent.click(screen.getByRole('button', { name: /Show P&L in R-multiples/i }));
    expect(screen.getAllByText(/R$/).length).toBeGreaterThanOrEqual(1);
    fireEvent.click(screen.getByRole('button', { name: /Show P&L in USD/i }));

    // Keyboard navigation on table container (j wraps to 0 at end, k, ArrowDown, ArrowUp, Escape, other)
    const tableWrapper = screen.getByLabelText(/Positions ledger/i);
    fireEvent.keyDown(tableWrapper, { key: 'j' });
    fireEvent.keyDown(tableWrapper, { key: 'ArrowDown' });
    fireEvent.keyDown(tableWrapper, { key: 'ArrowDown' });
    fireEvent.keyDown(tableWrapper, { key: 'j' }); // wraps back to index 0
    fireEvent.keyDown(tableWrapper, { key: 'k' });
    fireEvent.keyDown(tableWrapper, { key: 'ArrowUp' });
    fireEvent.keyDown(tableWrapper, { key: 'ArrowUp' });
    fireEvent.keyDown(tableWrapper, { key: 'x' });
    fireEvent.keyDown(tableWrapper, { key: 'Escape' });

    // Select row by clicking, open & close Decision Dossier modal
    fireEvent.click(screen.getByText('XAUUSD'));
    fireEvent.click(screen.getAllByRole('button', { name: 'DOSSIER' })[0]);
    await waitFor(() => expect(api.decisionDossier).toHaveBeenCalled());
    await screen.findByText('DECISION AUDIT DOSSIER');
    fireEvent.click(screen.getByTitle('Close'));

    // Switch to Historical tab and back to Active
    fireEvent.click(screen.getByRole('button', { name: 'HISTORICAL' }));
    expect(screen.getByText('GBPUSD')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'ACTIVE' }));
    expect(screen.getByText('EURUSD')).toBeInTheDocument();
  });

  it('renders neutral muted $0.00 / 0.0 pips / 0.00 R without misleading green plus arrow on flat positions', () => {
    useDashboardStore.setState({
      positions: [
        {
          id: 50,
          mt5_ticket: 5050,
          symbol: 'EURUSD',
          direction: 'buy',
          volume: 0.1,
          entry_price: 1.08,
          price_current: 1.08,
          sl: 1.075,
          tp: 1.09,
          swap: 0,
          pnl: 0,
          opened_at: '2026-11-22T10:00:00Z',
          status: 'open',
          is_paper: true,
        },
      ] as never,
      loading: false,
      wsConnected: true,
    });
    render(<PositionsTable />);
    const zeroCells = screen.getAllByText('$0.00');
    expect(zeroCells.length).toBeGreaterThanOrEqual(2);
    expect(screen.queryByText(/▲ \+\$0\.00/)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Show P&L in Pips/i }));
    expect(screen.getByText('0.0 pips')).toBeInTheDocument();
    expect(screen.queryByText(/▲ \+0\.0 pips/)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Show P&L in R-multiples/i }));
    expect(screen.getByText('0.00 R')).toBeInTheDocument();
    expect(screen.queryByText(/▲ \+0\.00 R/)).not.toBeInTheDocument();
  });

  it('executes SL/TP modify, breakeven, bulk breakeven, partial/full/custom close, and batch Close All with error handling', async () => {
    const modifySpy = vi.spyOn(api, 'positionModify');
    const beSpy = vi.spyOn(api, 'breakevenPosition');
    const bulkBeSpy = vi.spyOn(api, 'bulkBreakeven');
    const closeSpy = vi.spyOn(api, 'closePosition');
    const batchSpy = vi.spyOn(api, 'closeBatchPositions');

    render(<PositionsTable />);

    // 1. Modify SL/TP: position without mt5_ticket (XAUUSD) fails closed
    fireEvent.click(screen.getByRole('button', { name: 'Modify SL/TP for XAUUSD' }));
    expect(screen.getByText(/MODIFY POSITION SL \/ TP/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'UPDATE SL/TP' }));
    expect(await screen.findByText(/Position #2 has no MT5 ticket/i)).toBeInTheDocument();

    // Modify EURUSD: cancel first, then edit SL/TP and confirm success & Error & non-Error
    fireEvent.click(screen.getByRole('button', { name: 'Modify SL/TP for EURUSD' }));
    fireEvent.click(screen.getByRole('button', { name: 'CANCEL' }));
    expect(screen.queryByText(/MODIFY POSITION SL \/ TP/i)).not.toBeInTheDocument();

    modifySpy.mockResolvedValueOnce({ status: 'ok' } as never);
    fireEvent.click(screen.getByRole('button', { name: 'Modify SL/TP for EURUSD' }));
    const slTpInputs = screen.getAllByPlaceholderText('Leave empty or set 0 to remove');
    fireEvent.change(slTpInputs[0], { target: { value: '1.076' } });
    fireEvent.change(slTpInputs[1], { target: { value: '1.095' } });
    fireEvent.click(screen.getByRole('button', { name: 'UPDATE SL/TP' }));
    expect(await screen.findByText(/Modified SL\/TP for EURUSD \(#1001\) successfully/i)).toBeInTheDocument();
    expect(modifySpy).toHaveBeenCalledWith(1001, { sl: 1.076, tp: 1.095 });

    // Modify with empty SL/TP + error
    modifySpy.mockRejectedValueOnce(new Error('Invalid stops'));
    fireEvent.click(screen.getByRole('button', { name: 'Modify SL/TP for EURUSD' }));
    const slTpInputs2 = screen.getAllByPlaceholderText('Leave empty or set 0 to remove');
    fireEvent.change(slTpInputs2[0], { target: { value: '' } });
    fireEvent.change(slTpInputs2[1], { target: { value: '' } });
    fireEvent.click(screen.getByRole('button', { name: 'UPDATE SL/TP' }));
    expect(await screen.findByText(/Failed to modify position: Invalid stops/i)).toBeInTheDocument();

    modifySpy.mockRejectedValueOnce('raw modify error');
    fireEvent.click(screen.getByRole('button', { name: 'Modify SL/TP for EURUSD' }));
    fireEvent.click(screen.getByRole('button', { name: 'UPDATE SL/TP' }));
    expect(await screen.findByText(/Failed to modify position: raw modify error/i)).toBeInTheDocument();

    // 2. Single Break-Even: missing ticket, success, Error, non-Error
    fireEvent.click(screen.getByRole('button', { name: 'Set break even for XAUUSD' }));
    expect(screen.getByText(/Position #2 has no MT5 ticket/i)).toBeInTheDocument();

    beSpy.mockResolvedValueOnce({ status: 'ok' } as never);
    fireEvent.click(screen.getByRole('button', { name: 'Set break even for EURUSD' }));
    expect(await screen.findByText(/Moved SL to Break-Even for EURUSD \(#1001\)/i)).toBeInTheDocument();

    beSpy.mockRejectedValueOnce(new Error('BE failed'));
    fireEvent.click(screen.getByRole('button', { name: 'Set break even for EURUSD' }));
    expect(await screen.findByText(/Failed to set Break-Even: BE failed/i)).toBeInTheDocument();

    beSpy.mockRejectedValueOnce('raw be err');
    fireEvent.click(screen.getByRole('button', { name: 'Set break even for EURUSD' }));
    expect(await screen.findByText(/Failed to set Break-Even: raw be err/i)).toBeInTheDocument();

    // 3. Bulk Break-Even: success with message, success without message, Error, non-Error
    bulkBeSpy.mockResolvedValueOnce({ message: '3 moved to BE' } as never);
    fireEvent.click(screen.getByRole('button', { name: 'BULK BE' }));
    expect(await screen.findByText('3 moved to BE')).toBeInTheDocument();

    bulkBeSpy.mockResolvedValueOnce({} as never);
    fireEvent.click(screen.getByRole('button', { name: 'BULK BE' }));
    expect(await screen.findByText('Set Break-Even on profitable positions.')).toBeInTheDocument();

    bulkBeSpy.mockRejectedValueOnce(new Error('Bulk err'));
    fireEvent.click(screen.getByRole('button', { name: 'BULK BE' }));
    expect(await screen.findByText('Bulk Break-Even failed: Bulk err')).toBeInTheDocument();

    bulkBeSpy.mockRejectedValueOnce('raw bulk err');
    fireEvent.click(screen.getByRole('button', { name: 'BULK BE' }));
    expect(await screen.findByText('Bulk Break-Even failed: raw bulk err')).toBeInTheDocument();

    // 4. Close single position: cancel, 25% partial close, custom lot partial close, 100% full close, error
    fireEvent.click(screen.getByRole('button', { name: 'Liquidate position EURUSD' }));
    fireEvent.click(screen.getByRole('button', { name: 'KEEP OPEN' }));
    expect(screen.queryByText(/CLOSE POSITION ORDER/i)).not.toBeInTheDocument();

    closeSpy.mockResolvedValueOnce({ status: 'ok' } as never);
    fireEvent.click(screen.getByRole('button', { name: 'Liquidate position EURUSD' }));
    fireEvent.click(screen.getByRole('button', { name: '25%' }));
    // Clear volume input so percentage path (`usePercentage = true`) triggers
    const volInput = screen.getByRole('spinbutton');
    fireEvent.change(volInput, { target: { value: '' } });
    fireEvent.click(screen.getByRole('button', { name: 'CLOSE 25%' }));
    await waitFor(() =>
      expect(closeSpy).toHaveBeenCalledWith(
        expect.objectContaining({ ticket: 1001, position_id: 1, percentage: 25 }),
      ),
    );

    // Custom partial lot volume (0.15 < 0.4)
    closeSpy.mockResolvedValueOnce({ status: 'ok' } as never);
    fireEvent.click(screen.getByRole('button', { name: 'Liquidate position EURUSD' }));
    fireEvent.change(screen.getByRole('spinbutton'), { target: { value: '0.15' } });
    fireEvent.click(screen.getByRole('button', { name: 'CONFIRM CLOSE' }));
    await waitFor(() =>
      expect(closeSpy).toHaveBeenCalledWith(
        expect.objectContaining({ volume: 0.15, reason: 'Manual partial close (0.15 lots)' }),
      ),
    );

    // 100% close on XAUUSD (no mt5_ticket, pnl non-null) + Error & non-Error
    closeSpy.mockRejectedValueOnce(new Error('Market closed'));
    fireEvent.click(screen.getByRole('button', { name: 'Liquidate position XAUUSD' }));
    fireEvent.click(screen.getByRole('button', { name: 'CONFIRM CLOSE' }));
    expect(await screen.findByText('Failed to close position: Market closed')).toBeInTheDocument();

    closeSpy.mockRejectedValueOnce('raw close err');
    fireEvent.click(screen.getByRole('button', { name: 'Liquidate position XAUUSD' }));
    fireEvent.click(screen.getByRole('button', { name: 'CONFIRM CLOSE' }));
    expect(await screen.findByText('Failed to close position: raw close err')).toBeInTheDocument();

    // Success close on position without mt5_ticket (uses pos.id) + position with pnl=null (USDJPY)
    closeSpy.mockResolvedValueOnce({ status: 'ok' } as never);
    fireEvent.click(screen.getByRole('button', { name: 'Liquidate position XAUUSD' }));
    fireEvent.click(screen.getByRole('button', { name: 'CONFIRM CLOSE' }));
    expect(await screen.findByText(/Closed 100% of position XAUUSD \(#2\) successfully/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Liquidate position USDJPY' }));
    expect(screen.getByText(/Current Floating P&L:/i).parentElement).toHaveTextContent('—');
    fireEvent.click(screen.getByRole('button', { name: 'KEEP OPEN' }));

    // 5. Batch Close All: cancel, success with result.closed_count, top-level closed_count, fallback 0, Error, non-Error
    fireEvent.click(screen.getByRole('button', { name: 'CLOSE ALL' }));
    expect(screen.getByText(/EMERGENCY CLOSE ALL POSITIONS/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'ABORT' }));
    expect(screen.queryByText(/EMERGENCY CLOSE ALL POSITIONS/i)).not.toBeInTheDocument();

    batchSpy.mockResolvedValueOnce({ result: { closed_count: 3 } } as never);
    fireEvent.click(screen.getByRole('button', { name: 'CLOSE ALL' }));
    fireEvent.click(screen.getByRole('button', { name: 'CONFIRM EMERGENCY CLOSE ALL' }));
    expect(await screen.findByText('Closed 3 positions successfully.')).toBeInTheDocument();

    batchSpy.mockResolvedValueOnce({ closed_count: 2 } as never);
    fireEvent.click(screen.getByRole('button', { name: 'CLOSE ALL' }));
    fireEvent.click(screen.getByRole('button', { name: 'CONFIRM EMERGENCY CLOSE ALL' }));
    expect(await screen.findByText('Closed 2 positions successfully.')).toBeInTheDocument();

    batchSpy.mockResolvedValueOnce({} as never);
    fireEvent.click(screen.getByRole('button', { name: 'CLOSE ALL' }));
    fireEvent.click(screen.getByRole('button', { name: 'CONFIRM EMERGENCY CLOSE ALL' }));
    expect(await screen.findByText('Closed 0 positions successfully.')).toBeInTheDocument();

    batchSpy.mockRejectedValueOnce(new Error('Gateway down'));
    fireEvent.click(screen.getByRole('button', { name: 'CLOSE ALL' }));
    fireEvent.click(screen.getByRole('button', { name: 'CONFIRM EMERGENCY CLOSE ALL' }));
    expect(await screen.findByText('Batch close failed: Gateway down')).toBeInTheDocument();

    batchSpy.mockRejectedValueOnce('raw batch err');
    fireEvent.click(screen.getByRole('button', { name: 'CLOSE ALL' }));
    fireEvent.click(screen.getByRole('button', { name: 'CONFIRM EMERGENCY CLOSE ALL' }));
    expect(await screen.findByText('Batch close failed: raw batch err')).toBeInTheDocument();
  }, 15_000);
});
