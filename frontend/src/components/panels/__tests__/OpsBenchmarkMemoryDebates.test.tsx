import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { BenchmarkPanel } from '../BenchmarkPanel';
import { DebateOutcomesPanel } from '../DebateOutcomesPanel';
import { MemoryBrowserPanel } from '../MemoryBrowserPanel';
import { api } from '../../../lib/api';
import { sounds } from '../../../lib/soundEffects';
import type {
  BenchmarkComparisonItem,
  BenchmarkLeaderboardItem,
  BenchmarkRunItem,
  BenchmarkTaskItem,
  CandidateLessonItem,
  DebateOutcomeItem,
  DecisionReflectionItem,
  MemorySearchResponse,
  PlaybookHistoryEntry,
  PlaybookRuleItem,
} from '../../../types/openapi';

function makeDeferred<T>() {
  let resolve!: (val: T) => void;
  let reject!: (err: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe('Ops panels: BenchmarkPanel, DebateOutcomesPanel, MemoryBrowserPanel', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(sounds, 'playClick').mockImplementation(() => {});
    vi.spyOn(sounds, 'playAlert').mockImplementation(() => {});
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  describe('BenchmarkPanel & benchmark subcomponents', () => {
    it('handles metadata/runs/leaderboard/compare errors and nullish payloads gracefully', async () => {
      const consoleSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
      const tasksSpy = vi.spyOn(api, 'benchmarkTasks').mockRejectedValueOnce(new Error('tasks down')).mockResolvedValueOnce({} as never);
      const modelsSpy = vi.spyOn(api, 'benchmarkModels').mockRejectedValueOnce(new Error('models down')).mockResolvedValueOnce({} as never);
      const runsSpy = vi.spyOn(api, 'benchmarkRuns').mockRejectedValueOnce(new Error('runs down')).mockResolvedValueOnce({} as never);
      const lbSpy = vi.spyOn(api, 'benchmarkLeaderboard').mockRejectedValueOnce(new Error('lb down')).mockResolvedValueOnce({} as never);
      const cmpSpy = vi.spyOn(api, 'benchmarkCompare').mockRejectedValueOnce(new Error('cmp down')).mockResolvedValueOnce({ task_id: 'stage1_fundamental' });

      const { unmount } = render(<BenchmarkPanel />);
      await waitFor(() => expect(consoleSpy).toHaveBeenCalledTimes(4));
      expect(screen.getByText('No Registered Models')).toBeInTheDocument();
      expect(screen.getByText('No Evaluation Results for This Role')).toBeInTheDocument();
      unmount();

      // Second render with undefined response arrays
      render(<BenchmarkPanel />);
      await waitFor(() => expect(cmpSpy).toHaveBeenCalledTimes(2));
      expect(tasksSpy).toHaveBeenCalledTimes(2);
      expect(modelsSpy).toHaveBeenCalledTimes(2);
      expect(runsSpy).toHaveBeenCalledTimes(2);
      expect(lbSpy).toHaveBeenCalledTimes(2);
      expect(screen.getByText('No Registered Models')).toBeInTheDocument();

      // Switch to Run History when no run is selected -> Latest header + Select Run EmptyState
      fireEvent.click(screen.getByRole('button', { name: 'Run History' }));
      expect(screen.getByText('Markdown Run Report #Latest')).toBeInTheDocument();
      expect(screen.getByText('Select Run')).toBeInTheDocument();
    }, 20_000);

    it('compares models, opens detail modal, and views leaderboard & run history', async () => {
      const consoleSpy = vi.spyOn(console, 'error').mockImplementation(() => {});

      const tasks: BenchmarkTaskItem[] = [
        { id: 'stage1_fundamental', category: 'macro', mode: 'eval' },
        { id: 'stage2_tactical', category: 'tactical', mode: 'live' },
      ];
      const runs: BenchmarkRunItem[] = [
        { id: 101, is_running: false, tasks_count: 5, models_count: 3, started_at: '2026-11-20T10:00:00Z' },
        { id: 102, is_running: true, tasks_count: 2, models_count: 2, started_at: null },
        { id: 103, is_running: false, tasks_count: 1, models_count: 1, started_at: '2026-11-21T10:00:00Z' },
      ];
      const leaderboard: BenchmarkLeaderboardItem[] = [
        { model_name: 'gemini-3.8-flash', avg_score: 0.9, pass_rate_pct: 95, avg_latency_s: 1.1, avg_cost_usd: 0.0012, total_tasks: 20 },
        { model_name: 'gpt-5', avg_score: 0.65, pass_rate_pct: 70, avg_latency_s: 2.3, avg_cost_usd: 0.0045, total_tasks: 20 },
        { model_name: 'qwen-72b', avg_score: 0.3, pass_rate_pct: 30, avg_latency_s: 3.1, avg_cost_usd: 0.0004, total_tasks: 20 },
        { model_name: 'unmeasured-model' },
      ];
      const comparisonsMain: BenchmarkComparisonItem[] = [
        {
          id: 1,
          task_id: 'stage1_fundamental',
          model_name: 'gemini-3.8-flash',
          provider_route: 'direct',
          score: 0.92,
          latency_s: 1.25,
          cost_usd_no_cache: 0.0024,
          cost_usd_with_cache: 0.0012,
          input_tokens: 1200,
          output_tokens: 300,
          error: null,
        },
        {
          id: 2,
          task_id: 'stage1_fundamental',
          model_name: 'gpt-5',
          provider_route: '',
          provider: 'openai',
          score: 0.6,
          latency_s: 2.5,
          cost_usd_no_cache: 0.005,
          cost_usd_with_cache: 0.003,
          input_tokens: 900,
          output_tokens: 210,
          error: null,
        },
        {
          id: 3,
          task_id: 'stage1_fundamental',
          model_name: 'qwen-72b',
          provider_route: '',
          provider: null,
          score: 0.3,
          latency_s: 3.1,
          cost_usd_no_cache: 0.001,
          cost_usd_with_cache: 0.0005,
          input_tokens: 800,
          output_tokens: 150,
          error: null,
        },
        {
          id: 4,
          task_id: 'stage1_fundamental',
          model_name: 'broken-model',
          provider_route: 'openrouter',
          score: null,
          error: 'Rate limit exceeded',
        },
        {
          id: 5,
          task_id: 'stage1_fundamental',
          model_name: 'null-score-no-err',
          provider_route: 'groq',
          score: null,
          error: null,
          latency_s: 0,
          cost_usd_no_cache: 0,
          cost_usd_with_cache: 0,
        },
      ];
      const comparisonsZero: BenchmarkComparisonItem[] = [
        {
          id: 99,
          task_id: 'stage2_tactical',
          model_name: 'zero-score-model',
          provider_route: '9router',
          score: 0,
          error: null,
        },
        {
          id: 100,
          task_id: 'stage2_tactical',
          model_name: 'zero-score-model-2',
          provider_route: '9router',
          score: 0,
          error: null,
        },
      ];

      vi.spyOn(api, 'benchmarkTasks').mockResolvedValue({ tasks, categories: ['macro', 'tactical'] });
      vi.spyOn(api, 'benchmarkModels').mockResolvedValue({ candidates: ['gemini-3.8-flash'] });
      vi.spyOn(api, 'benchmarkRuns').mockResolvedValue({ runs });
      vi.spyOn(api, 'benchmarkLeaderboard').mockResolvedValue({ leaderboard });
      const runDetailSpy = vi
        .spyOn(api, 'benchmarkRunDetail')
        .mockResolvedValueOnce({ report_markdown: '# Run 101 Markdown Report' })
        .mockResolvedValueOnce({ report_markdown: '' })
        .mockRejectedValueOnce(new Error('Run detail missing'));

      const compareDeferred = makeDeferred<{ task_id: string; comparisons: BenchmarkComparisonItem[] }>();
      const compareSpy = vi
        .spyOn(api, 'benchmarkCompare')
        .mockReturnValueOnce(compareDeferred.promise)
        .mockResolvedValueOnce({ task_id: 'stage2_tactical', comparisons: comparisonsZero })
        .mockResolvedValue({ task_id: 'stage1_fundamental', comparisons: comparisonsMain });

      const { container } = render(<BenchmarkPanel />);

      expect(await screen.findByText('Loading model evaluation comparisons...')).toBeInTheDocument();

      await act(async () => {
        compareDeferred.resolve({ task_id: 'stage1_fundamental', comparisons: comparisonsMain });
        await Promise.resolve();
        await Promise.resolve();
      });

      expect(screen.getByText('HIGHEST ACCURACY / QUALITY')).toBeInTheDocument();
      expect(screen.getByText('★ TOP QUALITY')).toBeInTheDocument();
      expect(screen.getByText('FASTEST')).toBeInTheDocument();
      expect(screen.getByText('OPENAI')).toBeInTheDocument();
      expect(screen.getAllByText('DIRECT').length).toBeGreaterThanOrEqual(2);
      expect(screen.getByText('ERROR')).toBeInTheDocument();
      expect(screen.getByText('- / 10')).toBeInTheDocument();

      // Open detail modal for non-error row then error row
      const detailButtons = screen.getAllByText('Detail');
      fireEvent.click(detailButtons[0]);
      expect(screen.getByText('Result Detail: gemini-3.8-flash on stage1_fundamental')).toBeInTheDocument();
      fireEvent.click(screen.getByText('✕'));

      fireEvent.click(detailButtons[3]);
      expect(screen.getByText('Rate limit exceeded')).toBeInTheDocument();
      fireEvent.click(screen.getByText('✕'));

      // Switch category to TACTICAL and task to stage2_tactical (tests zero-score summary fallbacks)
      fireEvent.click(screen.getByText('ALL'));
      fireEvent.click(screen.getByText('TACTICAL'));
      const taskSelect = container.querySelector('select')!;
      fireEvent.change(taskSelect, { target: { value: 'stage2_tactical' } });
      await waitFor(() => expect(compareSpy).toHaveBeenCalledWith('stage2_tactical'));
      expect(await screen.findByText('- / 10')).toBeInTheDocument();

      // Check Global Leaderboard & Run History tabs
      fireEvent.click(screen.getByText('Global Leaderboard'));
      expect(screen.getByText('Aggregate Model Leaderboard (All Tasks)')).toBeInTheDocument();
      expect(screen.getByText('unmeasured-model')).toBeInTheDocument();

      fireEvent.click(screen.getByText('Run History'));
      expect(screen.getByText('# Run 101 Markdown Report')).toBeInTheDocument();
      expect(screen.getByText('RUNNING')).toBeInTheDocument();

      fireEvent.click(screen.getByText('Run #102'));
      expect(await screen.findByText('Select Run')).toBeInTheDocument();

      fireEvent.click(screen.getByText('Run #103'));
      await waitFor(() => expect(runDetailSpy).toHaveBeenCalledWith(103));
      expect(consoleSpy).toHaveBeenCalled();
    }, 20_000);

    it('configures wizard categories, model families, custom models, routers, and execution options', async () => {
      const candidates = [
        'gemini-3.8-flash',
        'gemini-3.8-pro',
        'gpt-5',
        'o1-mini',
        'o3-mini',
        'o4-mini',
        'claude-4-sonnet',
        'deepseek-v3',
        'groq-llama',
        'qwen-72b',
        'mistral-large',
      ];
      vi.spyOn(api, 'benchmarkTasks').mockResolvedValue({
        tasks: [{ id: 'stage1_fundamental', category: 'macro', mode: 'eval' }],
        categories: ['macro'],
      });
      vi.spyOn(api, 'benchmarkModels').mockResolvedValue({ candidates });
      vi.spyOn(api, 'benchmarkRuns').mockResolvedValue({ runs: [] });
      vi.spyOn(api, 'benchmarkLeaderboard').mockResolvedValue({ leaderboard: [] });
      vi.spyOn(api, 'benchmarkCompare').mockResolvedValue({ task_id: 'stage1_fundamental', comparisons: [] });

      render(<BenchmarkPanel />);
      expect(await screen.findByText(/GOOGLE GEMINI/)).toBeInTheDocument();

      // Collapse and re-expand Google Gemini family
      const geminiHeader = screen.getByText(/GOOGLE GEMINI/).closest('button')!;
      fireEvent.click(geminiHeader);
      expect(geminiHeader).toHaveAttribute('aria-expanded', 'false');
      fireEvent.click(geminiHeader);
      expect(geminiHeader).toHaveAttribute('aria-expanded', 'true');

      // Toggle models & Reset Selection
      fireEvent.click(screen.getByText('gpt-5'));
      fireEvent.click(screen.getByText('gemini-3.8-flash'));
      fireEvent.click(screen.getByText('Reset Selection'));

      // Custom model input: ignore blank & non-Enter key, add via Enter, ignore duplicate via button
      const customInput = screen.getByPlaceholderText(/Or enter\/select custom model name/i);
      fireEvent.change(customInput, { target: { value: '   ' } });
      fireEvent.click(screen.getByText('+ Add Model'));
      fireEvent.change(customInput, { target: { value: 'custom-alpha' } });
      fireEvent.keyDown(customInput, { key: 'a' });
      fireEvent.keyDown(customInput, { key: 'Enter' });
      expect(screen.getByText('(1 models selected)')).toBeInTheDocument();

      fireEvent.change(customInput, { target: { value: 'custom-alpha' } });
      fireEvent.click(screen.getByText('+ Add Model'));
      expect(screen.getByText('(1 models selected)')).toBeInTheDocument();

      // Provider selection, fixture toggle, concurrency change + invalid fallback to 4
      fireEvent.click(screen.getByText(/○\s*OpenRouter/));
      fireEvent.click(screen.getByText(/○\s*Groq Cloud/));
      fireEvent.click(screen.getByLabelText(/Use Realistic Benchmark Fixture/i));
      const concInput = screen.getByRole('spinbutton');
      fireEvent.change(concInput, { target: { value: '2' } });
      fireEvent.change(concInput, { target: { value: '' } });
      expect(concInput).toHaveValue(4);
    }, 20_000);

    it('executes benchmark run with errors, 15-poll completion loop, re-trigger, and unmount cleanup', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: false });
      vi.spyOn(api, 'benchmarkTasks').mockResolvedValue({
        tasks: [{ id: 'stage1_fundamental', category: 'macro', mode: 'eval' }],
        categories: ['macro'],
      });
      vi.spyOn(api, 'benchmarkModels').mockResolvedValue({ candidates: ['gemini-3.8-flash'] });
      const runsSpy = vi.spyOn(api, 'benchmarkRuns').mockResolvedValue({
        runs: [{ id: 101, is_running: false, tasks_count: 1, models_count: 1, started_at: '2026-11-20T10:00:00Z' }],
      });
      vi.spyOn(api, 'benchmarkRunDetail').mockResolvedValue({ report_markdown: '# Report' });
      vi.spyOn(api, 'benchmarkLeaderboard').mockResolvedValue({ leaderboard: [] });
      vi.spyOn(api, 'benchmarkCompare').mockResolvedValue({ task_id: 'stage1_fundamental', comparisons: [] });
      const triggerSpy = vi
        .spyOn(api, 'benchmarkRunTrigger')
        .mockRejectedValueOnce(new Error('Queue full'))
        .mockRejectedValueOnce('raw trigger fail')
        .mockResolvedValue({ message: 'Benchmark queued successfully' });

      const { unmount } = render(<BenchmarkPanel />);
      await act(async () => {
        await Promise.resolve();
        await Promise.resolve();
      });

      const runBtn = screen.getByRole('button', { name: /Run Benchmark \(1 Models\)/i });

      // Error + dismiss
      fireEvent.click(runBtn);
      await act(async () => {
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(screen.getByText('Error: Queue full')).toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: '✕' }));

      // non-Error
      fireEvent.click(runBtn);
      await act(async () => {
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(screen.getByText('Error: raw trigger fail')).toBeInTheDocument();

      // Success + 15 polling ticks
      fireEvent.click(runBtn);
      await act(async () => {
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(triggerSpy).toHaveBeenCalledTimes(3);
      expect(screen.getByText(/Benchmark Execution in Progress\.\.\. — Evaluating: gemini-3\.8-flash/)).toBeInTheDocument();

      for (let i = 0; i < 15; i += 1) {
        await act(async () => {
          vi.advanceTimersByTime(4000);
          await Promise.resolve();
          await Promise.resolve();
        });
      }
      expect(screen.queryByText(/Benchmark Execution in Progress/)).not.toBeInTheDocument();
      expect(runsSpy).toHaveBeenCalledTimes(3);

      // Start second run while pollIntervalRef.current is populated, then unmount while running
      fireEvent.click(screen.getByRole('button', { name: /Run Benchmark \(1 Models\)/i }));
      await act(async () => {
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(screen.getByText(/Benchmark Execution in Progress/)).toBeInTheDocument();
      unmount();
    }, 20_000);
  });

  describe('DebateOutcomesPanel & DebateOutcomeCard', () => {
    it('handles load failures and empty outcomes', async () => {
      const consoleSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
      vi.spyOn(api, 'debateOutcomes').mockRejectedValueOnce(new Error('debate offline'));

      render(<DebateOutcomesPanel />);
      expect(await screen.findByText('Bull vs. Bear Dialectic Adjudication')).toBeInTheDocument();
      expect(consoleSpy).toHaveBeenCalled();
      expect(screen.getByText('No dialectic debate outcomes found matching filter.')).toBeInTheDocument();

      // Refresh returning undefined items
      vi.spyOn(api, 'debateOutcomes').mockResolvedValueOnce({});
      fireEvent.click(screen.getByRole('button', { name: 'Refresh Debates' }));
      await waitFor(() => expect(screen.getByText('0.0%')).toBeInTheDocument());
    });

    it('renders all verdict metrics, card variations, keyboard/click expand, filtering, and refresh', async () => {
      const items: DebateOutcomeItem[] = [
        {
          id: 1,
          symbol: 'EURUSD',
          decision: 'buy',
          confidence: 0.85,
          confluence_score: 8.5,
          risk_multiplier: 1.25,
          execution_status: 'EXECUTED',
          generated_at: '2026-11-24T01:00:00Z',
          debate_bull_thesis: 'Rate differential expanding',
          debate_bear_dissent: 'Resistance overhead',
          debate_verdict: 'APPROVE_LONG',
          debate_reason: 'High conviction confluence',
          rationale: 'Phase 1: Macro alignment\nPhase 2: Execution trigger',
          specialist_adjudication: {
            macro_view: {
              stance: 'bullish',
              check: 'fail',
              vix_spot: 18.459999084472656,
              cycle_count: 5,
              spread: 0.00018,
              empty_val: null,
              bad_num: Number.NaN,
              tags: ['TW_CREDIT_STABLE', 'TW_VOL_CONTANGO'],
              empty_tags: [],
              flag_yes: true,
              flag_no: false,
              summary_prose: 'This is a long narrative summary paragraph that must not be title-cased or truncated weirdly.',
            },
            specialists: {
              specialist_technical: { stance: 'SUPPORT', summary: 'Overbought RSI2 confirms sweep sell' },
              specialist_sentiment: { stance: 'NEUTRAL' },
              specialist_macro: { rationale: 'Contracting liquidity headwind' },
              specialist_extra: { score: 8, tier: 'HIGH' },
              specialist_empty: { nested: {} },
            },
            gate_ok: true,
            blocked: false,
            reviewed_at: '2026-11-24T01:00:00Z',
            note: 'clean_breakout',
          },
        },
        {
          id: 2,
          symbol: 'XAUUSD',
          decision: 'sell',
          confidence: 75,
          confluence_score: 7.0,
          risk_multiplier: null,
          execution_status: 'REJECTED',
          generated_at: null,
          debate_bull_thesis: null,
          debate_bear_dissent: null,
          debate_verdict: null,
          debate_reason: null,
          rationale: 'Exhaustion near ATH',
          specialist_adjudication: 'Plain string adjudication verdict',
        },
        {
          id: 3,
          symbol: 'GBPUSD',
          decision: '',
          confidence: null,
          confluence_score: null,
          risk_multiplier: null,
          execution_status: 'PENDING',
          generated_at: null,
          debate_verdict: null,
          debate_reason: 'Identical rationale',
          rationale: 'Identical rationale',
          specialist_adjudication: null,
        },
        {
          id: 4,
          symbol: '',
          decision: 'hold',
          confidence: 0,
          confluence_score: 0,
          debate_verdict: null,
          debate_reason: null,
          rationale: null,
          specialist_adjudication: null,
        },
      ];

      const lowConvItems: DebateOutcomeItem[] = [
        {
          id: 10,
          symbol: 'USDJPY',
          decision: 'hold',
          confidence: 40,
          confluence_score: 3,
        },
      ];

      const highConvItems: DebateOutcomeItem[] = [
        {
          id: 11,
          symbol: 'EURUSD',
          decision: 'buy',
          confidence: 0.9,
          confluence_score: 9,
        },
      ];

      const deferredRefresh = makeDeferred<{ items: DebateOutcomeItem[] }>();
      const outcomesSpy = vi
        .spyOn(api, 'debateOutcomes')
        .mockResolvedValueOnce({ items })
        .mockReturnValueOnce(deferredRefresh.promise)
        .mockResolvedValueOnce({ items: lowConvItems })
        .mockResolvedValueOnce({ items: highConvItems });

      render(<DebateOutcomesPanel />);

      expect(await screen.findByText('EURUSD')).toBeInTheDocument();
      // First item auto-expanded — verifies nested specialist unpacking (no "Object Object")
      expect(screen.getByText(/Chief Risk Judge · APPROVE LONG/i)).toBeInTheDocument();
      expect(screen.getByText('Detailed Synthesis & Regime Audit')).toBeInTheDocument();
      expect(screen.getByText(/Specialist Adjudication Matrix/i)).toBeInTheDocument();
      expect(screen.queryByText(/Object Object/i)).not.toBeInTheDocument();
      expect(screen.getByText(/SUPPORT — Overbought RSI2 confirms sweep sell/)).toBeInTheDocument();

      // Collapse item 1 via click
      const cardButtons = screen.getAllByRole('button');
      const card1 = cardButtons.find((el) => el.textContent?.includes('EURUSD'))!;
      fireEvent.click(card1);
      expect(screen.queryByText('Record #1')).not.toBeInTheDocument();

      // Refresh while collapsed -> resolves -> re-expands items[0].id
      fireEvent.click(screen.getByRole('button', { name: 'Refresh Debates' }));
      expect(screen.getByRole('button', { name: 'Refresh Debates' })).toBeDisabled();
      await act(async () => {
        deferredRefresh.resolve({ items });
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(screen.getByText('Record #1')).toBeInTheDocument();

      // Keyboard navigation on card 2 (Tab ignored, Enter expands, Space collapses)
      const card2 = screen.getAllByRole('button').find((el) => el.textContent?.includes('XAUUSD'))!;
      fireEvent.keyDown(card2, { key: 'Tab' });
      expect(screen.queryByText('Record #2')).not.toBeInTheDocument();
      fireEvent.keyDown(card2, { key: 'Enter' });
      expect(screen.getByText('Record #2')).toBeInTheDocument();
      expect(screen.getByText('Plain string adjudication verdict')).toBeInTheDocument();
      expect(screen.getByText(/Chief Risk Judge · SELL/i)).toBeInTheDocument();
      fireEvent.keyDown(card2, { key: ' ' });
      expect(screen.queryByText('Record #2')).not.toBeInTheDocument();

      // Expand card 3 (identical rationale/debate_reason -> no detailed synthesis) and card 4 (no verdict -> HOLD)
      const card3 = screen.getAllByRole('button').find((el) => el.textContent?.includes('GBPUSD'))!;
      fireEvent.click(card3);
      expect(screen.getByText('Record #3')).toBeInTheDocument();
      expect(screen.queryByText('Detailed Synthesis & Regime Audit')).not.toBeInTheDocument();

      const card4 = screen.getAllByRole('button').find((el) => el.textContent?.includes('HOLD') && !el.textContent?.includes('GBPUSD'))!;
      fireEvent.click(card4);
      expect(screen.getByText(/Chief Risk Judge · HOLD/i)).toBeInTheDocument();

      // Symbol filter: match XAUUSD, then no match
      const filterInput = screen.getByPlaceholderText('Filter instrument...');
      fireEvent.change(filterInput, { target: { value: 'XAU' } });
      expect(screen.getByText('XAUUSD')).toBeInTheDocument();
      expect(screen.queryByText('EURUSD')).not.toBeInTheDocument();

      fireEvent.change(filterInput, { target: { value: 'ZZZZ' } });
      expect(screen.getByText('No dialectic debate outcomes found matching filter.')).toBeInTheDocument();

      // Refresh while expanded -> keeps expandedId and tests < 70% then >= 70% conviction color
      fireEvent.change(filterInput, { target: { value: '' } });
      fireEvent.click(screen.getByRole('button', { name: 'Refresh Debates' }));
      await waitFor(() => expect(outcomesSpy).toHaveBeenCalledTimes(3));
      expect(screen.getByText('40.0%')).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: 'Refresh Debates' }));
      await waitFor(() => expect(outcomesSpy).toHaveBeenCalledTimes(4));
      expect(screen.getByText('90.0%')).toBeInTheDocument();
    }, 20_000);
  });

  describe('MemoryBrowserPanel & memory subcomponents', () => {
    it('renders reflections, filters, lessons, and search workflows', async () => {
      const consoleSpy = vi.spyOn(console, 'error').mockImplementation(() => {});

      const reflections: DecisionReflectionItem[] = [
        {
          id: 1,
          symbol: 'EURUSD',
          decision: 'buy',
          outcome_pnl_usd: 250,
          alpha_return: 0.035,
          exit_reason: 'Take Profit',
          outcome_process_classification: 'good_process_good_outcome',
          macro_thesis_correct: true,
          process_was_sound: true,
          debate_verdict: 'BUY',
          rationale_summary: 'Fed dovish shift',
          reflection_text: 'Entered on pullback',
          specific_lesson: 'Let winners run',
          next_trade_adjustment: 'Keep 2R TP',
        },
        {
          id: 2,
          symbol: 'XAUUSD',
          decision: 'sell',
          outcome_pnl_usd: -120,
          alpha_return: -0.015,
          outcome_process_classification: 'good_process_bad_outcome',
          macro_thesis_correct: false,
          process_was_sound: false,
          reflection_text: null,
          specific_lesson: 'Respect Asian range',
        },
        {
          id: 3,
          symbol: 'GBPUSD',
          decision: 'buy',
          is_paper_whatif: true,
          whatif_reason: 'Spread too wide',
          outcome_process_classification: 'bad_process_good_outcome',
        },
        {
          id: 4,
          symbol: 'USDJPY',
          decision: 'sell',
          is_paper_whatif: true,
          whatif_reason: null,
          outcome_process_classification: 'bad_process_bad_outcome',
        },
        {
          id: 5,
          symbol: 'AUDUSD',
          decision: 'hold',
          outcome_pnl_usd: 0,
          outcome_process_classification: 'novel_edge_case',
        },
        {
          id: 6,
          symbol: 'NZDUSD',
          decision: 'hold',
          outcome_pnl_usd: 0,
          outcome_process_classification: null,
        },
      ];

      const lessons: CandidateLessonItem[] = [
        {
          id: 11,
          symbol: 'EURUSD',
          status: 'promoted',
          condition_tags: 'LONDON_OPEN',
          evaluated_trades_count: 14,
          win_rate_delta: 0.12,
          sharpe_delta: 0.45,
          lesson_text: 'Fade Asia sweep in London',
        },
        {
          id: 12,
          symbol: 'XAUUSD',
          status: 'shadow',
          evaluated_trades_count: 5,
          win_rate_delta: -0.08,
          sharpe_delta: -0.2,
          lesson_text: 'Avoid CPI pre-release',
          rejection_reason: 'Insufficient sample size',
        },
        {
          id: 13,
          symbol: 'GBPUSD',
          status: 'rejected',
          evaluated_trades_count: 2,
          lesson_text: 'Minor heuristic',
        },
      ];

      const searchMatch: MemorySearchResponse = {
        query: 'pullback',
        total_matches: 4,
        reflections: [
          {
            id: 1,
            symbol: 'EURUSD',
            decision: 'buy',
            outcome_pnl_usd: 150,
            reflection_text: 'Matched reflection text',
            next_trade_adjustment: 'Tighten trail',
          },
          {
            id: 2,
            symbol: 'XAUUSD',
            decision: 'sell',
            outcome_pnl_usd: -40,
            specific_lesson: 'Matched specific lesson',
          },
          {
            id: 3,
          },
        ],
        lessons: [
          { id: 1, symbol: 'EURUSD', status: 'promoted', win_rate_delta: 0.1, lesson_text: 'Promoted lesson' },
          { id: 2, symbol: 'XAUUSD', status: 'shadow', win_rate_delta: 0.05, lesson_text: 'Shadow lesson' },
          { id: 3, lesson_text: 'Fallback lesson' },
        ],
      };

      const searchEmpty: MemorySearchResponse = {
        query: 'nothing',
        total_matches: 0,
      };

      const reflSpy = vi
        .spyOn(api, 'memoryReflections')
        .mockRejectedValueOnce(new Error('DB offline'))
        .mockResolvedValueOnce(reflections)
        .mockResolvedValueOnce('bad-non-array' as never)
        .mockResolvedValue(reflections);

      const lessonsSpy = vi
        .spyOn(api, 'memoryLessons')
        .mockResolvedValueOnce('not-array' as never)
        .mockResolvedValue(lessons);

      const searchSpy = vi
        .spyOn(api, 'memorySearch')
        .mockResolvedValueOnce(searchMatch)
        .mockResolvedValue(searchEmpty);

      render(<MemoryBrowserPanel />);
      await waitFor(() => expect(consoleSpy).toHaveBeenCalled());
      expect(screen.getByText('No decision reflections matching current filter criteria.')).toBeInTheDocument();

      // Refresh -> loads reflections
      fireEvent.click(screen.getByRole('button', { name: 'Refresh memory records' }));
      expect(await screen.findByText('Earned Win')).toBeInTheDocument();
      expect(screen.getByText('Bad Break')).toBeInTheDocument();
      expect(screen.getByText('Dumb Luck')).toBeInTheDocument();
      expect(screen.getByText('Deserved Loss')).toBeInTheDocument();
      expect(screen.getByText('NOVEL_EDGE_CASE')).toBeInTheDocument();
      expect(screen.getByText('What-If: Spread too wide')).toBeInTheDocument();
      expect(screen.getByText('What-If: Unexecuted')).toBeInTheDocument();

      // Switch reflection filter modes & symbol
      fireEvent.click(screen.getByRole('button', { name: 'Winners' }));
      await waitFor(() => expect(reflSpy).toHaveBeenCalledWith({ symbol: undefined, profitable_only: true, whatif_only: undefined, limit: 50 }));
      expect(screen.getByText('No decision reflections matching current filter criteria.')).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: 'Losers' }));
      fireEvent.click(screen.getByRole('button', { name: 'What-Ifs' }));
      const symbolSelect = screen.getByLabelText('Filter memory by asset');
      fireEvent.change(symbolSelect, { target: { value: 'XAUUSD' } });
      await waitFor(() => expect(reflSpy).toHaveBeenCalledWith({ symbol: 'XAUUSD', profitable_only: undefined, whatif_only: true, limit: 50 }));

      // Lessons mode (non-array empty then populated)
      fireEvent.click(screen.getByRole('button', { name: 'Lessons' }));
      expect(await screen.findByText('No empirical candidate lessons recorded for XAUUSD.')).toBeInTheDocument();
      fireEvent.change(symbolSelect, { target: { value: 'ALL' } });
      expect(await screen.findByText('Fade Asia sweep in London')).toBeInTheDocument();
      expect(screen.getByText('Insufficient sample size')).toBeInTheDocument();
      expect(lessonsSpy).toHaveBeenCalledTimes(2);

      // Search mode (<2 chars ignored, >=2 triggers search, form submit, 0-match, clear)
      const searchInput = screen.getByPlaceholderText('Search memories...');
      fireEvent.change(searchInput, { target: { value: 'a' } });
      fireEvent.change(searchInput, { target: { value: 'pullback' } });
      expect(await screen.findByText('Matching Reflections (3)')).toBeInTheDocument();
      expect(screen.getByText('No detailed text available.')).toBeInTheDocument();
      expect(screen.getByText('Matching Lessons (3)')).toBeInTheDocument();

      // Form submit hits searchEmpty (0 matches) with non-ALL symbol
      fireEvent.change(symbolSelect, { target: { value: 'XAUUSD' } });
      await waitFor(() => expect(searchSpy).toHaveBeenNthCalledWith(2, 'pullback', 'XAUUSD'));
      fireEvent.submit(searchInput.closest('form')!);
      expect(await screen.findByText('No memory entries matched the search query.')).toBeInTheDocument();

      // Clear search first, then reset symbol to ALL -> returns to lessons, then switch back to Reflections & All chip
      fireEvent.click(screen.getByLabelText('Clear search'));
      expect(await screen.findByText('Fade Asia sweep in London')).toBeInTheDocument();
      fireEvent.change(symbolSelect, { target: { value: 'ALL' } });
      fireEvent.click(screen.getByRole('button', { name: 'Reflections' }));
      fireEvent.click(screen.getByRole('button', { name: 'All' }));
      await waitFor(() => expect(screen.getByText('Entered on pullback')).toBeInTheDocument());
    }, 20_000);

    it('renders playbooks, revision history, and rollback workflows', async () => {
      vi.spyOn(console, 'error').mockImplementation(() => {});

      const playbooks: PlaybookRuleItem[] = [
        {
          id: 21,
          symbol: 'XAUUSD',
          status: 'golden',
          rule_hash: 'abcdef1234567890',
          times_triggered: 18,
          wins_count: 12,
          losses_count: 6,
          win_rate: 0.667,
          total_pnl: 1420.5,
          rule_text: 'Long pullback on DXY rejection',
          last_triggered_at: '2026-11-23T15:00:00Z',
        },
        {
          id: 22,
          symbol: 'EURUSD',
          status: 'deprecated',
          rule_hash: '1234567890abcdef',
          times_triggered: 8,
          wins_count: 2,
          losses_count: 6,
          win_rate: 0.25,
          total_pnl: -310.0,
          rule_text: 'Old breakout rule',
          deprecated_at: '2026-11-20T00:00:00Z',
          deprecation_reason: 'Underperformed in chop',
        },
        {
          id: 23,
          symbol: 'GBPUSD',
          status: 'shadow',
          rule_hash: 'fedcba9876543210',
          times_triggered: 0,
          wins_count: 0,
          losses_count: 0,
          rule_text: 'Candidate rule without metrics',
        },
      ];

      const historyEntries: PlaybookHistoryEntry[] = [
        {
          action: 'rollback',
          author: 'operator',
          playbook_name: 'XAUUSD',
          reason: 'Restore stable weights',
          sha256_hash: 'aaaabbbbccccdddd',
          timestamp: '2026-11-23T12:00:00Z',
        },
        {
          action: 'deprecate',
          author: 'system',
          playbook_name: 'XAUUSD',
          reason: '',
          sha256_hash: '1111222233334444',
          timestamp: '2026-11-22T12:00:00Z',
        },
        {
          action: 'promote',
          author: 'critic',
          playbook_name: 'XAUUSD',
          reason: 'Initial promotion',
          sha256_hash: '9999888877776666',
          timestamp: '2026-11-21T12:00:00Z',
        },
      ];

      vi.spyOn(api, 'memoryReflections').mockResolvedValue([]);
      const playbooksSpy = vi
        .spyOn(api, 'memoryPlaybooks')
        .mockResolvedValueOnce('not-array' as never)
        .mockResolvedValue(playbooks);

      const historySpy = vi
        .spyOn(api, 'playbookHistory')
        .mockRejectedValueOnce(new Error('History error'))
        .mockRejectedValueOnce('raw history err')
        .mockResolvedValueOnce(null as never)
        .mockResolvedValueOnce(historyEntries)
        .mockResolvedValueOnce(null as never)
        .mockResolvedValue(historyEntries);

      const rollbackSpy = vi
        .spyOn(api, 'playbookRollback')
        .mockResolvedValueOnce({ status: 'success', message: 'Reverted cleanly' })
        .mockResolvedValueOnce({ status: 'success', message: '' })
        .mockResolvedValueOnce({ status: 'error', message: 'Hash invalid' })
        .mockResolvedValueOnce({ status: 'error', message: '' })
        .mockRejectedValueOnce(new Error('Rollback rejected'))
        .mockRejectedValueOnce('raw rollback err');

      render(<MemoryBrowserPanel />);
      await waitFor(() => expect(screen.getByText('No decision reflections matching current filter criteria.')).toBeInTheDocument());

      // Playbooks mode (first non-array empty, then populated)
      fireEvent.click(screen.getByRole('button', { name: 'Playbooks' }));
      expect(await screen.findByText('No active playbook rules for All Assets.')).toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: 'Refresh memory records' }));
      expect(await screen.findByText('Long pullback on DXY rejection')).toBeInTheDocument();
      expect(screen.getByText('Underperformed in chop')).toBeInTheDocument();

      // Filter playbooks by USDJPY (0 matching rules -> non-ALL empty branch), then XAUUSD
      fireEvent.change(screen.getByLabelText('Filter memory by asset'), { target: { value: 'USDJPY' } });
      expect(await screen.findByText('No active playbook rules for USDJPY.')).toBeInTheDocument();

      fireEvent.change(screen.getByLabelText('Filter memory by asset'), { target: { value: 'XAUUSD' } });
      await waitFor(() => expect(playbooksSpy).toHaveBeenCalledTimes(4));
      expect(screen.getByText('Long pullback on DXY rejection')).toBeInTheDocument();
      expect(screen.queryByText('Old breakout rule')).not.toBeInTheDocument();

      // Open history: Error -> close -> non-Error -> close -> null entries -> close -> populated entries
      const histBtn = screen.getByRole('button', { name: /Revisions/i });
      fireEvent.click(histBtn);
      expect(await screen.findByText('History error')).toBeInTheDocument();
      fireEvent.click(histBtn);

      fireEvent.click(histBtn);
      expect(await screen.findByText('Failed to fetch playbook history')).toBeInTheDocument();
      fireEvent.click(histBtn);

      fireEvent.click(histBtn);
      expect(await screen.findByText('No version history entries found for XAUUSD.')).toBeInTheDocument();
      fireEvent.click(histBtn);

      fireEvent.click(histBtn);
      expect(await screen.findByText('Active Head')).toBeInTheDocument();
      expect(screen.getByText('Version commit')).toBeInTheDocument();

      // Rollback modal: Cancel -> Confirm success -> Confirm success(empty msg + null history) -> Error status -> empty err status -> Error throw -> raw throw
      fireEvent.click(screen.getAllByRole('button', { name: /Rollback/i })[0]);
      expect(screen.getByText('CONFIRM PLAYBOOK ROLLBACK')).toBeInTheDocument();
      fireEvent.click(screen.getByText('CANCEL'));
      expect(screen.queryByText('CONFIRM PLAYBOOK ROLLBACK')).not.toBeInTheDocument();

      // 1) success with message
      fireEvent.click(screen.getAllByRole('button', { name: /Rollback/i })[0]);
      fireEvent.click(screen.getByText('ROLLBACK RULE'));
      expect(await screen.findByText('Reverted cleanly')).toBeInTheDocument();

      // Close and reopen history to get entries again (since mock #5 returned null!)
      fireEvent.click(histBtn);
      fireEvent.click(histBtn);
      await screen.findByText('Active Head');

      // 2) success with empty message
      fireEvent.click(screen.getAllByRole('button', { name: /Rollback/i })[0]);
      fireEvent.click(screen.getByText('ROLLBACK RULE'));
      expect(await screen.findByText('Rollback successful!')).toBeInTheDocument();

      // 3) error status with message
      fireEvent.click(screen.getAllByRole('button', { name: /Rollback/i })[0]);
      fireEvent.click(screen.getByText('ROLLBACK RULE'));
      expect(await screen.findByText('Hash invalid')).toBeInTheDocument();

      // 4) error status with empty message
      fireEvent.click(screen.getAllByRole('button', { name: /Rollback/i })[0]);
      fireEvent.click(screen.getByText('ROLLBACK RULE'));
      expect(await screen.findByText('Rollback failed.')).toBeInTheDocument();

      // 5) Error throw
      fireEvent.click(screen.getAllByRole('button', { name: /Rollback/i })[0]);
      fireEvent.click(screen.getByText('ROLLBACK RULE'));
      expect(await screen.findByText('Rollback rejected')).toBeInTheDocument();

      // 6) non-Error throw
      fireEvent.click(screen.getAllByRole('button', { name: /Rollback/i })[0]);
      fireEvent.click(screen.getByText('ROLLBACK RULE'));
      expect(await screen.findByText('Rollback execution error.')).toBeInTheDocument();

      expect(rollbackSpy).toHaveBeenCalledTimes(6);
      expect(historySpy).toHaveBeenCalled();
    }, 20_000);
  });
});
