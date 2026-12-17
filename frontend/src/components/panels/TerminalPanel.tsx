import React, { useEffect, useRef, useState } from 'react';
import { Terminal } from '@xterm/xterm';
import { FitAddon } from '@xterm/addon-fit';
import '@xterm/xterm/css/xterm.css';
import { RotateCw, Trash2, Terminal as TerminalIcon } from 'lucide-react';
import { api } from '../../lib/api';
import { openNativeAwareWebSocket } from '../../lib/nativeBridge';
import { NODE_CHANGED_EVENT, nodeRegistry } from '../../lib/nodeRegistry';
import { useDashboardStore } from '../../store/dashboardStore';
import { DARK_TERMINAL_THEME, LIGHT_TERMINAL_THEME_ADJUSTED } from '../../theme/tokens';

const TERMINAL_SCROLLBACK_LINES = 500;

type PtySessionState = 'connecting' | 'connected' | 'disconnected' | 'blocked' | 'disabled';

const PTY_STATUS_META: Record<PtySessionState, { label: string; badgeClass: string }> = {
  connecting: { label: 'CONNECTING', badgeClass: 'ws-pill ws-pill--warn' },
  connected: { label: 'CONNECTED', badgeClass: 'ws-pill ws-pill--gain' },
  disconnected: { label: 'DISCONNECTED', badgeClass: 'ws-pill ws-pill--loss' },
  blocked: { label: 'BLOCKED', badgeClass: 'ws-pill ws-pill--loss' },
  disabled: { label: 'DISABLED', badgeClass: 'ws-pill ws-pill--warn' },
};

interface TerminalPanelProps {
  className?: string;
  style?: React.CSSProperties;
}

