import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { BreadcrumbBar } from '../BreadcrumbBar';
import { GlobalStatusBar } from '../GlobalStatusBar';
import { MobileNavDrawer } from '../MobileNavDrawer';
import { HeaderTelemetryStrip } from '../header/HeaderTelemetryAndModals';
import { useDashboardStore } from '../../../store/dashboardStore';
import { sounds } from '../../../lib/soundEffects';

describe('Layout components coverage (BreadcrumbBar, GlobalStatusBar, MobileNavDrawer, HeaderTelemetryStrip)', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(sounds, 'playClick').mockImplementation(() => {});
    useDashboardStore.setState({
      activeTab: 'chat',
      positions: [],
      overview: null,
      paperStats: null,
      riskState: null,
      marketQuotes: {},
      isAuthenticated: true,
      fetchAll: vi.fn().mockResolvedValue(undefined),
      fetchAuthStatus: vi.fn().mockResolvedValue(undefined),
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('BreadcrumbBar renders slim sub-tabs without WORKSPACE banner, hides on single-tab workspaces, and falls back to Chat', () => {
    const { rerender, container } = render(<BreadcrumbBar />);
    expect(screen.queryByText(/WORKSPACE I/i)).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Chat' })).toHaveAttribute('aria-current', 'page');

    fireEvent.click(screen.getByRole('button', { name: 'Session History' }));
    expect(useDashboardStore.getState().activeTab).toBe('sessions');
    expect(sounds.playClick).toHaveBeenCalledWith('typewriter');

    // Single sub-tab workspace (Terminal) returns null
    act(() => {
      useDashboardStore.setState({ activeTab: 'trading_terminal' });
      rerender(<BreadcrumbBar />);
    });
    expect(container.firstChild).toBeNull();

    // Unknown activeTab falls back to Workspace I sub-tabs
    act(() => {
      useDashboardStore.setState({ activeTab: 'nonexistent-tab' });
      rerender(<BreadcrumbBar />);
    });
    expect(screen.getByRole('button', { name: 'Skills' })).toBeInTheDocument();
  });

  it('GlobalStatusBar renders floating bottom workspace dock, switches workspaces, and triggers Command Palette', () => {
    const onOpenCommandPalette = vi.fn();
    const { rerender } = render(<GlobalStatusBar onOpenCommandPalette={onOpenCommandPalette} />);

    const dockNav = screen.getByRole('navigation', { name: 'Workspace Navigation' });
    expect(dockNav).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Chat' })).toHaveAttribute('aria-current', 'page');

    fireEvent.click(screen.getByRole('button', { name: 'Brief & Data' }));
    expect(useDashboardStore.getState().activeTab).toBe('macro');
    expect(sounds.playClick).toHaveBeenCalledWith('typewriter');

    fireEvent.click(screen.getByRole('button', { name: 'System' }));
    expect(useDashboardStore.getState().activeTab).toBe('sys_risk_monitor');

    fireEvent.click(screen.getByRole('button', { name: 'Open Command Palette' }));
    expect(onOpenCommandPalette).toHaveBeenCalledTimes(1);

    // Unknown tab falls back cleanly & hides Command Palette button when callback omitted
    act(() => {
      useDashboardStore.setState({ activeTab: 'unknown-tab' });
      rerender(<GlobalStatusBar />);
    });
    expect(screen.getByRole('button', { name: 'Chat' })).toHaveAttribute('aria-current', 'page');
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

  it('HeaderTelemetryStrip renders equity without EQ, positions, floating PnL %, MT5 without Sync, DB engines, and clock tooltip', () => {
    const { rerender } = render(
      <HeaderTelemetryStrip
        health={null}
        wsConnected={false}
        clockTimeStr="08:00:00"
        clockTooltip="Timezone: UTC (Coordinated Universal Time)"
        hasVerifiedEquity={false}
        displayedEquity={0}
        openPositionsCount={0}
        floatingPnlUsd={0}
        floatingPnlPct={null}
      />,
    );
    expect(screen.getByText('UNVERIFIED')).toBeInTheDocument();
    expect(screen.queryByText(/EQ /)).not.toBeInTheDocument();
    expect(screen.getByText('0 POS')).toBeInTheDocument();
    expect(screen.getByText('MT5')).toBeInTheDocument();
    expect(screen.queryByText(/SYNC|OFFLINE/)).not.toBeInTheDocument();
    expect(screen.getByText('PGSQL')).toBeInTheDocument();
    expect(screen.getByText('08:00:00')).toHaveAttribute('data-tooltip', 'Timezone: UTC (Coordinated Universal Time)');

    rerender(
      <HeaderTelemetryStrip
        health={{ status: 'ok', mt5_connected: true, db_connected: true, db_engine: 'postgresql' } as never}
        wsConnected={true}
        clockTimeStr="08:00:01"
        clockTooltip="Timezone: UTC (Coordinated Universal Time)"
        hasVerifiedEquity={true}
        displayedEquity={12500.5}
        openPositionsCount={1}
        floatingPnlUsd={120.25}
        floatingPnlPct={0.96}
      />,
    );
    expect(screen.getByText('$12,500.50')).toBeInTheDocument();
    expect(screen.getByText('1 POS')).toHaveAttribute('data-tooltip', '1 Active Open Position');
    expect(screen.getByText('+0.96%')).toHaveAttribute('data-tooltip', 'Floating P&L: +$120.25 (+0.96%)');

    rerender(
      <HeaderTelemetryStrip
        health={{ status: 'ok', mt5_connected: false, db_connected: true, db_engine: 'sqlite' } as never}
        wsConnected={false}
        clockTimeStr="08:00:02"
        clockTooltip="Timezone: Local (Asia/Jakarta)"
        hasVerifiedEquity={true}
        displayedEquity={-150}
        openPositionsCount={2}
        floatingPnlUsd={-250}
        floatingPnlPct={-2.5}
      />,
    );
    expect(screen.getByText('-$150.00')).toBeInTheDocument();
    expect(screen.getByText('2 POS')).toHaveAttribute('data-tooltip', '2 Active Open Positions');
    expect(screen.getByText('-2.50%')).toHaveAttribute('data-tooltip', 'Floating P&L: -$250.00 (-2.50%)');
    expect(screen.getByText('SQLITE')).toBeInTheDocument();

    rerender(
      <HeaderTelemetryStrip
        health={{ status: 'ok', mt5_connected: true, db_connected: true, db_engine: 'mysql' } as never}
        wsConnected={true}
        clockTimeStr="08:00:03"
        clockTooltip="Timezone: UTC (Coordinated Universal Time)"
        hasVerifiedEquity={true}
        displayedEquity={10000}
        openPositionsCount={0}
        floatingPnlUsd={0}
        floatingPnlPct={-0.001}
      />,
    );
    expect(screen.getByText('0.00%')).toBeInTheDocument();
    expect(screen.getByText('MYSQL')).toBeInTheDocument();

    rerender(
      <HeaderTelemetryStrip
        health={{ status: 'ok', mt5_connected: true, db_connected: true } as never}
        wsConnected={true}
        clockTimeStr="08:00:04"
        clockTooltip="Timezone: UTC (Coordinated Universal Time)"
        hasVerifiedEquity={true}
        displayedEquity={10000}
        openPositionsCount={0}
        floatingPnlUsd={0}
        floatingPnlPct={0}
      />,
    );
    expect(screen.getByText('DB')).toBeInTheDocument();
  });
});
