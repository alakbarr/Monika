import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { BreadcrumbBar } from '../BreadcrumbBar';
import { GlobalStatusBar } from '../GlobalStatusBar';
import { MobileNavDrawer } from '../MobileNavDrawer';
import { HeaderTelemetryStrip } from '../header/HeaderTelemetryAndModals';
import { useDashboardStore } from '../../../store/dashboardStore';
import { sounds } from '../../../lib/soundEffects';

class MockWebSocket {
  static OPEN = 1;
  readyState = 1;
  onopen: (() => void) | null = null;
  onmessage: ((e: MessageEvent) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  send = vi.fn();
  close = vi.fn();
}

describe('Layout components coverage (BreadcrumbBar, GlobalStatusBar, MobileNavDrawer, HeaderTelemetryStrip)', () => {
  const originalWebSocket = globalThis.WebSocket;
  const originalFetch = globalThis.fetch;

  beforeEach(() => {
    vi.restoreAllMocks();
    Element.prototype.scrollIntoView = vi.fn();
    globalThis.WebSocket = MockWebSocket as unknown as typeof WebSocket;
    globalThis.fetch = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({}),
    } as unknown as Response);
    vi.spyOn(sounds, 'playClick').mockImplementation(() => {});
    useDashboardStore.setState({
      activeTab: 'chat',
      agentSheetOpen: false,
      positions: [],
      overview: null,
      paperStats: null,
      riskState: null,
      marketQuotes: {},
      userRole: 'operator',
      fetchAll: vi.fn().mockResolvedValue(undefined),
      fetchUserRole: vi.fn().mockResolvedValue('operator'),
    });
  });

  afterEach(() => {
    globalThis.WebSocket = originalWebSocket;
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it('BreadcrumbBar switches 7 workspaces, sub-tabs, and falls back to Workspace I for unknown activeTab', () => {
    const { rerender } = render(<BreadcrumbBar />);
    expect(screen.getByText('WORKSPACE I')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /II\. Brief & Data/i }));
    expect(useDashboardStore.getState().activeTab).toBe('macro');
    expect(sounds.playClick).toHaveBeenCalledWith('typewriter');

    fireEvent.click(screen.getByRole('button', { name: /Trade Signals/i }));
    expect(useDashboardStore.getState().activeTab).toBe('trade_signals');

    fireEvent.click(screen.getByRole('button', { name: /VII\. System/i }));
    expect(useDashboardStore.getState().activeTab).toBe('sys_risk_monitor');

    act(() => {
      useDashboardStore.setState({ activeTab: 'nonexistent-tab' });
      rerender(<BreadcrumbBar />);
    });
    expect(screen.getByText('WORKSPACE I')).toBeInTheDocument();
  });

