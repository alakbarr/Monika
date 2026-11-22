import React, { useEffect, useState } from 'react';
import { Card } from '../ui/Card';
import { StatusIndicator } from '../ui/StatusIndicator';
import { Badge } from '../ui/Badge';
import { useDashboardStore } from '../../store/dashboardStore';
import { fmt } from '../../lib/formatters';
import { api } from '../../lib/api';
import type { SSVPHealthResponse } from '../../types/openapi';
import { Database, Terminal, Cpu, Activity, AlertTriangle, ShieldCheck } from 'lucide-react';

export const SystemPanel: React.FC = () => {
  const { health, geminiQuota, analysisQuality } = useDashboardStore();
  const [ssvpHealth, setSsvpHealth] = useState<SSVPHealthResponse | null>(null);
  const [logsOpen, setLogsOpen] = useState(false);
  const [logLevel, setLogLevel] = useState('INFO');
  const [logLines, setLogLines] = useState<{ level: string; line: string }[]>([]);
  const [logFile, setLogFile] = useState<string>('monika.log');
  const [logStreamActive, setLogStreamActive] = useState(false);
  const [logError, setLogError] = useState<string | null>(null);

  const rawDbEngine = (health as unknown as Record<string, unknown>)?.db_engine ??
    (health as unknown as Record<string, unknown>)?.database_engine ??
    (health as unknown as Record<string, unknown>)?.db_type ?? '';
  const dbEngineStr = typeof rawDbEngine === 'string' ? rawDbEngine.toLowerCase() : '';
  const dbLabel = dbEngineStr.includes('sqlite')
    ? 'SQLite Database'
    : dbEngineStr.includes('postgres')
    ? 'PostgreSQL Database'
    : (dbEngineStr.length > 0 ? `${rawDbEngine} Database` : 'SQLite / PostgreSQL Database');

  useEffect(() => {
    api.ssvpHealth().then(setSsvpHealth).catch(() => {});
  }, []);

  useEffect(() => {
    if (!logsOpen) return;
    let active = true;
    api.systemLogs(undefined, logLevel, 150)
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
    return () => { active = false; };
  }, [logsOpen, logLevel]);

  useEffect(() => {
    if (!logsOpen || !logStreamActive) return;
    let ws: WebSocket | null = null;
    let cancelled = false;
    api.createWsTicket()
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
  }, [logsOpen, logStreamActive, logLevel]);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>

      {/* System Health */}
      <Card header={
        <div style={{
          fontSize: 'var(--text-caption)',
          fontWeight: 'var(--weight-bold)',
          color: 'var(--color-ink-muted)',
          textTransform: 'uppercase',
          letterSpacing: '0.1em',
          fontFamily: 'var(--font-precision)'
        }}>
          SYSTEM HEALTH & DIAGNOSTICS
        </div>
      }>
        <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
          <div style={{
            display: 'flex',
            flexDirection: 'column',
            gap: '12px',
            background: 'var(--color-surface)',
            padding: '16px',
            borderRadius: '2px',
            border: '1px solid var(--color-rule)'
          }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '12px' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
                <Database size={16} color="var(--color-ink-muted)" />
                <StatusIndicator status={health?.db_connected ? 'connected' : 'disconnected'} label={dbLabel} size="md" />
              </div>
              <Badge variant={health?.db_connected ? 'profit' : 'loss'} size="sm">
                {health?.db_connected ? 'ONLINE' : 'OFFLINE'}
              </Badge>
            </div>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '12px' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
                <Terminal size={16} color="var(--color-ink-muted)" />
                <StatusIndicator status={health?.mt5_connected ? 'connected' : 'disconnected'} label="MetaTrader 5 Terminal" size="md" />
              </div>
              <Badge variant={health?.mt5_connected ? 'profit' : 'loss'} size="sm">
                {health?.mt5_connected ? 'ONLINE' : 'OFFLINE'}
              </Badge>
            </div>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '12px' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
                <Cpu size={16} color="var(--color-ink-muted)" />
                <StatusIndicator status={health?.gemini_api_available ? 'connected' : 'disconnected'} label="Gemini API" size="md" />
              </div>
              <Badge variant={health?.gemini_api_available ? 'profit' : 'loss'} size="sm">
                {health?.gemini_api_available ? 'ONLINE' : 'OFFLINE'}
              </Badge>
            </div>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '12px' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
                <AlertTriangle size={16} color="var(--color-ink-muted)" />
                <span style={{ fontSize: 'var(--text-body-sm)', fontFamily: 'var(--font-precision)', color: 'var(--color-ink)' }}>
                  Delivery Ledger Dead Letters
                </span>
              </div>
              <Badge
                variant={
                  health?.dead_letter_count == null
                    ? 'warn'
                    : health.dead_letter_count > 0
                    ? 'loss'
                    : 'profit'
                }
                size="sm"
              >
                {health?.dead_letter_count != null ? `${health.dead_letter_count} DEAD` : 'UNVERIFIED'}
              </Badge>
            </div>
          </div>

          {health?.data_freshness && (
            <div style={{ marginTop: '8px' }}>
              <div style={{
                fontSize: 'var(--text-xs)',
                color: 'var(--color-ink-muted)',
                textTransform: 'uppercase',
                letterSpacing: '0.05em',
                marginBottom: '12px',
                fontWeight: 'var(--weight-bold)',
                display: 'flex',
                alignItems: 'center',
                gap: '8px',
                fontFamily: 'var(--font-precision)'
              }}>
                <Activity size={14} />
                <span>DATA FRESHNESS</span>
                <div style={{ flex: 1, height: '1px', background: 'var(--color-rule)' }} />
              </div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
                {[
                  { label: 'News', value: health.data_freshness.news_hours_old, unit: 'h', limit: 6 },
                  { label: 'Calendar', value: health.data_freshness.calendar_hours_old, unit: 'h', limit: 8 },
                  { label: 'VIX', value: health.data_freshness.vix_days_old, unit: 'd', limit: 5 },
                  { label: 'COT', value: health.data_freshness.cot_days_old, unit: 'd', limit: 7 },
                ].map(({ label, value, unit, limit }) => {
                  const isOld = value != null && value > limit;
                  const isWarn = value != null && value > limit * 0.6 && !isOld;
                  const pct = value != null ? Math.min(100, (value / limit) * 100) : 0;

                  return (
                    <div key={label} style={{
                      display: 'grid',
                      gridTemplateColumns: '80px 1fr 40px',
                      alignItems: 'center',
                      gap: '12px',
                    }}>
                      <span style={{ fontSize: 'var(--text-body-sm)', color: 'var(--color-ink-muted)', fontWeight: 'var(--weight-medium)', fontFamily: 'var(--font-precision)' }}>
                        {label}
                      </span>
                      <div style={{ height: '4px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', borderRadius: '2px', overflow: 'hidden' }}>
                        <div style={{
                          height: '100%',
                          width: `${pct}%`,
                          background: isOld ? 'var(--color-loss)' : isWarn ? 'var(--color-brass)' : 'var(--color-profit)',
                          borderRadius: '1px',
                        }} />
                      </div>
                      <span style={{
                        fontFamily: 'var(--font-precision)',
                        fontVariantNumeric: 'tabular-nums',
                        fontSize: 'var(--text-xs)',
                        fontWeight: 'var(--weight-bold)',
                        textAlign: 'right',
                        color: value === null
                          ? 'var(--color-ink-muted)'
                          : isOld
                          ? 'var(--color-loss)'
                          : isWarn
                          ? 'var(--color-brass)'
                          : 'var(--color-ink)',
                      }}>
                        {value !== null ? `${value}${unit}` : '—'}
                      </span>
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          {health?.uptime_seconds && (
            <div style={{
              fontSize: 'var(--text-xs)',
              color: 'var(--color-ink-muted)',
              marginTop: '12px',
              paddingTop: '12px',
              borderTop: '1px dashed var(--color-rule)',
              display: 'flex',
              justifyContent: 'space-between',
              fontFamily: 'var(--font-precision)'
            }}>
              <span style={{ textTransform: 'uppercase', letterSpacing: '0.05em' }}>SYSTEM UPTIME</span>
              <span style={{ color: 'var(--color-ink)', fontVariantNumeric: 'tabular-nums', fontWeight: 'var(--weight-bold)' }}>
                {fmt.hours(health.uptime_seconds / 3600)}
              </span>
            </div>
          )}
        </div>
      </Card>

      {/* Gemini Quota */}
      {geminiQuota && (
        <Card header={
          <div style={{
            fontSize: 'var(--text-caption)',
            fontWeight: 'var(--weight-bold)',
            color: 'var(--color-ink-muted)',
            textTransform: 'uppercase',
            letterSpacing: '0.1em',
            fontFamily: 'var(--font-precision)'
          }}>
            GEMINI API QUOTA (DAILY METRICS)
          </div>
        }>
          <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
            {[
              { label: 'Flash', data: geminiQuota.flash },
              { label: 'Flash Lite', data: geminiQuota.flash_lite },
            ].map(({ label, data }) => {
              const pctUsed = data.pct_used ?? 0;
              return (
              <div key={label}>
                <div style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  marginBottom: '8px',
                  alignItems: 'baseline'
                }}>
                  <span style={{ fontSize: 'var(--text-body-sm)', color: 'var(--color-ink)', fontWeight: 'var(--weight-bold)', fontFamily: 'var(--font-precision)' }}>
                    {label}
                  </span>
                  <span style={{
                    fontFamily: 'var(--font-precision)',
                    fontVariantNumeric: 'tabular-nums',
                    fontSize: 'var(--text-xs)',
                    fontWeight: 'var(--weight-bold)',
                    color: pctUsed >= 90
                      ? 'var(--color-loss)'
                      : pctUsed >= 70
                      ? 'var(--color-brass)'
                      : 'var(--color-ink-muted)',
                  }}>
                    {(data.used ?? 0).toLocaleString()} / {(data.max_rpd ?? 0).toLocaleString()} <span style={{ opacity: 0.7 }}>({pctUsed.toFixed(1)}%)</span>
                  </span>
                </div>
                <div style={{
                  height: '6px',
                  background: 'var(--color-surface)',
                  border: '1px solid var(--color-rule)',
                  borderRadius: '2px',
                  overflow: 'hidden',
                }}>
                  <div style={{
                    height: '100%',
                    width: `${Math.min(pctUsed, 100)}%`,
                    background: pctUsed >= 90
                      ? 'var(--color-loss)'
                      : pctUsed >= 70
                      ? 'var(--color-brass)'
                      : 'var(--color-profit)',
                    borderRadius: '1px',
                  }} />
                </div>
              </div>
              );
            })}
          </div>
        </Card>
      )}

      {/* API Cost & Analysis Quality */}
      <div style={{ display: 'grid', gridTemplateColumns: '1fr', gap: '20px' }}>

        {health?.api_cost_ytd_usd !== undefined && (
          <Card style={{
            background: 'var(--color-surface)',
            border: '1px solid var(--color-brass)',
            borderRadius: '2px',
          }}>
            <div style={{
              fontSize: 'var(--text-caption)',
              fontWeight: 'var(--weight-bold)',
              color: 'var(--color-brass)',
              textTransform: 'uppercase',
              letterSpacing: '0.1em',
              marginBottom: '8px',
              fontFamily: 'var(--font-precision)'
            }}>
              API COST ACCUMULATION (YTD)
            </div>
            <div style={{
              fontSize: '30px',
              fontFamily: 'var(--font-precision)',
              fontVariantNumeric: 'tabular-nums',
              fontWeight: 'var(--weight-bold)',
              color: 'var(--color-ink)',
              lineHeight: 1
            }}>
              {fmt.usd(health.api_cost_ytd_usd)}
            </div>
          </Card>
        )}

        {/* Analysis Quality */}
        {analysisQuality && (
          <Card header={
            <div style={{ display: 'flex', alignItems: 'center', gap: '10px', width: '100%' }}>
              <div style={{
                fontSize: 'var(--text-caption)',
                fontWeight: 'var(--weight-bold)',
                color: 'var(--color-ink-muted)',
                textTransform: 'uppercase',
                letterSpacing: '0.1em',
                fontFamily: 'var(--font-precision)'
              }}>
                ANALYSIS QUALITY METRICS (7D)
              </div>
              {analysisQuality.alert && (
                <AlertTriangle size={16} color="var(--color-brass)" />
              )}
            </div>
          }>
            <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
              <div style={{
                display: 'grid',
                gridTemplateColumns: '1fr 1fr',
                gap: '12px',
                background: 'var(--color-surface)',
                padding: '16px',
                borderRadius: '2px',
                border: '1px solid var(--color-rule)'
              }}>
                {[
                  {
                    label: 'Compliance',
                    value: fmt.pct(analysisQuality.compliance_rate_pct ?? 0),
                    color: (analysisQuality.compliance_rate_pct ?? 0) >= 90
                      ? 'var(--color-profit)'
                      : 'var(--color-brass)',
                  },
                  {
                    label: 'Win Rate',
                    value: analysisQuality.win_rate_pct != null
                      ? fmt.pct(analysisQuality.win_rate_pct)
                      : '—',
                    color: (analysisQuality.win_rate_pct ?? 0) >= 45
                      ? 'var(--color-profit)'
                      : 'var(--color-loss)',
                  },
                  {
                    label: 'Confluence',
                    value: analysisQuality.avg_confluence_score?.toFixed(1) ?? '—',
                    color: 'var(--color-ink)',
                  },
                  {
                    label: 'Priced-In',
                    value: analysisQuality.avg_priced_in_score?.toFixed(1) ?? '—',
                    color: 'var(--color-ink)',
                  }
                ].map(({ label, value, color }) => (
                  <div key={label} style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
                    <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)', textTransform: 'uppercase', letterSpacing: '0.05em', fontFamily: 'var(--font-precision)' }}>
                      {label}
                    </span>
                    <span style={{
                      fontFamily: 'var(--font-precision)',
                      fontVariantNumeric: 'tabular-nums',
                      fontWeight: 'var(--weight-bold)',
                      fontSize: 'var(--text-title-sm)',
                      color,
                    }}>
                      {value}
                    </span>
                  </div>
                ))}
              </div>

              {/* Score distribution */}
              <div>
                <div style={{
                  fontSize: 'var(--text-xs)',
                  color: 'var(--color-ink-muted)',
                  textTransform: 'uppercase',
                  letterSpacing: '0.05em',
                  marginBottom: '8px',
                  fontWeight: 'var(--weight-bold)',
                  fontFamily: 'var(--font-precision)'
                }}>
                  CONFLUENCE TIER DISTRIBUTION
                </div>
                <div style={{ display: 'flex', gap: '2px', alignItems: 'center', height: '8px', borderRadius: '2px', overflow: 'hidden', border: '1px solid var(--color-rule)' }}>
                  {(['high', 'medium', 'low'] as const).map(tier => {
                    const dist = analysisQuality.confluence_score_distribution ?? { high: 0, medium: 0, low: 0 };
                    const total = (dist.high ?? 0) + (dist.medium ?? 0) + (dist.low ?? 0);
                    const pct = total > 0 ? ((dist[tier] ?? 0) / total * 100) : 0;
                    const colors = {
                      high: 'var(--color-profit)',
                      medium: 'var(--color-brass)',
                      low: 'var(--color-loss)',
                    };
                    return (
                      <div
                        key={tier}
                        style={{ width: `${pct || 1}%`, height: '100%', background: colors[tier] }}
                        title={`${tier}: ${dist[tier] ?? 0} (${pct.toFixed(0)}%)`}
                      />
                    );
                  })}
                </div>
                <div style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  fontSize: 'var(--text-xs)',
                  color: 'var(--color-ink-muted)',
                  marginTop: '8px',
                  fontFamily: 'var(--font-precision)',
                  fontVariantNumeric: 'tabular-nums',
                  fontWeight: 'var(--weight-bold)'
                }}>
                  <span style={{ color: 'var(--color-profit)' }}>High: {analysisQuality.confluence_score_distribution?.high ?? 0}</span>
                  <span style={{ color: 'var(--color-brass)' }}>Med: {analysisQuality.confluence_score_distribution?.medium ?? 0}</span>
                  <span style={{ color: 'var(--color-loss)' }}>Low: {analysisQuality.confluence_score_distribution?.low ?? 0}</span>
                </div>
              </div>
            </div>
          </Card>
        )}
      </div>

      {/* SSVP / CDS Health Telemetry */}
      {ssvpHealth && (
        <Card header={
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', width: '100%' }}>
            <div style={{
              fontSize: 'var(--text-caption)',
              fontWeight: 'var(--weight-bold)',
              color: 'var(--color-ink-muted)',
              textTransform: 'uppercase',
              letterSpacing: '0.1em',
              fontFamily: 'var(--font-precision)',
              display: 'flex',
              alignItems: 'center',
              gap: '8px'
            }}>
              <ShieldCheck size={16} color="var(--color-profit)" />
              <span>SSVP & CDS CALIBRATION TELEMETRY</span>
            </div>
            <Badge variant={ssvpHealth.status === 'healthy' ? 'profit' : 'warn'}>
              {(ssvpHealth.status || 'degraded').toUpperCase()}
            </Badge>
          </div>
        }>
          {(() => {
            const cal = (ssvpHealth.calibration ?? {}) as { result?: { is_cds_predictive?: boolean }; calibrated_threshold?: number };
            const inf = (ssvpHealth.inflation ?? {}) as { detected?: boolean };
            return (
          <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
            <div style={{
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))',
              gap: '12px',
              background: 'var(--color-surface)',
              padding: '16px',
              borderRadius: '2px',
              border: '1px solid var(--color-rule)'
            }}>
              <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
                <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)', textTransform: 'uppercase', fontFamily: 'var(--font-precision)' }}>
                  CDS Predictive Signal
                </span>
                <span style={{
                  fontFamily: 'var(--font-precision)',
                  fontWeight: 'var(--weight-bold)',
                  fontSize: 'var(--text-body)',
                  color:
                    cal.result?.is_cds_predictive === true
                      ? 'var(--color-profit)'
                      : cal.result?.is_cds_predictive === false
                      ? 'var(--color-loss)'
                      : 'var(--color-brass)'
                }}>
                  {cal.result?.is_cds_predictive === true
                    ? 'VALID / PREDICTIVE'
                    : cal.result?.is_cds_predictive === false
                    ? 'CALIBRATION DRIFT'
                    : 'UNVERIFIED'}
                </span>
              </div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
                <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)', textTransform: 'uppercase', fontFamily: 'var(--font-precision)' }}>
                  CDS Threshold
                </span>
                <span style={{ fontFamily: 'var(--font-precision)', fontWeight: 'var(--weight-bold)', fontSize: 'var(--text-body)', color: 'var(--color-ink)' }}>
                  {cal.calibrated_threshold != null ? `${cal.calibrated_threshold.toFixed(2)}` : 'UNVERIFIED'}
                </span>
              </div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
                <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)', textTransform: 'uppercase', fontFamily: 'var(--font-precision)' }}>
                  Score Inflation
                </span>
                <span style={{
                  fontFamily: 'var(--font-precision)',
                  fontWeight: 'var(--weight-bold)',
                  fontSize: 'var(--text-body)',
                  color: inf.detected === true ? 'var(--color-loss)' : inf.detected === false ? 'var(--color-profit)' : 'var(--color-brass)'
                }}>
                  {inf.detected === true ? 'INFLATION DETECTED' : inf.detected === false ? 'NORMAL / UNBIASED' : 'UNVERIFIED'}
                </span>
              </div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
                <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)', textTransform: 'uppercase', fontFamily: 'var(--font-precision)' }}>
                  Telemetry Updated
                </span>
                <span style={{ fontFamily: 'var(--font-precision)', fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)' }}>
                  {new Date(ssvpHealth.timestamp).toLocaleTimeString()}
                </span>
              </div>
            </div>
          </div>
            );
          })()}
        </Card>
      )}
      {/* Read-Only Redacted Live System Logs */}
      <Card header={
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', width: '100%' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', fontSize: 'var(--text-caption)', fontWeight: 'var(--weight-bold)', color: 'var(--color-ink-muted)', textTransform: 'uppercase', letterSpacing: '0.1em', fontFamily: 'var(--font-precision)' }}>
            <Terminal size={15} />
            <span>LIVE SYSTEM LOGS (READ-ONLY REDACTED)</span>
            {logsOpen && <Badge variant="neutral" size="sm">{logFile}</Badge>}
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            {logsOpen && (
              <>
                <select
                  aria-label="Minimum log level"
                  value={logLevel}
                  onChange={(e) => setLogLevel(e.target.value)}
                  style={{ fontSize: 'var(--text-xs)', fontFamily: 'var(--font-mono)', padding: '3px 6px', background: 'var(--color-surface)', border: '1px solid var(--color-border)', color: 'var(--color-ink)' }}
                >
                  <option value="DEBUG">DEBUG</option>
                  <option value="INFO">INFO</option>
                  <option value="WARNING">WARNING</option>
                  <option value="ERROR">ERROR</option>
                </select>
                <button
                  type="button"
                  onClick={() => setLogStreamActive((v) => !v)}
                  style={{ fontSize: 'var(--text-xs)', fontFamily: 'var(--font-mono)', padding: '3px 8px', cursor: 'pointer', background: logStreamActive ? 'var(--color-profit)' : 'var(--color-surface)', color: logStreamActive ? '#fff' : 'var(--color-ink)', border: '1px solid var(--color-border)' }}
                >
                  {logStreamActive ? 'LIVE ON' : 'TAIL LIVE'}
                </button>
              </>
            )}
            <button
              type="button"
              onClick={() => setLogsOpen((v) => !v)}
              style={{ fontSize: 'var(--text-xs)', fontFamily: 'var(--font-mono)', padding: '3px 8px', cursor: 'pointer', background: 'var(--color-surface)', color: 'var(--color-ink)', border: '1px solid var(--color-border)' }}
            >
              {logsOpen ? 'HIDE LOGS' : 'SHOW LOGS'}
            </button>
          </div>
        </div>
      }>
        {!logsOpen ? (
          <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
            Collapsed. Expand to view secret-redacted runtime logs from <code>logs/</code> without exposing a host PTY shell.
          </div>
        ) : logError ? (
          <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-loss)', fontFamily: 'var(--font-mono)' }}>
            {logError}
          </div>
        ) : (
          <pre style={{ margin: 0, maxHeight: '280px', overflowY: 'auto', padding: '12px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', fontSize: '11px', lineHeight: 1.45, fontFamily: 'var(--font-mono)', color: 'var(--color-ink)', whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
            {logLines.length > 0 ? logLines.map((l) => l.line).join('\n') : 'No matching log lines in current file.'}
          </pre>
        )}
      </Card>
    </div>
  );
};
