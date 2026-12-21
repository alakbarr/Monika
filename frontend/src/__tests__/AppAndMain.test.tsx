import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { useDashboardStore } from '../store/dashboardStore';
import { api, clearStoredToken, setStoredToken } from '../lib/api';
import { createWebAdapter, getNativeBridge, resetNativeBridge, setNativeBridge } from '../lib/nativeBridge';
import { NODE_CHANGED_EVENT, NODE_MISMATCH_EVENT, nodeRegistry } from '../lib/nodeRegistry';

// Mock heavy lazy-loaded panels only when testing App routing shells, keeping real App, ErrorBoundary, AuthModal, etc.
vi.mock('../components/panels/TerminalWorkspace', () => ({
  TerminalWorkspace: () => <div data-testid="mock-terminal-workspace">TerminalWorkspace</div>,
}));

vi.mock('../components/panels/ClosedTradesHistoryPanel', () => ({
  ClosedTradesHistoryPanel: () => <div data-testid="mock-trade-history">ClosedTradesHistory</div>,
}));

vi.mock('../components/panels/TerminalPanel', () => ({
  TerminalPanel: () => <div data-testid="mock-terminal-panel">TerminalPanel</div>,
}));

vi.mock('../components/panels/AgentChatPanel', () => ({
  AgentChatPanel: () => <div data-testid="mock-agent-chat">AgentChatPanel</div>,
}));

vi.mock('../components/panels/ObservabilityPanel', () => ({
  ObservabilityPanel: () => <div data-testid="mock-observability">Observability</div>,
}));

vi.mock('../components/panels/ActivityFeed', () => ({
  ActivityFeed: () => <div data-testid="mock-activity">Activity</div>,
}));

vi.mock('../components/panels/PositionsTable', () => ({
  PositionsTable: () => <div data-testid="mock-positions">PositionsTable</div>,
}));

vi.mock('../components/panels/brief_data/AssetAnalysisWorkspace', () => ({
  AssetAnalysisWorkspace: () => <div data-testid="mock-asset-analysis">AssetAnalysis</div>,
}));

vi.mock('../components/panels/brief_data/TradeSignalWorkspace', () => ({
  TradeSignalWorkspace: () => <div data-testid="mock-signals">TradeSignals</div>,
}));

vi.mock('../components/panels/brief_data/NewsFeedWorkspace', () => ({
  NewsFeedWorkspace: () => <div data-testid="mock-news">NewsFeed</div>,
}));

vi.mock('../components/panels/brief_data/TwitterFeedWorkspace', () => ({
  TwitterFeedWorkspace: () => <div data-testid="mock-twitter">TwitterFeed</div>,
}));

vi.mock('../components/panels/brief_data/VixWorkspace', () => ({
  VixWorkspace: () => <div data-testid="mock-vix">VixWorkspace</div>,
}));

vi.mock('../components/panels/brief_data/FedWatchWorkspace', () => ({
  FedWatchWorkspace: () => <div data-testid="mock-fedwatch">FedWatchWorkspace</div>,
}));

vi.mock('../components/panels/brief_data/SentimentWorkspace', () => ({
  SentimentWorkspace: () => <div data-testid="mock-sentiment">SentimentWorkspace</div>,
}));

vi.mock('../components/panels/brief_data/CalendarCotWorkspace', () => ({
  CalendarCotWorkspace: () => <div data-testid="mock-calendar-cot">CalendarCotWorkspace</div>,
}));

vi.mock('../components/panels/GraphVisualizerPanel', () => ({
  GraphVisualizerPanel: () => <div data-testid="mock-graph">Graph</div>,
}));

vi.mock('../components/panels/MemoryBrowserPanel', () => ({
  MemoryBrowserPanel: () => <div data-testid="mock-memory">Memory</div>,
}));

vi.mock('../components/panels/SkillManagerPanel', () => ({
  SkillManagerPanel: () => <div data-testid="mock-skills">Skills</div>,
}));

