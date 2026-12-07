import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { SettingsWorkspace } from '../panels/SettingsWorkspace';
import { TradeRiskSettingsTab } from '../panels/settings/TradeRiskSettingsTab';
import { EngineDataSettingsTab } from '../panels/settings/EngineDataSettingsTab';
import { LlmSettingsTab } from '../panels/settings/LlmSettingsTab';
import { ConfigDiffModal } from '../panels/config/ConfigDiffModal';
import { SymbolsConfigSection } from '../panels/config/SymbolsConfigSection';
import { useDashboardStore } from '../../store/dashboardStore';
import { api } from '../../lib/api';
import { sounds } from '../../lib/soundEffects';

const baseSettings = {
  app_name: 'Monika',
  environment: 'development',
  installation_tier: 'standard',
  ui: { theme: 'dark' },
  paper_trading: { enabled: true },
  execution: {
    max_spread_multiplier: { EURUSD: 2.5, XAUUSD: 3.0 },
  },
  trading: {
    strategy_profile: 'hybrid_optimal',
    decision_mode: 'hybrid',
    risk: {
      risk_percent_per_trade: 1.0,
      max_daily_drawdown_percent: 3.0,
      max_concurrent_positions: 5,
      max_risk_amount_usd: null,
    },
    paper_trading: { enabled: true, streak_loss_policy: 'warn_and_scale' },
    asset_universe: ['EURUSD', 'XAUUSD', 'US500', 'USOIL', 'BTCUSD', 'EXOTIC1'],
    restricted_assets: [],
    timesfm: { enabled: true },
  },
  mcp: { enabled: true, client: { timeout_seconds: 30 } },
  llm: {
    default_model: 'gemini-3.8-flash',
    task_roles: {
      analyst: { primary: 'gemini-flash', fallback_1: 'gemini-pro', temperature: 0.1, max_tokens: 4096 },
    },
  },
};

function mockMinimalTelemetryAndPlugins() {
  vi.spyOn(api, 'tokensSummary').mockResolvedValue({ total_tokens: 0, estimated_cost_usd: 0, error_count: 0 } as never);
  vi.spyOn(api, 'tokensRoles').mockResolvedValue({ items: [] } as never);
  vi.spyOn(api, 'tokensSubsystems').mockResolvedValue({ items: [] } as never);
  vi.spyOn(api, 'tokensSymbols').mockResolvedValue({ items: [] } as never);
  vi.spyOn(api, 'tokensRecent').mockResolvedValue({ items: [] } as never);
  vi.spyOn(api, 'tokenContextTracker').mockResolvedValue({} as never);
  vi.spyOn(api, 'tokenPerTurnCost').mockResolvedValue({ cycles: [] } as never);
  vi.spyOn(api, 'plugins').mockResolvedValue({ plugins: [] } as never);
  vi.spyOn(api, 'pluginCatalog').mockResolvedValue({ catalog: [] } as never);
}

