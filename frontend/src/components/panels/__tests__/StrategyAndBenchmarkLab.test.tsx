import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { api } from '../../../lib/api';
import { BacktestPanel } from '../BacktestPanel';
import { BenchmarkPanel } from '../BenchmarkPanel';
import { BacktestAnalyticsStrip } from '../backtest/BacktestAnalyticsStrip';
import { CustomStrategyStudio } from '../backtest/CustomStrategyStudio';
import { BenchmarkQuadrantCard } from '../benchmark/BenchmarkQuadrantCard';

describe('Fase 5 Lab: StrategyBacktestLab & LlmBenchmarkLab 100% coverage', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('covers new Fase 5 api helpers', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(() =>
      Promise.resolve(
        new Response(JSON.stringify({ status: 'ok', indicators: [], strategies: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      )
    );
    await api.backtestIndicators();
    await api.customStrategies();
    await api.customStrategies(true);
    await api.customStrategy('s1');
    await api.createCustomStrategy({ name: 'N', mode: 'visual', symbol: 'XAUUSD', timeframe: 'H1' });
    await api.updateCustomStrategy('s1', { name: 'N2', mode: 'python', symbol: 'XAUUSD', timeframe: 'H1' });
    await api.deleteCustomStrategy('s1');
    await api.validateCustomStrategy({ mode: 'python', python_code: 'def evaluate(b,i): return None' });
    await api.aiDraftStrategy({ prompt: 'Create EMA cross', symbol: 'XAUUSD', timeframe: 'H1', mode: 'python' });
    await api.exportStrategyPython('s1');
    await api.backtestRunAnalytics(10);
    await api.benchmarkApplyWinner({ task_role: 'stage1_fundamental', model_id: 'gpt-5' });
    expect(fetchSpy.mock.calls.length).toBeGreaterThanOrEqual(12);
  });

  it('BacktestAnalyticsStrip renders null, single-point curve, missing mc/pbo, pass, and overfit badges', () => {
    const { container, rerender } = render(<BacktestAnalyticsStrip analytics={null} />);
    expect(container.firstChild).toBeNull();

    rerender(<BacktestAnalyticsStrip analytics={{ run_id: 9 }} />);
    expect(container.firstChild).toBeNull();

    rerender(
      <BacktestAnalyticsStrip
        analytics={{
          run_id: 5,
          equity_curve: [{ timestamp: '2026-11-01' }],
        }}
      />
    );
    expect(screen.getByText('Insufficient points for curve')).toBeInTheDocument();
    expect(screen.getByText('NEED >=8 TRADES')).toBeInTheDocument();

    rerender(
      <BacktestAnalyticsStrip
        analytics={{
          run_id: 6,
          custom_strategy_name: 'SMC Pullback',
          equity_curve: [
            { timestamp: '2026-11-01', equity: 10000 },
            { timestamp: '2026-11-02', equity: 10650 },
          ],
          monte_carlo: { num_simulations: 500, var_95_drawdown_pct: 5.0, var_99_drawdown_pct: 8.1, ruin_probability_pct: 0.0, final_equity_distribution: { p5: 9500, median_p50: 10300, p95: 11000 } },
          cscv_pbo: { pbo: 0.62, is_overfit: true, median_oos_rank: 0.41, n_combinations: 70 },
        }}
      />
    );
    expect(screen.getByLabelText('Equity Curve Sparkline')).toBeInTheDocument();
    expect(screen.getByText('OVERFIT RISK')).toBeInTheDocument();
    expect(screen.getByText('62.0%')).toBeInTheDocument();

    rerender(
      <BacktestAnalyticsStrip
        analytics={{
          run_id: 7,
          custom_strategy_name: 'EMA Pulse',
          symbol: 'XAUUSD',
          timeframe: 'H1',
          equity_curve: [
            { timestamp: '2026-11-01', equity: 10000 },
            { timestamp: '2026-11-02', equity: 10200 },
          ],
          cscv_pbo: { pbo: 0.15, is_overfit: false, median_oos_rank: 0.78, n_combinations: 70 },
        }}
      />
    );
    expect(screen.getByText('PASS')).toBeInTheDocument();
  });

  it('CustomStrategyStudio covers empty state, visual builder, export, AST validate, AI draft, CRUD, error fallbacks, and run', async () => {
    const refreshSpy = vi.fn().mockResolvedValue(undefined);
    const queuedSpy = vi.fn();

    const sampleIndicators = [
      { id: 'close', label: 'Close Price', category: 'Price & Volume', default_key: 'close', params: {} },
      { id: 'rsi', label: 'RSI', category: 'Momentum', default_key: 'rsi_14', params: { period: { type: 'int', default: 14, min: 2, max: 100 } } },
      { id: 'ema', label: 'EMA', category: 'Trend', default_key: 'ema_21', params: { period: { type: 'int', default: 21, min: 2, max: 300 } } },
    ];
    const savedStrat = {
      id: 'strat_1',
      name: 'Golden RSI',
      description: 'Test',
      mode: 'visual',
      symbol: 'XAUUSD',
      timeframe: 'H1',
      visual_rules: {
        entry_logic: 'ALL',
        long_rules: [{ id: 'r1', left: { indicator: 'rsi', params: { period: 14 } }, op: '<', right: { type: 'constant', value: 30 } }],
        short_rules: [],
        risk: { sl_mode: 'atr', sl_atr_mult: 1.5, tp_atr_mult: 3.0, sl_pct: 1.0, tp_pct: 2.0, risk_per_trade_pct: 1.0, max_holding_bars: 48 },
      },
      compiled_code: 'def evaluate(bars, indicators):\n    return None\n',
      last_validation_status: 'valid',
    };
    const bareStrat = {
      id: 'strat_bare',
      name: 'Bare Entry',
      mode: '',
      symbol: '',
      timeframe: '',
      python_code: 'def evaluate(bars, indicators):\n    return None\n',
      compiled_code: null,
      visual_rules: null,
      last_validation_status: '',
    };
    const pyStrat = {
      id: 'strat_py',
      name: 'PythonStrat',
      mode: 'python',
      symbol: 'GBPUSD',
      timeframe: 'M15',
      python_code: 'def evaluate(bars, indicators):\n    return None\n',
      last_validation_status: 'valid',
    };

    const { rerender } = render(
      <CustomStrategyStudio indicators={[]} strategies={[]} onRefreshStrategies={refreshSpy} onCustomBacktestQueued={queuedSpy} />
    );
    expect(screen.getByText(/No custom strategies saved yet/i)).toBeInTheDocument();

    rerender(
      <CustomStrategyStudio
        indicators={sampleIndicators}
        strategies={[savedStrat, bareStrat, pyStrat]}
        onRefreshStrategies={refreshSpy}
        onCustomBacktestQueued={queuedSpy}
      />
    );

    // Load saved visual, python & bare strategies
    fireEvent.click(screen.getByText('Golden RSI'));
    expect(screen.getByDisplayValue('Golden RSI')).toBeInTheDocument();
    fireEvent.click(screen.getByText('PythonStrat'));
    expect(screen.getByLabelText('Python Strategy Code')).toBeInTheDocument();
    fireEvent.click(screen.getByText('Bare Entry'));
    fireEvent.click(screen.getByText('PYTHON CODE'));
    expect(screen.getByLabelText('Python Strategy Code')).toBeInTheDocument();
    fireEvent.click(screen.getByText('VISUAL BUILDER'));

    // New visual, edit all visual rule inputs and toggle constant <-> indicator both ways
    fireEvent.click(screen.getByText('+ VISUAL'));
    fireEvent.change(screen.getByLabelText('Strategy Name'), { target: { value: 'My Trend Rules' } });
    fireEvent.change(screen.getByLabelText('Strategy Symbol'), { target: { value: 'EURUSD' } });
    fireEvent.change(screen.getByLabelText('Strategy Timeframe'), { target: { value: 'H4' } });
    fireEvent.change(screen.getByLabelText('Entry Logic Combinator'), { target: { value: 'ANY' } });
    fireEvent.change(screen.getByLabelText('Entry Logic Combinator'), { target: { value: 'ALL' } });
    fireEvent.change(screen.getByLabelText('SL ATR Multiplier'), { target: { value: '2.0' } });
    fireEvent.change(screen.getByLabelText('SL ATR Multiplier'), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('TP ATR Multiplier'), { target: { value: '4.0' } });
    fireEvent.change(screen.getByLabelText('TP ATR Multiplier'), { target: { value: '' } });

    fireEvent.change(screen.getByLabelText('LONG ENTRY CONDITIONS left indicator'), { target: { value: 'rsi' } });
    fireEvent.change(screen.getAllByLabelText('Left period')[0], { target: { value: '10' } });
    fireEvent.change(screen.getAllByLabelText('Left period')[0], { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('LONG ENTRY CONDITIONS operator'), { target: { value: 'crosses_above' } });
    fireEvent.change(screen.getByLabelText('LONG ENTRY CONDITIONS target type'), { target: { value: 'indicator' } });
    fireEvent.change(screen.getByLabelText('LONG ENTRY CONDITIONS right indicator'), { target: { value: 'ema' } });
    fireEvent.change(screen.getByLabelText('LONG ENTRY CONDITIONS target type'), { target: { value: 'constant' } });
    fireEvent.change(screen.getByLabelText('SHORT ENTRY CONDITIONS constant value'), { target: { value: '' } });
    const addButtons = screen.getAllByText('+ ADD CONDITION');
    fireEvent.click(addButtons[0]);
    fireEvent.change(screen.getAllByLabelText('LONG ENTRY CONDITIONS operator')[0], { target: { value: '>' } });
    fireEvent.click(addButtons[1]);
    fireEvent.click(screen.getByLabelText('Remove rule short-1'));

    // Visual validate branches (ok with compiled code, fail with empty error)
    const valSpy = vi
      .spyOn(api, 'validateCustomStrategy')
      .mockResolvedValueOnce({ valid: false, error: null })
      .mockResolvedValueOnce({ valid: true, compiled_code: 'def evaluate(bars, indicators):\n    return None\n' });
    fireEvent.click(screen.getByText('VALIDATE SANDBOX AST'));
    expect(await screen.findByText('Strategy validation failed.')).toBeInTheDocument();
    fireEvent.click(screen.getByText('VALIDATE SANDBOX AST'));
    expect(await screen.findByText(/AST sandbox security/i)).toBeInTheDocument();

    // Export visual -> Python (raw string error, Error instance, invalid response no error, ok)
    valSpy
      .mockRejectedValueOnce('raw export err')
      .mockRejectedValueOnce(new Error('network down'))
      .mockResolvedValueOnce({ valid: false, error: null })
      .mockResolvedValueOnce({ valid: true, compiled_code: 'def evaluate(bars, indicators):\n    return None\n' });
    fireEvent.click(screen.getByText('EXPORT TO PYTHON'));
    expect(await screen.findByText('Export failed.')).toBeInTheDocument();
    fireEvent.click(screen.getByText('EXPORT TO PYTHON'));
    expect(await screen.findByText('network down')).toBeInTheDocument();
    fireEvent.click(screen.getByText('EXPORT TO PYTHON'));
    expect(await screen.findByText('Could not compile visual rules to Python.')).toBeInTheDocument();
    fireEvent.click(screen.getByText('EXPORT TO PYTHON'));
    expect(await screen.findByText(/Visual rules exported/i)).toBeInTheDocument();

    // Validate in python mode (fail + throw Error + throw raw + valid)
    valSpy
      .mockResolvedValueOnce({ valid: false, error: 'Blocked gi_frame' })
      .mockRejectedValueOnce(new Error('val timeout'))
      .mockRejectedValueOnce('raw val err')
      .mockResolvedValueOnce({ valid: true, compiled_code: null });
    fireEvent.change(screen.getByLabelText('Python Strategy Code'), { target: { value: 'def evaluate(bars, indicators):\n    return "buy"\n' } });
    fireEvent.click(screen.getByText('VALIDATE SANDBOX AST'));
    expect(await screen.findByText('Blocked gi_frame')).toBeInTheDocument();
    fireEvent.click(screen.getByText('VALIDATE SANDBOX AST'));
    expect(await screen.findByText('val timeout')).toBeInTheDocument();
    fireEvent.click(screen.getByText('VALIDATE SANDBOX AST'));
    expect(await screen.findByText('Validation request failed.')).toBeInTheDocument();
    fireEvent.click(screen.getByText('VALIDATE SANDBOX AST'));
    expect(await screen.findByText(/AST sandbox security/i)).toBeInTheDocument();

    // AI Draft validation (<5 chars), reject Error + raw string, invalid null err, valid visual + python
    fireEvent.click(screen.getByText('GENERATE AI DRAFT'));
    expect(screen.getByText(/at least 5 characters/i)).toBeInTheDocument();

    vi.spyOn(api, 'aiDraftStrategy')
      .mockRejectedValueOnce(new Error('LLM timeout'))
      .mockRejectedValueOnce('raw llm err')
      .mockResolvedValueOnce({
        mode: 'visual',
        name: 'Draft Invalid',
        description: 'Desc',
        symbol: 'XAUUSD',
        timeframe: 'H1',
        visual_rules: savedStrat.visual_rules,
        python_code: 'def evaluate(b,i): return None',
        valid: false,
        validation_error: null,
        model_used: 'strategy_discovery',
      })
      .mockResolvedValueOnce({
        mode: 'python',
        name: 'AI SMC BOS',
        description: 'Desc',
        symbol: 'XAUUSD',
        timeframe: 'H1',
        python_code: 'def evaluate(bars, indicators):\n    return None\n',
        valid: true,
        model_used: 'gemini-4-hydrogen-high',
      });
    fireEvent.change(screen.getByLabelText('AI Strategy Prompt'), { target: { value: 'Build SMC BOS pullback strategy' } });
    fireEvent.click(screen.getByText('GENERATE AI DRAFT'));
    expect(await screen.findByText('LLM timeout')).toBeInTheDocument();
    fireEvent.click(screen.getByText('GENERATE AI DRAFT'));
    expect(await screen.findByText('AI draft failed.')).toBeInTheDocument();
    fireEvent.click(screen.getByText('GENERATE AI DRAFT'));
    expect(await screen.findByText('Draft requires manual review.')).toBeInTheDocument();
    fireEvent.click(screen.getByText('GENERATE AI DRAFT'));
    expect(await screen.findByText(/AI Draft generated/i)).toBeInTheDocument();

    // Save create (empty name fallback + raw catch + Error catch), save update (invalid no err + invalid w/ err)
    vi.spyOn(api, 'createCustomStrategy')
      .mockRejectedValueOnce('raw save err')
      .mockRejectedValueOnce(new Error('DB write error'))
      .mockResolvedValue({ status: 'success', strategy: savedStrat });
    vi.spyOn(api, 'updateCustomStrategy')
      .mockResolvedValueOnce({ status: 'success', strategy: { ...savedStrat, last_validation_status: 'invalid', last_validation_error: null } })
      .mockResolvedValueOnce({ status: 'success', strategy: { ...savedStrat, last_validation_status: 'invalid', last_validation_error: 'Warn msg' } });

    fireEvent.click(screen.getByText('+ PYTHON'));
    fireEvent.change(screen.getByLabelText('Strategy Name'), { target: { value: '   ' } });
    fireEvent.click(screen.getByText('SAVE STRATEGY'));
    expect(await screen.findByText('Save failed.')).toBeInTheDocument();
    fireEvent.click(screen.getByText('SAVE STRATEGY'));
    expect(await screen.findByText('DB write error')).toBeInTheDocument();
    fireEvent.click(screen.getByText('SAVE STRATEGY'));
    expect(await screen.findByText(/Saved "Golden RSI"/i)).toBeInTheDocument();
    fireEvent.click(screen.getByText('SAVE STRATEGY'));
    expect(await screen.findByText('Saved with validation warnings.')).toBeInTheDocument();
    fireEvent.click(screen.getByText('SAVE STRATEGY'));
    expect(await screen.findByText('Warn msg')).toBeInTheDocument();

    // Custom Backtest Days/Equity empty fallback + triggerBacktest catches (Error, raw string, empty message, ok)
    fireEvent.change(screen.getByLabelText('Custom Backtest Days'), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('Custom Backtest Initial Equity'), { target: { value: '' } });
    vi.spyOn(api, 'updateCustomStrategy').mockResolvedValue({ status: 'success', strategy: savedStrat });
    vi.spyOn(api, 'triggerBacktest')
      .mockRejectedValueOnce('raw queue err')
      .mockRejectedValueOnce(new Error('Queue busy'))
      .mockResolvedValueOnce({ status: 'queued' } as never)
      .mockResolvedValueOnce({ status: 'queued', message: 'Custom run #12 queued' });
    fireEvent.click(screen.getByText('RUN CUSTOM BACKTEST'));
    expect(await screen.findByText('Failed to queue custom backtest.')).toBeInTheDocument();
    fireEvent.click(screen.getByText('RUN CUSTOM BACKTEST'));
    expect(await screen.findByText('Queue busy')).toBeInTheDocument();
    fireEvent.click(screen.getByText('RUN CUSTOM BACKTEST'));
    expect(await screen.findByText(/Custom backtest queued for Golden RSI/i)).toBeInTheDocument();
    fireEvent.click(screen.getByText('RUN CUSTOM BACKTEST'));
    expect(await screen.findByText('Custom run #12 queued')).toBeInTheDocument();

    // Delete unselected item, delete error (Error & raw), delete selected item
    vi.spyOn(api, 'deleteCustomStrategy')
      .mockRejectedValueOnce('raw del err')
      .mockRejectedValueOnce(new Error('Delete blocked'))
      .mockResolvedValue({ status: 'deleted', strategy_id: 'strat_1' });
    fireEvent.click(screen.getByLabelText('Delete Bare Entry'));
    expect(await screen.findByText('Delete failed.')).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Delete Golden RSI'));
    expect(await screen.findByText('Delete blocked')).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Delete Bare Entry'));
    expect(await screen.findByText(/Deleted strategy strat_bare/i)).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Delete Golden RSI'));
    expect(await screen.findByText(/Deleted strategy strat_1/i)).toBeInTheDocument();
  });

  it('BacktestPanel integrates Strategy Studio tab & analytics loading smoothly', async () => {
    vi.useFakeTimers();
    vi.spyOn(api, 'backtestRuns').mockResolvedValue({
      runs: [{ id: 88, mode: 'custom', status: 'completed', initial_equity: 10000, final_equity: 10500, win_rate_pct: 60.0, max_drawdown_pct: 3.1, sharpe_ratio: 1.4, total_trades: 5 }],
    } as never);
    vi.spyOn(api, 'backtestRunDetails').mockResolvedValue({
      run: { id: 88, initial_equity: 10000, final_equity: 10500 },
      trades: [],
      trades_count: 0,
    } as never);
    vi.spyOn(api, 'backtestIndicators').mockResolvedValue({ indicators: [] });
    vi.spyOn(api, 'customStrategies').mockResolvedValue({
      strategies: [{ id: 's1', name: 'Lab Alpha', mode: 'visual', symbol: 'XAUUSD', timeframe: 'H1', last_validation_status: 'valid' }],
    });
    vi.spyOn(api, 'backtestRunAnalytics').mockResolvedValue({
      run_id: 88,
      custom_strategy_name: 'Lab Alpha',
      symbol: 'XAUUSD',
      timeframe: 'H1',
      equity_curve: [
        { timestamp: '2026-11-01', equity: 10000 },
        { timestamp: '2026-11-02', equity: 10500 },
      ],
      monte_carlo: { num_simulations: 500, var_95_drawdown_pct: 3.0, var_99_drawdown_pct: 4.0, ruin_probability_pct: 0.0 },
      cscv_pbo: { pbo: 0.12, is_overfit: false, median_oos_rank: 0.8, n_combinations: 10 },
    });

    vi.spyOn(api, 'createCustomStrategy').mockResolvedValue({
      status: 'success',
      strategy: { id: 's2', name: 'New Visual', mode: 'visual', symbol: 'XAUUSD', timeframe: 'H1', last_validation_status: 'valid' },
    });
    vi.spyOn(api, 'triggerBacktest').mockResolvedValue({ status: 'queued', message: 'Queued S2' });

    render(<BacktestPanel />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10);
    });
    expect(screen.getByText('CUSTOM BACKTEST EQUITY CURVE')).toBeInTheDocument();

    fireEvent.click(screen.getByText(/STRATEGY STUDIO \(1\)/));
    expect(screen.getByText('STRATEGY STUDIO WORKBENCH')).toBeInTheDocument();

    fireEvent.click(screen.getByText('RUN CUSTOM BACKTEST'));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1600);
    });

    fireEvent.click(screen.getByText('SYSTEM BACKTEST & RUNS'));
    expect(screen.getByText('#88')).toBeInTheDocument();
  });

  it('BenchmarkPanel + QuadrantCard support agent group filter, sparse fields, and Admin Apply Winner', async () => {
    const { container, rerender } = render(<BenchmarkQuadrantCard quadrant={{ run_id: 1, points: [{ is_error: true }] }} />);
    expect(container.firstChild).toBeNull();
    rerender(<BenchmarkQuadrantCard quadrant={{ run_id: 2, points: [{ is_error: false }] }} />);
    expect(screen.getByText('unknown')).toBeInTheDocument();

    vi.spyOn(api, 'benchmarkTasks').mockResolvedValue({
      tasks: [
        { id: 'stage1_fundamental', category: 'macro', mode: 'eval' },
        { id: 'stage2_per_asset_primary', category: 'tactical', mode: 'eval' },
      ],
      categories: ['macro', 'tactical'],
    });
    vi.spyOn(api, 'benchmarkModels').mockResolvedValue({ candidates: ['gemini-4-hydrogen-high'] });
    vi.spyOn(api, 'benchmarkRuns').mockResolvedValue({
      runs: [{ id: 301, is_running: false, tasks_count: 2, models_count: 1, started_at: '2026-11-25T10:00:00Z' }],
    });
    vi.spyOn(api, 'benchmarkRunDetail').mockResolvedValue({ report_markdown: '# Run 301' });
    vi.spyOn(api, 'benchmarkLeaderboard').mockResolvedValue({ leaderboard: [] });
    vi.spyOn(api, 'benchmarkCompare').mockResolvedValue({
      task_id: 'stage1_fundamental',
      comparisons: [
        { id: 1, task_id: 'stage1_fundamental', model_name: 'gemini-4-hydrogen-high', provider_route: 'direct', score: 0.91, latency_s: 1.1, cost_usd_with_cache: 0.001, error: null },
      ],
    });
    vi.spyOn(api, 'agentsHierarchy')
      .mockResolvedValueOnce({} as never)
      .mockResolvedValueOnce({
        groups: [
          { group_id: 'orchestration', label: 'Orchestration', description: 'Hub', lead: { role: 'monika', display_name: 'Monika', group_id: 'orchestration', is_lead: true, is_core: true, is_fast_reflex: false, description: '' }, subagents: [] },
          { group_id: 'macro', label: 'Macro Agent', description: 'Macro', lead: { role: 'stage1_fundamental', display_name: 'Macro Lead', group_id: 'macro', is_lead: true, is_core: true, is_fast_reflex: false, description: '' } },
        ],
      });
    vi.spyOn(api, 'benchmarkQuadrant').mockResolvedValue({
      run_id: 301,
      points: [{ model_name: 'gemini-4-hydrogen-high', task_id: 'stage1_fundamental', cost_usd: 0.0012, overall_score: 0.91, latency_s: 1.1, is_error: false }],
    });
    const applySpy = vi
      .spyOn(api, 'benchmarkApplyWinner')
      .mockRejectedValueOnce(new Error('Admin required'))
      .mockRejectedValueOnce('raw apply fail')
      .mockResolvedValueOnce({ status: 'success', role: 'stage1_fundamental' } as never)
      .mockResolvedValueOnce({ status: 'success', role: 'stage1_fundamental', message: 'Assigned gemini-4-hydrogen-high to stage1_fundamental.' });

    const { unmount } = render(<BenchmarkPanel />);
    expect(await screen.findByText('COST VS QUALITY & LATENCY QUADRANT')).toBeInTheDocument();
    unmount();

    render(<BenchmarkPanel />);
    expect(await screen.findByText('Macro Agent')).toBeInTheDocument();

    fireEvent.click(screen.getByText('Macro Agent'));
    fireEvent.click(screen.getByText('ALL GROUPS'));

    fireEvent.click(screen.getByText('Assign Role'));
    expect(await screen.findByText('Apply failed: Admin required')).toBeInTheDocument();
    fireEvent.click(screen.getByText('Assign Role'));
    expect(await screen.findByText('Apply failed: raw apply fail')).toBeInTheDocument();
    fireEvent.click(screen.getByText('Assign Role'));
    expect(await screen.findByText('Assigned gemini-4-hydrogen-high to stage1_fundamental.')).toBeInTheDocument();
    fireEvent.click(screen.getByText('Assign Role'));
    expect(applySpy).toHaveBeenCalledTimes(4);
  });
});
