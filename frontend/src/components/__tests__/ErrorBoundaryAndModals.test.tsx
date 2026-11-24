import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { ErrorBoundary } from '../ui/ErrorBoundary';
import { ConfirmModal } from '../ui/ConfirmModal';
import { AuthModal } from '../ui/AuthModal';
import { clearStoredToken } from '../../lib/api';

function Boom({ message, nonError }: { message?: string; nonError?: boolean }) {
  if (nonError) {
    throw 'string failure';
  }
  throw new Error(message ?? 'Boom!');
}

describe('ErrorBoundary, ConfirmModal, and AuthModal', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    clearStoredToken();
    sessionStorage.clear();
    localStorage.clear();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('ErrorBoundary catches crashes, allows reload, and resets when resetKey changes', () => {
    const consoleSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    let shouldThrow = true;
    const MaybeBoom = () => {
      if (shouldThrow) return <Boom message="Widget crashed" />;
      return <div>Recovered Content</div>;
    };

    const { rerender } = render(
      <ErrorBoundary resetKey="tab-1" fallbackTitle="CUSTOM FAULT">
        <MaybeBoom />
      </ErrorBoundary>,
    );

    expect(screen.getByRole('alert')).toHaveTextContent('CUSTOM FAULT');
    expect(screen.getByText('Widget crashed')).toBeInTheDocument();

    // Reload button resets error state
    shouldThrow = false;
    fireEvent.click(screen.getByRole('button', { name: /Reload Panel/i }));
    expect(screen.getByText('Recovered Content')).toBeInTheDocument();

    // Changing resetKey while not in error updates prevResetKey cleanly
    rerender(
      <ErrorBoundary resetKey="tab-2">
        <MaybeBoom />
      </ErrorBoundary>,
    );
    expect(screen.getByText('Recovered Content')).toBeInTheDocument();

    // Changing resetKey while in error auto-recovers
    shouldThrow = true;
    rerender(
      <ErrorBoundary resetKey="tab-2">
        <MaybeBoom />
      </ErrorBoundary>,
    );
    expect(screen.getByRole('alert')).toHaveTextContent(/PANEL RENDER FAULT/i);

    shouldThrow = false;
    rerender(
      <ErrorBoundary resetKey="tab-3">
        <MaybeBoom />
      </ErrorBoundary>,
    );
    expect(screen.getByText('Recovered Content')).toBeInTheDocument();

    // Empty error.message fallback uses String(error)
    const EmptyMsgBoom = () => <Boom message="" />;
    rerender(
      <ErrorBoundary resetKey="tab-4">
        <EmptyMsgBoom />
      </ErrorBoundary>,
    );
    expect(screen.getByRole('alert')).toHaveTextContent('Error');

    consoleSpy.mockRestore();
  });

  it('ConfirmModal handles open/closed, danger styling, Escape, Tab/Shift+Tab focus wrap, and backdrop click', () => {
    const onConfirm = vi.fn();
    const onCancel = vi.fn();

    const { rerender } = render(
      <ConfirmModal
        isOpen={false}
        title="Confirm"
        actionSummary="Do action"
        onConfirm={onConfirm}
        onCancel={onCancel}
      />,
    );
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

    rerender(
      <ConfirmModal
        isOpen={true}
        title="Danger Action"
        actionSummary="Halt system"
        details={<span>Extra details</span>}
        confirmLabel="Confirm Halt"
        cancelLabel="Stay"
        danger={true}
        onConfirm={onConfirm}
        onCancel={onCancel}
      />,
    );

    expect(screen.getByText('Extra details')).toBeInTheDocument();

    const buttons = screen.getAllByRole('button');
    const first = buttons[0];
    const last = buttons[buttons.length - 1];

    // Shift+Tab from first wraps to last
    first.focus();
    fireEvent.keyDown(window, { key: 'Tab', shiftKey: true });
    expect(document.activeElement).toBe(last);

    // Tab from last wraps to first
    last.focus();
    fireEvent.keyDown(window, { key: 'Tab', shiftKey: false });
    expect(document.activeElement).toBe(first);

    // Tab/Shift+Tab when activeElement is neither first nor last does not hijack
    buttons[1].focus();
    fireEvent.keyDown(window, { key: 'Tab', shiftKey: false });
    fireEvent.keyDown(window, { key: 'Tab', shiftKey: true });

    // Empty focusable guard
    const qsaSpy = vi
      .spyOn(HTMLDivElement.prototype, 'querySelectorAll')
      .mockReturnValueOnce([] as unknown as NodeListOf<Element>);
    fireEvent.keyDown(window, { key: 'Tab', shiftKey: false });
    qsaSpy.mockRestore();

    // Non-Escape/Tab key ignored
    fireEvent.keyDown(window, { key: 'Enter' });

    // Clicking inside dialog does not cancel; clicking backdrop cancels
    fireEvent.click(screen.getByText('Halt system'));
    expect(onCancel).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('dialog'));
    expect(onCancel).toHaveBeenCalledTimes(1);

    fireEvent.keyDown(window, { key: 'Escape' });
    expect(onCancel).toHaveBeenCalledTimes(2);

    fireEvent.click(screen.getByRole('button', { name: 'Confirm Halt' }));
    expect(onConfirm).toHaveBeenCalledTimes(1);
  });

  it('AuthModal validates empty keys, toggles show/hide & memory storage, traps focus, and closes via Escape/Close', () => {
    const onSuccess = vi.fn();
    const onClose = vi.fn();

    const { rerender } = render(<AuthModal isOpen={false} onSuccess={onSuccess} onClose={onClose} />);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

    rerender(<AuthModal isOpen={true} onSuccess={onSuccess} onClose={onClose} />);

    // Submitting blank shows error, typing clears error
    fireEvent.click(screen.getByRole('button', { name: /Authenticate & Connect/i }));
    expect(screen.getByText('API key cannot be empty.')).toBeInTheDocument();

    const input = screen.getByLabelText(/API Key \/ Access Token/i) as HTMLInputElement;
    fireEvent.change(input, { target: { value: 'mem-secret-token' } });
    expect(screen.queryByText('API key cannot be empty.')).not.toBeInTheDocument();

    // Toggle SHOW / HIDE password
    expect(input.type).toBe('password');
    fireEvent.click(screen.getByRole('button', { name: 'SHOW' }));
    expect(input.type).toBe('text');
    fireEvent.click(screen.getByRole('button', { name: 'HIDE' }));
    expect(input.type).toBe('password');

    // Focus trap Tab / Shift+Tab
    const buttons = screen.getAllByRole('button');
    const first = buttons[0]; // ESC button
    const last = buttons[buttons.length - 1]; // Submit button
    first.focus();
    fireEvent.keyDown(window, { key: 'Tab', shiftKey: true });
    expect(document.activeElement).toBe(last);
    last.focus();
    fireEvent.keyDown(window, { key: 'Tab', shiftKey: false });
    expect(document.activeElement).toBe(first);
    input.focus();
    fireEvent.keyDown(window, { key: 'Tab', shiftKey: false });
    fireEvent.keyDown(window, { key: 'Tab', shiftKey: true });
    fireEvent.keyDown(window, { key: 'a' });

    const qsaSpyAuth = vi
      .spyOn(HTMLDivElement.prototype, 'querySelectorAll')
      .mockReturnValueOnce([] as unknown as NodeListOf<Element>);
    fireEvent.keyDown(window, { key: 'Tab', shiftKey: false });
    qsaSpyAuth.mockRestore();

    // Uncheck sessionStorage persistence -> stores in memory only
    const checkbox = screen.getByRole('checkbox') as HTMLInputElement;
    fireEvent.click(checkbox);
    expect(checkbox.checked).toBe(false);

    fireEvent.submit(input.closest('form')!);
    expect(sessionStorage.getItem('dashboard_api_key')).toBeNull();
    expect(onSuccess).toHaveBeenCalledTimes(1);
    expect(onClose).toHaveBeenCalledTimes(1);

    // Escape key triggers onClose, and backdrop click triggers onClose
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(2);
    fireEvent.click(screen.getByText(/MONIKA SECURITY/i));
    expect(onClose).toHaveBeenCalledTimes(2);
    fireEvent.click(screen.getByRole('dialog'));
    expect(onClose).toHaveBeenCalledTimes(3);

    // Also render without optional onClose
    rerender(<AuthModal isOpen={true} onSuccess={onSuccess} />);
    fireEvent.keyDown(window, { key: 'Escape' });
    fireEvent.change(screen.getByLabelText(/API Key \/ Access Token/i), {
      target: { value: 'tok-no-onclose' },
    });
    fireEvent.click(screen.getByRole('button', { name: /Authenticate & Connect/i }));
    expect(onSuccess).toHaveBeenCalledTimes(2);
  });
});
