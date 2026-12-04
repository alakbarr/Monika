import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { RiskPanel } from '../panels/RiskPanel';
import { SystemPanel } from '../panels/SystemPanel';
import { useDashboardStore } from '../../store/dashboardStore';
import { api } from '../../lib/api';

describe('RiskPanel & SystemPanel full coverage', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('RiskPanel renders full telemetry, scorecard, correlation matrix, interval refresh, and kill/resume workflows', async () => {
    vi.useFakeTimers();
    const fetchAllMock = vi.fn().mockResolvedValue(undefined);
    const scorecardSpy = vi.spyOn(api, 'riskScorecard').mockResolvedValue({
      symbol: 'US500',
      passed_count: 20,
      total_checks: 22,
      pass_rate_pct: 91,
      checks: {
        max_drawdown: { passed: true, reason: 'Within 3%' },
        news_blackout: { passed: false, reason: 'CPI imminent' },
      },
    } as never);
    vi.spyOn(api, 'riskCorrelationMatrix').mockResolvedValue({
      status: 'normal',
      portfolio_heat: 1.45,
      symbols: ['US500', 'XAUUSD'],
      matrix: {
        US500: { US500: 1, XAUUSD: 0.42 },
        XAUUSD: { US500: 0.42, XAUUSD: 1 },
      },
      correlated_pairs: [{ pair: 'US500/XAUUSD', correlation: 0.42 }],
    } as never);
    vi.spyOn(api, 'ensureLocalSession').mockResolvedValue(true);
    const killSpy = vi.spyOn(api, 'emergencyKill');
    const resumeSpy = vi.spyOn(api, 'resumeTrading');

    useDashboardStore.setState({
      overview: {
        agent_status: 'paused',
        trading_paused: true,
        daily_pnl_pct: -1.5,
        vix: 19,
      } as never,
      riskState: {
        trading_paused: true,
        max_risk_pct: 1.0,
        margin_usage_pct: 22,
        consecutive_losses: 1,
        max_consecutive_losses: 3,
        max_daily_drawdown_pct: 3,
        max_positions: 5,
        avg_spread_pips: 1.1,
        avg_rr_ratio: 2.3,
      } as never,
      positions: [{ id: 1, status: 'open' }, { id: 2, status: 'closed' }] as never,
      fetchAll: fetchAllMock as unknown as () => Promise<void>,
    });

    const { unmount } = render(<RiskPanel />);

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(scorecardSpy).toHaveBeenCalledWith(undefined);
    expect(screen.getByText('max_drawdown')).toBeInTheDocument();
    expect(screen.getByText('US500/XAUUSD')).toBeInTheDocument();

    // Switch scorecard symbol -> re-fetches for XAUUSD
    fireEvent.click(screen.getByRole('button', { name: 'XAUUSD' }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(scorecardSpy).toHaveBeenCalledWith('XAUUSD');

    // 30s polling refresh inside RiskPanel
    await act(async () => {
      vi.advanceTimersByTime(30_000);
      await Promise.resolve();
    });
    expect(scorecardSpy).toHaveBeenCalledTimes(3);

    // Resume trading modal cancel, Error, non-Error, success
    fireEvent.click(screen.getByRole('button', { name: /RESUME TRADING/i }));
    fireEvent.click(screen.getByRole('button', { name: /ABORT \/ STAY HALTED/i }));

    resumeSpy.mockRejectedValueOnce(new Error('Resume denied'));
    fireEvent.click(screen.getByRole('button', { name: /RESUME TRADING/i }));
    fireEvent.click(screen.getByRole('button', { name: /YES, RESUME EXECUTION/i }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByRole('alert')).toHaveTextContent('Failed to resume system: Resume denied');

    resumeSpy.mockRejectedValueOnce('raw resume err');
    fireEvent.click(screen.getByRole('button', { name: /RESUME TRADING/i }));
    fireEvent.click(screen.getByRole('button', { name: /YES, RESUME EXECUTION/i }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByRole('alert')).toHaveTextContent('Failed to resume system: raw resume err');

    resumeSpy.mockResolvedValueOnce({ status: 'ok' } as never);
    fireEvent.click(screen.getByRole('button', { name: /RESUME TRADING/i }));
    fireEvent.click(screen.getByRole('button', { name: /YES, RESUME EXECUTION/i }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByRole('status')).toHaveTextContent('System successfully restored. Trade execution resumed.');

    // Emergency kill modal cancel, Error, non-Error, success
    fireEvent.click(screen.getByRole('button', { name: /EMERGENCY HALT/i }));
    fireEvent.click(screen.getByRole('button', { name: /ABORT \/ CANCEL/i }));

    killSpy.mockRejectedValueOnce(new Error('Kill failed'));
    fireEvent.click(screen.getByRole('button', { name: /EMERGENCY HALT/i }));
    fireEvent.click(screen.getByRole('button', { name: /YES, ENGAGE KILL SWITCH/i }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByRole('alert')).toHaveTextContent('EMERGENCY KILL FAILED: Kill failed');

    killSpy.mockRejectedValueOnce('raw kill err');
    fireEvent.click(screen.getByRole('button', { name: /EMERGENCY HALT/i }));
    fireEvent.click(screen.getByRole('button', { name: /YES, ENGAGE KILL SWITCH/i }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByRole('alert')).toHaveTextContent('EMERGENCY KILL FAILED: raw kill err');

    killSpy.mockResolvedValueOnce({ status: 'ok' } as never);
    fireEvent.click(screen.getByRole('button', { name: /EMERGENCY HALT/i }));
    fireEvent.click(screen.getByRole('button', { name: /YES, ENGAGE KILL SWITCH/i }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByRole('status')).toHaveTextContent(/Emergency kill switch activated/i);

    // Nominal state (!isPaused && !isTelemetryOffline) and overview fallback to riskState.trading_paused
    act(() => {
      useDashboardStore.setState({
        overview: { agent_status: 'running', trading_paused: false, daily_pnl_pct: 0.5, vix: 15 } as never,
        riskState: { trading_paused: false, max_risk_pct: 1.0 } as never,
      });
    });
    expect(screen.getByText(/GUARDIAN ARMED · NOMINAL/i)).toBeInTheDocument();

    act(() => {
      useDashboardStore.setState({
        overview: { agent_status: 'paused' } as never,
        riskState: { trading_paused: true, max_risk_pct: 1.0 } as never,
      });
    });
    expect(screen.getByText(/CIRCUIT TRIPPED · HALTED/i)).toBeInTheDocument();

    // Rejected scorecard/correlation on unmount does not setState after unmount
    scorecardSpy.mockRejectedValueOnce(new Error('late err'));
    vi.spyOn(api, 'riskCorrelationMatrix').mockRejectedValueOnce(new Error('late err'));
    fireEvent.click(screen.getByRole('button', { name: 'US500' }));
    unmount();
    await act(async () => {
      await Promise.resolve();
    });
  });

  it('SystemPanel covers db_engine variants, offline/dead-letter badges, data freshness, uptime, llmQuota, and YTD cost', async () => {
    vi.spyOn(api, 'ssvpHealth').mockRejectedValueOnce(new Error('ssvp down'));

    useDashboardStore.setState({
      health: {
        status: 'degraded',
        db_engine: 'sqlite',
        db_connected: false,
        mt5_connected: false,
        llm_api_available: false,
        active_llm_providers: [],
        dead_letter_count: 3,
        uptime_seconds: 7200,
        api_cost_ytd_usd: 12.34,
        data_freshness: {
          news_hours_old: 10, // > limit 6 (old)
          calendar_hours_old: 6, // > 0.6*8 (warn)
          vix_days_old: 1, // nominal
          cot_days_old: null, // null
        },
      } as never,
      llmQuota: {
        slots: {
          'gemini:flash': { provider: 'gemini', tier: 'flash', used: 950, max_rpd: 1000, pct_used: 95 },
          'gemini:flash_lite': { provider: 'gemini', tier: 'flash_lite', used: 75, max_rpd: 100, pct_used: 75 },
        },
      } as never,
      antigravityProfiles: {
        bridge_running: true,
        bridge_healthy: true,
        bridge_version: '3.0.0',
        default_profile: 'default',
        profiles: [
          {
            profile_id: 'default',
            auth_method: 'oauth-personal',
            storage_mode: 'isolated_file',
            enabled: true,
            healthy: true,
            authenticated: true,
            auth_halted: false,
            tier: 'pro',
            active_sessions: 1,
            max_concurrent: 2,
            cooldown_remaining: 0,
            message: 'OK',
          },
          {
            profile_id: 'enterprise',
            auth_method: 'oauth-business',
            storage_mode: 'isolated_file',
            enabled: true,
            healthy: false,
            authenticated: false,
            auth_halted: true,
            tier: null,
            active_sessions: 0,
            max_concurrent: 2,
            cooldown_remaining: 42,
            message: 'Halted',
          },
          {
            profile_id: 'backup',
            auth_method: 'gemini-api-key',
            storage_mode: 'isolated_file',
            enabled: false,
            healthy: false,
            authenticated: false,
            auth_halted: false,
            tier: null,
            active_sessions: 0,
            max_concurrent: 2,
            cooldown_remaining: 0,
            message: 'Disabled',
          },
        ],
      } as never,
      analysisQuality: null,
    });

    const { rerender } = render(<SystemPanel />);
    await waitFor(() => expect(api.ssvpHealth).toHaveBeenCalled());

    expect(screen.getByText('SQLite Database')).toBeInTheDocument();
    expect(screen.getByText('3 DEAD')).toBeInTheDocument();
    expect(screen.getByText('2.0h')).toBeInTheDocument();
    expect(screen.getByText('$12.34')).toBeInTheDocument();
    expect(screen.getByText('10h')).toBeInTheDocument();
    expect(screen.getByText('6h')).toBeInTheDocument();
    expect(screen.getByText('1d')).toBeInTheDocument();
    expect(screen.getByText('GEMINI · FLASH')).toBeInTheDocument();
    expect(screen.getByText('GEMINI · FLASH LITE')).toBeInTheDocument();

    // Postgres + dead_letter_count=undefined + <70% quota with missing numbers
    useDashboardStore.setState({
      health: {
        database_engine: 'postgresql',
        db_connected: true,
        mt5_connected: true,
        llm_api_available: true,
        active_llm_providers: ['anthropic', 'openrouter'],
        dead_letter_count: undefined,
      } as never,
      llmQuota: {
        slots: {
          custom_slot: {},
        },
      } as never,
      antigravityProfiles: {
        bridge_running: true,
        bridge_healthy: false,
        bridge_version: null,
        default_profile: 'default',
        profiles: [
          {
            profile_id: 'default',
            auth_method: 'oauth-personal',
            storage_mode: 'isolated_file',
            enabled: true,
            healthy: false,
            authenticated: false,
            auth_halted: false,
            tier: null,
            active_sessions: 0,
            max_concurrent: 2,
            cooldown_remaining: 0,
            message: 'Idle',
          },
        ],
      } as never,
    });
    rerender(<SystemPanel />);
    expect(screen.getByText('PostgreSQL Database')).toBeInTheDocument();
    expect(screen.getByText('UNVERIFIED')).toBeInTheDocument();

    // Custom db_type + null health
    useDashboardStore.setState({
      health: { db_type: 'DuckDB', dead_letter_count: 0 } as never,
      llmQuota: {} as never,
      antigravityProfiles: {
        bridge_running: false,
        bridge_healthy: false,
        bridge_version: null,
        default_profile: 'default',
        profiles: [
          {
            profile_id: 'default',
            auth_method: 'oauth-personal',
            storage_mode: 'isolated_file',
            enabled: true,
            healthy: false,
            authenticated: false,
            auth_halted: false,
            tier: null,
            active_sessions: 0,
            max_concurrent: 2,
            cooldown_remaining: 0,
            message: 'Bridge idle',
          },
        ],
      } as never,
    });
    rerender(<SystemPanel />);
    expect(screen.getByText('DuckDB Database')).toBeInTheDocument();
    expect(screen.getByText('0 DEAD')).toBeInTheDocument();

    useDashboardStore.setState({ health: null });
    rerender(<SystemPanel />);
    expect(screen.getByText('SQLite / PostgreSQL Database')).toBeInTheDocument();

    useDashboardStore.setState({ health: { db_engine: 123 } as never });
    rerender(<SystemPanel />);
    expect(screen.getByText('SQLite / PostgreSQL Database')).toBeInTheDocument();

    // Healthy bridge with null version fallback ('3.0.0') and undefined cooldown_remaining fallback (0)
    useDashboardStore.setState({
      antigravityProfiles: {
        bridge_running: true,
        bridge_healthy: true,
        bridge_version: null,
        default_profile: 'default',
        profiles: [
          {
            profile_id: 'fallback-prof',
            auth_method: 'oauth-personal',
            storage_mode: 'isolated_file',
            enabled: true,
            healthy: true,
            authenticated: true,
            auth_halted: false,
            tier: null,
            active_sessions: 0,
            max_concurrent: 1,
            cooldown_remaining: undefined,
            message: 'OK',
          },
        ],
      } as never,
    });
    rerender(<SystemPanel />);
    expect(screen.getByText('ONLINE v3.0.0')).toBeInTheDocument();
    expect(screen.queryByText(/cooldown/)).not.toBeInTheDocument();

    // Nullish profiles list skips ACP Profiles card
    useDashboardStore.setState({
      antigravityProfiles: {
        bridge_running: false,
        bridge_healthy: false,
        bridge_version: null,
        default_profile: 'default',
        profiles: undefined,
      } as never,
    });
    rerender(<SystemPanel />);
    expect(screen.queryByText('ANTIGRAVITY ACP PROFILES (ISOLATED)')).not.toBeInTheDocument();
  });
});
