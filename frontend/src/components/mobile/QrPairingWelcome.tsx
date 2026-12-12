import React from 'react';
import { Globe, QrCode, ShieldCheck } from 'lucide-react';
import { COPY, useLocale } from '../../lib/i18nCopy';
import { MonikaInfiniteIcon } from '../ui/MonikaInfiniteIcon';

interface QrPairingWelcomeProps {
  onOpenAddNode: () => void;
}

export const QrPairingWelcome: React.FC<QrPairingWelcomeProps> = ({ onOpenAddNode }) => {
  const [locale, setLocale] = useLocale();
  const t = COPY[locale];

  return (
    <main
      role="main"
      style={{
        minHeight: '100vh',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding:
          'calc(24px + env(safe-area-inset-top, 0px)) 16px calc(24px + env(safe-area-inset-bottom, 0px)) 16px',
        background: 'var(--color-canvas)',
      }}
    >
      <section
        className="ws-surface"
        aria-label={t.qrWelcomeTitle}
        style={{
          width: '100%',
          maxWidth: '420px',
          padding: '24px',
          display: 'flex',
          flexDirection: 'column',
          gap: '16px',
          textAlign: 'center',
        }}
      >
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <span className="ws-pill ws-pill--gain">
            <ShieldCheck size={12} /> 0-NODE IDLE
          </span>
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

        <div style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', gap: '8px', marginTop: '4px' }}>
          <MonikaInfiniteIcon size={24} />
          <span style={{ fontFamily: 'var(--font-editorial)', fontSize: '26px', color: 'var(--color-ink)' }}>
            Monika
          </span>
        </div>

        <h1 style={{ margin: 0, fontSize: '19px', fontFamily: 'var(--font-sans)', color: 'var(--color-ink)' }}>
          {t.qrWelcomeTitle}
        </h1>
        <p style={{ margin: 0, fontSize: '13px', lineHeight: 1.55, color: 'var(--color-ink-secondary)' }}>
          {t.qrWelcomeDesc}
        </p>

        <button
          type="button"
          className="ws-btn-primary"
          style={{ width: '100%', minHeight: '48px', justifyContent: 'center', fontSize: '13px' }}
          onClick={onOpenAddNode}
        >
          <QrCode size={16} />
          <span>{t.qrWelcomeScanBtn}</span>
        </button>
      </section>
    </main>
  );
};
