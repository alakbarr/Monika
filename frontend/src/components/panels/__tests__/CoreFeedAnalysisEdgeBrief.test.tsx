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
    expect(screen.getByText('No market intelligence dispatches archived yet.')).toBeInTheDocument();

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
    expect(screen.getByText('3 symbols active')).toBeInTheDocument();
    expect(screen.getByText('STALE')).toBeInTheDocument();
    expect(screen.getByText('85%')).toBeInTheDocument();

    // Expand / collapse thesis without triggering card onClick
    fireEvent.click(screen.getByRole('button', { name: /Expand thesis/i }));
    expect(setSelectedSymbolMock).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: /Collapse thesis/i }));

    // Open DecisionDossierModal from card WITH SL/TP and close
    const dossierBtns = screen.getAllByRole('button', { name: 'Dossier' });
    fireEvent.click(dossierBtns[0]);
    expect(setSelectedSymbolMock).not.toHaveBeenCalled();
    await waitFor(() => expect(api.decisionDossier).toHaveBeenCalledWith(2, undefined));
    await screen.findByText('DECISION AUDIT DOSSIER');
    fireEvent.click(screen.getByText('Close'));

    // Switch to ALL dispatches -> shows all 6, click card triggers setSelectedSymbol, click Dossier on card WITHOUT SL/TP
    fireEvent.click(screen.getByRole('button', { name: /All Dispatches \(6\)/i }));
    expect(screen.getByText('6 symbols active')).toBeInTheDocument();
    expect(screen.getAllByText('No analytical rationale recorded.').length).toBeGreaterThanOrEqual(1);

    fireEvent.click(screen.getByText('Chop regime'));
    expect(setSelectedSymbolMock).toHaveBeenCalledWith('XAUUSD');

    const allDossierBtns = screen.getAllByRole('button', { name: 'Dossier' });
    fireEvent.click(allDossierBtns[allDossierBtns.length - 1]);
    await waitFor(() => expect(api.decisionDossier).toHaveBeenCalledWith(6, undefined));
    fireEvent.click(screen.getByText('Close'));

    // Switch back to unique mode
    fireEvent.click(screen.getByRole('button', { name: 'Latest per Symbol' }));
    expect(screen.getByText('3 symbols active')).toBeInTheDocument();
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
    expect(screen.getByText('Profitable Edge')).toBeInTheDocument();
    expect(screen.getByText('No Edge')).toBeInTheDocument();
    expect(screen.getByText('No closed trades archived for 30d.')).toBeInTheDocument();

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

  it('covers MacroBriefPanel null state, structured narrative + currency bias, and content_markdown fallback', async () => {
    const refreshMock = vi.fn();
    useDashboardStore.setState({
      briefHistory: [],
      briefRefreshing: false,
      isAuthenticated: false,
      refreshBrief: refreshMock,
    });
    const { rerender } = render(<MacroBriefPanel brief={null} />);
    expect(screen.getByText('No daily brief generated yet.')).toBeInTheDocument();

    // Authenticated null state renders Generate button + failed refresh notice
    refreshMock.mockResolvedValueOnce(null);
    useDashboardStore.setState({ isAuthenticated: true, briefRefreshing: false });
    rerender(<MacroBriefPanel brief={null} />);
    fireEvent.click(screen.getByText('Generate Global Brief'));
    await waitFor(() => {
      expect(refreshMock).toHaveBeenCalledTimes(1);
    });

    // Null state while refreshing shows disabled Refreshing Brief...
    useDashboardStore.setState({ isAuthenticated: true, briefRefreshing: true });
    rerender(<MacroBriefPanel brief={null} />);
    expect(screen.getByText('Refreshing Brief...')).toBeDisabled();

    const richBrief = {
      id: 1,
      generated_at: '2026-11-24T06:00:00Z',
      valid_until: '2026-11-24T14:00:00Z',
      content_markdown: 'Full Institutional Memo Body',
      confidence: 0.82,
      risk_sentiment: 'risk-off',
      debate_bull_thesis: 'Fed cuts supporting Gold',
      debate_bear_thesis: 'Yields rising on fiscal deficit',
      debate_winner: 'bull',
      structured: {
        macro_narrative: '**USD Bullish** on sticky inflation.',
        yield_curve_regime: 'bear_steepener',
        systemic_liquidity_trend: 'contracting',
        currency_bias: { USD: 'bullish', EUR: 'bearish', JPY: 'neutral' },
        currency_confidence: { USD: 0.8, EUR: 72 },
        currency_invalidation: { USD: 'DXY below 101.5' },
        per_asset_macro_matrix: {
          US500: {
            directional_bias: 'bullish',
            structural_driver: 'Earnings expansion',
            tactical_catalyst: 'ISM rebound',
            invalidation_level: '5800',
          },
          XAUUSD: { bias: 'neutral' },
          INVALID_ENTRY: 'ignore' as never,
        },
        council_macro_pillars: {
          Indices: {
            macro_regime: 'RISK_ON',
            macro_tailwind_score: 3,
            macro_risk_score: 0,
            allowed_tw_tags: ['TW_EQUITY_RISK_ON'],
            vix_spot: 15.2,
          },
          Metals: {
            macro_regime: 'RISK_OFF',
            macro_tailwind_score: 0,
            macro_risk_score: 2,
            allowed_rk_tags: ['RK_USD_SURGE'],
          },
          Energy: { vix_spot: 'N/A' },
          BadPillar: 'skip' as never,
        },
        timesfm_pillar_matrix: {
          US500: { expected_range: 45.2, quantile_skew: 0.25, volatility_expansion_ratio: 1.1 },
          XAUUSD: { expected_range: 20.1, quantile_skew: -0.22, volatility_expansion_ratio: 0.9 },
          BTCUSD: { quantile_skew: 0.01 },
          EURJPY: { expected_range: null, quantile_skew: null, volatility_expansion_ratio: null },
          BadTfm: 'skip' as never,
        },
        key_drivers: [
          { title: 'Treasury curve steepening' },
          { driver: 'Yield spread widening' },
          { summary: 'Gold physical demand surge' },
          { raw_only: true },
          'BoJ policy normalization',
        ],
        priced_in_assessment: { dominant_driver: 'Fed Hold', priced_in_score: 4, sell_the_news_risk: 'low' },
        strongest_counter_thesis: 'Sharp NFP miss breaks USD support.',
        key_upcoming_risks: [
          { event: 'US CPI Release', impact: 'high', time: '2026-11-24 13:30 UTC' },
          { title: 'BoE Minutes', date: '2026-11-25' },
          { name: 'RBA Governor Speech', currency: 'AUD' },
          { event: 'FOMC Rate Decision', impact: 'high' },
          { custom: 'Misc Event' },
          'ECB Speech',
        ],
      },
    };
    const archiveBrief = {
      id: 99,
      generated_at: '2026-11-24T01:00:00Z',
      content_markdown: 'Archived Institutional Brief 99',
      risk_sentiment: null,
      confidence: null,
      structured: {
        yield_curve_regime: 'bull_steepener',
        priced_in_assessment: {},
        per_asset_macro_matrix: { INVALID_ONLY: 'skip' as never, DE30: {} },
      },
    };

    useDashboardStore.setState({
      isAuthenticated: true,
      briefRefreshing: false,
      briefHistory: [richBrief, archiveBrief],
    });

    rerender(<MacroBriefPanel brief={richBrief} />);
    expect(screen.getByText('Executive Macro Synthesis')).toBeInTheDocument();
    expect(screen.getByText('Currency Bias Matrix')).toBeInTheDocument();
    expect(screen.getAllByText('BULLISH').length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText('5-Pillar Council Macro Regime')).toBeInTheDocument();
    expect(screen.getByText('TimesFM 3.0 Neural H1 Volatility & Quantile Skew')).toBeInTheDocument();
    expect(screen.getByText('Per-Asset Institutional Matrix')).toBeInTheDocument();

    // Switch to Full Dossier Memo tab and back to Overview
    fireEvent.click(screen.getByRole('tab', { name: 'Full Dossier Memo' }));
    expect(screen.getByText('Institutional Global Macro Memo')).toBeInTheDocument();
    expect(screen.getByText('Full Institutional Memo Body')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('tab', { name: 'Overview' }));

    // Admin refresh triggers status message (both fallback status and message variants)
    refreshMock.mockResolvedValueOnce({ status: 'skipped' });
    fireEvent.click(screen.getByRole('button', { name: 'Refresh Global Brief' }));
    await waitFor(() => {
      expect(screen.getByText('Refresh status: skipped')).toBeInTheDocument();
    });

    refreshMock.mockResolvedValueOnce({ status: 'success', message: 'Global Brief updated.' });
    fireEvent.click(screen.getByRole('button', { name: 'Refresh Global Brief' }));
    await waitFor(() => {
      expect(screen.getByText('Global Brief updated.')).toBeInTheDocument();
    });

    refreshMock.mockResolvedValueOnce(null);
    fireEvent.click(screen.getByRole('button', { name: 'Refresh Global Brief' }));
    await waitFor(() => {
      expect(screen.getByText('Brief refresh request failed.')).toBeInTheDocument();
    });

    // Archive dropdown selects brief #99
    fireEvent.change(screen.getByLabelText('Brief archive history'), { target: { value: '99' } });
    expect(screen.getByText('Archived Institutional Brief 99')).toBeInTheDocument();

    useDashboardStore.setState({ briefRefreshing: true });
    rerender(
      <MacroBriefPanel
        brief={{
          id: 99,
          generated_at: '2026-11-24T01:00:00Z',
          content_markdown: 'Archived Institutional Brief 99',
          risk_sentiment: 'risk-on',
          structured: {},
        }}
      />,
    );
    expect(screen.getByRole('button', { name: 'Refresh Global Brief' })).toBeDisabled();

    // Percentage > 1 confidence + risk-on sentiment + nullish yield_curve/liquidity fallbacks
    useDashboardStore.setState({ briefHistory: [], briefRefreshing: false, isAuthenticated: false });
    rerender(
      <MacroBriefPanel
        brief={{
          id: 4,
          generated_at: '2026-11-24T06:30:00Z',
          content_markdown: 'Risk-on brief',
          confidence: 72,
          risk_sentiment: 'risk-on',
          structured: {},
        }}
      />,
    );
    expect(screen.getByText('72%')).toBeInTheDocument();

    rerender(
      <MacroBriefPanel
        brief={{
          id: 3,
          generated_at: '2026-11-24T06:30:00Z',
          content_markdown: 'Mid-day update',
          confidence: 68,
          risk_sentiment: 'mixed',
          structured: {},
        }}
      />,
    );
    expect(screen.getByText('68%')).toBeInTheDocument();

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
    expect(screen.queryByText('Currency Bias Matrix')).not.toBeInTheDocument();

    rerender(
      <MacroBriefPanel
        brief={{
          id: 3,
          generated_at: '2026-11-24T08:00:00Z',
          content_markdown: '',
          structured: {
            currency_bias: { EUR: 'bearish' },
            invalidation_conditions: { EUR: 'EURUSD H4 close above 1.1150' },
          },
        }}
      />,
    );
    expect(screen.getByText('Invalidation: EURUSD H4 close above 1.1150')).toBeInTheDocument();
  });
});