export const TerminalPanel: React.FC<TerminalPanelProps> = ({ className, style }) => {
  const containerRef = useRef<HTMLDivElement>(null);
  const termRef = useRef<Terminal | null>(null);
  const fitAddonRef = useRef<FitAddon | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const { theme } = useDashboardStore();
  const isLight = theme === 'light';
  const [sessionState, setSessionState] = useState<PtySessionState>('connecting');
  const [reconnectNonce, setReconnectNonce] = useState(0);

  useEffect(() => {
    const container = containerRef.current!;
    const initialIsLight = useDashboardStore.getState().theme === 'light';
    const term = new Terminal({
      cursorBlink: true,
      scrollback: TERMINAL_SCROLLBACK_LINES,
      fontFamily: 'var(--font-precision), Consolas, "Fira Code", monospace',
      fontSize: 13,
      lineHeight: 1.2,
      theme: initialIsLight ? LIGHT_TERMINAL_THEME_ADJUSTED : DARK_TERMINAL_THEME,
    });

    const fitAddon = new FitAddon();
    term.loadAddon(fitAddon);
    term.open(container);
    try {
      fitAddon.fit();
    } catch {
      // Container might not be visible immediately
    }

    termRef.current = term;
    fitAddonRef.current = fitAddon;

    term.onData((data) => {
      if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
        wsRef.current.send(data);
      }
    });

    const handleResize = () => {
      try {
        fitAddon.fit();
        if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
          wsRef.current.send(JSON.stringify({ type: 'resize', cols: term.cols, rows: term.rows }));
        }
      } catch {}
    };

    window.addEventListener('resize', handleResize);
    const resizeObserver = new ResizeObserver(() => {
      handleResize();
    });
    resizeObserver.observe(container);

    const handleNodeChanged = () => {
      setReconnectNonce((n) => n + 1);
    };
    window.addEventListener(NODE_CHANGED_EVENT, handleNodeChanged);
    return () => {
      window.removeEventListener(NODE_CHANGED_EVENT, handleNodeChanged);
      resizeObserver.disconnect();
      window.removeEventListener('resize', handleResize);
      fitAddonRef.current = null;
      termRef.current = null;
      term.dispose();
    };
  }, []);

  useEffect(() => {
    const term = termRef.current!;
    const fitAddon = fitAddonRef.current!;
    let isCancelled = false;

    setSessionState('connecting');
    const setSafeState = (next: PtySessionState) => {
      if (!isCancelled) setSessionState(next);
    };
    term.writeln('\x1b[1;33mMonika Institutional PTY Terminal Bridge\x1b[0m');
    term.writeln('Authenticating and connecting to terminal socket...\r\n');

    const initWs = async () => {
      if (nodeRegistry.isZeroNodeIdle()) {
        setSafeState('disconnected');
        return;
      }
      let authParam = '';
      try {
        const ticketRes = await api.createWsTicket();
        if (ticketRes?.web_pty_enabled === false) {
          setSafeState('disabled');
          term.writeln(
            '\x1b[1;33m[WEB PTY DISABLED] Interactive Web PTY is disabled by default for security (MONIKA_ENABLE_WEB_PTY=false).\x1b[0m'
          );
          term.writeln(
            '\x1b[33mUse System -> Live Logs or CLI for diagnostics, or set MONIKA_ENABLE_WEB_PTY=true in .env to opt in.\x1b[0m\r\n'
          );
          return;
        }
        if (ticketRes?.ticket) {
          authParam = `?ticket=${encodeURIComponent(ticketRes.ticket)}`;
        } else {
          setSafeState('blocked');
          term.writeln('\x1b[33m[AUTH] Ephemeral WebSocket ticket unavailable.\x1b[0m\r\n');
          return;
        }
      } catch {
        setSafeState('blocked');
        term.writeln('\x1b[31m[AUTH] Could not acquire ephemeral WebSocket ticket for terminal.\x1b[0m\r\n');
        return;
      }

      if (isCancelled) return;

      const wsUrl = nodeRegistry.getActiveWsUrl('/ws/terminal', authParam);

      const ws = openNativeAwareWebSocket(wsUrl, nodeRegistry.getActiveNode()?.certPinSha256);
      wsRef.current = ws;

      ws.onopen = () => {
        if (isCancelled) {
          ws.close();
          return;
        }
        setSafeState('connected');
        term.writeln('\x1b[1;32m[CONNECTED] OS Terminal Subprocess Ready.\x1b[0m\r\n');
        try {
          fitAddon.fit();
          ws.send(JSON.stringify({ type: 'resize', cols: term.cols, rows: term.rows }));
        } catch {}
      };

      ws.onmessage = (event) => {
        if (isCancelled) return;
        term.write(event.data);
      };

      ws.onerror = () => {
        if (isCancelled) return;
        setSafeState('disconnected');
        term.writeln('\r\n\x1b[1;31m[ERROR] Terminal connection interrupted.\x1b[0m');
      };

      ws.onclose = (event) => {
        if (isCancelled) return;
        if (event.code === 1008 && (event.reason || '').toLowerCase().includes('disabled')) {
          setSafeState('blocked');
          term.writeln(
            '\r\n\x1b[1;33m[WEB PTY DISABLED] Interactive Web PTY is disabled by default for security (MONIKA_ENABLE_WEB_PTY=false).\x1b[0m'
          );
          term.writeln('\x1b[33mUse System -> Live Logs or CLI for read-only diagnostics.\x1b[0m');
        } else if (event.code === 1008) {
          setSafeState('blocked');
          term.writeln('\r\n\x1b[1;31m[ACCESS DENIED] Owner authentication required to access terminal shell.\x1b[0m');
        } else {
          setSafeState('disconnected');
          term.writeln('\r\n\x1b[1;33m[DISCONNECTED] Terminal session closed.\x1b[0m');
        }
      };
    };

    initWs();

    return () => {
      isCancelled = true;
      if (wsRef.current && (wsRef.current.readyState === WebSocket.OPEN || wsRef.current.readyState === WebSocket.CONNECTING)) {
        wsRef.current.close();
      }
      wsRef.current = null;
    };
  }, [reconnectNonce]);

  useEffect(() => {
    if (termRef.current) {
      termRef.current.options.theme = isLight ? LIGHT_TERMINAL_THEME_ADJUSTED : DARK_TERMINAL_THEME;
      try {
        termRef.current.refresh(0, termRef.current.rows - 1);
      } catch {}
    }
  }, [isLight]);

  const statusMeta = PTY_STATUS_META[sessionState];

  return (
    <section
      className={`ws-surface ws-sys-pty-surface ${className ?? ''}`.trim()}
      style={style}
    >
      <div className="ws-section-head">
        <div className="ws-toolbar-group">
          <span className="ws-section-title" style={{ fontFamily: 'var(--font-mono)' }}>
            <TerminalIcon size={15} color="var(--color-ink-muted)" />
            <span>SYSTEM TERMINAL PTY</span>
          </span>
          <span className="ws-pill ws-pill--loss" style={{ fontFamily: 'var(--font-mono)' }}>
            [ HOST PTY SHELL — COMMANDS EXECUTE ON LOCAL MACHINE ]
          </span>
        </div>

        <div className="ws-toolbar-group">
          <span className={statusMeta.badgeClass} style={{ fontFamily: 'var(--font-mono)' }}>
            {statusMeta.label}
          </span>
          <button
            type="button"
            className="ws-btn-subtle"
            onClick={() => termRef.current!.clear()}
            title="Clear terminal screen buffer"
          >
            <Trash2 size={12} />
            <span>CLEAR</span>
          </button>
          <button
            type="button"
            className="ws-btn-subtle"
            onClick={() => setReconnectNonce((n) => n + 1)}
            disabled={sessionState === 'connecting'}
            title="Re-authenticate and reconnect terminal session"
          >
            <RotateCw size={12} />
            <span>RECONNECT</span>
          </button>
        </div>
      </div>

      <div
        ref={containerRef}
        style={{
          flex: 1,
          minHeight: 0,
          padding: '10px 14px',
          overflow: 'hidden',
          background: isLight ? 'var(--color-canvas)' : 'var(--color-console-bg)',
        }}
      />
    </section>
  );
};
