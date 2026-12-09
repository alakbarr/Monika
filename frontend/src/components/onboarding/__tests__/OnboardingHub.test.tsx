import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import QRCode from 'qrcode';
import { api } from '../../../lib/api';
import { setSavedLocale } from '../../../lib/i18nCopy';
import { createWebAdapter, resetNativeBridge, setNativeBridge } from '../../../lib/nativeBridge';
import { StepAiBrain } from '../StepAiBrain';
import { StepMt5Terminal } from '../StepMt5Terminal';
import { OnboardingHub } from '../OnboardingHub';
import { SpotlightTour } from '../SpotlightTour';
import type { OnboardingStatusResponse } from '../../../types/openapi';

function makeStatus(overrides: Partial<OnboardingStatusResponse> = {}): OnboardingStatusResponse {
  return {
    standby_mode: true,
    ai_ready: false,
    active_providers: [],
    mt5_terminals: [
      {
        data_dir: 'C:\\Users\\Owner\\AppData\\Roaming\\MetaQuotes\\Terminal\\ABC',
        install_dir: 'C:\\Program Files\\MetaTrader 5',
        terminal_exe: 'C:\\Program Files\\MetaTrader 5\\terminal64.exe',
        experts_dir: 'C:\\Users\\Owner\\AppData\\Roaming\\MetaQuotes\\Terminal\\ABC\\MQL5\\Experts',
        ea_installed: false,
        ea_sha256_match: false,
      },
    ],
    mt5_connected: false,
    algo_trading_enabled: false,
    ea_installed: false,
    ea_heartbeat_alive: false,
    ea_magic_match: false,
    paired_devices_count: 0,
    telegram_ready: false,
    trader_profile_ready: false,
    installation_tier: 'trial',
    deployment_mode: 'local',
    paper_trading_enabled: true,
    tour_completed: false,
    ...overrides,
  };
}

