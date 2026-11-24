import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ConfigEditorPanel } from '../panels/ConfigEditorPanel';
import { useDashboardStore } from '../../store/dashboardStore';
import { api } from '../../lib/api';

const baseSettings = {
  paper_trading: { enabled: true },
  trading: {
    risk: {
      risk_per_trade_pct: 1.0,
      max_daily_drawdown_pct: 3.0,
      max_positions: 5,
      max_risk_amount_usd: null,
    },
    paper_trading: { enabled: true, streak_loss_policy: 'warn_and_scale' },
    watchlist: ['EURUSD', 'XAUUSD'],
    scheduler: { analysis_interval_minutes: 60 },
  },
  llm: {
    roles: {
      analyst: { primary: 'gemini-flash', fallback_1: 'gemini-pro', temperature: 0.1, max_tokens: 4096 },
    },
  },
};

const baseYaml = `paper_trading:
  enabled: true
trading:
  risk:
    risk_per_trade_pct: 1.0
  paper_trading:
    enabled: true
`;

describe('ConfigEditorPanel', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    useDashboardStore.setState({
      userRole: 'admin',
      fetchUserRole: vi.fn().mockResolvedValue(undefined),
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('handles initial load error with Retry, non-Error throw, empty config, and blocks non-admin users cleanly', async () => {
    const cfgSpy = vi
      .spyOn(api, 'configSettings')
      .mockRejectedValueOnce(new Error('Config API offline'))
      .mockRejectedValueOnce('raw load err')
      .mockResolvedValueOnce({} as never)
      .mockResolvedValue({ settings: baseSettings, raw_yaml: baseYaml } as never);
    vi.spyOn(api, 'configSchema').mockRejectedValue(new Error('no schema'));
    vi.spyOn(api, 'strategyProfiles').mockRejectedValue(new Error('no profiles'));

    useDashboardStore.setState({
      userRole: 'viewer',
      fetchUserRole: vi.fn().mockResolvedValue(undefined),
    });

    render(<ConfigEditorPanel />);

    expect(await screen.findByText(/Failed to load config: Config API offline/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByText(/Failed to load config: raw load err/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));

    await waitFor(() => expect(cfgSpy).toHaveBeenCalledTimes(3));
    expect(await screen.findByText(/ROLE: VIEWER/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Review & Save/i })).toBeDisabled();

    // Admin with empty initial config tests nested object creation in updateField + runtime non-admin guard on save
    act(() => {
      useDashboardStore.setState({ userRole: 'admin' });
    });
    const numInputs = screen.getAllByRole('spinbutton');
    fireEvent.change(numInputs[0], { target: { value: '2.0' } });
    fireEvent.click(screen.getByRole('button', { name: /Review & Save/i }));
    act(() => {
      useDashboardStore.setState({ userRole: 'viewer' });
    });
    fireEvent.click(screen.getByRole('button', { name: /Confirm & Hot-Reload/i }));
    expect(await screen.findByText('Forbidden: Saving settings requires Admin privileges.')).toBeInTheDocument();
  });

  it('edits fields, resets, registers beforeunload guard, diffs nested/added/removed keys, and saves with hot-reload', async () => {
    const cfgGetSpy = vi.spyOn(api, 'configSettings').mockResolvedValue({
      settings: baseSettings,
      raw_yaml: baseYaml,
    } as never);
    vi.spyOn(api, 'configSchema').mockResolvedValue({ title: 'TradingAgentConfig' } as never);
    vi.spyOn(api, 'strategyProfiles').mockResolvedValue({
      active_profile_id: 'balanced',
      profiles: [],
    } as never);
    const updateSpy = vi
      .spyOn(api, 'updateConfigSettings')
      .mockResolvedValueOnce({ backup_path: 'settings.yaml.bak1', reloaded: true } as never)
      .mockResolvedValueOnce({ reloaded: false } as never)
      .mockRejectedValueOnce(new Error('Validation rejected'))
      .mockRejectedValueOnce('raw save err');

    render(<ConfigEditorPanel />);
    expect(await screen.findByText(/ROLE: ADMIN/i)).toBeInTheDocument();

    // Switch through all sections
    fireEvent.click(screen.getByText('Symbol Watchlist'));
    fireEvent.click(screen.getByText('LLM Task Roles'));
    fireEvent.click(screen.getByText('Scheduler Intervals'));
    fireEvent.click(screen.getByText('Paper Trading'));

    // Toggle paper trading checkbox off -> opens S0 Capital Shield ConfirmModal -> cancel then confirm
    const paperCheckbox = screen.getByLabelText(/Enable Paper Trading/i);
    fireEvent.click(paperCheckbox);
    expect(screen.getByText(/S0 CAPITAL SHIELD/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'KEEP PAPER TRADING SAFE' }));
    expect(screen.queryByText(/S0 CAPITAL SHIELD/i)).not.toBeInTheDocument();

    fireEvent.click(paperCheckbox);
    fireEvent.click(screen.getByRole('button', { name: 'DISARM SHIELD & SWITCH TO LIVE' }));
    expect(screen.getByText('UNSAVED CHANGES')).toBeInTheDocument();

    // beforeunload handler is active while dirty
    const unloadEv = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(unloadEv);
    expect(unloadEv.defaultPrevented).toBe(true);

    // Reset changes clears dirty state
    fireEvent.click(screen.getByRole('button', { name: /Reset Changes/i }));
    expect(screen.queryByText('UNSAVED CHANGES')).not.toBeInTheDocument();

    // Edit Risk field & save via ConfigDiffModal (Cancel + Escape + Confirm success)
    fireEvent.click(screen.getByText('Risk Management'));
    const numInputs = screen.getAllByRole('spinbutton');
    fireEvent.change(numInputs[0], { target: { value: '1.5' } });
    fireEvent.click(screen.getByRole('button', { name: /Review & Save/i }));
    expect(screen.getByText(/Confirm Configuration Changes/i)).toBeInTheDocument();

    // Close modal via Escape then reopen and confirm
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByText(/Confirm Configuration Changes/i)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Review & Save/i }));
    fireEvent.click(screen.getByRole('button', { name: /Confirm & Hot-Reload/i }));

    expect(
      await screen.findByText(/Configuration persisted and backed up to settings\.yaml\.bak1\. Hot-reloaded: YES\./i),
    ).toBeInTheDocument();
    expect(updateSpy).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(cfgGetSpy).toHaveBeenCalledTimes(2));

    // Save with raw YAML changes (added key + removed key) -> second save (reloaded: false), then error
    fireEvent.click(screen.getByText('Raw YAML Viewer'));
    fireEvent.click(screen.getByRole('button', { name: 'JSON Schema' }));
    fireEvent.click(screen.getByRole('button', { name: 'Raw YAML' }));

    const textarea = document.querySelector('textarea') as HTMLTextAreaElement;
    cfgGetSpy.mockResolvedValueOnce({} as never);
    fireEvent.change(textarea, {
      target: {
        value: `paper_trading:\n  enabled: true\nextra_added_key: 42\n`,
      },
    });
    fireEvent.click(screen.getByRole('button', { name: /Review & Save/i }));
    expect(screen.getByText('extra_added_key')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Confirm & Hot-Reload/i }));

    expect(
      await screen.findByText(/Configuration persisted and backed up to settings\.yaml\.bak\. Hot-reloaded: NO\./i),
    ).toBeInTheDocument();
    await waitFor(() => expect(cfgGetSpy).toHaveBeenCalledTimes(3));

    // Error on save (Error and non-Error)
    fireEvent.change(textarea, {
      target: {
        value: `paper_trading:\n  enabled: true\nextra_added_key: 99\n`,
      },
    });
    fireEvent.click(screen.getByRole('button', { name: /Review & Save/i }));
    fireEvent.click(screen.getByRole('button', { name: /Confirm & Hot-Reload/i }));
    expect(await screen.findByText(/Failed to save settings: Validation rejected/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Review & Save/i }));
    fireEvent.click(screen.getByRole('button', { name: /Confirm & Hot-Reload/i }));
    expect(await screen.findByText(/Failed to save settings: raw save err/i)).toBeInTheDocument();
  }, 15_000);

  it('guards Raw YAML LIVE switch via window.confirm and rejects invalid or non-object YAML', async () => {
    vi.spyOn(api, 'configSettings').mockResolvedValue({
      settings: baseSettings,
      raw_yaml: baseYaml,
    } as never);
    vi.spyOn(api, 'configSchema').mockResolvedValue({} as never);
    vi.spyOn(api, 'strategyProfiles').mockResolvedValue({ active_profile_id: 'balanced', profiles: [] } as never);
    const updateSpy = vi.spyOn(api, 'updateConfigSettings').mockResolvedValue({ reloaded: true } as never);
    const confirmSpy = vi.spyOn(window, 'confirm');

    render(<ConfigEditorPanel />);
    await screen.findByText(/ROLE: ADMIN/i);
    fireEvent.click(screen.getByText('Raw YAML Viewer'));

    const textarea = document.querySelector('textarea') as HTMLTextAreaElement;

    // 1. Invalid YAML syntax (Error & non-Error throw)
    fireEvent.change(textarea, { target: { value: 'bad: [unclosed' } });
    fireEvent.click(screen.getByRole('button', { name: /Review & Save/i }));
    fireEvent.click(screen.getByRole('button', { name: /Confirm & Hot-Reload/i }));
    expect(await screen.findByText(/Invalid YAML syntax:/i)).toBeInTheDocument();

    const yamlMod = await import('yaml');
    const parseSpy = vi.spyOn(yamlMod.default, 'parse').mockImplementationOnce(() => {
      throw 'raw yaml fail';
    });
    fireEvent.click(screen.getByRole('button', { name: /Review & Save/i }));
    fireEvent.click(screen.getByRole('button', { name: /Confirm & Hot-Reload/i }));
    expect(await screen.findByText('Invalid YAML syntax: raw yaml fail')).toBeInTheDocument();
    parseSpy.mockRestore();

    // 2. Non-object YAML root
    fireEvent.change(textarea, { target: { value: 'just_a_scalar_string' } });
    fireEvent.click(screen.getByRole('button', { name: /Review & Save/i }));
    fireEvent.click(screen.getByRole('button', { name: /Confirm & Hot-Reload/i }));
    expect(await screen.findByText(/Root of YAML document must be a dictionary\/object/i)).toBeInTheDocument();

    // 3. Top-level paper_trading.enabled: false cancelled by window.confirm
    confirmSpy.mockReturnValueOnce(false);
    fireEvent.change(textarea, {
      target: { value: 'paper_trading:\n  enabled: false\n' },
    });
    fireEvent.click(screen.getByRole('button', { name: /Review & Save/i }));
    fireEvent.click(screen.getByRole('button', { name: /Confirm & Hot-Reload/i }));
    expect(confirmSpy).toHaveBeenCalledTimes(1);
    expect(updateSpy).not.toHaveBeenCalled();

    // 4. Nested trading.paper_trading.enabled: false confirmed by window.confirm
    confirmSpy.mockReturnValueOnce(true);
    fireEvent.change(textarea, {
      target: { value: 'trading:\n  paper_trading:\n    enabled: false\n' },
    });
    fireEvent.click(screen.getByRole('button', { name: /Confirm & Hot-Reload/i }));
    await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
  });
});
