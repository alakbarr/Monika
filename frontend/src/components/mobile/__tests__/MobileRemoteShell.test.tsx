import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../../lib/api';
import { setSavedLocale } from '../../../lib/i18nCopy';
import { createWebAdapter, resetNativeBridge, setNativeBridge } from '../../../lib/nativeBridge';
import { nodeRegistry } from '../../../lib/nodeRegistry';
import { useDashboardStore } from '../../../store/dashboardStore';
import { MobileBottomNav } from '../MobileBottomNav';
import { MobileCockpitView } from '../MobileCockpitView';
import { MobileEmergencyKillCard } from '../MobileEmergencyKillCard';
import { MobilePositionsApprovals } from '../MobilePositionsApprovals';
import { MobileRemoteShell } from '../MobileRemoteShell';
import { QrPairingWelcome } from '../QrPairingWelcome';

vi.mock('../../panels/AgentChatPanel', () => ({
  AgentChatPanel: () => <div data-testid="mock-mobile-chat">AgentChatPanel</div>,
}));

vi.mock('../../panels/RiskPanel', () => ({
  RiskPanel: () => <div data-testid="mock-mobile-risk">RiskPanel</div>,
}));

describe('Mobile-First 5-Tab Remote Shell & QrPairingWelcome', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    localStorage.clear();
    setSavedLocale('id');
    resetNativeBridge();
    nodeRegistry.resetForTests();
    useDashboardStore.setState({
      overview: {
        agent_status: 'running',
        is_paper: true,
        is_live: false,
        account_equity: 10250.5,
        daily_pnl: 250.5,
        daily_pnl_pct: 2.5,
        trading_paused: false,
      } as never,
      riskState: { trading_paused: false, account_equity: 10250.5 } as never,
      paperStats: { total_trades: 14, recent_20: [] } as never,
      health: { status: 'ok', mt5_connected: true } as never,
      positions: [
        {
          id: 1,
          mt5_ticket: 5001,
          symbol: 'EURUSD',
          direction: 'buy',
          volume: 0.1,
          entry_price: 1.08,
          floating_pnl: 35.2,
          status: 'open',
        } as never,
      ],
      activity: [
        { id: 10, timestamp: '2026-12-09T12:00:00Z', category: 'trading', description: 'Opened EURUSD BUY', actor: 'monika' },
      ],
      wsConnected: true,
      isAuthenticated: true,
      fetchAll: vi.fn().mockResolvedValue(undefined),
      fetchQuick: vi.fn().mockResolvedValue(undefined),
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
    resetNativeBridge();
    nodeRegistry.resetForTests();
    Object.defineProperty(document, 'hidden', { configurable: true, value: false });
  });

  it('renders QrPairingWelcome and switches locales cleanly', () => {
    const onOpenAddNode = vi.fn();
    render(<QrPairingWelcome onOpenAddNode={onOpenAddNode} />);
    expect(screen.getByText('Hubungkan ke Monika')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'EN' }));
    expect(screen.getByText('Connect to Monika')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /ID/i }));
    fireEvent.click(screen.getByRole('button', { name: /Scan QR Pairing/i }));
    expect(onOpenAddNode).toHaveBeenCalledTimes(1);
  });

  it('renders MobileCockpitView fail-closed UNVERIFIED and verified telemetry', () => {
    useDashboardStore.setState({
      overview: null,
      paperStats: { total_trades: 7 } as never,
      riskState: null,
      positions: [{ id: 1, symbol: 'EURUSD', direction: 'buy', volume: 0.1, status: 'closed' } as never],
      activity: [],
      wsConnected: false,
      health: { status: 'degraded', mt5_connected: false } as never,
    });
    const { rerender } = render(<MobileCockpitView />);
    expect(screen.getAllByText('UNVERIFIED').length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText('POLLING')).toBeInTheDocument();
    expect(screen.getByText('MT5 OFF')).toBeInTheDocument();
    expect(screen.getByText(/No recent telemetry events/i)).toBeInTheDocument();

    useDashboardStore.setState({
      overview: { is_live: true, is_paper: false, account_equity: 25000, daily_pnl: -120 } as never,
      paperStats: null,
      health: { status: 'ok', mt5_connected: true } as never,
      wsConnected: true,
      positions: [
        { id: 2, symbol: 'XAUUSD', direction: 'sell', volume: 0.2, entry_price: 2350, floating_pnl: -45, status: 'open' } as never,
        { id: 3, symbol: 'EURUSD', direction: 'buy', volume: 0.1, entry_price: 1.08, pnl: 15, status: 'open' } as never,
        { id: 4, symbol: 'GBPUSD', direction: 'buy', volume: 0.1, entry_price: 1.25, status: 'open' } as never,
      ],
      activity: [{ id: 1, timestamp: 't', category: 'risk', description: 'Check passed', actor: 'monika' }],
    });
    rerender(<MobileCockpitView />);
    expect(screen.getByText('$25,000.00')).toBeInTheDocument();
    expect(screen.getByText('WS LIVE')).toBeInTheDocument();
    expect(screen.getByText('MT5 OK')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Refresh cockpit' }));
  });

  it('MobilePositionsApprovals enforces Android biometric gate vs Web confirm modal, breakeven, and close', async () => {
    const trigSpy = vi
      .spyOn(api, 'triggers')
      .mockRejectedValueOnce(new Error('triggers offline'))
      .mockResolvedValueOnce({} as never)
      .mockResolvedValue({
        items: [
          {
            id: 77,
            trigger_type: 'price_level',
            status: 'pending',
            condition: { symbol: 'EURUSD', price: 1.085, direction: 'above' },
          },
          {
            id: 78,
            trigger_type: 'time_window',
            status: 'pending',
            condition: {},
          },
        ],
      });
    vi.spyOn(api, 'ensureLocalSession').mockResolvedValue(true);
    const approveSpy = vi
      .spyOn(api, 'approveTrade')
      .mockRejectedValueOnce(new Error('RiskGate denied'))
      .mockRejectedValueOnce('raw approve fail')
      .mockResolvedValue({ status: 'ok', message: 'Approved' });
    vi.spyOn(api, 'breakevenPosition')
      .mockRejectedValueOnce(new Error('No tick'))
      .mockRejectedValueOnce('raw be fail')
      .mockResolvedValueOnce({ status: 'ok', message: 'BE set' });
    vi.spyOn(api, 'closePosition')
      .mockRejectedValueOnce(new Error('Close rejected'))
      .mockRejectedValueOnce('raw close fail')
      .mockResolvedValueOnce({ status: 'ok', message: 'Closed' });

    useDashboardStore.setState({
      positions: [
        { id: 10, mt5_ticket: 555, symbol: 'EURUSD', direction: 'buy', volume: 0.1, floating_pnl: 35.2, status: 'open' } as never,
        { id: 11, symbol: 'USDJPY', direction: 'sell', volume: 0.1, pnl: -25, status: 'open' } as never,
        { id: 12, symbol: 'GBPUSD', direction: 'buy', volume: 0.1, status: 'open' } as never,
      ],
    });

    // Web platform -> failed fetch -> empty fallback -> refresh loads items
    render(<MobilePositionsApprovals />);
    await waitFor(() => expect(trigSpy).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole('button', { name: 'Refresh triggers' }));
    await waitFor(() => expect(trigSpy).toHaveBeenCalledTimes(2));
    fireEvent.click(screen.getByRole('button', { name: 'Refresh triggers' }));
    await waitFor(() => expect(screen.getAllByRole('button', { name: 'Approve' }).length).toBe(2));

    fireEvent.click(screen.getAllByRole('button', { name: 'Approve' })[0]);
    expect(screen.getByRole('dialog', { name: 'Confirm HITL Trade Approval' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    fireEvent.click(screen.getAllByRole('button', { name: 'Approve' })[0]);
    fireEvent.click(screen.getByRole('button', { name: 'Approve Trade' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('RiskGate denied');
    fireEvent.click(screen.getAllByRole('button', { name: 'Approve' })[1]);
    fireEvent.click(screen.getByRole('button', { name: 'Approve Trade' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Trade approval failed.');

    // Breakeven & Close Position (Error, non-Error, and Success)
    fireEvent.click(screen.getAllByRole('button', { name: 'Breakeven' })[0]);
    expect(await screen.findByRole('alert')).toHaveTextContent('No tick');
    fireEvent.click(screen.getAllByRole('button', { name: 'Breakeven' })[1]);
    expect(await screen.findByRole('alert')).toHaveTextContent('Breakeven failed.');
    fireEvent.click(screen.getAllByRole('button', { name: 'Breakeven' })[0]);
    expect(await screen.findByRole('status')).toHaveTextContent('Breakeven requested for #555.');

    fireEvent.click(screen.getAllByRole('button', { name: /Close/i })[0]);
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    fireEvent.click(screen.getAllByRole('button', { name: /Close/i })[0]);
    fireEvent.click(screen.getByRole('button', { name: 'Close Position' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Close rejected');
    fireEvent.click(screen.getAllByRole('button', { name: /Close/i })[1]);
    fireEvent.click(screen.getByRole('button', { name: 'Close Position' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Close position failed.');
    fireEvent.click(screen.getAllByRole('button', { name: /Close/i })[0]);
    fireEvent.click(screen.getByRole('button', { name: 'Close Position' }));
    expect(await screen.findByRole('status')).toHaveTextContent('Closed position #555.');

    // Android biometric fail-closed then pass (both with & without symbol)
    const authBio = vi.fn().mockResolvedValueOnce(false).mockResolvedValue(true);
    setNativeBridge({
      ...createWebAdapter(),
      getPlatform: () => 'tauri-android',
      authenticateBiometric: authBio,
    });
    fireEvent.click(screen.getAllByRole('button', { name: 'Approve' })[1]);
    expect(await screen.findByRole('alert')).toHaveTextContent(/Biometric verification cancelled/i);
    expect(approveSpy).toHaveBeenCalledTimes(2);

    fireEvent.click(screen.getAllByRole('button', { name: 'Approve' })[0]);
    await waitFor(() => expect(approveSpy).toHaveBeenCalledTimes(3));
    expect(await screen.findByRole('status')).toHaveTextContent('Approved trade trigger #77 (EURUSD).');

    // Approve trigger #78 (without symbol) succeeds too
    fireEvent.click(screen.getAllByRole('button', { name: 'Approve' })[1]);
    await waitFor(() => expect(approveSpy).toHaveBeenCalledTimes(4));
    expect(await screen.findByRole('status')).toHaveTextContent('Approved trade trigger #78.');

    // Empty state & empty triggers & zeroNodeIdle branch
    trigSpy.mockResolvedValueOnce({ items: [] });
    fireEvent.click(screen.getByRole('button', { name: 'Refresh triggers' }));
    await waitFor(() => expect(screen.getByText(/No pending trade approvals/i)).toBeInTheDocument());
    useDashboardStore.setState({ positions: [] });
    await waitFor(() => expect(screen.getByText(/No open broker positions/i)).toBeInTheDocument());
    nodeRegistry.setRemoteOnlyMode(true);
    fireEvent.click(screen.getByRole('button', { name: 'Refresh triggers' }));
  });

  it('MobileEmergencyKillCard ignores partial slide <92%, executes Slide-to-Kill >=92%, and toggles Pause/Resume', async () => {
    let resolveKill!: (v: unknown) => void;
    vi.spyOn(api, 'ensureLocalSession').mockResolvedValue(true);
    const killSpy = vi
      .spyOn(api, 'emergencyKill')
      .mockImplementationOnce(() => new Promise((res) => { resolveKill = res; }) as never)
      .mockRejectedValueOnce(new Error('Kill socket fail'))
      .mockRejectedValueOnce('raw kill fail')
      .mockResolvedValueOnce({ status: 'ok', message: 'Halted' });
    const pauseSpy = vi
      .spyOn(api, 'pauseTrading')
      .mockRejectedValueOnce(new Error('Pause fail'))
      .mockRejectedValueOnce('raw pause fail')
      .mockResolvedValueOnce({ status: 'ok', message: 'Paused' });
    const resumeSpy = vi
      .spyOn(api, 'resumeTrading')
      .mockRejectedValueOnce(new Error('Resume fail'))
      .mockRejectedValueOnce('raw resume fail')
      .mockResolvedValueOnce({ status: 'ok', message: 'Resumed' });

    const { rerender } = render(<MobileEmergencyKillCard />);
    const slider = screen.getByLabelText('Slide to Emergency Kill') as HTMLInputElement;

    // Partial slide < 92% snaps back to 0 without calling emergencyKill
    fireEvent.change(slider, { target: { value: '50' } });
    fireEvent.pointerUp(slider);
    expect(slider.value).toBe('0');
    expect(killSpy).not.toHaveBeenCalled();

    // Full slide >= 92% prevents re-entry while in-flight, handles release >=92 cleanly, then completes
    fireEvent.change(slider, { target: { value: '95' } });
    fireEvent.change(slider, { target: { value: '98' } });
    fireEvent.pointerUp(slider);
    await waitFor(() => expect(killSpy).toHaveBeenCalledTimes(1));
    resolveKill({ status: 'ok', message: 'Done' });
    expect(await screen.findByRole('status')).toHaveTextContent(/EMERGENCY HALT AKTIF/i);

    fireEvent.change(slider, { target: { value: '96' } });
    expect(await screen.findByRole('alert')).toHaveTextContent('Kill socket fail');

    fireEvent.change(slider, { target: { value: '96' } });
    expect(await screen.findByRole('alert')).toHaveTextContent('Emergency kill failed.');

    fireEvent.change(slider, { target: { value: '100' } });
    expect(await screen.findByRole('status')).toHaveTextContent(/EMERGENCY HALT AKTIF/i);

    // Pause -> error, string error, success; plus PAUSED pill branch
    fireEvent.click(screen.getByRole('button', { name: /Pause Trading/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Pause fail');
    fireEvent.click(screen.getByRole('button', { name: /Pause Trading/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Unable to pause trading.');
    fireEvent.click(screen.getByRole('button', { name: /Pause Trading/i }));
    expect(await screen.findByRole('status')).toHaveTextContent('Trading paused.');

    useDashboardStore.setState({ overview: { kill_switch: false, trading_paused: true } as never });
    rerender(<MobileEmergencyKillCard />);
    expect(screen.getByText('PAUSED')).toBeInTheDocument();

    // Paused / Halted state renders Resume
    useDashboardStore.setState({ overview: { kill_switch: true, trading_paused: true } as never });
    rerender(<MobileEmergencyKillCard />);
    expect(screen.getByText('HALTED')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Resume Trading/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Resume fail');
    fireEvent.click(screen.getByRole('button', { name: /Resume Trading/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Unable to resume trading.');
    fireEvent.click(screen.getByRole('button', { name: /Resume Trading/i }));
    expect(await screen.findByRole('status')).toHaveTextContent('Trading resumed.');
    expect(pauseSpy).toHaveBeenCalledTimes(3);
    expect(resumeSpy).toHaveBeenCalledTimes(3);
  });

  it('MobileRemoteShell switches 5 tabs, hides Web PTY, and enforces onResume >5m biometric re-lock (G40)', async () => {
    vi.spyOn(api, 'triggers').mockResolvedValue({ items: [] });

    const onOpenAddNode = vi.fn();
    const onOpenSyncVps = vi.fn();
    const onOpenSetup = vi.fn();

    let nativeLockHandler: ((payload: { locked?: boolean }) => void) | null = null;
    const ensureNotifMock = vi.fn().mockResolvedValue(true);
    setNativeBridge({
      ...createWebAdapter(),
      getPlatform: () => 'tauri-android',
      ensureNotificationPermission: ensureNotifMock,
      subscribeTauriEvent: vi.fn(async (_ev, cb) => {
        nativeLockHandler = cb as (payload: { locked?: boolean }) => void;
        return () => {};
      }),
    });

    useDashboardStore.setState({ paperStats: { total_trades: 9 } as never });
    const { rerender } = render(
      <MobileRemoteShell
        onOpenAddNode={onOpenAddNode}
        onOpenSyncVps={onOpenSyncVps}
        onOpenSetup={onOpenSetup}
      />,
    );
    expect(ensureNotifMock).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(nativeLockHandler).not.toBeNull());
    act(() => {
      nativeLockHandler?.({ locked: false });
      nativeLockHandler?.({ locked: true });
    });
    expect(screen.getByRole('region', { name: 'Session Locked' })).toBeInTheDocument();
    await act(async () => {
      setNativeBridge(createWebAdapter());
    });
    fireEvent.click(screen.getByRole('button', { name: /Buka Kunci Biometrik/i }));
    expect(screen.queryByRole('region', { name: 'Session Locked' })).not.toBeInTheDocument();
    expect(screen.getAllByText(/◆ PAPER 9\/50/).length).toBeGreaterThanOrEqual(1);

    useDashboardStore.setState({ overview: { is_live: true, is_paper: false } as never, paperStats: null });
    rerender(
      <MobileRemoteShell
        onOpenAddNode={onOpenAddNode}
        onOpenSyncVps={onOpenSyncVps}
        onOpenSetup={onOpenSetup}
      />,
    );
    expect(screen.getAllByText('■ LIVE').length).toBeGreaterThanOrEqual(1);

    // Visibility visible without prior hidden is a safe no-op
    Object.defineProperty(document, 'hidden', { configurable: true, value: false });
    fireEvent(document, new Event('visibilitychange'));

    // 5 tabs & no PTY
    expect(screen.getByRole('navigation', { name: 'Mobile Remote Navigation' })).toBeInTheDocument();
    expect(screen.queryByText(/SYSTEM TERMINAL PTY/i)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Positions' }));
    expect(screen.getByText(/OPEN POSITIONS/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Chat AI' }));
    expect(screen.getByTestId('mock-mobile-chat')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Risk' }));
    expect(screen.getByTestId('mock-mobile-risk')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Control' }));
    fireEvent.click(screen.getByRole('button', { name: /Tambah Node \/ VPS/i }));
    fireEvent.click(screen.getByRole('button', { name: /Sync ke VPS/i }));
    fireEvent.click(screen.getByRole('button', { name: /Setup Hub/i }));
    expect(onOpenAddNode).toHaveBeenCalled();
    expect(onOpenSyncVps).toHaveBeenCalled();
    expect(onOpenSetup).toHaveBeenCalled();

    // Visibility hidden < 5m stays unlocked
    const nowSpy = vi.spyOn(Date, 'now').mockReturnValue(1_000_000);
    Object.defineProperty(document, 'hidden', { configurable: true, value: true });
    fireEvent(document, new Event('visibilitychange'));
    nowSpy.mockReturnValue(1_060_000); // +1m
    Object.defineProperty(document, 'hidden', { configurable: true, value: false });
    fireEvent(document, new Event('visibilitychange'));
    expect(screen.queryByRole('region', { name: 'Session Locked' })).not.toBeInTheDocument();

    // Visibility hidden > 5m (G40) locks session automatically
    nowSpy.mockReturnValue(2_000_000);
    Object.defineProperty(document, 'hidden', { configurable: true, value: true });
    fireEvent(document, new Event('visibilitychange'));
    nowSpy.mockReturnValue(2_400_000); // +6.6m > 5m
    Object.defineProperty(document, 'hidden', { configurable: true, value: false });
    fireEvent(document, new Event('visibilitychange'));
    expect(screen.getByRole('region', { name: 'Session Locked' })).toBeInTheDocument();

    // Android biometric unlock fail -> error, then pass -> unlocked (with native lock sync)
    const authBio = vi.fn().mockResolvedValueOnce(false).mockResolvedValue(true);
    const checkLockMock = vi.fn().mockResolvedValueOnce({ locked: false, elapsedMs: 0 }).mockResolvedValue({
      locked: true,
      elapsedMs: 350_000,
    });
    const syncLockMock = vi.fn().mockResolvedValue(undefined);
    setNativeBridge({
      ...createWebAdapter(),
      getPlatform: () => 'tauri-android',
      authenticateBiometric: authBio,
      checkNativeSessionLock: checkLockMock,
      syncNativeSessionLock: syncLockMock,
    });
    fireEvent.click(screen.getByRole('button', { name: /Buka Kunci Biometrik/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/Biometric authentication required/i);

    fireEvent.click(screen.getByRole('button', { name: /Buka Kunci Biometrik/i }));
    await waitFor(() => expect(screen.queryByRole('region', { name: 'Session Locked' })).not.toBeInTheDocument());
    expect(syncLockMock).toHaveBeenCalledWith(false);

    // Native Android monotonic lock check on foreground visibilitychange re-locks even if JS elapsed < 5m
    Object.defineProperty(document, 'hidden', { configurable: true, value: false });
    fireEvent(document, new Event('visibilitychange'));
    await waitFor(() => expect(checkLockMock).toHaveBeenCalledTimes(1));
    fireEvent(document, new Event('visibilitychange'));
    await waitFor(() => expect(screen.getByRole('region', { name: 'Session Locked' })).toBeInTheDocument());

    // Unlock again, trigger manual lock on Android (propagates to native) and window 'online' failover
    fireEvent.click(screen.getByRole('button', { name: /Buka Kunci Biometrik/i }));
    await waitFor(() => expect(screen.queryByRole('region', { name: 'Session Locked' })).not.toBeInTheDocument());
    const failoverSpy = vi.spyOn(nodeRegistry, 'probeAndFailoverActiveNode').mockResolvedValue(null);
    fireEvent(window, new Event('online'));
    expect(failoverSpy).toHaveBeenCalledTimes(1);
    failoverSpy.mockRestore();

    fireEvent.click(screen.getByRole('button', { name: 'Lock session' }));
    expect(syncLockMock).toHaveBeenCalledWith(true);
    expect(screen.getByRole('region', { name: 'Session Locked' })).toBeInTheDocument();

    // Web unlock
    setNativeBridge(createWebAdapter());
    fireEvent.click(screen.getByRole('button', { name: /Buka Kunci Biometrik/i }));
    expect(screen.queryByRole('region', { name: 'Session Locked' })).not.toBeInTheDocument();

    // Direct MobileBottomNav check
    const onTab = vi.fn();
    render(<MobileBottomNav activeTab="cockpit" onSelectTab={onTab} />);
    fireEvent.click(screen.getAllByRole('button', { name: 'Risk' })[1]);
    expect(onTab).toHaveBeenCalledWith('risk');
  });
});