vi.mock('../components/panels/SubAgentsWorkspace', () => ({
  SubAgentsWorkspace: () => <div data-testid="mock-subagents">SubAgents</div>,
}));

vi.mock('../components/panels/MacroBriefPanel', () => ({
  MacroBriefPanel: () => <div data-testid="mock-brief">Brief</div>,
}));

let throwRiskPanel = false;
vi.mock('../components/panels/RiskPanel', () => ({
  RiskPanel: () => {
    if (throwRiskPanel) {
      throw new Error('Simulated RiskPanel crash');
    }
    return <div data-testid="mock-risk">RiskPanel</div>;
  },
}));

vi.mock('../components/panels/PerformancePanel', () => ({
  PerformancePanel: () => <div data-testid="mock-performance">Performance</div>,
}));

vi.mock('../components/panels/EdgeMetricsPanel', () => ({
  EdgeMetricsPanel: () => <div data-testid="mock-edge">Edge</div>,
}));

vi.mock('../components/panels/BacktestPanel', () => ({
  BacktestPanel: () => <div data-testid="mock-backtest">Backtest</div>,
}));

vi.mock('../components/panels/BenchmarkPanel', () => ({
  BenchmarkPanel: () => <div data-testid="mock-benchmark">Benchmark</div>,
}));

vi.mock('../components/panels/SettingsWorkspace', () => ({
  SettingsWorkspace: ({
    onOpenAuthModal,
    onOpenSetup,
  }: {
    onOpenAuthModal?: () => void;
    onOpenSetup?: () => void;
  }) => (
    <div data-testid="mock-settings">
      SettingsWorkspace
      {onOpenAuthModal && (
        <button type="button" onClick={onOpenAuthModal}>
          Mock Open Auth
        </button>
      )}
      {onOpenSetup && (
        <button type="button" onClick={onOpenSetup}>
          Mock Open Setup
        </button>
      )}
    </div>
  ),
}));

vi.mock('../components/nodes/AddNodeModal', () => ({
  AddNodeModal: ({ isOpen, onClose }: { isOpen: boolean; onClose: () => void }) =>
    isOpen ? (
      <div data-testid="mock-add-node-modal">
        AddNodeModal
        <button type="button" onClick={onClose}>
          Close Add Node
        </button>
      </div>
    ) : null,
}));

vi.mock('../components/nodes/SyncToVpsModal', () => ({
  SyncToVpsModal: ({ isOpen, onClose }: { isOpen: boolean; onClose: () => void }) =>
    isOpen ? (
      <div data-testid="mock-sync-vps-modal">
        SyncToVpsModal
        <button type="button" onClick={onClose}>
          Close Sync Vps
        </button>
      </div>
    ) : null,
}));

vi.mock('../components/onboarding/OnboardingHub', () => ({
  OnboardingHub: ({
    onExitToDashboard,
    onOpenAddNode,
  }: {
    onExitToDashboard: (options?: { startTour?: boolean }) => void;
    onOpenAddNode?: () => void;
  }) => (
    <div data-testid="mock-onboarding-hub">
      OnboardingHub
      <button type="button" onClick={() => onExitToDashboard({ startTour: true })}>
        Exit With Tour
      </button>
      <button type="button" onClick={() => onExitToDashboard({ startTour: false })}>
        Exit Plain
      </button>
      {onOpenAddNode && (
        <button type="button" onClick={onOpenAddNode}>
          Hub Open Add Node
        </button>
      )}
    </div>
  ),
}));

vi.mock('../components/onboarding/SpotlightTour', () => ({
  SpotlightTour: ({ isOpen, onComplete }: { isOpen: boolean; onComplete: () => void }) =>
    isOpen ? (
      <div data-testid="mock-spotlight-tour">
        SpotlightTour
        <button type="button" onClick={onComplete}>
          Complete Tour
        </button>
      </div>
    ) : null,
}));

