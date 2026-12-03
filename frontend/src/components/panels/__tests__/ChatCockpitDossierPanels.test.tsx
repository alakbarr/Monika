import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, renderHook, screen, within } from '@testing-library/react';
import { AgentChatPanel } from '../AgentChatPanel';
import { ChatApprovalCard } from '../chat/ChatApprovalCard';
import { buildApprovalRequest } from '../chat/chatApprovalHelpers';
import { CockpitBar } from '../CockpitBar';
import { useCockpitEquity } from '../cockpit/useCockpitEquity';
import { DecisionDossierModal } from '../DecisionDossierModal';
import { useDashboardStore } from '../../../store/dashboardStore';
import { api, clearStoredToken } from '../../../lib/api';

class MockAgentWs {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSING = 2;
  static CLOSED = 3;
  static instances: MockAgentWs[] = [];

  url: string;
  readyState = MockAgentWs.OPEN;
  onopen: (() => void) | null = null;
  onmessage: ((ev: { data: string }) => void) | null = null;
  onclose: ((ev: { code: number; reason?: string }) => void) | null = null;
  onerror: ((err: unknown) => void) | null = null;
  send = vi.fn();
  close = vi.fn();

  constructor(url: string) {
    this.url = url;
    MockAgentWs.instances.push(this);
  }
}

