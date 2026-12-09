import React, { useRef, useState } from 'react';
import { OctagonAlert, Pause, Play } from 'lucide-react';
import { api } from '../../lib/api';
import { COPY, useLocale } from '../../lib/i18nCopy';
import { useDashboardStore } from '../../store/dashboardStore';

const SLIDE_TRIGGER_THRESHOLD = 92;

export const MobileEmergencyKillCard: React.FC = () => {
  const [locale] = useLocale();
  const t = COPY[locale];
  const { overview, riskState, fetchAll } = useDashboardStore();

  const [slideValue, setSlideValue] = useState(0);
  const [busy, setBusy] = useState(false);
  const [statusMsg, setStatusMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const triggeredRef = useRef(false);

  const isKilled = Boolean(overview?.kill_switch || overview?.agent_status === 'halted');
  const isPaused = Boolean(isKilled || overview?.trading_paused || riskState?.trading_paused);

  const executeKill = async () => {
    if (triggeredRef.current || busy) return;
    triggeredRef.current = true;
    setBusy(true);
    setStatusMsg(null);
    try {
      await api.ensureLocalSession();
      await api.emergencyKill();
      await fetchAll();
      setStatusMsg({ ok: true, text: t.mobileKillDone });
    } catch (err) {
      setStatusMsg({ ok: false, text: err instanceof Error ? err.message : 'Emergency kill failed.' });
    } finally {
      setBusy(false);
      setSlideValue(0);
      triggeredRef.current = false;
    }
  };

  const handleSlideChange = (rawVal: number) => {
    setSlideValue(rawVal);
    if (rawVal >= SLIDE_TRIGGER_THRESHOLD) {
      void executeKill();
    }
  };

  const handleSlideRelease = () => {
    if (slideValue < SLIDE_TRIGGER_THRESHOLD) {
      setSlideValue(0);
    }
  };

  const handlePauseOrResume = async (action: 'pause' | 'resume') => {
    setBusy(true);
    setStatusMsg(null);
    try {
      await api.ensureLocalSession();
      if (action === 'pause') {
        await api.pauseTrading();
        setStatusMsg({ ok: true, text: 'Trading paused.' });
      } else {
        await api.resumeTrading();
        setStatusMsg({ ok: true, text: 'Trading resumed.' });
      }
      await fetchAll();
    } catch (err) {
      setStatusMsg({ ok: false, text: err instanceof Error ? err.message : `Unable to ${action} trading.` });
    } finally {
      setBusy(false);
    }
  };

  return (
    <section
      className="ws-surface"
      aria-label="Emergency Kill Control"
      style={{ borderColor: 'var(--color-loss-border)' }}
    >
      <div className="ws-section-head">
        <div className="ws-toolbar-group">
          <OctagonAlert size={15} color="var(--color-loss)" />
          <span className="ws-section-title" style={{ color: 'var(--color-loss)' }}>
            EMERGENCY KILL-SWITCH
          </span>
        </div>
        <span className={`ws-pill ${isKilled ? 'ws-pill--loss' : isPaused ? 'ws-pill--warn' : 'ws-pill--gain'}`}>
          {isKilled ? 'HALTED' : isPaused ? 'PAUSED' : 'ARMED'}
        </span>
      </div>

      <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
        <div
          style={{
            padding: '12px',
            borderRadius: 'var(--radius-sm)',
            border: '1px solid var(--color-loss-border)',
            background: 'var(--color-loss-bg)',
            display: 'flex',
            flexDirection: 'column',
            gap: '8px',
          }}
        >
          <label
            htmlFor="mobile-slide-to-kill"
            style={{
              fontSize: '12px',
              fontFamily: 'var(--font-mono)',
              fontWeight: 700,
              color: 'var(--color-loss)',
              display: 'flex',
              justifyContent: 'space-between',
            }}
          >
            <span>{t.mobileSlideKillLabel}</span>
            <span>{slideValue}%</span>
          </label>
          <input
            id="mobile-slide-to-kill"
            aria-label="Slide to Emergency Kill"
            type="range"
            min={0}
            max={100}
            value={slideValue}
            disabled={busy}
            onChange={(e) => handleSlideChange(Number(e.target.value))}
            onPointerUp={handleSlideRelease}
            onMouseUp={handleSlideRelease}
            onTouchEnd={handleSlideRelease}
            style={{
              width: '100%',
              minHeight: '44px',
              accentColor: 'var(--color-loss)',
              cursor: 'pointer',
            }}
          />
        </div>

        <div style={{ display: 'flex', gap: '8px' }}>
          {!isPaused ? (
            <button
              type="button"
              className="ws-btn-subtle"
              style={{ flex: 1, minHeight: '46px', justifyContent: 'center' }}
              disabled={busy}
              onClick={() => void handlePauseOrResume('pause')}
            >
              <Pause size={14} />
              <span>Pause Trading</span>
            </button>
          ) : (
            <button
              type="button"
              className="ws-btn-primary"
              style={{ flex: 1, minHeight: '46px', justifyContent: 'center' }}
              disabled={busy}
              onClick={() => void handlePauseOrResume('resume')}
            >
              <Play size={14} />
              <span>Resume Trading</span>
            </button>
          )}
        </div>

        {statusMsg && (
          <div
            role={statusMsg.ok ? 'status' : 'alert'}
            style={{
              fontSize: '12px',
              fontFamily: 'var(--font-mono)',
              color: statusMsg.ok ? 'var(--color-gain)' : 'var(--color-loss)',
            }}
          >
            {statusMsg.text}
          </div>
        )}
      </div>
    </section>
  );
};
