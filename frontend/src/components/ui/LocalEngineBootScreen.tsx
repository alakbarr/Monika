import React from 'react';
import { AlertTriangle, CheckCircle2, FolderOpen, Globe, Loader2, RefreshCw, Server } from 'lucide-react';
import { COPY, useLocale } from '../../lib/i18nCopy';
import type { SupervisorStatusSnapshot } from '../../lib/nativeBridge';
import { MonikaInfiniteIcon } from './MonikaInfiniteIcon';

interface LocalEngineBootScreenProps {
  supervisorStatus: SupervisorStatusSnapshot | null;
  retrying?: boolean;
  onRetry: () => void;
  onOpenLogs: () => void;
  onOpenAddNode: () => void;
}

export const LocalEngineBootScreen: React.FC<LocalEngineBootScreenProps> = ({
  supervisorStatus,
  retrying = false,
  onRetry,
  onOpenLogs,
  onOpenAddNode,
}) => {
  const [locale, setLocale] = useLocale();
  const t = COPY[locale];

  const pgStatus = supervisorStatus?.postgres.status ?? 'starting';
  const engStatus = supervisorStatus?.engine.status ?? 'starting';
  const errMsg =
    supervisorStatus?.lastError ||
    supervisorStatus?.postgres.lastError ||
    supervisorStatus?.engine.lastError ||
    null;

  const hasFailure =
    Boolean(errMsg) ||
    pgStatus === 'failed' ||
    engStatus === 'failed_circuit_open';

  const dbDone = pgStatus === 'running' || pgStatus === 'disabled_trial';
  const engDone = engStatus === 'running';

  const renderStepBadge = (done: boolean, failed: boolean) => {
    if (failed) return <AlertTriangle size={15} color="var(--color-loss)" />;
    if (done) return <CheckCircle2 size={15} color="var(--color-gain)" />;
    return <Loader2 size={15} className="animate-spin" color="var(--color-warn)" />;
  };

  return (
    <main
      role="main"
      style={{
        minHeight: '100vh',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: '24px 16px',
        background: 'var(--color-canvas)',
      }}
    >
      <section
        className="ws-surface"
        aria-label={t.bootTitle}
        style={{
          width: '100%',
          maxWidth: '480px',
          padding: '24px',
          display: 'flex',
          flexDirection: 'column',
          gap: '16px',
        }}
      >
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <MonikaInfiniteIcon size={22} />
            <span className="ws-pill">
              {(supervisorStatus?.installationTier ?? 'trial').toUpperCase()} ·{' '}
              {(supervisorStatus?.deploymentMode ?? 'local').toUpperCase()}
            </span>
          </div>

          <div className="ws-seg-group">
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
        </div>

        <div>
          <h1 style={{ margin: 0, fontSize: '22px', fontFamily: 'var(--font-editorial)', color: 'var(--color-ink)' }}>
            {t.bootTitle}
          </h1>
          <p style={{ margin: '6px 0 0', fontSize: '13px', color: 'var(--color-ink-secondary)', lineHeight: 1.5 }}>
            {t.bootSubtitle}
          </p>
        </div>

        <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
          <div
            className="ws-mini-card"
            style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontFamily: 'var(--font-mono)', fontSize: '12px' }}
          >
            <span>{t.bootStepDb}</span>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '6px' }}>
              <span>{pgStatus.toUpperCase()}</span>
              {renderStepBadge(dbDone, pgStatus === 'failed')}
            </span>
          </div>
          <div
            className="ws-mini-card"
            style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontFamily: 'var(--font-mono)', fontSize: '12px' }}
          >
            <span>{t.bootStepEngine}</span>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '6px' }}>
              <span>
                {engStatus.toUpperCase()}
                {supervisorStatus?.engine.port ? ` :${supervisorStatus.engine.port}` : ''}
              </span>
              {renderStepBadge(engDone, engStatus === 'failed_circuit_open')}
            </span>
          </div>
          <div
            className="ws-mini-card"
            style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontFamily: 'var(--font-mono)', fontSize: '12px' }}
          >
            <span>{t.bootStepBridge}</span>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '6px' }}>
              <span>{engDone ? 'CONNECTING' : 'WAITING'}</span>
              {renderStepBadge(false, false)}
            </span>
          </div>
        </div>

        {hasFailure && (
          <div
            role="alert"
            style={{
              padding: '10px 12px',
              borderRadius: 'var(--radius-sm)',
              border: '1px solid var(--color-loss-border)',
              background: 'var(--color-loss-bg)',
              color: 'var(--color-loss)',
              fontSize: '12px',
              fontFamily: 'var(--font-mono)',
              wordBreak: 'break-word',
            }}
          >
            {errMsg || 'Engine local startup failed. Check launcher logs for details.'}
          </div>
        )}

        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px' }}>
          {hasFailure && (
            <button
              type="button"
              className="ws-btn-primary"
              disabled={retrying}
              onClick={onRetry}
            >
              <RefreshCw size={13} />
              <span>{retrying ? '...' : t.bootRetryBtn}</span>
            </button>
          )}
          <button type="button" className="ws-btn-subtle" onClick={onOpenLogs}>
            <FolderOpen size={13} />
            <span>{t.bootLogsBtn}</span>
          </button>
          <button type="button" className="ws-btn-subtle" onClick={onOpenAddNode}>
            <Server size={13} />
            <span>{t.bootRemoteBtn}</span>
          </button>
        </div>
      </section>
    </main>
  );
};
