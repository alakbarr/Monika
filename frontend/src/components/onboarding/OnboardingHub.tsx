import React, { useCallback, useEffect, useState } from 'react';
import { ArrowUpRight, CheckCircle2, Database, Globe, Rocket, ShieldCheck } from 'lucide-react';
import { api } from '../../lib/api';
import { COPY, useLocale } from '../../lib/i18nCopy';
import type { OnboardingStatusResponse, UpgradeTierResponse } from '../../types/openapi';
import { StepAiBrain } from './StepAiBrain';
import { StepMt5Terminal } from './StepMt5Terminal';
import { StepRemoteConnect } from './StepRemoteConnect';
import { StepToolsAndProfile } from './StepToolsAndProfile';

interface OnboardingHubProps {
  onExitToDashboard: (options?: { startTour?: boolean }) => void;
  onOpenAddNode: () => void;
}

export const OnboardingHub: React.FC<OnboardingHubProps> = ({
  onExitToDashboard,
  onOpenAddNode,
}) => {
  const [locale, setLocale] = useLocale();
  const t = COPY[locale];

  const [step, setStep] = useState<0 | 1 | 2 | 3>(0);
  const [status, setStatus] = useState<OnboardingStatusResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [promoting, setPromoting] = useState(false);
  const [promoteMsg, setPromoteMsg] = useState<string | null>(null);

  const [pgUrl, setPgUrl] = useState('');
  const [upgradeBusy, setUpgradeBusy] = useState(false);
  const [upgradeResult, setUpgradeResult] = useState<UpgradeTierResponse | null>(null);
  const [upgradeError, setUpgradeError] = useState<string | null>(null);

  const refreshStatus = useCallback(async () => {
    try {
      const next = await api.onboardingStatus();
      setStatus(next);
    } catch {
      // keep existing status when offline
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refreshStatus();
  }, [refreshStatus]);

  const handleCompleteAndLaunch = async () => {
    setPromoting(true);
    setPromoteMsg(null);
    try {
      const res = await api.completeOnboarding({ mark_tour_completed: false, promote_engine: true });
      const warnings = res.startup_warnings ?? [];
      if (warnings.length > 0) {
        setPromoteMsg(warnings.join('; '));
      }
      onExitToDashboard({ startTour: !status?.tour_completed });
    } catch (err) {
      setPromoteMsg(err instanceof Error ? err.message : 'Unable to promote engine.');
    } finally {
      setPromoting(false);
    }
  };

  const handleUpgradeTier = async (dryRun: boolean) => {
    setUpgradeBusy(true);
    setUpgradeError(null);
    try {
      const res = await api.upgradeTier({
        target_database_url: pgUrl.trim() || undefined,
        dry_run: dryRun,
      });
      setUpgradeResult(res);
      if (!dryRun && res.upgraded) {
        await refreshStatus();
      }
    } catch (err) {
      setUpgradeError(err instanceof Error ? err.message : 'Trial → Full upgrade failed.');
    } finally {
      setUpgradeBusy(false);
    }
  };

  const stepMeta = [
    { idx: 0 as const, label: t.step1Tab, done: Boolean(status?.ai_ready) },
    { idx: 1 as const, label: t.step2Tab, done: Boolean(status?.mt5_connected || status?.ea_heartbeat_alive) },
    { idx: 2 as const, label: t.step3Tab, done: Boolean((status?.paired_devices_count ?? 0) > 0) },
    { idx: 3 as const, label: t.step4Tab, done: Boolean(status?.trader_profile_ready) },
  ];

  return (
    <div style={{ maxWidth: '960px', margin: '0 auto', padding: '24px 16px', display: 'flex', flexDirection: 'column', gap: '18px' }}>
      <header className="ws-surface" style={{ padding: '18px 20px', display: 'flex', flexDirection: 'column', gap: '12px' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '10px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
            <span className="ws-pill ws-pill--warn">{t.onboardingBadge}</span>
            <span className="ws-pill">
              TIER: {(status?.installation_tier ?? 'trial').toUpperCase()}
            </span>
            <span className="ws-pill ws-pill--gain">
              <ShieldCheck size={12} /> PAPER SAFE DEFAULT
            </span>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
            <div className="ws-seg-group" aria-label="Language Switcher">
              <button
                type="button"
                className={`ws-seg-btn ${locale === 'id' ? 'ws-seg-btn--active' : ''}`}
                onClick={() => setLocale('id')}
              >
                <Globe size={11} /> ID
              </button>
              <button
                type="button"
                className={`ws-seg-btn ${locale === 'en' ? 'ws-seg-btn--active' : ''}`}
                onClick={() => setLocale('en')}
              >
                EN
              </button>
            </div>
            <button type="button" className="ws-btn-subtle" onClick={() => onExitToDashboard({ startTour: false })}>
              <span>{t.skipToDashboard}</span>
              <ArrowUpRight size={13} />
            </button>
            <button type="button" className="ws-btn-primary" disabled={promoting} onClick={() => void handleCompleteAndLaunch()}>
              <Rocket size={13} />
              <span>{promoting ? 'Starting...' : t.finishAndStart}</span>
            </button>
          </div>
        </div>

        <div>
          <h1 style={{ margin: 0, fontSize: '24px', fontFamily: 'var(--font-editorial)', color: 'var(--color-ink)' }}>
            {t.onboardingTitle}
          </h1>
          <p style={{ margin: '4px 0 0', fontSize: '13px', color: 'var(--color-ink-secondary)' }}>
            {loading ? 'Loading onboarding status...' : t.onboardingSubtitle}
          </p>
        </div>

        <nav aria-label="Onboarding Steps" style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))', gap: '8px' }}>
          {stepMeta.map((item) => {
            const active = step === item.idx;
            return (
              <button
                key={item.idx}
                type="button"
                aria-current={active ? 'step' : undefined}
                className={active ? 'ws-btn-primary' : 'ws-btn-subtle'}
                style={{ justifyContent: 'space-between' }}
                onClick={() => setStep(item.idx)}
              >
                <span>{item.label}</span>
                {item.done && <CheckCircle2 size={14} />}
              </button>
            );
          })}
        </nav>

        {promoteMsg && (
          <div role="alert" style={{ fontSize: '12px', fontFamily: 'var(--font-mono)', color: 'var(--color-warn)' }}>
            {promoteMsg}
          </div>
        )}
      </header>

      {step === 0 && (
        <StepAiBrain
          aiReady={Boolean(status?.ai_ready)}
          activeProviders={status?.active_providers ?? []}
          onRefreshStatus={refreshStatus}
        />
      )}
      {step === 1 && (
        <StepMt5Terminal
          status={status}
          onRefreshStatus={refreshStatus}
          onSkipToSimulation={() => setStep(2)}
        />
      )}
      {step === 2 && (
        <StepRemoteConnect
          pairedDevicesCount={status?.paired_devices_count ?? 0}
          onOpenAddNode={onOpenAddNode}
        />
      )}
      {step === 3 && (
        <StepToolsAndProfile
          profileReady={Boolean(status?.trader_profile_ready)}
          telegramReady={Boolean(status?.telegram_ready)}
          onRefreshStatus={refreshStatus}
        />
      )}

      {status?.installation_tier !== 'full' && (
        <section className="ws-surface" aria-label={t.upgradeCardTitle}>
          <div className="ws-section-head">
            <div className="ws-toolbar-group">
              <Database size={15} color="var(--color-info)" />
              <span className="ws-section-title">{t.upgradeCardTitle.toUpperCase()}</span>
            </div>
            <span className="ws-pill">SQLITE → PG16 + PGVECTOR</span>
          </div>
          <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
            <p style={{ margin: 0, fontSize: '12.5px', color: 'var(--color-ink-secondary)' }}>
              {t.upgradeCardDesc}
            </p>
            <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
              <input
                aria-label="Target PostgreSQL URL"
                type="password"
                className="ws-input"
                style={{ flex: 1, minWidth: '240px' }}
                placeholder="postgresql+asyncpg://monika:...@127.0.0.1:5433/monika (optional)"
                value={pgUrl}
                onChange={(e) => setPgUrl(e.target.value)}
              />
              <button type="button" className="ws-btn-subtle" disabled={upgradeBusy} onClick={() => void handleUpgradeTier(true)}>
                {t.upgradePreviewBtn}
              </button>
              <button type="button" className="ws-btn-primary" disabled={upgradeBusy} onClick={() => void handleUpgradeTier(false)}>
                {upgradeBusy ? 'Migrating...' : t.upgradeRunBtn}
              </button>
            </div>
            {upgradeResult && (
              <div
                role="status"
                style={{
                  fontSize: '11.5px',
                  fontFamily: 'var(--font-mono)',
                  color: upgradeResult.upgraded ? 'var(--color-gain)' : 'var(--color-ink)',
                }}
              >
                {upgradeResult.upgraded ? 'UPGRADED' : 'DRY-RUN READY'} · Tables: {upgradeResult.tables_migrated} · Rows: {upgradeResult.rows_migrated} · Sequences: {upgradeResult.sequences_reset} · TSVECTORs: {upgradeResult.tsvectors_recomputed}
              </div>
            )}
            {upgradeError && (
              <div role="alert" style={{ fontSize: '12px', fontFamily: 'var(--font-mono)', color: 'var(--color-loss)' }}>
                {upgradeError}
              </div>
            )}
          </div>
        </section>
      )}
    </div>
  );
};
