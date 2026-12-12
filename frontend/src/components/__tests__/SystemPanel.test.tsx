import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { SystemPanel } from '../panels/SystemPanel';
import { useDashboardStore } from '../../store/dashboardStore';
import { api } from '../../lib/api';
import { createWebAdapter, resetNativeBridge, setNativeBridge } from '../../lib/nativeBridge';

describe('SystemPanel fail-closed SSVP telemetry and read-only redacted logs regressions', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    resetNativeBridge();
    useDashboardStore.setState({
      health: {
        status: 'ok',
        db_connected: true,
        mt5_connected: true,
        llm_api_available: true,
        active_llm_providers: ['openrouter', 'anthropic'],
        dead_letter_count: 0,
      } as unknown as ReturnType<typeof useDashboardStore.getState>['health'],
      llmQuota: null,
      antigravityProfiles: null,
      analysisQuality: null,
      isAuthenticated: true,
    });
  });

  it('shows UNVERIFIED when is_cds_predictive is undefined and loads redacted Live System Logs', async () => {
    vi.spyOn(api, 'ssvpHealth').mockResolvedValueOnce({
      status: 'degraded',
      timestamp: '2026-11-22T12:00:00Z',
      calibration: { result: {} },
      inflation: {},
    } as never);

    const logsSpy = vi.spyOn(api, 'systemLogs').mockResolvedValueOnce({
      file: 'monika.log',
      lines: [{ level: 'INFO', line: '2026-11-22 INFO Redacted API key=***REDACTED***' }],
    } as never);

    render(<SystemPanel />);

    await waitFor(() => {
      expect(screen.getAllByText('UNVERIFIED').length).toBeGreaterThanOrEqual(1);
    });
    expect(screen.queryByText('VALID / PREDICTIVE')).not.toBeInTheDocument();

    expect(screen.getByText(/LIVE SYSTEM LOGS \(READ-ONLY REDACTED\)/i)).toBeInTheDocument();
    const showLogsBtn = screen.getByRole('button', { name: /SHOW LOGS/i });
    fireEvent.click(showLogsBtn);

    await waitFor(() => {
      expect(logsSpy).toHaveBeenCalled();
      expect(screen.getByText(/\*\*\*REDACTED\*\*\*/)).toBeInTheDocument();
    });

    // Unauthenticated owner session skips /system/logs requests cleanly
    act(() => {
      useDashboardStore.setState({ isAuthenticated: false });
    });
    expect(screen.getByText(/Logs viewer paused until owner session is authenticated/i)).toBeInTheDocument();
    expect(logsSpy).toHaveBeenCalledTimes(1);
  });

  it('renders DESKTOP RUNTIME & SUPERVISOR controls on tauri-windows and handles actions cleanly', async () => {
    vi.spyOn(api, 'ssvpHealth').mockResolvedValue({
      status: 'ok',
      timestamp: '2026-12-12T00:00:00Z',
      calibration: { result: { is_cds_predictive: true } },
      inflation: {},
    } as never);

    const getSupervisorStatus = vi.fn().mockResolvedValue({
      installationTier: 'full',
      deploymentMode: 'local',
      postgres: { status: 'running', port: 5433 },
      engine: { status: 'running', port: 8420 },
    });
    const restartLocalSupervisors = vi
      .fn()
      .mockResolvedValueOnce({
        installationTier: 'full',
        deploymentMode: 'local',
        postgres: { status: 'running', port: 5433 },
        engine: { status: 'starting' },
      })
      .mockResolvedValueOnce({
        installationTier: 'full',
        deploymentMode: 'local',
        postgres: { status: 'disabled_trial' },
        engine: { status: 'stopped' },
      })
      .mockRejectedValueOnce(new Error('pg busy'))
      .mockRejectedValueOnce('raw err');
    const openLogsDirectory = vi.fn().mockResolvedValue('D:\\logs');
    const prepareForUpdate = vi.fn().mockResolvedValue(undefined);
    const checkForUpdate = vi
      .fn()
      .mockResolvedValueOnce({ available: false })
      .mockResolvedValueOnce({ available: true, version: '2.5.0' })
      .mockResolvedValueOnce({ available: true })
      .mockRejectedValueOnce(new Error('offline'));

    setNativeBridge({
      ...createWebAdapter(),
      getPlatform: () => 'tauri-windows',
      getSupervisorStatus,
      restartLocalSupervisors,
      openLogsDirectory,
      checkForUpdate,
      prepareForUpdate,
    });

    render(<SystemPanel />);
    expect(await screen.findByText('PostgreSQL: RUNNING (:5433)')).toBeInTheDocument();
    expect(screen.getByText('Engine: RUNNING (:8420)')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Restart Engine/i }));
    expect(await screen.findByText('Local engine restarted cleanly.')).toBeInTheDocument();
    expect(screen.getByText('Engine: STARTING')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Restart Engine/i }));
    expect(await screen.findByText('PostgreSQL: DISABLED_TRIAL')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Restart Engine/i }));
    expect(await screen.findByText('pg busy')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Restart Engine/i }));
    expect(await screen.findByText('Restart failed.')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Open Logs/i }));
    expect(openLogsDirectory).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: /Check Update/i }));
    expect(await screen.findByText('Monika is up to date.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Check Update/i }));
    expect(await screen.findByText(/Update 2.5.0 available/i)).toBeInTheDocument();
    expect(prepareForUpdate).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: /Check Update/i }));
    expect(await screen.findByText(/Update\s+available/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Check Update/i }));
    expect(await screen.findByText('Update check unavailable offline.')).toBeInTheDocument();
    resetNativeBridge();
  });
});
