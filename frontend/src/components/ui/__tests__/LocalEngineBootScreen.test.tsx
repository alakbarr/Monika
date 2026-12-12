import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { LocalEngineBootScreen } from '../LocalEngineBootScreen';
import type { SupervisorStatusSnapshot } from '../../../lib/nativeBridge';

describe('LocalEngineBootScreen', () => {
  it('renders startup progress, locale switch, running port badge, and failure recovery actions', () => {
    const onRetry = vi.fn();
    const onOpenLogs = vi.fn();
    const onOpenAddNode = vi.fn();

    const { rerender } = render(
      <LocalEngineBootScreen
        supervisorStatus={null}
        onRetry={onRetry}
        onOpenLogs={onOpenLogs}
        onOpenAddNode={onOpenAddNode}
      />,
    );

    expect(screen.getByText(/TRIAL · LOCAL/i)).toBeInTheDocument();
    expect(screen.getAllByText('STARTING').length).toBe(2);
    expect(screen.getByText('WAITING')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'EN' }));
    expect(screen.getByText(/Starting Monika Local Engine/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /ID/i }));
    expect(screen.getByText(/Menyiapkan Engine Lokal Monika/i)).toBeInTheDocument();

    const runningSnap: SupervisorStatusSnapshot = {
      installationTier: 'full',
      deploymentMode: 'local',
      postgres: { status: 'disabled_trial' },
      engine: { status: 'running', port: 8421 },
    };
    rerender(
      <LocalEngineBootScreen
        supervisorStatus={runningSnap}
        onRetry={onRetry}
        onOpenLogs={onOpenLogs}
        onOpenAddNode={onOpenAddNode}
      />,
    );
    expect(screen.getByText('FULL · LOCAL')).toBeInTheDocument();
    expect(screen.getByText('DISABLED_TRIAL')).toBeInTheDocument();
    expect(screen.getByText('RUNNING :8421')).toBeInTheDocument();
    expect(screen.getByText('CONNECTING')).toBeInTheDocument();

    const failedNoMsgSnap: SupervisorStatusSnapshot = {
      installationTier: 'full',
      deploymentMode: 'local',
      postgres: { status: 'failed' },
      engine: { status: 'failed_circuit_open' },
    };
    rerender(
      <LocalEngineBootScreen
        supervisorStatus={failedNoMsgSnap}
        retrying={true}
        onRetry={onRetry}
        onOpenLogs={onOpenLogs}
        onOpenAddNode={onOpenAddNode}
      />,
    );
    expect(screen.getByRole('alert')).toHaveTextContent(/Engine local startup failed/i);
    const retryDisabledBtn = screen.getByRole('button', { name: '...' });
    expect(retryDisabledBtn).toBeDisabled();

    const failedExplicitSnap: SupervisorStatusSnapshot = {
      installationTier: 'full',
      deploymentMode: 'local',
      postgres: { status: 'failed', lastError: 'pg_ctl timeout' },
      engine: { status: 'stopped', lastError: 'import missing' },
      lastError: 'PostgreSQL crashed',
    };
    rerender(
      <LocalEngineBootScreen
        supervisorStatus={failedExplicitSnap}
        retrying={false}
        onRetry={onRetry}
        onOpenLogs={onOpenLogs}
        onOpenAddNode={onOpenAddNode}
      />,
    );
    expect(screen.getByRole('alert')).toHaveTextContent('PostgreSQL crashed');

    fireEvent.click(screen.getByRole('button', { name: /Coba Lagi/i }));
    fireEvent.click(screen.getByRole('button', { name: /Buka Folder Log/i }));
    fireEvent.click(screen.getByRole('button', { name: /Hubungkan ke VPS/i }));
    expect(onRetry).toHaveBeenCalledTimes(1);
    expect(onOpenLogs).toHaveBeenCalledTimes(1);
    expect(onOpenAddNode).toHaveBeenCalledTimes(1);
  });
});