describe('AgentChatPanel, ChatApprovalCard, CockpitBar, and DecisionDossierModal 100% coverage', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    MockAgentWs.instances = [];
    clearStoredToken();
    Element.prototype.scrollIntoView = vi.fn();
    useDashboardStore.setState({
      userRole: null,
      fetchUserRole: vi.fn().mockResolvedValue(undefined),
      overview: null,
      paperStats: null,
      riskState: null,
      positions: [],
      loading: false,
      wsConnected: false,
      fetchAll: vi.fn().mockResolvedValue(undefined),
    });
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    clearStoredToken();
  });

  it('builds approval requests fail-closed for invalid inputs and maps optional SELL/BUY fields', () => {
    expect(buildApprovalRequest({ action_id: 'a0', action_type: 'place_order' })).toBeNull();
    expect(
      buildApprovalRequest({ action_id: 'a1', action_type: 'place_order', params: { symbol: '  ', volume: 1 } }),
    ).toBeNull();
    expect(
      buildApprovalRequest({ action_id: 'a2', action_type: 'place_order', params: { symbol: 'EURUSD', volume: 0 } }),
    ).toBeNull();
    expect(
      buildApprovalRequest({ action_id: 'a3', action_type: 'place_order', params: { symbol: 'EURUSD', lot_size: Number.NaN } }),
    ).toBeNull();

    const sellReq = buildApprovalRequest({
      action_id: 'a4',
      action_type: 'short_gold',
      params: {
        symbol: ' xauusd ',
        direction: 'SELL',
        lot_size: 0.25,
        price: 2650,
        stop_loss: 2665,
        take_profit: 2610,
        risk_usd: 375,
        risk_pct: 1.5,
        confluence_score: 86,
        debate_verdict: 'Bearish sweep confirmed',
        reason: 'London Sweep',
      },
    });
    expect(sellReq).toEqual({
      id: 'a4',
      symbol: 'XAUUSD',
      direction: 'sell',
      volume: 0.25,
      entry_price: 2650,
      sl: 2665,
      tp: 2610,
      risk_usd: 375,
      risk_pct: 1.5,
      confluence_score: 86,
      debate_verdict: 'Bearish sweep confirmed',
      reason: 'London Sweep',
      ttl_seconds: 90,
    });

    const minBuyReq = buildApprovalRequest({
      action_id: 'a5',
      action_type: 'buy_fx',
      params: { symbol: 'eurusd', volume: 0.1 },
    });
    expect(minBuyReq).toEqual({
      id: 'a5',
      symbol: 'EURUSD',
      direction: 'buy',
      volume: 0.1,
      entry_price: undefined,
      sl: undefined,
      tp: undefined,
      risk_usd: undefined,
      risk_pct: undefined,
      confluence_score: undefined,
      debate_verdict: undefined,
      reason: 'Execute buy_fx',
      ttl_seconds: 90,
    });
  });

  it('covers ChatApprovalCard expiration, viewer/operator authorization, invalid timestamps, objects/nulls, and direct callbacks', () => {
    const onApproval = vi.fn();
    const onExpandModal = vi.fn();

    const validAction = {
      action_id: 'act-1',
      action_type: 'place_order',
      params: {
        symbol: 'EURUSD',
        direction: 'buy',
        volume: 0.2,
        entry_price: 1.08,
        sl: 1.075,
        tp: 1.09,
        meta: { ticket_tag: 'alpha' },
        empty_note: null,
      },
    };

    const { rerender } = render(
      <ChatApprovalCard
        pendingAction={validAction}
        msgTimestamp="invalid-date"
        nowMs={1_000_000}
        isOperatorOrAdmin={false}
        onApproval={onApproval}
        onExpandModal={onExpandModal}
      />,
    );
    expect(screen.getByText('EXPIRES 90S')).toBeInTheDocument();
    expect(screen.getByText(/Operator or Admin privileges required/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /AUTHORIZE ONCE/i })).toBeDisabled();
    expect(screen.getByRole('button', { name: /REJECT PROPOSAL/i })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: /EXPAND ORDER LADDER/i }));
    expect(onExpandModal).toHaveBeenCalledTimes(1);

    // Operator active -> trigger all 3 decision buttons
    const createdIso = new Date(1_000_000).toISOString();
    rerender(
      <ChatApprovalCard
        pendingAction={validAction}
        msgTimestamp={createdIso}
        nowMs={1_010_000}
        isOperatorOrAdmin={true}
        onApproval={onApproval}
        onExpandModal={onExpandModal}
      />,
    );
    expect(screen.getByText('EXPIRES 80S')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /AUTHORIZE ONCE/i }));
    fireEvent.click(screen.getByRole('button', { name: /4H SESSION PERMIT/i }));
    fireEvent.click(screen.getByRole('button', { name: /REJECT PROPOSAL/i }));
    expect(onApproval).toHaveBeenNthCalledWith(1, 'act-1', 'allow_once');
    expect(onApproval).toHaveBeenNthCalledWith(2, 'act-1', 'allow_session');
    expect(onApproval).toHaveBeenNthCalledWith(3, 'act-1', 'deny');

    // Expired & fail-closed (no params)
    rerender(
      <ChatApprovalCard
        pendingAction={{ action_id: 'act-bad', action_type: 'place_order' }}
        msgTimestamp={createdIso}
        nowMs={1_100_000}
        isOperatorOrAdmin={true}
        onApproval={onApproval}
        onExpandModal={onExpandModal}
      />,
    );
    expect(screen.getByText('EXPIRED')).toBeInTheDocument();
    expect(screen.getByText(/Proposal blocked \(Fail-Closed\)/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /EXPAND ORDER LADDER/i })).toBeDisabled();
  });

  it('covers AgentChatPanel full flow: disconnected -> online -> router tiers -> starter prompts -> streaming -> tool events -> approvals -> modal', async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-11-24T10:00:00Z'));
    vi.stubGlobal('WebSocket', MockAgentWs as unknown as typeof WebSocket);
    vi.spyOn(api, 'createWsTicket').mockResolvedValue({ ticket: 'agent-tkt', role: 'admin' } as never);
    const fetchRoleMock = vi.fn().mockResolvedValue(undefined);
    useDashboardStore.setState({ userRole: null, fetchUserRole: fetchRoleMock });

    render(<AgentChatPanel />);
    expect(fetchRoleMock).toHaveBeenCalledTimes(1);
    expect(screen.getByText('DISCONNECTED')).toBeInTheDocument();
    expect(screen.getByPlaceholderText(/Connecting to trading desk gateway/i)).toBeDisabled();
    expect(screen.getAllByText(/VIEWER/i).length).toBeGreaterThanOrEqual(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    const ws = MockAgentWs.instances[0];
    act(() => {
      ws.onopen?.();
    });
    expect(screen.getByText('ONLINE')).toBeInTheDocument();

    // Test router tier selector before and after tier_models arrive
    const tierSelect = screen.getByRole('combobox');
    fireEvent.change(tierSelect, { target: { value: 'fast' } });
    expect(tierSelect).toHaveAttribute('title', 'Active Model: Configured via settings.yaml');
    fireEvent.change(tierSelect, { target: { value: 'auto' } });

    act(() => {
      ws.onmessage?.({
        data: JSON.stringify({
          type: 'connection_established',
          seq: 1,
          session_id: 'dash:operator:11223344',
          tier_models: {
            fast: 'gemini-flash',
            medium: 'gemini-med',
            complex: 'gemini-pro',
            deep_research: 'gemini-deep',
          },
        }),
      });
      // Empty history shows starter prompt grid
      ws.onmessage?.({ data: JSON.stringify({ type: 'history', seq: 2, messages: [] }) });
    });
    expect(screen.getByText(/SESSION: dash:operator:11223344/)).toBeInTheDocument();

    fireEvent.change(tierSelect, { target: { value: 'fast' } });
    expect(screen.getByText('ACTIVE: gemini-flash')).toBeInTheDocument();
    fireEvent.change(tierSelect, { target: { value: 'medium' } });
    expect(screen.getByText('ACTIVE: gemini-med')).toBeInTheDocument();
    fireEvent.change(tierSelect, { target: { value: 'complex' } });
    expect(screen.getByText('ACTIVE: gemini-pro')).toBeInTheDocument();
    fireEvent.change(tierSelect, { target: { value: 'deep_research' } });
    expect(screen.getByText('ACTIVE: gemini-deep')).toBeInTheDocument();

    const textarea = screen.getByLabelText(/Enter trading instruction/i) as HTMLTextAreaElement;

    // Blank guard on Enter, Shift+Enter ignored, normal Enter dispatches
    fireEvent.change(textarea, { target: { value: '   ' } });
    fireEvent.keyDown(textarea, { key: 'Enter', shiftKey: false });
    expect(ws.send).not.toHaveBeenCalled();

    fireEvent.change(textarea, { target: { value: 'Inspect XAUUSD liquidity' } });
    fireEvent.keyDown(textarea, { key: 'Enter', shiftKey: true });
    expect(ws.send).not.toHaveBeenCalled();

    fireEvent.keyDown(textarea, { key: 'Enter', shiftKey: false });
    expect(ws.send).toHaveBeenCalledWith(JSON.stringify({ type: 'message', text: 'Inspect XAUUSD liquidity', model: 'deep_research' }));
    expect(textarea.value).toBe('');

    // While isProcessing=true: Enter in textarea hits !isProcessing early return; HALT button interrupts
    fireEvent.change(textarea, { target: { value: 'Ignored during processing' } });
    fireEvent.keyDown(textarea, { key: 'Enter', shiftKey: false });
    expect(screen.getByRole('button', { name: /HALT/i })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /HALT/i }));
    expect(ws.send).toHaveBeenCalledWith(JSON.stringify({ type: 'interrupt' }));

    // Emit active tool events + streaming delta + complete (with & without tools_used) + system error
    act(() => {
      ws.onmessage?.({ data: JSON.stringify({ type: 'tool_start', tool: 'smc_scanner' }) });
      ws.onmessage?.({ data: JSON.stringify({ type: 'tool_result', tool: 'risk_check', summary: 'Pass 22/22' }) });
    });
    expect(screen.getByText("Executing tool 'smc_scanner'...")).toBeInTheDocument();
    expect(screen.getByText("Tool 'risk_check' → Pass 22/22")).toBeInTheDocument();

    act(() => {
      ws.onmessage?.({ data: JSON.stringify({ type: 'delta', text: 'Analyzing XAUUSD setup' }) });
    });
    expect(screen.getByText(/Analyzing XAUUSD setup/)).toBeInTheDocument();

    act(() => {
      ws.onmessage?.({ data: JSON.stringify({ type: 'complete', text: 'Finished XAUUSD setup', tools_used: ['smc_scanner', 'risk_check'] }) });
      ws.onmessage?.({ data: JSON.stringify({ type: 'complete', text: 'No tools reply', tools_used: [] }) });
      ws.onmessage?.({ data: JSON.stringify({ type: 'error', message: 'Transient note' }) });
    });
    expect(screen.getByText('TOOL · smc_scanner')).toBeInTheDocument();
    expect(screen.getByText('TOOL · risk_check')).toBeInTheDocument();
    expect(screen.getByText(/Transient note/)).toBeInTheDocument();

    // Switch role to admin and dispatch approval_request
    act(() => {
      useDashboardStore.setState({ userRole: 'admin' });
      ws.onmessage?.({
        data: JSON.stringify({
          type: 'approval_request',
          action: {
            action_id: 'prop-1',
            action_type: 'place_order',
            description: 'BUY EURUSD',
            params: { symbol: 'EURUSD', direction: 'buy', volume: 0.2, entry_price: 1.08, sl: 1.075, tp: 1.09 },
          },
        }),
      });
    });

    // Advance 1s interval while pendingAction exists
    act(() => {
      vi.advanceTimersByTime(1000);
    });

    // Open ApprovalModal via EXPAND ORDER LADDER, downgrade role -> hits !isOperatorOrAdmin guard inside handleApproval, then restore admin and approve/session/deny/close
    fireEvent.click(screen.getByRole('button', { name: /EXPAND ORDER LADDER/i }));
    act(() => {
      useDashboardStore.setState({ userRole: 'viewer' });
    });
    fireEvent.click(screen.getByRole('button', { name: /\[1\] ALLOW ONCE/i }));
    expect(ws.send).not.toHaveBeenCalledWith(expect.stringContaining('approval_response'));

    act(() => {
      useDashboardStore.setState({ userRole: 'operator' });
    });
    fireEvent.click(screen.getByRole('button', { name: /EXPAND ORDER LADDER/i }));
    fireEvent.click(screen.getByRole('button', { name: /\[2\] ALLOW SESSION/i }));
    expect(ws.send).toHaveBeenCalledWith(JSON.stringify({ type: 'approval_response', action_id: 'prop-1', decision: 'allow_session' }));

    // Trigger another approval to test modal AllowOnce, Deny, Close
    act(() => {
      ws.onmessage?.({
        data: JSON.stringify({
          type: 'approval_request',
          action: {
            action_id: 'prop-2',
            action_type: 'place_order',
            params: { symbol: 'GBPUSD', direction: 'sell', volume: 0.3 },
          },
        }),
      });
    });
    fireEvent.click(screen.getByRole('button', { name: /EXPAND ORDER LADDER/i }));
    fireEvent.click(screen.getByRole('button', { name: /\[3 \/ ESC\] DENY/i }));
    expect(ws.send).toHaveBeenCalledWith(JSON.stringify({ type: 'approval_response', action_id: 'prop-2', decision: 'deny' }));

    act(() => {
      ws.onmessage?.({
        data: JSON.stringify({
          type: 'approval_request',
          action: {
            action_id: 'prop-3',
            action_type: 'place_order',
            params: { symbol: 'USDJPY', direction: 'buy', volume: 0.1 },
          },
        }),
      });
    });
    fireEvent.click(screen.getByRole('button', { name: /EXPAND ORDER LADDER/i }));
    fireEvent.click(screen.getByRole('button', { name: /\[1\] ALLOW ONCE/i }));
    expect(ws.send).toHaveBeenCalledWith(JSON.stringify({ type: 'approval_response', action_id: 'prop-3', decision: 'allow_once' }));

    act(() => {
      ws.onmessage?.({
        data: JSON.stringify({
          type: 'approval_request',
          action: {
            action_id: 'prop-4',
            action_type: 'place_order',
            params: { symbol: 'AUDUSD', direction: 'buy', volume: 0.1 },
          },
        }),
      });
    });
    fireEvent.click(screen.getByRole('button', { name: /EXPAND ORDER LADDER/i }));
    fireEvent.click(within(screen.getByRole('dialog')).getAllByRole('button')[0]);

    // Clear transcript disabled for viewer, enabled for operator/admin; New Session starts fresh socket
    act(() => {
      useDashboardStore.setState({ userRole: 'viewer' });
    });
    expect(screen.getByRole('button', { name: 'CLEAR' })).toBeDisabled();
    act(() => {
      useDashboardStore.setState({ userRole: 'operator' });
    });
    fireEvent.click(screen.getByRole('button', { name: 'CLEAR' }));
    expect(ws.send).toHaveBeenCalledWith(JSON.stringify({ type: 'reset_session' }));

    fireEvent.click(screen.getByRole('button', { name: 'NEW SESSION' }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(MockAgentWs.instances).toHaveLength(2);
    window.sessionStorage.clear();
  });

  it('covers CockpitBar, CockpitTelemetryRibbon, and useCockpitEquity all equity fallback & scrub paths', async () => {
    vi.useFakeTimers();
    const fetchAllMock = vi.fn().mockResolvedValue(undefined);
    const triggerSpy = vi.spyOn(api, 'triggerCycle');

    // Direct hook tests for all 5 verified equity fallbacks + negative/null/scrub branches
    const hookEmpty = renderHook(() => useCockpitEquity(null, null, null, null as never, null));
    expect(hookEmpty.result.current.hasVerifiedEquity).toBe(false);
    expect(hookEmpty.result.current.hasVerifiedSnapshot).toBe(false);
    expect(hookEmpty.result.current.displayedEquity).toBe(0);

    const hookRiskEq = renderHook(() =>
      useCockpitEquity(
        null,
        {
          recent_20: [{ symbol: 'EURUSD', pnl_pct: undefined, exit_reason: undefined }],
        } as never,
        { account_equity: 25000, daily_pnl: 150, margin_used: 500, margin_free: 24500 } as never,
        [{ floating_pnl: 20 } as never],
        0,
      ),
    );
    expect(hookRiskEq.result.current.hasVerifiedEquity).toBe(true);
    expect(hookRiskEq.result.current.dailyPnl).toBe(150);
    expect(hookRiskEq.result.current.series[0].label).toBe('WINDOW BASELINE');

    const hookMarginSum = renderHook(() =>
      useCockpitEquity(
        null,
        { recent_20: [{ symbol: 'XAUUSD', pnl_pct: 2 }] } as never,
        { margin_used: 1200, margin_free: 8800, paper_trading: { enabled: false } } as never,
        [{ pnl: 50 } as never, {} as never],
        1,
      ),
    );
    expect(hookMarginSum.result.current.displayedEquity).toBe(10000);

    const hookOvBalNeg = renderHook(() =>
      useCockpitEquity(
        { account_balance: 100, daily_pnl: -250 } as never,
        null,
        null,
        [],
        null,
      ),
    );
    expect(hookOvBalNeg.result.current.displayedEquity).toBe(-150);

    const hookRiskBalUnverifiedRecent = renderHook(() =>
      useCockpitEquity(
        null,
        { recent_20: [{ symbol: 'GBPUSD', pnl_pct: -1, exit_reason: 'SL' }] } as never,
        { account_balance: 5000 } as never,
        [],
        null,
      ),
    );
    expect(hookRiskBalUnverifiedRecent.result.current.displayedEquity).toBe(5000);

    const hookUnverifiedRecent = renderHook(() =>
      useCockpitEquity(
        null,
        { recent_20: [{ symbol: 'USDJPY', pnl_pct: undefined, exit_reason: null }] } as never,
        null,
        [],
        null,
      ),
    );
    expect(hookUnverifiedRecent.result.current.series).toHaveLength(2);

    const hookZeroMult = renderHook(() =>
      useCockpitEquity(
        { account_equity: 1000 } as never,
        { recent_20: [{ symbol: 'BTCUSD', pnl_pct: -100, exit_reason: 'LIQ' }] } as never,
        null,
        [],
        null,
      ),
    );
    expect(hookZeroMult.result.current.displayedEquity).toBe(1000);

    // Render CockpitBar: grace period -> alert + retry, negative equity, loading, unverified, live/paper, SVG scrub, + RUN CYCLE
    useDashboardStore.setState({
      loading: true,
      wsConnected: false,
      overview: null,
      paperStats: null,
      riskState: null,
      positions: [],
      fetchAll: fetchAllMock as unknown as () => Promise<void>,
    });

    const onToggleSmcChart = vi.fn();
    const { rerender } = render(<CockpitBar showSmcChart={false} onToggleSmcChart={onToggleSmcChart} />);
    expect(document.querySelector('.equity-monument')).toHaveTextContent('—');
    // Hover when series.length < 2 hits early return cleanly
    fireEvent.mouseMove(document.querySelector('svg')!, { clientX: 500 });

    // End grace period -> shows STALE TELEMETRY alert & Retry button
    act(() => {
      vi.advanceTimersByTime(2100);
    });
    expect(screen.getByRole('alert')).toHaveTextContent(/STALE TELEMETRY/i);
    fireEvent.click(screen.getByRole('button', { name: /Retry Now/i }));
    expect(fetchAllMock).toHaveBeenCalledTimes(1);

    // Unverified offline state
    act(() => {
      useDashboardStore.setState({ loading: false, wsConnected: true });
    });
    expect(screen.getByText('ACCOUNT EQUITY TELEMETRY OFFLINE · FAIL-CLOSED')).toBeInTheDocument();
    expect(screen.getByText('■ OFFLINE · UNVERIFIED')).toBeInTheDocument();

    // Negative equity + FLAT dailyPnl vs LOSS/PROFIT + SMC toggle true + SVG scrub + RUN CYCLE
    act(() => {
      useDashboardStore.setState({
        overview: {
          account_balance: 100,
          daily_pnl: -250,
          daily_pnl_pct: -71.4,
          drawdown_pct: -2.0,
          current_drawdown: -250,
          vix: 18.5,
          open_positions_count: 2,
          trading_paused: true,
          is_live: true,
          is_paper: false,
        } as never,
        paperStats: {
          total_trades: 0,
          win_rate_pct: 0,
          has_positive_edge: false,
          expectancy_per_trade_pct: -0.2,
          avg_rr_achieved: null,
          recent_20: [],
        } as never,
        riskState: {
          max_daily_drawdown_pct: 3.0,
          margin_free: null,
          margin_level_pct: null,
          margin_usage_pct: null,
          paper_trading_enabled: false,
        } as never,
      });
    });
    rerender(<CockpitBar showSmcChart={true} onToggleSmcChart={onToggleSmcChart} />);
    expect(document.querySelector('.equity-monument')).toHaveTextContent('-$150.00');
    expect(screen.getByText('LIVE BROKER LEDGER')).toBeInTheDocument();
    expect(screen.getByText('■ HALTED')).toBeInTheDocument();
    expect(screen.getByText('LOSS')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'HIDE SMC CHART' }));
    expect(onToggleSmcChart).toHaveBeenCalledTimes(1);

    // Healthy live-connected positive equity with series >= 2 for SVG scrub
    act(() => {
      useDashboardStore.setState({
        overview: {
          account_equity: 12500.45,
          daily_pnl: 250.45,
          daily_pnl_pct: 2.04,
          drawdown_pct: 0.4,
          current_drawdown: 0,
          vix: 14.2,
          open_positions_count: 1,
          trading_paused: false,
        } as never,
        paperStats: {
          total_trades: 25,
          win_rate_pct: 60.0,
          has_positive_edge: true,
          expectancy_per_trade_pct: 0.55,
          avg_rr_achieved: 2.15,
          recent_20: [
            { symbol: 'EURUSD', pnl_pct: 1.5, exit_reason: 'tp_hit' },
            { symbol: 'XAUUSD', pnl_pct: 0.5, exit_reason: 'manual' },
          ],
        } as never,
        riskState: {
          margin_free: 11200,
          margin_level_pct: 850,
          margin_usage_pct: 10.4,
        } as never,
      });
    });
    rerender(<CockpitBar />); // omits onToggleSmcChart
    expect(screen.getByText('PROFIT')).toBeInTheDocument();
    expect(screen.getByText('■ ACTIVE ENGINE')).toBeInTheDocument();

    const svg = document.querySelector('svg') as SVGSVGElement;
    vi.spyOn(svg, 'getBoundingClientRect').mockReturnValue({
      left: 0,
      top: 0,
      width: 1000,
      height: 148,
      right: 1000,
      bottom: 148,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    });
    fireEvent.mouseMove(svg, { clientX: 500 });
    expect(screen.getByText(/HISTORICAL SCRUB/i)).toBeInTheDocument();
    expect(screen.getByText('RELEASE CURSOR TO RETURN TO LIVE LEDGER')).toBeInTheDocument();
    fireEvent.mouseLeave(svg);
    expect(screen.getByText('HOVER CURVE TO SCRUB HISTORICAL EQUITY')).toBeInTheDocument();

    // FLAT branch (dailyPnl === 0 with positive verified snapshot)
    act(() => {
      useDashboardStore.setState({
        overview: { account_equity: 12000, daily_pnl: 0, vix: null, trading_paused: false } as never,
        positions: [],
      });
    });
    expect(screen.getByText('FLAT')).toBeInTheDocument();

    // + RUN CYCLE: pending guard -> rejection -> success
    let resolveCycle!: (v: unknown) => void;
    triggerSpy.mockImplementationOnce(() => new Promise((res) => { resolveCycle = res; }) as never);
    const runBtn = screen.getByRole('button', { name: /\+ RUN CYCLE/i });
    fireEvent.click(runBtn);
    expect(screen.getByRole('button', { name: /RUNNING/i })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: /RUNNING/i }));
    expect(triggerSpy).toHaveBeenCalledTimes(1);

    await act(async () => {
      resolveCycle({ status: 'ok' });
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(fetchAllMock).toHaveBeenCalledTimes(2);

    triggerSpy.mockRejectedValueOnce(new Error('Engine busy'));
    fireEvent.click(screen.getByRole('button', { name: /\+ RUN CYCLE/i }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
  });

  it('covers DecisionDossierModal and DossierStagesView across tabs, exports, clipboard, keyboard/scrim close, and variants', async () => {
    vi.useFakeTimers();
    const onClose = vi.fn();
    const dossierSpy = vi.spyOn(api, 'decisionDossier');
    const consoleErrSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    const writeTextMock = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText: writeTextMock },
    });
    const createObjectUrlMock = vi.fn(() => 'blob:mock-dossier');
    const revokeObjectUrlMock = vi.fn();
    URL.createObjectURL = createObjectUrlMock;
    URL.revokeObjectURL = revokeObjectUrlMock;
    const anchorClickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});

    // 1. Closed state returns null
    const { rerender } = render(
      <DecisionDossierModal isOpen={false} onClose={onClose} analysisId={1} />,
    );
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

    // 2. Open with missing ID/symbol/ticket -> error state
    rerender(<DecisionDossierModal isOpen={true} onClose={onClose} />);
    expect(screen.getByText(/No analysis ID, symbol, or ticket provided/i)).toBeInTheDocument();

    // 3. Rejection with empty message fallback & Error message
    dossierSpy.mockRejectedValueOnce({});
    rerender(<DecisionDossierModal isOpen={true} onClose={onClose} ticket={888} />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(dossierSpy).toHaveBeenCalledWith('888', 888);
    expect(screen.getByText('Failed to fetch Decision Dossier data.')).toBeInTheDocument();

    dossierSpy.mockRejectedValueOnce(new Error('Dossier 404'));
    rerender(<DecisionDossierModal isOpen={true} onClose={onClose} symbol="EURUSD" />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByText('Dossier 404')).toBeInTheDocument();
    expect(consoleErrSpy).toHaveBeenCalled();

    // 4. Full BUY dossier with all stages, copy receipt (2.5s timer), JSON export, tabs, Esc & scrim
    dossierSpy.mockResolvedValueOnce({
      analysis_id: 42,
      symbol: 'XAUUSD',
      decision: 'buy',
      confidence: 88,
      generated_at: '2026-11-24T08:00:00Z',
      market_regime: 'RISK_ON',
      price_at_analysis: 2650.5,
      stop_loss: 2635,
      take_profit: 2695,
      invalidation_price: 2630,
      rationale: '### Phase 1: Trend\nStrong upward momentum',
      stage1_macro: {
        risk_sentiment: 'bullish',
        dxy_bias: 'bearish',
        volatility_regime: 'moderate',
        brief_age_hours: 1.5,
        summary: 'USD softening on dovish CPI.',
      },
      stage2_tactical: {
        confluence_score: 8,
        priced_in_score: 35,
        ssvp_cds_score: 0.78,
        factors: ['order_block', 'fair_value_gap'],
      },
      stage3_debate: {
        judge_verdict: 'approve',
        was_modified: true,
        judge_reason: 'High R:R setup confirmed.',
        bull_thesis: 'Breakout above resistance',
        bear_dissent: 'NFP risk tomorrow',
      },
      stage4_riskgate: {
        execution_status: 'approved',
        risk_multiplier: 1.25,
        decision_source: 'AI+Quant',
        was_ssvp_suppressed: true,
        execution_notes: 'All 22 deterministic rules passed.',
      },
      stage5_execution: {
        integrity_valid: true,
        sha256_chain_hash: 'abcdef123456',
        cycle_id: 'cyc-42',
        event_count: 5,
        position: { ticket: 9012, entry_price: 2651, slippage_pips: 0.3, pnl: 420.5 },
      },
    } as never);

    rerender(<DecisionDossierModal isOpen={true} onClose={onClose} analysisId={42} />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByText('BUY (88%)')).toBeInTheDocument();
    expect(screen.getByText('8/10')).toBeInTheDocument();
    expect(screen.getByText('35/100')).toBeInTheDocument();
    expect(screen.getByText('DEBATE MODIFIED')).toBeInTheDocument();
    expect(screen.getByText('SUPPRESSED')).toBeInTheDocument();
    expect(screen.getByText('✓ SHA-256 VALID')).toBeInTheDocument();

    // Switch through all 6 tabs
    fireEvent.click(screen.getByRole('button', { name: '1. MACRO REALITY' }));
    fireEvent.click(screen.getByRole('button', { name: '2. CONFLUENCE & SMC' }));
    fireEvent.click(screen.getByRole('button', { name: '3. DEBATE & JUDGE' }));
    fireEvent.click(screen.getByRole('button', { name: '4. RISKGATE FORTRESS' }));
    fireEvent.click(screen.getByRole('button', { name: '5. TELEMETRY & HASH' }));
    fireEvent.click(screen.getByRole('button', { name: 'ALL STAGES' }));

    // Copy receipt + 2500ms reset + JSON export
    fireEvent.click(screen.getByTitle('Copy receipt summary to clipboard'));
    await act(async () => {
      await Promise.resolve();
    });
    expect(writeTextMock).toHaveBeenCalledWith(expect.stringContaining('MONIKA DECISION DOSSIER RECEIPT'));
    expect(screen.getByText('COPIED')).toBeInTheDocument();
    act(() => {
      vi.advanceTimersByTime(2500);
    });
    expect(screen.getByText('RECEIPT')).toBeInTheDocument();

    fireEvent.click(screen.getByTitle('Export raw JSON dossier'));
    expect(createObjectUrlMock).toHaveBeenCalledTimes(1);
    expect(anchorClickSpy).toHaveBeenCalledTimes(1);
    expect(revokeObjectUrlMock).toHaveBeenCalledWith('blob:mock-dossier');

    // Escape & backdrop scrim vs inner click
    fireEvent.click(screen.getByText('DECISION AUDIT DOSSIER'));
    expect(onClose).not.toHaveBeenCalled();

    const dialog = screen.getByRole('dialog', { name: 'Decision Dossier Modal' });
    fireEvent.click(dialog);
    expect(onClose).toHaveBeenCalledTimes(1);

    fireEvent.keyDown(window, { key: 'a' });
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(2);

    // 5. Minimal WAIT & rejected SELL dossier covering all null/rejected/compromised/fallback branches
    dossierSpy.mockResolvedValueOnce({
      analysis_id: 43,
      symbol: 'EURUSD',
      decision: 'sell',
      confidence: 55,
      invalidation: '1.0950 Break',
      stage1_macro: {},
      stage2_tactical: { confluence_score: 72, priced_in_score: 4, factors: [] },
      stage3_debate: { was_modified: false },
      stage4_riskgate: { execution_status: 'rejected' },
      stage5_execution: { integrity_valid: false, position: { pnl: -50 } },
    } as never);
    rerender(<DecisionDossierModal isOpen={true} onClose={onClose} analysisId={43} />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByText('SELL (55%)')).toBeInTheDocument();
    expect(screen.getByText('72/100')).toBeInTheDocument();
    expect(screen.getByText('4/10')).toBeInTheDocument();
    expect(screen.getByText('1.0950 Break')).toBeInTheDocument();
    expect(screen.getByText('✕ INTEGRITY COMPROMISED')).toBeInTheDocument();

    dossierSpy.mockResolvedValueOnce({
      analysis_id: 44,
      symbol: 'USDJPY',
      decision: 'wait',
      confidence: 40,
      stage4_riskgate: {},
      stage5_execution: { integrity_valid: false, position: { ticket: null, entry_price: undefined, slippage_pips: null, pnl: null } },
    } as never);
    rerender(<DecisionDossierModal isOpen={true} onClose={onClose} analysisId={44} />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByText('WAIT (40%)')).toBeInTheDocument();

    // Trigger copyReceipt & exportJson when execution_status and optional stage fields are empty
    fireEvent.click(screen.getByTitle('Copy receipt summary to clipboard'));
    fireEvent.click(screen.getByText('Close'));
    expect(onClose).toHaveBeenCalledTimes(3);

    dossierSpy.mockResolvedValueOnce({
      analysis_id: 45,
      symbol: 'AUDUSD',
      decision: 'wait',
      confidence: 30,
      stage2_tactical: {
        confluence_score: 5,
        priced_in_score: 2,
        macro_council_scorecard: {
          archetype_id: 'A1_TREND_PB_BUY',
          asset_class: 'Indices',
          judge_tier: 'HIGH',
          judge_tier_mult: 1.0,
          rr_ratio: 0.28,
        },
        specialist_biases: {
          grounding: { macro_regime: 'RISK_ON', macro_tailwind_score: 3, macro_risk_score: 0 },
          specialists: {
            specialist_technical: { stance: 'bullish' },
            specialist_sentiment: { bias: 'constructive' },
            specialist_macro: { verdict: 'aligned' },
            specialist_other: { summary: 'confirmed' },
            specialist_empty: {},
          },
        },
      },
      stage4_riskgate: { execution_status: 'blocked' },
      stage5_execution: { integrity_valid: false, position: null },
    } as never);
    rerender(<DecisionDossierModal isOpen={true} onClose={onClose} analysisId={45} />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByText(/No live broker position executed/i)).toBeInTheDocument();
    expect(screen.getByText(/8-AGENT MACRO COUNCIL GROUNDING/i)).toBeInTheDocument();

    // Also exercise empty/non-council specialist_biases early return + fallback scorecard defaults
    dossierSpy.mockResolvedValueOnce({
      analysis_id: 46,
      symbol: 'EURJPY',
      decision: 'buy',
      confidence: 80,
      stage2_tactical: {
        macro_council_scorecard: {},
        specialist_biases: { grounding: {} },
      },
    } as never);
    rerender(<DecisionDossierModal isOpen={true} onClose={onClose} analysisId={46} />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    dossierSpy.mockResolvedValueOnce({
      analysis_id: 47,
      symbol: 'EURJPY',
      decision: 'wait',
      confidence: 50,
      stage2_tactical: { specialist_biases: { non_council: 'v' } },
    } as never);
    rerender(<DecisionDossierModal isOpen={true} onClose={onClose} analysisId={47} />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    dossierSpy.mockResolvedValueOnce({
      analysis_id: 48,
      symbol: 'GBPJPY',
      decision: 'buy',
      confidence: 75,
      stage2_tactical: { macro_council_scorecard: { archetype_id: 'A4_24H_SWEEP_BUY' }, specialist_biases: null },
    } as never);
    rerender(<DecisionDossierModal isOpen={true} onClose={onClose} analysisId={48} />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
  });
});
