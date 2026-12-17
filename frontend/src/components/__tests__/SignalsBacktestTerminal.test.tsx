import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { SignalsTriggersPanel } from '../panels/SignalsTriggersPanel';
import { BacktestPanel } from '../panels/BacktestPanel';
import { TerminalPanel } from '../panels/TerminalPanel';
import { useDashboardStore } from '../../store/dashboardStore';
import { api } from '../../lib/api';
import { NODE_CHANGED_EVENT, nodeRegistry } from '../../lib/nodeRegistry';

const terminalMocks = vi.hoisted(() => ({
  onDataCb: null as ((data: string) => void) | null,
  fitShouldThrow: false,
  refreshShouldThrow: false,
  lastTerm: null as {
    options: Record<string, unknown>;
    cols: number;
    rows: number;
    writeln: ReturnType<typeof vi.fn>;
    write: ReturnType<typeof vi.fn>;
    clear: ReturnType<typeof vi.fn>;
    refresh: ReturnType<typeof vi.fn>;
    dispose: ReturnType<typeof vi.fn>;
  } | null,
  resizeObserverCb: null as (() => void) | null,
}));

vi.mock('@xterm/xterm', () => ({
  Terminal: class MockTerminal {
    cols = 100;
    rows = 30;
    options: Record<string, unknown>;
    loadAddon = vi.fn();
    open = vi.fn();
    writeln = vi.fn();
    write = vi.fn();
    clear = vi.fn();
    onData = vi.fn((cb: (data: string) => void) => {
      terminalMocks.onDataCb = cb;
    });
    refresh = vi.fn(() => {
      if (terminalMocks.refreshShouldThrow) throw new Error('refresh err');
    });
    dispose = vi.fn();
    constructor(opts: { theme: Record<string, unknown> }) {
      this.options = { theme: opts.theme };
      terminalMocks.lastTerm = this;
    }
  },
}));

vi.mock('@xterm/addon-fit', () => ({
  FitAddon: class MockFitAddon {
    fit = vi.fn(() => {
      if (terminalMocks.fitShouldThrow) throw new Error('fit err');
    });
  },
}));

