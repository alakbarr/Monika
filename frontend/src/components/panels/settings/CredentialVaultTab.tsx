import React, { useCallback, useEffect, useState } from 'react';
import { api } from '../../../lib/api';
import { useDashboardStore } from '../../../store/dashboardStore';
import type { CookieSessionItem, CredentialEnvItem } from '../../../types/openapi';
import { Cookie, KeyRound, Trash2, Zap } from 'lucide-react';

export const CredentialVaultTab: React.FC = () => {
  const isAdmin = useDashboardStore((s) => s.userRole) === 'admin';
  const [envItems, setEnvItems] = useState<CredentialEnvItem[]>([]);
  const [envEdits, setEnvEdits] = useState<Record<string, string>>({});
  const [catFilter, setCatFilter] = useState('all');
  const [envSearch, setEnvSearch] = useState('');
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
      <div className="ws-surface">
        <div className="ws-section-body" style={{ fontSize: '13px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
          Credential &amp; Cookie Vault is restricted to authenticated Admin sessions (blocked during Operator/Viewer Safe Mode).
        </div>
      </div>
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

  const handleClearQuarantine = async () => {
    setFeedback(null);
    try {
      const res = await api.clearTwitterQuarantine();
      setFeedback({ type: 'ok', msg: res.message || 'Twitter quarantine cleared.' });
      await loadVault();
    } catch (err) {
      setFeedback({ type: 'err', msg: err instanceof Error ? err.message : 'Failed clearing Twitter quarantine.' });
    }
  };

  const normalizedEnvSearch = envSearch.trim().toLowerCase();
  const visibleEnvs = envItems.filter((item) => {
    const matchesCat = catFilter === 'all' || item.category === catFilter;
    const matchesQuery = !normalizedEnvSearch || item.key.toLowerCase().includes(normalizedEnvSearch);
    return matchesCat && matchesQuery;
  });

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      {feedback && (
        <div
          role="status"
          style={{
            padding: '10px 14px',
            borderRadius: '10px',
            border: `1px solid ${feedback.type === 'ok' ? 'var(--color-gain-border)' : 'var(--color-loss-border)'}`,
            background: feedback.type === 'ok' ? 'var(--color-gain-bg)' : 'var(--color-loss-bg)',
            color: feedback.type === 'ok' ? 'var(--color-gain)' : 'var(--color-loss)',
            fontFamily: 'var(--font-mono)',
            fontSize: '12px',
          }}
        >
          {feedback.msg}
        </div>
      )}

      <div className="ws-surface">
        <div className="ws-section-head">
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <KeyRound size={14} color="var(--color-warn)" />
            <span className="ws-section-title">MASKED ENV CREDENTIAL VAULT (.ENV)</span>
          </div>
          <div className="ws-toolbar-group">
            <input
              type="search"
              aria-label="Search credential keys"
              placeholder="Filter keys..."
              value={envSearch}
              onChange={(e) => setEnvSearch(e.target.value)}
              className="ws-field-control"
              style={{ width: '165px', fontFamily: 'var(--font-mono)' }}
            />
            <select
              aria-label="Filter credential category"
              value={catFilter}
              onChange={(e) => setCatFilter(e.target.value)}
              className="ws-field-control"
              style={{ fontFamily: 'var(--font-mono)' }}
            >
              <option value="all">ALL CATEGORIES</option>
              <option value="llm">LLM</option>
              <option value="broker">BROKER</option>
              <option value="search_data">SEARCH &amp; DATA</option>
              <option value="notifications">NOTIFICATIONS</option>
              <option value="social_workspace">SOCIAL &amp; WORKSPACE</option>
            </select>
          </div>
        </div>

        <div className="ws-section-body">
          <form onSubmit={handleSaveEnvs} style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
            {visibleEnvs.length === 0 ? (
              <div style={{ padding: '16px', textAlign: 'center', fontSize: '12px', color: 'var(--color-ink-muted)' }}>
                No credential keys match the selected category or search filter.
              </div>
            ) : (
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(310px, 1fr))', gap: '8px' }}>
                {visibleEnvs.map((item) => (
                  <div
                    key={item.key}
                    className="ws-mini-card"
                    style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '8px', padding: '8px 10px' }}
                  >
                    <div style={{ minWidth: 0, flex: 1 }}>
                      <div style={{ fontFamily: 'var(--font-mono)', fontSize: '11.5px', fontWeight: 700, color: 'var(--color-ink)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                        {item.key}
                      </div>
                      <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                        {item.category} · {item.is_set ? `SET (${item.masked_preview})` : 'UNSET'}
                      </div>
                    </div>
                    <input
                      aria-label={`Secret value for ${item.key}`}
                      type="password"
                      placeholder={item.is_set ? item.masked_preview || '********' : 'Enter value'}
                      value={envEdits[item.key] || ''}
                      onChange={(e) => setEnvEdits({ ...envEdits, [item.key]: e.target.value })}
                      className="ws-field-control"
                      style={{ width: '132px', background: 'var(--color-canvas)', fontSize: '11.5px', fontFamily: 'var(--font-mono)' }}
                    />
                    {item.is_set && (
                      <button
                        type="button"
                        aria-label={`Clear ${item.key}`}
                        onClick={() => handleDeleteEnv(item.key)}
                        className="ws-icon-btn"
                        style={{ color: 'var(--color-loss)' }}
                      >
                        <Trash2 size={12} />
                      </button>
                    )}
                  </div>
                ))}
              </div>
            )}

            <div>
              <button type="submit" className="ws-btn-primary">SAVE UPDATED CREDENTIALS</button>
            </div>
          </form>
        </div>
      </div>

      <div className="ws-surface">
        <div className="ws-section-head">
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <Cookie size={14} color="var(--color-warn)" />
            <span className="ws-section-title">PLAYWRIGHT COOKIE SESSIONS (TWITTER / TRADINGVIEW)</span>
          </div>
          <div className="ws-toolbar-group">
            <span className={`ws-pill ${twHealth.status === 'healthy' ? 'ws-pill--gain' : 'ws-pill--warn'}`} style={{ fontFamily: 'var(--font-mono)' }}>
              X/TWITTER: {String(twHealth.status || 'unknown').toUpperCase()}
            </span>
            <button type="button" className="ws-btn-subtle" onClick={handleClearQuarantine}>
              CLEAR QUARANTINE
            </button>
          </div>
        </div>

        <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
          <form onSubmit={handleUploadCookie} style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
            <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', alignItems: 'center' }}>
              <select
                aria-label="Cookie platform"
                value={cookieForm.platform}
                onChange={(e) => setCookieForm({ ...cookieForm, platform: e.target.value as 'twitter' | 'tradingview' })}
                className="ws-field-control"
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
                  className="ws-field-control"
                  style={{ width: '190px', fontFamily: 'var(--font-mono)' }}
                />
              )}
              <button type="submit" className="ws-btn-primary">STORE COOKIE SESSION</button>
            </div>
            <textarea
              aria-label="Cookies JSON payload"
              rows={4}
              placeholder='Paste JSON cookies array or {"auth_token":"...","ct0":"..."}'
              value={cookieForm.cookiesText}
              onChange={(e) => setCookieForm({ ...cookieForm, cookiesText: e.target.value })}
              className="ws-field-control ws-field-control--full"
              style={{ fontFamily: 'var(--font-mono)', fontSize: '12px' }}
            />
          </form>

          {sessions.length === 0 ? (
            <div style={{ padding: '14px', textAlign: 'center', fontSize: '12px', color: 'var(--color-ink-muted)', borderTop: '1px solid var(--color-rule-soft)' }}>
              No Playwright browser cookie sessions stored yet.
            </div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
              {sessions.map((s) => (
                <div
                  key={s.name}
                  className="ws-mini-card"
                  style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '8px 12px', gap: '8px' }}
                >
                  <div>
                    <div style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 700, color: 'var(--color-ink)' }}>{s.name} ({s.platform})</div>
                    <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                      {s.cookie_count ?? 0} cookies · {(s.domains || []).join(', ') || 'no domains'} · {s.quarantined ? 'QUARANTINED' : 'ACTIVE'}
                    </div>
                  </div>
                  <div style={{ display: 'flex', gap: '6px', flexShrink: 0 }}>
                    <button
                      type="button"
                      className="ws-btn-subtle"
                      onClick={async () => {
                        const res = await api.testCookieSession(s.name);
                        setFeedback({ type: res.ok ? 'ok' : 'err', msg: res.message || s.name });
                      }}
                    >
                      <Zap size={11} /> TEST
                    </button>
                    <button
                      type="button"
                      aria-label={`Delete cookie ${s.name}`}
                      onClick={async () => {
                        await api.deleteCookieSession(s.name);
                        await loadVault();
                      }}
                      className="ws-icon-btn"
                      style={{ color: 'var(--color-loss)' }}
                    >
                      <Trash2 size={12} />
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
