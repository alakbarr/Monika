import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { BreadcrumbBar } from '../BreadcrumbBar';
import { GlobalStatusBar } from '../GlobalStatusBar';
import { MobileNavDrawer } from '../MobileNavDrawer';
import { OverviewDeskView } from '../OverviewDeskView';
import { HeaderTelemetryStrip } from '../header/HeaderTelemetryAndModals';
import { useDashboardStore } from '../../../store/dashboardStore';
import { sounds } from '../../../lib/soundEffects';
import { api } from '../../../lib/api';

const { mockCreateChart, mockSeriesSetData } = vi.hoisted(() => {
  const seriesSetData = vi.fn();
  const addSeries = vi.fn(() => ({
    setData: seriesSetData,
    update: vi.fn(),
    createPriceLine: vi.fn(() => ({})),
    removePriceLine: vi.fn(),
  }));
  const createChart = vi.fn(() => ({
    addSeries,
    panes: () => [{ setStretchFactor: vi.fn() }],
    timeScale: () => ({
      getVisibleLogicalRange: () => null,
      setVisibleLogicalRange: vi.fn(),
      fitContent: vi.fn(),
    }),
    subscribeCrosshairMove: vi.fn(),
    unsubscribeCrosshairMove: vi.fn(),
    applyOptions: vi.fn(),
    remove: vi.fn(),
  }));
  return { mockCreateChart: createChart, mockSeriesSetData: seriesSetData };
});

vi.mock('lightweight-charts', () => ({
  createChart: mockCreateChart,
  ColorType: { Solid: 'solid' },
  CrosshairMode: { Normal: 0 },
  CandlestickSeries: 'CandlestickSeries',
  LineSeries: 'LineSeries',
  HistogramSeries: 'HistogramSeries',
  createSeriesMarkers: vi.fn(),
}));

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

