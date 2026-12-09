import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { Header } from '../layout/Header';
import { ManualOrderDrawer } from '../ui/ManualOrderDrawer';
import { useDashboardStore } from '../../store/dashboardStore';
import { api } from '../../lib/api';
import { sounds } from '../../lib/soundEffects';

describe('Header & ManualOrderDrawer comprehensive coverage', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    localStorage.clear();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('Header covers clock timezone tooltip, floating PnL & positions, PAUSED vs HALTED badges, resume/kill/pause success & errors', async () => {
    vi.useFakeTimers();
    const fetchAllMock = vi.fn().mockResolvedValue(undefined);
    const ensureSpy = vi.spyOn(api, 'ensureLocalSession').mockResolvedValue(true);
    const killSpy = vi.spyOn(api, 'emergencyKill');
    const pauseSpy = vi.spyOn(api, 'pauseTrading');
    const resumeSpy = vi.spyOn(api, 'resumeTrading');
    vi.spyOn(sounds, 'playClick').mockImplementation(() => {});
    vi.spyOn(sounds, 'playAlert').mockImplementation(() => {});

    useDashboardStore.setState({
      overview: {
        agent_status: 'paused',
        trading_paused: true,
        pause_reason: 'Manual operator pause',
        open_positions_count: 2,
      } as never,
      health: { status: 'ok', db_connected: true, mt5_connected: true, db_engine: 'sqlite' } as never,
      riskState: { trading_paused: true } as never,
      paperStats: null,
      positions: undefined as unknown as [],
      wsConnected: false,
      isAuthenticated: false,
      timeZoneDisplay: 'UTC',
      fetchAll: fetchAllMock as unknown as () => Promise<void>,
    });

    const { rerender } = render(<Header />);

    // Sound, Role, and Theme controls are no longer rendered in Header
    expect(screen.queryByRole('button', { name: /sound/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /switch to (light|dark)/i })).not.toBeInTheDocument();

    // Clock ticks without 'UTC' text suffix and carries timezone tooltip
    act(() => {
      vi.advanceTimersByTime(1000);
    });
    expect(screen.queryByText(/\bUTC\b/)).not.toBeInTheDocument();
    expect(screen.getByText('2 POS')).toBeInTheDocument();
    expect(screen.getByText('MT5')).toBeInTheDocument();

    // Switch clock to LOCAL timezone (both resolved tz and empty fallback)
    act(() => {
      useDashboardStore.setState({ timeZoneDisplay: 'LOCAL' });
      rerender(<Header />);
    });
    const origDtf = Intl.DateTimeFormat;
    const dtfSpy = vi.spyOn(Intl, 'DateTimeFormat').mockReturnValue({
      resolvedOptions: () => ({ timeZone: '' }),
    } as never);
    rerender(<Header />);
    dtfSpy.mockRestore();
    void origDtf;

    // PAUSED badge & icon-only Resume button modal cancel + error + success
    expect(screen.getByText('⏸ PAUSED')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Resume Trading' }));
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByText(/Resume Autonomous Trading/i)).not.toBeInTheDocument();

    resumeSpy.mockRejectedValueOnce(new Error('Resume blocked'));
    fireEvent.click(screen.getByRole('button', { name: 'Resume Trading' }));
    fireEvent.click(screen.getAllByRole('button', { name: 'Resume Trading' })[1]);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByRole('alert')).toHaveTextContent('RESUME TRADING FAILED: Resume blocked');

    // Dismiss alert
    fireEvent.click(screen.getByRole('button', { name: 'DISMISS' }));
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();

    // Non-Error resume failure
    resumeSpy.mockRejectedValueOnce('non-err-resume');
    fireEvent.click(screen.getByRole('button', { name: 'Resume Trading' }));
    fireEvent.click(screen.getAllByRole('button', { name: 'Resume Trading' })[1]);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByRole('alert')).toHaveTextContent('RESUME TRADING FAILED: Unable to resume trading.');

    // Resume success
    resumeSpy.mockResolvedValueOnce({ status: 'ok' } as never);
    fireEvent.click(screen.getByRole('button', { name: 'Resume Trading' }));
    fireEvent.click(screen.getAllByRole('button', { name: 'Resume Trading' })[1]);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(fetchAllMock).toHaveBeenCalled();

    // Kill modal cancel, non-Error kill failure, and kill success
    fireEvent.click(screen.getByRole('button', { name: /Emergency Halt/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));

    killSpy.mockRejectedValueOnce('raw kill err');
    fireEvent.click(screen.getByRole('button', { name: /Emergency Halt/i }));
    fireEvent.click(screen.getByRole('button', { name: /Liquidate & Halt Now/i }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByRole('alert')).toHaveTextContent(/EMERGENCY HALT FAILED: Backend unreachable/i);

    killSpy.mockResolvedValueOnce({ status: 'ok' } as never);
    fireEvent.click(screen.getByRole('button', { name: /Emergency Halt/i }));
    fireEvent.click(screen.getByRole('button', { name: /Liquidate & Halt Now/i }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(ensureSpy).toHaveBeenCalled();

    // HALTED badge + icon-only Resume button + riskState balance fallback with open positions
    act(() => {
      useDashboardStore.setState({
        overview: null,
        riskState: { trading_paused: true, reason: 'Emergency kill switch triggered', account_balance: 10000 } as never,
        positions: [
          { id: 1, status: 'open', floating_pnl: 125 },
          { id: 2, status: 'open', pnl: 25 },
          { id: 3, status: 'open' },
        ] as never,
      });
      rerender(
        <Header
          onOpenMobileNav={vi.fn()}
          onOpenManualOrder={vi.fn()}
        />,
      );
    });
    expect(screen.getByText('■ HALTED')).toBeInTheDocument();
    expect(screen.getByText('3 POS')).toBeInTheDocument();
    expect(screen.getByText('+1.50%')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Resume Trading' }));
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));

    // overview.kill_switch / agent_status === 'halted' immediately shows HALTED even if DB trading_paused lags
    act(() => {
      useDashboardStore.setState({
        overview: { kill_switch: true, trading_paused: false } as never,
        riskState: { trading_paused: false } as never,
      });
      rerender(<Header />);
    });
    expect(screen.getByText('■ HALTED')).toBeInTheDocument();
    act(() => {
      useDashboardStore.setState({
        overview: { kill_switch: false, agent_status: 'halted', trading_paused: false } as never,
        riskState: { trading_paused: false } as never,
      });
      rerender(<Header />);
    });
    expect(screen.getByText('■ HALTED')).toBeInTheDocument();

    // overview.account_balance + negative floating PnL -> Pause button visible; test cancel, Error, non-Error, success
    act(() => {
      useDashboardStore.setState({
        overview: { account_equity: 12500, account_balance: 12500, daily_pnl: -120 } as never,
        riskState: {} as never,
        positions: [{ id: 1, status: 'open', floating_pnl: -120 }] as never,
      });
      rerender(<Header />);
    });
    expect(screen.getByText('$12,500.00')).toBeInTheDocument();
    expect(screen.queryByText(/^EQ /)).not.toBeInTheDocument();
    expect(screen.getByText('1 POS')).toBeInTheDocument();
    expect(screen.getByText('-0.96%')).toBeInTheDocument();

    // Displayed equity fallback when neither overview nor riskState provides account_balance
    act(() => {
      useDashboardStore.setState({
        overview: { account_equity: 10000 } as never,
        riskState: {} as never,
        positions: [] as never,
      });
      rerender(<Header />);
    });
    expect(screen.getByText('0 POS')).toBeInTheDocument();
    expect(screen.getByText('0.00%')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Pause Trading' }));
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByText(/Pause Autonomous Trading/i)).not.toBeInTheDocument();

    pauseSpy.mockRejectedValueOnce(new Error('Pause denied'));
    fireEvent.click(screen.getByRole('button', { name: 'Pause Trading' }));
    fireEvent.click(screen.getAllByRole('button', { name: 'Pause Trading' })[1]);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByRole('alert')).toHaveTextContent('PAUSE TRADING FAILED: Pause denied');

    pauseSpy.mockRejectedValueOnce('raw-pause-err');
    fireEvent.click(screen.getByRole('button', { name: 'Pause Trading' }));
    fireEvent.click(screen.getAllByRole('button', { name: 'Pause Trading' })[1]);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByRole('alert')).toHaveTextContent('PAUSE TRADING FAILED: Unable to pause trading.');

    pauseSpy.mockResolvedValueOnce({ status: 'ok' } as never);
    fireEvent.click(screen.getByRole('button', { name: 'Pause Trading' }));
    fireEvent.click(screen.getAllByRole('button', { name: 'Pause Trading' })[1]);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(pauseSpy).toHaveBeenCalledTimes(3);

    // Neither overview nor riskState defines trading_paused, and positions is undefined -> defaults 0 / false
    act(() => {
      useDashboardStore.setState({
        overview: {} as never,
        riskState: null,
        positions: undefined as unknown as [],
      });
      rerender(<Header />);
    });
    expect(screen.queryByText('⏸ PAUSED')).not.toBeInTheDocument();
    expect(screen.getByText('UNVERIFIED')).toBeInTheDocument();
  });

  it('ManualOrderDrawer covers closed state, SELL, symbol pills, SL/TP pip calculators, submit error/success, Escape, and timer cleanup', async () => {
    vi.useFakeTimers();
    const onClose = vi.fn();
    const onOrderSuccess = vi.fn();
    const previewSpy = vi.spyOn(api, 'previewManualOrder').mockResolvedValue({
      risk_gate_allowed: true,
      preview_token: 'tok-live-1',
      expires_at: '2099-01-01T00:00:00Z',
      estimated_risk_usd: 45,
      estimated_reward_usd: 90,
      rr_ratio: 2,
    } as never);
    const submitSpy = vi.spyOn(api, 'submitManualOrder');
    vi.spyOn(sounds, 'playClick').mockImplementation(() => {});

    useDashboardStore.setState({
      marketQuotes: {
        USDJPY: { price: 150.25, changePct: 0.1 },
        XAUUSD: { price: 2650.5, changePct: 0.2 },
        BTCUSD: { price: 90000, changePct: 1.0 },
      },
    });

    const { rerender, container } = render(
      <ManualOrderDrawer
        isOpen={false}
        onClose={onClose}
        initialSymbol="EURUSD"
        onOrderSuccess={onOrderSuccess}
      />,
    );
    expect(container.firstChild).toBeNull();

    rerender(
      <ManualOrderDrawer
        isOpen={true}
        onClose={onClose}
        initialSymbol="EURUSD"
        onOrderSuccess={onOrderSuccess}
      />,
    );

    // Direct form submit before preview completes hits defense-in-depth guard
    fireEvent.submit(container.querySelector('form')!);
    expect(screen.getByText(/Order blocked: valid RiskGate preview/i)).toBeInTheDocument();

    // Try pip button with missing market quote for EURUSD and no manual price -> shows error
    fireEvent.click(screen.getByRole('button', { name: '15p' }));
    expect(screen.getByText(/Live market price for EURUSD is not yet available/i)).toBeInTheDocument();

    // Select popular symbol USDJPY (market quote exists), test BUY & SELL pip buttons
    fireEvent.click(screen.getByRole('button', { name: 'USDJPY' }));
    fireEvent.click(screen.getByRole('button', { name: '15p' }));
    fireEvent.click(screen.getByRole('button', { name: '20p' }));

    // Switch to SELL and test XAUUSD & BTCUSD + manual entry price/sl/tp/comment inputs
    fireEvent.click(screen.getByRole('button', { name: /SELL/i }));
    const textInputs = container.querySelectorAll('input[type="text"]');
    fireEvent.change(textInputs[0], { target: { value: 'XAUUSD' } });
    fireEvent.click(screen.getByRole('button', { name: '25p' }));
    fireEvent.click(screen.getAllByRole('button', { name: '40p' })[1]);

    fireEvent.change(textInputs[0], { target: { value: 'BTCUSD' } });
    fireEvent.click(screen.getByRole('button', { name: '15p' }));
    fireEvent.click(screen.getByRole('button', { name: /BUY/i }));
    fireEvent.click(screen.getByRole('button', { name: /SELL/i }));

    // Empty symbol guard in fetchPreview + volume spinbutton fallback
    fireEvent.change(textInputs[0], { target: { value: '' } });
    await act(async () => {
      vi.advanceTimersByTime(400);
    });
    fireEvent.change(textInputs[0], { target: { value: 'EURUSD' } });
    const numInputs = container.querySelectorAll('input[type="number"]');
    fireEvent.change(numInputs[0], { target: { value: '0' } }); // falls back to 0.01
    fireEvent.change(numInputs[1], { target: { value: '1.085' } }); // price
    fireEvent.change(numInputs[2], { target: { value: '1.090' } }); // sl
    fireEvent.change(numInputs[3], { target: { value: '1.075' } }); // tp
    fireEvent.change(textInputs[1], { target: { value: 'Desk test' } });

    // Non-Error preview failure
    previewSpy.mockRejectedValueOnce('preview raw error');
    await act(async () => {
      vi.advanceTimersByTime(400);
    });
    expect(screen.getByText(/Preview failed — order submission blocked/i)).toBeInTheDocument();

    // Preview with null optional fields + manual price pip button branch
    previewSpy.mockResolvedValueOnce({
      risk_gate_allowed: false,
      estimated_risk_usd: null,
      estimated_reward_usd: null,
      rr_ratio: null,
      preview_token: null,
      expires_at: null,
    } as never);
    fireEvent.click(screen.getByRole('button', { name: '15p' })); // uses manual price=1.085
    await act(async () => {
      vi.advanceTimersByTime(400);
    });

    // Restore valid preview
    fireEvent.click(screen.getByRole('button', { name: '0.1' }));
    await act(async () => {
      vi.advanceTimersByTime(400);
    });

    // Submit rejected: response with message, result.error, fallback message, Error throw, non-Error throw
    submitSpy.mockResolvedValueOnce({ status: 'rejected', message: 'Margin insufficient' } as never);
    fireEvent.submit(container.querySelector('form')!);
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByText('Margin insufficient')).toBeInTheDocument();

    submitSpy.mockResolvedValueOnce({ status: 'rejected', result: { error: 'Spread too wide' } } as never);
    fireEvent.submit(container.querySelector('form')!);
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByText('Spread too wide')).toBeInTheDocument();

    submitSpy.mockResolvedValueOnce({ status: 'rejected' } as never);
    fireEvent.submit(container.querySelector('form')!);
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByText('Order execution rejected.')).toBeInTheDocument();

    submitSpy.mockRejectedValueOnce(new Error('Network down'));
    fireEvent.submit(container.querySelector('form')!);
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByText('Network down')).toBeInTheDocument();

    submitSpy.mockRejectedValueOnce('raw submit err');
    fireEvent.submit(container.querySelector('form')!);
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByText('Failed to submit manual order.')).toBeInTheDocument();

    // Success submit triggers onOrderSuccess and 1500ms auto-close timer
    submitSpy.mockResolvedValueOnce({ status: 'ok', result: { success: true } } as never);
    fireEvent.submit(container.querySelector('form')!);
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByText(/Order executed successfully! Ticket: Placed/i)).toBeInTheDocument();
    expect(onOrderSuccess).toHaveBeenCalledTimes(1);

    // Second success clears existing closeTimerRef, Escape and backdrop close
    submitSpy.mockResolvedValueOnce({ status: 'success', ticket: 555 } as never);
    fireEvent.submit(container.querySelector('form')!);
    await act(async () => {
      await Promise.resolve();
    });
    act(() => {
      vi.advanceTimersByTime(1500);
    });
    expect(onClose).toHaveBeenCalled();

    fireEvent.keyDown(window, { key: 'Escape' });
    fireEvent.click(screen.getByText('Manual Order Ticket')); // inside click does not close
    fireEvent.click(screen.getByRole('button', { name: 'CANCEL' }));
    fireEvent.click(screen.getByRole('dialog'));
  });
});
