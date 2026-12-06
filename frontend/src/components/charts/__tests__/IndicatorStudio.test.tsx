import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { IndicatorStudioPopover } from '../IndicatorStudioPopover';
import { useDashboardStore } from '../../../store/dashboardStore';
import { DEFAULT_CHART_WORKSPACE_CONFIG } from '../../../lib/chartWorkspaceHelpers';
import { api } from '../../../lib/api';

describe('IndicatorStudioPopover and all tabs comprehensive coverage', () => {
  let saveSpy: ReturnType<typeof vi.fn>;
  let presetSpy: ReturnType<typeof vi.fn>;
  let resetSpy: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.restoreAllMocks();
    saveSpy = vi.fn().mockImplementation(async (symbol, cfg, scope) => {
      useDashboardStore.setState((s) => ({
        chartConfigs: scope === 'symbol'
          ? { ...s.chartConfigs, symbols: { ...s.chartConfigs.symbols, [symbol.toUpperCase()]: cfg } }
          : { ...s.chartConfigs, global: cfg },
      }));
    });
    presetSpy = vi.fn().mockResolvedValue(undefined);
    resetSpy = vi.fn().mockImplementation(async (symbol: string) => {
      useDashboardStore.setState((s) => {
        const nextSymbols = { ...s.chartConfigs.symbols };
        delete nextSymbols[symbol.toUpperCase()];
        return { chartConfigs: { ...s.chartConfigs, symbols: nextSymbols } };
      });
    });

    const cfg = structuredClone(DEFAULT_CHART_WORKSPACE_CONFIG);
    useDashboardStore.setState({
      chartConfigs: {
        global: cfg,
        symbols: {},
      },
      saveChartWorkspaceConfig: saveSpy as never,
      applyChartPreset: presetSpy as never,
      resetSymbolChartOverride: resetSpy as never,
    });
  });

  it('covers closed state, Escape key, scope switching, symbol override reset, presets, vision sync, and every tab input', async () => {
    const onClose = vi.fn();
    const { rerender, container } = render(
      <IndicatorStudioPopover isOpen={false} onClose={onClose} symbol="EURUSD" />,
    );
    expect(container.firstChild).toBeNull();

    // Mount with symbol override active so PINNED OVERRIDE & Reset render
    const overrideCfg = structuredClone(DEFAULT_CHART_WORKSPACE_CONFIG);
    overrideCfg.overlays.ema = { enabled: true, periods: [20] };
    overrideCfg.overlays.sma = { enabled: true, periods: [] };
    act(() => {
      useDashboardStore.setState((s) => ({
        chartConfigs: { ...s.chartConfigs, symbols: { EURUSD: overrideCfg } },
      }));
    });

    rerender(<IndicatorStudioPopover isOpen={true} onClose={onClose} symbol="EURUSD" />);
    expect(screen.getByText('PINNED OVERRIDE')).toBeInTheDocument();

    // Header actions: preset, vision sync, global/symbol scope toggle, reset override, close via X & Escape & Done
    fireEvent.click(screen.getByRole('button', { name: /Trend & Momentum/i }));
    expect(presetSpy).toHaveBeenCalledWith('EURUSD', 'trend_momentum', 'symbol');

    fireEvent.click(screen.getByRole('button', { name: /AI Stage 2 Vision Sync/i }));
    expect(saveSpy).toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Global' }));
    fireEvent.click(screen.getByRole('button', { name: 'EURUSD' }));

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /Reset/i }));
    });
    expect(resetSpy).toHaveBeenCalledWith('EURUSD');

    // TAB 1: OverlaysTab + OverlaysSecondaryRows
    // Toggle EMA chip add & remove until empty ("None selected"), toggle disabled EMA & SMA, test undefined periods fallback
    const emptyPeriodsCfg = structuredClone(DEFAULT_CHART_WORKSPACE_CONFIG);
    emptyPeriodsCfg.overlays.ema = { enabled: true, periods: [] };
    emptyPeriodsCfg.overlays.sma = { enabled: true, periods: [] };
    act(() => {
      useDashboardStore.setState((s) => ({
        chartConfigs: { ...s.chartConfigs, global: emptyPeriodsCfg },
      }));
    });
    rerender(<IndicatorStudioPopover isOpen={true} onClose={onClose} symbol="EURUSD" />);
    expect(screen.getAllByText('None selected').length).toBeGreaterThanOrEqual(2);
    // Toggle chip add & remove (SMA enabled while clicking SMA chip '50')
    fireEvent.click(screen.getAllByRole('button', { name: '9' })[0]);
    fireEvent.click(screen.getAllByRole('button', { name: '9' })[0]);
    fireEvent.click(screen.getAllByRole('button', { name: '50' })[1]);
    fireEvent.click(screen.getByLabelText(/Exponential Moving Averages/i));
    fireEvent.click(screen.getByLabelText(/Simple Moving Averages/i));

    const overlayCheckboxes = container.querySelectorAll('input[type="checkbox"]');
    for (const cb of overlayCheckboxes) {
      fireEvent.click(cb);
    }

    const overlayNumbers = container.querySelectorAll('input[type="number"]');
    for (const numInput of overlayNumbers) {
      fireEvent.change(numInput, { target: { value: '0' } }); // triggers `|| default` fallback
      fireEvent.change(numInput, { target: { value: '25' } });
    }

    const pivotSelect = container.querySelector('select')!;
    fireEvent.change(pivotSelect, { target: { value: 'fibonacci' } });

    // TAB 2: OscillatorsTab
    fireEvent.click(screen.getByRole('button', { name: /Oscillators/i }));
    for (const cb of container.querySelectorAll('input[type="checkbox"]')) {
      fireEvent.click(cb);
    }
    for (const numInput of container.querySelectorAll('input[type="number"]')) {
      fireEvent.change(numInput, { target: { value: '0' } });
      fireEvent.change(numInput, { target: { value: '18' } });
    }
    fireEvent.change(container.querySelector('select')!, { target: { value: 'yz_vol' } });

    // TAB 3: SMC & Structure Tab
    fireEvent.click(screen.getByRole('button', { name: /SMC & Structure/i }));
    for (const cb of container.querySelectorAll('input[type="checkbox"]')) {
      fireEvent.click(cb);
    }

    // TAB 4: AI & Execution Tab
    fireEvent.click(screen.getByRole('button', { name: /AI & Execution/i }));
    for (const cb of container.querySelectorAll('input[type="checkbox"]')) {
      fireEvent.click(cb);
    }

    // TAB 5: Custom Indicators Tab
    const customListSpy = vi
      .spyOn(api, 'customIndicators')
      .mockRejectedValueOnce('string load err')
      .mockResolvedValue({
        indicators: [
          {
            id: 'ind_ok',
            slug: 'regime_prob',
            name: 'Regime Prob',
            render_mode: 'probability_band',
            python_code: 'def compute(df):\n    return df["close"]*0+0.6',
            validation_status: 'validated',
            honest_feasibility_stop: false,
            wilson_lcb: 0.82,
            brier_score: 0.11,
            is_active: true,
          },
          {
            id: 'ind_stop',
            slug: 'weak_osc',
            name: 'Weak Osc',
            render_mode: 'oscillator',
            python_code: 'def compute(df):\n    return df["close"]',
            validation_status: 'feasibility_stop',
            honest_feasibility_stop: true,
            is_active: true,
          },
          {
            id: 'ind_rej',
            slug: 'bad_rej',
            name: 'Bad Rej',
            render_mode: 'overlay',
            python_code: 'def compute(df):\n    return df["close"]',
            validation_status: 'rejected',
            honest_feasibility_stop: false,
            is_active: false,
          },
          {
            id: 'ind_unv',
            slug: 'raw_ov',
            name: 'Raw Ov',
            render_mode: 'overlay',
            python_code: 'def compute(df):\n    return df["close"]',
            validation_status: '',
            honest_feasibility_stop: false,
            is_active: true,
          },
        ] as never,
      });

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /Custom/i }));
    });
    expect(screen.getByRole('alert')).toHaveTextContent('Failed to load custom indicators');

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    });
    expect(screen.getByText('FEASIBILITY STOP')).toBeInTheDocument();
    expect(screen.getByText('REJECTED')).toBeInTheDocument();

    // Open builder -> test missing name, Validate Error/Success, Save Error/Success
    fireEvent.click(screen.getByRole('button', { name: /\+ New Custom Indicator/i }));
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Save & Pin' }));
    });
    expect(screen.getByRole('alert')).toHaveTextContent('Indicator name is required.');

    fireEvent.change(screen.getByLabelText('Custom Indicator Name'), { target: { value: 'New Trend Prob' } });
    fireEvent.change(screen.getByLabelText('Custom Render Mode'), { target: { value: 'probability_band' } });
    fireEvent.change(screen.getByLabelText('Target Accuracy Threshold'), { target: { value: '0' } });
    fireEvent.change(screen.getByLabelText('Target Accuracy Threshold'), { target: { value: '0.85' } });
    fireEvent.change(screen.getByLabelText('Custom Indicator Python Code'), {
      target: { value: 'def compute(df):\n    return df["close"]' },
    });

    const emptyTfCfg = structuredClone(DEFAULT_CHART_WORKSPACE_CONFIG);
    emptyTfCfg.timeframe = '';
    act(() => {
      useDashboardStore.setState((s) => ({
        chartConfigs: { ...s.chartConfigs, global: emptyTfCfg, symbols: {} },
      }));
    });
    rerender(<IndicatorStudioPopover isOpen={true} onClose={onClose} symbol="EURUSD" />);

    const valSpy = vi
      .spyOn(api, 'validateCustomIndicator')
      .mockRejectedValueOnce(new Error('val boom'))
      .mockRejectedValueOnce('val str')
      .mockResolvedValueOnce({
        passed_security_and_causality: true,
        validation_status: 'feasibility_stop',
        honest_feasibility_stop: true,
        wilson_lcb_95: 0.52,
        brier_score: 0.25,
        ece: 0.08,
        reason: 'Insufficient accuracy',
      } as never)
      .mockResolvedValueOnce({
        passed_security_and_causality: true,
        validation_status: 'validated',
        honest_feasibility_stop: false,
        reason: 'Passed',
      } as never);

    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Validate Fortress' })); });
    expect(screen.getByRole('alert')).toHaveTextContent('val boom');
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Validate Fortress' })); });
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Validate Fortress' })); });
    expect(screen.getByText(/Honest Feasibility Stop/i)).toBeInTheDocument();
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Validate Fortress' })); });
    expect(valSpy).toHaveBeenCalledTimes(4);

    vi.spyOn(api, 'createCustomIndicator')
      .mockRejectedValueOnce(new Error('save fail'))
      .mockRejectedValueOnce('save str')
      .mockResolvedValueOnce({
        status: 'success',
        indicator: {
          id: 'ind_rej_new',
          slug: 'rej_new',
          name: 'Rej New',
          render_mode: 'oscillator',
          validation_status: 'rejected',
        },
      } as never)
      .mockResolvedValueOnce({
        status: 'success',
        indicator: {
          id: 'ind_ok',
          slug: 'regime_prob',
          name: 'Regime Prob',
          render_mode: 'probability_band',
          validation_status: 'validated',
        },
      } as never);

    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Save & Pin' })); });
    expect(screen.getByRole('alert')).toHaveTextContent('save fail');
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Save & Pin' })); });
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Save & Pin' })); });
    fireEvent.click(screen.getByRole('button', { name: /\+ New Custom Indicator/i }));
    fireEvent.change(screen.getByLabelText('Custom Indicator Name'), { target: { value: 'New Trend Prob 2' } });
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Save & Pin' })); });

    // Toggle switches on list (oscillator ind_stop, overlay ind_unv, probability_band ind_ok off+on!)
    const checkboxes = container.querySelectorAll('input[type="checkbox"]');
    fireEvent.click(checkboxes[0]); // toggle ind_ok off then on (covers update existing entry!)
    fireEvent.click(checkboxes[0]);
    fireEvent.click(checkboxes[1]); // toggle ind_stop (oscillator fallback!)
    fireEvent.click(checkboxes[3]); // toggle ind_unv (overlay)

    // MQL5 Export error/success/close
    vi.spyOn(api, 'exportCustomIndicatorMql5')
      .mockRejectedValueOnce(new Error('mql5 boom'))
      .mockRejectedValueOnce('mql5 str')
      .mockResolvedValueOnce({ indicator_id: 'ind_ok', slug: 'regime_prob', filename: 'regime_prob.mq5', mql5_code: '//+----+' });
    const mqlBtns = screen.getAllByRole('button', { name: 'MQL5' });
    await act(async () => { fireEvent.click(mqlBtns[0]); });
    await act(async () => { fireEvent.click(mqlBtns[0]); });
    await act(async () => { fireEvent.click(mqlBtns[0]); });
    expect(screen.getByText('regime_prob.mq5')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Close MQL5' }));

    // Delete error/success (both when custom_indicators is undefined & populated) + non-array response fallback
    customListSpy
      .mockRejectedValueOnce(new Error('list err'))
      .mockResolvedValueOnce({ indicators: undefined } as never);
    vi.spyOn(api, 'deleteCustomIndicator')
      .mockRejectedValueOnce(new Error('del boom'))
      .mockRejectedValueOnce('del str')
      .mockResolvedValueOnce({ status: 'deleted', indicator_id: 'ind_ok' })
      .mockResolvedValueOnce({ status: 'deleted', indicator_id: 'ind_stop' });
    const delBtns = screen.getAllByRole('button', { name: 'Delete' });
    await act(async () => { fireEvent.click(delBtns[0]); });
    await act(async () => { fireEvent.click(delBtns[0]); });
    await act(async () => { fireEvent.click(delBtns[0]); });
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Refresh' })); });
    await waitFor(() => expect(screen.getByText(/No persisted custom indicators yet/i)).toBeInTheDocument());

    // Delete when custom_indicators is undefined in config
    const noCustomCfg = structuredClone(DEFAULT_CHART_WORKSPACE_CONFIG);
    delete noCustomCfg.custom_indicators;
    act(() => {
      useDashboardStore.setState((s) => ({
        chartConfigs: { ...s.chartConfigs, global: noCustomCfg, symbols: {} },
      }));
    });
    customListSpy.mockResolvedValueOnce({
      indicators: [{ id: 'ind_tmp', slug: 'tmp', name: 'Tmp', render_mode: 'oscillator', python_code: 'def compute(df): return df["close"]', validation_status: 'validated', honest_feasibility_stop: false }],
    } as never).mockResolvedValueOnce({ indicators: [] } as never);
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Refresh' })); });
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Delete' })); });

    // Open and close builder via button + handle array response fallback & empty timeframe
    fireEvent.click(screen.getByRole('button', { name: /\+ New Custom Indicator/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Close Builder' }));

    // Dialog backdrop, inner propagation stop, Escape key, X close, Done close
    fireEvent.click(screen.getByText('Indicator Studio'));
    expect(onClose).not.toHaveBeenCalled();

    fireEvent.keyDown(window, { key: 'Enter' });
    fireEvent.keyDown(window, { key: 'Escape' });
    fireEvent.click(screen.getByRole('button', { name: 'Close indicator studio' }));
    fireEvent.click(screen.getByRole('button', { name: 'Done' }));
    fireEvent.click(screen.getByRole('dialog'));
    expect(onClose).toHaveBeenCalledTimes(4);
  });
});
