import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api, clearStoredToken } from '../api';
import { nodeRegistry } from '../nodeRegistry';

describe('apiOnboardingRemote 20 S1-C endpoints', () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.restoreAllMocks();
    clearStoredToken();
    localStorage.clear();
    nodeRegistry.resetForTests();
    fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ ok: true }),
    });
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    clearStoredToken();
    localStorage.clear();
    nodeRegistry.resetForTests();
  });

  it('dispatches all 9 onboarding endpoints and all 11 remote/node endpoints cleanly', async () => {
    await api.onboardingStatus();
    await api.probeLlm({ provider: 'gemini', api_key: 'AIza-test', save: true });
    await api.onboardingMt5Terminals();
    await api.probeMt5({ login: 123456, password: 'pw', server: 'Demo-Server' });
    await api.installEa({ terminal_data_dir: 'C:\\MT5\\Data', magic_number: 777001 });
    await api.probeTelegram({ bot_token: '123:abc', admin_chat_id: '999', save: true });
    await api.saveTraderProfile({ risk_preset: 'balanced', risk_per_trade_pct: 1.0, trading_style: 'swing' });
    await api.completeOnboarding();
    await api.completeOnboarding({ mark_tour_completed: true, promote_engine: false });
    await api.upgradeTier();
    await api.upgradeTier({ target_database_url: 'postgresql+asyncpg://u:p@localhost/db', dry_run: true });

    await api.nodeIdentity();
    await api.executionLeaseStatus();
    await api.executionLeaseStatus('demo-server:123456');
    await api.createPairChallenge();
    await api.createPairChallenge(180);
    await api.exchangePairChallenge({ otp_code: 'AB12-CD34', device_name: 'Pixel 9', platform: 'android' });
    await api.remoteDevices();
    await api.revokeRemoteDevice('dev_123');
    await api.registerPushToken({ push_token: 'fcm-tok' });
    await api.tunnelStatus();
    await api.configureTunnel({ enable_lan_tls: true, enable_tailscale_serve: false });
    await api.exportConfigSync();
    await api.applyConfigSync({
      bundle: {
        source_node_id: 'nd_1',
        source_label: 'PC Lokal',
        exported_at: '2026-12-09T00:00:00Z',
        settings_patch: { trading: { decision_mode: 'hybrid' } },
        markdown_files: {},
      },
      dry_run: true,
    });

    const calledUrls = fetchMock.mock.calls.map((c) => c[0]);
    expect(calledUrls).toEqual([
      '/api/v1/onboarding/status',
      '/api/v1/onboarding/probe-llm',
      '/api/v1/onboarding/mt5-terminals',
      '/api/v1/onboarding/probe-mt5',
      '/api/v1/onboarding/install-ea',
      '/api/v1/onboarding/probe-telegram',
      '/api/v1/onboarding/trader-profile',
      '/api/v1/onboarding/complete',
      '/api/v1/onboarding/complete',
      '/api/v1/onboarding/upgrade-tier',
      '/api/v1/onboarding/upgrade-tier',
      '/api/v1/remote/node/identity',
      '/api/v1/remote/node/execution-lease',
      '/api/v1/remote/node/execution-lease?account_key=demo-server%3A123456',
      '/api/v1/remote/pair/challenge?ttl_seconds=120',
      '/api/v1/remote/pair/challenge?ttl_seconds=180',
      '/api/v1/remote/pair/exchange',
      '/api/v1/remote/devices',
      '/api/v1/remote/devices/dev_123',
      '/api/v1/remote/devices/push-token',
      '/api/v1/remote/tunnel/status',
      '/api/v1/remote/tunnel/configure',
      '/api/v1/remote/config/export-sync',
      '/api/v1/remote/config/apply-sync',
    ]);
  });
});
