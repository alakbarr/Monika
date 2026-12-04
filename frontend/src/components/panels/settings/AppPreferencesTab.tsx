import React, { useEffect, useState } from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import { TypewriterButton } from '../../ui/TypewriterButton';
import { sounds, type SoundCueType, type SoundSettings } from '../../../lib/soundEffects';
import { useDashboardStore } from '../../../store/dashboardStore';
import { Shield, Volume2, Sun, Clock, KeyRound } from 'lucide-react';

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

  const [audio, setAudio] = useState<SoundSettings>(() => sounds.getSettings());
  const [elevateSecret, setElevateSecret] = useState('');
  const [elevateMode, setElevateMode] = useState<'token' | 'pin'>('token');
  const [roleBusy, setRoleBusy] = useState(false);
  const [roleFeedback, setRoleFeedback] = useState<{ type: 'ok' | 'err'; msg: string } | null>(null);

  useEffect(() => sounds.subscribe(setAudio), []);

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
      setRoleFeedback({ type: 'ok', msg: `Safe Mode active: role downgraded to ${target.toUpperCase()}. Emergency Kill/Pause remain accessible.` });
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
      <Card
        header={
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', width: '100%' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px', fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 700 }}>
              <Shield size={15} color="var(--color-brass)" />
              <span>SAFE-MODE DOWNGADE-ONLY RBAC GOVERNANCE</span>
            </div>
            <div style={{ display: 'flex', gap: '6px' }}>
              <Badge variant={safeMode ? 'warn' : 'profit'}>EFFECTIVE: {currentRole.toUpperCase()}</Badge>
              <Badge variant="neutral">AUTH: {underlyingRole.toUpperCase()}</Badge>
            </div>
          </div>
        }
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
          <p style={{ margin: 0, fontSize: '12px', color: 'var(--color-ink-muted)' }}>
            Temporarily downgrade this browser session without losing your Emergency Kill or Pause Trading safety switches. Restoring Admin privileges requires server-side token or PIN verification.
          </p>

          <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
            {onOpenAuthModal && (
              <TypewriterButton size="sm" onClick={onOpenAuthModal}>
                <KeyRound size={12} /> CONFIGURE API KEY
              </TypewriterButton>
            )}
            {canDowngradeToOperator && (
              <TypewriterButton size="sm" disabled={roleBusy} onClick={() => handleDowngrade('operator')}>
                SWITCH TO OPERATOR SAFE MODE
              </TypewriterButton>
            )}
            {canDowngradeToViewer && (
              <TypewriterButton size="sm" disabled={roleBusy} onClick={() => handleDowngrade('viewer')}>
                SWITCH TO READ-ONLY VIEWER SAFE MODE
              </TypewriterButton>
            )}
          </div>

          {safeMode && underlyingRole === 'admin' && (
            <form onSubmit={handleElevate} style={{ display: 'flex', gap: '8px', alignItems: 'center', flexWrap: 'wrap', paddingTop: '8px', borderTop: '1px solid var(--color-rule)' }}>
              <select
                aria-label="Elevation method"
                value={elevateMode}
                onChange={(e) => setElevateMode(e.target.value as 'token' | 'pin')}
                style={{ padding: '6px 8px', fontFamily: 'var(--font-mono)', fontSize: '12px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)' }}
              >
                <option value="token">Admin Token</option>
                <option value="pin">Elevation PIN</option>
              </select>
              <input
                aria-label="Admin token or elevation PIN"
                type="password"
                placeholder={elevateMode === 'pin' ? 'Enter PIN' : 'Paste Admin Token'}
                value={elevateSecret}
                onChange={(e) => setElevateSecret(e.target.value)}
                style={{ minWidth: '220px', padding: '6px 10px', fontFamily: 'var(--font-mono)', fontSize: '12px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)' }}
              />
              <TypewriterButton type="submit" size="sm" variant="primary" disabled={roleBusy}>
                ELEVATE TO ADMIN
              </TypewriterButton>
            </form>
          )}

          {roleFeedback && (
            <div
              role="status"
              style={{
                fontSize: '12px',
                fontFamily: 'var(--font-mono)',
                color: roleFeedback.type === 'ok' ? 'var(--color-profit)' : 'var(--color-loss)',
              }}
            >
              {roleFeedback.msg}
            </div>
          )}
        </div>
      </Card>

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))', gap: '16px' }}>
        <Card
          header={
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px', fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 700 }}>
              <Sun size={15} color="var(--color-brass)" />
              <span>APPEARANCE &amp; TIMEZONE</span>
            </div>
          }
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <span style={{ fontSize: '13px', fontWeight: 600 }}>Theme Surface</span>
              <div style={{ display: 'flex', gap: '6px' }}>
                {(['light', 'dark'] as const).map((t) => (
                  <TypewriterButton
                    key={t}
                    size="sm"
                    variant={theme === t ? 'primary' : 'secondary'}
                    onClick={() => {
                      setTheme(t);
                      sounds.playClick('toggle');
                    }}
                  >
                    {t === 'light' ? 'ALABASTER LIGHT' : 'GRAPHITE DARK'}
                  </TypewriterButton>
                ))}
              </div>
            </div>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <span style={{ fontSize: '13px', fontWeight: 600, display: 'inline-flex', alignItems: 'center', gap: '6px' }}>
                <Clock size={14} /> Ledger Clock
              </span>
              <div style={{ display: 'flex', gap: '6px' }}>
                {(['UTC', 'LOCAL'] as const).map((tz) => (
                  <TypewriterButton
                    key={tz}
                    size="sm"
                    variant={timeZoneDisplay === tz ? 'primary' : 'secondary'}
                    onClick={() => {
                      setTimeZoneDisplay(tz);
                      sounds.playClick('toggle');
                    }}
                  >
                    {tz}
                  </TypewriterButton>
                ))}
              </div>
            </div>
          </div>
        </Card>

        <Card
          header={
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px', fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 700 }}>
              <Volume2 size={15} color="var(--color-brass)" />
              <span>TACTILE AUDIO ENGINE</span>
            </div>
          }
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <span style={{ fontSize: '13px', fontWeight: 600 }}>Master Audio</span>
              <TypewriterButton
                size="sm"
                variant={audio.muted ? 'secondary' : 'primary'}
                onClick={() => sounds.toggleMute()}
              >
                {audio.muted ? 'MUTED' : 'ACTIVE'}
              </TypewriterButton>
            </div>
            <label style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: '12px', fontFamily: 'var(--font-mono)' }}>
              <span>Volume ({Math.round(audio.volume * 100)}%)</span>
              <input
                aria-label="Master sound volume"
                type="range"
                min={0}
                max={100}
                value={Math.round(audio.volume * 100)}
                onChange={(e) => sounds.setVolume(Number(e.target.value) / 100)}
              />
            </label>
            <div style={{ display: 'flex', gap: '12px', flexWrap: 'wrap' }}>
              {(['click', 'alert', 'trade'] as SoundCueType[]).map((cue) => (
                <label key={cue} style={{ display: 'inline-flex', alignItems: 'center', gap: '6px', fontSize: '12px', fontFamily: 'var(--font-mono)', cursor: 'pointer' }}>
                  <input
                    type="checkbox"
                    checked={audio.cues[cue]}
                    onChange={(e) => sounds.setCueEnabled(cue, e.target.checked)}
                  />
                  {cue.toUpperCase()} CUE
                </label>
              ))}
            </div>
            <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap' }}>
              <TypewriterButton size="sm" onClick={() => sounds.playClick('bell')}>TEST CLICK</TypewriterButton>
              <TypewriterButton size="sm" onClick={() => sounds.playAlert()}>TEST ALERT</TypewriterButton>
              <TypewriterButton size="sm" onClick={() => sounds.playTradeChime()}>TEST CHIME</TypewriterButton>
            </div>
          </div>
        </Card>
      </div>
    </div>
  );
};
