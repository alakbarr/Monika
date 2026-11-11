import React, { useEffect, useState, useCallback } from 'react';
import { MonikaInfiniteIcon } from './MonikaInfiniteIcon';

interface BootSequenceProps {
  onComplete?: () => void;
}

export const BootSequence: React.FC<BootSequenceProps> = ({ onComplete }) => {
  const [booting, setBooting] = useState<boolean>(() => {
    if (
      typeof window !== 'undefined' &&
      (window.location.search.includes('tab=') || window.location.search.includes('noboot=1'))
    ) {
      return false;
    }
    if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      return false;
    }
    const booted =
      sessionStorage.getItem('monika_boot_seen') ||
      sessionStorage.getItem('monika_retro_booted') ||
      sessionStorage.getItem('monika_booted');
    return !booted;
  });

  const dismiss = useCallback(() => {
    try {
      sessionStorage.setItem('monika_boot_seen', 'true');
      sessionStorage.setItem('monika_retro_booted', 'true');
    } catch {
      // storage unavailable
    }
    setBooting(false);
    onComplete?.();
  }, [onComplete]);

  useEffect(() => {
    if (!booting) {
      onComplete?.();
      return;
    }
    // UX-084: Shortened default duration to 150ms for instant perceived performance
    const timer = setTimeout(dismiss, 150);

    const handleKeyDown = (e: KeyboardEvent) => {
      if (['Escape', ' ', 'Enter'].includes(e.key)) {
        e.preventDefault();
        dismiss();
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => {
      clearTimeout(timer);
      window.removeEventListener('keydown', handleKeyDown);
    };
  }, [booting, dismiss, onComplete]);

  if (!booting) return null;

  return (
    <div
      role="status"
      aria-label="Booting Monika Autonomous Desk"
      onClick={dismiss}
      style={{
        position: 'fixed',
        inset: 0,
        zIndex: 99999,
        background: 'var(--color-canvas)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        fontFamily: 'var(--font-mono)',
        cursor: 'pointer',
      }}
    >
      <div
        style={{
          display: 'flex',
          flexDirection: 'column',
          alignItems: 'center',
          gap: '14px',
          padding: '32px',
        }}
      >
        <MonikaInfiniteIcon size={32} />
        <div
          style={{
            fontFamily: 'var(--font-editorial)',
            fontSize: 'var(--text-display-sm)',
            color: 'var(--color-ink)',
            letterSpacing: '-0.02em',
          }}
        >
          Monika Autonomous Desk
        </div>
        <div
          style={{
            fontSize: '11px',
            color: 'var(--color-ink-muted)',
            textTransform: 'uppercase',
            letterSpacing: '0.12em',
          }}
        >
          Synchronizing Quantitative Telemetry…
        </div>
        <div
          style={{
            fontSize: '11px',
            color: 'var(--color-ink-muted)',
            opacity: 0.6,
          }}
        >
          Press ESC or click to skip
        </div>
      </div>
    </div>
  );
};