describe('SettingsWorkspace & All 7 Modular Tabs', () => {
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
        slots: {
          gemini_flash: { provider: 'gemini', remaining: 1400, max_rpd: 1500 },
          low_slot: { provider: 'groq', remaining: 10, max_rpd: 100 },
        },
      } as never,
      fetchUserRole: vi.fn().mockResolvedValue(undefined),
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('handles Trade & Risk + Engine & Data load errors, Retry, all sections, Paper/Live confirm, and confirms removal of Raw YAML & LLM Snapshot', async () => {
    const cfgSpy = vi
      .spyOn(api, 'configSettings')
      .mockRejectedValueOnce(new Error('Config API offline'))
      .mockResolvedValue({ settings: baseSettings } as never);
    vi.spyOn(api, 'strategyProfiles').mockResolvedValue({
      active_profile: 'hybrid_optimal',
      decision_mode: 'hybrid',
      profiles: [{ profile_id: 'hybrid_optimal', short_name: 'Hybrid Optimal', decision_mode: 'hybrid', asset_universe: ['EURUSD', 'XAUUSD'] }],
    } as never);
    vi.spyOn(api, 'updateConfigSettings')
      .mockResolvedValueOnce({ backup_path: 'settings.yaml.bak1', reloaded: true } as never)
      .mockRejectedValueOnce(new Error('Validation rejected'));

    const trView = render(<TradeRiskSettingsTab />);
    expect(await screen.findByText(/Failed to load config: Config API offline/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(cfgSpy).toHaveBeenCalledTimes(2));
    expect(await screen.findByText(/ROLE: ADMIN/i)).toBeInTheDocument();

    // Explicitly removed clutter MUST NOT exist anywhere in Trade & Risk
    expect(screen.queryByText(/Raw YAML Viewer/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/LLM Task Roles Snapshot/i)).not.toBeInTheDocument();

    // Navigate all 8 left-rail sections
    fireEvent.click(screen.getByText('Risk Management'));
    fireEvent.click(screen.getByText('Asset Universe & Spreads'));
    fireEvent.click(screen.getByText('Auto-Execute & Protection'));
    fireEvent.click(screen.getByText('Broker & Execution'));
    fireEvent.click(screen.getByText('Paper Trading'));
    fireEvent.click(screen.getByText('Schedule & Cadence'));
    fireEvent.click(screen.getByText('Indicators & Backtest'));

    // Paper / LIVE Capital Shield modal flow
    fireEvent.click(screen.getByText('Paper Trading'));
    const paperCheckbox = screen.getByLabelText(/Enable Paper Trading/i);
    fireEvent.click(paperCheckbox);
    expect(screen.getByText(/S0 CAPITAL SHIELD/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'KEEP PAPER TRADING SAFE' }));
    fireEvent.click(paperCheckbox);
    fireEvent.click(screen.getByRole('button', { name: 'DISARM SHIELD & SWITCH TO LIVE' }));
    expect(screen.getByText('2 UNSAVED')).toBeInTheDocument();

    // Open Diff Modal -> Escape closes -> reopen -> Confirm & Hot-Reload
    fireEvent.click(screen.getAllByRole('button', { name: /Review & Save/i })[0]);
    fireEvent.keyDown(window, { key: 'Escape' });
    fireEvent.click(screen.getAllByRole('button', { name: /Review & Save/i })[0]);
    fireEvent.click(screen.getByRole('button', { name: /Confirm & Hot-Reload/i }));
    expect(await screen.findByText(/settings\.yaml\.bak1/i)).toBeInTheDocument();

    // Edit risk field -> save error
    fireEvent.click(screen.getByText('Risk Management'));
    const riskInput = screen.getByLabelText('Risk Per Trade');
    fireEvent.change(riskInput, { target: { value: '1.5' } });
    fireEvent.click(screen.getAllByRole('button', { name: /Review & Save/i })[0]);
    fireEvent.click(screen.getByRole('button', { name: /Confirm & Hot-Reload/i }));
    expect(await screen.findByText(/Failed to save settings: Validation rejected/i)).toBeInTheDocument();
    trView.unmount();

    // Standalone EngineDataSettingsTab: load error -> Retry -> navigate all 6 sections
    vi.spyOn(api, 'configSettings')
      .mockRejectedValueOnce(new Error('Engine cfg err'))
      .mockResolvedValue({ settings: baseSettings } as never);
    const engView = render(<EngineDataSettingsTab />);
    expect(await screen.findByText(/Failed to load config: Engine cfg err/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByText(/AI Pipeline & Quality/i)).toBeInTheDocument();
    fireEvent.click(screen.getByText('Evolution & Benchmark'));
    fireEvent.click(screen.getByText('Data Quality & Scrapers'));
    fireEvent.click(screen.getByText('TimesFM Forecasting'));
    fireEvent.click(screen.getByText('Notifications & Workspace'));
    fireEvent.click(screen.getByText('Security, Harness & System'));
    engView.unmount();
  }, 15_000);

  it('edits Permitted/Restricted assets, filters by symbol, batch-adds, and edits Per-Symbol Max Spread Multiplier cleanly', () => {
    const upd = vi.fn();
    render(
      <SymbolsConfigSection
        isAdmin={true}
        updateField={upd}
        getFieldValue={(path, fb) => {
          const joined = path.join('.');
          if (joined === 'trading.asset_universe') return ['EURUSD', 'GBPUSD', 'USDJPY', 'AUDUSD', 'XAUUSD', 'US500', 'USOIL', 'BTCUSD', 'FOO1'];
          if (joined === 'trading.restricted_assets') return ['DOGEUSD'];
          if (joined === 'execution.max_spread_multiplier') return { EURUSD: 2.5 };
          return fb;
        }}
      />,
    );

    // Filter symbols & batch add
    fireEvent.change(screen.getByLabelText('Filter permitted symbols'), { target: { value: 'XAU' } });
    expect(screen.getByText('XAUUSD')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Filter permitted symbols'), { target: { value: 'ZZZ_NONE' } });
    expect(screen.getByText(/No symbols match/i)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Filter permitted symbols'), { target: { value: '' } });

    fireEvent.change(screen.getByLabelText('Add permitted symbol'), { target: { value: 'DOGEUSD, XAGUSD' } });
    fireEvent.click(screen.getByRole('button', { name: 'ADD PERMITTED' }));
    expect(upd).toHaveBeenCalledWith(
      ['trading', 'asset_universe'],
      ['EURUSD', 'GBPUSD', 'USDJPY', 'AUDUSD', 'XAUUSD', 'US500', 'USOIL', 'BTCUSD', 'FOO1', 'DOGEUSD', 'XAGUSD'],
    );
    expect(upd).toHaveBeenCalledWith(['trading', 'restricted_assets'], []);

    fireEvent.click(screen.getByLabelText('Remove permitted EURUSD'));
    fireEvent.change(screen.getByLabelText('Add restricted asset'), { target: { value: 'XAUUSD' } });
    fireEvent.click(screen.getByRole('button', { name: 'RESTRICT ASSET' }));
    expect(upd).toHaveBeenCalledWith(['trading', 'restricted_assets'], ['DOGEUSD', 'XAUUSD']);

    fireEvent.click(screen.getByLabelText('Unrestrict DOGEUSD'));
    fireEvent.change(screen.getByLabelText('Max spread EURUSD'), { target: { value: '4.0' } });
    fireEvent.change(screen.getByLabelText('Max spread EURUSD'), { target: { value: '0' } });
    fireEvent.change(screen.getByLabelText('Spread symbol'), { target: { value: 'GBPUSD' } });
    fireEvent.change(screen.getByLabelText('Spread multiplier'), { target: { value: '3.2' } });
    fireEvent.click(screen.getByRole('button', { name: 'SET SPREAD LIMIT' }));
    expect(upd).toHaveBeenCalledWith(['execution', 'max_spread_multiplier'], { EURUSD: 2.5, GBPUSD: 3.2 });
    fireEvent.click(screen.getByLabelText('Remove spread rule EURUSD'));

    // Without updateField callback + empty/duplicate inputs
    const symNoCb = render(<SymbolsConfigSection isAdmin={true} getFieldValue={(_p, fb) => fb} />);
    fireEvent.click(screen.getAllByRole('button', { name: 'ADD PERMITTED' })[1]);
    fireEvent.click(screen.getAllByRole('button', { name: 'RESTRICT ASSET' })[1]);
    fireEvent.click(screen.getAllByRole('button', { name: 'SET SPREAD LIMIT' })[1]);
    fireEvent.change(screen.getAllByLabelText('Add permitted symbol')[1], { target: { value: 'EURUSD' } });
    fireEvent.keyDown(screen.getAllByLabelText('Add permitted symbol')[1], { key: 'Enter' });
    fireEvent.change(screen.getAllByLabelText('Add restricted asset')[1], { target: { value: 'BTCUSD' } });
    fireEvent.keyDown(screen.getAllByLabelText('Add restricted asset')[1], { key: 'Enter' });
    fireEvent.change(screen.getAllByLabelText('Spread symbol')[1], { target: { value: 'GBPUSD' } });
    fireEvent.change(screen.getAllByLabelText('Spread multiplier')[1], { target: { value: '2.5' } });
    fireEvent.click(screen.getAllByRole('button', { name: 'SET SPREAD LIMIT' })[1]);
    symNoCb.unmount();
  });

  it('navigates all 7 Settings tabs end-to-end including Global Search jump, App, Engine & Data, LLM, Budget, Plugins/MCP & Credential Vault', async () => {
    vi.spyOn(api, 'configSettings').mockResolvedValue({ settings: baseSettings } as never);
    vi.spyOn(api, 'strategyProfiles').mockResolvedValue({ active_profile: 'hybrid_optimal', profiles: [] } as never);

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
      models: [
        { model_id: 'gpt-6', provider: 'openai', context_window: 128000, max_output_tokens: 8192, supports_tool_calling: true, supports_caching: true, supports_vision: true, in_use_by: ['chat_fast'] },
        { model_id: 'gemini-3.8-flash', provider: 'gemini', context_window: 1048576, max_output_tokens: 8192, in_use_by: [] },
      ],
    } as never);
    vi.spyOn(api, 'configProviders').mockResolvedValue({ providers: [], count: 0 } as never);
    vi.spyOn(api, 'agentsHierarchy').mockResolvedValue({
      groups: [
        {
          group_id: 'orch',
          label: 'Orchestration',
          lead: { effective_config_role: 'chat_fast', role: 'chat_fast', primary_model: 'gpt-6', fallback_1: 'gemini-3.8-flash', temperature: 0.2, max_tokens: 4096, thinking: 'low' },
          subagents: [{ effective_config_role: 'stage1_fundamental', role: 'stage1_fundamental', primary_model: 'gpt-6' }],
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
      alert_threshold_pct: 80,
      provider_daily_caps: { gemini: 50000 },
      buckets: {
        trading: { daily_budget_usd: 4, weekly_budget_usd: 15, monthly_budget_usd: 45 },
        general: { daily_budget_usd: 1, weekly_budget_usd: 5, monthly_budget_usd: 15 },
      },
      cycle_budget: { max_tokens: 80000, max_cost_usd: 0.5, max_calls: 25, max_tool_calls: 40 },
      provider_rate_limits: {
        gemini: {
          provider: 'gemini',
          rpm: 30,
          tpm: 250000,
          rpd: 1500,
          max_concurrent_per_key: 2,
          burst_capacity: 5,
          min_delay_seconds: 0.2,
          max_wait_seconds: 30,
        },
      },
      live_status: { trading: { is_paused: false, daily_spend_usd: 1.25 } },
    } as never);
    vi.spyOn(api, 'updateBudgetAndLimits').mockResolvedValue({ enforce: true, daily_budget_usd: 9 } as never);
    vi.spyOn(api, 'clearBudgetPause').mockResolvedValue({ status: 'success', message: 'Cleared pause' } as never);
    mockMinimalTelemetryAndPlugins();
    vi.spyOn(api, 'plugins').mockResolvedValue({
      plugins: [
        {
          id: 'macro_to_asset',
          name: 'Macro To Asset',
          version: '1.0.0',
          category: 'analysis_pipeline',
          origin: 'core',
          enabled: true,
          status: 'ACTIVE',
          can_toggle: true,
          can_uninstall: false,
          description: 'Core pipeline',
        },
      ],
    } as never);
    vi.spyOn(api, 'pluginSchema')
      .mockResolvedValueOnce({ title: 'MacroCfg', properties: { enabled: { type: 'boolean', default: true } } })
      .mockRejectedValueOnce(new Error('Schema unavailable'));

    vi.spyOn(api, 'mcpClients').mockResolvedValue({
      servers: [{ name: 'sqlite_srv', transport: 'stdio', command: 'python', args: ['-m', 'srv'], running: true, cached_tools_count: 2 }],
    } as never);
    vi.spyOn(api, 'mcpTools').mockResolvedValue({ tools: [], count: 4 } as never);
    vi.spyOn(api, 'upsertMcpClient').mockResolvedValue({ status: 'success' } as never);
    vi.spyOn(api, 'testMcpClient').mockResolvedValue({ name: 'sqlite_srv', ok: true, tools_count: 1, tools: ['q'] } as never);
    vi.spyOn(api, 'deleteMcpClient').mockResolvedValue({ status: 'success' } as never);

    vi.spyOn(api, 'credentialEnvs').mockResolvedValue({
      items: [
        {
          key: 'GEMINI_API_KEY',
          category: 'llm',
          group: 'Google Gemini',
          label: 'Gemini API Key',
          description: 'Primary Gemini key',
          input_kind: 'secret',
          doc_url: 'https://aistudio.google.com/apikey',
          is_sensitive: true,
          read_only: false,
          is_set: true,
          source: 'env',
          masked_preview: '****1234',
        },
        {
          key: 'GEMINI_API_KEYS',
          category: 'llm',
          group: 'Google Gemini',
          label: 'Gemini Key Pool',
          description: 'Comma/newline pool',
          input_kind: 'key_pool',
          is_sensitive: true,
          read_only: false,
          is_set: false,
          source: 'unset',
          masked_preview: '',
        },
        {
          key: 'MT5_SERVER',
          category: 'broker',
          group: 'MetaTrader 5',
          label: 'MT5 Broker Server',
          description: 'Non-secret server name',
          input_kind: 'text',
          is_sensitive: false,
          read_only: false,
          is_set: true,
          source: 'env',
          masked_preview: 'MetaQuotes-Demo',
        },
      ],
      protected_items: [
        {
          key: 'MONIKA_ORDER_SIGNING_SECRET',
          category: 'system',
          group: 'Trust Anchors',
          label: 'Order Signing Secret',
          description: 'HMAC secret',
          input_kind: 'secret',
          is_sensitive: true,
          read_only: true,
          protection_reason: 'Host-only HMAC trust anchor.',
          is_set: true,
          source: 'env',
          masked_preview: '********',
        },
      ],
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

    // Global Search jump directly to Engine & Data -> TimesFM
    const globalSearch = screen.getByLabelText('Search all settings and credentials');
    fireEvent.focus(globalSearch);
    fireEvent.change(globalSearch, { target: { value: 'Enable TimesFM Forecasting' } });
    fireEvent.click(screen.getAllByRole('option')[0]);
    expect(await screen.findByText(/Sidecar Runtime & Model Parameters/i)).toBeInTheDocument();

    // Tab: App (Alabaster/Graphite cards, Clock, Sound, Auth Modal, Safe Mode Downgrade & Elevate, Identity section)
    act(() => {
      useDashboardStore.getState().setActiveTab('settings_app');
    });
    fireEvent.click(screen.getByRole('button', { name: /Configure API Key/i }));
    expect(onOpenAuthModal).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: /Graphite Dark/i }));
    expect(useDashboardStore.getState().theme).toBe('dark');
    fireEvent.click(screen.getByRole('button', { name: /Alabaster Light/i }));
    expect(useDashboardStore.getState().theme).toBe('light');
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

    // Tab: LLM (hydrated fallback_1, Thinking dropdown, dirty batch Apply, Quick Add, Runtime & Cache view)
    act(() => {
      useDashboardStore.getState().setActiveTab('settings_llm');
    });
    expect(await screen.findByText(/AGENT TASK ROLE ROUTING BY GROUP/i)).toBeInTheDocument();
    expect((screen.getByLabelText('Fallback 1 for chat_fast') as HTMLSelectElement).value).toBe('gemini-3.8-flash');
    fireEvent.change(screen.getByLabelText('Primary model for chat_fast'), { target: { value: 'gemini-3.8-flash' } });
    fireEvent.change(screen.getByLabelText('Fallback 1 for chat_fast'), { target: { value: 'gpt-6' } });
    fireEvent.change(screen.getByLabelText('Temp for chat_fast'), { target: { value: '0.3' } });
    fireEvent.change(screen.getByLabelText('Max tokens for chat_fast'), { target: { value: '8192' } });
    fireEvent.change(screen.getByLabelText('Thinking for chat_fast'), { target: { value: 'high' } });
    fireEvent.click(screen.getByRole('button', { name: /Apply 1 Role Change/i }));
    expect(await screen.findByText(/Updated 1 task role/i)).toBeInTheDocument();

    // Single role apply
    fireEvent.click(screen.getAllByRole('button', { name: 'APPLY' })[0]);
    expect(await screen.findByText(/Role 'chat_fast' updated/i)).toBeInTheDocument();

    // Runtime & Cache tab view
    fireEvent.click(screen.getByRole('tab', { name: /Runtime & Cache/i }));
    expect(screen.getByText(/LLM Runtime, Prompt Caching & Discovery/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('tab', { name: /All Sections/i }));

    // Probe model & Quick Add toggle
    fireEvent.click(screen.getAllByRole('button', { name: 'TEST' })[0]);
    expect(await screen.findByText(/44ms/i)).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole('button', { name: 'TEST' })[0]);
    expect(await screen.findByText(/FAIL \(0ms\) → timeout/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '+ QUICK ADD' }));
    fireEvent.click(screen.getByRole('button', { name: 'REGISTER MODEL' }));
    expect(await screen.findByText('Model ID is required.')).toBeInTheDocument();
    fireEvent.change(screen.getByPlaceholderText(/Model ID/i), { target: { value: 'gpt-7' } });
    fireEvent.click(screen.getByRole('button', { name: 'REGISTER MODEL' }));
    await waitFor(() => expect(api.upsertCustomModel).toHaveBeenCalled());
    fireEvent.click(screen.getByLabelText('Delete model gpt-6'));
    expect(await screen.findByText('Model in use')).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Delete model gpt-6'));

    // Tab: Budget (2-view toggle, buckets, cycle budget, all 7 rate-limiter columns)
    act(() => {
      useDashboardStore.getState().setActiveTab('settings_budget');
    });
    expect(await screen.findByText(/LLM BUDGET CIRCUIT BREAKER/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Cost Buckets/i }));
    fireEvent.change(screen.getByLabelText('Trading bucket daily USD'), { target: { value: '6' } });
    fireEvent.change(screen.getByLabelText('General bucket daily USD'), { target: { value: '2' } });
    fireEvent.change(screen.getByLabelText('gemini max concurrent'), { target: { value: '4' } });
    fireEvent.change(screen.getByLabelText('gemini hot wait'), { target: { value: '15' } });
    fireEvent.change(screen.getByLabelText('gemini interactive wait'), { target: { value: '25' } });
    fireEvent.change(screen.getByLabelText('gemini normal wait'), { target: { value: '60' } });
    fireEvent.change(screen.getByLabelText('gemini tpm safety'), { target: { value: '0.85' } });
    fireEvent.change(screen.getByLabelText('gemini window seconds'), { target: { value: '60' } });
    fireEvent.change(screen.getByLabelText('gemini rpd alert'), { target: { value: '85' } });
    fireEvent.click(screen.getByRole('button', { name: /SAVE BUDGET & LIMITS/i }));
    expect(await screen.findByText(/Budget ceilings, buckets & provider rate limiters updated/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /CLEAR BUDGET PAUSE/i }));
    expect(await screen.findByText('Cleared pause')).toBeInTheDocument();
    // Switch to Usage & Cost Ledger view
    fireEvent.click(screen.getByRole('tab', { name: /Usage & Cost Ledger/i }));
    fireEvent.click(screen.getByRole('tab', { name: /Controls & Rate Limiters/i }));

    // Tab: Plugins & MCP (Global MCP, Add/Edit Modal, 2-step delete, Plugin Configure drawer)
    act(() => {
      useDashboardStore.getState().setActiveTab('settings_plugins_mcp');
    });
    expect(await screen.findByText(/sqlite_srv/i)).toBeInTheDocument();
    // Open Plugin Configure drawer (success + error)
    fireEvent.click(screen.getByRole('button', { name: 'Configure' }));
    expect(await screen.findByRole('dialog', { name: /Configure Macro To Asset/i })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Done' }));
    fireEvent.click(screen.getByRole('button', { name: 'Configure' }));
    expect(await screen.findByText('Schema unavailable')).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Close plugin configuration'));

    // MCP Test, Add Modal, Edit Modal, 2-step delete
    fireEvent.click(screen.getByRole('button', { name: 'TEST' }));
    expect(await screen.findByText(/1 tools: q/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /ADD MCP SERVER/i }));
    fireEvent.click(screen.getByRole('button', { name: 'SAVE MCP SERVER' }));
    expect(await screen.findByText('Server name is required.')).toBeInTheDocument();
    fireEvent.change(screen.getByPlaceholderText('e.g. filesystem_workspace'), { target: { value: 'http_mcp' } });
    fireEvent.change(screen.getByLabelText('MCP transport'), { target: { value: 'sse' } });
    fireEvent.change(screen.getByPlaceholderText('https://mcp.example.com/sse'), { target: { value: 'https://mcp.local/sse' } });
    fireEvent.change(screen.getByPlaceholderText('Bearer token'), { target: { value: 'tok123' } });
    fireEvent.click(screen.getByRole('button', { name: 'SAVE MCP SERVER' }));
    await waitFor(() => expect(api.upsertMcpClient).toHaveBeenCalled());

    fireEvent.click(screen.getByLabelText('Edit MCP sqlite_srv'));
    fireEvent.click(screen.getByLabelText('Close MCP editor'));

    // 2-step delete MCP: first click asks Confirm Delete / Cancel
    fireEvent.click(screen.getByLabelText('Delete MCP sqlite_srv'));
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    fireEvent.click(screen.getByLabelText('Delete MCP sqlite_srv'));
    fireEvent.click(screen.getByRole('button', { name: 'Confirm Delete' }));
    await waitFor(() => expect(api.deleteMcpClient).toHaveBeenCalledWith('sqlite_srv'));

    // Tab: Credential Vault (category tabs, autofill-hardened input, draft reveal, multi-key pool, sticky Save, 2-step clear, Host-Protected tab, cookie file load)
    act(() => {
      useDashboardStore.getState().setActiveTab('settings_credential');
    });
    expect(await screen.findByText(/MASKED ENV CREDENTIAL VAULT/i)).toBeInTheDocument();
    const gemInput = screen.getByLabelText('Secret value for GEMINI_API_KEY') as HTMLInputElement;
    expect(gemInput.getAttribute('autocomplete')).toBe('new-password');
    expect(gemInput.getAttribute('data-lpignore')).toBe('true');

    fireEvent.change(gemInput, { target: { value: 'AIzaUpdatedSecret' } });
    fireEvent.click(screen.getByLabelText('Show draft GEMINI_API_KEY'));
    expect(gemInput.type).toBe('text');
    fireEvent.click(screen.getByLabelText('Hide draft GEMINI_API_KEY'));
    expect(gemInput.type).toBe('password');

    // Multi-key pool textarea counts keys
    fireEvent.change(screen.getByLabelText('Secret value for GEMINI_API_KEYS'), { target: { value: 'k1\nk2, k3' } });
    expect(screen.getByText(/3 key\(s\) detected/i)).toBeInTheDocument();

    // Save button submits both updates
    fireEvent.click(screen.getByRole('button', { name: /SAVE 2 CREDENTIAL/i }));
    expect(await screen.findByText('Saved keys')).toBeInTheDocument();

    // 2-step clear confirm
    fireEvent.click(screen.getByLabelText('Clear GEMINI_API_KEY'));
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    fireEvent.click(screen.getByLabelText('Clear GEMINI_API_KEY'));
    fireEvent.click(screen.getByRole('button', { name: 'Confirm Clear' }));
    await waitFor(() => expect(api.deleteCredentialEnv).toHaveBeenCalledWith('GEMINI_API_KEY'));

    // Category tabs including Host-Protected (Read-Only)
    fireEvent.click(screen.getByRole('tab', { name: /Host-Protected/i }));
    expect(screen.getByText('MONIKA_ORDER_SIGNING_SECRET')).toBeInTheDocument();
    expect(screen.getByText('Host-only HMAC trust anchor.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('tab', { name: /All Keys/i }));

    // Cookie session upload, test, quarantine clear, delete
    fireEvent.change(screen.getByLabelText('Cookie platform'), { target: { value: 'tradingview' } });
    fireEvent.change(screen.getByLabelText('Cookies JSON payload'), { target: { value: '{"sessionid":"abc"}' } });
    fireEvent.click(screen.getByRole('button', { name: 'STORE COOKIE SESSION' }));
    expect(await screen.findByText('Stored TV')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'TEST' }));
    expect(await screen.findByText('Session valid')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'CLEAR QUARANTINE' }));
    fireEvent.click(screen.getByLabelText('Delete cookie twitter_session_acct1.json'));
    fireEvent.click(screen.getByRole('button', { name: 'Confirm Delete' }));
  }, 20_000);

  it('enforces read-only Viewer / Safe-Mode UI guards across Budget, MCP & Credential tabs', async () => {
    vi.spyOn(api, 'configSettings').mockResolvedValue({ settings: baseSettings } as never);
    vi.spyOn(api, 'strategyProfiles').mockResolvedValue({ active_profile: 'hybrid_optimal', profiles: [] } as never);
    mockMinimalTelemetryAndPlugins();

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

  it('covers remaining error catches, edge branches, search/cap toggles, and ConfigDiffModal invariants', async () => {
    vi.spyOn(api, 'configSettings').mockResolvedValue({ settings: baseSettings } as never);
    vi.spyOn(api, 'strategyProfiles').mockResolvedValue({ active_profile: 'hybrid_optimal', profiles: [] } as never);
    mockMinimalTelemetryAndPlugins();

    // 1. SettingsWorkspace fallback from non-settings activeTab
    act(() => {
      useDashboardStore.setState({ userRole: 'admin', authenticatedRole: 'admin', safeMode: false, activeTab: 'chat_main' });
    });
    const wsFallback = render(<SettingsWorkspace />);
    await screen.findByText(/ROLE: ADMIN/i);
    wsFallback.unmount();

    // 2. AppPreferencesTab null & operator role branches + SafeMode/Elevate error catches
    vi.spyOn(api, 'enterSafeMode')
      .mockRejectedValueOnce(new Error('SafeMode blocked'))
      .mockRejectedValueOnce('string safe fail');
    vi.spyOn(api, 'elevateFromSafeMode').mockRejectedValueOnce('string elev err');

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
    expect(screen.getByText(/EFFECTIVE: OPERATOR/i)).toBeInTheDocument();
    vOp.unmount();

    act(() => {
      useDashboardStore.setState({ userRole: 'admin', authenticatedRole: 'admin', safeMode: false });
    });
    const appErr = render(<SettingsWorkspace initialTab="settings_app" />);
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
    appErr.unmount();

    // 3. ConfigDiffModal backdrop close, close button, empty state, and scroll invariants
    const closeDiff = vi.fn();
    const diffView = render(
      <ConfigDiffModal
        isOpen={true}
        onClose={closeDiff}
        onConfirm={vi.fn()}
        saving={false}
        diffItems={[{ path: 'trading.risk.risk_percent_per_trade', label: 'Risk Per Trade', oldVal: 1, newVal: 2 }]}
      />,
    );
    expect(screen.getByText('Risk Per Trade')).toBeInTheDocument();
    expect(screen.getByTestId('config-diff-scroll-body').style.overflowY).toBe('auto');
    fireEvent.click(screen.getByRole('dialog'));
    expect(closeDiff).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByLabelText('Close configuration diff modal'));
    expect(closeDiff).toHaveBeenCalledTimes(2);
    diffView.rerender(<ConfigDiffModal isOpen={true} onClose={closeDiff} onConfirm={vi.fn()} saving={true} diffItems={[]} />);
    expect(screen.getByText('No configuration differences detected.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('dialog'));
    expect(closeDiff).toHaveBeenCalledTimes(2); // locked while saving
    diffView.unmount();

    // 4. LlmSettingsTab: 28 models cap + search/provider filter + error catches + batch error
    const manyModels = Array.from({ length: 28 }, (_, i) => ({
      model_id: `prov${i % 3}/model-${i + 1}`,
      provider: i % 3 === 0 ? 'openai' : i % 3 === 1 ? 'gemini' : 'groq',
      in_use_by: i === 0 ? ['chat_fast'] : [],
    }));
    vi.spyOn(api, 'configModels')
      .mockRejectedValueOnce(new Error('Models load failed'))
      .mockRejectedValueOnce('raw load err')
      .mockResolvedValue({ providers: ['openai', 'gemini', 'groq'], models: manyModels } as never);
    vi.spyOn(api, 'configProviders').mockResolvedValue({ providers: [], count: 0 } as never);
    vi.spyOn(api, 'agentsHierarchy').mockResolvedValue({
      groups: [
        {
          group_id: 'g1',
          label: 'Macro Group',
          lead: { role: 'stage1_fundamental', primary_model: '' },
          subagents: [{ role: 'stage1_escalation', thinking: 'custom_lvl' }],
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
      .mockResolvedValueOnce({ ok: false, model_id: 'prov0/model-1', provider: '', latency_ms: 12, error: 'Bad key' } as never)
      .mockRejectedValueOnce('probe raw fail');

    act(() => {
      useDashboardStore.setState({ userRole: 'admin', authenticatedRole: 'admin', safeMode: false });
    });
    const lErr1 = render(<LlmSettingsTab />);
    expect(await screen.findByText('Models load failed')).toBeInTheDocument();
    lErr1.unmount();
    const lErr2 = render(<LlmSettingsTab />);
    expect(await screen.findByText('Failed loading LLM catalog & roles.')).toBeInTheDocument();
    lErr2.unmount();

    const llmView = render(<LlmSettingsTab />);
    expect(await screen.findByText(/Showing 24 of 28 models/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Show All \(28\)/i }));
    fireEvent.click(screen.getByRole('button', { name: /Show Less \(24\)/i }));
    fireEvent.change(screen.getByLabelText('Filter routing roles'), { target: { value: 'no_such_role' } });
    fireEvent.change(screen.getByLabelText('Filter routing roles'), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('Search catalog models'), { target: { value: 'zz_none' } });
    expect(screen.getByText('No catalog models match the current filter.')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Search catalog models'), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('Filter catalog provider'), { target: { value: 'groq' } });
    fireEvent.change(screen.getByLabelText('Filter catalog provider'), { target: { value: 'all' } });

    fireEvent.click(screen.getAllByRole('button', { name: 'APPLY' })[0]);
    expect(await screen.findByText('Role save denied')).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole('button', { name: 'APPLY' })[0]);
    expect(await screen.findByText(/Failed updating role 'stage1_fundamental'/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '+ QUICK ADD' }));
    fireEvent.change(screen.getByPlaceholderText(/Model ID/i), { target: { value: 'custom-m' } });
    fireEvent.click(screen.getByRole('button', { name: 'REGISTER MODEL' }));
    expect(await screen.findByText('Model upsert denied')).toBeInTheDocument();
    fireEvent.change(screen.getByPlaceholderText(/Model ID/i), { target: { value: 'custom-m2' } });
    fireEvent.click(screen.getByRole('button', { name: 'REGISTER MODEL' }));
    expect(await screen.findByText('Failed saving custom model.')).toBeInTheDocument();

    fireEvent.click(screen.getAllByRole('button', { name: 'TEST' })[0]);
    expect(await screen.findByText(/Bad key/i)).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole('button', { name: 'TEST' })[0]);
    expect(await screen.findByText(/Probe failed/i)).toBeInTheDocument();

    fireEvent.click(screen.getByLabelText('Delete model prov0/model-1'));
    expect(await screen.findByText("Cannot delete 'prov0/model-1'.")).toBeInTheDocument();
    llmView.unmount();

    // 5. BudgetSettingsTab: load/save/clear errors + >6 providers collapse toggle
    const eightProviders: Record<string, { provider: string; max_concurrent_per_key: number }> = {};
    for (let i = 1; i <= 8; i++) eightProviders[`prov_${i}`] = { provider: `prov_${i}`, max_concurrent_per_key: i };
    vi.spyOn(api, 'budgetAndLimits')
      .mockRejectedValueOnce(new Error('Budget API error'))
      .mockRejectedValueOnce('raw budget err')
      .mockResolvedValue({ enforce: false, provider_rate_limits: eightProviders, live_status: { trading: { is_paused: true } } } as never);
    vi.spyOn(api, 'updateBudgetAndLimits')
      .mockRejectedValueOnce(new Error('Update budget denied'))
      .mockRejectedValueOnce('raw update err');
    vi.spyOn(api, 'clearBudgetPause')
      .mockRejectedValueOnce(new Error('Clear denied'))
      .mockRejectedValueOnce('raw clear err');

    const bErr1 = render(<SettingsWorkspace initialTab="settings_budget" />);
    expect(await screen.findByText('Budget API error')).toBeInTheDocument();
    bErr1.unmount();
    const bErr2 = render(<SettingsWorkspace initialTab="settings_budget" />);
    expect(await screen.findByText('Unable to load budget controls.')).toBeInTheDocument();
    bErr2.unmount();

    const bMany = render(<SettingsWorkspace initialTab="settings_budget" />);
    expect(await screen.findByText(/Provider Concurrency & Rate Limiters \(8\)/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Provider Concurrency & Rate Limiters \(8\)/i }));
    fireEvent.click(screen.getByRole('button', { name: /Provider Concurrency & Rate Limiters \(8\)/i }));
    fireEvent.click(screen.getByLabelText(/ENFORCE BUDGET BREAKER/i));
    fireEvent.click(screen.getByRole('button', { name: /SAVE BUDGET & LIMITS/i }));
    expect(await screen.findByText('Update budget denied')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /SAVE BUDGET & LIMITS/i }));
    expect(await screen.findByText('Failed updating budget.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /CLEAR BUDGET PAUSE/i }));
    expect(await screen.findByText('Clear denied')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /CLEAR BUDGET PAUSE/i }));
    expect(await screen.findByText('Failed clearing budget pause.')).toBeInTheDocument();
    bMany.unmount();

    // 6. PluginsMcpSettingsTab: load/save/test/delete error paths + empty servers
    vi.spyOn(api, 'mcpTools').mockRejectedValue(new Error('tools down'));
    vi.spyOn(api, 'mcpClients')
      .mockRejectedValueOnce(new Error('MCP down'))
      .mockResolvedValueOnce({ servers: [] } as never)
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

    const mErr = render(<SettingsWorkspace initialTab="settings_plugins_mcp" />);
    expect(await screen.findByText('MCP down')).toBeInTheDocument();
    mErr.unmount();

    const mEmpty = render(<SettingsWorkspace initialTab="settings_plugins_mcp" />);
    expect(await screen.findByText(/No MCP client servers configured yet/i)).toBeInTheDocument();
    mEmpty.unmount();

    const mView = render(<SettingsWorkspace initialTab="settings_plugins_mcp" />);
    expect(await screen.findByText(/idle_srv/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /ADD MCP SERVER/i }));
    fireEvent.change(screen.getByPlaceholderText('e.g. filesystem_workspace'), { target: { value: 'py_mcp' } });
    fireEvent.change(screen.getByPlaceholderText('e.g. -m monika_mcp_server'), { target: { value: 'mcp-sqlite --read' } });
    fireEvent.click(screen.getByRole('button', { name: 'SAVE MCP SERVER' }));
    expect(await screen.findByText('Save MCP fail')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'SAVE MCP SERVER' }));
    expect(await screen.findByText('Failed saving MCP server.')).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Close MCP editor'));

    fireEvent.click(screen.getByRole('button', { name: 'TEST' }));
    expect(await screen.findByText(/Refused/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'TEST' }));
    expect(await screen.findByText(/MCP probe failed/i)).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Delete MCP idle_srv'));
    fireEvent.click(screen.getByRole('button', { name: 'Confirm Delete' }));
    expect(await screen.findByText('Del MCP fail')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Confirm Delete' }));
    expect(await screen.findByText(/Failed deleting 'idle_srv'/i)).toBeInTheDocument();
    mView.unmount();

    // 7. CredentialVaultTab: load/save/delete/cookie/quarantine error paths + search empty + discard + file load
    vi.spyOn(api, 'credentialEnvs')
      .mockRejectedValueOnce(new Error('Vault locked'))
      .mockRejectedValueOnce('raw vault err')
      .mockResolvedValue({
        items: [
          { key: 'OPENAI_API_KEY', category: 'llm', group: 'OpenAI', is_set: false, source: 'unset', masked_preview: '' },
          { key: 'SET_KEY', category: 'llm', group: 'OpenAI', is_set: true, source: 'env', masked_preview: '****99' },
        ],
        protected_items: [],
      } as never);
    vi.spyOn(api, 'cookieSessions').mockResolvedValue({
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
    vi.spyOn(api, 'clearTwitterQuarantine').mockRejectedValueOnce(new Error('Quarantine err'));
    vi.spyOn(api, 'deleteCookieSession').mockRejectedValueOnce(new Error('Del cookie err'));

    const cErr1 = render(<SettingsWorkspace initialTab="settings_credential" />);
    expect(await screen.findByText('Vault locked')).toBeInTheDocument();
    cErr1.unmount();
    const cErr2 = render(<SettingsWorkspace initialTab="settings_credential" />);
    expect(await screen.findByText('Failed loading Credential Vault.')).toBeInTheDocument();
    cErr2.unmount();

    const cView = render(<SettingsWorkspace initialTab="settings_credential" />);
    expect(await screen.findByText(/tw_q\.json/i)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Search credential keys'), { target: { value: 'no_such_key_999' } });
    expect(screen.getByText(/No credential keys match/i)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Search credential keys'), { target: { value: '' } });

    fireEvent.change(screen.getByLabelText('Secret value for OPENAI_API_KEY'), { target: { value: 'sk-test' } });
    fireEvent.click(screen.getByRole('button', { name: /Discard Drafts/i }));
    fireEvent.change(screen.getByLabelText('Secret value for OPENAI_API_KEY'), { target: { value: 'sk-test' } });
    fireEvent.click(screen.getByRole('button', { name: /SAVE 1 CREDENTIAL/i }));
    expect(await screen.findByText('Env save error')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /SAVE 1 CREDENTIAL/i }));
    expect(await screen.findByText('Failed saving credentials.')).toBeInTheDocument();

    fireEvent.click(screen.getByLabelText('Clear SET_KEY'));
    fireEvent.click(screen.getByRole('button', { name: 'Confirm Clear' }));
    expect(await screen.findByText('Env del error')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Confirm Clear' }));
    expect(await screen.findByText('Failed removing SET_KEY.')).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('Session slug'), { target: { value: 'acct2' } });
    fireEvent.change(screen.getByLabelText('Cookies JSON payload'), { target: { value: '{"auth_token":"t"}' } });
    fireEvent.click(screen.getByRole('button', { name: 'STORE COOKIE SESSION' }));
    expect(await screen.findByText('Cookie save error')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'STORE COOKIE SESSION' }));
    expect(await screen.findByText('Invalid JSON or upload failed.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'TEST' }));
    fireEvent.click(screen.getByRole('button', { name: 'CLEAR QUARANTINE' }));
    expect(await screen.findByText('Quarantine err')).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Delete cookie tw_q.json'));
    fireEvent.click(screen.getByRole('button', { name: 'Confirm Delete' }));
    expect(await screen.findByText('Del cookie err')).toBeInTheDocument();
    cView.unmount();
  }, 25_000);

  it('closes remaining 100% V8 branches across SettingsWorkspace, TradeRisk, EngineData, LLM, Budget, Plugins/MCP, Credential & App', async () => {
    vi.spyOn(api, 'configSettings').mockResolvedValue({ settings: baseSettings } as never);
    vi.spyOn(api, 'strategyProfiles').mockResolvedValue({
      active_profile: 'hybrid_optimal',
      decision_mode: 'hybrid',
      profiles: [{ profile_id: 'hybrid_optimal', short_name: 'Hybrid Optimal', decision_mode: 'hybrid', asset_universe: ['EURUSD', 'XAUUSD'] }],
    } as never);
    vi.spyOn(api, 'updateConfigSettings').mockResolvedValue({ reloaded: true, backup_path: 'b.bak' } as never);
    mockMinimalTelemetryAndPlugins();
    vi.spyOn(api, 'plugins').mockResolvedValue({
      plugins: [
        {
          id: 'plug_a',
          name: 'Plug A',
          version: '1.0',
          category: 'custom',
          origin: 'core',
          enabled: true,
          status: 'ACTIVE',
          can_toggle: true,
          can_uninstall: false,
          description: 'desc',
        },
      ],
    } as never);
    vi.spyOn(api, 'pluginSchema').mockRejectedValueOnce('raw schema err');

    // 1. ConfigDiffModal without label + undefined oldVal & newVal
    const dView = render(
      <ConfigDiffModal
        isOpen={true}
        onClose={vi.fn()}
        onConfirm={vi.fn()}
        saving={false}
        diffItems={[
          { path: 'a.added', oldVal: undefined, newVal: 1 },
          { path: 'b.removed', label: 'b.removed', oldVal: 2, newVal: undefined },
        ]}
      />,
    );
    expect(screen.getAllByText('—').length).toBe(2);
    dView.unmount();

    // 2. Standalone EngineDataSettingsTab dirty dot + Masthead Review & Save + StickySaveBar + Diff Modal
    const eng = render(<EngineDataSettingsTab />);
    expect(await screen.findByText(/AI Pipeline & Quality/i)).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Bull vs Bear Debate'));
    // Masthead Review & Save -> Close -> StickySaveBar Review & Save -> Confirm
    const reviewBtns = screen.getAllByRole('button', { name: /Review & Save/i });
    fireEvent.click(reviewBtns[0]);
    fireEvent.click(screen.getByLabelText('Close configuration diff modal'));
    fireEvent.click(reviewBtns[1]);
    fireEvent.click(screen.getByRole('button', { name: /Confirm & Hot-Reload/i }));
    expect(await screen.findByText(/b\.bak/i)).toBeInTheDocument();
    eng.unmount();

    // 3. Standalone TradeRiskSettingsTab: Strategy & Profiles section, dirty symbols & strategy dots, StickySaveBar Review
    const tr = render(<TradeRiskSettingsTab />);
    expect(await screen.findByText(/ROLE: ADMIN/i)).toBeInTheDocument();
    fireEvent.click(screen.getByText('Strategy & Profiles'));
    expect(screen.getByText(/Calibrated Strategy Profiles/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Hybrid Optimal/i }));
    fireEvent.click(screen.getByLabelText(/Connors RSI\(2\)/i));
    fireEvent.click(screen.getByText('Asset Universe & Spreads'));
    fireEvent.click(screen.getByLabelText('Remove permitted EURUSD'));
    const trReviewBtns = screen.getAllByRole('button', { name: /Review & Save/i });
    fireEvent.click(trReviewBtns[trReviewBtns.length - 1]);
    fireEvent.click(screen.getByLabelText('Close configuration diff modal'));
    tr.unmount();

    // 4. SettingsWorkspace Global Search jumps to Trade&Risk, App (with & without fieldId), LLM (routing/providers/runtime), Credential (mutable & protected), plus Workspace StickySaveBar + DiffModal
    vi.spyOn(api, 'configModels').mockResolvedValue({
      providers: [],
      models: [{ model_id: 'tiny-m', provider: 'openai', context_window: 512, max_output_tokens: 256 }],
    } as never);
    vi.spyOn(api, 'configProviders').mockResolvedValue({ providers: [], count: 0 } as never);
    vi.spyOn(api, 'agentsHierarchy').mockResolvedValue({
      groups: [
        {
          group_id: 'g1',
          label: 'G1',
          lead: {
            role: 'chat_fast',
            primary_model: 'uncataloged-primary',
            fallback_1: 'uncataloged-fb',
            temperature: null,
            max_tokens: null,
            thinking: null,
          },
          subagents: [{ role: 'chat_fast', primary_model: 'dup-ignored' }],
        },
      ],
    } as never);
    vi.spyOn(api, 'patchTaskRole')
      .mockRejectedValueOnce(new Error('Batch err'))
      .mockRejectedValueOnce('raw batch err')
      .mockResolvedValue({ status: 'success' } as never);
    vi.spyOn(api, 'upsertCustomModel').mockResolvedValue({ status: 'success' } as never);
    vi.spyOn(api, 'credentialEnvs').mockResolvedValue({
      items: [
        { key: 'GEMINI_API_KEY', category: 'llm', is_set: true, source: 'env', masked_preview: '' },
        { key: 'MT5_ACCOUNT', category: 'broker', is_set: false, source: 'unset', masked_preview: '' },
      ],
      protected_items: [
        { key: 'DATABASE_URL', category: 'system', read_only: true, is_set: true, source: 'env', masked_preview: '********' },
      ],
    } as never);
    vi.spyOn(api, 'cookieSessions').mockResolvedValue({
      twitter_health: {},
      sessions: [{ name: 'tw.json', platform: 'twitter', cookie_count: 1, domains: ['.x.com'], quarantined: false }],
    } as never);
    vi.spyOn(api, 'updateCredentialEnvs').mockResolvedValue({ status: 'success', message: '' } as never);
    vi.spyOn(api, 'deleteCredentialEnv').mockResolvedValue({ status: 'success', message: '' } as never);
    vi.spyOn(api, 'uploadCookieSession').mockResolvedValue({ status: 'success', name: 'tw.json', message: '' } as never);
    vi.spyOn(api, 'clearTwitterQuarantine')
      .mockResolvedValueOnce({ status: 'success', message: '' } as never)
      .mockRejectedValueOnce('raw q err');
    vi.spyOn(api, 'deleteCookieSession').mockRejectedValueOnce('raw del cookie');

    useDashboardStore.setState({
      userRole: 'admin',
      authenticatedRole: 'admin',
      safeMode: false,
      activeTab: 'settings_trade_risk',
      llmQuota: {
        timestamp: '2026-12-04T00:00:00Z',
        models: {
          empty_slot: { provider: 'openai', remaining: 0, max_rpd: 0 },
          partial_slot: { provider: 'gemini' },
        },
      } as never,
    });

    const ws = render(<SettingsWorkspace initialTab="settings_trade_risk" />);
    await screen.findByText(/ROLE: ADMIN/i);

    // Trigger Workspace StickySaveBar -> DiffModal close -> reopen -> confirm
    fireEvent.click(screen.getByText('Risk Management'));
    fireEvent.change(screen.getByLabelText('Risk Per Trade'), { target: { value: '1.8' } });
    const wsReviewBtns = screen.getAllByRole('button', { name: /Review & Save/i });
    fireEvent.click(wsReviewBtns[wsReviewBtns.length - 1]);
    fireEvent.click(screen.getByLabelText('Close configuration diff modal'));
    fireEvent.click(wsReviewBtns[wsReviewBtns.length - 1]);
    fireEvent.click(screen.getByRole('button', { name: /Confirm & Hot-Reload/i }));
    await screen.findByText(/b\.bak/i);

    const gSearch = screen.getByLabelText('Search all settings and credentials');
    const jump = (q: string) => {
      fireEvent.focus(gSearch);
      fireEvent.change(gSearch, { target: { value: q } });
      fireEvent.click(screen.getAllByRole('option')[0]);
    };

    // Jump to Trade & Risk field + section-only destination
    jump('Risk Per Trade');
    jump('Asset Universe & Spread Multipliers');

    // Jump to Engine & Data (section-only without fieldId + with fieldId)
    jump('Engine & Data Pipeline');
    jump('Enable TimesFM Forecasting');

    // Jump to App with fieldId & without fieldId
    jump('Instance Name');
    jump('Theme, Audio Cues & Safe Mode');

    // Jump to LLM routing, providers, and runtime fieldId
    jump('LLM Task Role Routing');
    await screen.findByText(/AGENT TASK ROLE ROUTING BY GROUP/i);
    jump('Default Model ID');
    await screen.findByText(/LLM Runtime, Prompt Caching & Discovery/i);
    fireEvent.click(screen.getByRole('tab', { name: /All Sections/i }));

    // Edit uncataloged primary/fallback + empty temp/0 tokens/blank thinking + batch apply errors & Quick Add inputs
    fireEvent.change(screen.getAllByLabelText('Temp for chat_fast')[0], { target: { value: '' } });
    fireEvent.change(screen.getAllByLabelText('Max tokens for chat_fast')[0], { target: { value: '0' } });
    fireEvent.change(screen.getAllByLabelText('Primary model for chat_fast')[0], { target: { value: '' } });
    fireEvent.change(screen.getAllByLabelText('Fallback 1 for chat_fast')[0], { target: { value: '' } });
    fireEvent.click(screen.getByRole('button', { name: /Apply 1 Role Change/i }));
    expect(await screen.findByText('Batch err')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Apply 1 Role Change/i }));
    expect(await screen.findByText('Batch role update failed.')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '+ QUICK ADD' }));
    fireEvent.change(screen.getByLabelText('Custom model provider'), { target: { value: 'anthropic' } });
    fireEvent.change(screen.getByPlaceholderText('Wire model_name'), { target: { value: 'claude-test' } });
    fireEvent.change(screen.getByPlaceholderText('Base URL (optional)'), { target: { value: 'https://api.example.com' } });
    fireEvent.change(screen.getByPlaceholderText('API key env (e.g. CUSTOM_KEY)'), { target: { value: 'CUSTOM_KEY' } });
    fireEvent.change(screen.getByPlaceholderText(/Model ID/i), { target: { value: 'claude-test' } });
    fireEvent.click(screen.getByRole('button', { name: 'REGISTER MODEL' }));
    await waitFor(() => expect(api.upsertCustomModel).toHaveBeenCalled());

    // Jump to Credential (mutable, no-key destination, & host-protected via secret_link!)
    jump('Google Gemini API Keys');
    await screen.findByText(/MASKED ENV CREDENTIAL VAULT/i);
    jump('Playwright Cookie Sessions');
    jump('Database URL');
    fireEvent.click(screen.getByRole('button', { name: /Open Vault/i }));
    await screen.findByText(/MASKED ENV CREDENTIAL VAULT/i);
    fireEvent.click(screen.getByRole('tab', { name: /Broker & Execution/i }));
    fireEvent.click(screen.getByRole('tab', { name: /All Keys/i }));
    fireEvent.change(screen.getByLabelText('Search credential keys'), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('Secret value for MT5_ACCOUNT'), { target: { value: '123456' } });
    // Click Sticky Save Bar's Save button & Discard button
    const stickyRegion = screen.getByRole('region', { name: 'Pending credential updates' });
    fireEvent.click(stickyRegion.querySelector('button.ws-btn-subtle') as HTMLButtonElement);
    fireEvent.change(screen.getByLabelText('Secret value for MT5_ACCOUNT'), { target: { value: '123456' } });
    const stickyRegion2 = screen.getByRole('region', { name: 'Pending credential updates' });
    fireEvent.click(stickyRegion2.querySelector('button.ws-btn-primary') as HTMLButtonElement);
    expect(await screen.findByText('Credentials updated and runtime refreshed.')).toBeInTheDocument();

    // Clear with empty message fallback
    fireEvent.click(screen.getByLabelText('Clear GEMINI_API_KEY'));
    fireEvent.click(screen.getByRole('button', { name: 'Confirm Clear' }));
    expect(await screen.findByText('Removed GEMINI_API_KEY.')).toBeInTheDocument();

    // Cookie JSON file select: empty, valid, read-error + Cancel delete + non-Error delete/quarantine catches
    const fileInput = screen.getByLabelText('Upload cookie JSON file');
    fireEvent.change(fileInput, { target: { files: [] } });
    const goodFile = { name: 'cookies.json', text: vi.fn().mockResolvedValue('[{"name":"a","value":"b"}]') };
    fireEvent.change(fileInput, { target: { files: [goodFile] } });
    expect(await screen.findByText(/Loaded cookies\.json/i)).toBeInTheDocument();
    const badFile = { name: 'broken.json', text: vi.fn().mockRejectedValue(new Error('boom')) };
    fireEvent.change(fileInput, { target: { files: [badFile] } });
    expect(await screen.findByText('Could not read broken.json.')).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('Cookies JSON payload'), { target: { value: '[]' } });
    fireEvent.click(screen.getByRole('button', { name: 'STORE COOKIE SESSION' }));
    expect(await screen.findByText('Uploaded tw.json.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'CLEAR QUARANTINE' }));
    expect(await screen.findByText('Twitter quarantine cleared.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'CLEAR QUARANTINE' }));
    expect(await screen.findByText('Failed clearing Twitter quarantine.')).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Delete cookie tw.json'));
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    fireEvent.click(screen.getByLabelText('Delete cookie tw.json'));
    fireEvent.click(screen.getByRole('button', { name: 'Confirm Delete' }));
    expect(await screen.findByText('Failed deleting cookie session.')).toBeInTheDocument();

    // Tab: Budget — edit ALL 17 controls & empty/fallback fields
    vi.spyOn(api, 'budgetAndLimits').mockResolvedValue({
      enforce: undefined,
      daily_budget_usd: 0,
      weekly_budget_usd: 0,
      monthly_budget_usd: 0,
      alert_threshold_pct: 0,
      daily_token_budget: 0,
      buckets: { trading: {}, general: {} },
      cycle_budget: { max_cycle_cost_usd: 0.75, max_cycle_tokens: 50000 },
      provider_rate_limits: {
        gemini: {
          provider: 'gemini',
          max_concurrent_per_key: 0,
          hot_path_max_wait_seconds: 10,
          interactive_max_wait_seconds: 20,
          normal_max_wait_seconds: 40,
          tpm_safety_factor: 0.8,
          window_seconds: 60,
          rpd_alert_threshold_pct: 90,
        },
      },
      live_status: {},
    } as never);
    vi.spyOn(api, 'updateBudgetAndLimits').mockResolvedValue({ enforce: true } as never);
    vi.spyOn(api, 'clearBudgetPause').mockResolvedValue({ status: 'success', message: '' } as never);

    act(() => {
      useDashboardStore.getState().setActiveTab('settings_budget');
    });
    expect(await screen.findByText(/LLM BUDGET CIRCUIT BREAKER/i)).toBeInTheDocument();
    // Edit top 5 spinbuttons
    fireEvent.change(screen.getByLabelText(/DAILY BUDGET \(USD\)/i), { target: { value: '10' } });
    fireEvent.change(screen.getByLabelText(/WEEKLY BUDGET \(USD\)/i), { target: { value: '40' } });
    fireEvent.change(screen.getByLabelText(/MONTHLY BUDGET \(USD\)/i), { target: { value: '120' } });
    fireEvent.change(screen.getByLabelText(/ALERT THRESHOLD/i), { target: { value: '90' } });
    fireEvent.change(screen.getByLabelText(/DAILY TOKEN BUDGET/i), { target: { value: '50000' } });
    fireEvent.click(screen.getByRole('button', { name: /Cost Buckets/i }));
    fireEvent.change(screen.getByLabelText('Trading bucket daily USD'), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('Trading bucket weekly USD'), { target: { value: '20' } });
    fireEvent.change(screen.getByLabelText('Trading bucket monthly USD'), { target: { value: '80' } });
    fireEvent.change(screen.getByLabelText('General bucket daily USD'), { target: { value: '3' } });
    fireEvent.change(screen.getByLabelText('General bucket weekly USD'), { target: { value: '10' } });
    fireEvent.change(screen.getByLabelText('General bucket monthly USD'), { target: { value: '30' } });
    fireEvent.change(screen.getByLabelText('Max cycle cost USD'), { target: { value: '0.9' } });
    fireEvent.change(screen.getByLabelText('Max cycle tokens'), { target: { value: '60000' } });
    fireEvent.change(screen.getByLabelText(/Paid Anthropic Daily Cap/i), { target: { value: '10000' } });
    fireEvent.change(screen.getByLabelText(/Paid Gemini Daily Cap/i), { target: { value: '20000' } });
    fireEvent.change(screen.getByLabelText(/Legacy Daily Token Cap/i), { target: { value: '30000' } });
    const allChecks = screen.getAllByRole('checkbox');
    for (const cb of allChecks) fireEvent.click(cb);
    fireEvent.change(screen.getByLabelText('gemini max concurrent'), { target: { value: '0' } });
    fireEvent.change(screen.getByLabelText('gemini max concurrent'), { target: { value: '2' } });
    fireEvent.click(screen.getByRole('button', { name: /SAVE BUDGET & LIMITS/i }));
    await screen.findByText(/Budget ceilings, buckets & provider rate limiters updated/i);
    fireEvent.click(screen.getByRole('button', { name: /CLEAR BUDGET PAUSE/i }));
    await screen.findByText('Budget pause cleared.');

    // Tab: Plugins & MCP — full modal field coverage, SSE server with description & disabled pill, backdrop click, non-Error plugin schema
    vi.spyOn(api, 'mcpTools').mockResolvedValue({ tools: [] } as never);
    vi.spyOn(api, 'mcpClients')
      .mockRejectedValueOnce('raw mcp load err')
      .mockResolvedValue({
        servers: [
          {
            name: 'remote_sse',
            transport: 'sse',
            url: 'https://mcp.remote/sse',
            enabled: false,
            running: false,
            has_auth_token: true,
            proxy: 'http://proxy:8080',
            timeout_seconds: 25,
            allow_local_mcp: true,
            description: 'Remote SSE tools',
          },
          { name: 'bare_stdio', transport: 'stdio', enabled: true, running: false },
          { name: 'bare_sse', transport: 'sse', enabled: true, running: false },
        ],
      } as never);
    vi.spyOn(api, 'testMcpClient').mockResolvedValue({ name: 'remote_sse', ok: true } as never);
    vi.spyOn(api, 'upsertMcpClient').mockResolvedValue({ status: 'success' } as never);

    act(() => {
      useDashboardStore.getState().setActiveTab('settings_plugins_mcp');
    });
    expect(await screen.findByText('Failed loading MCP clients.')).toBeInTheDocument();
    // Re-trigger via Configure plugin (hits non-Error catch on pluginSchema) + open/edit MCP modal
    fireEvent.click(screen.getByRole('button', { name: 'Configure' }));
    expect(await screen.findByText('raw schema err')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Done' }));

    ws.unmount();

    // Render fresh Plugins & MCP with rich SSE/bare servers
    const mcpRich = render(<SettingsWorkspace initialTab="settings_plugins_mcp" />);
    expect(await screen.findByText('Remote SSE tools')).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole('button', { name: 'TEST' })[0]);
    expect(await screen.findByText(/0 tools/i)).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Edit MCP remote_sse'));
    const mcpDialog = screen.getByRole('dialog', { name: 'MCP Server Editor' });
    mcpDialog.querySelectorAll('input[type="checkbox"]').forEach((el) => fireEvent.click(el));
    fireEvent.change(screen.getByLabelText('MCP transport'), { target: { value: 'stdio' } });
    fireEvent.change(screen.getByLabelText('MCP executable'), { target: { value: 'npx' } });
    fireEvent.change(screen.getByPlaceholderText('e.g. -m monika_mcp_server'), { target: { value: '-y srv' } });
    fireEvent.change(screen.getByPlaceholderText('30'), { target: { value: '45' } });
    fireEvent.change(screen.getByPlaceholderText('What tools does this server provide?'), { target: { value: 'Updated desc' } });
    fireEvent.click(mcpDialog); // backdrop closes modal
    fireEvent.click(screen.getByLabelText('Edit MCP bare_stdio'));
    fireEvent.click(screen.getByRole('button', { name: 'SAVE MCP SERVER' }));
    await waitFor(() => expect(api.upsertMcpClient).toHaveBeenCalled());
    mcpRich.unmount();
    // Tab: Credential Vault — empty responses, key_pool is_set, number input_kind, Load .json File button click, empty submit, protected key highlight, testCookie error
    vi.spyOn(api, 'credentialEnvs').mockResolvedValueOnce({} as never);
    vi.spyOn(api, 'cookieSessions').mockResolvedValueOnce({} as never);
    const credEmpty = render(<SettingsWorkspace initialTab="settings_credential" />);
    expect(await screen.findByText(/MASKED ENV CREDENTIAL VAULT/i)).toBeInTheDocument();
    const emptyForm = credEmpty.container.querySelector('form') as HTMLFormElement;
    fireEvent.submit(emptyForm);
    credEmpty.unmount();

    vi.spyOn(api, 'credentialEnvs').mockResolvedValue({
      items: [
        { key: 'GEMINI_API_KEYS', category: 'llm', group: 'Gemini', input_kind: 'key_pool', is_sensitive: true, is_set: true, source: 'env', masked_preview: '****pool' },
        { key: 'IBKR_PORT', category: 'broker', group: 'IBKR', input_kind: 'number', is_sensitive: false, is_set: false, source: 'unset', masked_preview: '' },
      ],
      protected_items: [
        { key: 'DATABASE_URL', category: 'system', read_only: true, is_set: true, source: 'env', masked_preview: '********' },
      ],
    } as never);
    vi.spyOn(api, 'cookieSessions').mockResolvedValue({
      twitter_health: { status: 'healthy' },
      sessions: [{ name: 'tw.json', platform: 'twitter', cookie_count: 1, quarantined: false }],
    } as never);
    vi.spyOn(api, 'testCookieSession')
      .mockRejectedValueOnce(new Error('Cookie test error'))
      .mockRejectedValueOnce('raw test err');

    const credExtra = render(<SettingsWorkspace initialTab="settings_credential" />);
    await screen.findByLabelText('Secret value for IBKR_PORT');
    fireEvent.click(screen.getByRole('tab', { name: /Broker & Execution/i }));
    expect((screen.getByLabelText('Secret value for IBKR_PORT') as HTMLInputElement).type).toBe('number');
    fireEvent.click(screen.getByRole('tab', { name: /All Keys/i }));
    fireEvent.click(screen.getByRole('tab', { name: /Host-Protected/i }));
    expect(screen.getByText('Host-managed in .env')).toBeInTheDocument();
    // Jump via Global Search directly to protected DATABASE_URL while protectedItems are loaded
    const gSearchCred = screen.getByLabelText('Search all settings and credentials');
    fireEvent.focus(gSearchCred);
    fireEvent.change(gSearchCred, { target: { value: 'Database URL' } });
    fireEvent.click(screen.getAllByRole('option')[0]);
    fireEvent.click(screen.getByRole('button', { name: /Open Vault/i }));
    await screen.findAllByText('DATABASE_URL');
    // Trigger Load .json File button click & testCookieSession rejection
    fireEvent.click(screen.getByRole('button', { name: /Load \.json File/i }));
    fireEvent.click(screen.getByRole('button', { name: 'TEST' }));
    expect(await screen.findByText('Cookie test error')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'TEST' }));
    expect(await screen.findByText('Cookie test failed.')).toBeInTheDocument();
    credExtra.unmount();

    // Budget edge fallbacks: no provider_rate_limits, blank USD/buckets submit, llmQuota without slots/models
    useDashboardStore.setState({ llmQuota: { timestamp: '2026-12-04T00:00:00Z' } as never });
    vi.spyOn(api, 'budgetAndLimits').mockResolvedValueOnce({ enforce: true } as never);
    const budNoProv = render(<SettingsWorkspace initialTab="settings_budget" />);
    await screen.findByText(/LLM BUDGET CIRCUIT BREAKER/i);
    budNoProv.unmount();

    vi.spyOn(api, 'budgetAndLimits').mockResolvedValue({
      enforce: true,
      daily_budget_usd: 5,
      weekly_budget_usd: 20,
      monthly_budget_usd: 60,
      alert_threshold_pct: 80,
      buckets: { trading: { daily_budget_usd: null }, general: { daily_budget_usd: null } },
      provider_rate_limits: { custom_p: { provider: 'custom_p' } },
    } as never);
    vi.spyOn(api, 'updateBudgetAndLimits').mockResolvedValue({ enforce: true } as never);
    const budEdge = render(<SettingsWorkspace initialTab="settings_budget" />);
    await screen.findByText(/LLM BUDGET CIRCUIT BREAKER/i);
    fireEvent.change(screen.getByLabelText('custom_p max concurrent'), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText(/DAILY BUDGET \(USD\)/i), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText(/WEEKLY BUDGET \(USD\)/i), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText(/MONTHLY BUDGET \(USD\)/i), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText(/ALERT THRESHOLD/i), { target: { value: '' } });
    fireEvent.submit(budEdge.container.querySelector('form') as HTMLFormElement);
    await screen.findByText(/Budget ceilings, buckets & provider rate limiters updated/i);
    budEdge.unmount();

    // LLM empty API payloads + provider without name + onConfigReloaded on single/batch/quick-add
    const onReloadCb = vi.fn();
    vi.spyOn(api, 'configModels')
      .mockResolvedValueOnce({} as never)
      .mockResolvedValue({
        providers: ['openai'],
        models: [{ model_id: 'no-prov-m' }],
      } as never);
    vi.spyOn(api, 'configProviders').mockResolvedValue({
      providers: [{ id: 'p1', display_name: 'P1', kind: 'direct', protocol: 'openai_chat', auth_mode: 'api_key', enabled: true, api_key_env: 'P1_KEY' }],
    } as never);
    vi.spyOn(api, 'agentsHierarchy')
      .mockResolvedValueOnce({} as never)
      .mockResolvedValue({
        groups: [{ group_id: 'g', label: 'G', lead: { role: 'chat_fast', primary_model: 'no-prov-m' } }],
      } as never);
    vi.spyOn(api, 'patchTaskRole').mockResolvedValue({ status: 'success' } as never);
    vi.spyOn(api, 'upsertCustomModel').mockResolvedValue({ status: 'success' } as never);
    const llmEmpty = render(<LlmSettingsTab onConfigReloaded={onReloadCb} />);
    await screen.findByText(/AGENT TASK ROLE ROUTING BY GROUP/i);
    llmEmpty.unmount();

    const llmReload = render(<LlmSettingsTab onConfigReloaded={onReloadCb} />);
    await screen.findAllByText(/no-prov-m/i);
    fireEvent.change(screen.getByLabelText('Temp for chat_fast'), { target: { value: '0.5' } });
    fireEvent.click(screen.getByRole('button', { name: /Apply 1 Role Change/i }));
    await waitFor(() => expect(onReloadCb).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole('button', { name: 'APPLY' }));
    await waitFor(() => expect(onReloadCb).toHaveBeenCalledTimes(2));
    fireEvent.click(screen.getByRole('button', { name: '+ QUICK ADD' }));
    fireEvent.change(screen.getByPlaceholderText(/Model ID/i), { target: { value: 'm-reload' } });
    fireEvent.click(screen.getByRole('button', { name: 'REGISTER MODEL' }));
    await waitFor(() => expect(onReloadCb).toHaveBeenCalledTimes(3));
    llmReload.unmount();

    // Render LLM inside SettingsWorkspace with providers so cfgCtx.navigateToCredential is wired & invoked
    const wsLlm = render(<SettingsWorkspace initialTab="settings_llm" />);
    await screen.findByTitle('Configure P1_KEY in Credential Vault');
    fireEvent.click(screen.getByTitle('Configure P1_KEY in Credential Vault'));
    wsLlm.unmount();

    // PluginsMcpSettingsTab: empty mcpClients {}, missing transport, timeout=0 & valid timeout, Error probe, Cancel modal button, create name input
    vi.spyOn(api, 'mcpClients')
      .mockResolvedValueOnce({} as never)
      .mockResolvedValue({ servers: [{ name: 'no_transport', enabled: true, running: false }] } as never);
    vi.spyOn(api, 'testMcpClient').mockRejectedValueOnce(new Error('Probe err instance'));
    vi.spyOn(api, 'upsertMcpClient').mockResolvedValue({ status: 'success' } as never);

    const mcpExtra1 = render(<SettingsWorkspace initialTab="settings_plugins_mcp" />);
    await screen.findByText(/No MCP client servers configured yet/i);
    mcpExtra1.unmount();

    const mcpExtra2 = render(<SettingsWorkspace initialTab="settings_plugins_mcp" />);
    await screen.findByText('no_transport');
    fireEvent.click(screen.getByRole('button', { name: 'TEST' }));
    expect(await screen.findByText(/Probe err instance/i)).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Edit MCP no_transport'));
    fireEvent.change(screen.getByPlaceholderText('30'), { target: { value: '0' } });
    fireEvent.submit(screen.getByRole('dialog', { name: 'MCP Server Editor' }).querySelector('form') as HTMLFormElement);
    await waitFor(() => expect(api.upsertMcpClient).toHaveBeenCalled());
    fireEvent.click(screen.getByRole('button', { name: /ADD MCP SERVER/i }));
    fireEvent.change(screen.getByPlaceholderText('e.g. filesystem_workspace'), { target: { value: 'srv_valid_t' } });
    fireEvent.change(screen.getByPlaceholderText('30'), { target: { value: '45' } });
    fireEvent.click(screen.getByRole('button', { name: 'SAVE MCP SERVER' }));
    await waitFor(() => expect(api.upsertMcpClient).toHaveBeenCalledTimes(2));
    fireEvent.click(screen.getByRole('button', { name: /ADD MCP SERVER/i }));
    fireEvent.click(screen.getByRole('button', { name: /^Cancel$/i }));
    mcpExtra2.unmount();
  }, 30_000);
});
