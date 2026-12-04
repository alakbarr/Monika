import React, { useEffect, useState } from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import { api } from '../../../lib/api';
import { useDashboardStore } from '../../../store/dashboardStore';
import { Terminal } from 'lucide-react';

export const LiveLogsViewerCard: React.FC = () => {
  const userRole = useDashboardStore((s) => s.userRole);
  const isViewerOnly = userRole === 'viewer';
  const [logsOpen, setLogsOpen] = useState(false);
  const [logLevel, setLogLevel] = useState('INFO');
  const [logLines, setLogLines] = useState<{ level: string; line: string }[]>([]);
  const [logFile, setLogFile] = useState<string>('monika.log');
  const [logStreamActive, setLogStreamActive] = useState(false);
  const [logError, setLogError] = useState<string | null>(null);

  useEffect(() => {
    if (!logsOpen || isViewerOnly) return;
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
        setLogError(err instanceof Error ? err.message : 'Unable to load system logs (Operator+ role required).');
      });
    return () => {
      active = false;
    };
  }, [logsOpen, logLevel, isViewerOnly]);

  useEffect(() => {
    if (!logsOpen || !logStreamActive || isViewerOnly) return;
    let ws: WebSocket | null = null;
    let cancelled = false;
    api
      .createWsTicket()
      .then((t) => {
        if (cancelled) return;
        const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
        const host = window.location.host || '127.0.0.1:8000';
        ws = new WebSocket(`${proto}//${host}/ws/logs?ticket=${encodeURIComponent(t.ticket)}&level=${encodeURIComponent(logLevel)}`);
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
  }, [logsOpen, logStreamActive, logLevel, isViewerOnly]);

  return (
    <Card
      header={
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', width: '100%' }}>
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: '8px',
              fontSize: 'var(--text-caption)',
              fontWeight: 'var(--weight-bold)',
              color: 'var(--color-ink-muted)',
              textTransform: 'uppercase',
              letterSpacing: '0.1em',
              fontFamily: 'var(--font-precision)',
            }}
          >
            <Terminal size={15} />
            <span>LIVE SYSTEM LOGS (READ-ONLY REDACTED)</span>
            {logsOpen && (
              <Badge variant="neutral" size="sm">
                {logFile}
              </Badge>
            )}
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            {logsOpen && (
              <>
                <select
                  aria-label="Minimum log level"
                  value={logLevel}
                  onChange={(e) => setLogLevel(e.target.value)}
                  style={{
                    fontSize: 'var(--text-xs)',
                    fontFamily: 'var(--font-mono)',
                    padding: '3px 6px',
                    background: 'var(--color-surface)',
                    border: '1px solid var(--color-border)',
                    color: 'var(--color-ink)',
                  }}
                >
                  <option value="DEBUG">DEBUG</option>
                  <option value="INFO">INFO</option>
                  <option value="WARNING">WARNING</option>
                  <option value="ERROR">ERROR</option>
                </select>
                <button
                  type="button"
                  onClick={() => setLogStreamActive((v) => !v)}
                  style={{
                    fontSize: 'var(--text-xs)',
                    fontFamily: 'var(--font-mono)',
                    padding: '3px 8px',
                    cursor: 'pointer',
                    background: logStreamActive ? 'var(--color-profit)' : 'var(--color-surface)',
                    color: logStreamActive ? 'var(--color-on-inverted)' : 'var(--color-ink)',
                    border: '1px solid var(--color-border)',
                  }}
                >
                  {logStreamActive ? 'LIVE ON' : 'TAIL LIVE'}
                </button>
              </>
            )}
            <button
              type="button"
              disabled={isViewerOnly}
              onClick={() => setLogsOpen((v) => !v)}
              style={{
                fontSize: 'var(--text-xs)',
                fontFamily: 'var(--font-mono)',
                padding: '3px 8px',
                cursor: isViewerOnly ? 'not-allowed' : 'pointer',
                background: 'var(--color-surface)',
                color: isViewerOnly ? 'var(--color-ink-muted)' : 'var(--color-ink)',
                border: '1px solid var(--color-border)',
              }}
            >
              {logsOpen ? 'HIDE LOGS' : 'SHOW LOGS'}
            </button>
          </div>
        </div>
      }
    >
      {isViewerOnly ? (
        <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
          Logs viewer paused in Viewer / Safe Mode (Operator+ role required; /system/logs requests skipped).
        </div>
      ) : !logsOpen ? (
        <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
          Collapsed. Expand to view secret-redacted runtime logs from <code>logs/</code> without exposing a host PTY shell.
        </div>
      ) : logError ? (
        <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-loss)', fontFamily: 'var(--font-mono)' }}>{logError}</div>
      ) : (
        <pre
          style={{
            margin: 0,
            maxHeight: '280px',
            overflowY: 'auto',
            padding: '12px',
            background: 'var(--color-surface)',
            border: '1px solid var(--color-rule)',
            fontSize: '11px',
            lineHeight: 1.45,
            fontFamily: 'var(--font-mono)',
            color: 'var(--color-ink)',
            whiteSpace: 'pre-wrap',
            wordBreak: 'break-word',
          }}
        >
          {logLines.length > 0 ? logLines.map((l) => l.line).join('\n') : 'No matching log lines in current file.'}
        </pre>
      )}
    </Card>
  );
};
