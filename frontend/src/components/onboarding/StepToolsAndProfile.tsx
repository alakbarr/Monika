import React, { useState } from 'react';
import { Bell, CheckCircle2, Shield } from 'lucide-react';
import { api } from '../../lib/api';
import { COPY, useLocale } from '../../lib/i18nCopy';

interface StepToolsAndProfileProps {
  profileReady: boolean;
  telegramReady: boolean;
  onRefreshStatus: () => Promise<void>;
}

const PRESETS = [
  { id: 'conservative' as const, label: 'Conservative', riskPct: 0.5, summary: '0.5% / trade · Max 3 positions' },
  { id: 'balanced' as const, label: 'Balanced', riskPct: 1.0, summary: '1.0% / trade · Max 5 positions' },
  { id: 'growth' as const, label: 'Growth', riskPct: 2.0, summary: '2.0% / trade · Max 6 positions' },
];

export const StepToolsAndProfile: React.FC<StepToolsAndProfileProps> = ({
  profileReady,
  telegramReady,
  onRefreshStatus,
}) => {
  const [locale] = useLocale();
  const t = COPY[locale];

  const [preset, setPreset] = useState<'conservative' | 'balanced' | 'growth'>('balanced');
  const [riskPct, setRiskPct] = useState<number>(1.0);
  const [tradingStyle, setTradingStyle] = useState('swing_smc');
  const [notes, setNotes] = useState('');
  const [profileBusy, setProfileBusy] = useState(false);
  const [profileMsg, setProfileMsg] = useState<{ ok: boolean; msg: string } | null>(null);

  const [botToken, setBotToken] = useState('');
  const [chatId, setChatId] = useState('');
  const [tgBusy, setTgBusy] = useState(false);
  const [tgMsg, setTgMsg] = useState<{ ok: boolean; msg: string } | null>(null);

  const handleSelectPreset = (id: 'conservative' | 'balanced' | 'growth', pct: number) => {
    setPreset(id);
    setRiskPct(pct);
  };

  const handleSaveProfile = async (e: React.FormEvent) => {
    e.preventDefault();
    setProfileBusy(true);
    setProfileMsg(null);
    try {
      const res = await api.saveTraderProfile({
        risk_preset: preset,
        risk_per_trade_pct: riskPct,
        trading_style: tradingStyle.trim() || 'swing_smc',
        notes: notes.trim(),
      });
      setProfileMsg({ ok: true, msg: res.message || 'Trader profile saved.' });
      await onRefreshStatus();
    } catch (err) {
      setProfileMsg({ ok: false, msg: err instanceof Error ? err.message : 'Failed to save trader profile.' });
    } finally {
      setProfileBusy(false);
    }
  };

  const handleProbeTelegram = async () => {
    if (!botToken.trim() || !chatId.trim()) {
      setTgMsg({ ok: false, msg: 'Bot token and admin chat ID are required.' });
      return;
    }
    setTgBusy(true);
    setTgMsg(null);
    try {
      const res = await api.probeTelegram({
        bot_token: botToken.trim(),
        admin_chat_id: chatId.trim(),
        save: true,
      });
      setTgMsg({
        ok: Boolean(res.ok),
        msg: `${res.message || 'Telegram checked'} (${Math.round(res.latency_ms ?? 0)} ms)`,
      });
      if (res.ok) {
        setBotToken('');
        await onRefreshStatus();
      }
    } catch (err) {
      setTgMsg({ ok: false, msg: err instanceof Error ? err.message : 'Telegram probe failed.' });
    } finally {
      setTgBusy(false);
    }
  };

  return (
    <section className="ws-surface" aria-label={t.step4Title}>
      <div className="ws-section-head">
        <div className="ws-toolbar-group">
          <Shield size={15} color="var(--color-gain)" />
          <span className="ws-section-title">{t.step4Title.toUpperCase()}</span>
        </div>
        <div className="ws-toolbar-group">
          <span className={`ws-pill ${profileReady ? 'ws-pill--gain' : 'ws-pill--warn'}`}>
            {profileReady ? 'PROFILE SAVED' : 'PROFILE DEFAULT'}
          </span>
          <span className={`ws-pill ${telegramReady ? 'ws-pill--gain' : 'ws-pill'}`}>
            {telegramReady ? 'TELEGRAM READY' : 'TELEGRAM OPTIONAL'}
          </span>
        </div>
      </div>

      <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
        <p style={{ margin: 0, fontSize: '13px', color: 'var(--color-ink-secondary)', lineHeight: 1.5 }}>
          {t.step4Desc}
        </p>

        <form onSubmit={(e) => void handleSaveProfile(e)} style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))', gap: '10px' }}>
            {PRESETS.map((item) => {
              const active = preset === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  aria-pressed={active}
                  onClick={() => handleSelectPreset(item.id, item.riskPct)}
                  className={`ws-theme-card ${active ? 'ws-theme-card--active' : ''}`}
                >
                  <div style={{ fontWeight: 700, fontSize: '12.5px', color: 'var(--color-ink)' }}>{item.label}</div>
                  <div style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                    {item.summary}
                  </div>
                </button>
              );
            })}
          </div>

          <label style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '12px', fontSize: '12px', fontFamily: 'var(--font-mono)' }}>
            <span>Risk Per Trade: {riskPct.toFixed(2)}% (RiskGate hard cap 5.0%)</span>
            <input
              aria-label="Risk Per Trade Percent"
              type="range"
              min={0.25}
              max={5.0}
              step={0.25}
              value={riskPct}
              onChange={(e) => setRiskPct(Number(e.target.value))}
              style={{ flex: 1, maxWidth: '220px' }}
            />
          </label>

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: '10px' }}>
            <label style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
              <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>TRADING STYLE</span>
              <input
                aria-label="Trading Style"
                type="text"
                className="ws-input"
                value={tradingStyle}
                onChange={(e) => setTradingStyle(e.target.value)}
              />
            </label>
            <label style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
              <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>TRADING SOUL NOTES (OPTIONAL)</span>
              <input
                aria-label="Trading Soul Notes"
                type="text"
                className="ws-input"
                placeholder="Avoid news spikes, focus London/NY overlap"
                value={notes}
                onChange={(e) => setNotes(e.target.value)}
              />
            </label>
          </div>

          <div>
            <button type="submit" className="ws-btn-primary" disabled={profileBusy}>
              <span>{profileBusy ? 'Saving...' : t.step4SaveBtn}</span>
            </button>
          </div>

          {profileMsg && (
            <div
              role={profileMsg.ok ? 'status' : 'alert'}
              style={{
                fontSize: '12px',
                fontFamily: 'var(--font-mono)',
                color: profileMsg.ok ? 'var(--color-gain)' : 'var(--color-loss)',
                display: 'flex',
                alignItems: 'center',
                gap: '6px',
              }}
            >
              {profileMsg.ok && <CheckCircle2 size={14} />}
              <span>{profileMsg.msg}</span>
            </div>
          )}
        </form>

        <div style={{ paddingTop: '12px', borderTop: '1px solid var(--color-rule-soft)', display: 'flex', flexDirection: 'column', gap: '10px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '12px', fontWeight: 600 }}>
            <Bell size={13} color="var(--color-warn)" />
            <span>Telegram Alerts &amp; Approvals (Optional, $0)</span>
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: '10px' }}>
            <input
              aria-label="Telegram Bot Token"
              type="password"
              className="ws-input"
              placeholder="123456:ABC-DEF..."
              value={botToken}
              onChange={(e) => setBotToken(e.target.value)}
            />
            <input
              aria-label="Telegram Admin Chat ID"
              type="text"
              className="ws-input"
              placeholder="987654321"
              value={chatId}
              onChange={(e) => setChatId(e.target.value)}
            />
          </div>
          <div>
            <button type="button" className="ws-btn-subtle" disabled={tgBusy} onClick={() => void handleProbeTelegram()}>
              <span>{tgBusy ? 'Probing...' : t.step4TgBtn}</span>
            </button>
          </div>
          {tgMsg && (
            <div
              role={tgMsg.ok ? 'status' : 'alert'}
              style={{
                fontSize: '12px',
                fontFamily: 'var(--font-mono)',
                color: tgMsg.ok ? 'var(--color-gain)' : 'var(--color-loss)',
              }}
            >
              {tgMsg.msg}
            </div>
          )}
        </div>
      </div>
    </section>
  );
};