describe('SignalsTriggersPanel, BacktestPanel, and TerminalPanel full coverage', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    terminalMocks.onDataCb = null;
    terminalMocks.fitShouldThrow = false;
    terminalMocks.refreshShouldThrow = false;
    terminalMocks.lastTerm = null;
    terminalMocks.resizeObserverCb = null;
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('SignalsTriggersPanel covers tabs, filters, grouping/expiry, latency, keyboard nav, dossier, and error paths', async () => {
    const now = Date.now();
    const iso1 = new Date(now - 5000).toISOString();
    const iso1Fill = new Date(now - 4500).toISOString(); // 500ms latency
    const iso2 = new Date(now - 20000).toISOString(); // earlier
    const iso2Fill = new Date(now - 17500).toISOString(); // 2500ms latency -> avg >= 1000ms ('s' formatting)
    const iso3 = new Date(now - 2000).toISOString(); // later

    const signalsSpy = vi
      .spyOn(api, 'mt5Signals')
      .mockResolvedValueOnce({
        items: [
          { id: 1, symbol: 'EURUSD', action: 'BUY', status: 'executed', created_at: iso1, executed_at: iso1Fill, mt5_ticket: 10, analysis_id: 5 },
          { id: 2, symbol: 'EURUSD', action: 'BUY', status: 'executed', created_at: iso2, executed_at: iso2Fill, mt5_ticket: 10 },
          { id: 3, symbol: 'EURUSD', action: 'BUY', status: 'executed', created_at: iso3, executed_at: iso3, mt5_ticket: 10 },
          { id: 4, symbol: 'GBPUSD', action: 'SELL', status: 'rejected', created_at: new Date(now - 400_000).toISOString(), executed_at: iso3 },
          { id: 5, symbol: 'XAUUSD', action: 'BUY', status: 'expired', created_at: new Date(now - 86_400_000 * 5).toISOString(), expires_at: new Date(now - 3600_000).toISOString() },
          { id: 6, symbol: 'USDJPY', action: undefined, status: undefined, created_at: undefined },
        ],
        total: 6,
        executed_count: 3,
      } as never)
      .mockResolvedValueOnce({} as never)
      .mockResolvedValueOnce({
        items: [
          { id: 21, symbol: 'EURUSD', action: 'BUY', status: 'executed', created_at: iso1, executed_at: iso1Fill },
        ],
        total: 5,
        executed_count: 4,
      } as never)
      .mockRejectedValueOnce(new Error('signals offline'));

    const triggersSpy = vi
      .spyOn(api, 'triggers')
      .mockResolvedValueOnce({
        items: [
          { id: 11, trigger_type: 'fvg_retest', asset_analysis_id: 7, status: 'pending', condition: '{}', created_at: iso1 },
          { id: 12, trigger_type: 'bos', status: 'fired', condition: '{}', created_at: iso2, fired_at: iso1 },
        ],
        total: 2,
      } as never)
      .mockResolvedValueOnce({} as never)
      .mockResolvedValueOnce({} as never)
      .mockRejectedValueOnce(new Error('triggers offline'));

    vi.spyOn(api, 'orders')
      .mockResolvedValueOnce([{ id: 99, symbol: 'EURUSD', action: 'BUY', status: 'filled', created_at: iso1 }] as never)
      .mockResolvedValueOnce(undefined as never)
      .mockResolvedValueOnce([] as never)
      .mockRejectedValueOnce(new Error('orders offline'));

    vi.spyOn(api, 'decisionDossier').mockResolvedValue({
      symbol: 'EURUSD',
      decision: 'buy',
      confidence: 85,
    } as never);
    const approveSpy = vi
      .spyOn(api, 'approveTrade')
      .mockRejectedValueOnce(new Error('RiskGate denied'))
      .mockRejectedValueOnce('raw approve err');

    render(<SignalsTriggersPanel />);
    await waitFor(() => expect(screen.getByText('50.0%')).toBeInTheDocument());
    expect(screen.getByText('1.00 s')).toBeInTheDocument();

    // Filter triggers & signals (failed/rejected branch)
    const selects = screen.getAllByRole('combobox');
    fireEvent.change(selects[0], { target: { value: 'fired' } });
    fireEvent.change(selects[0], { target: { value: 'all' } });
    fireEvent.change(selects[1], { target: { value: 'failed' } });
    fireEvent.change(selects[1], { target: { value: 'pending' } });
    fireEvent.change(selects[1], { target: { value: 'all' } });

    // Keyboard nav on signals table (incl. wrap-around at end and empty table)
    const sigTable = screen.getByLabelText(/MT5 signals ledger/i);
    fireEvent.keyDown(sigTable, { key: 'j' });
    fireEvent.keyDown(sigTable, { key: 'ArrowDown' });
    fireEvent.keyDown(sigTable, { key: 'ArrowDown' });
    fireEvent.keyDown(sigTable, { key: 'j' }); // wrap back to index 0
    fireEvent.keyDown(sigTable, { key: 'k' });
    fireEvent.keyDown(sigTable, { key: 'ArrowUp' });
    fireEvent.keyDown(sigTable, { key: 'x' });
    fireEvent.keyDown(sigTable, { key: 'Escape' });

    // Approve trigger -> cancel confirm -> Error failure -> non-Error failure
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }));
    fireEvent.click(screen.getByRole('button', { name: 'CANCEL' }));
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }));
    fireEvent.click(screen.getByRole('button', { name: 'APPROVE & EXECUTE' }));
    expect(await screen.findByText(/Failed to approve trigger #11: RiskGate denied/i)).toBeInTheDocument();
    expect(approveSpy).toHaveBeenCalledWith(11);

    fireEvent.click(screen.getByRole('button', { name: 'Approve' }));
    fireEvent.click(screen.getByRole('button', { name: 'APPROVE & EXECUTE' }));
    expect(await screen.findByText(/Failed to approve trigger #11: raw approve err/i)).toBeInTheDocument();

    // Open & close DecisionDossierModal
    const dossierBtns = screen.getAllByRole('button', { name: /dossier|#\d+/i });
    if (dossierBtns.length > 0) {
      fireEvent.click(dossierBtns[0]);
      await waitFor(() => expect(api.decisionDossier).toHaveBeenCalled());
      await screen.findByText('DECISION AUDIT DOSSIER');
      fireEvent.click(screen.getByTitle('Close'));
    }

    // Switch to Order Audit Trail tab and back
    fireEvent.click(screen.getByRole('button', { name: /Order Audit Trail/i }));
    fireEvent.click(screen.getByRole('button', { name: /Signals & Triggers/i }));

    // Refresh #1: empty `{}` responses cover nullish fallbacks and keyDown on empty aggregatedSignals
    fireEvent.click(screen.getByRole('button', { name: 'Refresh Triggers and Orders' }));
    await waitFor(() => expect(signalsSpy).toHaveBeenCalledTimes(2));
    fireEvent.keyDown(screen.getByLabelText(/MT5 signals ledger/i), { key: 'j' });

    // Refresh #2: >=80% fillRate & <1000ms latency
    fireEvent.click(screen.getByRole('button', { name: 'Refresh Triggers and Orders' }));
    await waitFor(() => expect(screen.getByText('80.0%')).toBeInTheDocument());
    expect(screen.getByText('500 ms')).toBeInTheDocument();

    // Refresh #3: partial rejections; then outer catch in fetchData
    fireEvent.click(screen.getByRole('button', { name: 'Refresh Triggers and Orders' }));
    await waitFor(() => expect(signalsSpy).toHaveBeenCalledTimes(4));

    const allSettledSpy = vi.spyOn(Promise, 'allSettled').mockRejectedValueOnce(new Error('catastrophic'));
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    fireEvent.click(screen.getByRole('button', { name: 'Refresh Triggers and Orders' }));
    await waitFor(() => expect(errSpy).toHaveBeenCalled());
    allSettledSpy.mockRestore();
    triggersSpy.mockRestore();
  });

  it('BacktestPanel covers equityCurve, quantMetrics, run selection, form edits, launch ok/error, and fetch errors', async () => {
    vi.useFakeTimers();
    const consoleErrSpy = vi.spyOn(console, 'error').mockImplementation(() => {});

    const runsPayload = {
      runs: [
        {
          id: 10,
          mode: 'full',
          status: 'completed',
          initial_equity: 10000,
          final_equity: 11200,
          win_rate_pct: 66.7,
          max_drawdown_pct: 5.0,
          sharpe_ratio: 1.5,
          total_trades: 3,
        },
        {
          id: 11,
          mode: 'replay',
          status: 'completed',
          initial_equity: 10000,
          final_equity: 10000,
          win_rate_pct: 0,
          max_drawdown_pct: 0,
          sharpe_ratio: 0,
          total_trades: 0,
        },
        {
          id: 12,
          mode: 'full',
          status: 'completed',
          initial_equity: 0,
          final_equity: 0,
          win_rate_pct: 100,
          max_drawdown_pct: 0,
          sharpe_ratio: 0,
          total_trades: 1,
        },
        {
          id: 13,
          mode: 'walk_forward',
          status: 'completed',
          initial_equity: 10000,
          final_equity: null,
          win_rate_pct: 100,
          max_drawdown_pct: 0,
          sharpe_ratio: 0,
          total_trades: 2,
        },
      ],
    };
    const runsSpy = vi.spyOn(api, 'backtestRuns').mockResolvedValue(runsPayload as never);

    const detailsSpy = vi
      .spyOn(api, 'backtestRunDetails')
      .mockResolvedValueOnce({
        run: { id: 10, initial_equity: 10000, final_equity: 11200, max_drawdown_pct: 5.0, win_rate_pct: 66.7 },
        trades: [
          { symbol: 'EURUSD', direction: 'buy', entry_time: '2026-10-05T00:00:00Z', pnl_pct: 8.0, exit_reason: 'TP' },
          { symbol: 'GBPUSD', direction: 'sell', entry_time: '2026-10-02T00:00:00Z', pnl_pct: -2.0, exit_reason: 'SL' },
          { symbol: 'XAUUSD', direction: 'buy', pnl_pct: 6.0, exit_reason: 'TP' },
        ],
        trades_count: 3,
      } as never)
      .mockResolvedValueOnce({
        run: { id: 11, initial_equity: 0, max_drawdown_pct: 0 },
        trades: [],
        trades_count: 0,
      } as never)
      .mockResolvedValueOnce({
        run: { id: 12, initial_equity: 0, max_drawdown_pct: 0 },
        trades: [{ symbol: 'EURUSD', direction: 'buy', pnl_pct: 1.0 }],
        trades_count: 1,
      } as never)
      .mockResolvedValueOnce({
        run: { id: 13, initial_equity: 10000, final_equity: null, max_drawdown_pct: 0 },
        trades: [
          { symbol: 'EURUSD', direction: 'buy', pnl_pct: undefined },
          { symbol: 'GBPUSD', direction: 'sell', entry_time: '2026-10-01T00:00:00Z', pnl_pct: -5.0 },
        ],
        trades_count: 2,
      } as never)
      .mockResolvedValueOnce({
        run: { id: 13, initial_equity: 10000, final_equity: 10500, max_drawdown_pct: 0 },
        trades: [{ symbol: 'EURUSD', direction: 'buy', pnl_pct: 5.0 }],
        trades_count: 1,
      } as never)
      .mockRejectedValueOnce(new Error('details error'));

    const triggerSpy = vi.spyOn(api, 'triggerBacktest');

    render(<BacktestPanel />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(screen.getByText('66.7%')).toBeInTheDocument();

    // Select run 11 (empty trades), run 12 (initial_equity=0 with trades), run 13 (missing pnl_pct / negative expectancy + zero downside)
    fireEvent.click(screen.getByText('#11'));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(detailsSpy).toHaveBeenCalledWith(11);

    fireEvent.click(screen.getByText('#12'));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    fireEvent.click(screen.getByText('#13'));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    fireEvent.click(screen.getByText('#11'));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    fireEvent.click(screen.getByText('#13'));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });

    // Change launch inputs
    fireEvent.change(screen.getByLabelText(/LOOKBACK WINDOW/i), { target: { value: '60' } });
    fireEvent.change(screen.getByLabelText(/SIMULATION MODE/i), { target: { value: 'walk_forward' } });
    fireEvent.change(screen.getByLabelText(/INITIAL EQUITY/i), { target: { value: '20000' } });
    fireEvent.change(screen.getByLabelText(/STEP \(HOURS\)/i), { target: { value: '4' } });

    // Launch failure (Error and non-Error), then success + 2000ms refresh
    const launchForm = screen.getByRole('button', { name: /START BACKTEST RUN/i }).closest('form')!;
    triggerSpy.mockRejectedValueOnce(new Error('Backtest busy'));
    fireEvent.submit(launchForm);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(screen.getByText('Backtest busy')).toBeInTheDocument();

    triggerSpy.mockRejectedValueOnce('raw launch err');
    fireEvent.submit(launchForm);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(screen.getByText('Failed to trigger backtest.')).toBeInTheDocument();

    triggerSpy.mockResolvedValueOnce({} as never);
    fireEvent.submit(launchForm);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(screen.getByText('Backtest queued successfully.')).toBeInTheDocument();

    // 2000ms timeout calls fetchRuns (resolve `{}` to cover `res.runs || []`, then reject for console.error)
    runsSpy.mockResolvedValueOnce({} as never);
    const callsBeforeTimer = runsSpy.mock.calls.length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(runsSpy.mock.calls.length).toBeGreaterThan(callsBeforeTimer);

    runsSpy.mockRejectedValueOnce(new Error('runs fetch failed'));
    fireEvent.click(screen.getByRole('button', { name: /REFRESH RUNS/i }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(consoleErrSpy).toHaveBeenCalled();

    // Refresh button triggers fetchRuns and details rejection branch
    fireEvent.click(screen.getByRole('button', { name: /REFRESH RUNS/i }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    fireEvent.click(screen.getByText('#10'));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
  });

  it('TerminalPanel covers ticket errors, wss open/msg/err/close variants, resize, theme switch, and unmount', async () => {
    class MockTermWs {
      static CONNECTING = 0;
      static OPEN = 1;
      static CLOSED = 3;
      static instances: MockTermWs[] = [];
      url: string;
      readyState = MockTermWs.OPEN;
      onopen: (() => void) | null = null;
      onmessage: ((ev: { data: string }) => void) | null = null;
      onerror: (() => void) | null = null;
      onclose: ((ev: { code: number; reason?: string }) => void) | null = null;
      send = vi.fn();
      close = vi.fn();
      constructor(url: string) {
        this.url = url;
        MockTermWs.instances.push(this);
      }
    }
    vi.stubGlobal('WebSocket', MockTermWs as unknown as typeof WebSocket);
    vi.stubGlobal(
      'ResizeObserver',
      class {
        constructor(cb: () => void) {
          terminalMocks.resizeObserverCb = cb;
        }
        observe = vi.fn();
        disconnect = vi.fn();
      },
    );

    const ticketSpy = vi.spyOn(api, 'createWsTicket');
    useDashboardStore.setState({ theme: 'light' });

    // 2. Missing ticket
    ticketSpy.mockResolvedValueOnce({ status: 'ok' } as never);
    const { unmount: u2 } = render(<TerminalPanel className="custom-term" />);
    await waitFor(() =>
      expect(terminalMocks.lastTerm?.writeln).toHaveBeenCalledWith(expect.stringContaining('[AUTH] Ephemeral')),
    );
    u2();

    // 3. Ticket error
    ticketSpy.mockRejectedValueOnce(new Error('401'));
    const { unmount: u3 } = render(<TerminalPanel />);
    await waitFor(() =>
      expect(terminalMocks.lastTerm?.writeln).toHaveBeenCalledWith(expect.stringContaining('Could not acquire')),
    );
    u3();

    // 3b. Web PTY disabled capability flag skips WebSocket connection cleanly
    ticketSpy.mockResolvedValueOnce({ ticket: 't-dis', web_pty_enabled: false } as never);
    const { unmount: u3b } = render(<TerminalPanel />);
    await waitFor(() =>
      expect(terminalMocks.lastTerm?.writeln).toHaveBeenCalledWith(expect.stringContaining('[WEB PTY DISABLED]')),
    );
    expect(screen.getByText('DISABLED')).toBeInTheDocument();
    expect(MockTermWs.instances).toHaveLength(0);
    u3b();

    // 4. Unmount while ticket pending hits isCancelled
    let resolvePending!: (v: unknown) => void;
    ticketSpy.mockImplementationOnce(
      () =>
        new Promise((r) => {
          resolvePending = r;
        }) as never,
    );
    const { unmount: u4 } = render(<TerminalPanel />);
    u4();
    await act(async () => {
      resolvePending({ ticket: 'late' });
      await Promise.resolve();
    });

    // 5. Full connected lifecycle with https:, fit/refresh throw, resize, theme switch, onData, onerror, onclose
    const origLoc = window.location;
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: { ...origLoc, protocol: 'https:', host: '' },
    });

    try {
      terminalMocks.fitShouldThrow = true;
      ticketSpy.mockResolvedValueOnce({ ticket: 'term-tkt-1' } as never);
      const { unmount } = render(<TerminalPanel />);

      await waitFor(() => expect(MockTermWs.instances).toHaveLength(1));
      const ws = MockTermWs.instances[0];
      expect(ws.url).toBe('wss://127.0.0.1:8000/ws/terminal?ticket=term-tkt-1');

      ws.onopen?.();
      expect(terminalMocks.lastTerm?.writeln).toHaveBeenCalledWith(expect.stringContaining('[CONNECTED]'));

      terminalMocks.fitShouldThrow = false;
      ws.onopen?.();
      expect(ws.send).toHaveBeenCalledWith(JSON.stringify({ type: 'resize', cols: 100, rows: 30 }));

      ws.onmessage?.({ data: 'hello stdout' });
      expect(terminalMocks.lastTerm?.write).toHaveBeenCalledWith('hello stdout');

      terminalMocks.onDataCb?.('ls -la\n');
      expect(ws.send).toHaveBeenCalledWith('ls -la\n');

      terminalMocks.resizeObserverCb?.();
      fireEvent(window, new Event('resize'));
      terminalMocks.fitShouldThrow = true;
      fireEvent(window, new Event('resize'));

      ws.onerror?.();
      expect(terminalMocks.lastTerm?.writeln).toHaveBeenCalledWith(expect.stringContaining('[ERROR]'));

      // 1008 access denied (with & without reason) & normal close
      ws.onclose?.({ code: 1008, reason: 'Admin required' });
      expect(terminalMocks.lastTerm?.writeln).toHaveBeenCalledWith(expect.stringContaining('[ACCESS DENIED]'));
      ws.onclose?.({ code: 1008 });
      ws.onclose?.({ code: 1000, reason: '' });
      expect(terminalMocks.lastTerm?.writeln).toHaveBeenCalledWith(expect.stringContaining('[DISCONNECTED]'));

      // Closed socket ignores onData
      ws.readyState = MockTermWs.CLOSED;
      terminalMocks.onDataCb?.('ignored');

      // Theme change light -> dark (normal + refresh throw)
      act(() => {
        useDashboardStore.setState({ theme: 'dark' });
      });
      expect(terminalMocks.lastTerm?.refresh).toHaveBeenCalled();

      terminalMocks.refreshShouldThrow = true;
      act(() => {
        useDashboardStore.setState({ theme: 'light' });
      });

      ws.readyState = MockTermWs.OPEN;
      unmount();
      expect(ws.close).toHaveBeenCalled();

      // Render starting in dark theme and unmount with CLOSED ws
      terminalMocks.fitShouldThrow = false;
      terminalMocks.refreshShouldThrow = false;
      useDashboardStore.setState({ theme: 'dark' });
      ticketSpy.mockResolvedValueOnce({ role: 'admin', ticket: 'term-dark' } as never);
      const { unmount: unmountDark } = render(<TerminalPanel />);
      await waitFor(() => expect(MockTermWs.instances).toHaveLength(2));
      MockTermWs.instances[1].readyState = MockTermWs.CLOSED;

      // Test CLEAR and RECONNECT buttons + post-unmount event safety (isCancelled === true)
      fireEvent.click(screen.getByRole('button', { name: 'CLEAR' }));
      expect(terminalMocks.lastTerm?.clear).toHaveBeenCalledTimes(1);

      act(() => {
        MockTermWs.instances[1].onopen?.();
      });
      expect(screen.getByText('CONNECTED')).toBeInTheDocument();
      act(() => {
        MockTermWs.instances[1].onclose?.({ code: 1000, reason: '' });
      });
      expect(screen.getByText('DISCONNECTED')).toBeInTheDocument();

      await act(async () => {
        await nodeRegistry.upsertNode(
          {
            nodeId: 'nd_term_pinned',
            label: 'Pinned Term',
            mode: 'vps',
            endpoints: ['https://127.0.0.1:8000'],
            certPinSha256: 'pin_term_sha256',
            authKind: 'device_token',
          },
          'term-tok',
        );
        await nodeRegistry.switchActiveNode('nd_term_pinned');
      });
      useDashboardStore.setState({ isAuthenticated: true });
      await waitFor(() => expect(MockTermWs.instances.length).toBeGreaterThanOrEqual(2));
      ticketSpy.mockResolvedValueOnce({ role: 'admin', ticket: 'term-reconn' } as never);
      fireEvent.click(screen.getByRole('button', { name: 'RECONNECT' }));
      await waitFor(() => expect(MockTermWs.instances.some((w) => w.url === 'wss://127.0.0.1:8000/ws/terminal?ticket=term-reconn')).toBe(true));

      const wsReconn = MockTermWs.instances[MockTermWs.instances.length - 1];
      unmountDark();
      act(() => {
        wsReconn.onopen?.();
        wsReconn.onmessage?.({ data: 'late' });
        wsReconn.onerror?.();
        wsReconn.onclose?.({ code: 1000, reason: '' });
      });

      // NODE_CHANGED_EVENT triggers reconnect, and zeroNodeIdle skips WS connection
      localStorage.clear();
      nodeRegistry.resetForTests();
      nodeRegistry.setRemoteOnlyMode(true);
      const { unmount: unmountIdle } = render(<TerminalPanel />);
      await act(async () => {
        window.dispatchEvent(new CustomEvent(NODE_CHANGED_EVENT, { detail: { nodeId: null } }));
        await Promise.resolve();
      });
      expect(screen.getByText('DISCONNECTED')).toBeInTheDocument();
      unmountIdle();
      nodeRegistry.resetForTests();
    } finally {
      Object.defineProperty(window, 'location', { configurable: true, value: origLoc });
    }
  });
});
