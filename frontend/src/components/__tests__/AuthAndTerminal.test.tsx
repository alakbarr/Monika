import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { AuthModal } from '../ui/AuthModal';
import { TerminalPanel } from '../panels/TerminalPanel';
import { api, clearStoredToken } from '../../lib/api';

const { mockTermWriteln, mockWebSocketUrls, mockWsInstances } = vi.hoisted(() => ({
  mockTermWriteln: vi.fn(),
  mockWebSocketUrls: [] as string[],
  mockWsInstances: [] as Array<{ onclose: ((ev: { code: number; reason: string }) => void) | null; close: ReturnType<typeof vi.fn>; readyState: number }>,
}));

vi.mock('@xterm/xterm', () => ({
  Terminal: class MockTerminal {
    cols = 80;
    rows = 24;
    options: Record<string, unknown> = {};
    loadAddon = vi.fn();
    open = vi.fn();
    writeln = mockTermWriteln;
    write = vi.fn();
    clear = vi.fn();
    onData = vi.fn();
    refresh = vi.fn();
    dispose = vi.fn();
  },
}));

vi.mock('@xterm/addon-fit', () => ({
  FitAddon: class MockFitAddon {
    fit = vi.fn();
  },
}));

describe('AuthModal sessionStorage default and TerminalPanel ticket-only WebSocket regressions', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    clearStoredToken();
    sessionStorage.clear();
    localStorage.clear();
    mockTermWriteln.mockClear();
    mockWebSocketUrls.length = 0;
    mockWsInstances.length = 0;
  });

  it('AuthModal defaults to sessionStorage and never writes API key to localStorage', () => {
    const onSuccess = vi.fn();
    const onClose = vi.fn();

    render(<AuthModal isOpen={true} onSuccess={onSuccess} onClose={onClose} />);

    const checkbox = screen.getByRole('checkbox') as HTMLInputElement;
    expect(checkbox.checked).toBe(true);

    const input = screen.getByLabelText(/API Key \/ Access Token/i);
    fireEvent.change(input, { target: { value: 'super-secret-dashboard-key' } });
    fireEvent.click(screen.getByRole('button', { name: /Authenticate & Connect/i }));

    expect(sessionStorage.getItem('dashboard_api_key')).toBe('super-secret-dashboard-key');
    expect(localStorage.getItem('dashboard_api_key')).toBeNull();
    expect(onSuccess).toHaveBeenCalledTimes(1);
  });

  it('TerminalPanel uses ephemeral ?ticket= (never ?token=) in WS URL and prints disabled banner when Web PTY is off', async () => {
    class MockWebSocket {
      static CONNECTING = 0;
      static OPEN = 1;
      readyState = 1;
      onopen: (() => void) | null = null;
      onmessage: ((ev: { data: string }) => void) | null = null;
      onerror: (() => void) | null = null;
      onclose: ((ev: { code: number; reason: string }) => void) | null = null;
      send = vi.fn();
      close = vi.fn();
      constructor(url: string) {
        mockWebSocketUrls.push(url);
        mockWsInstances.push(this);
      }
    }
    vi.stubGlobal('WebSocket', MockWebSocket as unknown as typeof WebSocket);
    vi.spyOn(api, 'createWsTicket').mockResolvedValueOnce({ ticket: 'ephem-ticket-99', role: 'admin' } as never);

    render(<TerminalPanel />);

    await waitFor(() => {
      expect(mockWebSocketUrls.length).toBe(1);
    });
    expect(mockWebSocketUrls[0]).toContain('?ticket=ephem-ticket-99');
    expect(mockWebSocketUrls[0]).not.toContain('token=');

    mockWsInstances[0].onclose?.({ code: 1008, reason: 'Web PTY disabled' });
    expect(mockTermWriteln).toHaveBeenCalledWith(expect.stringContaining('[WEB PTY DISABLED]'));
  });
});
