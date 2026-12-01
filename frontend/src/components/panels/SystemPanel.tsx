import React, { useEffect, useState } from 'react';
import { Card } from '../ui/Card';
import { StatusIndicator } from '../ui/StatusIndicator';
import { Badge } from '../ui/Badge';
import { useDashboardStore } from '../../store/dashboardStore';
import { fmt } from '../../lib/formatters';
import { api } from '../../lib/api';
import type { SSVPHealthResponse } from '../../types/openapi';
import { Database, Terminal, Cpu, Activity, AlertTriangle } from 'lucide-react';
import { SystemQualityCard, SsvpHealthCard } from './system/SystemQualityAndTelemetryCards';
import { LiveLogsViewerCard } from './system/LiveLogsViewerCard';

export const SystemPanel: React.FC = () => {
  const { health, llmQuota, antigravityProfiles, analysisQuality } = useDashboardStore();
  const [ssvpHealth, setSsvpHealth] = useState<SSVPHealthResponse | null>(null);
  const agProfiles = antigravityProfiles?.profiles ?? [];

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
  }, []);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
      <Card
        header={
          <div
            style={{
              fontSize: 'var(--text-caption)',
              fontWeight: 'var(--weight-bold)',
              color: 'var(--color-ink-muted)',
              textTransform: 'uppercase',
              letterSpacing: '0.1em',
              fontFamily: 'var(--font-precision)',
            }}
          >
            SYSTEM HEALTH &amp; DIAGNOSTICS
          </div>
        }
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
          <div
            style={{
              display: 'flex',
              flexDirection: 'column',
              gap: '12px',
              background: 'var(--color-surface)',
              padding: '16px',
              borderRadius: '2px',
              border: '1px solid var(--color-rule)',
            }}
          >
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
              <Badge variant={health?.llm_api_available ? 'profit' : 'loss'} size="sm">
                {health?.llm_api_available ? 'ONLINE' : 'OFFLINE'}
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
                variant={health?.dead_letter_count == null ? 'warn' : health.dead_letter_count > 0 ? 'loss' : 'profit'}
                size="sm"
              >
                {health?.dead_letter_count != null ? `${health.dead_letter_count} DEAD` : 'UNVERIFIED'}
              </Badge>
            </div>
          </div>

          {health?.data_freshness && (
            <div style={{ marginTop: '8px' }}>
              <div
                style={{
                  fontSize: 'var(--text-xs)',
                  color: 'var(--color-ink-muted)',
                  textTransform: 'uppercase',
                  letterSpacing: '0.05em',
                  marginBottom: '12px',
                  fontWeight: 'var(--weight-bold)',
                  display: 'flex',
                  alignItems: 'center',
                  gap: '8px',
                  fontFamily: 'var(--font-precision)',
                }}
              >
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
                    <div
                      key={label}
                      style={{
                        display: 'grid',
                        gridTemplateColumns: '80px 1fr 40px',
                        alignItems: 'center',
                        gap: '12px',
                      }}
                    >
                      <span style={{ fontSize: 'var(--text-body-sm)', color: 'var(--color-ink-muted)', fontWeight: 'var(--weight-medium)', fontFamily: 'var(--font-precision)' }}>
                        {label}
                      </span>
                      <div style={{ height: '4px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', borderRadius: '2px', overflow: 'hidden' }}>
                        <div
                          style={{
                            height: '100%',
                            width: `${pct}%`,
                            background: isOld ? 'var(--color-loss)' : isWarn ? 'var(--color-brass)' : 'var(--color-profit)',
                            borderRadius: '1px',
                          }}
                        />
                      </div>
                      <span
                        style={{
                          fontFamily: 'var(--font-precision)',
                          fontVariantNumeric: 'tabular-nums',
                          fontSize: 'var(--text-xs)',
                          fontWeight: 'var(--weight-bold)',
                          textAlign: 'right',
                          color: value === null ? 'var(--color-ink-muted)' : isOld ? 'var(--color-loss)' : isWarn ? 'var(--color-brass)' : 'var(--color-ink)',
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

          {health?.uptime_seconds && (
            <div
              style={{
                fontSize: 'var(--text-xs)',
                color: 'var(--color-ink-muted)',
                marginTop: '12px',
                paddingTop: '12px',
                borderTop: '1px dashed var(--color-rule)',
                display: 'flex',
                justifyContent: 'space-between',
                fontFamily: 'var(--font-precision)',
              }}
            >
              <span style={{ textTransform: 'uppercase', letterSpacing: '0.05em' }}>SYSTEM UPTIME</span>
              <span style={{ color: 'var(--color-ink)', fontVariantNumeric: 'tabular-nums', fontWeight: 'var(--weight-bold)' }}>
                {fmt.hours(health.uptime_seconds / 3600)}
              </span>
            </div>
          )}
        </div>
      </Card>

      {llmQuota && llmQuota.slots && Object.keys(llmQuota.slots).length > 0 && (
        <Card
          header={
            <div
              style={{
                fontSize: 'var(--text-caption)',
                fontWeight: 'var(--weight-bold)',
                color: 'var(--color-ink-muted)',
                textTransform: 'uppercase',
                letterSpacing: '0.1em',
                fontFamily: 'var(--font-precision)',
              }}
            >
              LLM API QUOTA (DAILY METRICS)
            </div>
          }
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
            {Object.entries(llmQuota.slots).map(([slotKey, data]) => {
              const label =
                data.provider && data.tier
                  ? `${data.provider.toUpperCase()} · ${data.tier.replace(/_/g, ' ').toUpperCase()}`
                  : slotKey;
              const pctUsed = data.pct_used ?? 0;
              return (
                <div key={slotKey}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: '8px', alignItems: 'baseline' }}>
                    <span style={{ fontSize: 'var(--text-body-sm)', color: 'var(--color-ink)', fontWeight: 'var(--weight-bold)', fontFamily: 'var(--font-precision)' }}>
                      {label}
                    </span>
                    <span
                      style={{
                        fontFamily: 'var(--font-precision)',
                        fontVariantNumeric: 'tabular-nums',
                        fontSize: 'var(--text-xs)',
                        fontWeight: 'var(--weight-bold)',
                        color: pctUsed >= 90 ? 'var(--color-loss)' : pctUsed >= 70 ? 'var(--color-brass)' : 'var(--color-ink-muted)',
                      }}
                    >
                      {(data.used ?? 0).toLocaleString()} / {(data.max_rpd ?? 0).toLocaleString()} <span style={{ opacity: 0.7 }}>({pctUsed.toFixed(1)}%)</span>
                    </span>
                  </div>
                  <div style={{ height: '6px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', borderRadius: '2px', overflow: 'hidden' }}>
                    <div
                      style={{
                        height: '100%',
                        width: `${Math.min(pctUsed, 100)}%`,
                        background: pctUsed >= 90 ? 'var(--color-loss)' : pctUsed >= 70 ? 'var(--color-brass)' : 'var(--color-profit)',
                        borderRadius: '1px',
                      }}
                    />
                  </div>
                </div>
              );
            })}
          </div>
        </Card>
      )}

      {antigravityProfiles && agProfiles.length > 0 && (
        <Card
          header={
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <span
                style={{
                  fontSize: 'var(--text-caption)',
                  fontWeight: 'var(--weight-bold)',
                  color: 'var(--color-ink-muted)',
                  textTransform: 'uppercase',
                  letterSpacing: '0.1em',
                  fontFamily: 'var(--font-precision)',
                }}
              >
                ANTIGRAVITY ACP PROFILES (ISOLATED)
              </span>
              <Badge variant={antigravityProfiles.bridge_healthy ? 'profit' : antigravityProfiles.bridge_running ? 'warn' : 'neutral'}>
                {antigravityProfiles.bridge_healthy
                  ? `ONLINE v${antigravityProfiles.bridge_version || '3.0.0'}`
                  : antigravityProfiles.bridge_running
                    ? 'DEGRADED'
                    : 'IDLE'}
              </Badge>
            </div>
          }
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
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
                  style={{
                    display: 'flex',
                    justifyContent: 'space-between',
                    alignItems: 'center',
                    paddingBottom: '8px',
                    borderBottom: '1px dashed var(--color-rule)',
                    fontFamily: 'var(--font-precision)',
                    fontSize: 'var(--text-xs)',
                  }}
                >
                  <div>
                    <span style={{ fontWeight: 'var(--weight-bold)', color: 'var(--color-ink)' }}>{prof.profile_id}</span>
                    <span style={{ color: 'var(--color-ink-muted)', marginLeft: '8px' }}>
                      {prof.auth_method} · {prof.storage_mode}
                      {prof.tier ? ` · ${prof.tier}` : ''}
                    </span>
                  </div>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                    {cooldownSec > 0 && (
                      <span style={{ color: 'var(--color-brass)' }}>{cooldownSec.toFixed(0)}s cooldown</span>
                    )}
                    <span style={{ color: 'var(--color-ink-muted)', fontVariantNumeric: 'tabular-nums' }}>
                      {prof.active_sessions}/{prof.max_concurrent}
                    </span>
                    <Badge variant={badgeVariant}>{statusLabel}</Badge>
                  </div>
                </div>
              );
            })}
          </div>
        </Card>
      )}

      <div style={{ display: 'grid', gridTemplateColumns: '1fr', gap: '20px' }}>
        {health?.api_cost_ytd_usd !== undefined && (
          <Card style={{ background: 'var(--color-surface)', border: '1px solid var(--color-brass)', borderRadius: '2px' }}>
            <div
              style={{
                fontSize: 'var(--text-caption)',
                fontWeight: 'var(--weight-bold)',
                color: 'var(--color-brass)',
                textTransform: 'uppercase',
                letterSpacing: '0.1em',
                marginBottom: '8px',
                fontFamily: 'var(--font-precision)',
              }}
            >
              API COST ACCUMULATION (YTD)
            </div>
            <div
              style={{
                fontSize: '30px',
                fontFamily: 'var(--font-precision)',
                fontVariantNumeric: 'tabular-nums',
                fontWeight: 'var(--weight-bold)',
                color: 'var(--color-ink)',
                lineHeight: 1,
              }}
            >
              {fmt.usd(health.api_cost_ytd_usd)}
            </div>
          </Card>
        )}

        <SystemQualityCard analysisQuality={analysisQuality} />
      </div>

      <SsvpHealthCard ssvpHealth={ssvpHealth} />
      <LiveLogsViewerCard />
    </div>
  );
};
