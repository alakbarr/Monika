import React, { useCallback, useEffect, useState } from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import { TypewriterButton } from '../../ui/TypewriterButton';
import { api } from '../../../lib/api';
import { useDashboardStore } from '../../../store/dashboardStore';
import type { CookieSessionItem, CredentialEnvItem } from '../../../types/openapi';
import { Cookie, KeyRound, Trash2, Zap } from 'lucide-react';

export const CredentialVaultTab: React.FC = () => {
  const isAdmin = useDashboardStore((s) => s.userRole) === 'admin';
  const [envItems, setEnvItems] = useState<CredentialEnvItem[]>([]);
  const [envEdits, setEnvEdits] = useState<Record<string, string>>({});
  const [catFilter, setCatFilter] = useState('all');
  const [sessions, setSessions] = useState<CookieSessionItem[]>([]);
  const [twHealth, setTwHealth] = useState<Record<string, unknown>>({});
  const [cookieForm, setCookieForm] = useState({
    platform: 'twitter' as 'twitter' | 'tradingview',
    name: 'primary',
    cookiesText: '',
  });
  const [feedback, setFeedback] = useState<{ type: 'ok' | 'err'; msg: string } | null>(null);

  const loadVault = useCallback(async () => {
    if (!isAdmin) return;
    try {
      const [eRes, sRes] = await Promise.all([api.credentialEnvs(), api.cookieSessions()]);
      setEnvItems(eRes.items || []);
      setSessions(sRes.sessions || []);
      setTwHealth((sRes.twitter_health as Record<string, unknown>) || {});
    } catch (err) {
      setFeedback({ type: 'err', msg: err instanceof Error ? err.message : 'Failed loading Credential Vault.' });
    }
  }, [isAdmin]);

  useEffect(() => {
    loadVault();
  }, [loadVault]);

  if (!isAdmin) {
    return (
      <Card>
        <div style={{ fontSize: '13px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
          Credential &amp; Cookie Vault is restricted to authenticated Admin sessions (blocked during Operator/Viewer Safe Mode).
        </div>
      </Card>
    );
  }

  const handleSaveEnvs = async (e: React.FormEvent) => {
    e.preventDefault();
    const entries: Record<string, string> = {};
    for (const [k, v] of Object.entries(envEdits)) {
      if (v.trim()) entries[k] = v.trim();
    }
    if (!Object.keys(entries).length) return;
    setFeedback(null);
    try {
      const res = await api.updateCredentialEnvs(entries);
      setEnvEdits({});
      setFeedback({ type: 'ok', msg: res.message || 'Credentials updated.' });
      await loadVault();
    } catch (err) {
      setFeedback({ type: 'err', msg: err instanceof Error ? err.message : 'Failed saving credentials.' });
    }
  };

  const handleDeleteEnv = async (key: string) => {
    setFeedback(null);
    try {
      const res = await api.deleteCredentialEnv(key);
      setFeedback({ type: 'ok', msg: res.message || `Removed ${key}.` });
      await loadVault();
    } catch (err) {
      setFeedback({ type: 'err', msg: err instanceof Error ? err.message : `Failed removing ${key}.` });
    }
  };

  const handleUploadCookie = async (e: React.FormEvent) => {
    e.preventDefault();
    setFeedback(null);
    try {
      const parsed: unknown = JSON.parse(cookieForm.cookiesText);
      const res = await api.uploadCookieSession({
        name: cookieForm.platform === 'tradingview' ? 'tv_session.json' : cookieForm.name.trim(),
        platform: cookieForm.platform,
        cookies_json: parsed,
      });
      setCookieForm({ ...cookieForm, cookiesText: '' });
      setFeedback({ type: 'ok', msg: res.message || `Uploaded ${res.name}.` });
      await loadVault();
    } catch (err) {
      setFeedback({ type: 'err', msg: err instanceof Error ? err.message : 'Invalid JSON or upload failed.' });
    }
  };

  const visibleEnvs = envItems.filter((item) => catFilter === 'all' || item.category === catFilter);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
      {feedback && (
        <div role="status" style={{ padding: '10px 14px', border: `1px solid ${feedback.type === 'ok' ? 'var(--color-profit)' : 'var(--color-loss)'}`, fontFamily: 'var(--font-mono)', fontSize: '12px' }}>
          {feedback.msg}
        </div>
      )}

      <Card
        header={
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', width: '100%', flexWrap: 'wrap', gap: '8px' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px', fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 700 }}>
              <KeyRound size={15} color="var(--color-brass)" />
              <span>MASKED ENV CREDENTIAL VAULT (.ENV)</span>
            </div>
            <select aria-label="Filter credential category" value={catFilter} onChange={(e) => setCatFilter(e.target.value)} style={{ padding: '4px 8px', fontSize: '11px', fontFamily: 'var(--font-mono)' }}>
              <option value="all">ALL CATEGORIES</option>
              <option value="llm">LLM</option>
              <option value="broker">BROKER</option>
              <option value="search_data">SEARCH &amp; DATA</option>
              <option value="notifications">NOTIFICATIONS</option>
              <option value="social_workspace">SOCIAL &amp; WORKSPACE</option>
            </select>
          </div>
        }
      >
        <form onSubmit={handleSaveEnvs} style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))', gap: '8px' }}>
            {visibleEnvs.map((item) => (
              <div key={item.key} style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '6px', padding: '8px 10px', border: '1px solid var(--color-rule)', borderRadius: '2px' }}>
                <div style={{ minWidth: 0, flex: 1 }}>
                  <div style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', fontWeight: 700 }}>{item.key}</div>
                  <div style={{ fontSize: '10px', color: 'var(--color-ink-muted)' }}>
                    {item.category} · {item.is_set ? `SET (${item.masked_preview})` : 'UNSET'}
                  </div>
                </div>
                <input
                  aria-label={`Secret value for ${item.key}`}
                  type="password"
                  placeholder={item.is_set ? item.masked_preview || '********' : 'Enter value'}
                  value={envEdits[item.key] || ''}
                  onChange={(e) => setEnvEdits({ ...envEdits, [item.key]: e.target.value })}
                  style={{ width: '130px', padding: '4px 6px', fontSize: '11px', fontFamily: 'var(--font-mono)' }}
                />
                {item.is_set && (
                  <button type="button" aria-label={`Clear ${item.key}`} onClick={() => handleDeleteEnv(item.key)} style={{ background: 'transparent', border: '1px solid var(--color-rule)', color: 'var(--color-loss)', cursor: 'pointer', padding: '4px 6px' }}>
                    <Trash2 size={11} />
                  </button>
                )}
              </div>
            ))}
          </div>
          <div>
            <TypewriterButton type="submit" size="sm" variant="primary">SAVE UPDATED CREDENTIALS</TypewriterButton>
          </div>
        </form>
      </Card>

      <Card
        header={
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', width: '100%' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px', fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 700 }}>
              <Cookie size={15} color="var(--color-brass)" />
              <span>PLAYWRIGHT COOKIE SESSIONS (TWITTER / TRADINGVIEW)</span>
            </div>
            <div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
              <Badge variant={twHealth.status === 'healthy' ? 'profit' : 'warn'}>
                X/TWITTER: {String(twHealth.status || 'unknown').toUpperCase()}
              </Badge>
              <TypewriterButton size="sm" onClick={() => api.clearTwitterQuarantine().then(() => loadVault())}>
                CLEAR QUARANTINE
              </TypewriterButton>
            </div>
          </div>
        }
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
          <form onSubmit={handleUploadCookie} style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
            <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
              <select
                aria-label="Cookie platform"
                value={cookieForm.platform}
                onChange={(e) => setCookieForm({ ...cookieForm, platform: e.target.value as 'twitter' | 'tradingview' })}
                style={{ padding: '6px 8px', fontSize: '12px' }}
              >
                <option value="twitter">Twitter / X</option>
                <option value="tradingview">TradingView</option>
              </select>
              {cookieForm.platform === 'twitter' && (
                <input
                  aria-label="Session slug"
                  placeholder="Account slug (e.g. primary)"
                  value={cookieForm.name}
                  onChange={(e) => setCookieForm({ ...cookieForm, name: e.target.value })}
                  style={{ padding: '6px 8px', fontSize: '12px' }}
                />
              )}
              <TypewriterButton type="submit" size="sm" variant="primary">STORE COOKIE SESSION</TypewriterButton>
            </div>
            <textarea
              aria-label="Cookies JSON payload"
              rows={4}
              placeholder='Paste JSON cookies array or {"auth_token":"...","ct0":"..."}'
              value={cookieForm.cookiesText}
              onChange={(e) => setCookieForm({ ...cookieForm, cookiesText: e.target.value })}
              style={{ width: '100%', padding: '8px', fontSize: '12px', fontFamily: 'var(--font-mono)' }}
            />
          </form>

          <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
            {sessions.map((s) => (
              <div key={s.name} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '8px 10px', border: '1px solid var(--color-rule)', borderRadius: '2px' }}>
                <div>
                  <div style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 700 }}>{s.name} ({s.platform})</div>
                  <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                    {s.cookie_count ?? 0} cookies · {(s.domains || []).join(', ') || 'no domains'} · {s.quarantined ? 'QUARANTINED' : 'ACTIVE'}
                  </div>
                </div>
                <div style={{ display: 'flex', gap: '6px' }}>
                  <TypewriterButton
                    size="sm"
                    onClick={async () => {
                      const res = await api.testCookieSession(s.name);
                      setFeedback({ type: res.ok ? 'ok' : 'err', msg: res.message || s.name });
                    }}
                  >
                    <Zap size={11} /> TEST
                  </TypewriterButton>
                  <button
                    type="button"
                    aria-label={`Delete cookie ${s.name}`}
                    onClick={async () => {
                      await api.deleteCookieSession(s.name);
                      await loadVault();
                    }}
                    style={{ background: 'transparent', border: '1px solid var(--color-rule)', color: 'var(--color-loss)', cursor: 'pointer', padding: '4px 6px' }}
                  >
                    <Trash2 size={12} />
                  </button>
                </div>
              </div>
            ))}
          </div>
        </div>
      </Card>
    </div>
  );
};
