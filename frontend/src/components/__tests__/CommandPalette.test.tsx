import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { CommandPalette } from '../ui/CommandPalette';
import { useDashboardStore } from '../../store/dashboardStore';
import { api } from '../../lib/api';

describe('CommandPalette', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    Element.prototype.scrollIntoView = vi.fn();
    useDashboardStore.setState({
      theme: 'light',
      activeTab: 'overview',
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('filters commands, navigates with ArrowUp/ArrowDown/Enter/Escape, and executes actions cleanly', async () => {
    const onClose = vi.fn();
    const { rerender } = render(<CommandPalette isOpen={false} onClose={onClose} />);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

    rerender(<CommandPalette isOpen={true} onClose={onClose} />);
    const searchInput = screen.getByRole('combobox', { name: /Search commands/i });

    // Arrow navigation and hover selection
    fireEvent.keyDown(searchInput, { key: 'ArrowDown' });
    fireEvent.keyDown(searchInput, { key: 'ArrowUp' });
    fireEvent.keyDown(searchInput, { key: 'ArrowUp' }); // wraps to last

    const options = screen.getAllByRole('option');
    fireEvent.mouseEnter(options[1]);

    // Filter with non-matching query shows empty message, Enter does nothing
    fireEvent.change(searchInput, { target: { value: 'zzzz-no-match' } });
    expect(screen.getByText(/No matching commands/i)).toBeInTheDocument();
    fireEvent.keyDown(searchInput, { key: 'ArrowDown' });
    fireEvent.keyDown(searchInput, { key: 'ArrowUp' });
    fireEvent.keyDown(searchInput, { key: 'Enter' });

    // Switch theme light -> dark -> light via Enter
    fireEvent.change(searchInput, { target: { value: 'Switch Theme' } });
    fireEvent.keyDown(searchInput, { key: 'Enter' });
    expect(useDashboardStore.getState().theme).toBe('dark');
    expect(onClose).toHaveBeenCalledTimes(1);

    rerender(<CommandPalette isOpen={true} onClose={onClose} />);
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'Switch Theme' } });
    fireEvent.keyDown(screen.getByRole('combobox'), { key: 'Enter' });
    expect(useDashboardStore.getState().theme).toBe('light');

    // Navigation item & Terminal navigation
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'System Terminal' } });
    fireEvent.click(screen.getByRole('option', { name: /System Terminal/i }));
    expect(useDashboardStore.getState().activeTab).toBe('terminal');

    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'Go to' } });
    fireEvent.click(screen.getAllByRole('option')[0]);

    // Escape & backdrop close
    fireEvent.keyDown(screen.getByRole('combobox'), { key: 'Escape' });
    fireEvent.click(screen.getByText('MONIKA COMMAND PALETTE'));
    fireEvent.click(screen.getByRole('dialog', { name: 'Command Palette' }));
    expect(onClose).toHaveBeenCalledTimes(6);
  });

  it('executes triggerCycle, resumeTrading, and emergencyKill with error and success handling', async () => {
    const onClose = vi.fn();
    const cycleSpy = vi.spyOn(api, 'triggerCycle');
    const sessionSpy = vi.spyOn(api, 'ensureLocalSession').mockResolvedValue(true);
    const resumeSpy = vi.spyOn(api, 'resumeTrading');
    const killSpy = vi.spyOn(api, 'emergencyKill');

    render(<CommandPalette isOpen={true} onClose={onClose} />);
    const input = screen.getByRole('combobox');

    // Trigger Cycle: Error & non-Error failures, then success
    cycleSpy.mockRejectedValueOnce(new Error('Cycle locked'));
    fireEvent.change(input, { target: { value: 'Trigger Immediate' } });
    fireEvent.click(screen.getByRole('option', { name: /Trigger Immediate/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Trigger Cycle failed: Cycle locked');

    cycleSpy.mockRejectedValueOnce('raw err');
    fireEvent.click(screen.getByRole('option', { name: /Trigger Immediate/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Trigger Cycle failed: Error');

    cycleSpy.mockResolvedValueOnce({ status: 'ok' } as never);
    fireEvent.click(screen.getByRole('option', { name: /Trigger Immediate/i }));
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));

    // Resume Trading: Error & non-Error failures, then success
    resumeSpy.mockRejectedValueOnce(new Error('Pause active'));
    fireEvent.change(input, { target: { value: 'Resume Trading' } });
    fireEvent.click(screen.getByRole('option', { name: /Resume Trading/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Resume Trading failed: Pause active');

    resumeSpy.mockRejectedValueOnce('raw err');
    fireEvent.click(screen.getByRole('option', { name: /Resume Trading/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Resume Trading failed: Error');

    resumeSpy.mockResolvedValueOnce({ status: 'ok' } as never);
    fireEvent.click(screen.getByRole('option', { name: /Resume Trading/i }));
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(2));

    // Emergency Kill: open ConfirmModal, cancel, Error failure, non-Error failure, then success
    fireEvent.change(input, { target: { value: 'Emergency Kill' } });
    fireEvent.click(screen.getByRole('option', { name: /Emergency Kill Switch/i }));
    expect(screen.getByText('Emergency Kill Switch')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByText('Emergency Kill Switch')).not.toBeInTheDocument();

    killSpy.mockRejectedValueOnce(new Error('Gateway 503'));
    fireEvent.click(screen.getByRole('option', { name: /Emergency Kill Switch/i }));
    fireEvent.click(screen.getByRole('button', { name: 'EXECUTE KILL' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('EMERGENCY KILL FAILED: Gateway 503');

    killSpy.mockRejectedValueOnce('raw err');
    fireEvent.click(screen.getByRole('option', { name: /Emergency Kill Switch/i }));
    fireEvent.click(screen.getByRole('button', { name: 'EXECUTE KILL' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'EMERGENCY KILL FAILED: Request rejected or unreachable.',
    );

    killSpy.mockResolvedValueOnce({ status: 'ok' } as never);
    fireEvent.click(screen.getByRole('option', { name: /Emergency Kill Switch/i }));
    fireEvent.click(screen.getByRole('button', { name: 'EXECUTE KILL' }));
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(3));
    expect(sessionSpy).toHaveBeenCalled();
  });
});