  it('GlobalStatusBar renders open position badge, toggles AgentChatPanel sheet, minimizes, and opens command palette', async () => {
    const onOpenCommandPalette = vi.fn();
    act(() => {
      useDashboardStore.setState({
        activeTab: 'unknown-tab',
        positions: [
          { ticket: 1, status: 'open' } as never,
          { ticket: 2, status: 'closed' } as never,
        ],
        agentSheetOpen: true,
      });
    });

    const { rerender } = render(<GlobalStatusBar onOpenCommandPalette={onOpenCommandPalette} />);
    expect(screen.getByText('1 OPEN POS')).toBeInTheDocument();
    expect(screen.getByText(/Monika Quantitative Research Desk/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /MINIMIZE \[ESC\]/i }));
    expect(useDashboardStore.getState().agentSheetOpen).toBe(false);

    fireEvent.click(screen.getByRole('button', { name: /Ask or Steer Monika/i }));
    expect(useDashboardStore.getState().agentSheetOpen).toBe(true);
    expect(sounds.playClick).toHaveBeenCalledWith('toggle');

    fireEvent.click(screen.getByRole('button', { name: 'Open Command Palette' }));
    expect(onOpenCommandPalette).toHaveBeenCalledTimes(1);

    act(() => {
      useDashboardStore.setState({ activeTab: 'chat', positions: [] });
      rerender(<GlobalStatusBar />);
    });
    expect(screen.queryByText(/OPEN POS/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Monika Quantitative Research Desk/i)).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Open Command Palette' })).not.toBeInTheDocument();
  });

  it('MobileNavDrawer handles closed state, Escape key, backdrop/button close, and tab selection with/without icons', () => {
    const onSelectTab = vi.fn();
    const onClose = vi.fn();
    const SampleIcon: React.FC<{ size?: number }> = () => <svg data-testid="nav-icon" />;
    const tabs = [
      { id: 'chat', label: 'Chat', icon: SampleIcon },
      { id: 'sys_risk_monitor', label: 'Risk Fortress' },
    ];

    const { rerender, container } = render(
      <MobileNavDrawer isOpen={false} activeTab="chat" tabs={tabs} onSelectTab={onSelectTab} onClose={onClose} />,
    );
    expect(container.firstChild).toBeNull();
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(onClose).not.toHaveBeenCalled();

    rerender(
      <MobileNavDrawer isOpen={true} activeTab="chat" tabs={tabs} onSelectTab={onSelectTab} onClose={onClose} />,
    );
    expect(screen.getByTestId('nav-icon')).toBeInTheDocument();

    fireEvent.keyDown(window, { key: 'Enter' });
    expect(onClose).not.toHaveBeenCalled();
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByText('MONIKA · CHAPTER VIEWS'));
    expect(onClose).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: 'Risk Fortress' }));
    expect(onSelectTab).toHaveBeenCalledWith('sys_risk_monitor');
    expect(onClose).toHaveBeenCalledTimes(2);

    fireEvent.click(screen.getByRole('button', { name: 'Close navigation menu' }));
    expect(onClose).toHaveBeenCalledTimes(3);

    fireEvent.click(screen.getByRole('dialog', { name: 'Navigation Menu' }));
    expect(onClose).toHaveBeenCalledTimes(4);
  });

  it('HeaderTelemetryStrip renders UNVERIFIED/equity/DD variants and DB engine states', () => {
    const { rerender } = render(
      <HeaderTelemetryStrip
        health={null}
        wsConnected={false}
        utcTimeStr="08:00:00"
        hasVerifiedEquity={false}
        displayedEquity={0}
        dailyPnl={0}
        dailyDrawdownPct={null}
      />,
    );
    expect(screen.getByText('EQ UNVERIFIED')).toBeInTheDocument();
    expect(screen.getByText('MT5 OFFLINE')).toBeInTheDocument();
    expect(screen.getByText('PGSQL')).toBeInTheDocument();

    rerender(
      <HeaderTelemetryStrip
        health={{ status: 'ok', mt5_connected: true, db_connected: true, db_engine: 'postgresql' } as never}
        wsConnected={true}
        utcTimeStr="08:00:01"
        hasVerifiedEquity={true}
        displayedEquity={12500.5}
        dailyPnl={120.25}
        dailyDrawdownPct={0.96}
      />,
    );
    expect(screen.getByText('EQ $12,500.50')).toBeInTheDocument();
    expect(screen.getByText('DD 0.96%')).toBeInTheDocument();
    expect(screen.getByText('MT5 SYNC')).toBeInTheDocument();

    rerender(
      <HeaderTelemetryStrip
        health={{ status: 'ok', mt5_connected: false, db_connected: true, db_engine: 'sqlite' } as never}
        wsConnected={false}
        utcTimeStr="08:00:02"
        hasVerifiedEquity={true}
        displayedEquity={-150}
        dailyPnl={-250}
        dailyDrawdownPct={null}
      />,
    );
    expect(screen.getByText('EQ -$150.00')).toBeInTheDocument();
    expect(screen.getByText('DD -$250.00')).toBeInTheDocument();
    expect(screen.getByText('SQLITE')).toBeInTheDocument();

    rerender(
      <HeaderTelemetryStrip
        health={{ status: 'ok', mt5_connected: true, db_connected: true, db_engine: 'mysql' } as never}
        wsConnected={true}
        utcTimeStr="08:00:03"
        hasVerifiedEquity={true}
        displayedEquity={10000}
        dailyPnl={0}
        dailyDrawdownPct={null}
      />,
    );
    expect(screen.getByText('DD +$0.00')).toBeInTheDocument();
    expect(screen.getByText('MYSQL')).toBeInTheDocument();

    rerender(
      <HeaderTelemetryStrip
        health={{ status: 'ok', mt5_connected: true, db_connected: true } as never}
        wsConnected={true}
        utcTimeStr="08:00:04"
        hasVerifiedEquity={true}
        displayedEquity={10000}
        dailyPnl={0}
        dailyDrawdownPct={0}
      />,
    );
    expect(screen.getByText('DB')).toBeInTheDocument();
  });
});
