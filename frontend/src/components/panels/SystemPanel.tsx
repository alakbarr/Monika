import React, { useEffect, useState } from 'react';
import { StatusIndicator } from '../ui/StatusIndicator';
import { Badge } from '../ui/Badge';
import { useDashboardStore } from '../../store/dashboardStore';
import { fmt } from '../../lib/formatters';
import { api } from '../../lib/api';
import { getNativeBridge, type SupervisorStatusSnapshot } from '../../lib/nativeBridge';
import type { SSVPHealthResponse } from '../../types/openapi';
import { Database, Terminal, Cpu, AlertTriangle, Activity, Clock, Coins, FolderOpen, RefreshCw } from 'lucide-react';
import { SystemQualityCard, SsvpHealthCard } from './system/SystemQualityAndTelemetryCards';
import { LiveLogsViewerCard } from './system/LiveLogsViewerCard';

export const SystemPanel: React.FC = () => {
  const { health, llmQuota, antigravityProfiles, analysisQuality } = useDashboardStore();
  const [ssvpHealth, setSsvpHealth] = useState<SSVPHealthResponse | null>(null);
  const [desktopSupervisor, setDesktopSupervisor] = useState<SupervisorStatusSnapshot | null>(null);
  const [desktopActionMsg, setDesktopActionMsg] = useState<string | null>(null);
  const [desktopBusy, setDesktopBusy] = useState(false);
  const agProfiles = antigravityProfiles?.profiles ?? [];
  const isDesktopNative = getNativeBridge().getPlatform() === 'tauri-windows';

  const rawDbEngine =
    (health as unknown as Record<string, unknown>)?.db_engine ??
    (health as unknown as Record<string, unknown>)?.database_engine ??
    (health as unknown as Record<string, unknown>)?.db_type ??
    '';
  const dbEngineStr = typeof rawDbEngine === 'string' ? rawDbEngine.toLowerCase() : '';
  const dbLabel = dbEngineStr.includes('sqlite')
    ? 'SQLite Database'
    : dbEngineStr.includes('postgres')
      ? 'PostgreSQL Database'
      : dbEngineStr.length > 0
        ? `${rawDbEngine} Database`
        : 'SQLite / PostgreSQL Database';

  useEffect(() => {
    api.ssvpHealth().then(setSsvpHealth).catch(() => {});
    if (isDesktopNative) {
      void getNativeBridge().getSupervisorStatus?.().then((snap) => {
        if (snap) setDesktopSupervisor(snap);
      });
    }
  }, [isDesktopNative]);

  const hasQuotaCard = Boolean(llmQuota && llmQuota.slots && Object.keys(llmQuota.slots).length > 0);
  const hasAcpCard = Boolean(antigravityProfiles && agProfiles.length > 0);
  const hasCostCard = health?.api_cost_ytd_usd !== undefined;
  const hasRightColumn = hasQuotaCard || hasAcpCard || hasCostCard;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px', fontFamily: 'var(--font-sans)' }}>
      <div className={hasRightColumn ? 'ws-sys-2col' : undefined}>
        {/* Left: Core System Health, Data Freshness & Uptime */}
        <section className="ws-surface">
          <div className="ws-section-head">
            <span className="ws-section-title">SYSTEM HEALTH &amp; DIAGNOSTICS</span>
            {health?.uptime_seconds && (
              <span
                className="ws-pill tabular-nums"
                style={{ fontFamily: 'var(--font-mono)', fontSize: '11px' }}
                title="SYSTEM UPTIME"
              >
                <Clock size={11} />
                <span>SYSTEM UPTIME</span>
                <span>{fmt.hours(health.uptime_seconds / 3600)}</span>
              </span>
            )}
          </div>

          <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
            <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
              <div className="ws-mini-card" style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '12px' }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: '10px', minWidth: 0 }}>
                  <Database size={15} color="var(--color-ink-muted)" style={{ flexShrink: 0 }} />
                  <StatusIndicator status={health?.db_connected ? 'connected' : 'disconnected'} label={dbLabel} size="md" />
                </div>
                <Badge variant={health?.db_connected ? 'profit' : 'loss'} size="sm" dot={false}>
                  {health?.db_connected ? 'ONLINE' : 'OFFLINE'}
                </Badge>
              </div>

              <div className="ws-mini-card" style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '12px' }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: '10px', minWidth: 0 }}>
                  <Terminal size={15} color="var(--color-ink-muted)" style={{ flexShrink: 0 }} />
                  <StatusIndicator status={health?.mt5_connected ? 'connected' : 'disconnected'} label="MetaTrader 5 Terminal" size="md" />
                </div>
                <Badge variant={health?.mt5_connected ? 'profit' : 'loss'} size="sm" dot={false}>
                  {health?.mt5_connected ? 'ONLINE' : 'OFFLINE'}
                </Badge>
              </div>

              <div className="ws-mini-card" style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '12px' }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: '10px', minWidth: 0 }}>
                  <Cpu size={15} color="var(--color-ink-muted)" style={{ flexShrink: 0 }} />
                  <StatusIndicator
                    status={health?.llm_api_available ? 'connected' : 'disconnected'}
                    label={
                      health?.active_llm_providers && health.active_llm_providers.length > 0
                        ? `LLM API (${health.active_llm_providers.map((p) => p.toUpperCase()).join(', ')})`
                        : 'LLM Provider API'
                    }
                    size="md"
                  />
                </div>
                <Badge variant={health?.llm_api_available ? 'profit' : 'loss'} size="sm" dot={false}>
                  {health?.llm_api_available ? 'ONLINE' : 'OFFLINE'}
                </Badge>
              </div>

              <div className="ws-mini-card" style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '12px' }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: '10px', minWidth: 0 }}>
                  <AlertTriangle size={15} color="var(--color-ink-muted)" style={{ flexShrink: 0 }} />
                  <span style={{ fontSize: '13px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-secondary)' }}>
                    Delivery Ledger Dead Letters
                  </span>
                </div>
                <Badge
                  variant={health?.dead_letter_count == null ? 'warn' : health.dead_letter_count > 0 ? 'loss' : 'profit'}
                  size="sm"
                  dot={false}
                >
                  {health?.dead_letter_count != null ? `${health.dead_letter_count} DEAD` : 'UNVERIFIED'}
                </Badge>
              </div>
            </div>

            {health?.data_freshness && (
              <div>
                <div
                  style={{
                    fontSize: '11px',
                    color: 'var(--color-ink-muted)',
                    textTransform: 'uppercase',
                    letterSpacing: '0.06em',
                    marginBottom: '10px',
                    fontWeight: 600,
                    display: 'flex',
                    alignItems: 'center',
                    gap: '7px',
                    fontFamily: 'var(--font-mono)',
                  }}
                >
                  <Activity size={13} />
                  <span>DATA FRESHNESS</span>
                  <div style={{ flex: 1, height: '1px', background: 'var(--color-rule-soft)' }} />
                </div>
                <div style={{ display: 'flex', flexDirection: 'column', gap: '9px' }}>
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
                      <div
                        key={label}
                        style={{
                          display: 'grid',
                          gridTemplateColumns: '74px 1fr 48px',
                          alignItems: 'center',
                          gap: '12px',
                        }}
                      >
                        <span style={{ fontSize: '12px', color: 'var(--color-ink-muted)', fontWeight: 500 }}>
                          {label}
                        </span>
                        <div style={{ height: '6px', background: 'var(--color-well)', border: '1px solid var(--color-rule-soft)', borderRadius: '999px', overflow: 'hidden' }}>
                          <div
                            style={{
                              height: '100%',
                              width: `${pct}%`,
                              background: isOld ? 'var(--color-loss)' : isWarn ? 'var(--color-warn)' : 'var(--color-gain)',
                              borderRadius: '999px',
                            }}
                          />
                        </div>
                        <span
                          className="tabular-nums"
                          style={{
                            fontFamily: 'var(--font-mono)',
                            fontSize: '11.5px',
                            fontWeight: 700,
                            textAlign: 'right',
                            color: value === null ? 'var(--color-ink-muted)' : isOld ? 'var(--color-loss)' : isWarn ? 'var(--color-warn)' : 'var(--color-ink)',
                          }}
                        >
                          {value !== null ? `${value}${unit}` : '—'}
                        </span>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
          </div>
        </section>

        {/* Right Column: YTD Cost + LLM API Quota + Antigravity ACP Profiles */}
        {hasRightColumn && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
            {hasCostCard && (
              <section className="ws-surface">
                <div className="ws-section-body" style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '12px' }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
                    <Coins size={16} color="var(--color-warn)" />
                    <div>
                      <div style={{ fontSize: '11px', fontWeight: 600, color: 'var(--color-ink-muted)', textTransform: 'uppercase', letterSpacing: '0.06em', fontFamily: 'var(--font-mono)' }}>
                        API COST ACCUMULATION (YTD)
                      </div>
                      <div className="ws-section-sub">Cumulative metered expenditure across active LLM providers</div>
                    </div>
                  </div>
                  <div
                    className="tabular-nums"
                    style={{
                      fontSize: '22px',
                      fontFamily: 'var(--font-mono)',
                      fontWeight: 700,
                      color: 'var(--color-ink)',
                      lineHeight: 1,
                    }}
                  >
                    {fmt.usd(health.api_cost_ytd_usd!)}
                  </div>
                </div>
              </section>
            )}

            {hasQuotaCard && (
              <section className="ws-surface">
                <div className="ws-section-head">
                  <span className="ws-section-title">LLM API QUOTA (DAILY METRICS)</span>
                </div>
                <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
                  {Object.entries(llmQuota!.slots!).map(([slotKey, data]) => {
                    const label =
                      data.provider && data.tier
                        ? `${data.provider.toUpperCase()} · ${data.tier.replace(/_/g, ' ').toUpperCase()}`
                        : slotKey;
                    const pctUsed = data.pct_used ?? 0;
                    return (
                      <div key={slotKey}>
                        <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: '6px', alignItems: 'baseline', gap: '8px' }}>
                          <span style={{ fontSize: '12px', color: 'var(--color-ink)', fontWeight: 600, fontFamily: 'var(--font-mono)' }}>
                            {label}
                          </span>
                          <span
                            className="tabular-nums"
                            style={{
                              fontFamily: 'var(--font-mono)',
                              fontSize: '11.5px',
                              fontWeight: 700,
                              color: pctUsed >= 90 ? 'var(--color-loss)' : pctUsed >= 70 ? 'var(--color-warn)' : 'var(--color-ink-muted)',
                            }}
                          >
                            {(data.used ?? 0).toLocaleString('en-US')} / {(data.max_rpd ?? 0).toLocaleString('en-US')}{' '}
                            <span style={{ opacity: 0.75 }}>({pctUsed.toFixed(1)}%)</span>
                          </span>
                        </div>
                        <div style={{ height: '6px', background: 'var(--color-well)', border: '1px solid var(--color-rule-soft)', borderRadius: '999px', overflow: 'hidden' }}>
                          <div
                            style={{
                              height: '100%',
                              width: `${Math.min(pctUsed, 100)}%`,
                              background: pctUsed >= 90 ? 'var(--color-loss)' : pctUsed >= 70 ? 'var(--color-warn)' : 'var(--color-gain)',
                              borderRadius: '999px',
                            }}
                          />
                        </div>
                      </div>
                    );
                  })}
                </div>
              </section>
            )}

            {hasAcpCard && (
              <section className="ws-surface">
                <div className="ws-section-head">
                  <span className="ws-section-title">ANTIGRAVITY ACP PROFILES (ISOLATED)</span>
                  <Badge variant={antigravityProfiles!.bridge_healthy ? 'profit' : antigravityProfiles!.bridge_running ? 'warn' : 'neutral'} dot={false}>
                    {antigravityProfiles!.bridge_healthy
                      ? `ONLINE v${antigravityProfiles!.bridge_version || '3.0.0'}`
                      : antigravityProfiles!.bridge_running
                        ? 'DEGRADED'
                        : 'IDLE'}
                  </Badge>
                </div>
                <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                  {agProfiles.map((prof) => {
                    const cooldownSec = prof.cooldown_remaining ?? 0;
                    const statusLabel = !prof.enabled
                      ? 'DISABLED'
                      : prof.auth_halted
                        ? 'AUTH HALTED'
                        : prof.healthy
                          ? 'ONLINE'
                          : 'IDLE';
                    const badgeVariant = !prof.enabled
                      ? 'neutral'
                      : prof.auth_halted
                        ? 'loss'
                        : prof.healthy
                          ? 'profit'
                          : 'warn';
                    return (
                      <div
                        key={prof.profile_id}
                        className="ws-mini-card"
                        style={{
                          display: 'flex',
                          justifyContent: 'space-between',
                          alignItems: 'center',
                          gap: '10px',
                          fontFamily: 'var(--font-mono)',
                          fontSize: '11.5px',
                        }}
                      >
                        <div style={{ minWidth: 0 }}>
                          <span style={{ fontWeight: 700, color: 'var(--color-ink)' }}>{prof.profile_id}</span>
                          <span style={{ color: 'var(--color-ink-muted)', marginLeft: '8px' }}>
                            {prof.auth_method} · {prof.storage_mode}
                            {prof.tier ? ` · ${prof.tier}` : ''}
                          </span>
                        </div>
                        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexShrink: 0 }}>
                          {cooldownSec > 0 && (
                            <span style={{ color: 'var(--color-warn)' }}>{cooldownSec.toFixed(0)}s cooldown</span>
                          )}
                          <span className="tabular-nums" style={{ color: 'var(--color-ink-muted)' }}>
                            {prof.active_sessions}/{prof.max_concurrent}
                          </span>
                          <Badge variant={badgeVariant} dot={false}>{statusLabel}</Badge>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </section>
            )}
          </div>
        )}
      </div>

      {/* Row 2: Analysis Quality & SSVP Calibration side-by-side when both present */}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(360px, 1fr))', gap: '16px', alignItems: 'start' }}>
        <SystemQualityCard analysisQuality={analysisQuality} />
        <SsvpHealthCard ssvpHealth={ssvpHealth} />
      </div>

      {isDesktopNative && (
        <section className="ws-surface" aria-label="Desktop Runtime Supervisor">
          <div className="ws-section-head">
            <span className="ws-section-title">DESKTOP RUNTIME &amp; SUPERVISOR</span>
            {desktopSupervisor && (
              <Badge variant={desktopSupervisor.engine.status === 'running' ? 'profit' : 'warn'} dot={false}>
                {desktopSupervisor.installationTier.toUpperCase()} · {desktopSupervisor.deploymentMode.toUpperCase()}
              </Badge>
            )}
          </div>
          <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
            {desktopSupervisor && (
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: '8px', fontFamily: 'var(--font-mono)', fontSize: '12px' }}>
                <div className="ws-mini-card">
                  PostgreSQL: {desktopSupervisor.postgres.status.toUpperCase()}
                  {desktopSupervisor.postgres.port ? ` (:${desktopSupervisor.postgres.port})` : ''}
                </div>
                <div className="ws-mini-card">
                  Engine: {desktopSupervisor.engine.status.toUpperCase()}
                  {desktopSupervisor.engine.port ? ` (:${desktopSupervisor.engine.port})` : ''}
                </div>
              </div>
            )}
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px' }}>
              <button
                type="button"
                className="ws-btn-subtle"
                disabled={desktopBusy}
                onClick={() => {
                  setDesktopBusy(true);
                  setDesktopActionMsg(null);
                  void getNativeBridge()
                    .restartLocalSupervisors?.()
                    .then((snap) => {
                      if (snap) setDesktopSupervisor(snap);
                      setDesktopActionMsg('Local engine restarted cleanly.');
                    })
                    .catch((err) => {
                      setDesktopActionMsg(err instanceof Error ? err.message : 'Restart failed.');
                    })
                    .finally(() => setDesktopBusy(false));
                }}
              >
                <RefreshCw size={13} />
                <span>Restart Engine</span>
              </button>
              <button
                type="button"
                className="ws-btn-subtle"
                onClick={() => void getNativeBridge().openLogsDirectory?.()}
              >
                <FolderOpen size={13} />
                <span>Open Logs</span>
              </button>
              <button
                type="button"
                className="ws-btn-subtle"
                disabled={desktopBusy}
                onClick={() => {
                  setDesktopBusy(true);
                  setDesktopActionMsg(null);
                  const br = getNativeBridge();
                  void br
                    .checkForUpdate()
                    .then(async (res) => {
                      if (res.available) {
                        await br.prepareForUpdate?.();
                        setDesktopActionMsg(`Update ${res.version ?? ''} available; supervisors stopped safely.`);
                      } else {
                        setDesktopActionMsg('Monika is up to date.');
                      }
                    })
                    .catch(() => setDesktopActionMsg('Update check unavailable offline.'))
                    .finally(() => setDesktopBusy(false));
                }}
              >
                <span>Check Update</span>
              </button>
            </div>
            {desktopActionMsg && (
              <div style={{ fontSize: '12px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-secondary)' }}>
                {desktopActionMsg}
              </div>
            )}
          </div>
        </section>
      )}

      <LiveLogsViewerCard />
    </div>
  );
};
