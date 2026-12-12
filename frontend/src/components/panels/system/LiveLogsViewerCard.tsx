import React, { useEffect, useState } from 'react';
import { Badge } from '../../ui/Badge';
import { api } from '../../../lib/api';
import { openNativeAwareWebSocket } from '../../../lib/nativeBridge';
import { NODE_CHANGED_EVENT, nodeRegistry } from '../../../lib/nodeRegistry';
import { useDashboardStore } from '../../../store/dashboardStore';
import { Terminal } from 'lucide-react';

export const LiveLogsViewerCard: React.FC = () => {
  const isAuthenticated = useDashboardStore((s) => s.isAuthenticated);
  const [logsOpen, setLogsOpen] = useState(false);
  const [logLevel, setLogLevel] = useState('INFO');
  const [logLines, setLogLines] = useState<{ level: string; line: string }[]>([]);
  const [logFile, setLogFile] = useState<string>('monika.log');
  const [logStreamActive, setLogStreamActive] = useState(false);
  const [logError, setLogError] = useState<string | null>(null);
  const [nodeEpoch, setNodeEpoch] = useState(0);

  useEffect(() => {
    const handleNodeChanged = () => {
      setLogLines([]);
      setLogError(null);
      setNodeEpoch((n) => n + 1);
    };
    window.addEventListener(NODE_CHANGED_EVENT, handleNodeChanged);
    return () => window.removeEventListener(NODE_CHANGED_EVENT, handleNodeChanged);
  }, []);

  useEffect(() => {
    if (!logsOpen || !isAuthenticated || nodeRegistry.isZeroNodeIdle()) return;
    let active = true;
    api
      .systemLogs(undefined, logLevel, 150)
      .then((res) => {
        if (!active) return;
        setLogFile(res.file || 'monika.log');
        setLogLines((res.lines || []).map((l) => ({ level: l.level ?? 'INFO', line: l.line ?? '' })));
        setLogError(null);
      })
      .catch((err) => {
        if (!active) return;
        setLogError(err instanceof Error ? err.message : 'Unable to load system logs (owner authentication required).');
      });
    return () => {
      active = false;
    };
  }, [logsOpen, logLevel, isAuthenticated, nodeEpoch]);

  useEffect(() => {
    if (!logsOpen || !logStreamActive || !isAuthenticated || nodeRegistry.isZeroNodeIdle()) return;
    let ws: WebSocket | null = null;
    let cancelled = false;
    api
      .createWsTicket()
      .then((t) => {
        if (cancelled) return;
        const wsUrl = nodeRegistry.getActiveWsUrl(
          '/ws/logs',
          `ticket=${encodeURIComponent(t.ticket)}&level=${encodeURIComponent(logLevel)}`,
        );
        ws = openNativeAwareWebSocket(wsUrl, nodeRegistry.getActiveNode()?.certPinSha256);
        ws.onmessage = (ev) => {
          try {
            const payload = JSON.parse(ev.data);
            if (payload.type === 'snapshot' && Array.isArray(payload.lines)) {
              setLogLines(payload.lines);
            } else if (payload.type === 'log_line' && payload.line) {
              setLogLines((prev) => [...prev.slice(-299), { level: logLevel, line: String(payload.line) }]);
            }
          } catch {
            // ignore malformed log event
          }
        };
        ws.onerror = () => setLogStreamActive(false);
      })
      .catch(() => setLogStreamActive(false));
    return () => {
      cancelled = true;
      if (ws && ws.readyState < WebSocket.CLOSING) ws.close();
    };
  }, [logsOpen, logStreamActive, logLevel, isAuthenticated, nodeEpoch]);

  return (
    <section className="ws-surface">
      <div className="ws-section-head">
        <div className="ws-toolbar-group">
          <span className="ws-section-title">
            <Terminal size={15} color="var(--color-ink-muted)" />
            <span>LIVE SYSTEM LOGS (READ-ONLY REDACTED)</span>
          </span>
          {logsOpen && (
            <Badge variant="neutral" size="sm" dot={false}>
              {logFile}
            </Badge>
          )}
        </div>
        <div className="ws-toolbar-group">
          {logsOpen && (
            <>
              <select
                aria-label="Minimum log level"
                className="ws-select"
                value={logLevel}
                onChange={(e) => setLogLevel(e.target.value)}
              >
                <option value="DEBUG">DEBUG</option>
                <option value="INFO">INFO</option>
                <option value="WARNING">WARNING</option>
                <option value="ERROR">ERROR</option>
              </select>
              <button
                type="button"
                className={`ws-btn-subtle ${logStreamActive ? 'ws-btn-subtle--active' : ''}`}
                onClick={() => setLogStreamActive((v) => !v)}
              >
                {logStreamActive ? 'LIVE ON' : 'TAIL LIVE'}
              </button>
            </>
          )}
          <button
            type="button"
            disabled={!isAuthenticated}
            className="ws-btn-subtle"
            onClick={() => setLogsOpen((v) => !v)}
          >
            {logsOpen ? 'HIDE LOGS' : 'SHOW LOGS'}
          </button>
        </div>
      </div>

      <div className="ws-section-body">
        {!isAuthenticated ? (
          <div style={{ fontSize: '12px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
            Logs viewer paused until owner session is authenticated (/system/logs requests skipped).
          </div>
        ) : !logsOpen ? (
          <div style={{ fontSize: '12px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
            Collapsed. Expand to view secret-redacted runtime logs from <code>logs/</code> without exposing a host PTY shell.
          </div>
        ) : logError ? (
          <div style={{ fontSize: '12px', color: 'var(--color-loss)', fontFamily: 'var(--font-mono)' }}>{logError}</div>
        ) : (
          <pre
            style={{
              margin: 0,
              maxHeight: '300px',
              overflowY: 'auto',
              padding: '12px',
              background: 'var(--color-well-sunken)',
              border: '1px solid var(--color-rule-soft)',
              borderRadius: '8px',
              fontSize: '11px',
              lineHeight: 1.5,
              fontFamily: 'var(--font-mono)',
              color: 'var(--color-ink)',
              whiteSpace: 'pre-wrap',
              wordBreak: 'break-word',
            }}
          >
            {logLines.length > 0 ? logLines.map((l) => l.line).join('\n') : 'No matching log lines in current file.'}
          </pre>
        )}
      </div>
    </section>
  );
};
