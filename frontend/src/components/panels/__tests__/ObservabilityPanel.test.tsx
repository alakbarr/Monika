import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { api } from '../../../lib/api';
import { sounds } from '../../../lib/soundEffects';
import { useDashboardStore } from '../../../store/dashboardStore';
import { ObservabilityPanel } from '../ObservabilityPanel';
import { OverviewMetricsTab } from '../observability/OverviewMetricsTab';
import { TraceWaterfallTimeline } from '../observability/TraceWaterfallTimeline';
import { TrajectoriesTab } from '../observability/TrajectoriesTab';
import { LineageTab } from '../observability/LineageTab';
import type { TradeTrajectoryItem } from '../../../types/ui';

function mockOverviewResolved(overrides?: {
  tree?: unknown;
  cache?: unknown;
  tools?: unknown;
  graph?: unknown;
}) {
  vi.spyOn(api, 'playbookTree').mockResolvedValue(
    (overrides && 'tree' in overrides
      ? overrides.tree
      : {
          name: 'Master Playbooks',
          type: 'root',
          children: [
            {
              name: 'Trend Continuation',
              children: [
                { name: 'London Breakout', status: 'golden', win_rate: 72.4 },
                { name: 'NY Reversal', status: 'active', win_rate: 0 },
                { name: 'Asia Range', status: 'stale' },
                { name: 'Legacy Setup', status: 'archived' },
                { name: 'Default Setup' },
              ],
            },
            {
              name: 'Empty Group',
            },
          ],
        }) as never,
  );

  vi.spyOn(api, 'promptCacheMetrics').mockResolvedValue(
    (overrides && 'cache' in overrides
      ? overrides.cache
      : {
          overall_hit_rate_pct: 84.5,
          total_cached_tokens: 120500,
          total_input_tokens: 142000,
          total_cache_creation_tokens: 1800,
          cycles: [
            {
              cycle_id: 'cyc-100',
              hit_rate_pct: 91,
              cached_tokens: 9100,
              input_tokens: 10000,
              cache_creation_tokens: 100,
              output_tokens: 500,
            },
            {
              cycle_id: 'cyc-101',
              hit_rate_pct: 64,
              cached_tokens: 6400,
              input_tokens: 10000,
              cache_creation_tokens: 100,
              output_tokens: 400,
            },
            {
              cycle_id: 'cyc-102',
              hit_rate_pct: 115,
              cached_tokens: 10000,
              input_tokens: 10000,
              cache_creation_tokens: 0,
              output_tokens: 200,
            },
          ],
        }) as never,
  );

  vi.spyOn(api, 'toolLatencies').mockResolvedValue(
    (overrides && 'tools' in overrides
      ? overrides.tools
      : {
          tools: [
            {
              tool_name: 'fetch_ohlcv',
              call_count: 10,
              avg_ms: 145,
              p50_ms: 110,
              p90_ms: 320,
              p99_ms: 610,
              buckets: {
                '<50ms': 4,
                '50-200ms': 3,
                '200-500ms': 2,
                '>500ms': 1,
                unused: 0,
              },
            },
            {
              tool_name: 'idle_tool',
              call_count: 0,
              avg_ms: 0,
              p50_ms: 0,
              p90_ms: 0,
              p99_ms: 0,
              buckets: { '<50ms': 2 },
            },
            {
              tool_name: 'no_buckets_tool',
              call_count: 0,
              avg_ms: 0,
              p50_ms: 0,
              p90_ms: 0,
              p99_ms: 0,
              buckets: undefined,
            },
          ],
        }) as never,
  );

  vi.spyOn(api, 'graphState').mockResolvedValue(
    (overrides && 'graph' in overrides
      ? overrides.graph
      : {
          cycle_id: 'cyc-100',
          available_cycles: [{ cycle_id: 'cyc-100' }, { cycle_id: 'cyc-101' }],
          total_tokens: {},
        }) as never,
  );

  vi.spyOn(api, 'harnessTree').mockResolvedValue({
    status: 'ok',
    surface_name: 'monika_agent',
    total_components: 8,
    always_on_chars: 1200,
    always_on_max_chars: 4000,
    components: [{ name: 'identity' }, { id: 'memory' }, {}],
  } as never);
  vi.spyOn(api, 'harnessLibrary').mockResolvedValue({
    total_domains: 3,
  } as never);
}

