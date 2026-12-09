import React, { useEffect, useState } from 'react';
import { Compass, X } from 'lucide-react';
import { COPY, useLocale } from '../../lib/i18nCopy';

interface SpotlightTourProps {
  isOpen: boolean;
  onComplete: () => void;
}

const TOUR_STOPS = {
  id: [
    {
      title: 'Mode Paper vs Live',
      body: 'Pil hijau/kuning di header selalu menunjukkan mode PAPER (simulasi aman) atau LIVE. Paper Graduation Gate 50 trade tetap terkunci sampai terpenuhi.',
    },
    {
      title: 'Node Switcher (PC Lokal & VPS)',
      body: 'Berpindah antar instance Monika (PC Rumah dan VPS 24/7) dengan 1 klik serta sinkronkan strategi aman lewat allowlist.',
    },
    {
      title: 'Emergency Halt (Kill-Switch)',
      body: 'Tombol merah di pojok kanan atas menutup posisi terbuka dan mengunci RiskGate seketika dalam kondisi darurat.',
    },
    {
      title: '7 Workspace Desk',
      body: 'Gunakan dock bawah atau shortcut angka 1–7 untuk berpindah antara Chat AI, Brief, Terminal Chart, Performance, Lab, Settings, dan System.',
    },
  ],
  en: [
    {
      title: 'Paper vs Live Mode Pill',
      body: 'The header badge always indicates PAPER (safe simulation) or LIVE execution. The 50-trade Graduation Gate remains enforced.',
    },
    {
      title: 'Node Switcher (Local PC & VPS)',
      body: 'Switch between your local desktop engine and 24/7 VPS in one click and sync allowlisted strategies safely.',
    },
    {
      title: 'Emergency Halt (Kill-Switch)',
      body: 'The red top-right button stays reachable at all times to flatten positions and latch RiskGate immediately.',
    },
    {
      title: '7 Desk Workspaces',
      body: 'Use the bottom dock or keys 1–7 to switch across Chat AI, Brief & Data, Terminal, Performance, Lab, Settings, and System.',
    },
  ],
};

export const SpotlightTour: React.FC<SpotlightTourProps> = ({ isOpen, onComplete }) => {
  const [locale] = useLocale();
  const t = COPY[locale];
  const stops = TOUR_STOPS[locale];
  const [stepIndex, setStepIndex] = useState(0);

  useEffect(() => {
    if (!isOpen) {
      setStepIndex(0);
      return;
    }
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        onComplete();
      }
    };
    window.addEventListener('keydown', handleKey);
    return () => window.removeEventListener('keydown', handleKey);
  }, [isOpen, onComplete]);

  if (!isOpen) return null;

  const current = stops[stepIndex];
  const isLast = stepIndex >= stops.length - 1;

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Monika Guided Spotlight Tour"
      className="swiss-modal-scrim retro-modal-scrim"
      style={{ zIndex: 10050, padding: '16px' }}
    >
      <div
        className="ws-surface"
        style={{
          width: '100%',
          maxWidth: '440px',
          background: 'var(--color-canvas)',
          border: '1px solid var(--color-rule-strong)',
        }}
      >
        <div className="ws-section-head">
          <div className="ws-toolbar-group">
            <Compass size={15} color="var(--color-info)" />
            <span className="ws-section-title">
              SPOTLIGHT TOUR · {stepIndex + 1}/{stops.length}
            </span>
          </div>
          <button
            type="button"
            aria-label="Close Spotlight Tour"
            className="ws-icon-btn"
            onClick={onComplete}
          >
            <X size={14} />
          </button>
        </div>

        <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
          <h3 style={{ margin: 0, fontSize: '16px', fontFamily: 'var(--font-sans)', color: 'var(--color-ink)' }}>
            {current.title}
          </h3>
          <p style={{ margin: 0, fontSize: '13px', lineHeight: 1.55, color: 'var(--color-ink-secondary)' }}>
            {current.body}
          </p>

          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: '6px' }}>
            <button type="button" className="ws-btn-subtle" onClick={onComplete}>
              {t.tourSkip}
            </button>
            <button
              type="button"
              className="ws-btn-primary"
              onClick={() => {
                if (isLast) {
                  onComplete();
                } else {
                  setStepIndex((idx) => idx + 1);
                }
              }}
            >
              {isLast ? t.tourDone : t.tourNext}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};