describe('Layout components coverage (BreadcrumbBar, GlobalStatusBar, MobileNavDrawer, OverviewDeskView)', () => {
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
      activeTab: 'overview',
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

  it('BreadcrumbBar switches chapters, sub-tabs, and falls back to Chapter I for unknown activeTab', () => {
    const { rerender } = render(<BreadcrumbBar />);
    expect(screen.getByText('CHAPTER I')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /III\. Risk/i }));
    expect(useDashboardStore.getState().activeTab).toBe('risk');
    expect(sounds.playClick).toHaveBeenCalledWith('typewriter');

    fireEvent.click(screen.getByRole('button', { name: /Graduation & Attribution/i }));
    expect(useDashboardStore.getState().activeTab).toBe('performance');

    act(() => {
      useDashboardStore.setState({ activeTab: 'nonexistent-tab' });
      rerender(<BreadcrumbBar />);
    });
    expect(screen.getByText('CHAPTER I')).toBeInTheDocument();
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
      { id: 'overview', label: 'Capital Overview', icon: SampleIcon },
      { id: 'risk', label: 'Risk Ledger' },
    ];

    const { rerender, container } = render(
      <MobileNavDrawer isOpen={false} activeTab="overview" tabs={tabs} onSelectTab={onSelectTab} onClose={onClose} />,
    );
    expect(container.firstChild).toBeNull();
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(onClose).not.toHaveBeenCalled();

    rerender(
      <MobileNavDrawer isOpen={true} activeTab="overview" tabs={tabs} onSelectTab={onSelectTab} onClose={onClose} />,
    );
    expect(screen.getByTestId('nav-icon')).toBeInTheDocument();

    fireEvent.keyDown(window, { key: 'Enter' });
    expect(onClose).not.toHaveBeenCalled();
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByText('MONIKA · CHAPTER VIEWS'));
    expect(onClose).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: 'Risk Ledger' }));
    expect(onSelectTab).toHaveBeenCalledWith('risk');
    expect(onClose).toHaveBeenCalledTimes(2);

    fireEvent.click(screen.getByRole('button', { name: 'Close navigation menu' }));
    expect(onClose).toHaveBeenCalledTimes(3);

    fireEvent.click(screen.getByRole('dialog', { name: 'Navigation Menu' }));
    expect(onClose).toHaveBeenCalledTimes(4);
  });

  it('OverviewDeskView renders BUY/SELL/HOLD/null dispatches, macro markdown variants, and lazy CandlestickChart', async () => {
    vi.spyOn(api, 'marketChartWorkspace').mockResolvedValue({
      symbol: 'EURUSD',
      timeframe: 'H4',
      candles: [{ time: 1700000000, open: 1.08, high: 1.09, low: 1.07, close: 1.085, volume: 100 }],
      indicator_series: {},
    } as never);

    const onToggleSmcChart = vi.fn();
    const onOpenDossier = vi.fn();
    const onOpenBriefTab = vi.fn();

    const { rerender } = render(
      <OverviewDeskView
        brief={null}
        latestDispatch={null}
        selectedSymbol=""
        showSmcChart={false}
        onToggleSmcChart={onToggleSmcChart}
        onOpenDossier={onOpenDossier}
        onOpenBriefTab={onOpenBriefTab}
      />,
    );
    expect(screen.getByText(/No intelligence dispatch archived yet/i)).toBeInTheDocument();

    const fullMarkdown = [
      'Intro text### Monetary Policy Global markets stabilized.',
      '# Main Desk Note',
      '## Yield Regime',
      '### Core Drivers',
      '#### Tactical Summary',
      'Body **bold alpha** and *italic beta*.',
      '- Bullet one',
      '1. Numbered step',
      '> Policy quote line',
    ].join('\n\n');

    rerender(
      <OverviewDeskView
        brief={{
          content_markdown: fullMarkdown,
          structured: {
            risk_sentiment: 'risk-off',
            yield_curve_regime: 'bull_steepening',
            systemic_liquidity_trend: 'expanding',
            key_data_points_used: { vix_close: 19.4 },
            macro_narrative: fullMarkdown,
          },
        } as never}
        latestDispatch={{
          symbol: 'EURUSD',
          decision: 'BUY',
          confidence: 0.86,
          rationale: 'Liquidity sweep complete.',
        } as never}
        selectedSymbol="EURUSD"
        showSmcChart={true}
        onToggleSmcChart={onToggleSmcChart}
        onOpenDossier={onOpenDossier}
        onOpenBriefTab={onOpenBriefTab}
      />,
    );

    await waitFor(() => {
      expect(mockSeriesSetData).toHaveBeenCalled();
    }, { timeout: 5000 });
    expect(screen.getByText(/Institutional Accumulation & Bullish Confluence/i)).toBeInTheDocument();
    expect(screen.getByText('86%')).toBeInTheDocument();
    expect(screen.getByText('SENTIMENT: RISK-OFF')).toBeInTheDocument();
    expect(screen.getByText('CURVE: BULL STEEPENING')).toBeInTheDocument();
    expect(screen.getByText('LIQUIDITY: EXPANDING')).toBeInTheDocument();
    expect(screen.getByText('VIX REF: 19.4')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /OPEN DOSSIER/i }));
    expect(onOpenDossier).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: /FULL BRIEF/i }));
    expect(onOpenBriefTab).toHaveBeenCalledWith('brief');

    rerender(
      <OverviewDeskView
        brief={{
          content_markdown: 'Fallback markdown body',
          structured: { risk_sentiment: 'risk-on' },
        } as never}
        latestDispatch={{
          symbol: 'GBPUSD',
          decision: 'SELL',
          confidence: 74,
          rationale: '',
        } as never}
        selectedSymbol=""
        showSmcChart={true}
        onToggleSmcChart={onToggleSmcChart}
        onOpenDossier={onOpenDossier}
        onOpenBriefTab={onOpenBriefTab}
      />,
    );
    expect(screen.getByText(/Distribution Supply Zone & Downside Asymmetry/i)).toBeInTheDocument();
    expect(screen.getByText('74%')).toBeInTheDocument();
    expect(screen.getByText('SENTIMENT: RISK-ON')).toBeInTheDocument();

    rerender(
      <OverviewDeskView
        brief={{
          structured: { risk_sentiment: 'neutral', macro_narrative: '' },
        } as never}
        latestDispatch={{
          symbol: 'XAUUSD',
          decision: 'hold-custom' as never,
          confidence: null,
        } as never}
        selectedSymbol="XAUUSD"
        showSmcChart={false}
        onToggleSmcChart={onToggleSmcChart}
        onOpenDossier={onOpenDossier}
        onOpenBriefTab={onOpenBriefTab}
      />,
    );
    expect(screen.getByText(/Equilibrium Consolidation & Patience Protocol/i)).toBeInTheDocument();
    expect(screen.getByText('HOLD-CUSTOM')).toBeInTheDocument();
    expect(screen.getByText('SENTIMENT: NEUTRAL')).toBeInTheDocument();

    rerender(
      <OverviewDeskView
        brief={{ structured: { risk_sentiment: undefined } } as never}
        latestDispatch={{ symbol: 'USDJPY', decision: undefined as never } as never}
        selectedSymbol=""
        showSmcChart={false}
        onToggleSmcChart={onToggleSmcChart}
        onOpenDossier={onOpenDossier}
        onOpenBriefTab={onOpenBriefTab}
      />,
    );
    expect(screen.getByText('WAIT')).toBeInTheDocument();

    rerender(
      <OverviewDeskView
        brief={{ structured: { macro_narrative: 'Structured body without tags.' } } as never}
        latestDispatch={null}
        selectedSymbol="EURUSD"
        showSmcChart={false}
        onToggleSmcChart={onToggleSmcChart}
        onOpenDossier={onOpenDossier}
        onOpenBriefTab={onOpenBriefTab}
      />,
    );
    expect(screen.getByText('Structured body without tags.')).toBeInTheDocument();

    rerender(
      <OverviewDeskView
        brief={{ structured: { systemic_liquidity_trend: 'contracting' } } as never}
        latestDispatch={null}
        selectedSymbol="EURUSD"
        showSmcChart={false}
        onToggleSmcChart={onToggleSmcChart}
        onOpenDossier={onOpenDossier}
        onOpenBriefTab={onOpenBriefTab}
      />,
    );
    expect(screen.getByText('LIQUIDITY: CONTRACTING')).toBeInTheDocument();

    rerender(
      <OverviewDeskView
        brief={{ structured: { key_data_points_used: { vix_close: 22.1 } } } as never}
        latestDispatch={null}
        selectedSymbol="EURUSD"
        showSmcChart={false}
        onToggleSmcChart={onToggleSmcChart}
        onOpenDossier={onOpenDossier}
        onOpenBriefTab={onOpenBriefTab}
      />,
    );
    expect(screen.getByText('VIX REF: 22.1')).toBeInTheDocument();
  });

  it('HeaderTelemetryStrip renders offline, sqlite, postgres, custom engine, and connected DB states', () => {
    const { rerender } = render(<HeaderTelemetryStrip health={null} wsConnected={false} utcTimeStr="08:00:00" />);
    expect(screen.getByText('MT5 OFFLINE')).toBeInTheDocument();
    expect(screen.getByText('PGSQL')).toBeInTheDocument();

    rerender(
      <HeaderTelemetryStrip
        health={{ status: 'ok', mt5_connected: true, db_connected: true, db_engine: 'postgresql' } as never}
        wsConnected={true}
        utcTimeStr="08:00:01"
      />,
    );
    expect(screen.getByText('MT5 SYNC')).toBeInTheDocument();
    expect(screen.getByText('PGSQL')).toBeInTheDocument();

    rerender(
      <HeaderTelemetryStrip
        health={{ status: 'ok', mt5_connected: false, db_connected: true, db_engine: 'sqlite' } as never}
        wsConnected={false}
        utcTimeStr="08:00:02"
      />,
    );
    expect(screen.getByText('SQLITE')).toBeInTheDocument();

    rerender(
      <HeaderTelemetryStrip
        health={{ status: 'ok', mt5_connected: true, db_connected: true, db_engine: 'mysql' } as never}
        wsConnected={true}
        utcTimeStr="08:00:03"
      />,
    );
    expect(screen.getByText('MYSQL')).toBeInTheDocument();

    rerender(
      <HeaderTelemetryStrip
        health={{ status: 'ok', mt5_connected: true, db_connected: true } as never}
        wsConnected={true}
        utcTimeStr="08:00:04"
      />,
    );
    expect(screen.getByText('DB')).toBeInTheDocument();
  });
});