describe('ObservabilityPanel & observability subcomponents', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(sounds, 'playClick').mockImplementation(() => {});
  });

  afterEach(() => {
    cleanup();
  });

  it('renders loading skeletons then full overview metrics, playbooks, and tool latencies', async () => {
    let resolveTree!: (v: unknown) => void;
    const treePending = new Promise((res) => {
      resolveTree = res;
    });
    mockOverviewResolved();
    vi.spyOn(api, 'playbookTree').mockReturnValue(treePending as never);

    const { container } = render(<ObservabilityPanel />);
    expect(container.querySelectorAll('.skeleton-shimmer, [style*="200px"]').length).toBeGreaterThan(0);

    resolveTree({
      name: undefined,
      type: undefined,
      children: [
        {
          name: 'Trend Continuation',
          children: [
            { name: 'London Breakout', status: 'golden', win_rate: 72.4 },
            { name: 'NY Reversal', status: 'active', win_rate: 0 },
            { name: 'Asia Range', status: 'stale' },
            { name: 'Legacy Setup', status: 'archived' },
            { name: 'Default Setup' },
          ],
        },
        { name: 'Empty Group' },
      ],
    });

    await waitFor(() => {
      expect(screen.getByText('PROMPT CACHE EFFICIENCY & HIT RATE LEDGER')).toBeInTheDocument();
    });
    expect(screen.getByRole('button', { name: 'TRACE INSPECTOR' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'TRAJECTORY BROWSER' })).toBeInTheDocument();

    expect(screen.getByText('84.5%')).toBeInTheDocument();
    expect(screen.getByText('cyc-100')).toBeInTheDocument();
    expect(screen.getByText('cyc-101')).toBeInTheDocument();
    expect(screen.getByText('London Breakout')).toBeInTheDocument();
    expect(screen.getByText('(72% WR)')).toBeInTheDocument();
    expect(screen.getByText('GOLDEN')).toBeInTheDocument();
    expect(screen.getByText('STALE')).toBeInTheDocument();
    expect(screen.getByText('ARCHIVED')).toBeInTheDocument();
    expect(screen.getByText('0 PLAYBOOKS')).toBeInTheDocument();
    expect(screen.getByText('fetch_ohlcv')).toBeInTheDocument();
    expect(screen.getByText('idle_tool')).toBeInTheDocument();
  });

  it('handles overview API rejections, empty payloads, and synchronous throw safely', async () => {
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    vi.spyOn(api, 'playbookTree').mockRejectedValue(new Error('tree down'));
    vi.spyOn(api, 'promptCacheMetrics').mockRejectedValue(new Error('cache down'));
    vi.spyOn(api, 'toolLatencies').mockRejectedValue(new Error('tools down'));
    vi.spyOn(api, 'graphState').mockRejectedValue(new Error('graph down'));
    vi.spyOn(api, 'harnessTree').mockRejectedValue(new Error('harness down'));
    vi.spyOn(api, 'harnessLibrary').mockRejectedValue(new Error('lib down'));
    vi.spyOn(api, 'triggerHarnessCycle')
      .mockResolvedValueOnce({
        run_id: 9,
        domain: 'smc',
        chosen_candidate: 'v2_cand',
        composite_score: 0.875,
        was_modified: true,
      } as never)
      .mockResolvedValueOnce({
        run_id: 10,
        domain: 'macro',
        chosen_candidate: 'v1_cand',
        was_modified: false,
      } as never)
      .mockRejectedValueOnce(new Error('cycle failed'));

    const { unmount } = render(<ObservabilityPanel />);
    await waitFor(() => {
      expect(screen.getByText('No active or compiled micro-playbooks found.')).toBeInTheDocument();
    });
    expect(screen.getByText('No tool latency telemetry recorded in current session.')).toBeInTheDocument();
    expect(screen.getByText('0%')).toBeInTheDocument();
    unmount();

    // Minimal partial shapes (treeRes without children/name, cacheRes without counts/cycles, graphState empty cycles)
    mockOverviewResolved({
      tree: {},
      cache: {},
      tools: {},
      graph: { available_cycles: [] },
    });
    const r2 = render(<ObservabilityPanel />);
    await waitFor(() => {
      expect(screen.getByText('No active or compiled micro-playbooks found.')).toBeInTheDocument();
    });
    r2.unmount();

    // Synchronous throw inside fetchOverviewData triggers outer catch block
    vi.spyOn(api, 'playbookTree').mockImplementation(() => {
      throw new Error('sync boom');
    });
    render(<ObservabilityPanel />);
    await waitFor(() => {
      expect(screen.getByText('PROMPT CACHE EFFICIENCY & HIT RATE LEDGER')).toBeInTheDocument();
    });
    expect(screen.getByRole('button', { name: 'TRACE INSPECTOR' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'TRAJECTORY BROWSER' })).toBeInTheDocument();
    expect(errSpy).toHaveBeenCalledWith('Failed to load observability data:', expect.any(Error));

    act(() => {
      useDashboardStore.setState({ isAuthenticated: true });
    });
    const runHarnessBtn = screen.getByRole('button', { name: /RUN HARNESS CYCLE/i });
    await waitFor(() => expect(runHarnessBtn).toBeEnabled());
    fireEvent.click(runHarnessBtn);
    expect(await screen.findByText(/Run #9 \(smc\) → v2_cand/i)).toBeInTheDocument();
    fireEvent.click(runHarnessBtn);
    expect(await screen.findByText(/Run #10 \(macro\) → v1_cand/i)).toBeInTheDocument();
    fireEvent.click(runHarnessBtn);
    await waitFor(() => expect(api.triggerHarnessCycle).toHaveBeenCalledTimes(3));
    act(() => {
      useDashboardStore.setState({ isAuthenticated: false });
    });
  });

  it('exercises TraceInspectorTab filters, slow LLM alerts, error states, and TraceWaterfallTimeline', async () => {
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    mockOverviewResolved();

    const searchSpy = vi.spyOn(api, 'searchTraces').mockResolvedValue({
      count: 2,
      spans: [
        {
          span_id: 'sp-1',
          trace_id: 'tr-1',
          name: 'llm.debate_judge',
          kind: 'llm',
          status: 'OK',
          duration_ms: 450,
          start_time: '2026-11-24T08:15:30Z',
        },
        {
          span_id: 'sp-2',
          trace_id: 'tr-2',
          name: 'tool.mt5_order',
          kind: 'tool',
          status: 'ERROR',
          duration_ms: 2345,
          start_time: '',
        },
      ],
    } as never);

    vi.spyOn(api, 'slowLlmCalls').mockResolvedValue({
      threshold_ms: 15000,
      count: 2,
      spans: [
        {
          name: 'bull_advocate',
          provider: 'gemini',
          model: 'gemini-2.5-pro',
          cycle_id: 'cyc-100',
          duration_ms: 16200,
          cost_usd: 0.0421,
        },
        {
          name: 'bear_dissent',
          provider: 'anthropic',
          model: 'claude-3-7',
          cycle_id: null,
          duration_ms: undefined,
          cost_usd: null,
        },
      ],
    } as never);

    let resolveTree!: (v: unknown) => void;
    const traceTreeSpy = vi.spyOn(api, 'traceTree').mockImplementation(
      () =>
        new Promise((res) => {
          resolveTree = res;
        }) as never,
    );

    render(<ObservabilityPanel />);
    await waitFor(() => {
      expect(screen.getByText(/TRACE INSPECTOR/)).toBeInTheDocument();
    });

    fireEvent.click(screen.getByText(/TRACE INSPECTOR/));
    await waitFor(() => {
      expect(screen.getByText('llm.debate_judge')).toBeInTheDocument();
    });

    expect(screen.getByText(/SLOW LLM INVOCATION ALERTS/)).toBeInTheDocument();
    expect(screen.getByText('16.2s')).toBeInTheDocument();
    expect(screen.getByText('$0.0421')).toBeInTheDocument();
    expect(screen.getByText('450ms')).toBeInTheDocument();
    expect(screen.getByText('2.35s')).toBeInTheDocument();
    expect(screen.getByText('08:15:30')).toBeInTheDocument();

    // Exercise all 5 filters
    const selects = document.querySelectorAll('select');
    fireEvent.change(selects[0], { target: { value: 'llm' } });
    fireEvent.change(selects[1], { target: { value: 'ERROR' } });
    fireEvent.change(selects[2], { target: { value: 'gemini' } });

    const durationInput = screen.getByPlaceholderText('e.g. 5000');
    fireEvent.change(durationInput, { target: { value: '1000' } });
    fireEvent.blur(durationInput);

    const modelInput = screen.getByPlaceholderText('e.g. flash, claude');
    fireEvent.change(modelInput, { target: { value: 'flash' } });
    fireEvent.blur(modelInput);

    await waitFor(() => {
      expect(searchSpy).toHaveBeenLastCalledWith({
        kind: 'llm',
        status: 'ERROR',
        min_duration_ms: 1000,
        provider: 'gemini',
        model: 'flash',
        limit: 100,
      });
    });

    // Inspect first trace -> pending state shows loading fallback (empty waterfall)
    const inspectButtons = screen.getAllByText('Inspect');
    fireEvent.click(inspectButtons[0]);
    expect(screen.getByText('TRACE HIERARCHY TREE — tr-1')).toBeInTheDocument();
    expect(screen.getByText('No span nodes found in trace tree.')).toBeInTheDocument();

    resolveTree({
      roots: [
        {
          span_id: 'root-1',
          trace_id: 'tr-1',
          name: 'cycle.run',
          kind: 'cycle',
          status: 'ok',
          duration_ms: 2500,
          start_time: '2026-11-24T08:00:00Z',
          end_time: '2026-11-24T08:00:02.500Z',
          attributes: { total_tokens: 420 },
          children: [
            {
              span_id: 'node-1',
              trace_id: 'tr-1',
              name: 'node.synthesis',
              kind: 'node',
              status: 'ok',
              duration_ms: 800,
              start_time: '2026-11-24T08:00:00.200Z',
              attributes: {},
              children: [
                {
                  span_id: 'llm-1',
                  trace_id: 'tr-1',
                  name: 'llm.call',
                  kind: 'llm',
                  status: 'ok',
                  duration_ms: 500,
                  start_time: '2026-11-24T08:00:00.300Z',
                },
                {
                  span_id: 'tool-1',
                  trace_id: 'tr-1',
                  name: 'tool.query',
                  kind: 'tool',
                  status: 'ok',
                  duration_ms: 120,
                  start_time: '2026-11-24T08:00:00.900Z',
                },
                {
                  span_id: '',
                  trace_id: 'tr-1',
                  name: '',
                  kind: '',
                  status: '',
                  duration_ms: 0,
                  start_time: '',
                  attributes: undefined,
                  children: [null as never],
                },
              ],
            },
          ],
        },
      ],
    });

    await waitFor(() => {
      expect(screen.getByText('cycle.run')).toBeInTheDocument();
    });
    expect(screen.getByText('420t')).toBeInTheDocument();
    expect(screen.getByText('unnamed')).toBeInTheDocument();

    // Select span, then deselect it
    fireEvent.click(screen.getByText('cycle.run'));
    expect(screen.getByText(/Span: cycle.run \[cycle\] — Duration: 2500ms/)).toBeInTheDocument();
    fireEvent.click(screen.getByText('cycle.run'));
    expect(screen.queryByText(/Span: cycle.run \[cycle\]/)).not.toBeInTheDocument();

    // Toggle raw JSON view and back
    fireEvent.click(screen.getByText('VIEW RAW JSON'));
    expect(screen.getByText('SWITCH TO WATERFALL')).toBeInTheDocument();
    fireEvent.click(screen.getByText('SWITCH TO WATERFALL'));

    // Reject traceTree on second inspect
    traceTreeSpy.mockRejectedValueOnce(new Error('trace 404'));
    fireEvent.click(screen.getAllByText('Inspect')[1]);
    await waitFor(() => {
      expect(errSpy).toHaveBeenCalledWith('Failed to fetch trace tree for tr-2:', expect.any(Error));
    });

    // Close trace inspector modal card
    fireEvent.click(screen.getByText('✕ Close'));
    expect(screen.queryByText(/TRACE HIERARCHY TREE/)).not.toBeInTheDocument();

    // Reject searchTraces & slowLlmCalls -> .catch fallbacks + empty table
    searchSpy.mockRejectedValueOnce(new Error('search fail'));
    vi.spyOn(api, 'slowLlmCalls').mockRejectedValueOnce(new Error('slow fail'));
    fireEvent.click(screen.getByText('REFRESH TRACES'));
    await waitFor(() => {
      expect(screen.getByText('No trace spans found matching current filters.')).toBeInTheDocument();
    });

    // Missing spans fields in response
    searchSpy.mockResolvedValueOnce({} as never);
    vi.spyOn(api, 'slowLlmCalls').mockResolvedValueOnce({} as never);
    fireEvent.click(screen.getByText('REFRESH TRACES'));
    await waitFor(() => {
      expect(screen.getByText('No trace spans found matching current filters.')).toBeInTheDocument();
    });

    // Sync throw triggers outer catch
    searchSpy.mockImplementationOnce(() => {
      throw new Error('sync trace err');
    });
    fireEvent.click(screen.getByText('REFRESH TRACES'));
    await waitFor(() => {
      expect(errSpy).toHaveBeenCalledWith('Failed to fetch traces:', expect.any(Error));
    });
  });

  it('exercises TrajectoriesTab loading, selection, empty/error states, and nested stage payloads', async () => {
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    mockOverviewResolved();

    const traj1: TradeTrajectoryItem = {
      id: 1,
      ticket: 8801,
      symbol: 'EURUSD',
      decision: 'BUY',
      pnl_pct: 1.45,
      mae_points: 6,
      mfe_points: 24,
      timestamp: '2026-11-24T05:00:00Z',
      reflection_tags: ['london-open', 'bos-confirmed'],
      fundamental_brief: {
        bias: 'BULLISH',
        empty_note: null,
        nested_metrics: {
          dxy: 103.4,
          null_field: undefined,
          sub_obj: { rate: '4.50%' },
        },
      },
      specialist_outputs: {},
      debate_verdict: { verdict: 'APPROVE' },
      risk_decision: { lot_size: 0.25 },
      execution_details: { slip_pips: 0.2 },
    };
    const traj2: TradeTrajectoryItem = {
      id: 2,
      ticket: null,
      symbol: 'XAUUSD',
      decision: 'SELL',
      pnl_pct: -0.75,
      mae_points: null,
      mfe_points: null,
      timestamp: null,
      reflection_tags: [],
      fundamental_brief: null,
      specialist_outputs: null,
      debate_verdict: null,
      risk_decision: null,
      execution_details: null,
    };
    const traj3: TradeTrajectoryItem = {
      id: 3,
      symbol: 'GBPUSD',
      decision: undefined,
      pnl_pct: null,
      timestamp: '2026-11-24T06:00:00Z',
    };

    const trajSpy = vi.spyOn(api, 'tradeTrajectories').mockResolvedValue({
      trajectories: [traj1, traj2, traj3],
    } as never);

    render(<ObservabilityPanel />);
    await waitFor(() => {
      expect(screen.getByText(/TRAJECTORY BROWSER/)).toBeInTheDocument();
    });

    fireEvent.click(screen.getByText(/TRAJECTORY BROWSER/));
    await waitFor(() => {
      expect(screen.getByText('TRAJECTORY TRACE: EURUSD #8801')).toBeInTheDocument();
      expect(trajSpy.mock.calls.length).toBeGreaterThanOrEqual(2);
    });

    expect(screen.getByText('+1.45%')).toBeInTheDocument();
    expect(screen.getByText('-0.75%')).toBeInTheDocument();
    expect(screen.getByText('OPEN')).toBeInTheDocument();
    expect(screen.getByText('#london-open')).toBeInTheDocument();
    expect(screen.getByText('MAE: 6pt | MFE: 24pt')).toBeInTheDocument();
    expect(screen.getByText('{"rate":"4.50%"}')).toBeInTheDocument();

    // Refresh while selectedTraj is already populated (!selectedTraj is false)
    const callsBeforeRefresh = trajSpy.mock.calls.length;
    trajSpy.mockResolvedValueOnce({ trajectories: [traj1, traj2, traj3] } as never);
    fireEvent.click(screen.getByText('REFRESH TRAJECTORIES'));
    await waitFor(() => {
      expect(trajSpy).toHaveBeenCalledTimes(callsBeforeRefresh + 1);
    });

    // Click traj2 -> negative pnl, missing ticket UNFILLED, empty stages
    fireEvent.click(screen.getByText('XAUUSD'));
    await waitFor(() => {
      expect(screen.getByText('TRAJECTORY TRACE: XAUUSD #UNFILLED')).toBeInTheDocument();
      expect(screen.getByText('GBPUSD')).toBeInTheDocument();
    });
    expect(screen.getByText('- / -')).toBeInTheDocument();

    // Click traj3 -> undefined decision fallback WAIT and PENDING pnl
    fireEvent.click(screen.getByText('GBPUSD'));
    await waitFor(() => {
      expect(screen.getByText('PENDING')).toBeInTheDocument();
    });

    // Missing trajectories key + rejection error handling
    trajSpy.mockResolvedValueOnce({} as never);
    fireEvent.click(screen.getByText('REFRESH TRAJECTORIES'));
    await waitFor(() => {
      expect(screen.getByText('No trade trajectories recorded in logs yet.')).toBeInTheDocument();
    });

    trajSpy.mockRejectedValueOnce(new Error('traj network error'));
    fireEvent.click(screen.getByText('REFRESH TRAJECTORIES'));
    await waitFor(() => {
      expect(errSpy).toHaveBeenCalledWith('Failed to load trajectories:', expect.any(Error));
    });
  });

  it('exercises LineageTab with cycle selection, ancestor trace, integrity states, and manual cycle input', async () => {
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    mockOverviewResolved();

    const lineageSpy = vi.spyOn(api, 'cycleLineage').mockResolvedValueOnce({
      cycle_id: 'cyc-100',
      integrity_valid: true,
      total_events: 3,
      start_time: '2026-11-24T01:00:00Z',
      end_time: '2026-11-24T01:05:00Z',
      events: [
        {
          seq: 1,
          event_type: 'market_tick',
          timestamp: '2026-11-24T01:00:00Z',
          chain_hash: '0123456789abcdef998877',
          source_event_seqs: [],
        },
        {
          seq: 2,
          event_type: 'risk_check',
          timestamp: '2026-11-24T01:02:00Z',
          chain_hash: null,
          source_event_seqs: [1],
        },
        {
          seq: 3,
          event_type: 'order_submitted',
          timestamp: '2026-11-24T01:05:00Z',
          chain_hash: 'fedcba9876543210112233',
          source_event_seqs: [1, 2],
        },
      ],
    } as never);

    const r1 = render(<ObservabilityPanel />);
    await waitFor(() => {
      expect(screen.getByText(/DECISION LINEAGE/)).toBeInTheDocument();
    });

    fireEvent.click(screen.getByText(/DECISION LINEAGE/));
    await waitFor(() => {
      expect(screen.getByText('CRYPTO INTEGRITY VERIFIED — SHA-256 Hash Chain Unbroken')).toBeInTheDocument();
    });
    expect(screen.getByText('origin')).toBeInTheDocument();
    expect(screen.getByText('0123456789...998877')).toBeInTheDocument();

    // Refresh lineage while selectedSeq is null (covers selectedSeq || undefined falsy branch)
    lineageSpy.mockResolvedValueOnce({
      cycle_id: 'cyc-100',
      integrity_valid: true,
      total_events: 3,
      start_time: '2026-11-24T01:00:00Z',
      end_time: '2026-11-24T01:05:00Z',
      events: [
        { seq: 1, event_type: 'market_tick', timestamp: '2026-11-24T01:00:00Z', chain_hash: '0123456789abcdef998877', source_event_seqs: [] },
        { seq: 2, event_type: 'risk_check', timestamp: '2026-11-24T01:02:00Z', chain_hash: null, source_event_seqs: [1] },
        { seq: 3, event_type: 'order_submitted', timestamp: '2026-11-24T01:05:00Z', chain_hash: 'fedcba9876543210112233', source_event_seqs: [1, 2] },
      ],
    } as never);
    fireEvent.click(screen.getByText('REFRESH LINEAGE'));
    await waitFor(() => {
      expect(lineageSpy).toHaveBeenCalledTimes(2);
    });

    // Trace ancestor for seq 3 -> returns lineage array
    lineageSpy.mockResolvedValueOnce({
      cycle_id: 'cyc-100',
      integrity_valid: true,
      total_events: 3,
      events: [
        { seq: 1, event_type: 'market_tick', timestamp: '2026-11-24T01:00:00Z' },
        { seq: 3, event_type: 'order_submitted', timestamp: '2026-11-24T01:05:00Z' },
      ],
      lineage: [
        { seq: 3, event_type: 'order_submitted', timestamp: '2026-11-24T01:05:00Z', source_event_seqs: [1] },
      ],
    } as never);

    const traceBtns = screen.getAllByText('TRACE');
    fireEvent.click(traceBtns[2]);
    await waitFor(() => {
      expect(screen.getByText('ANCESTOR PROVENANCE CHAIN FOR EVENT #3')).toBeInTheDocument();
    });

    // Refresh lineage while selectedSeq is set (3) and lineage is undefined -> falls back to events
    lineageSpy.mockResolvedValueOnce({
      cycle_id: 'cyc-100',
      integrity_valid: false,
      integrity_error: 'Hash mismatch at seq 3',
      total_events: 1,
      start_time: null,
      end_time: null,
      events: [{ seq: 3, event_type: 'order_submitted', timestamp: '2026-11-24T01:05:00Z' }],
    } as never);
    fireEvent.click(screen.getByText('REFRESH LINEAGE'));
    await waitFor(() => {
      expect(screen.getByText('INTEGRITY ALERT — Hash Chain Tampered or Broken')).toBeInTheDocument();
    });
    expect(screen.getByText('Validation error: Hash mismatch at seq 3')).toBeInTheDocument();

    // Clear ancestor filter
    lineageSpy.mockResolvedValueOnce({
      cycle_id: 'cyc-100',
      integrity_valid: true,
      total_events: 0,
      events: undefined,
    } as never);
    fireEvent.click(screen.getByText('CLEAR ANCESTOR FILTER'));
    await waitFor(() => {
      expect(screen.getByText('No events found for cycle cyc-100.')).toBeInTheDocument();
    });

    // Change cycle select -> loads cyc-101, then test rejection
    lineageSpy.mockRejectedValueOnce(new Error('lineage unavailable'));
    const cycleSelect = document.querySelector('select') as HTMLSelectElement;
    fireEvent.change(cycleSelect, { target: { value: 'cyc-101' } });
    await waitFor(() => {
      expect(errSpy).toHaveBeenCalledWith('Failed to load decision lineage:', expect.any(Error));
    });

    // Click TRACE LINEAGE button in card and switch back to overview tab
    lineageSpy.mockResolvedValueOnce({ cycle_id: 'cyc-101', integrity_valid: true, events: [] } as never);
    fireEvent.click(screen.getByText('TRACE LINEAGE'));
    await waitFor(() => {
      expect(lineageSpy).toHaveBeenCalledWith('cyc-101', undefined);
    });
    fireEvent.click(screen.getByText(/METRICS & PLAYBOOKS/));
    expect(screen.getByText('PROMPT CACHE EFFICIENCY & HIT RATE LEDGER')).toBeInTheDocument();
    r1.unmount();

    // No availableCycles -> early return on empty cid, renders text input instead of select
    mockOverviewResolved({ graph: { available_cycles: [] } });
    render(<ObservabilityPanel />);
    await waitFor(() => {
      expect(screen.getByText(/DECISION LINEAGE/)).toBeInTheDocument();
    });
    fireEvent.click(screen.getByText(/DECISION LINEAGE/));
    const input = screen.getByPlaceholderText('Enter cycle_id to inspect');
    fireEvent.change(input, { target: { value: 'manual-cyc-9' } });
    lineageSpy.mockResolvedValueOnce({ cycle_id: 'manual-cyc-9', integrity_valid: true, events: [] } as never);
    fireEvent.click(screen.getByText('TRACE LINEAGE'));
    await waitFor(() => {
      expect(lineageSpy).toHaveBeenCalledWith('manual-cyc-9', undefined);
    });
  }, 15000);

  it('covers direct edge branches in OverviewMetricsTab, TraceWaterfallTimeline, TrajectoriesTab, and LineageTab', () => {
    // OverviewMetricsTab with <80 hit rate and empty cycles
    const r1 = render(
      <OverviewMetricsTab
        cacheMetrics={{
          overall_hit_rate_pct: 42.5,
          total_cached_tokens: 100,
          total_input_tokens: 200,
          total_cache_creation_tokens: 0,
          cycles: [],
        }}
        playbookTree={{ name: 'root', children: [] }}
        toolLatencies={[]}
      />,
    );
    expect(screen.getByText('42.5%')).toBeInTheDocument();
    r1.unmount();

    // TraceWaterfallTimeline with null, array, single span_id object, and no-timestamp span
    const tNull = render(<TraceWaterfallTimeline data={null} />);
    expect(screen.getByText('No span nodes found in trace tree.')).toBeInTheDocument();
    tNull.unmount();

    const tArr = render(
      <TraceWaterfallTimeline
        data={[
          {
            span_id: 'arr-1',
            trace_id: 't1',
            name: 'ArrSpan',
            kind: 'tool',
            status: 'ok',
            duration_ms: 100,
            start_time: '2026-11-24T00:00:00Z',
          },
        ]}
      />,
    );
    expect(screen.getByText('ArrSpan')).toBeInTheDocument();
    tArr.unmount();

    const tSingle = render(
      <TraceWaterfallTimeline
        data={{
          span_id: 'single-1',
          name: 'SingleSpan',
          kind: 'other',
          status: 'ok',
          duration_ms: 1500,
          start_time: '',
          attributes: { k: 'v' },
        }}
      />,
    );
    expect(screen.getByText('SingleSpan')).toBeInTheDocument();
    expect(screen.getByText('1.50s')).toBeInTheDocument();
    tSingle.unmount();

    // TrajectoriesTab loading state
    const trLoading = render(
      <TrajectoriesTab trajectories={[]} trajLoading={true} selectedTraj={null} onSelectTraj={() => {}} />,
    );
    expect(trLoading.container.firstChild).toBeInTheDocument();
    trLoading.unmount();

    // LineageTab loading state
    const lnLoading = render(
      <LineageTab
        availableCycles={[]}
        lineageCycleId="cyc-1"
        setLineageCycleId={() => {}}
        lineageData={null}
        lineageLoading={true}
        selectedSeq={null}
        setSelectedSeq={() => {}}
        fetchLineage={() => {}}
      />,
    );
    expect(lnLoading.container.firstChild).toBeInTheDocument();
    lnLoading.unmount();
  });
});
