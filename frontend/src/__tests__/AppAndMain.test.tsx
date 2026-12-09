import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { useDashboardStore } from '../store/dashboardStore';
import { api, clearStoredToken, setStoredToken } from '../lib/api';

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
  SettingsWorkspace: ({ onOpenAuthModal }: { onOpenAuthModal?: () => void }) => (
    <div data-testid="mock-settings">
      SettingsWorkspace
      {onOpenAuthModal && (
        <button type="button" onClick={onOpenAuthModal}>
          Mock Open Auth
        </button>
      )}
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
      fetchAll: fetchAllSpy as unknown as () => Promise<void>,
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
    useDashboardStore.setState({ setActiveTab: setActiveTabOrig });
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

    // NEW ORDER without token opens AuthModal, canceling resets pendingOpenManualOrder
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

    // Auth modal via header role button + dashboard-auth-error event when token cleared
    clearStoredToken();
    act(() => {
      window.dispatchEvent(new CustomEvent('dashboard-auth-error', { detail: { status: 401 } }));
    });
    expect(screen.getByRole('dialog', { name: /monika security/i })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /close authentication modal/i }));

    setStoredToken('still-valid', 'memory');
    act(() => {
      window.dispatchEvent(new CustomEvent('monika:auth-error'));
    });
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
});