vi.mock('../components/mobile/MobileRemoteShell', () => ({
  MobileRemoteShell: ({
    onOpenAddNode,
    onOpenSyncVps,
    onOpenSetup,
  }: {
    onOpenAddNode: () => void;
    onOpenSyncVps: () => void;
    onOpenSetup: () => void;
  }) => (
    <div data-testid="mock-mobile-remote-shell">
      MobileRemoteShell
      <button type="button" onClick={onOpenAddNode}>
        Mobile Add Node
      </button>
      <button type="button" onClick={onOpenSyncVps}>
        Mobile Sync Vps
      </button>
      <button type="button" onClick={onOpenSetup}>
        Mobile Open Setup
      </button>
    </div>
  ),
}));

vi.mock('../components/mobile/QrPairingWelcome', () => ({
  QrPairingWelcome: ({ onOpenAddNode }: { onOpenAddNode: () => void }) => (
    <div data-testid="mock-qr-welcome">
      QrPairingWelcome
      <button type="button" onClick={onOpenAddNode}>
        QR Open Add Node
      </button>
    </div>
  ),
}));

vi.mock('../components/panels/SystemPanel', () => ({
  SystemPanel: () => <div data-testid="mock-system">System</div>,
}));

vi.mock('../components/panels/SessionBrowserPanel', () => ({
  SessionBrowserPanel: () => <div data-testid="mock-sessions">Sessions</div>,
}));

vi.mock('../hooks/useWebSocket', () => ({
  useWebSocket: vi.fn(),
}));

vi.mock('../hooks/usePolling', () => ({
  usePolling: vi.fn(),
}));

import App from '../App';

