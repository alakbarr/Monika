import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { api } from '../../../lib/api';
import { sounds } from '../../../lib/soundEffects';
import { GraphVisualizerPanel } from '../GraphVisualizerPanel';
import { GraphCanvasSvg } from '../graph/GraphCanvasSvg';
import { GraphEdge } from '../graph/GraphEdge';
import { GraphInspector } from '../graph/GraphInspector';
import { GraphNodeComponent } from '../graph/GraphNode';
import {
  computeGraphLayout,
  getNodeIcon,
  getStageKicker,
  getStatusColor,
} from '../graph/graphUtils';
import type { GraphNodeItem, GraphStateResponse } from '../../../types/openapi';

function makeFullGraphState(overrides?: Partial<GraphStateResponse>): GraphStateResponse {
  const nodes: GraphNodeItem[] = [
    {
      id: 'prefetch_data',
      name: 'Prefetch Data',
      stage: 'ingestion',
      status: 'done',
      duration_ms: 250,
      input_summary: 'Fetch market snapshots',
      output_payload: { bars: 120 },
      tokens: { input: 0, output: 0, total: 0, cost_usd: 0 },
    },
    {
      id: 'fundamental_brief',
      name: 'Fundamental Brief',
      stage: 'macro',
      status: 'done',
      duration_ms: 800,
      input_summary: 'Macro news + COT',
      output_payload: { bias: 'neutral' },
      tokens: { input: 500, output: 200, total: 700, cost_usd: 0.0021 },
    },
    {
      id: 'per_asset_analysis',
      name: 'Asset Analysis',
      stage: 'synthesis',
      status: 'running',
      duration_ms: 1200,
      tokens: { input: 800, output: 300, total: 1100, cost_usd: 0.0044 },
    },
    {
      id: 'bull_advocate',
      name: 'Bull Advocate',
      stage: 'debate',
      status: 'pending',
      duration_ms: 0,
      tokens: { input: 0, output: 0, total: 0, cost_usd: 0 },
    },
    {
      id: 'bear_dissent',
      name: 'Bear Dissent',
      stage: 'debate',
      status: 'failed',
      duration_ms: 400,
      error: 'LLM timeout after 30s',
      tokens: { input: 100, output: 0, total: 100, cost_usd: 0.0003 },
    },
    {
      id: 'debate_judge',
      name: 'Chief Judge',
      stage: 'debate',
      status: 'skipped',
      duration_ms: 0,
      input_summary: 'Skipped due to upstream failure',
      tokens: { input: 0, output: 0, total: 0, cost_usd: 0 },
    },
    {
      id: 'reflection',
      name: 'Memory Reflection',
      stage: 'fortress',
      status: 'done',
      duration_ms: 150,
      tokens: {},
    },
    {
      id: 'risk_gate',
      name: 'RiskGate Fortress',
      stage: 'fortress',
      status: 'done',
      duration_ms: 40,
      tokens: { input: 0, output: 0, total: 0, cost_usd: 0 },
    },
    {
      id: 'execution',
      name: 'MT5 Execution',
      stage: 'execution',
      status: 'skipped',
      duration_ms: 0,
      tokens: { input: 0, output: 0, total: 0, cost_usd: 0 },
    },
    {
      id: 'custom_monitor',
      name: 'Custom Monitor',
      stage: 'custom',
      status: 'done',
      duration_ms: 60,
      tokens: { total: 50 },
    },
  ];

  return {
    cycle_id: 'cyc-200',
    status: 'completed',
    total_duration_ms: 2900,
    total_tokens: { input: 1400, output: 500, total: 1950, cost_usd: 0.0068 },
    available_cycles: [
      { cycle_id: 'cyc-200', label: 'Cycle 200', status: 'completed' },
      { cycle_id: 'cyc-201', status: 'running' },
      { cycle_id: 'cyc-standby', label: 'Pipeline Standby (Ready)', status: 'idle' },
    ],
    available_symbols: ['EURUSD', 'XAUUSD'],
    nodes,
    edges: [
      { from: 'prefetch_data', to: 'fundamental_brief' },
      { from: 'fundamental_brief', to: 'per_asset_analysis' },
      { from: 'per_asset_analysis', to: 'bull_advocate' },
      { from: 'bull_advocate', to: 'bear_dissent' },
      { from: 'bear_dissent', to: 'bull_advocate' },
      { from: 'reflection', to: 'risk_gate' },
      { from: 'risk_gate', to: 'execution' },
      { from: 'execution', to: 'custom_monitor' },
      { from: 'ghost_src', to: 'ghost_dst' },
    ],
    ...overrides,
  };
}

