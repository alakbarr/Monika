import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { SettingsWorkspace } from '../panels/SettingsWorkspace';
import { TradeRiskSettingsTab } from '../panels/settings/TradeRiskSettingsTab';
import { LlmSettingsTab } from '../panels/settings/LlmSettingsTab';
import { ConfigDiffModal } from '../panels/config/ConfigDiffModal';
import { PaperConfigSection, RawConfigSection, SymbolsConfigSection } from '../panels/config/SymbolsLlmPaperRawSections';
import { useDashboardStore } from '../../store/dashboardStore';
import { api } from '../../lib/api';
import { sounds } from '../../lib/soundEffects';

const baseSettings = {
  paper_trading: { enabled: true },
  execution: {
    max_spread_multiplier: { EURUSD: 2.5, XAUUSD: 3.0 },
  },
  trading: {
    risk: {
      risk_per_trade_pct: 1.0,
      max_daily_drawdown_pct: 3.0,
      max_positions: 5,
      max_risk_amount_usd: null,
    },
    paper_trading: { enabled: true, streak_loss_policy: 'warn_and_scale' },
    asset_universe: ['EURUSD', 'XAUUSD'],
    restricted_assets: [],
    scheduler: { analysis_interval_minutes: 60 },
  },
  llm: {
    task_roles: {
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

describe('SettingsWorkspace & All 6 Modular Tabs', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    localStorage.clear();
    sounds.setMuted(false);
    sounds.setVolume(0.65);
    sounds.setCueEnabled('click', true);
    sounds.setCueEnabled('alert', true);
    sounds.setCueEnabled('trade', true);
    useDashboardStore.setState({
      userRole: 'admin',
      authenticatedRole: 'admin',
      safeMode: false,
      activeTab: 'settings_trade_risk',
      theme: 'light',
      timeZoneDisplay: 'UTC',
      llmQuota: {
        timestamp: '2026-12-04T00:00:00Z',
        slots: { gemini_flash: { provider: 'gemini', remaining: 1400, max_rpd: 1500 } },
      } as never,
      fetchUserRole: vi.fn().mockResolvedValue(undefined),
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('handles Trade & Risk config load errors, Retry, dirty diff/reset, save, and Raw YAML confirm', async () => {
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

    render(<TradeRiskSettingsTab />);

    expect(await screen.findByText(/Failed to load config: Config API offline/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByText(/Failed to load config: raw load err/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));

    await waitFor(() => expect(cfgSpy).toHaveBeenCalledTimes(3));
    expect(await screen.findByText(/ROLE: VIEWER/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Review & Save/i })).toBeDisabled();

    // Non-admin guard inside handleSave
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

  it('edits fields, diffs keys, toggles Paper/LIVE confirm, and handles Raw YAML errors', async () => {
    const cfgGetSpy = vi.spyOn(api, 'configSettings').mockResolvedValue({
      settings: baseSettings,
      raw_yaml: baseYaml,
    } as never);
    vi.spyOn(api, 'configSchema').mockResolvedValue({ title: 'TradingAgentConfig' } as never);
    vi.spyOn(api, 'strategyProfiles').mockResolvedValue({ active_profile: 'balanced', profiles: [] } as never);
    const updateSpy = vi
      .spyOn(api, 'updateConfigSettings')
      .mockResolvedValueOnce({ backup_path: 'settings.yaml.bak1', reloaded: true } as never)
      .mockResolvedValueOnce({ reloaded: false } as never)
      .mockRejectedValueOnce(new Error('Validation rejected'))
      .mockRejectedValueOnce('raw save err');

    render(<TradeRiskSettingsTab />);
    expect(await screen.findByText(/ROLE: ADMIN/i)).toBeInTheDocument();

    fireEvent.click(screen.getByText('Asset Universe & Spreads'));
    fireEvent.click(screen.getByText('LLM Task Roles Snapshot'));
    fireEvent.click(screen.getByText('Scheduler Intervals'));
    fireEvent.click(screen.getByText('Paper Trading'));

    const paperCheckbox = screen.getByLabelText(/Enable Paper Trading/i);
    fireEvent.click(paperCheckbox);
    expect(screen.getByText(/S0 CAPITAL SHIELD/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'KEEP PAPER TRADING SAFE' }));
    fireEvent.click(paperCheckbox);
    fireEvent.click(screen.getByRole('button', { name: 'DISARM SHIELD & SWITCH TO LIVE' }));
    expect(screen.getByText('UNSAVED CHANGES')).toBeInTheDocument();

    const unloadEv = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(unloadEv);
    expect(unloadEv.defaultPrevented).toBe(true);

    fireEvent.click(screen.getByRole('button', { name: /Reset Changes/i }));
    expect(screen.queryByText('UNSAVED CHANGES')).not.toBeInTheDocument();

    fireEvent.click(screen.getByText('Risk Management'));
    const numInputs = screen.getAllByRole('spinbutton');
    fireEvent.change(numInputs[0], { target: { value: '1.5' } });
    fireEvent.click(screen.getByRole('button', { name: /Review & Save/i }));
    fireEvent.keyDown(window, { key: 'Escape' });
    fireEvent.click(screen.getByRole('button', { name: /Review & Save/i }));
    fireEvent.click(screen.getByRole('button', { name: /Confirm & Hot-Reload/i }));
    expect(
      await screen.findByText(/Configuration persisted and backed up to settings\.yaml\.bak1\. Hot-reloaded: YES\./i),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByText('Raw YAML Viewer'));
    fireEvent.click(screen.getByRole('button', { name: 'JSON Schema' }));
    fireEvent.click(screen.getByRole('button', { name: 'Raw YAML' }));

    const textarea = document.querySelector('textarea') as HTMLTextAreaElement;
    cfgGetSpy.mockResolvedValueOnce({} as never);
    fireEvent.change(textarea, { target: { value: `paper_trading:\n  enabled: true\nextra_added_key: 42\n` } });
    fireEvent.click(screen.getByRole('button', { name: /Review & Save/i }));
    fireEvent.click(screen.getByRole('button', { name: /Confirm & Hot-Reload/i }));
    expect(
      await screen.findByText(/Configuration persisted and backed up to settings\.yaml\.bak\. Hot-reloaded: NO\./i),
    ).toBeInTheDocument();

    // Error branches on save
    fireEvent.change(textarea, { target: { value: `paper_trading:\n  enabled: true\nextra_added_key: 99\n` } });
    fireEvent.click(screen.getByRole('button', { name: /Review & Save/i }));
    fireEvent.click(screen.getByRole('button', { name: /Confirm & Hot-Reload/i }));
    expect(await screen.findByText(/Failed to save settings: Validation rejected/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Review & Save/i }));
    fireEvent.click(screen.getByRole('button', { name: /Confirm & Hot-Reload/i }));
    expect(await screen.findByText(/Failed to save settings: raw save err/i)).toBeInTheDocument();

    // Raw YAML syntax / scalar / confirm cancel
    fireEvent.change(textarea, { target: { value: 'bad: [unclosed' } });
    fireEvent.click(screen.getByRole('button', { name: /Review & Save/i }));
    fireEvent.click(screen.getByRole('button', { name: /Confirm & Hot-Reload/i }));
    expect(await screen.findByText(/Invalid YAML syntax:/i)).toBeInTheDocument();

    const yamlMod = await import('yaml');
    vi.spyOn(yamlMod.default, 'parse').mockImplementationOnce(() => {
      throw 'raw yaml fail';
    });
    fireEvent.click(screen.getByRole('button', { name: /Review & Save/i }));
    fireEvent.click(screen.getByRole('button', { name: /Confirm & Hot-Reload/i }));
    expect(await screen.findByText('Invalid YAML syntax: raw yaml fail')).toBeInTheDocument();

    fireEvent.change(textarea, { target: { value: 'scalar_str' } });
    fireEvent.click(screen.getByRole('button', { name: /Review & Save/i }));
    fireEvent.click(screen.getByRole('button', { name: /Confirm & Hot-Reload/i }));
    expect(await screen.findByText(/Root of YAML document must be a dictionary\/object/i)).toBeInTheDocument();

    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
    fireEvent.change(textarea, { target: { value: 'paper_trading:\n  enabled: false\n' } });
    fireEvent.click(screen.getByRole('button', { name: /Review & Save/i }));
    fireEvent.click(screen.getByRole('button', { name: /Confirm & Hot-Reload/i }));
    expect(confirmSpy).toHaveBeenCalledTimes(1);

    fireEvent.change(textarea, { target: { value: 'trading:\n  paper_trading:\n    enabled: false\n' } });
    fireEvent.click(screen.getByRole('button', { name: /Confirm & Hot-Reload/i }));
    await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(5));
  }, 15_000);

  it('edits Permitted/Restricted assets and Per-Symbol Max Spread Multiplier cleanly', () => {
    const upd = vi.fn();
    render(
      <SymbolsConfigSection
        isAdmin={true}
        updateField={upd}
        getFieldValue={(path, fb) => {
          const joined = path.join('.');
          if (joined === 'trading.asset_universe') return ['EURUSD', 'XAUUSD'];
          if (joined === 'trading.restricted_assets') return ['BTCUSD'];
          if (joined === 'execution.max_spread_multiplier') return { EURUSD: 2.5 };
          return fb;
        }}
      />,
    );

    fireEvent.change(screen.getByLabelText('Add permitted symbol'), { target: { value: 'BTCUSD' } });
    fireEvent.click(screen.getByRole('button', { name: 'ADD PERMITTED' }));
    expect(upd).toHaveBeenCalledWith(['trading', 'asset_universe'], ['EURUSD', 'XAUUSD', 'BTCUSD']);
    expect(upd).toHaveBeenCalledWith(['trading', 'restricted_assets'], []);

    fireEvent.click(screen.getByLabelText('Remove permitted EURUSD'));
    fireEvent.change(screen.getByLabelText('Add restricted asset'), { target: { value: 'XAUUSD' } });
    fireEvent.click(screen.getByRole('button', { name: 'RESTRICT ASSET' }));
    expect(upd).toHaveBeenCalledWith(['trading', 'restricted_assets'], ['BTCUSD', 'XAUUSD']);

    fireEvent.click(screen.getByLabelText('Unrestrict BTCUSD'));
    fireEvent.change(screen.getByLabelText('Max spread EURUSD'), { target: { value: '4.0' } });
    fireEvent.change(screen.getByLabelText('Max spread EURUSD'), { target: { value: '0' } });
    fireEvent.change(screen.getByLabelText('Spread symbol'), { target: { value: 'GBPUSD' } });
    fireEvent.change(screen.getByLabelText('Spread multiplier'), { target: { value: '3.2' } });
    fireEvent.click(screen.getByRole('button', { name: 'SET SPREAD LIMIT' }));
    expect(upd).toHaveBeenCalledWith(['execution', 'max_spread_multiplier'], { EURUSD: 2.5, GBPUSD: 3.2 });
    fireEvent.click(screen.getByLabelText('Remove spread rule EURUSD'));
  });

  it('navigates all 6 Settings tabs (App SafeMode/Sound, LLM, Budget, Plugins/MCP, Credential Vault)', async () => {
    vi.spyOn(api, 'configSettings').mockResolvedValue({ settings: baseSettings, raw_yaml: baseYaml } as never);
    vi.spyOn(api, 'configSchema').mockResolvedValue({} as never);
    vi.spyOn(api, 'strategyProfiles').mockResolvedValue({ active_profile: 'balanced', profiles: [] } as never);

    vi.spyOn(api, 'enterSafeMode').mockResolvedValue({
      role: 'operator',
      authenticated_role: 'admin',
      safe_mode: true,
    } as never);
    vi.spyOn(api, 'elevateFromSafeMode')
      .mockRejectedValueOnce(new Error('Invalid PIN'))
      .mockResolvedValueOnce({ role: 'admin', authenticated_role: 'admin', safe_mode: false } as never);

    vi.spyOn(api, 'configModels').mockResolvedValue({
      providers: ['openai', 'gemini'],
      models: [{ model_id: 'gpt-6', provider: 'openai', in_use_by: ['chat_fast'] }],
    } as never);
    vi.spyOn(api, 'agentsHierarchy').mockResolvedValue({
      groups: [
        {
          group_id: 'orch',
          label: 'Orchestration',
          lead: { effective_config_role: 'chat_fast', role: 'chat_fast', primary_model: 'gpt-6', temperature: 0.2, max_tokens: 4096 },
          subagents: [{ effective_config_role: 'context_compaction', role: 'context_compaction', primary_model: 'gpt-6' }],
        },
      ],
    } as never);
    vi.spyOn(api, 'patchTaskRole').mockResolvedValue({ status: 'success' } as never);
    vi.spyOn(api, 'upsertCustomModel').mockResolvedValue({ status: 'success' } as never);
    vi.spyOn(api, 'deleteCustomModel')
      .mockRejectedValueOnce(new Error('Model in use'))
      .mockResolvedValueOnce({ status: 'success' } as never);
    vi.spyOn(api, 'testConfigModel')
      .mockResolvedValueOnce({ ok: true, model_id: 'gpt-6', provider: 'openai', latency_ms: 44, preview: 'OK' } as never)
      .mockRejectedValueOnce(new Error('timeout'));

    vi.spyOn(api, 'budgetAndLimits').mockResolvedValue({
      enforce: true,
      daily_budget_usd: 5,
      weekly_budget_usd: 20,
      monthly_budget_usd: 60,
      daily_token_budget: 100000,
      provider_rate_limits: { gemini: { provider: 'gemini', max_concurrent_per_key: 2 } },
      live_status: { trading: { is_paused: false } },
    } as never);
    vi.spyOn(api, 'updateBudgetAndLimits').mockResolvedValue({ enforce: true, daily_budget_usd: 9 } as never);
    vi.spyOn(api, 'clearBudgetPause').mockResolvedValue({ status: 'success', message: 'Cleared pause' } as never);
    vi.spyOn(api, 'tokensSummary').mockResolvedValue({ total_tokens: 0, estimated_cost_usd: 0, error_count: 0 } as never);
    vi.spyOn(api, 'tokensRoles').mockResolvedValue({ items: [] } as never);
    vi.spyOn(api, 'tokensSubsystems').mockResolvedValue({ items: [] } as never);
    vi.spyOn(api, 'tokensSymbols').mockResolvedValue({ items: [] } as never);
    vi.spyOn(api, 'tokensRecent').mockResolvedValue({ items: [] } as never);
    vi.spyOn(api, 'tokenContextTracker').mockResolvedValue({} as never);
    vi.spyOn(api, 'tokenPerTurnCost').mockResolvedValue({ cycles: [] } as never);

    vi.spyOn(api, 'mcpClients').mockResolvedValue({
      servers: [{ name: 'sqlite_srv', transport: 'stdio', command: 'python', running: true, cached_tools_count: 2 }],
    } as never);
    vi.spyOn(api, 'mcpTools').mockResolvedValue({ tools: [], count: 4 } as never);
    vi.spyOn(api, 'upsertMcpClient').mockResolvedValue({ status: 'success' } as never);
    vi.spyOn(api, 'testMcpClient').mockResolvedValue({ name: 'sqlite_srv', ok: true, tools_count: 1, tools: ['q'] } as never);
    vi.spyOn(api, 'deleteMcpClient').mockResolvedValue({ status: 'success' } as never);
    vi.spyOn(api, 'plugins').mockResolvedValue({ plugins: [] } as never);
    vi.spyOn(api, 'pluginCatalog').mockResolvedValue({ catalog: [] } as never);

    vi.spyOn(api, 'credentialEnvs').mockResolvedValue({
      items: [{ key: 'GEMINI_API_KEY', category: 'llm', is_set: true, source: 'env', masked_preview: '****1234' }],
    } as never);
    vi.spyOn(api, 'updateCredentialEnvs').mockResolvedValue({ status: 'success', message: 'Saved keys' } as never);
    vi.spyOn(api, 'deleteCredentialEnv').mockResolvedValue({ status: 'success', message: 'Cleared key' } as never);
    vi.spyOn(api, 'cookieSessions').mockResolvedValue({
      twitter_health: { status: 'healthy' },
      sessions: [{ name: 'twitter_session_acct1.json', platform: 'twitter', cookie_count: 2, domains: ['.x.com'], quarantined: false }],
    } as never);
    vi.spyOn(api, 'uploadCookieSession').mockResolvedValue({ status: 'success', name: 'tv_session.json', message: 'Stored TV' } as never);
    vi.spyOn(api, 'testCookieSession').mockResolvedValue({ ok: true, message: 'Session valid' } as never);
    vi.spyOn(api, 'clearTwitterQuarantine').mockResolvedValue({ status: 'success', message: 'Cleared quarantine' } as never);
    vi.spyOn(api, 'deleteCookieSession').mockResolvedValue({ status: 'success', message: 'Deleted cookie' } as never);

    const onOpenAuthModal = vi.fn();
    render(<SettingsWorkspace onOpenAuthModal={onOpenAuthModal} />);
    await screen.findByText(/ROLE: ADMIN/i);

    // Tab 2: App (Theme, Timezone, SoundEngine, Auth Modal trigger, Safe Mode Downgrade & Elevate)
    act(() => {
      useDashboardStore.getState().setActiveTab('settings_app');
    });
    fireEvent.click(screen.getByRole('button', { name: /CONFIGURE API KEY/i }));
    expect(onOpenAuthModal).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: 'GRAPHITE DARK' }));
    expect(useDashboardStore.getState().theme).toBe('dark');
    fireEvent.click(screen.getByRole('button', { name: 'LOCAL' }));
    expect(useDashboardStore.getState().timeZoneDisplay).toBe('LOCAL');
    fireEvent.change(screen.getByLabelText('Master sound volume'), { target: { value: '40' } });
    expect(sounds.getSettings().volume).toBeCloseTo(0.4);
    fireEvent.click(screen.getByLabelText(/ALERT CUE/i));
    fireEvent.click(screen.getByRole('button', { name: 'TEST CLICK' }));
    fireEvent.click(screen.getByRole('button', { name: 'TEST ALERT' }));
    fireEvent.click(screen.getByRole('button', { name: 'TEST CHIME' }));
    fireEvent.click(screen.getByRole('button', { name: 'ACTIVE' }));

    fireEvent.click(screen.getByRole('button', { name: 'SWITCH TO OPERATOR SAFE MODE' }));
    expect(await screen.findByText(/EFFECTIVE: OPERATOR/i)).toBeInTheDocument();
    // Empty elevate rejected client-side, wrong PIN surfaces error, valid token restores
    fireEvent.click(screen.getByRole('button', { name: 'ELEVATE TO ADMIN' }));
    expect(await screen.findByText(/Enter your Admin Token or Elevation PIN/i)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Elevation method'), { target: { value: 'pin' } });
    fireEvent.change(screen.getByLabelText('Admin token or elevation PIN'), { target: { value: '0000' } });
    fireEvent.click(screen.getByRole('button', { name: 'ELEVATE TO ADMIN' }));
    expect(await screen.findByText('Invalid PIN')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Elevation method'), { target: { value: 'token' } });
    fireEvent.change(screen.getByLabelText('Admin token or elevation PIN'), { target: { value: 'adm_tok' } });
    fireEvent.click(screen.getByRole('button', { name: 'ELEVATE TO ADMIN' }));
    expect(await screen.findByText('Admin session restored.')).toBeInTheDocument();

    // Tab 3: LLM
    act(() => {
      useDashboardStore.getState().setActiveTab('settings_llm');
    });
    expect(await screen.findByText(/AGENT TASK ROLE ROUTING BY GROUP/i)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Primary model for chat_fast'), { target: { value: 'gpt-6' } });
    fireEvent.change(screen.getByLabelText('Fallback 1 for chat_fast'), { target: { value: 'gpt-6' } });
    fireEvent.change(screen.getByLabelText('Temp for chat_fast'), { target: { value: '0.3' } });
    fireEvent.change(screen.getByLabelText('Max tokens for chat_fast'), { target: { value: '8192' } });
    fireEvent.change(screen.getByLabelText('Thinking for chat_fast'), { target: { value: 'low' } });
    fireEvent.click(screen.getAllByRole('button', { name: 'APPLY' })[0]);
    expect(await screen.findByText(/Role 'chat_fast' updated/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'TEST' }));
    expect(await screen.findByText(/44ms/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'TEST' }));
    expect(await screen.findByText(/timeout/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'REGISTER MODEL' }));
    expect(await screen.findByText('Model ID is required.')).toBeInTheDocument();
    fireEvent.change(screen.getByPlaceholderText(/Model ID/i), { target: { value: 'gpt-7' } });
    fireEvent.click(screen.getByRole('button', { name: 'REGISTER MODEL' }));
    await waitFor(() => expect(api.upsertCustomModel).toHaveBeenCalled());
    fireEvent.click(screen.getByLabelText('Delete model gpt-6'));
    expect(await screen.findByText('Model in use')).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Delete model gpt-6'));

    // Tab 4: Budget
    act(() => {
      useDashboardStore.getState().setActiveTab('settings_budget');
    });
    expect(await screen.findByText(/LLM BUDGET CIRCUIT BREAKER/i)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('gemini max concurrent'), { target: { value: '4' } });
    fireEvent.click(screen.getByRole('button', { name: /SAVE BUDGET & LIMITS/i }));
    expect(await screen.findByText(/Budget ceilings & provider rate limiters updated/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /CLEAR BUDGET PAUSE/i }));
    expect(await screen.findByText('Cleared pause')).toBeInTheDocument();

    // Tab 5: Plugins & MCP
    act(() => {
      useDashboardStore.getState().setActiveTab('settings_plugins_mcp');
    });
    expect(await screen.findByText(/sqlite_srv/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'TEST' }));
    expect(await screen.findByText(/1 tools: q/i)).toBeInTheDocument();
    fireEvent.change(screen.getByPlaceholderText('Server name'), { target: { value: 'http_mcp' } });
    fireEvent.change(screen.getByLabelText('MCP transport'), { target: { value: 'sse' } });
    fireEvent.change(screen.getByPlaceholderText('https://...'), { target: { value: 'https://mcp.local/sse' } });
    fireEvent.click(screen.getByRole('button', { name: 'SAVE MCP SERVER' }));
    await waitFor(() => expect(api.upsertMcpClient).toHaveBeenCalled());
    fireEvent.click(screen.getByLabelText('Delete MCP sqlite_srv'));

    // Tab 6: Credential Vault
    act(() => {
      useDashboardStore.getState().setActiveTab('settings_credential');
    });
    expect(await screen.findByText(/MASKED ENV CREDENTIAL VAULT/i)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Secret value for GEMINI_API_KEY'), { target: { value: 'AIzaUpdatedSecret' } });
    fireEvent.click(screen.getByRole('button', { name: 'SAVE UPDATED CREDENTIALS' }));
    expect(await screen.findByText('Saved keys')).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Clear GEMINI_API_KEY'));

    fireEvent.change(screen.getByLabelText('Cookie platform'), { target: { value: 'tradingview' } });
    fireEvent.change(screen.getByLabelText('Cookies JSON payload'), { target: { value: '{"sessionid":"abc"}' } });
    fireEvent.click(screen.getByRole('button', { name: 'STORE COOKIE SESSION' }));
    expect(await screen.findByText('Stored TV')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'TEST' }));
    expect(await screen.findByText('Session valid')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'CLEAR QUARANTINE' }));
    fireEvent.click(screen.getByLabelText('Delete cookie twitter_session_acct1.json'));
  }, 20_000);

  it('enforces read-only Viewer / Safe-Mode UI guards across Budget, MCP & Credential tabs', async () => {
    vi.spyOn(api, 'plugins').mockResolvedValue({ plugins: [] } as never);
    vi.spyOn(api, 'pluginCatalog').mockResolvedValue({ catalog: [] } as never);
    vi.spyOn(api, 'tokensSummary').mockResolvedValue({ total_tokens: 0, estimated_cost_usd: 0, error_count: 0 } as never);
    vi.spyOn(api, 'tokensRoles').mockResolvedValue({ items: [] } as never);
    vi.spyOn(api, 'tokensSubsystems').mockResolvedValue({ items: [] } as never);
    vi.spyOn(api, 'tokensSymbols').mockResolvedValue({ items: [] } as never);
    vi.spyOn(api, 'tokensRecent').mockResolvedValue({ items: [] } as never);
    vi.spyOn(api, 'tokenContextTracker').mockResolvedValue({} as never);
    vi.spyOn(api, 'tokenPerTurnCost').mockResolvedValue({ cycles: [] } as never);

    useDashboardStore.setState({ userRole: 'viewer', authenticatedRole: 'viewer', safeMode: true });
    render(<SettingsWorkspace initialTab="settings_budget" />);
    expect(screen.getByText(/Budget & Rate-Limiter editing requires Admin privileges/i)).toBeInTheDocument();

    act(() => {
      useDashboardStore.getState().setActiveTab('settings_plugins_mcp');
    });
    expect(screen.getByText(/MCP Client Server management requires Admin role/i)).toBeInTheDocument();

    act(() => {
      useDashboardStore.getState().setActiveTab('settings_credential');
    });
    expect(screen.getByText(/Credential & Cookie Vault is restricted to authenticated Admin sessions/i)).toBeInTheDocument();
  });

  it('closes remaining Settings & Symbols branches (fallback tab sync, catch handlers, optional callbacks)', async () => {
    // 1. SettingsWorkspace without initialTab falls back from non-settings activeTab & syncs store updates
    vi.spyOn(api, 'configSettings').mockResolvedValue({ settings: baseSettings, raw_yaml: baseYaml } as never);
    vi.spyOn(api, 'configSchema').mockResolvedValue({} as never);
    vi.spyOn(api, 'strategyProfiles').mockResolvedValue({ active_profile: 'balanced', profiles: [] } as never);
    vi.spyOn(api, 'configModels').mockRejectedValueOnce(new Error('Models load failed')).mockRejectedValue('str model err');
    vi.spyOn(api, 'agentsHierarchy').mockResolvedValue({ groups: [] } as never);

    act(() => {
      useDashboardStore.setState({ userRole: 'admin', authenticatedRole: 'admin', safeMode: false, activeTab: 'chat_main' });
    });
    const wsView = render(<SettingsWorkspace />);
    await screen.findByText(/ROLE: ADMIN/i);
    act(() => {
      useDashboardStore.getState().setActiveTab('settings_llm');
    });
    expect(await screen.findByText('Models load failed')).toBeInTheDocument();
    wsView.unmount();

    // 2. SymbolsConfigSection without updateField & invalid/duplicate inputs
    const symNoCb = render(<SymbolsConfigSection isAdmin={true} getFieldValue={(_p, fb) => fb} />);
    fireEvent.click(screen.getByRole('button', { name: 'ADD PERMITTED' }));
    fireEvent.click(screen.getByRole('button', { name: 'RESTRICT ASSET' }));
    fireEvent.click(screen.getByRole('button', { name: 'SET SPREAD LIMIT' }));
    fireEvent.change(screen.getByLabelText('Add permitted symbol'), { target: { value: 'EURUSD' } });
    fireEvent.click(screen.getByRole('button', { name: 'ADD PERMITTED' }));
    fireEvent.change(screen.getByLabelText('Add restricted asset'), { target: { value: 'BTCUSD' } });
    fireEvent.click(screen.getByRole('button', { name: 'RESTRICT ASSET' }));
    fireEvent.change(screen.getByLabelText('Spread symbol'), { target: { value: 'GBPUSD' } });
    fireEvent.change(screen.getByLabelText('Spread multiplier'), { target: { value: '2.5' } });
    fireEvent.click(screen.getByRole('button', { name: 'SET SPREAD LIMIT' }));
    symNoCb.unmount();

    // 3. AppPreferencesTab error paths & operator downgrade
    vi.spyOn(api, 'enterSafeMode')
      .mockRejectedValueOnce(new Error('SafeMode blocked'))
      .mockRejectedValueOnce('string safe fail');
    vi.spyOn(api, 'elevateFromSafeMode').mockRejectedValueOnce('string elev err');

    act(() => {
      useDashboardStore.setState({ userRole: 'admin', authenticatedRole: 'admin', safeMode: false });
    });
    const appView = render(<SettingsWorkspace initialTab="settings_app" />);
    fireEvent.click(screen.getByRole('button', { name: 'SWITCH TO OPERATOR SAFE MODE' }));
    expect(await screen.findByText('SafeMode blocked')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'SWITCH TO READ-ONLY VIEWER SAFE MODE' }));
    expect(await screen.findByText('Failed to enter Safe Mode.')).toBeInTheDocument();
    act(() => {
      useDashboardStore.setState({ userRole: 'operator', authenticatedRole: 'admin', safeMode: true });
    });
    fireEvent.change(screen.getByLabelText('Admin token or elevation PIN'), { target: { value: 'badtok' } });
    fireEvent.click(screen.getByRole('button', { name: 'ELEVATE TO ADMIN' }));
    expect(await screen.findByText('Elevation denied.')).toBeInTheDocument();
    appView.unmount();

    // 4. LlmSettingsTab fallback providers, error catches on save/upsert/delete/probe
    vi.spyOn(api, 'configModels').mockResolvedValue({
      providers: [],
      models: [{ model_id: 'm-sparse', provider: 'openai' }],
    } as never);
    vi.spyOn(api, 'agentsHierarchy').mockResolvedValue({
      groups: [
        {
          group_id: 'g1',
          label: 'Macro Group',
          lead: { role: 'stage1_fundamental', primary_model: '' },
          subagents: [{ role: 'stage1_escalation', thinking: 'high' }],
        },
        { group_id: 'g-empty', label: 'Empty Group' },
      ],
    } as never);
    vi.spyOn(api, 'patchTaskRole')
      .mockRejectedValueOnce(new Error('Role save denied'))
      .mockRejectedValueOnce('raw role fail');
    vi.spyOn(api, 'upsertCustomModel')
      .mockRejectedValueOnce(new Error('Model upsert denied'))
      .mockRejectedValueOnce('raw model fail');
    vi.spyOn(api, 'deleteCustomModel').mockRejectedValueOnce('cannot del');
    vi.spyOn(api, 'testConfigModel')
      .mockResolvedValueOnce({ ok: false, model_id: 'm-sparse', provider: '', latency_ms: 12, error: 'Bad key' } as never)
      .mockRejectedValueOnce('probe raw fail');

    act(() => {
      useDashboardStore.setState({ userRole: 'admin', authenticatedRole: 'admin', safeMode: false });
    });
    const llmView = render(<SettingsWorkspace initialTab="settings_llm" />);
    expect(await screen.findByText(/CUSTOM MODEL CATALOG/i)).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole('button', { name: 'APPLY' })[0]);
    expect(await screen.findByText('Role save denied')).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole('button', { name: 'APPLY' })[0]);
    expect(await screen.findByText(/Failed updating role 'stage1_fundamental'/i)).toBeInTheDocument();

    fireEvent.change(screen.getByPlaceholderText(/Model ID/i), { target: { value: 'custom-m' } });
    fireEvent.click(screen.getByRole('button', { name: 'REGISTER MODEL' }));
    expect(await screen.findByText('Model upsert denied')).toBeInTheDocument();
    fireEvent.change(screen.getByPlaceholderText(/Model ID/i), { target: { value: 'custom-m2' } });
    fireEvent.click(screen.getByRole('button', { name: 'REGISTER MODEL' }));
    expect(await screen.findByText('Failed saving custom model.')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'TEST' }));
    expect(await screen.findByText(/Bad key/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'TEST' }));
    expect(await screen.findByText(/Probe failed/i)).toBeInTheDocument();

    fireEvent.click(screen.getByLabelText('Delete model m-sparse'));
    expect(await screen.findByText("Cannot delete 'm-sparse'.")).toBeInTheDocument();
    llmView.unmount();

    // 5. BudgetSettingsTab form inputs, empty status, and error branches
    vi.spyOn(api, 'tokensSummary').mockResolvedValue({ total_tokens: 0, estimated_cost_usd: 0, error_count: 0 } as never);
    vi.spyOn(api, 'tokensRoles').mockResolvedValue({ items: [] } as never);
    vi.spyOn(api, 'tokensSubsystems').mockResolvedValue({ items: [] } as never);
    vi.spyOn(api, 'tokensSymbols').mockResolvedValue({ items: [] } as never);
    vi.spyOn(api, 'tokensRecent').mockResolvedValue({ items: [] } as never);
    vi.spyOn(api, 'tokenContextTracker').mockResolvedValue({} as never);
    vi.spyOn(api, 'tokenPerTurnCost').mockResolvedValue({ cycles: [] } as never);
    vi.spyOn(api, 'budgetAndLimits')
      .mockRejectedValueOnce(new Error('Budget API error'))
      .mockRejectedValueOnce('raw budget err')
      .mockResolvedValue({} as never);
    vi.spyOn(api, 'updateBudgetAndLimits')
      .mockRejectedValueOnce(new Error('Update budget denied'))
      .mockRejectedValueOnce('raw update err');
    vi.spyOn(api, 'clearBudgetPause')
      .mockRejectedValueOnce(new Error('Clear denied'))
      .mockRejectedValueOnce('raw clear err');

    const bView1 = render(<SettingsWorkspace initialTab="settings_budget" />);
    expect(await screen.findByText('Budget API error')).toBeInTheDocument();
    bView1.unmount();

    const bView2 = render(<SettingsWorkspace initialTab="settings_budget" />);
    expect(await screen.findByText('Unable to load budget controls.')).toBeInTheDocument();
    bView2.unmount();

    const bView3 = render(<SettingsWorkspace initialTab="settings_budget" />);
    expect(await screen.findByText(/LLM BUDGET CIRCUIT BREAKER/i)).toBeInTheDocument();
    const budgetNums = screen.getAllByRole('spinbutton');
    fireEvent.change(budgetNums[0], { target: { value: '12' } });
    fireEvent.change(budgetNums[1], { target: { value: '50' } });
    fireEvent.change(budgetNums[2], { target: { value: '150' } });
    fireEvent.change(budgetNums[3], { target: { value: '250000' } });
    fireEvent.click(screen.getByLabelText(/ENFORCE BUDGET BREAKER/i));
    fireEvent.click(screen.getByRole('button', { name: /SAVE BUDGET & LIMITS/i }));
    expect(await screen.findByText('Update budget denied')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /SAVE BUDGET & LIMITS/i }));
    expect(await screen.findByText('Failed updating budget.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /CLEAR BUDGET PAUSE/i }));
    expect(await screen.findByText('Clear denied')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /CLEAR BUDGET PAUSE/i }));
    expect(await screen.findByText('Failed clearing budget pause.')).toBeInTheDocument();
    bView3.unmount();

    // 6. PluginsMcpSettingsTab stdio path, empty name, list/save/test/delete errors
    vi.spyOn(api, 'plugins').mockResolvedValue({ plugins: [] } as never);
    vi.spyOn(api, 'pluginCatalog').mockResolvedValue({ catalog: [] } as never);
    vi.spyOn(api, 'mcpTools').mockRejectedValue(new Error('tools down'));
    vi.spyOn(api, 'mcpClients')
      .mockRejectedValueOnce(new Error('MCP down'))
      .mockResolvedValue({ servers: [{ name: 'idle_srv', transport: 'stdio', running: false }] } as never);
    vi.spyOn(api, 'upsertMcpClient')
      .mockRejectedValueOnce(new Error('Save MCP fail'))
      .mockRejectedValueOnce('raw mcp fail');
    vi.spyOn(api, 'testMcpClient')
      .mockResolvedValueOnce({ name: 'idle_srv', ok: false, error: 'Refused' } as never)
      .mockRejectedValueOnce('probe raw err');
    vi.spyOn(api, 'deleteMcpClient')
      .mockRejectedValueOnce(new Error('Del MCP fail'))
      .mockRejectedValueOnce('raw del');

    const mView1 = render(<SettingsWorkspace initialTab="settings_plugins_mcp" />);
    expect(await screen.findByText('MCP down')).toBeInTheDocument();
    mView1.unmount();

    const mView2 = render(<SettingsWorkspace initialTab="settings_plugins_mcp" />);
    expect(await screen.findByText(/idle_srv \(stdio\) · IDLE/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'SAVE MCP SERVER' }));
    expect(await screen.findByText('Server name is required.')).toBeInTheDocument();
    fireEvent.change(screen.getByPlaceholderText('Server name'), { target: { value: 'py_mcp' } });
    fireEvent.change(screen.getByPlaceholderText('Executable (python/npx/uvx)'), { target: { value: 'uvx' } });
    fireEvent.change(screen.getByPlaceholderText('Args (space separated)'), { target: { value: 'mcp-sqlite --read' } });
    fireEvent.click(screen.getByRole('button', { name: 'SAVE MCP SERVER' }));
    expect(await screen.findByText('Save MCP fail')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'SAVE MCP SERVER' }));
    expect(await screen.findByText('Failed saving MCP server.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'TEST' }));
    expect(await screen.findByText(/Refused/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'TEST' }));
    expect(await screen.findByText(/MCP probe failed/i)).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Delete MCP idle_srv'));
    expect(await screen.findByText('Del MCP fail')).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Delete MCP idle_srv'));
    expect(await screen.findByText(/Failed deleting 'idle_srv'/i)).toBeInTheDocument();
    mView2.unmount();

    // 7. CredentialVaultTab filters, empty submit, load/save/delete/cookie errors, degraded/quarantined card
    vi.spyOn(api, 'credentialEnvs')
      .mockRejectedValueOnce(new Error('Vault locked'))
      .mockRejectedValueOnce('raw vault err')
      .mockResolvedValue({
        items: [
          { key: 'OPENAI_API_KEY', category: 'llm', is_set: false, source: 'unset', masked_preview: '' },
          { key: 'SET_KEY', category: 'llm', is_set: true, source: 'env', masked_preview: '****99' },
        ],
      } as never);
    vi.spyOn(api, 'cookieSessions')
      .mockResolvedValue({
        twitter_health: { status: 'degraded' },
        sessions: [{ name: 'tw_q.json', platform: 'twitter', quarantined: true, domains: [] }],
      } as never);
    vi.spyOn(api, 'updateCredentialEnvs')
      .mockRejectedValueOnce(new Error('Env save error'))
      .mockRejectedValueOnce('raw cred save err');
    vi.spyOn(api, 'deleteCredentialEnv')
      .mockRejectedValueOnce(new Error('Env del error'))
      .mockRejectedValueOnce('raw cred del err');
    vi.spyOn(api, 'uploadCookieSession')
      .mockRejectedValueOnce(new Error('Cookie save error'))
      .mockRejectedValueOnce('raw cookie err');
    vi.spyOn(api, 'testCookieSession').mockResolvedValueOnce({ ok: false, message: '' } as never);

    const cView1 = render(<SettingsWorkspace initialTab="settings_credential" />);
    expect(await screen.findByText('Vault locked')).toBeInTheDocument();
    cView1.unmount();

    const cViewErr = render(<SettingsWorkspace initialTab="settings_credential" />);
    expect(await screen.findByText('Failed loading Credential Vault.')).toBeInTheDocument();
    cViewErr.unmount();

    const cView2 = render(<SettingsWorkspace initialTab="settings_credential" />);
    expect(await screen.findByText(/tw_q\.json/i)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Filter credential category'), { target: { value: 'broker' } });
    fireEvent.change(screen.getByLabelText('Filter credential category'), { target: { value: 'all' } });
    fireEvent.click(screen.getByRole('button', { name: 'SAVE UPDATED CREDENTIALS' })); // empty early return
    fireEvent.change(screen.getByLabelText('Secret value for OPENAI_API_KEY'), { target: { value: 'sk-test' } });
    fireEvent.click(screen.getByRole('button', { name: 'SAVE UPDATED CREDENTIALS' }));
    expect(await screen.findByText('Env save error')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'SAVE UPDATED CREDENTIALS' }));
    expect(await screen.findByText('Failed saving credentials.')).toBeInTheDocument();

    fireEvent.click(screen.getByLabelText('Clear SET_KEY'));
    expect(await screen.findByText('Env del error')).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Clear SET_KEY'));
    expect(await screen.findByText('Failed removing SET_KEY.')).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('Session slug'), { target: { value: 'acct2' } });
    fireEvent.change(screen.getByLabelText('Cookies JSON payload'), { target: { value: '{"auth_token":"t"}' } });
    fireEvent.click(screen.getByRole('button', { name: 'STORE COOKIE SESSION' }));
    expect(await screen.findByText('Cookie save error')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'STORE COOKIE SESSION' }));
    expect(await screen.findByText('Invalid JSON or upload failed.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'TEST' }));
    expect(await screen.findByText('tw_q.json')).toBeInTheDocument();
    cView2.unmount();
  }, 20_000);

  it('covers remaining fallback strings & form input change handlers across Settings tabs', async () => {
    // AppPreferencesTab null userRole & operator role branches (lines 30-33)
    act(() => {
      useDashboardStore.setState({ userRole: null, authenticatedRole: null, safeMode: false });
    });
    const vNull = render(<SettingsWorkspace initialTab="settings_app" />);
    expect(screen.getByText(/EFFECTIVE: VIEWER/i)).toBeInTheDocument();
    vNull.unmount();

    act(() => {
      useDashboardStore.setState({ userRole: 'operator', authenticatedRole: 'operator', safeMode: false });
    });
    const vOp = render(<SettingsWorkspace initialTab="settings_app" />);
    expect(screen.getByRole('button', { name: 'SWITCH TO READ-ONLY VIEWER SAFE MODE' })).toBeInTheDocument();
    vOp.unmount();

    // LlmSettingsTab non-Error load fail, empty {} catalog/hierarchy fallbacks, duplicate role, empty temp
    const reloadedSpy = vi.fn();
    vi.spyOn(api, 'configModels')
      .mockRejectedValueOnce('raw load models err')
      .mockResolvedValueOnce({} as never)
      .mockResolvedValue({
        providers: ['openai', 'openrouter'],
        models: [{ model_id: 'm1', provider: 'openai', in_use_by: [] }],
      } as never);
    vi.spyOn(api, 'agentsHierarchy')
      .mockResolvedValueOnce({} as never)
      .mockResolvedValueOnce({} as never)
      .mockResolvedValue({
        groups: [
          {
            group_id: 'g',
            label: 'Group',
            lead: { role: 'chat_fast', primary_model: '' },
            subagents: [
              { role: '' },
              { role: 'dup_alias', effective_config_role: 'chat_fast' },
            ],
          },
        ],
      } as never);
    vi.spyOn(api, 'patchTaskRole').mockResolvedValue({ status: 'ok' } as never);
    vi.spyOn(api, 'upsertCustomModel').mockResolvedValue({ status: 'ok' } as never);

    act(() => {
      useDashboardStore.setState({ userRole: 'admin', authenticatedRole: 'admin', safeMode: false, llmQuota: {} as never });
    });
    const vLlmErr = render(<LlmSettingsTab />);
    expect(await screen.findByText('Failed loading LLM catalog & roles.')).toBeInTheDocument();
    vLlmErr.unmount();

    const vLlmEmpty = render(<LlmSettingsTab />);
    expect(await screen.findByText(/LIVE PROBE \(0 MODELS\)/i)).toBeInTheDocument();
    vLlmEmpty.unmount();

    const vLlm = render(<LlmSettingsTab onConfigReloaded={reloadedSpy} />);
    expect(await screen.findByText(/LIVE PROBE \(1 MODELS\)/i)).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole('button', { name: 'APPLY' })[1]); // empty role -> if (!d) return (L94)
    fireEvent.change(screen.getAllByPlaceholderText('thinking')[1], { target: { value: 'low' } }); // empty role -> updateDraft fallback (L88)
    fireEvent.change(screen.getAllByLabelText('Temp for chat_fast')[0], { target: { value: '' } });
    fireEvent.change(screen.getAllByLabelText('Max tokens for chat_fast')[0], { target: { value: '0' } });
    fireEvent.click(screen.getAllByRole('button', { name: 'APPLY' })[0]);
    await waitFor(() => expect(reloadedSpy).toHaveBeenCalledTimes(1));

    fireEvent.change(screen.getByPlaceholderText(/Model ID/i), { target: { value: 'gpt-custom' } });
    fireEvent.change(screen.getByLabelText('Custom model provider'), { target: { value: 'openai' } });
    fireEvent.change(screen.getByPlaceholderText('Wire model_name'), { target: { value: 'gpt-5-wire' } });
    fireEvent.change(screen.getByPlaceholderText('Base URL (optional)'), { target: { value: 'https://api.example.com/v1' } });
    fireEvent.change(screen.getByPlaceholderText('API key env (e.g. CUSTOM_KEY)'), { target: { value: 'CUSTOM_KEY' } });
    fireEvent.click(screen.getByRole('button', { name: 'REGISTER MODEL' }));
    await waitFor(() => expect(reloadedSpy).toHaveBeenCalledTimes(2));
    vLlm.unmount();

    // BudgetSettingsTab sparse payload, fallback numbers, clearBudgetPause w/o message, llmQuota: null
    vi.spyOn(api, 'tokensSummary').mockResolvedValue({ total_tokens: 0, estimated_cost_usd: 0, error_count: 0 } as never);
    vi.spyOn(api, 'tokensRoles').mockResolvedValue({ items: [] } as never);
    vi.spyOn(api, 'tokensSubsystems').mockResolvedValue({ items: [] } as never);
    vi.spyOn(api, 'tokensSymbols').mockResolvedValue({ items: [] } as never);
    vi.spyOn(api, 'tokensRecent').mockResolvedValue({ items: [] } as never);
    vi.spyOn(api, 'tokenContextTracker').mockResolvedValue({} as never);
    vi.spyOn(api, 'tokenPerTurnCost').mockResolvedValue({ cycles: [] } as never);
    vi.spyOn(api, 'budgetAndLimits').mockResolvedValue({
      provider_rate_limits: { gemini: {} },
      live_status: {},
    } as never);
    vi.spyOn(api, 'updateBudgetAndLimits').mockResolvedValue({} as never);
    vi.spyOn(api, 'clearBudgetPause').mockResolvedValue({ status: 'ok' } as never);

    const vBudEmpty = render(<SettingsWorkspace initialTab="settings_budget" />);
    expect(await screen.findByText('LLM PROVIDER QUOTA POOL')).toBeInTheDocument();
    vBudEmpty.unmount();

    act(() => {
      useDashboardStore.setState({ llmQuota: { models: { slot_a: {} } } as never });
    });
    const vBud = render(<SettingsWorkspace initialTab="settings_budget" />);
    expect(await screen.findByLabelText('gemini max concurrent')).toBeInTheDocument();
    expect(screen.getByText(/slot_a: 0\/0 RPD/i)).toBeInTheDocument();
    const bSpins = screen.getAllByRole('spinbutton');
    fireEvent.change(bSpins[0], { target: { value: '0' } });
    fireEvent.change(bSpins[1], { target: { value: '0' } });
    fireEvent.change(bSpins[2], { target: { value: '0' } });
    fireEvent.change(bSpins[3], { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('gemini max concurrent'), { target: { value: '' } });
    const saveBudgetBtn = screen.getByRole('button', { name: /SAVE BUDGET & LIMITS/i });
    fireEvent.submit(saveBudgetBtn.closest('form')!);
    expect(await screen.findByText(/Budget ceilings & provider rate limiters updated/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /CLEAR BUDGET PAUSE/i }));
    expect(await screen.findByText('Budget pause cleared.')).toBeInTheDocument();
    act(() => {
      useDashboardStore.setState({ llmQuota: null });
    });
    vBud.unmount();

    // PluginsMcpSettingsTab sparse ok probe & Error reject probe & sparse mcpClients/mcpTools
    vi.spyOn(api, 'plugins').mockResolvedValue({ plugins: [] } as never);
    vi.spyOn(api, 'pluginCatalog').mockResolvedValue({ catalog: [] } as never);
    vi.spyOn(api, 'mcpTools').mockResolvedValue({} as never);
    vi.spyOn(api, 'mcpClients')
      .mockRejectedValueOnce('raw mcp list err')
      .mockResolvedValueOnce({} as never)
      .mockResolvedValue({ servers: [{ name: 's1', transport: 'http', url: '' }] } as never);
    vi.spyOn(api, 'testMcpClient')
      .mockResolvedValueOnce({ name: 's1', ok: true } as never)
      .mockRejectedValueOnce(new Error('Probe network err'));

    const vMcpErr = render(<SettingsWorkspace initialTab="settings_plugins_mcp" />);
    expect(await screen.findByText('Failed loading MCP clients.')).toBeInTheDocument();
    vMcpErr.unmount();

    const vMcpEmpty = render(<SettingsWorkspace initialTab="settings_plugins_mcp" />);
    expect(await screen.findByText(/INBOUND TOOLS: 0/i)).toBeInTheDocument();
    vMcpEmpty.unmount();

    const vMcp = render(<SettingsWorkspace initialTab="settings_plugins_mcp" />);
    expect(await screen.findByText(/s1 \(http\)/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'TEST' }));
    expect(await screen.findByText(/OK \(0 tools:/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'TEST' }));
    expect(await screen.findByText(/Probe network err/i)).toBeInTheDocument();
    vMcp.unmount();

    // CredentialVaultTab sparse message fallbacks & empty payloads
    vi.spyOn(api, 'credentialEnvs')
      .mockResolvedValueOnce({} as never)
      .mockResolvedValue({
        items: [{ key: 'NO_PREVIEW', category: 'llm', is_set: true, source: 'env', masked_preview: '' }],
      } as never);
    vi.spyOn(api, 'cookieSessions')
      .mockResolvedValueOnce({} as never)
      .mockResolvedValue({ sessions: [{ name: 'tw2.json', platform: 'twitter', quarantined: false }] } as never);
    vi.spyOn(api, 'updateCredentialEnvs').mockResolvedValue({} as never);
    vi.spyOn(api, 'deleteCredentialEnv').mockResolvedValue({} as never);
    vi.spyOn(api, 'uploadCookieSession').mockResolvedValue({ name: 'tw2.json' } as never);

    const vCred = render(<SettingsWorkspace initialTab="settings_credential" />);
    expect(await screen.findByText(/X\/TWITTER: UNKNOWN/i)).toBeInTheDocument();
    vCred.unmount();

    const vCred2 = render(<SettingsWorkspace initialTab="settings_credential" />);
    expect(await screen.findByText('NO_PREVIEW')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Secret value for NO_PREVIEW'), { target: { value: 'val' } });
    fireEvent.click(screen.getByRole('button', { name: 'SAVE UPDATED CREDENTIALS' }));
    expect(await screen.findByText('Credentials updated.')).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Clear NO_PREVIEW'));
    expect(await screen.findByText('Removed NO_PREVIEW.')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Cookies JSON payload'), { target: { value: '[]' } });
    fireEvent.click(screen.getByRole('button', { name: 'STORE COOKIE SESSION' }));
    expect(await screen.findByText('Uploaded tw2.json.')).toBeInTheDocument();
    vCred2.unmount();
  }, 20_000);

  it('covers WS6 regressions: typo fix, Raw YAML viewer subtitle, Diff modal backdrop/scroll, 24+ model search/cap, >6 budget providers collapse, MCP & Vault search/empty/quarantine catches', async () => {
    // 1. AppPreferencesTab typo fix
    const appRender = render(<SettingsWorkspace initialTab="settings_app" />);
    expect(screen.getByText('SAFE-MODE DOWNGRADE-ONLY RBAC GOVERNANCE')).toBeInTheDocument();
    expect(screen.queryByText(/DOWNGADE/)).not.toBeInTheDocument();
    appRender.unmount();

    // 2. RawConfigSection read-only YAML subtitle & ConfigDiffModal backdrop + scroll invariants
    const diffCloseSpy = vi.fn();
    const { rerender: rerenderDiff, unmount: unmountDiff } = render(
      <div>
        <RawConfigSection isAdmin={false} rawViewMode="yaml" setRawViewMode={vi.fn()} rawYaml="a: 1" schema={null} />
        <PaperConfigSection isAdmin={false} getFieldValue={(_p, fb) => fb} updateField={vi.fn()} onRequestDisablePaper={vi.fn()} />
        <ConfigDiffModal
          isOpen={true}
          onClose={diffCloseSpy}
          onConfirm={vi.fn()}
          saving={false}
          diffItems={[{ path: 'trading.risk.max_positions', oldVal: 5, newVal: 10 }]}
          targetConfig={{ trading: {} }}
        />
      </div>
    );
    expect(screen.getByText('Direct read-only inspection of the active configuration file.')).toBeInTheDocument();
    const diffScroll = screen.getByTestId('config-diff-scroll-body');
    expect(diffScroll.style.overflowY).toBe('auto');
    expect(diffScroll.style.minHeight).toBe('0');
    fireEvent.click(diffScroll);
    expect(diffCloseSpy).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('dialog'));
    expect(diffCloseSpy).toHaveBeenCalledTimes(1);

    rerenderDiff(
      <ConfigDiffModal
        isOpen={true}
        onClose={diffCloseSpy}
        onConfirm={vi.fn()}
        saving={true}
        diffItems={[]}
        targetConfig={{}}
      />
    );
    fireEvent.click(screen.getByRole('dialog'));
    expect(diffCloseSpy).toHaveBeenCalledTimes(1);
    unmountDiff();

    // 3. LlmSettingsTab >24 model cap, Show All / Show Less, provider/search filter, role search
    const manyModels = Array.from({ length: 28 }, (_, i) => ({
      model_id: `model-${String(i + 1).padStart(2, '0')}`,
      provider: i === 0 ? undefined : i % 2 === 0 ? 'openai' : 'anthropic',
      in_use_by: [],
    }));
    vi.spyOn(api, 'configModels').mockResolvedValue({
      providers: ['openai', 'anthropic'],
      models: manyModels,
    } as never);
    vi.spyOn(api, 'agentsHierarchy').mockResolvedValue({
      groups: [
        {
          group_id: 'macro',
          label: 'Macro Group',
          lead: { role: 'stage1_fundamental', primary_model: 'model-01' },
          subagents: [{ role: 'stage1_escalation', primary_model: 'model-02' }],
        },
      ],
    } as never);

    const llmReg = render(<LlmSettingsTab />);
    expect(await screen.findByText('Showing 24 of 28 models')).toBeInTheDocument();
    expect(screen.queryByTitle('model-28')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Show All (28)' }));
    expect(screen.getByTitle('model-28')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Show Less (24)' })).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('Search catalog models'), { target: { value: 'model-28' } });
    expect(screen.getByTitle('model-28')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Filter catalog provider'), { target: { value: 'openai' } });
    expect(screen.getByText('No catalog models match the current filter.')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Search catalog models'), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('Filter catalog provider'), { target: { value: 'all' } });

    const roleSearch = screen.getByLabelText('Filter routing roles');
    fireEvent.change(roleSearch, { target: { value: 'escalation' } });
    expect(screen.getByText('stage1_escalation')).toBeInTheDocument();
    expect(screen.queryByText('stage1_fundamental')).not.toBeInTheDocument();
    fireEvent.change(roleSearch, { target: { value: 'nonexistent-role-xyz' } });
    expect(screen.queryByText('Macro Group')).not.toBeInTheDocument();
    llmReg.unmount();

    // 4. BudgetSettingsTab >6 providers default collapse & expand + quota warn/loss tones
    vi.spyOn(api, 'tokensSummary').mockResolvedValue({ total_tokens: 0, estimated_cost_usd: 0, error_count: 0 } as never);
    vi.spyOn(api, 'tokensRoles').mockResolvedValue({ items: [] } as never);
    vi.spyOn(api, 'tokensSubsystems').mockResolvedValue({ items: [] } as never);
    vi.spyOn(api, 'tokensSymbols').mockResolvedValue({ items: [] } as never);
    vi.spyOn(api, 'tokensRecent').mockResolvedValue({ items: [] } as never);
    vi.spyOn(api, 'tokenContextTracker').mockResolvedValue({} as never);
    vi.spyOn(api, 'tokenPerTurnCost').mockResolvedValue({ cycles: [] } as never);
    vi.spyOn(api, 'budgetAndLimits').mockResolvedValue({
      enforce: true,
      daily_budget_usd: 3,
      weekly_budget_usd: 18,
      monthly_budget_usd: 60,
      daily_token_budget: 0,
      provider_rate_limits: {
        p1: { max_concurrent_per_key: 2 },
        p2: { max_concurrent_per_key: 2 },
        p3: { max_concurrent_per_key: 2 },
        p4: { max_concurrent_per_key: 2 },
        p5: { max_concurrent_per_key: 2 },
        p6: { max_concurrent_per_key: 2 },
        p7: { max_concurrent_per_key: 2 },
      },
    } as never);

    act(() => {
      useDashboardStore.setState({
        llmQuota: {
          slots: {
            slot_zero: { remaining: 0, max_rpd: 100 },
            slot_low: { remaining: 5, max_rpd: 100 },
          },
        } as never,
      });
    });

    const budReg = render(<SettingsWorkspace initialTab="settings_budget" />);
    const toggleProvBtn = await screen.findByRole('button', { name: /Provider Concurrency Limits \(7\)/i });
    expect(toggleProvBtn).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByLabelText('p7 max concurrent')).not.toBeInTheDocument();
    fireEvent.click(toggleProvBtn);
    expect(toggleProvBtn).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByLabelText('p7 max concurrent')).toBeInTheDocument();
    expect(screen.getByText('slot_zero: 0/100 RPD').className).toContain('ws-pill--loss');
    expect(screen.getByText('slot_low: 5/100 RPD').className).toContain('ws-pill--warn');
    budReg.unmount();

    // 5. PluginsMcpSettingsTab empty MCP servers + CredentialVaultTab env search, empty cookies, CLEAR QUARANTINE ok & error catches
    vi.spyOn(api, 'mcpClients').mockResolvedValue({ servers: [] } as never);
    vi.spyOn(api, 'mcpTools').mockResolvedValue({ tools: [], count: 0 } as never);
    vi.spyOn(api, 'plugins').mockResolvedValue({ plugins: [] } as never);
    vi.spyOn(api, 'pluginCatalog').mockResolvedValue({ catalog: [] } as never);
    const mcpReg = render(<SettingsWorkspace initialTab="settings_plugins_mcp" />);
    expect(await screen.findByText('No MCP client servers configured yet.')).toBeInTheDocument();
    mcpReg.unmount();

    vi.spyOn(api, 'credentialEnvs').mockResolvedValue({
      items: [{ key: 'OPENAI_API_KEY', category: 'llm', is_set: false, source: 'unset', masked_preview: '' }],
    } as never);
    vi.spyOn(api, 'cookieSessions').mockResolvedValue({ twitter_health: { status: 'healthy' }, sessions: [] } as never);
    vi.spyOn(api, 'clearTwitterQuarantine')
      .mockResolvedValueOnce({ status: 'success' } as never)
      .mockRejectedValueOnce(new Error('Quarantine unlock denied'))
      .mockRejectedValueOnce('raw quarantine err');

    const credReg = render(<SettingsWorkspace initialTab="settings_credential" />);
    expect(await screen.findByText('No Playwright browser cookie sessions stored yet.')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Search credential keys'), { target: { value: 'NONEXISTENT' } });
    expect(screen.getByText('No credential keys match the selected category or search filter.')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'CLEAR QUARANTINE' }));
    expect(await screen.findByText('Twitter quarantine cleared.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'CLEAR QUARANTINE' }));
    expect(await screen.findByText('Quarantine unlock denied')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'CLEAR QUARANTINE' }));
    expect(await screen.findByText('Failed clearing Twitter quarantine.')).toBeInTheDocument();
    credReg.unmount();
  });
});