describe('App & main.tsx', () => {
  let fetchAllSpy: ReturnType<typeof vi.fn>;
  let setActiveTabOrig: (t: string) => void;

  beforeEach(() => {
    vi.restoreAllMocks();
    nodeRegistry.resetForTests();
    window.history.replaceState({}, '', '/');
    window.matchMedia = vi.fn().mockImplementation((query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })) as unknown as typeof window.matchMedia;
    clearStoredToken();
    sessionStorage.clear();
    localStorage.clear();
    throwRiskPanel = false;
    fetchAllSpy = vi.fn().mockResolvedValue(undefined);
    setActiveTabOrig = useDashboardStore.getState().setActiveTab;

    useDashboardStore.setState({
      activeTab: 'chat',
      theme: 'light',
      brief: null,
      analyses: [{ id: 10, symbol: 'XAUUSD' } as never],
      selectedSymbol: null,
      positions: [],
      overview: { agent_status: 'running', trading_paused: false } as never,
      health: { status: 'ok', db_connected: true, mt5_connected: true } as never,
      riskState: { trading_paused: false } as never,
      paperStats: { total_trades: 0 } as never,
      isAuthenticated: true,
      standbyMode: false,
      fetchAll: fetchAllSpy as unknown as () => Promise<void>,
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
    nodeRegistry.resetForTests();
    window.history.replaceState({}, '', '/');
    useDashboardStore.setState({ setActiveTab: setActiveTabOrig, standbyMode: false });
  });

  it('handles keyboard shortcuts, auth-error & pending manual order resume, ErrorBoundary resetKey, and all tab views', async () => {
    vi.spyOn(api, 'previewManualOrder').mockResolvedValue({
      risk_gate_allowed: false,
      risk_gate_reason: 'Test block',
    } as never);
    const consoleErrSpy = vi.spyOn(console, 'error').mockImplementation(() => {});

    const { container } = render(<App />);
    expect(screen.getByTestId('mock-agent-chat')).toBeInTheDocument();

    // Global keyboard shortcuts: Ctrl+K, ?, T, C, R, 1-7
    fireEvent.keyDown(window, { key: 'k', ctrlKey: true });
    expect(screen.getByRole('dialog', { name: 'Command Palette' })).toBeInTheDocument();
    fireEvent.keyDown(window, { key: 'k', ctrlKey: true });
    expect(screen.queryByRole('dialog', { name: 'Command Palette' })).not.toBeInTheDocument();

    fireEvent.keyDown(window, { key: '?' });
    expect(screen.getByText(/KEYBOARD SHORTCUTS/i)).toBeInTheDocument();
    fireEvent.keyDown(window, { key: '/', shiftKey: true });
    expect(screen.queryByText(/KEYBOARD SHORTCUTS/i)).not.toBeInTheDocument();

    fireEvent.keyDown(window, { key: 't' });
    expect(useDashboardStore.getState().theme).toBe('dark');
    fireEvent.keyDown(window, { key: 't' });
    expect(useDashboardStore.getState().theme).toBe('light');

    fireEvent.keyDown(window, { key: 'r' });
    expect(fetchAllSpy).toHaveBeenCalled();

    fireEvent.keyDown(window, { key: 'c' });
    await waitFor(() => expect(screen.getByTestId('mock-terminal-workspace')).toBeInTheDocument());

    fireEvent.keyDown(window, { key: '2' });
    await waitFor(() => expect(screen.getByTestId('mock-brief')).toBeInTheDocument());

    fireEvent.keyDown(window, { key: '7' });
    await waitFor(() => expect(screen.getByTestId('mock-risk')).toBeInTheDocument());

    // Shortcuts inside INPUT are ignored
    const input = document.createElement('input');
    document.body.appendChild(input);
    fireEvent.keyDown(input, { key: '1' });
    expect(useDashboardStore.getState().activeTab).not.toBe('chat');
    input.remove();

    // Open mobile nav drawer & close it, open shortcuts/command palette via GlobalStatusBar
    fireEvent.click(container.querySelector('#mobile-nav-toggle')!);
    fireEvent.click(screen.getByRole('button', { name: /close navigation/i }));
    fireEvent.click(screen.getByRole('button', { name: /command palette/i }));
    expect(screen.getByRole('dialog', { name: 'Command Palette' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('dialog', { name: 'Command Palette' }));

    // NEW ORDER with active HttpOnly cookie session (isAuthenticated=true, no stored token) opens drawer directly
    clearStoredToken();
    act(() => {
      useDashboardStore.setState({ isAuthenticated: true });
    });
    fireEvent.click(screen.getByRole('button', { name: /new order/i }));
    expect(await screen.findByText(/Manual Order Ticket/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /close order drawer/i }));

    // NEW ORDER when unauthenticated (no HttpOnly cookie and no token) opens AuthModal, canceling resets pendingOpenManualOrder
    act(() => {
      useDashboardStore.setState({ isAuthenticated: false });
    });
    fireEvent.click(screen.getByRole('button', { name: /new order/i }));
    expect(screen.getByRole('dialog', { name: /monika security/i })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /cancel/i }));
    expect(screen.queryByRole('dialog', { name: /monika security/i })).not.toBeInTheDocument();

    // NEW ORDER without token -> authenticate -> automatically resumes ManualOrderDrawer
    fireEvent.click(screen.getByRole('button', { name: /new order/i }));
    fireEvent.change(screen.getByLabelText(/API Key \/ Access Token/i), {
      target: { value: 'valid-key-123' },
    });
    fireEvent.click(screen.getByRole('button', { name: /Authenticate & Connect/i }));
    expect(await screen.findByText(/Manual Order Ticket/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /close order drawer/i }));

    // NEW ORDER with stored token opens ManualOrderDrawer directly
    fireEvent.click(screen.getByRole('button', { name: /new order/i }));
    expect(await screen.findByText(/Manual Order Ticket/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /close order drawer/i }));

    // Auth modal via dashboard-auth-error resets HttpOnly isAuthenticated flag and opens modal when token cleared
    clearStoredToken();
    act(() => {
      useDashboardStore.setState({ isAuthenticated: true });
      window.dispatchEvent(new CustomEvent('dashboard-auth-error', { detail: { status: 401 } }));
    });
    expect(useDashboardStore.getState().isAuthenticated).toBe(false);
    expect(screen.getByRole('dialog', { name: /monika security/i })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /close authentication modal/i }));

    setStoredToken('still-valid', 'memory');
    act(() => {
      useDashboardStore.setState({ isAuthenticated: true });
      window.dispatchEvent(new CustomEvent('monika:auth-error'));
    });
    expect(useDashboardStore.getState().isAuthenticated).toBe(false);
    expect(screen.queryByRole('dialog', { name: /monika security/i })).not.toBeInTheDocument();

    // Settings auth callback opens AuthModal directly
    act(() => {
      useDashboardStore.setState({ activeTab: 'settings_app' });
    });
    expect(await screen.findByTestId('mock-settings')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Mock Open Auth' }));
    expect(screen.getByRole('dialog', { name: /monika security/i })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /close authentication modal/i }));

    // ErrorBoundary catches crash in RiskPanel and resets automatically when activeTab changes
    throwRiskPanel = true;
    act(() => {
      useDashboardStore.setState({ activeTab: 'sys_risk_monitor', analyses: [] });
    });
    expect(await screen.findByRole('alert')).toHaveTextContent(/PANEL RENDER FAULT/i);
    throwRiskPanel = false;

    const tabs: Array<[string, string]> = [
      ['sessions', 'mock-sessions'],
      ['subagents', 'mock-subagents'],
      ['memories', 'mock-memory'],
      ['skills', 'mock-skills'],
      ['macro', 'mock-brief'],
      ['asset_analysis', 'mock-asset-analysis'],
      ['trade_signals', 'mock-signals'],
      ['news', 'mock-news'],
      ['twitter', 'mock-twitter'],
      ['vix', 'mock-vix'],
      ['fedwatch', 'mock-fedwatch'],
      ['sentiment', 'mock-sentiment'],
      ['calendar_cot', 'mock-calendar-cot'],
      ['trading_terminal', 'mock-terminal-workspace'],
      ['performance_metrics', 'mock-performance'],
      ['trade_history', 'mock-trade-history'],
      ['strategy_backtest', 'mock-backtest'],
      ['llm_benchmark', 'mock-benchmark'],
      ['settings_trade_risk', 'mock-settings'],
      ['settings_engine_data', 'mock-settings'],
      ['settings_app', 'mock-settings'],
      ['settings_llm', 'mock-settings'],
      ['settings_budget', 'mock-settings'],
      ['settings_plugins_mcp', 'mock-settings'],
      ['settings_credential', 'mock-settings'],
      ['sys_risk_monitor', 'mock-risk'],
      ['sys_dag', 'mock-graph'],
      ['sys_observability', 'mock-observability'],
      ['sys_diagnostics', 'mock-system'],
      ['sys_pty', 'mock-terminal-panel'],
      ['chat', 'mock-agent-chat'],
    ];
    for (const [tab, testId] of tabs) {
      act(() => {
        useDashboardStore.setState({ activeTab: tab });
      });
      await waitFor(() => expect(screen.getByTestId(testId)).toBeInTheDocument());
    }

    // BootSequence / shortcuts close button
    fireEvent.keyDown(window, { key: '?' });
    fireEvent.click(screen.getByRole('button', { name: /close/i }));
    consoleErrSpy.mockRestore();
  }, 15_000);

  it('mounts main.tsx cleanly with URL query theme and default light fallback', async () => {
    const renderMock = vi.fn();
    const createRootMock = vi.fn(() => ({ render: renderMock }));
    vi.doMock('react-dom/client', () => ({ createRoot: createRootMock }));

    document.body.innerHTML = '<div id="root"></div>';
    window.history.replaceState({}, '', '/?theme=dark');
    vi.resetModules();
    await import('../main');
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark');
    expect(localStorage.getItem('monika_theme')).toBe('dark');
    expect(createRootMock).toHaveBeenCalledTimes(1);
    expect(renderMock).toHaveBeenCalledTimes(1);

    window.history.replaceState({}, '', '/');
    localStorage.removeItem('monika_theme');
    vi.resetModules();
    await import('../main');
    expect(document.documentElement.getAttribute('data-theme')).toBe('light');

    const origWin = globalThis.window;
    vi.stubGlobal('window', undefined);
    try {
      vi.resetModules();
      await import('../main');
    } finally {
      vi.stubGlobal('window', origWin);
    }

    vi.doUnmock('react-dom/client');
  });

  it('routes zeroNodeIdle, OnboardingHub (/setup & standbyMode), SpotlightTour, MobileRemoteShell, Header node callbacks, and NODE_MISMATCH alerts', async () => {
    let mediaChangeCb: ((ev: MediaQueryListEvent) => void) | null = null;
    const addListenerSpy = vi.fn((_ev: string, cb: (ev: MediaQueryListEvent) => void) => {
      mediaChangeCb = cb;
    });
    const removeListenerSpy = vi.fn();
    window.matchMedia = vi.fn().mockImplementation((query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: addListenerSpy,
      removeEventListener: removeListenerSpy,
      dispatchEvent: vi.fn(),
    })) as unknown as typeof window.matchMedia;

    vi.spyOn(api, 'completeOnboarding').mockResolvedValueOnce({ status: 'ok' } as never).mockRejectedValueOnce(new Error('offline'));
    vi.spyOn(api, 'executionLeaseStatus').mockResolvedValue({
      local_node_id: 'nd_win_1',
      nodes: [],
    } as never);

    // 1. Setup route + OnboardingHub -> open add node -> exit with tour -> complete tour
    window.history.replaceState({}, '', '/setup');
    const view = render(<App />);
    expect(screen.getByTestId('mock-onboarding-hub')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Hub Open Add Node' }));
    expect(screen.getByTestId('mock-add-node-modal')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Close Add Node' }));

    fireEvent.click(screen.getByRole('button', { name: 'Exit With Tour' }));
    expect(window.location.pathname).toBe('/');
    expect(screen.getByTestId('mock-spotlight-tour')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Complete Tour' }));
    await waitFor(() => expect(api.completeOnboarding).toHaveBeenCalledWith({ mark_tour_completed: true, promote_engine: false }));
    expect(screen.queryByTestId('mock-spotlight-tour')).not.toBeInTheDocument();

    // 2. Desktop Header node callbacks + NODE_MISMATCH_EVENT + NODE_CHANGED_EVENT
    nodeRegistry.upsertNode({ nodeId: 'nd_win_1', label: 'Win', endpoint: 'http://127.0.0.1:8000', role: 'primary_mt5' });
    fireEvent.click(screen.getByLabelText('Node Switcher'));
    await screen.findByText('Win');
    fireEvent.click(screen.getByRole('button', { name: /Tambah Node \/ VPS/i }));
    expect(screen.getByTestId('mock-add-node-modal')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Close Add Node' }));
    fireEvent.click(screen.getByLabelText('Node Switcher'));
    fireEvent.click(screen.getByRole('button', { name: /Sync ke VPS/i }));
    expect(screen.getByTestId('mock-sync-vps-modal')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Close Sync Vps' }));

    act(() => {
      window.dispatchEvent(new CustomEvent(NODE_MISMATCH_EVENT, { detail: { detail: 'Custom 409 mismatch' } }));
    });
    expect(screen.getByRole('alert')).toHaveTextContent('Custom 409 mismatch');
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();

    act(() => {
      window.dispatchEvent(new CustomEvent(NODE_MISMATCH_EVENT, { detail: {} }));
    });
    expect(screen.getByRole('alert')).toHaveTextContent('Active node changed on server (HTTP 409). Refreshing telemetry.');
    act(() => {
      window.dispatchEvent(new CustomEvent(NODE_CHANGED_EVENT));
    });
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();

    // 3. SettingsWorkspace onOpenSetup + plain exit
    act(() => {
      useDashboardStore.setState({ activeTab: 'settings_app' });
    });
    fireEvent.click(await screen.findByRole('button', { name: 'Mock Open Setup' }));
    expect(screen.getByTestId('mock-onboarding-hub')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Exit Plain' }));
    expect(useDashboardStore.getState().activeTab).toBe('chat');

    // 4. Re-open via Settings to cover rejected tour completion -> mobile viewport switches to MobileRemoteShell
    act(() => {
      useDashboardStore.setState({ activeTab: 'settings_app' });
    });
    fireEvent.click(await screen.findByRole('button', { name: 'Mock Open Setup' }));
    fireEvent.click(screen.getByRole('button', { name: 'Exit With Tour' }));
    fireEvent.click(screen.getByRole('button', { name: 'Complete Tour' }));

    act(() => {
      mediaChangeCb?.({ matches: true } as MediaQueryListEvent);
    });
    expect(screen.getByTestId('mock-mobile-remote-shell')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Mobile Add Node' }));
    expect(screen.getByTestId('mock-add-node-modal')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Close Add Node' }));
    fireEvent.click(screen.getByRole('button', { name: 'Mobile Sync Vps' }));
    expect(screen.getByTestId('mock-sync-vps-modal')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Close Sync Vps' }));
    fireEvent.click(screen.getByRole('button', { name: 'Mobile Open Setup' }));
    expect(screen.getByTestId('mock-onboarding-hub')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Exit Plain' }));

    // 5. zeroNodeIdle renders QrPairingWelcome and opens AddNodeModal
    await act(async () => {
      nodeRegistry.setRemoteOnlyMode(true);
      await nodeRegistry.removeNode('nd_win_1');
    });
    expect(await screen.findByTestId('mock-qr-welcome')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'QR Open Add Node' }));
    expect(screen.getByTestId('mock-add-node-modal')).toBeInTheDocument();
    view.unmount();
    expect(removeListenerSpy).toHaveBeenCalled();

    // 6. Fresh App mount with ?onboarding=1 / standbyMode auto-opens OnboardingHub; tauri-android uses MobileRemoteShell
    nodeRegistry.setRemoteOnlyMode(false);
    window.history.replaceState({}, '', '/?onboarding=1');
    const querySetupView = render(<App />);
    expect(screen.getByTestId('mock-onboarding-hub')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Exit Plain' }));
    expect(window.location.search).toBe('');
    querySetupView.unmount();

    useDashboardStore.setState({ standbyMode: true });
    const standbyView = render(<App />);
    expect(screen.getByTestId('mock-onboarding-hub')).toBeInTheDocument();
    standbyView.unmount();

    useDashboardStore.setState({ standbyMode: false });
    vi.spyOn(getNativeBridge(), 'getPlatform').mockReturnValue('tauri-android');
    const androidView = render(<App />);
    expect(screen.getByTestId('mock-mobile-remote-shell')).toBeInTheDocument();
    androidView.unmount();
  });

  it('desktop tauri-windows boot screen handles supervisor events, fallback polling, retry, logs, and remote pairing', async () => {
    vi.restoreAllMocks();
    localStorage.clear();
    useDashboardStore.setState({ activeTab: 'chat', standbyMode: false });
    const origMatchMedia2 = window.matchMedia;
    window.matchMedia = vi.fn().mockImplementation(() => ({
      matches: false,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }));
    const eventCallbacks: Record<string, ((payload: unknown) => void) | undefined> = {};
    const intervalFns: Array<() => void> = [];
    const setIntSpy = vi.spyOn(window, 'setInterval').mockImplementation(((fn: TimerHandler) => {
      if (typeof fn === 'function') intervalFns.push(fn);
      return 777 as unknown as ReturnType<typeof setInterval>;
    }) as typeof setInterval);
    const clearIntSpy = vi.spyOn(window, 'clearInterval').mockImplementation(() => {});

    const restartMock = vi
      .fn()
      .mockResolvedValueOnce({
        installationTier: 'full',
        deploymentMode: 'local',
        postgres: { status: 'failed', lastError: 'PG crash' },
        engine: { status: 'stopped' },
      })
      .mockRejectedValueOnce(new Error('retry fail'));
    const openLogsMock = vi.fn().mockResolvedValue('D:\\logs');
    const supStatusMock = vi.fn().mockResolvedValue({
      installationTier: 'full',
      deploymentMode: 'local',
      postgres: { status: 'failed', lastError: 'Boot fail' },
      engine: { status: 'stopped' },
    });
    const bootstrapMock = vi.spyOn(nodeRegistry, 'bootstrapFromNative').mockResolvedValue(undefined);
    setNativeBridge({
      ...createWebAdapter(),
      getPlatform: () => 'tauri-windows',
      getSupervisorStatus: supStatusMock,
      subscribeTauriEvent: vi.fn(async (ev, cb) => {
        eventCallbacks[ev] = cb as (payload: unknown) => void;
        return () => {};
      }),
      restartLocalSupervisors: restartMock,
      openLogsDirectory: openLogsMock,
    });
    nodeRegistry.resetForTests();

    const desktopView = render(<App />);
    expect(await screen.findByRole('button', { name: /Buka Folder Log/i })).toBeInTheDocument();

    act(() => {
      eventCallbacks['monika://supervisor-status']?.({
        installationTier: 'full',
        deploymentMode: 'local',
        postgres: { status: 'failed', lastError: 'Event fail' },
        engine: { status: 'failed_circuit_open' },
      });
      eventCallbacks['monika://bootstrap-ready']?.({});
    });
    expect(bootstrapMock).toHaveBeenCalled();

    // Run fallback interval tick captured from setInterval
    for (const fn of intervalFns) {
      await act(async () => {
        fn();
        await Promise.resolve();
      });
    }

    fireEvent.click(await screen.findByRole('button', { name: /Coba Lagi/i }));
    await waitFor(() => expect(restartMock).toHaveBeenCalledTimes(1));
    fireEvent.click(await screen.findByRole('button', { name: /Coba Lagi/i }));
    await waitFor(() => expect(restartMock).toHaveBeenCalledTimes(2));

    fireEvent.click(screen.getByRole('button', { name: /Buka Folder Log/i }));
    expect(openLogsMock).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: /Hubungkan ke VPS/i }));
    expect(screen.getByTestId('mock-add-node-modal')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Close Add Node' }));

    // Also cover missing restartLocalSupervisors else branch + remote_only supervisor mode stopping boot overlay
    setNativeBridge({
      ...createWebAdapter(),
      getPlatform: () => 'tauri-windows',
      getSupervisorStatus: supStatusMock,
      subscribeTauriEvent: vi.fn(async () => () => {}),
    });
    fireEvent.click(await screen.findByRole('button', { name: /Coba Lagi/i }));

    act(() => {
      eventCallbacks['monika://supervisor-status']?.({
        installationTier: 'remote_only',
        deploymentMode: 'remote_only',
        postgres: { status: 'disabled_trial' },
        engine: { status: 'stopped' },
      });
    });
    expect(await screen.findByTestId('mock-qr-welcome')).toBeInTheDocument();

    desktopView.unmount();
    expect(clearIntSpy).toHaveBeenCalled();
    setIntSpy.mockRestore();
    clearIntSpy.mockRestore();
    window.matchMedia = origMatchMedia2;
    resetNativeBridge();
    nodeRegistry.resetForTests();
  });
});
