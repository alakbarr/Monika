import React, { useEffect, useState } from 'react';
import { Clock, KeyRound, Moon, Shield, Sun, Volume2 } from 'lucide-react';
import { sounds, type SoundCueType, type SoundSettings } from '../../../lib/soundEffects';
import { useDashboardStore } from '../../../store/dashboardStore';
import { useOptionalSettingsConfig } from '../config/settingsConfigHook';
import { SettingsSectionRenderer } from '../config/SettingsSectionRenderer';
import { APP_IDENTITY_SECTION } from '../config/settingsFieldCatalog';

interface AppPreferencesTabProps {
  onOpenAuthModal?: () => void;
}

export const AppPreferencesTab: React.FC<AppPreferencesTabProps> = ({ onOpenAuthModal }) => {
  const {
    theme,
    setTheme,
    timeZoneDisplay,
    setTimeZoneDisplay,
    userRole,
    authenticatedRole,
    safeMode,
    enterSafeMode,
    elevateFromSafeMode,
  } = useDashboardStore();
  const cfgCtx = useOptionalSettingsConfig();

  const [audio, setAudio] = useState<SoundSettings>(() => sounds.getSettings());
  const [elevateSecret, setElevateSecret] = useState('');
  const [elevateMode, setElevateMode] = useState<'token' | 'pin'>('token');
  const [roleBusy, setRoleBusy] = useState(false);
  const [roleFeedback, setRoleFeedback] = useState<{ type: 'ok' | 'err'; msg: string } | null>(null);
  const [highlightedFieldId, setHighlightedFieldId] = useState<string | null>(null);

  useEffect(() => sounds.subscribe(setAudio), []);

  useEffect(() => {
    if (!cfgCtx?.focusTarget || cfgCtx.focusTarget.tab !== 'settings_app') return;
    if (cfgCtx.focusTarget.fieldId) {
      setHighlightedFieldId(cfgCtx.focusTarget.fieldId);
      const timer = window.setTimeout(() => setHighlightedFieldId(null), 2600);
      cfgCtx.clearFocusTarget();
      return () => window.clearTimeout(timer);
    }
    cfgCtx.clearFocusTarget();
  }, [cfgCtx]);

  const currentRole = userRole || 'viewer';
  const underlyingRole = authenticatedRole || currentRole;
  const canDowngradeToOperator = underlyingRole === 'admin' && currentRole === 'admin';
  const canDowngradeToViewer = (underlyingRole === 'admin' || underlyingRole === 'operator') && currentRole !== 'viewer';

  const handleDowngrade = async (target: 'operator' | 'viewer') => {
    setRoleBusy(true);
    setRoleFeedback(null);
    try {
      await enterSafeMode(target);
      sounds.playClick('toggle');
      setRoleFeedback({
        type: 'ok',
        msg: `Safe Mode active: role downgraded to ${target.toUpperCase()}. Emergency Kill & Pause remain accessible.`,
      });
    } catch (err) {
      setRoleFeedback({ type: 'err', msg: err instanceof Error ? err.message : 'Failed to enter Safe Mode.' });
    } finally {
      setRoleBusy(false);
    }
  };

  const handleElevate = async (e: React.FormEvent) => {
    e.preventDefault();
    const secret = elevateSecret.trim();
    if (!secret) {
      setRoleFeedback({ type: 'err', msg: 'Enter your Admin Token or Elevation PIN to restore Admin privileges.' });
      return;
    }
    setRoleBusy(true);
    setRoleFeedback(null);
    try {
      await elevateFromSafeMode(elevateMode === 'pin' ? { pin: secret } : { token: secret });
      setElevateSecret('');
      sounds.playTradeChime();
      setRoleFeedback({ type: 'ok', msg: 'Admin session restored.' });
    } catch (err) {
      setRoleFeedback({ type: 'err', msg: err instanceof Error ? err.message : 'Elevation denied.' });
    } finally {
      setRoleBusy(false);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))', gap: '16px' }}>
        <div className="ws-surface">
          <div className="ws-section-head">
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <Sun size={14} color="var(--color-warn)" />
              <span className="ws-section-title">APPEARANCE &amp; TIMEZONE</span>
            </div>
          </div>

          <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
            <div style={{ display: 'flex', gap: '10px', flexWrap: 'wrap' }}>
              <button
                type="button"
                className={`ws-theme-card ${theme === 'light' ? 'ws-theme-card--active' : ''}`}
                onClick={() => {
                  setTheme('light');
                  sounds.playClick('toggle');
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                  <Sun size={15} color="var(--color-warn)" />
                  <span style={{ width: '28px', height: '16px', borderRadius: '4px', background: '#faf8f5', border: '1px solid #d9d3c7' }} />
                </div>
                <div style={{ fontSize: '12.5px', fontWeight: 700, color: 'var(--color-ink)' }}>ALABASTER LIGHT</div>
                <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Warm Swiss paper editorial surface</div>
              </button>

              <button
                type="button"
                className={`ws-theme-card ${theme === 'dark' ? 'ws-theme-card--active' : ''}`}
                onClick={() => {
                  setTheme('dark');
                  sounds.playClick('toggle');
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                  <Moon size={15} color="var(--color-ink-muted)" />
                  <span style={{ width: '28px', height: '16px', borderRadius: '4px', background: '#14161a', border: '1px solid #2c303a' }} />
                </div>
                <div style={{ fontSize: '12.5px', fontWeight: 700, color: 'var(--color-ink)' }}>GRAPHITE DARK</div>
                <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Low-glare institutional dark desk</div>
              </button>
            </div>

            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px', flexWrap: 'wrap', paddingTop: '8px', borderTop: '1px solid var(--color-rule-soft)' }}>
              <div>
                <div style={{ fontSize: '12.5px', fontWeight: 600, color: 'var(--color-ink)', display: 'inline-flex', alignItems: 'center', gap: '6px' }}>
                  <Clock size={14} color="var(--color-ink-muted)" /> Ledger Clock Display
                </div>
                <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Switch timestamp readouts between UTC and your browser timezone</div>
              </div>
              <div className="ws-seg-group">
                {(['UTC', 'LOCAL'] as const).map((tz) => (
                  <button
                    key={tz}
                    type="button"
                    className={`ws-seg-btn ${timeZoneDisplay === tz ? 'ws-seg-btn--active' : ''}`}
                    onClick={() => {
                      setTimeZoneDisplay(tz);
                      sounds.playClick('toggle');
                    }}
                  >
                    {tz}
                  </button>
                ))}
              </div>
            </div>
          </div>
        </div>

        <div className="ws-surface">
          <div className="ws-section-head">
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <Volume2 size={14} color="var(--color-warn)" />
              <span className="ws-section-title">TACTILE AUDIO ENGINE</span>
            </div>
            <button
              type="button"
              className={audio.muted ? 'ws-btn-subtle' : 'ws-btn-primary'}
              onClick={() => sounds.toggleMute()}
              style={{ minHeight: '26px', padding: '2px 10px', fontSize: '11px' }}
            >
              {audio.muted ? 'MUTED' : 'ACTIVE'}
            </button>
          </div>

          <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
            <label style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '12px', fontSize: '12px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink)' }}>
              <span>Volume ({Math.round(audio.volume * 100)}%)</span>
              <input
                aria-label="Master sound volume"
                type="range"
                min={0}
                max={100}
                value={Math.round(audio.volume * 100)}
                onChange={(e) => sounds.setVolume(Number(e.target.value) / 100)}
                style={{ flex: 1, maxWidth: '200px' }}
              />
            </label>

            <div style={{ display: 'flex', gap: '14px', flexWrap: 'wrap' }}>
              {(['click', 'alert', 'trade'] as SoundCueType[]).map((cue) => (
                <label key={cue} className="ws-switch" style={{ fontSize: '11.5px', fontFamily: 'var(--font-mono)' }}>
                  <input
                    type="checkbox"
                    checked={audio.cues[cue]}
                    onChange={(e) => sounds.setCueEnabled(cue, e.target.checked)}
                  />
                  <span className="ws-switch-track" aria-hidden="true" />
                  <span>{cue.toUpperCase()} CUE</span>
                </label>
              ))}
            </div>

            <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap', paddingTop: '6px', borderTop: '1px solid var(--color-rule-soft)' }}>
              <button type="button" className="ws-btn-subtle" onClick={() => sounds.playClick('bell')}>TEST CLICK</button>
              <button type="button" className="ws-btn-subtle" onClick={() => sounds.playAlert()}>TEST ALERT</button>
              <button type="button" className="ws-btn-subtle" onClick={() => sounds.playTradeChime()}>TEST CHIME</button>
            </div>
          </div>
        </div>
      </div>

      {/* Session Access & Safe Mode */}
      <div className="ws-surface">
        <div className="ws-section-head">
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <Shield size={14} color="var(--color-warn)" />
            <span className="ws-section-title">SESSION ACCESS &amp; SAFE MODE</span>
          </div>
          <div className="ws-toolbar-group">
            <span className={`ws-pill ${safeMode ? 'ws-pill--warn' : 'ws-pill--gain'}`} style={{ fontFamily: 'var(--font-mono)' }}>
              EFFECTIVE: {currentRole.toUpperCase()}
            </span>
            <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>
              AUTH: {underlyingRole.toUpperCase()}
            </span>
          </div>
        </div>

        <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
          <p style={{ margin: 0, fontSize: '12px', color: 'var(--color-ink-muted)', lineHeight: 1.5 }}>
            Temporarily step this browser session down to Operator or Read-Only Viewer to prevent accidental edits. Your Emergency Kill &amp; Pause safety controls always stay active; restoring Admin requires your Admin Token or Elevation PIN.
          </p>

          <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
            {onOpenAuthModal && (
              <button type="button" className="ws-btn-subtle" onClick={onOpenAuthModal}>
                <KeyRound size={12} /> CONFIGURE API KEY
              </button>
            )}
            {canDowngradeToOperator && (
              <button type="button" className="ws-btn-subtle" disabled={roleBusy} onClick={() => void handleDowngrade('operator')}>
                SWITCH TO OPERATOR SAFE MODE
              </button>
            )}
            {canDowngradeToViewer && (
              <button type="button" className="ws-btn-subtle" disabled={roleBusy} onClick={() => void handleDowngrade('viewer')}>
                SWITCH TO READ-ONLY VIEWER SAFE MODE
              </button>
            )}
          </div>

          {safeMode && underlyingRole === 'admin' && (
            <form onSubmit={handleElevate} style={{ display: 'flex', gap: '8px', alignItems: 'center', flexWrap: 'wrap', paddingTop: '10px', borderTop: '1px solid var(--color-rule-soft)' }}>
              <select
                aria-label="Elevation method"
                value={elevateMode}
                onChange={(e) => setElevateMode(e.target.value as 'token' | 'pin')}
                className="ws-field-control"
                style={{ fontFamily: 'var(--font-mono)' }}
              >
                <option value="token">Admin Token</option>
                <option value="pin">Elevation PIN</option>
              </select>
              <input
                aria-label="Admin token or elevation PIN"
                type="password"
                autoComplete="off"
                placeholder={elevateMode === 'pin' ? 'Enter PIN' : 'Paste Admin Token'}
                value={elevateSecret}
                onChange={(e) => setElevateSecret(e.target.value)}
                className="ws-field-control"
                style={{ minWidth: '220px', fontFamily: 'var(--font-mono)' }}
              />
              <button type="submit" className="ws-btn-primary" disabled={roleBusy}>
                ELEVATE TO ADMIN
              </button>
            </form>
          )}

          {roleFeedback && (
            <div
              role="status"
              style={{
                padding: '8px 12px',
                borderRadius: '8px',
                fontSize: '12px',
                fontFamily: 'var(--font-mono)',
                background: roleFeedback.type === 'ok' ? 'var(--color-gain-bg)' : 'var(--color-loss-bg)',
                border: `1px solid ${roleFeedback.type === 'ok' ? 'var(--color-gain-border)' : 'var(--color-loss-border)'}`,
                color: roleFeedback.type === 'ok' ? 'var(--color-gain)' : 'var(--color-loss)',
              }}
            >
              {roleFeedback.msg}
            </div>
          )}
        </div>
      </div>

      {/* Workspace Identity & CLI Theme from settings.yaml */}
      {cfgCtx && (
        <div className="ws-surface">
          <div className="ws-section-body" style={{ padding: '20px 22px' }}>
            <SettingsSectionRenderer
              section={APP_IDENTITY_SECTION}
              isAdmin={cfgCtx.isAdmin}
              getFieldValue={cfgCtx.getFieldValue}
              updateField={cfgCtx.updateField}
              dirtyPathSet={cfgCtx.dirtyPathSet}
              validationErrors={cfgCtx.validationErrors}
              highlightedFieldId={highlightedFieldId}
            />
          </div>
        </div>
      )}
    </div>
  );
};
