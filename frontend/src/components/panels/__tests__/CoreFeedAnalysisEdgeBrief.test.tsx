import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ActivityFeed } from '../ActivityFeed';
import { AnalysisGrid } from '../AnalysisGrid';
import { EdgeMetricsPanel } from '../EdgeMetricsPanel';
import { MacroBriefPanel } from '../MacroBriefPanel';
import { useDashboardStore } from '../../../store/dashboardStore';
import { api } from '../../../lib/api';

describe('ActivityFeed, AnalysisGrid, EdgeMetricsPanel, and MacroBriefPanel 100% coverage', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    useDashboardStore.setState({
      activity: [],
      analyses: [],
      edgeMetrics: null,
      loading: false,
      setSelectedSymbol: vi.fn(),
    });
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('covers ActivityFeed loading, empty filtered, categories, JSON payloads, pause/resume freeze delta, and >200 records limit', () => {
    // Loading state
    useDashboardStore.setState({ loading: true, activity: [] });
    const { rerender, container } = render(<ActivityFeed />);
    expect(container.querySelectorAll('[style*="pulse"]').length).toBeGreaterThanOrEqual(4);

    // Empty all & empty category
    act(() => {
      useDashboardStore.setState({ loading: false, activity: [] });
    });
    rerender(<ActivityFeed />);
    expect(screen.getByText('No activity records archived.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'TRADING' }));
    expect(screen.getByText('No activity records archived for category "TRADING".')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'ALL' }));

    // Diverse records (>200 records + valid JSON w/ prefix, valid JSON w/o prefix, invalid JSON, empty desc, id:0 fallback, custom category)
    const manyItems = Array.from({ length: 205 }, (_, i) => ({
      id: i === 0 ? 0 : i + 1,
      timestamp: '2026-11-24T08:00:00Z',
      category:
        i === 0
          ? 'trading'
          : i === 1
            ? 'risk'
            : i === 2
              ? 'analysis'
              : i === 3
                ? 'custom_audit'
                : 'system',
      description:
        i === 0
          ? 'Order fill {"ticket":101}'
          : i === 1
            ? '{"risk_gate":"ok"}'
            : i === 2
              ? 'Broken {json: invalid}'
              : i === 3
                ? ''
                : `Event #${i}`,
      actor: 'monika',
    }));

    act(() => {
      useDashboardStore.setState({ activity: manyItems as never });
    });
    rerender(<ActivityFeed />);
    expect(screen.getByText('200 RECORDS (OF 205)')).toBeInTheDocument();
    expect(screen.getByText('Structured system payload')).toBeInTheDocument();

    // Toggle PAYLOAD / HIDE RAW on first JSON row
    const payloadBtns = screen.getAllByRole('button', { name: 'PAYLOAD' });
    fireEvent.click(payloadBtns[0]);
    expect(screen.getByRole('button', { name: 'HIDE RAW' })).toBeInTheDocument();
    expect(screen.getByText(/"ticket": 101/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'HIDE RAW' }));

    // Category filter -> trading only
    fireEvent.click(screen.getByRole('button', { name: 'TRADING' }));
    expect(screen.getByText('1 RECORDS')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'ALL' }));

    // Pause stream (shows LIVE initially, then +N when store receives new events) and resume
    fireEvent.click(screen.getByRole('button', { name: /Pause live telegraph stream/i }));
    expect(screen.getByText('STREAM FROZEN')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Resume live telegraph dispatches/i })).toHaveTextContent('RESUME (LIVE)');

    act(() => {
      useDashboardStore.setState({
        activity: [...manyItems, { id: 999, category: 'system', description: 'Live ping', actor: 'ws' }] as never,
      });
    });
    expect(screen.getByRole('button', { name: /Resume live telegraph dispatches/i })).toHaveTextContent('RESUME (+1)');

    fireEvent.click(screen.getByRole('button', { name: /Resume live telegraph dispatches/i }));
    expect(screen.queryByText('STREAM FROZEN')).not.toBeInTheDocument();
    expect(screen.getByText('200 RECORDS (OF 206)')).toBeInTheDocument();
  });

  it('covers AnalysisGrid loading, empty, deduplication comparator, stale badge, confidence/decision variants, expand thesis, and dossier modal', async () => {
    const setSelectedSymbolMock = vi.fn();
    vi.spyOn(api, 'decisionDossier').mockResolvedValue({
      analysis_id: 1,
      symbol: 'EURUSD',
      decision: 'buy',
      confidence: 85,
    } as never);

    // Loading state
    useDashboardStore.setState({ loading: true, analyses: [], setSelectedSymbol: setSelectedSymbolMock });
    const { rerender, container } = render(<AnalysisGrid />);
    expect(container.querySelectorAll('[style*="pulse"]').length).toBeGreaterThanOrEqual(6);

    // Empty state
    act(() => {
      useDashboardStore.setState({ loading: false, analyses: [] });
    });
    rerender(<AnalysisGrid />);
    expect(screen.getByText('— No market intelligence dispatches archived —')).toBeInTheDocument();

    const nowMs = Date.now();
    const recentIso = new Date(nowMs - 3600_000).toISOString();
    const olderIso = new Date(nowMs - 4 * 3600_000).toISOString();
    const staleIso = new Date(nowMs - 15 * 3600_000).toISOString();
    const longRationale = 'A'.repeat(95) + ' detailed thesis conclusion';

    act(() => {
      useDashboardStore.setState({
        analyses: [
          // EURUSD missing generated_at first -> replaced by recentIso; then olderIso kept behind recentIso
          {
            id: 1,
            symbol: 'EURUSD',
            decision: 'wait',
            confidence: null,
            rationale: null,
            generated_at: null,
          },
          {
            id: 2,
            symbol: 'EURUSD',
            decision: 'buy',
            confidence: 0.85,
            rationale: longRationale,
            stop_loss: 1.075,
            take_profit: 1.095,
            generated_at: recentIso,
          },
          {
            id: 3,
            symbol: 'EURUSD',
            decision: 'sell',
            confidence: 65,
            rationale: 'Short note',
            generated_at: olderIso,
          },
          // Newer exists -> compare against item missing generated_at (itemTime=0)
          {
            id: 4,
            symbol: 'XAUUSD',
            decision: 'avoid',
            confidence: 45,
            rationale: 'Chop regime',
            generated_at: staleIso,
          },
          {
            id: 5,
            symbol: 'XAUUSD',
            decision: undefined,
            confidence: 82,
            rationale: null,
            generated_at: undefined,
          },
          // Custom unknown decision fallback -> 'wait'
          {
            id: 6,
            symbol: 'GBPUSD',
            decision: 'unknown_signal',
            confidence: 70,
            rationale: 'Custom signal',
            generated_at: recentIso,
          },
        ] as never,
      });
    });
    rerender(<AnalysisGrid />);

    // Unique mode deduplicates to 3 symbols
    expect(screen.getByText('3 SYMBOLS ACTIVE')).toBeInTheDocument();
    expect(screen.getByText('STALE')).toBeInTheDocument();
    expect(screen.getByText('85%')).toBeInTheDocument();

    // Expand / collapse thesis without triggering card onClick
    fireEvent.click(screen.getByRole('button', { name: /▼ EXPAND THESIS/i }));
    expect(setSelectedSymbolMock).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: /▲ COLLAPSE/i }));

    // Open DecisionDossierModal from card WITH SL/TP and close
    const dossierBtns = screen.getAllByRole('button', { name: 'DOSSIER' });
    fireEvent.click(dossierBtns[0]);
    expect(setSelectedSymbolMock).not.toHaveBeenCalled();
    await waitFor(() => expect(api.decisionDossier).toHaveBeenCalledWith(2, undefined));
    await screen.findByText('DECISION AUDIT DOSSIER');
    fireEvent.click(screen.getByText('Close'));

    // Switch to ALL dispatches -> shows all 6, click card triggers setSelectedSymbol, click DOSSIER on card WITHOUT SL/TP
    fireEvent.click(screen.getByRole('button', { name: /ALL DISPATCHES \(6\)/i }));
    expect(screen.getByText('6 SYMBOLS ACTIVE')).toBeInTheDocument();
    expect(screen.getAllByText('No analytical rationale recorded.').length).toBeGreaterThanOrEqual(1);

    fireEvent.click(screen.getByText('Chop regime'));
    expect(setSelectedSymbolMock).toHaveBeenCalledWith('XAUUSD');

    const allDossierBtns = screen.getAllByRole('button', { name: 'DOSSIER' });
    fireEvent.click(allDossierBtns[allDossierBtns.length - 1]);
    await waitFor(() => expect(api.decisionDossier).toHaveBeenCalledWith(6, undefined));
    fireEvent.click(screen.getByText('Close'));

    // Switch back to unique mode
    fireEvent.click(screen.getByRole('button', { name: 'LATEST PER SYMBOL' }));
    expect(screen.getByText('3 SYMBOLS ACTIVE')).toBeInTheDocument();
  });

  it('covers EdgeMetricsPanel loading, null, alert banner, missing periods, insufficient data, profitable/loss windows', () => {
    useDashboardStore.setState({ loading: true, edgeMetrics: null });
    const { rerender, container } = render(<EdgeMetricsPanel />);
    expect(container.querySelectorAll('[style*="pulse"]').length).toBeGreaterThanOrEqual(1);

    act(() => {
      useDashboardStore.setState({ loading: false, edgeMetrics: null });
    });
    rerender(<EdgeMetricsPanel />);
    expect(screen.getByText('No edge metrics available.')).toBeInTheDocument();

    act(() => {
      useDashboardStore.setState({
        edgeMetrics: {
          alert: true,
          timestamp: '2026-11-24T08:00:00Z',
          edge_metrics: {
            '7d': {
              insufficient_data: false,
              is_profitable: true,
              win_rate_pct: 60,
              expectancy_per_trade_R: 0.45,
              avg_rr_achieved: 2.1,
              total_trades: 12,
              avg_holding_hours: 4.5,
            },
            '14d': {
              insufficient_data: false,
              is_profitable: false,
              win_rate_pct: 40,
              expectancy_per_trade_R: -0.25,
              avg_rr_achieved: 1.1,
              total_trades: 20,
              avg_holding_hours: 6.2,
            },
            // 30d intentionally missing -> empty window placeholder
          },
        } as never,
      });
    });
    rerender(<EdgeMetricsPanel />);
    expect(screen.getByText(/WARNING — NEGATIVE EXPECTANCY DEFICIT/i)).toBeInTheDocument();
    expect(screen.getByText('PROFITABLE EDGE')).toBeInTheDocument();
    expect(screen.getByText('NO EDGE')).toBeInTheDocument();
    expect(screen.getByText('— No closed trades archived for window 30d —')).toBeInTheDocument();

    // Insufficient data & mid-tier winRate (44..54%) + missing optional numbers
    act(() => {
      useDashboardStore.setState({
        edgeMetrics: {
          alert: false,
          timestamp: '2026-11-24T08:00:00Z',
          edge_metrics: {
            '7d': { insufficient_data: true },
            '14d': { insufficient_data: false, is_profitable: false, win_rate_pct: 48 },
          },
        } as never,
      });
    });
    rerender(<EdgeMetricsPanel />);
    expect(screen.getByText(/Insufficient data recorded/i)).toBeInTheDocument();
    expect(screen.getByText('48.0%')).toBeInTheDocument();
  });

  it('covers MacroBriefPanel null state, structured narrative + currency bias, and content_markdown fallback', () => {
    const { rerender } = render(<MacroBriefPanel brief={null} />);
    expect(screen.getByText('No daily brief generated yet.')).toBeInTheDocument();

    rerender(
      <MacroBriefPanel
        brief={{
          id: 1,
          generated_at: '2026-11-24T06:00:00Z',
          content_markdown: 'Markdown backup',
          structured: {
            macro_narrative: '**USD Bullish** on sticky inflation.',
            currency_bias: { USD: 'bullish', EUR: 'bearish', JPY: 'neutral' },
          },
        }}
      />,
    );
    expect(screen.getByText('Daily Quantitative Macro Synthesis')).toBeInTheDocument();
    expect(screen.getByText('CURRENCY BIAS MATRIX')).toBeInTheDocument();
    expect(screen.getByText('BULLISH')).toBeInTheDocument();

    // content_markdown fallback & omitted narrative/bias
    rerender(
      <MacroBriefPanel
        brief={{
          id: 2,
          generated_at: '2026-11-24T07:00:00Z',
          content_markdown: 'Fallback Markdown Body',
          structured: {},
        }}
      />,
    );
    expect(screen.getByText('Fallback Markdown Body')).toBeInTheDocument();
    expect(screen.queryByText('CURRENCY BIAS MATRIX')).not.toBeInTheDocument();
  });
});