async function flushMicrotasks() {
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
}

async function mountGraphPanel() {
  const view = render(<GraphVisualizerPanel />);
  await flushMicrotasks();
  await act(async () => {
    await vi.advanceTimersByTimeAsync(60);
  });
  return view;
}

describe('GraphVisualizerPanel & graph subcomponents', () => {
  const originalClientWidthDesc = Object.getOwnPropertyDescriptor(HTMLDivElement.prototype, 'clientWidth');
  const originalClientHeightDesc = Object.getOwnPropertyDescriptor(HTMLDivElement.prototype, 'clientHeight');

  function setCanvasDimensions(w: number, h: number) {
    Object.defineProperty(HTMLDivElement.prototype, 'clientWidth', { configurable: true, get: () => w });
    Object.defineProperty(HTMLDivElement.prototype, 'clientHeight', { configurable: true, get: () => h });
  }

  beforeEach(() => {
    vi.restoreAllMocks();
    vi.useFakeTimers();
    vi.spyOn(sounds, 'playClick').mockImplementation(() => {});
    setCanvasDimensions(1280, 480);
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText: vi.fn().mockResolvedValue(undefined) },
    });
  });

  afterEach(() => {
    vi.clearAllTimers();
    vi.useRealTimers();
    cleanup();
    if (originalClientWidthDesc) {
      Object.defineProperty(HTMLDivElement.prototype, 'clientWidth', originalClientWidthDesc);
    } else {
      delete (HTMLDivElement.prototype as unknown as Record<string, unknown>).clientWidth;
    }
    if (originalClientHeightDesc) {
      Object.defineProperty(HTMLDivElement.prototype, 'clientHeight', originalClientHeightDesc);
    } else {
      delete (HTMLDivElement.prototype as unknown as Record<string, unknown>).clientHeight;
    }
  });

  it('covers graphUtils helpers and computeGraphLayout topological fallback', () => {
    const knownIds = [
      'prefetch_data',
      'fundamental_brief',
      'per_asset_analysis',
      'bull_advocate',
      'bear_dissent',
      'debate_judge',
      'reflection',
      'risk_gate',
      'execution',
    ];
    for (const id of knownIds) {
      expect(getNodeIcon(id)).toBeDefined();
      expect(getStageKicker(id)).not.toContain('STAGE · NODE');
    }
    expect(getNodeIcon('unknown')).toBeDefined();
    expect(getStageKicker('unknown', 'custom')).toBe('STAGE · CUSTOM');
    expect(getStageKicker('unknown')).toBe('STAGE · NODE');

    expect(getStatusColor('done')).toBe('var(--color-ledger-green)');
    expect(getStatusColor('running')).toBe('var(--color-brass)');
    expect(getStatusColor('failed')).toBe('var(--color-ledger-red)');
    expect(getStatusColor('skipped')).toBe('var(--color-ink-muted)');
    expect(getStatusColor('pending')).toBe('var(--color-ink-soft)');

    const canonicalOnly = computeGraphLayout([{ id: 'prefetch_data' }], []);
    expect(canonicalOnly.prefetch_data).toEqual({ x: 28, y: 78 });

    const customLayout = computeGraphLayout(
      [{ id: 'c1' }, { id: 'c2' }, { id: 'c3' }, { id: 'c4' }],
      [
        { from: 'c1', to: 'c2' },
        { from: 'c2', to: 'c3' },
        { from: 'c1', to: 'c3' },
        { from: 'c1', to: 'c4' },
        { from: 'missing_a', to: 'c4' },
        { from: 'c4', to: 'missing_b' },
      ],
      'wide',
    );
    expect(customLayout.c1.x).toBe(50);
    expect(customLayout.c2.x).toBe(350);
    expect(customLayout.c3.x).toBe(650);
    expect(customLayout.c4.x).toBe(350);
  });

  it('loads graph state, inspects all node status/token variants, copies payload, and closes inspector', async () => {
    vi.spyOn(api, 'graphState').mockResolvedValue(makeFullGraphState() as never);
    const traceSpy = vi.spyOn(api, 'cycleTraceSummary').mockResolvedValue({
      cycle_id: 'cyc-200',
      spans: [{ id: 's1' }, { id: 's2' }],
      summary: { root_name: 'LangGraphCycle' },
    } as never);
    vi.spyOn(api, 'tokenCycles').mockResolvedValue({
      total_cost_usd: 0.0068,
      total_tokens: 1950,
    } as never);

    await mountGraphPanel();

    expect(traceSpy).toHaveBeenCalledWith('cyc-200');
    expect(screen.getByText('LangGraph 5-Stage Architectural Pipeline')).toBeInTheDocument();
    expect(screen.getByText('Pipeline Standby (Ready) · idle')).toBeInTheDocument();
    expect(screen.getByText('LangGraphCycle')).toBeInTheDocument();
    expect(screen.getAllByText('Prefetch Data').length).toBeGreaterThan(0);
    expect(screen.getByText('NODE ID: prefetch_data')).toBeInTheDocument();
    expect(screen.getByText((1950).toLocaleString())).toBeInTheDocument();

    // MouseDown directly on a clickable SVG node triggers early return in handleMouseDown
    fireEvent.mouseDown(screen.getAllByText('Prefetch Data')[0]);

    // Inspector across diverse node types
    fireEvent.click(screen.getByText('Asset Analysis'));
    expect(screen.getByText('NODE ID: per_asset_analysis')).toBeInTheDocument();

    fireEvent.click(screen.getByText('Custom Monitor'));
    expect(screen.getByText('NODE ID: custom_monitor')).toBeInTheDocument();

    fireEvent.click(screen.getByText('RiskGate Fortress'));
    expect(screen.getByText('0 (Rule-Based Fortress)')).toBeInTheDocument();

    fireEvent.click(screen.getByText('MT5 Execution'));
    expect(screen.getByText('0 (Deterministic MT5)')).toBeInTheDocument();
    expect(screen.getByText('HALTED')).toBeInTheDocument();

    fireEvent.click(screen.getByText('Chief Judge'));
    expect(screen.getByText('0 (Skipped)')).toBeInTheDocument();
    expect(screen.getByText(/Node execution bypassed:/)).toBeInTheDocument();

    fireEvent.click(screen.getByText('Bull Advocate'));
    expect(screen.getByText(/Node has not executed yet in this cycle/)).toBeInTheDocument();

    fireEvent.click(screen.getByText('Bear Dissent'));
    expect(screen.getByText('LLM timeout after 30s')).toBeInTheDocument();
    expect(screen.getByText('No output payload recorded for this node')).toBeInTheDocument();

    fireEvent.click(screen.getByText('Memory Reflection'));
    expect(screen.getByText('0 / 0')).toBeInTheDocument();
    expect(screen.getByText('Standard pipeline state inputs')).toBeInTheDocument();

    // Copy JSON on Fundamental Brief
    fireEvent.click(screen.getByText('Fundamental Brief'));
    expect(screen.getByText('500 / 200')).toBeInTheDocument();
    fireEvent.click(screen.getByText('COPY JSON'));
    expect(navigator.clipboard.writeText).toHaveBeenCalled();
    expect(screen.getByText('COPIED')).toBeInTheDocument();

    // Close inspector
    fireEvent.click(screen.getByTitle('Close Inspector'));
    expect(screen.queryByText('OUTPUT DECISION PAYLOAD')).not.toBeInTheDocument();
  });

  it('handles canvas panning and zoom/reset clamping', async () => {
    vi.spyOn(api, 'graphState').mockResolvedValue(makeFullGraphState() as never);
    vi.spyOn(api, 'cycleTraceSummary').mockResolvedValue(null as never);
    vi.spyOn(api, 'tokenCycles').mockResolvedValue(null as never);

    const { container } = await mountGraphPanel();

    // Canvas pan: mouseDown on canvas, tiny move (<=3px), big move (>3px), mouseUp, and mouseLeave
    const canvasDiv = container.querySelector('.dag-drafting-canvas') as HTMLDivElement;
    fireEvent.mouseMove(canvasDiv, { clientX: 10, clientY: 10 }); // not panning yet
    fireEvent.mouseDown(canvasDiv, { clientX: 100, clientY: 100 });
    fireEvent.mouseMove(canvasDiv, { clientX: 102, clientY: 101 });
    fireEvent.mouseMove(canvasDiv, { clientX: 140, clientY: 130 });
    fireEvent.mouseUp(canvasDiv);
    fireEvent.mouseDown(canvasDiv, { clientX: 50, clientY: 50 });
    fireEvent.mouseLeave(canvasDiv);

    // Zoom & clamp min (0.35) / max (2.2) & reset (0.85)
    const resetBtn = screen.getByLabelText('Reset Viewport');
    const zoomInBtn = screen.getByLabelText('Zoom In');
    const zoomOutBtn = screen.getByLabelText('Zoom Out');
    fireEvent.click(resetBtn);
    for (let i = 0; i < 6; i++) fireEvent.click(zoomOutBtn);
    fireEvent.click(resetBtn);
    for (let i = 0; i < 7; i++) fireEvent.click(zoomInBtn);
  });

  it('handles layout/autofit toggles and cycle/symbol selection', async () => {
    const graphSpy = vi.spyOn(api, 'graphState').mockResolvedValue(makeFullGraphState() as never);
    const traceSpy = vi.spyOn(api, 'cycleTraceSummary').mockResolvedValue({
      cycle_id: 'cyc-200',
      spans: [{ id: 's1' }, { id: 's2' }],
      summary: { root_name: 'LangGraphCycle' },
    } as never);
    const tokenSpy = vi.spyOn(api, 'tokenCycles').mockResolvedValue({
      total_cost_usd: 0.0068,
      total_tokens: 1950,
    } as never);

    await mountGraphPanel();

    // Auto-fit toggle & layout mode switch (compact <-> wide) both with autoFit on and off
    fireEvent.click(screen.getByText('LINEAR')); // autoFit true
    fireEvent.click(screen.getByText('AUTO-FIT')); // autoFit -> false
    expect(screen.getByText('FIT')).toBeInTheDocument();
    fireEvent.click(screen.getByText('COMPACT')); // autoFit false
    fireEvent.click(screen.getByText('FIT')); // autoFit -> true
    expect(screen.getByText('AUTO-FIT')).toBeInTheDocument();
    fireEvent.click(screen.getByText('LINEAR'));

    // Cycle & Symbol selector changes with fallback trace/token formats
    graphSpy.mockResolvedValue(makeFullGraphState({ cycle_id: 'cyc-201' }) as never);
    traceSpy.mockResolvedValue({
      cycle_id: '',
      summary: { span_count: 7 },
    } as never);
    tokenSpy.mockResolvedValue({} as never);
    const selects = document.querySelectorAll('select');
    fireEvent.change(selects[0], { target: { value: 'cyc-201' } });
    fireEvent.change(selects[1], { target: { value: 'EURUSD' } });
    await flushMicrotasks();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(60);
    });
    expect(graphSpy).toHaveBeenCalledWith('cyc-201', 'EURUSD');
  });

  it('handles Run Cycle ConfirmModal and SteerModal workflows (success + error paths)', async () => {
    vi.spyOn(api, 'graphState').mockResolvedValue(makeFullGraphState() as never);
    vi.spyOn(api, 'cycleTraceSummary').mockRejectedValue(new Error('no trace'));
    vi.spyOn(api, 'tokenCycles').mockRejectedValue(new Error('no tokens'));

    await mountGraphPanel();

    // Open ConfirmModal and cancel
    fireEvent.click(screen.getByText('RUN CYCLE'));
    expect(screen.getByText('Execute LangGraph Architecture Cycle')).toBeInTheDocument();
    fireEvent.click(screen.getByText('Cancel'));
    expect(screen.queryByText('Execute LangGraph Architecture Cycle')).not.toBeInTheDocument();

    // Open ConfirmModal and confirm -> success with status
    const triggerSpy = vi.spyOn(api, 'triggerCycle').mockResolvedValueOnce({ status: 'queued' } as never);
    fireEvent.click(screen.getByText('RUN CYCLE'));
    fireEvent.click(screen.getByText('Run Cycle'));
    await flushMicrotasks();
    expect(screen.getByText('Cycle triggered successfully (queued)')).toBeInTheDocument();
    expect(triggerSpy).toHaveBeenCalled();

    // Confirm with missing status ('dispatched') and failure with Error and non-Error
    triggerSpy.mockResolvedValueOnce({} as never);
    fireEvent.click(screen.getByText('RUN CYCLE'));
    fireEvent.click(screen.getByText('Run Cycle'));
    await flushMicrotasks();
    expect(screen.getByText('Cycle triggered successfully (dispatched)')).toBeInTheDocument();

    triggerSpy.mockRejectedValueOnce(new Error('broker offline'));
    fireEvent.click(screen.getByText('RUN CYCLE'));
    fireEvent.click(screen.getByText('Run Cycle'));
    await flushMicrotasks();
    expect(screen.getByText('Trigger failed: broker offline')).toBeInTheDocument();

    triggerSpy.mockRejectedValueOnce('raw trigger fail');
    fireEvent.click(screen.getByText('RUN CYCLE'));
    fireEvent.click(screen.getByText('Run Cycle'));
    await flushMicrotasks();
    expect(screen.getByText('Trigger failed: raw trigger fail')).toBeInTheDocument();

    // Steer modal: open, stopPropagation on dialog, close with CANCEL, then submit success & errors
    fireEvent.click(screen.getByText('STEER DIRECTIVE'));
    expect(screen.getByText('Steer Pipeline Directive')).toBeInTheDocument();
    fireEvent.click(screen.getByText('Steer Pipeline Directive'));
    fireEvent.click(screen.getByText('CANCEL'));
    expect(screen.queryByText('Steer Pipeline Directive')).not.toBeInTheDocument();

    fireEvent.click(screen.getByText('STEER DIRECTIVE'));
    const textarea = screen.getByPlaceholderText(/Prioritize risk containment/);
    const modeSelect = screen.getByDisplayValue('steer (Cycle State Injection)');
    const symInput = screen.getByPlaceholderText('EURUSD, XAUUSD');

    fireEvent.change(textarea, { target: { value: 'Focus on risk gate' } });
    fireEvent.change(modeSelect, { target: { value: 'follow_up' } });
    fireEvent.change(symInput, { target: { value: 'eurusd, xauusd' } });

    const steerSpy = vi.spyOn(api, 'steer').mockResolvedValueOnce({ status: 'ok' } as never);
    fireEvent.click(screen.getByText('DISPATCH STEER'));
    await flushMicrotasks();
    expect(steerSpy).toHaveBeenCalledWith({
      message: 'Focus on risk gate',
      mode: 'follow_up',
      symbols: ['EURUSD', 'XAUUSD'],
    });
    expect(screen.getByText('Steer directive successfully dispatched (follow_up)')).toBeInTheDocument();

    // Submit with empty symbols & Error rejection & string rejection
    fireEvent.click(screen.getByText('STEER DIRECTIVE'));
    fireEvent.change(screen.getByPlaceholderText(/Prioritize risk containment/), { target: { value: 'Hold positions' } });
    steerSpy.mockRejectedValueOnce(new Error('steer rejected'));
    fireEvent.click(screen.getByText('DISPATCH STEER'));
    await flushMicrotasks();
    expect(screen.getByText('Steer failed: steer rejected')).toBeInTheDocument();

    steerSpy.mockRejectedValueOnce('string steer fail');
    fireEvent.click(screen.getByText('DISPATCH STEER'));
    await flushMicrotasks();
    expect(screen.getByText('Steer failed: string steer fail')).toBeInTheDocument();

    // Close steer modal via scrim
    const scrim = document.querySelector('.retro-modal-scrim') as HTMLDivElement;
    fireEvent.click(scrim);
    expect(screen.queryByText('Steer Pipeline Directive')).not.toBeInTheDocument();
  });

  it('covers timers, polling interval, ResizeObserver branches, empty state, API errors, and unmount guard', async () => {
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {});

    let resizeCb: ResizeObserverCallback | null = null;
    const OrigRO = globalThis.ResizeObserver;
    globalThis.ResizeObserver = class MockRO {
      constructor(cb: ResizeObserverCallback) {
        resizeCb = cb;
      }
      observe = vi.fn();
      unobserve = vi.fn();
      disconnect = vi.fn();
    } as unknown as typeof ResizeObserver;

    try {
      let resolveGraph!: (v: unknown) => void;
      const graphSpy = vi.spyOn(api, 'graphState').mockImplementationOnce(
        () =>
          new Promise((res) => {
            resolveGraph = res;
          }) as never,
      );
      vi.spyOn(api, 'cycleTraceSummary').mockResolvedValue(null as never);
      vi.spyOn(api, 'tokenCycles').mockResolvedValue(null as never);

      const { unmount } = render(<GraphVisualizerPanel />);

      // Switch to wide while graphData is null -> covers WIDE_POSITIONS fallback in useMemo & fitGraphToContainer
      fireEvent.click(screen.getByText('LINEAR'));
      fireEvent.click(screen.getByText('COMPACT'));

      // Trigger ResizeObserver while graphData is null and container is 1280x480
      await act(async () => {
        resizeCb?.([], {} as ResizeObserver);
      });

      // Trigger ResizeObserver when container dimensions are 0 -> early return
      setCanvasDimensions(0, 0);
      await act(async () => {
        resizeCb?.([], {} as ResizeObserver);
      });
      setCanvasDimensions(1280, 480);

      // Resolve with running status + minimal optional fields + copy timer + poll + trigger timers
      const full = makeFullGraphState({
        status: 'running',
        total_duration_ms: undefined,
        total_tokens: undefined as never,
        available_cycles: undefined,
        edges: undefined,
      });

      await act(async () => {
        resolveGraph(full);
        await Promise.resolve();
      });

      // Advance 50ms auto-fit timer
      await act(async () => {
        await vi.advanceTimersByTimeAsync(60);
      });

      // Copy JSON and advance 2000ms timer
      fireEvent.click(screen.getByText('COPY JSON'));
      expect(screen.getByText('COPIED')).toBeInTheDocument();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2050);
      });
      expect(screen.getByText('COPY JSON')).toBeInTheDocument();

      // Trigger cycle and steer timers (1000ms + 6000ms)
      vi.spyOn(api, 'triggerCycle').mockResolvedValueOnce({ status: 'ok' } as never);
      graphSpy.mockResolvedValue(makeFullGraphState() as never);
      fireEvent.click(screen.getByText('RUN CYCLE'));
      fireEvent.click(screen.getByText('Run Cycle'));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(6500);
      });
      expect(screen.queryByText(/Cycle triggered/)).not.toBeInTheDocument();

      // Steer timer clear
      vi.spyOn(api, 'steer').mockResolvedValueOnce({ status: 'ok' } as never);
      fireEvent.click(screen.getByText('STEER DIRECTIVE'));
      fireEvent.change(screen.getByPlaceholderText(/Prioritize risk containment/), { target: { value: 'test timer' } });
      fireEvent.click(screen.getByText('DISPATCH STEER'));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(6500);
      });
      expect(screen.queryByText(/Steer directive/)).not.toBeInTheDocument();

      // Select symbol EURUSD and advance 4000ms interval -> covers selectedSymbol || undefined truthy inside interval
      const selects = document.querySelectorAll('select');
      fireEvent.change(selects[1], { target: { value: 'EURUSD' } });
      await flushMicrotasks();

      // Disable autoFit then fire ResizeObserver
      fireEvent.click(screen.getByText('AUTO-FIT'));
      await act(async () => {
        resizeCb?.([], {} as ResizeObserver);
      });

      // Trigger 4000ms background polling when graphState rejects
      graphSpy.mockRejectedValueOnce(new Error('poll fail'));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(4100);
      });
      expect(errSpy).toHaveBeenCalledWith('Failed to load graph state:', expect.any(Error));
      expect(graphSpy).toHaveBeenCalledWith('cyc-200', 'EURUSD');

      unmount();

      // Undefined nodes & malformed edges -> covers nodes ?? [], e.from ?? '', e.to ?? '', and positions.length === 0
      graphSpy.mockResolvedValueOnce({
        cycle_id: '',
        status: undefined,
        nodes: undefined,
        edges: [{}],
        total_tokens: {},
      } as never);
      const rEmpty = render(<GraphVisualizerPanel />);
      await flushMicrotasks();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(60);
      });
      expect(screen.getByText('No Active Pipeline Cycle')).toBeInTheDocument();
      expect(screen.getByText('IDLE')).toBeInTheDocument();
      // Advance 4000ms while selectedCycle === '' to cover interval falsy selectedCycle branch
      graphSpy.mockResolvedValueOnce({ cycle_id: '', nodes: [], edges: [], total_tokens: {} } as never);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(4100);
      });
      rEmpty.unmount();

      // Unmount while graphState is still pending -> covers !isMountedRef.current guards
      let resolveLate!: (v: unknown) => void;
      graphSpy.mockImplementationOnce(
        () =>
          new Promise((res) => {
            resolveLate = res;
          }) as never,
      );
      const rLate = render(<GraphVisualizerPanel />);
      rLate.unmount();
      act(() => {
        resizeCb?.([], {} as ResizeObserver);
      });
      await act(async () => {
        resolveLate(makeFullGraphState());
        await Promise.resolve();
      });
    } finally {
      globalThis.ResizeObserver = OrigRO;
    }
  });

  it('covers remaining GraphEdge, GraphNode, GraphCanvasSvg, and GraphInspector fallback branches', () => {
    const svgRender = render(
      <svg>
        <GraphEdge
          fromId="risk_gate"
          toId="execution"
          srcPos={{ x: 0, y: 0 }}
          dstPos={{ x: 300, y: 0 }}
          srcNode={{ id: 'risk_gate', name: 'Risk', stage: 'f', status: 'done', tokens: {} }}
          dstNode={{ id: 'execution', name: 'Exec', stage: 'e', status: 'done', tokens: {} }}
          nodeWidth={204}
          nodeHeight={110}
        />
        <GraphEdge
          fromId="a"
          toId="b"
          srcPos={{ x: 0, y: 0 }}
          dstPos={{ x: 300, y: 0 }}
          srcNode={{ id: 'a', name: 'A', stage: 's', status: 'done', tokens: {} }}
          dstNode={{ id: 'b', name: 'B', stage: 's', status: 'running', tokens: {} }}
          nodeWidth={204}
          nodeHeight={110}
        />
        <GraphEdge
          fromId="c"
          toId="d"
          srcPos={{ x: 0, y: 0 }}
          dstPos={{ x: 300, y: 0 }}
          nodeWidth={204}
          nodeHeight={110}
        />
        <GraphNodeComponent
          node={{ id: 'custom_x', name: 'Custom X', stage: 's', status: 'done', tokens: {} }}
          isSelected={false}
          onSelect={() => {}}
          pos={{ x: 10, y: 20 }}
          nodeWidth={204}
          nodeHeight={110}
        />
      </svg>,
    );
    expect(screen.getByText('APPROVED')).toBeInTheDocument();
    expect(screen.getByText('Custom X')).toBeInTheDocument();
    svgRender.unmount();

    const ref = React.createRef<HTMLDivElement>();
    const canvasRender = render(
      <GraphCanvasSvg
        containerRef={ref}
        graphData={{
          cycle_id: 'c1',
          total_tokens: {},
          nodes: undefined,
          edges: [{ from: 'a', to: 'b' }],
        }}
        loading={false}
        layoutMode="wide"
        transform={{ x: 0, y: 0, k: 1 }}
        isPanning={false}
        autoFit={true}
        nodePositions={{ a: { x: 0, y: 0 }, b: { x: 250, y: 0 } }}
        nodeWidth={204}
        nodeHeight={110}
        selectedNodeId={null}
        onSelectNode={() => {}}
        onMouseDown={() => {}}
        onMouseMove={() => {}}
        onMouseUp={() => {}}
        onMouseLeave={() => {}}
      />,
    );
    expect(canvasRender.container.querySelector('svg')).toBeInTheDocument();
    canvasRender.unmount();

    const canvasUnmapped = render(
      <GraphCanvasSvg
        containerRef={ref}
        graphData={{
          cycle_id: 'c2',
          total_tokens: {},
          nodes: [{ id: 'unmapped', name: 'Unmapped', stage: 'x', status: 'pending', tokens: {} }],
          edges: [{ from: 'unmapped', to: 'missing' }],
        }}
        loading={false}
        layoutMode="wide"
        transform={{ x: 0, y: 0, k: 1 }}
        isPanning={false}
        autoFit={true}
        nodePositions={{}}
        nodeWidth={204}
        nodeHeight={110}
        selectedNodeId={null}
        onSelectNode={() => {}}
        onMouseDown={() => {}}
        onMouseMove={() => {}}
        onMouseUp={() => {}}
        onMouseLeave={() => {}}
      />,
    );
    expect(screen.getByText('Unmapped')).toBeInTheDocument();
    canvasUnmapped.unmount();

    const insp1 = render(
      <GraphInspector
        selectedNode={{ id: 'n1', name: 'N1', stage: 's', status: 'done', tokens: {} }}
        onClose={() => {}}
        copied={false}
        onCopyPayload={() => {}}
        cycleTrace={{ cycle_id: '', summary: { span_count: 7 } }}
        cycleTokens={{}}
      />,
    );
    expect(screen.getByText('CYCLE TRACE TELEMETRY — ACTIVE')).toBeInTheDocument();
    expect(screen.getByText('7')).toBeInTheDocument();
    expect(screen.getByText('Workflow')).toBeInTheDocument();
    insp1.unmount();

    const insp2 = render(
      <GraphInspector
        selectedNode={{ id: 'n2', name: 'N2', stage: 's', status: 'done', tokens: {} }}
        onClose={() => {}}
        copied={false}
        onCopyPayload={() => {}}
        cycleTrace={{ cycle_id: 'c-none', summary: {} }}
        cycleTokens={{ total_cost_usd: 0.01, total_tokens: 100 }}
      />,
    );
    expect(screen.getByText('—')).toBeInTheDocument();
    insp2.unmount();
  });
});
