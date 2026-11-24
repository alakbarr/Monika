import { act, fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { IndicatorStudioPopover } from '../IndicatorStudioPopover';
import { useDashboardStore } from '../../../store/dashboardStore';
import { DEFAULT_CHART_WORKSPACE_CONFIG } from '../../../lib/chartWorkspaceHelpers';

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