describe('OnboardingHub, 4 Guided Steps, Trial->Full & SpotlightTour', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    localStorage.clear();
    setSavedLocale('id');
    resetNativeBridge();
    vi.spyOn(QRCode, 'toDataURL').mockResolvedValue('data:image/png;base64,QRDATA' as never);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    resetNativeBridge();
  });

  it('covers OnboardingHub navigation, language toggle, Step 1 AI, Trial->Full, and Launch Tour', async () => {
    const openExternalUrl = vi.fn().mockRejectedValueOnce(new Error('opener blocked')).mockResolvedValue(undefined);
    setNativeBridge({
      ...createWebAdapter(),
      openExternalUrl,
    });

    const statusSpy = vi
      .spyOn(api, 'onboardingStatus')
      .mockResolvedValueOnce(makeStatus())
      .mockResolvedValueOnce(makeStatus({ ai_ready: true, active_providers: ['gemini'] }))
      .mockRejectedValueOnce(new Error('offline status'))
      .mockResolvedValueOnce(
        makeStatus({
          ai_ready: true,
          active_providers: ['gemini'],
          installation_tier: 'trial',
          tour_completed: false,
        }),
      )
      .mockResolvedValue(
        makeStatus({
          ai_ready: true,
          active_providers: ['gemini'],
          installation_tier: 'full',
          tour_completed: false,
        }),
      );

    const probeLlmSpy = vi
      .spyOn(api, 'probeLlm')
      .mockResolvedValueOnce({
        ok: true,
        latency_ms: 42.3,
        message: 'Gemini verified',
        reconciled_disabled_providers: ['openai', 'anthropic'],
      })
      .mockResolvedValueOnce({ ok: false, latency_ms: 10, message: '' })
      .mockResolvedValueOnce({ ok: true, latency_ms: undefined as never, message: '' })
      .mockRejectedValueOnce(new Error('401 bad key'))
      .mockRejectedValueOnce('raw err');

    const upgradeSpy = vi
      .spyOn(api, 'upgradeTier')
      .mockResolvedValueOnce({
        upgraded: false,
        backup_path: 'bak.db',
        backup_sha256: 'abc',
        tables_migrated: 91,
        rows_migrated: 120,
        sequences_reset: 74,
        tsvectors_recomputed: 3,
        warnings: [],
      })
      .mockRejectedValueOnce(new Error('PG connection refused'))
      .mockRejectedValueOnce('raw upgrade fail')
      .mockResolvedValueOnce({
        upgraded: true,
        backup_path: 'bak.db',
        backup_sha256: 'abc',
        tables_migrated: 91,
        rows_migrated: 120,
        sequences_reset: 74,
        tsvectors_recomputed: 3,
        warnings: [],
      });

    const completeSpy = vi
      .spyOn(api, 'completeOnboarding')
      .mockRejectedValueOnce(new Error('Engine busy'))
      .mockRejectedValueOnce('raw complete')
      .mockResolvedValueOnce({
        promoted: true,
        standby_mode: false,
        startup_warnings: ['Optional Telegram not configured'],
      })
      .mockResolvedValueOnce({
        promoted: true,
        standby_mode: false,
      } as never);

    const onExitToDashboard = vi.fn();
    const onOpenAddNode = vi.fn();

    render(<OnboardingHub onExitToDashboard={onExitToDashboard} onOpenAddNode={onOpenAddNode} />);
    // Navigate to Step 3 while status === null first to hit status?.paired_devices_count fallback
    fireEvent.click(screen.getByRole('button', { name: /3\. HP & VPS/i }));
    await waitFor(() => expect(statusSpy).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole('button', { name: /1\. Kunci AI/i }));

    // Also cover StepAiBrain READY pill with empty activeProviders list
    const { unmount: unmAi } = render(<StepAiBrain aiReady={true} activeProviders={[]} onRefreshStatus={vi.fn()} />);
    expect(screen.getByText(/READY \(configured\)/i)).toBeInTheDocument();
    unmAi();

    // Toggle EN and back to ID
    fireEvent.click(screen.getByRole('button', { name: 'EN' }));
    expect(screen.getByText('Set Up Monika')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /ID/i }));
    expect(screen.getByText('Siapkan Monika')).toBeInTheDocument();

    // Step 1 AI: Open studio error + success, empty key validation, probe success/fail/error
    fireEvent.click(screen.getByRole('button', { name: /Buka Google AI Studio/i }));
    fireEvent.click(screen.getByRole('button', { name: /Buka Google AI Studio/i }));
    expect(openExternalUrl).toHaveBeenCalledTimes(2);

    fireEvent.click(screen.getByRole('button', { name: /Tes & Simpan/i }));
    expect(screen.getByRole('alert')).toHaveTextContent(/API key is required/i);

    fireEvent.change(screen.getByLabelText('AI Provider'), { target: { value: 'gemini' } });
    fireEvent.change(screen.getByLabelText('AI API Key'), { target: { value: 'AIzaTestKey123' } });
    fireEvent.change(screen.getByLabelText('Model Override'), { target: { value: 'gemini-2.5-flash' } });
    fireEvent.click(screen.getByRole('button', { name: /Tes & Simpan/i }));
    expect(await screen.findByText(/Gemini verified \(42 ms\)/i)).toBeInTheDocument();
    expect(screen.getByText(/Auto-reconciled models\.yaml/i)).toBeInTheDocument();

    // Fail, no-model ok=true without latency/message, & exception branches on Step 1
    fireEvent.change(screen.getByLabelText('AI API Key'), { target: { value: 'bad-key' } });
    fireEvent.click(screen.getByRole('button', { name: /Tes & Simpan/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/Verification failed/i);

    fireEvent.change(screen.getByLabelText('AI API Key'), { target: { value: 'good-no-model' } });
    fireEvent.change(screen.getByLabelText('Model Override'), { target: { value: '' } });
    fireEvent.click(screen.getByRole('button', { name: /Tes & Simpan/i }));
    expect(await screen.findByText(/Connected \(0 ms\)/i)).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('AI API Key'), { target: { value: 'err-key' } });
    fireEvent.click(screen.getByRole('button', { name: /Tes & Simpan/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/401 bad key/i);

    fireEvent.click(screen.getByRole('button', { name: /Tes & Simpan/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/LLM probe failed/i);
    expect(probeLlmSpy).toHaveBeenCalledTimes(5);

    // Trial -> Full upgrade: dry-run, errors, upgraded=true visible while status still trial, then complete
    fireEvent.change(screen.getByLabelText('Target PostgreSQL URL'), {
      target: { value: 'postgresql+asyncpg://u:p@127.0.0.1:5433/monika' },
    });
    fireEvent.click(screen.getByRole('button', { name: /Cek Dry-Run/i }));
    expect(await screen.findByRole('status')).toHaveTextContent(/DRY-RUN READY · Tables: 91/i);

    fireEvent.click(screen.getByRole('button', { name: /Upgrade Sekarang/i }));
    expect(await screen.findByText(/PG connection refused/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Upgrade Sekarang/i }));
    expect(await screen.findByText(/Trial → Full upgrade failed/i)).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('Target PostgreSQL URL'), { target: { value: '' } });
    fireEvent.click(screen.getByRole('button', { name: /Upgrade Sekarang/i }));
    expect(await screen.findByText(/UPGRADED · Tables: 91/i)).toBeInTheDocument();
    await waitFor(() => expect(upgradeSpy).toHaveBeenCalledTimes(4));

    // Skip & Complete flows
    fireEvent.click(screen.getByRole('button', { name: /Lewati ke Dashboard/i }));
    expect(onExitToDashboard).toHaveBeenCalledWith({ startTour: false });

    fireEvent.click(screen.getByRole('button', { name: /Mulai Monika/i }));
    expect(await screen.findByText(/Engine busy/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Mulai Monika/i }));
    expect(await screen.findByText(/Unable to promote engine/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Mulai Monika/i }));
    await waitFor(() => expect(onExitToDashboard).toHaveBeenCalledWith({ startTour: true }));

    fireEvent.click(screen.getByRole('button', { name: /Mulai Monika/i }));
    await waitFor(() => expect(completeSpy).toHaveBeenCalledTimes(4));
  });

  it('covers Step 2 MT5 live 2s EA poll, Step 3 QR & Tunnels, Step 4 Profile & Telegram, and SpotlightTour', async () => {
    vi.useFakeTimers();
    const copySpy = vi.fn().mockRejectedValueOnce(new Error('denied')).mockResolvedValue(undefined);
    setNativeBridge({
      ...createWebAdapter(),
      copyToClipboard: copySpy,
    });

    const statusSpy = vi
      .spyOn(api, 'onboardingStatus')
      .mockResolvedValueOnce(makeStatus())
      .mockResolvedValueOnce(makeStatus())
      .mockResolvedValueOnce(makeStatus({ mt5_connected: true, ea_installed: true, ea_heartbeat_alive: true, ea_magic_match: true }))
      .mockResolvedValue(makeStatus({ mt5_connected: true, ea_installed: true, ea_heartbeat_alive: true, ea_magic_match: true }));

    vi.spyOn(api, 'onboardingMt5Terminals').mockResolvedValue({
      terminals: [
        {
          data_dir: 'C:\\MT5\\DataA',
          install_dir: '',
          terminal_exe: 'C:\\MT5\\terminal64.exe',
          experts_dir: 'C:\\MT5\\DataA\\MQL5\\Experts',
          ea_installed: true,
          ea_sha256_match: true,
        },
        {
          data_dir: 'C:\\MT5\\DataB',
          install_dir: 'MT5 Install B',
          terminal_exe: '',
          experts_dir: 'C:\\MT5\\DataB\\MQL5\\Experts',
          ea_installed: false,
          ea_sha256_match: false,
        },
      ],
    });
    vi.spyOn(api, 'probeMt5')
      .mockResolvedValueOnce({ ok: false, message: '' })
      .mockRejectedValueOnce(new Error('MT5 IPC timeout'))
      .mockRejectedValueOnce('raw mt5')
      .mockResolvedValueOnce({ ok: true, account_name: '', balance: undefined as never, currency: '' })
      .mockResolvedValueOnce({ ok: true, account_name: 'Demo', balance: 10000, currency: 'USD', algo_trading_enabled: true, ea_installed: true });
    vi.spyOn(api, 'installEa')
      .mockResolvedValueOnce({ installed: false, target_path: '', sha256: '', ea_heartbeat_alive: false, ea_magic_match: false, message: '' })
      .mockRejectedValueOnce(new Error('Disk readonly'))
      .mockRejectedValueOnce('raw ea')
      .mockResolvedValueOnce({ installed: true, target_path: 'C:\\MT5\\AIAgent_EA.ex5', sha256: 'abc', ea_heartbeat_alive: true, ea_magic_match: true, message: '' });

    vi.spyOn(api, 'tunnelStatus').mockResolvedValue({
      lan_enabled: true,
      lan_url: '',
      lan_cert_pin: 'pin1',
      lan_network_profile: 'public',
      tailscale_installed: true,
      tailscale_connected: false,
      tailscale_ip: '100.64.0.10',
      tailscale_https_url: '',
      cloudflare_enabled: false,
      cloudflare_url: '',
    });
    vi.spyOn(api, 'configureTunnel')
      .mockRejectedValueOnce(new Error('Netsh failed'))
      .mockRejectedValueOnce('raw tun')
      .mockResolvedValueOnce({
        lan_enabled: true,
        lan_url: 'https://192.168.1.5:8443',
        lan_cert_pin: 'pin1',
        lan_network_profile: 'private',
        tailscale_installed: true,
        tailscale_connected: true,
        tailscale_ip: '100.64.0.10',
        tailscale_https_url: 'https://monika.ts.net',
        cloudflare_enabled: true,
        cloudflare_url: '',
      })
      .mockResolvedValue({
        lan_enabled: false,
        lan_url: '',
        lan_cert_pin: 'pin1',
        lan_network_profile: 'private',
        tailscale_installed: true,
        tailscale_connected: true,
        tailscale_ip: '100.64.0.10',
        tailscale_https_url: '',
        cloudflare_enabled: true,
        cloudflare_url: 'https://cf.example.com',
      });
    vi.spyOn(api, 'createPairChallenge')
      .mockRejectedValueOnce(new Error('Challenge failed'))
      .mockRejectedValueOnce('raw chg')
      .mockResolvedValue({
        challenge_id: 'chg_1',
        otp_code: 'AB12-CD34',
        qr_uri: 'monika://pair?e=https://127.0.0.1:8443&c=AB12-CD34&p=pin',
        expires_at: new Date(Date.now() + 120_000).toISOString(),
        endpoints: ['https://127.0.0.1:8443'],
        cert_pin_sha256: 'pin',
      });

    vi.spyOn(api, 'saveTraderProfile')
      .mockRejectedValueOnce(new Error('Validation error'))
      .mockRejectedValueOnce('raw prof')
      .mockResolvedValue({ status: 'ok', message: '' });
    vi.spyOn(api, 'probeTelegram')
      .mockResolvedValueOnce({ ok: false, latency_ms: 0, message: '' })
      .mockRejectedValueOnce(new Error('401 Unauthorized'))
      .mockRejectedValueOnce('raw tg')
      .mockResolvedValueOnce({ ok: true, latency_ms: undefined as never, message: 'Telegram OK' })
      .mockResolvedValue({ ok: true, latency_ms: 55, message: '' });

    const onOpenAddNode = vi.fn();
    const { unmount } = render(<OnboardingHub onExitToDashboard={vi.fn()} onOpenAddNode={onOpenAddNode} />);
    await act(async () => {
      await Promise.resolve();
    });

    // Step 2: MetaTrader 5 (wait initial auto-select effect & trigger live 2s EA poll BEFORE heartbeat ready)
    fireEvent.click(screen.getByRole('button', { name: /2\. MetaTrader 5/i }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
    });
    expect((screen.getByLabelText('Detected MT5 Terminal') as HTMLSelectElement).value).toBe('C:\\MT5\\DataA');
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2100);
    });
    expect(statusSpy.mock.calls.length).toBeGreaterThanOrEqual(2);
    fireEvent.click(screen.getByRole('button', { name: /Live Poll:/i }));

    fireEvent.change(screen.getByLabelText('Detected MT5 Terminal'), { target: { value: 'C:\\MT5\\DataB' } });
    fireEvent.click(screen.getByRole('button', { name: /Tes & Pasang EA Watchdog/i }));
    expect(screen.getByRole('alert')).toHaveTextContent(/Valid MT5 login/i);

    fireEvent.change(screen.getByLabelText('MT5 Login'), { target: { value: '123456' } });
    fireEvent.change(screen.getByLabelText('MT5 Password'), { target: { value: 'pass' } });
    fireEvent.change(screen.getByLabelText('MT5 Server'), { target: { value: 'Demo-Server' } });

    for (let i = 0; i < 4; i++) {
      await act(async () => {
        fireEvent.click(screen.getByRole('button', { name: /Tes & Pasang EA Watchdog/i }));
        await Promise.resolve();
        await Promise.resolve();
      });
    }
    expect(screen.getByRole('status')).toHaveTextContent(/MT5 Connected \(Demo-Server\) · Balance 0/i);
    // Refill cleared password after ok=true to verify 5th mock with account_name & balance
    fireEvent.change(screen.getByLabelText('MT5 Password'), { target: { value: 'pass2' } });
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /Tes & Pasang EA Watchdog/i }));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByRole('status')).toHaveTextContent(/MT5 Connected \(Demo\)/i);

    // installEa validation + branches
    fireEvent.change(screen.getByLabelText('Terminal Data Directory'), { target: { value: '' } });
    fireEvent.click(screen.getByRole('button', { name: 'Pasang EA Watchdog' }));
    expect(screen.getByRole('alert')).toHaveTextContent(/Select or enter/i);

    fireEvent.change(screen.getByLabelText('Terminal Data Directory'), { target: { value: 'C:\\MT5\\DataB' } });
    for (let i = 0; i < 4; i++) {
      await act(async () => {
        fireEvent.click(screen.getByRole('button', { name: 'Pasang EA Watchdog' }));
        await Promise.resolve();
        await Promise.resolve();
      });
    }
    expect(screen.getByRole('status')).toHaveTextContent(/EA installed/i);

    // Skip to Step 3 (Remote & VPS)
    fireEvent.click(screen.getByRole('button', { name: /Lanjut Mode Simulasi/i }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByText(/Public Wi-Fi profile detected/i)).toBeInTheDocument();

    // Tunnels error + configure + CF token + QR challenge + copy
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /Disable LAN TLS/i }));
      await Promise.resolve();
    });
    expect(screen.getByRole('alert')).toHaveTextContent(/Netsh failed/i);

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /Toggle Tailscale Serve/i }));
      await Promise.resolve();
    });
    expect(screen.getByRole('alert')).toHaveTextContent(/Tunnel configuration error/i);

    fireEvent.change(screen.getByLabelText('Cloudflare Tunnel Token'), { target: { value: 'cf-secret-tok' } });
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /Save CF Token/i }));
      await Promise.resolve();
    });
    expect(screen.getByText(/https:\/\/192\.168\.1\.5:8443/i)).toBeInTheDocument();
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /Disable LAN TLS/i }));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByText(/LAN TLS: disabled/i)).toBeInTheDocument();

    for (let i = 0; i < 3; i++) {
      await act(async () => {
        fireEvent.click(screen.getByRole('button', { name: /Buat QR Pairing/i }));
        await Promise.resolve();
        await Promise.resolve();
        await Promise.resolve();
      });
    }
    expect(screen.getByAltText('Monika Pairing QR Code')).toBeInTheDocument();
    expect(screen.getByText('AB12-CD34')).toBeInTheDocument();

    // Countdown tick + Copy error + Copy success (check 'Copied' label before 2s timer resets it)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
      fireEvent.click(screen.getByRole('button', { name: /Salin URI/i }));
      await Promise.resolve();
      fireEvent.click(screen.getByRole('button', { name: /Salin URI/i }));
      await Promise.resolve();
    });
    expect(screen.getByText('Copied')).toBeInTheDocument();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    vi.useRealTimers();
    fireEvent.click(screen.getByRole('button', { name: /Hubungkan ke VPS/i }));
    expect(onOpenAddNode).toHaveBeenCalledTimes(1);

    // Step 4: Trader Profile & Telegram
    fireEvent.click(screen.getByRole('button', { name: /4\. Profil & Tools/i }));
    fireEvent.click(screen.getByRole('button', { name: /Conservative/i }));
    fireEvent.change(screen.getByLabelText('Risk Per Trade Percent'), { target: { value: '1.5' } });
    fireEvent.change(screen.getByLabelText('Trading Style'), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('Trading Soul Notes'), { target: { value: 'London session' } });

    for (let i = 0; i < 3; i++) {
      await act(async () => {
        fireEvent.click(screen.getByRole('button', { name: /Simpan Profil Risiko/i }));
        await Promise.resolve();
        await Promise.resolve();
      });
    }
    expect(screen.getByRole('status')).toHaveTextContent(/Trader profile saved/i);

    fireEvent.click(screen.getByRole('button', { name: /Tes & Simpan Telegram/i }));
    expect(screen.getByRole('alert')).toHaveTextContent(/Bot token and admin chat ID/i);

    fireEvent.change(screen.getByLabelText('Telegram Bot Token'), { target: { value: '123:tok' } });
    fireEvent.change(screen.getByLabelText('Telegram Admin Chat ID'), { target: { value: '999' } });
    for (let i = 0; i < 4; i++) {
      await act(async () => {
        fireEvent.click(screen.getByRole('button', { name: /Tes & Simpan Telegram/i }));
        await Promise.resolve();
        await Promise.resolve();
      });
    }
    expect(screen.getByText(/Telegram OK \(0 ms\)/i)).toBeInTheDocument();
    // Successful probe clears botToken; refill for default checked message path
    fireEvent.change(screen.getByLabelText('Telegram Bot Token'), { target: { value: '123:tok2' } });
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /Tes & Simpan Telegram/i }));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByText(/Telegram checked \(55 ms\)/i)).toBeInTheDocument();

    unmount();

    // Verify SpotlightTour 4 stops, Escape, and Skip
    const onCompleteTour = vi.fn();
    const { rerender } = render(<SpotlightTour isOpen={false} onComplete={onCompleteTour} />);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

    rerender(<SpotlightTour isOpen={true} onComplete={onCompleteTour} />);
    expect(screen.getByText(/SPOTLIGHT TOUR · 1\/4/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Lanjut/i }));
    fireEvent.click(screen.getByRole('button', { name: /Lanjut/i }));
    fireEvent.click(screen.getByRole('button', { name: /Lanjut/i }));
    expect(screen.getByText(/SPOTLIGHT TOUR · 4\/4/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Selesai/i }));
    expect(onCompleteTour).toHaveBeenCalledTimes(1);

    fireEvent.keyDown(window, { key: 'a' });
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(onCompleteTour).toHaveBeenCalledTimes(2);
  });

  it('covers Step 2 empty MT5 list and Step 3 tunnel rejection + fallback branches', async () => {
    vi.spyOn(api, 'onboardingStatus').mockResolvedValue(
      makeStatus({ mt5_terminals: [], paired_devices_count: 1, trader_profile_ready: true, telegram_ready: true }),
    );
    vi.spyOn(api, 'onboardingMt5Terminals').mockRejectedValue(new Error('not win32'));
    vi.spyOn(api, 'tunnelStatus').mockRejectedValue(new Error('offline'));
    vi.spyOn(api, 'probeMt5').mockResolvedValue({ ok: false, message: 'Invalid credentials' });
    vi.spyOn(api, 'installEa').mockResolvedValue({ installed: true, target_path: 'p', sha256: 's', ea_heartbeat_alive: false, ea_magic_match: false, message: 'Copied' });
    vi.spyOn(api, 'createPairChallenge').mockResolvedValue({
      challenge_id: 'c2',
      otp_code: 'XY12-ZW34',
      qr_uri: 'monika://pair?c=XY12-ZW34',
      expires_at: 'not-a-date',
      endpoints: [],
      cert_pin_sha256: '',
    });

    render(<OnboardingHub onExitToDashboard={vi.fn()} onOpenAddNode={vi.fn()} />);
    await waitFor(() => expect(api.onboardingStatus).toHaveBeenCalled());

    fireEvent.click(screen.getByRole('button', { name: /2\. MetaTrader 5/i }));
    fireEvent.change(screen.getByLabelText('MT5 Login'), { target: { value: '10' } });
    fireEvent.change(screen.getByLabelText('MT5 Password'), { target: { value: 'pw' } });
    fireEvent.change(screen.getByLabelText('MT5 Server'), { target: { value: 'srv' } });
    fireEvent.click(screen.getByRole('button', { name: /Tes & Pasang EA Watchdog/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Invalid credentials');

    fireEvent.change(screen.getByLabelText('Terminal Data Directory'), { target: { value: 'C:\\MT5' } });
    fireEvent.click(screen.getByRole('button', { name: 'Pasang EA Watchdog' }));
    expect(await screen.findByRole('status')).toHaveTextContent('Copied');

    fireEvent.click(screen.getByRole('button', { name: /3\. HP & VPS/i }));
    fireEvent.click(screen.getByRole('button', { name: /Buat QR Pairing/i }));
    expect(await screen.findByText(/Expires in 0s/i)).toBeInTheDocument();

    // Navigate to Step 4 to hit profileReady=true and telegramReady=true pills
    fireEvent.click(screen.getByRole('button', { name: /4\. Profil & Tools/i }));
    expect(screen.getByText('PROFILE SAVED')).toBeInTheDocument();
    expect(screen.getByText('TELEGRAM READY')).toBeInTheDocument();

    // Direct StepMt5Terminal null-status initial auto-select, undefined terminals fallback, and unmount cleanup
    let resolveDelayed!: (v: unknown) => void;
    const termSpy = vi.spyOn(api, 'onboardingMt5Terminals');
    termSpy.mockReset();
    termSpy
      .mockResolvedValueOnce({} as never)
      .mockResolvedValueOnce({
        terminals: [
          {
            data_dir: 'C:\\AutoDir',
            install_dir: '',
            terminal_exe: '',
            experts_dir: 'C:\\AutoDir\\MQL5\\Experts',
            ea_installed: false,
            ea_sha256_match: false,
          },
        ],
      })
      .mockImplementationOnce(() => new Promise((r) => { resolveDelayed = r; }) as never);

    const sUndef = render(<StepMt5Terminal status={null} onRefreshStatus={vi.fn()} onSkipToSimulation={vi.fn()} />);
    await waitFor(() => expect(termSpy).toHaveBeenCalledTimes(1));
    sUndef.unmount();

    const sAuto = render(<StepMt5Terminal status={null} onRefreshStatus={vi.fn()} onSkipToSimulation={vi.fn()} />);
    await waitFor(() => expect((screen.getByLabelText('Terminal Data Directory') as HTMLInputElement).value).toBe('C:\\AutoDir'));
    sAuto.unmount();

    const sUnmount = render(<StepMt5Terminal status={null} onRefreshStatus={vi.fn()} onSkipToSimulation={vi.fn()} />);
    await waitFor(() => expect(termSpy).toHaveBeenCalledTimes(3));
    sUnmount.unmount();
    resolveDelayed({ terminals: [] });
    await Promise.resolve();
  });
});
