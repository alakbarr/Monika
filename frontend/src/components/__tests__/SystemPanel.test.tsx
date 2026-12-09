import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { SystemPanel } from '../panels/SystemPanel';
import { useDashboardStore } from '../../store/dashboardStore';
import { api } from '../../lib/api';

describe('SystemPanel fail-closed SSVP telemetry and read-only redacted logs regressions', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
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
});
