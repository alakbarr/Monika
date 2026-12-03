import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { api } from '../../../lib/api';
import { useDashboardStore } from '../../../store/dashboardStore';
import { AssetAnalysisWorkspace } from '../brief_data/AssetAnalysisWorkspace';
import { CalendarCotWorkspace } from '../brief_data/CalendarCotWorkspace';
import { FedWatchWorkspace } from '../brief_data/FedWatchWorkspace';
import { NewsFeedWorkspace } from '../brief_data/NewsFeedWorkspace';
import { SentimentWorkspace } from '../brief_data/SentimentWorkspace';
import { TradeSignalWorkspace } from '../brief_data/TradeSignalWorkspace';
import { TwitterFeedWorkspace } from '../brief_data/TwitterFeedWorkspace';
import { VixWorkspace } from '../brief_data/VixWorkspace';

describe('Fase 3 Brief & Data Hub workspaces 100% V8 coverage', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    useDashboardStore.setState({
      selectedSymbol: 'EURUSD',
      userRole: 'admin',
      vixHistory: [{ date: '2026-12-04', close: 17.4 }],
      marketQuotes: {
        EURUSD: { bid: 1.085, ask: 1.0852, changePct: 0.25 },
      },
      brief: null,
      analyses: [],
      loading: false,
    });
  });

  it('covers AssetAnalysisWorkspace symbol switch and TechnicalSmcCard', async () => {
    const indSpy = vi.spyOn(api, 'marketIndicators').mockResolvedValue({ symbol: 'EURUSD', timeframe: 'H1', indicators: {} } as never);
    vi.spyOn(api, 'marketStructure').mockResolvedValue({ symbol: 'EURUSD', timeframe: 'H4', order_blocks: [], structure_breaks: [], fair_value_gaps: [] } as never);
    vi.spyOn(api, 'debateOutcomes').mockResolvedValue({ total: 0, items: [] });

    render(<AssetAnalysisWorkspace />);
    await waitFor(() => expect(indSpy).toHaveBeenCalledWith('EURUSD', 'H1'));

    fireEvent.click(screen.getByRole('button', { name: 'XAUUSD' }));
    await waitFor(() => expect(indSpy).toHaveBeenCalledWith('XAUUSD', 'H1'));
  });

  it('covers TradeSignalWorkspace buckets, filter, dossier open, and error fallback', async () => {
    vi.spyOn(api, 'mt5Signals').mockResolvedValue({ total: 0, executed_count: 0, items: [] });
    vi.spyOn(api, 'triggers').mockResolvedValue({ total: 0, items: [] });
    vi.spyOn(api, 'orders').mockResolvedValue([]);
    vi.spyOn(api, 'decisionDossier').mockResolvedValue({ symbol: 'EURUSD', decision: 'buy', confidence: 85 } as never);

    const uniSpy = vi
      .spyOn(api, 'unifiedSignals')
      .mockResolvedValueOnce({
        ai_signals: [
          {
            dossier_id: 11,
            symbol: 'EURUSD',
            signal_category: 'ai',
            signal_subtype: 'ai_confluence',
            decision: 'buy',
            confidence: 0.85,
            execution_status: 'executed',
          },
          {
            dossier_id: 12,
            symbol: 'USDJPY',
            signal_category: 'ai',
            signal_subtype: 'macro_regime_council',
            decision: 'avoid',
            confidence: 70,
            execution_status: 'rejected',
          },
        ],
        quant_signals: [
          {
            dossier_id: 21,
            symbol: 'XAUUSD',
            signal_category: 'quant',
            signal_subtype: 'tsm_momentum',
            decision: 'wait',
            confidence: null,
            source_strategy_id: 'tsm_momentum',
            arbitration_reason: 'incubating_held',
            execution_status: 'held',
          },
        ],
        concordant_signals: [
          {
            dossier_id: 31,
            symbol: 'GBPUSD',
            signal_category: 'concordant',
            signal_subtype: 'smc_fvg',
            decision: 'sell',
            confidence: 0.9,
            execution_status: null,
          },
        ],
        summary: {
          ai_total: 2,
          quant_total: 1,
          concordant_total: 1,
          quant_suppressed_or_held: 1,
          mt5_executed_total: 1,
          standalone_mt5_count: 0,
        },
      })
      .mockRejectedValueOnce(new Error('Signals unavailable'));

    render(<TradeSignalWorkspace />);
    await waitFor(() => expect(screen.getByText('incubating_held')).toBeInTheDocument());

    fireEvent.click(screen.getByRole('button', { name: /AI COUNCIL & LLM/i }));
    expect(screen.queryByText('incubating_held')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /QUANT & HELD/i }));
    expect(screen.getByText('incubating_held')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /CONCORDANT/i }));
    expect(screen.getByText('DOSSIER #31')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'DOSSIER #31' }));
    await waitFor(() => expect(screen.getAllByRole('button', { name: /close/i }).length).toBeGreaterThanOrEqual(1));
    fireEvent.click(screen.getAllByRole('button', { name: /close/i })[0]);

    fireEvent.change(screen.getByLabelText('Filter unified signals by symbol'), { target: { value: 'XAUUSD' } });
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(/Signals unavailable/i));

    uniSpy.mockResolvedValueOnce({
      ai_signals: [],
      quant_signals: [],
      concordant_signals: [],
      summary: {
        ai_total: 0,
        quant_total: 0,
        concordant_total: 0,
        quant_suppressed_or_held: 0,
        mt5_executed_total: 0,
        standalone_mt5_count: 0,
      },
    });
    fireEvent.click(screen.getAllByRole('button', { name: 'REFRESH' })[0]);
    await waitFor(() => expect(screen.getByText(/No AI or Quant signal evaluations recorded/i)).toBeInTheDocument());
    expect(uniSpy).toHaveBeenCalledTimes(3);
  });

  it('covers NewsFeedWorkspace filters, pagination, reader drawer, live fetch statuses, and errors', async () => {
    const bulkItems = Array.from({ length: 25 }, (_, i) => ({
      id: i + 1,
      source: i === 0 ? 'RSS (Reuters)' : i === 2 ? '' : 'RSS (FXStreet)',
      title: `Headline ${i + 1}`,
      summary: i === 0 ? 'Initial snippet' : null,
      full_content: i === 1 ? 'Full article stored' : null,
      has_full_content: i === 1,
      url: i === 0 ? 'https://example.com/1' : null,
      impact: i === 0 ? 'BREAKING' : i === 2 ? null : 'LOW',
      currency_tags: i === 0 ? 'USD' : null,
      published_at: i === 0 ? '2026-12-04T01:00:00Z' : null,
      fetched_at: '2026-12-04T02:00:00Z',
    }));

    const feedSpy = vi
      .spyOn(api, 'newsFeed')
      .mockResolvedValueOnce({
        items: bulkItems,
        total: 30,
        limit: 25,
        offset: 0,
        sources: ['RSS (Reuters)', 'RSS (FXStreet)'],
      })
      .mockResolvedValueOnce({ items: [], total: 0, limit: 25, offset: 0, sources: [] })
      .mockRejectedValueOnce(new Error('News down'))
      .mockResolvedValue({ items: [bulkItems[2]], total: 30, limit: 25, offset: 0, sources: ['RSS (Reuters)'] });

    const fetchFullSpy = vi
      .spyOn(api, 'fetchNewsFull')
      .mockResolvedValueOnce({
        news_id: 3,
        status: 'error',
        full_content: null,
        detail: null,
        cached: false,
      })
      .mockResolvedValueOnce({
        news_id: 1,
        status: 'ok',
        full_content: 'Fetched full article body from reader',
        title: 'Headline 1',
        engine: 'http',
        detail: 'Cached',
        cached: false,
      })
      .mockResolvedValueOnce({
        news_id: 1,
        status: 'paywalled',
        full_content: 'Fetched full article body from reader',
        detail: 'Paywall active',
        cached: false,
      })
      .mockRejectedValueOnce(new Error('Rate limited'))
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            setTimeout(
              () =>
                resolve({
                  news_id: 1,
                  status: 'ok',
                  full_content: 'Delayed body after modal closed',
                  detail: 'Cached',
                  cached: false,
                }),
              10,
            );
          }),
      );

    render(<NewsFeedWorkspace />);
    await waitFor(() => expect(screen.getByText('Headline 1')).toBeInTheDocument());

    // Open item without source or summary or full_content first, trigger 'error' status without detail or body
    fireEvent.click(screen.getAllByRole('button', { name: /Baca Artikel Penuh/i })[2]);
    expect(screen.getByText(/No text body cached yet/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Fetch Full Article Live/i }));
    await waitFor(() => expect(screen.getByText('ERROR')).toBeInTheDocument());
    fireEvent.click(screen.getByLabelText('Close article reader'));

    fireEvent.click(screen.getAllByRole('button', { name: /Baca Artikel Penuh/i })[0]);
    expect(screen.getByRole('dialog', { name: 'Full Article Reader' })).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Fetch Full Article Live/i }));
    await waitFor(() => expect(screen.getByText('Fetched full article body from reader')).toBeInTheDocument());

    fireEvent.click(screen.getByRole('button', { name: /Re-fetch Live Body/i }));
    await waitFor(() => expect(screen.getByText('PAYWALLED')).toBeInTheDocument());

    fireEvent.click(screen.getByRole('button', { name: /Re-fetch Live Body/i }));
    await waitFor(() => expect(screen.getByText('Rate limited')).toBeInTheDocument());

    // Trigger fetch while open, then close reader before promise settles to hit prev === null branch
    fireEvent.click(screen.getByRole('button', { name: /Re-fetch Live Body/i }));
    expect(fetchFullSpy).toHaveBeenCalledTimes(5);

    fireEvent.click(screen.getByLabelText('Close article reader'));
    expect(screen.queryByRole('dialog', { name: 'Full Article Reader' })).not.toBeInTheDocument();
    await new Promise((r) => setTimeout(r, 30));

    fireEvent.click(screen.getByRole('button', { name: 'NEXT PAGE' }));
    await waitFor(() => expect(screen.getByText(/No RSS or news feed items/i)).toBeInTheDocument());

    fireEvent.change(screen.getByLabelText('Search news headlines'), { target: { value: 'fed' } });
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(/News down/i));

    fireEvent.change(screen.getByLabelText('Filter news by impact'), { target: { value: 'HIGH' } });
    fireEvent.change(screen.getByLabelText('Filter news by currency'), { target: { value: 'USD' } });
    fireEvent.click(screen.getByLabelText(/RSS Only/i));
    await waitFor(() => expect(screen.getByText('Headline 3')).toBeInTheDocument());
    fireEvent.change(screen.getByLabelText('Filter news by source'), { target: { value: 'RSS (Reuters)' } });
    await waitFor(() => expect(screen.getByText('Headline 3')).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: 'REFRESH' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'NEXT PAGE' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: 'NEXT PAGE' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'PREV PAGE' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: 'PREV PAGE' }));
    await waitFor(() => expect(screen.getByText('Headline 3')).toBeInTheDocument());
    feedSpy.mockResolvedValueOnce({ items: [], total: undefined as never, limit: 25, offset: 0, sources: [] });
    fireEvent.click(screen.getByRole('button', { name: 'REFRESH' }));
    await waitFor(() => expect(screen.getByText(/INSTITUTIONAL RSS & NEWS FEED \(0\)/i)).toBeInTheDocument());
    expect(feedSpy).toHaveBeenCalled();
  });

  it('covers TwitterFeedWorkspace filters, health variants, and errors', async () => {
    vi.spyOn(api, 'twitterFeed')
      .mockResolvedValueOnce({
        items: [
          {
            id: 1,
            handle: 'macrodesk',
            title: '@macrodesk: Gold bid',
            content: 'Gold bid into London open',
            url: 'https://x.com/macrodesk/status/1',
            is_repost: true,
            retweet_context: 'Reposted macro',
            is_pinned: false,
            currency_tags: 'XAU',
            media_urls: ['https://pbs.twimg.com/a.jpg'],
            published_at: '2026-12-04T01:30:00Z',
            fetched_at: '2026-12-04T02:00:00Z',
          },
          {
            id: 2,
            handle: 'fxwire',
            title: '@fxwire: Bunds steady',
            content: 'Bunds steady before ECB',
            url: null,
            is_repost: false,
            retweet_context: null,
            is_pinned: false,
            currency_tags: null,
            media_urls: [],
            published_at: null,
            fetched_at: '2026-12-04T02:05:00Z',
          },
        ],
        total: undefined as never,
        limit: 50,
        offset: 0,
        handles: ['macrodesk'],
        session_health: {
          status: 'degraded',
          total_sessions: 2,
          active_sessions: 1,
          quarantined_sessions: 1,
          masked_sessions: ['twitter_session_***a1.json'],
        },
      })
      .mockRejectedValueOnce(new Error('Twitter error'))
      .mockResolvedValueOnce({
        items: [],
        total: 0,
        limit: 50,
        offset: 0,
        handles: ['macrodesk'],
        session_health: { status: 'healthy', total_sessions: 1, active_sessions: 1, quarantined_sessions: 0, masked_sessions: [] },
      })
      .mockResolvedValue({
        items: [],
        total: 0,
        limit: 50,
        offset: 0,
        handles: [],
        session_health: { status: 'missing', total_sessions: 0, active_sessions: 0, quarantined_sessions: 0, masked_sessions: [] },
      });

    render(<TwitterFeedWorkspace />);
    await waitFor(() => expect(screen.getByText('DEGRADED')).toBeInTheDocument());
    expect(screen.getByText('REPOST')).toBeInTheDocument();
    expect(screen.getByText('Attachments: 1 image(s)')).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('Search tweets'), { target: { value: 'gold' } });
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(/Twitter error/i));

    fireEvent.change(screen.getByLabelText('Filter tweets by handle'), { target: { value: 'macrodesk' } });
    await waitFor(() => expect(screen.getByText('HEALTHY')).toBeInTheDocument());

    fireEvent.change(screen.getByLabelText('Filter tweets by symbol'), { target: { value: 'XAU' } });
    await waitFor(() => expect(screen.getByText('MISSING')).toBeInTheDocument());

    fireEvent.click(screen.getByRole('button', { name: 'REFRESH' }));
    await waitFor(() => expect(screen.getByText('MISSING')).toBeInTheDocument());
  });

  it('covers FedWatchWorkspace meeting selection, SentimentWorkspace, CalendarCotWorkspace, and VixWorkspace', async () => {
    const fwSpy = vi
      .spyOn(api, 'marketFedWatch')
      .mockResolvedValueOnce({
        fedwatch: [
          { meeting_date: 'Dec 16, 2026', fetched_at: '2026-12-04T01:00:00Z', probabilities: { current_rate_ref: 0.045, most_likely: 'HOLD (85%)' } },
          { meeting_date: 'Jan 27, 2027', fetched_at: null, probabilities: { current_rate_ref: 4.5 } },
          { id: 9, meeting_date: '', fetched_at: null, probabilities: undefined },
        ],
        central_banks: [{ bank: 'FED', current_rate: 4.5, prob_cut: 20 }],
        total_fedwatch: 3,
        total_central_banks: 1,
      })
      .mockRejectedValueOnce(new Error('FedWatch offline'))
      .mockResolvedValueOnce({
        fedwatch: [],
        central_banks: [],
        total_fedwatch: 0,
        total_central_banks: 0,
      });
    vi.spyOn(api, 'newsSentiment')
      .mockResolvedValueOnce({
        period_hours: 24,
        total_articles: 6,
        currencies: {
          USD: { bullish: 3, bearish: 1, neutral: 1 },
          EUR: { bullish: 1, bearish: 2, neutral: 0 },
          JPY: { bullish: undefined as never, bearish: undefined as never, neutral: undefined as never },
        },
        timestamp: '2026-12-04T02:00:00Z',
      })
      .mockResolvedValueOnce({
        period_hours: 24,
        total_articles: undefined as never,
        currencies: {},
        timestamp: '2026-12-04T02:00:00Z',
      });
    vi.spyOn(api, 'marketFearGreed').mockResolvedValue({ current_value: 52, classification: 'Neutral' });
    vi.spyOn(api, 'marketSentimentComposite').mockResolvedValue({
      institutional_cot: [{ market_code: 'GC', asset_mgr_long: 100, asset_mgr_short: 40, leveraged_long: 50, leveraged_short: 80, net_position: 30 }],
      timestamp: '2026-12-04T02:00:00Z',
    });
    vi.spyOn(api, 'calendarEvents').mockResolvedValue([]);
    vi.spyOn(api, 'marketYields').mockResolvedValue({ spread_2s10s: 0.25, is_inverted: false, treasury_yields: [] });
    vi.spyOn(api, 'marketCot').mockResolvedValue([
      { market_code: 'XAU', report_date: null as never, asset_mgr_long: 10, asset_mgr_short: 60, leveraged_long: 5, leveraged_short: 20, net_position: null as never },
    ]);

    render(
      <>
        <VixWorkspace />
        <FedWatchWorkspace />
        <SentimentWorkspace />
        <CalendarCotWorkspace />
      </>,
    );

    await waitFor(() => expect(screen.getAllByText('Dec 16, 2026').length).toBeGreaterThanOrEqual(2));
    fireEvent.click(screen.getByRole('button', { name: 'Jan 27, 2027' }));
    fireEvent.click(screen.getByRole('button', { name: 'Meeting 3' }));
    const fwCell = screen.getAllByText('Jan 27, 2027').find((el) => el.tagName === 'TD');
    expect(fwCell).toBeDefined();
    fireEvent.click(fwCell!);
    expect(screen.getByText('HOLD (85%)')).toBeInTheDocument();
    expect(screen.getByText('+3 Bull · -1 Bear · 1 Neutral')).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('Filter calendar by currency'), { target: { value: 'USD' } });
    await waitFor(() => expect(screen.getByText('XAU')).toBeInTheDocument());

    const refreshButtons = screen.getAllByRole('button', { name: 'REFRESH' });
    // Trigger REFRESH across FedWatch, Sentiment, and CalendarCot
    fireEvent.click(refreshButtons[0]);
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(/FedWatch offline/i));
    fireEvent.click(screen.getAllByRole('button', { name: 'REFRESH' })[0]);
    await waitFor(() => expect(screen.getByText(/No upcoming FOMC meeting probability snapshots/i)).toBeInTheDocument());

    fireEvent.click(refreshButtons[1]);
    await waitFor(() => expect(screen.getByText(/No 24-hour currency sentiment articles/i)).toBeInTheDocument());

    fireEvent.click(refreshButtons[2]);
    await waitFor(() => expect(fwSpy).toHaveBeenCalledTimes(3));
  });
});
