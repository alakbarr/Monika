import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  CheckCircle2,
  Cookie,
  ExternalLink,
  Eye,
  EyeOff,
  KeyRound,
  Lock,
  RotateCcw,
  Save,
  ShieldCheck,
  Trash2,
  Upload,
  Zap,
} from 'lucide-react';
import { api } from '../../../lib/api';
import { useDashboardStore } from '../../../store/dashboardStore';
import type { CookieSessionItem, CredentialEnvItem } from '../../../types/openapi';
import { useOptionalSettingsConfig } from '../config/settingsConfigHook';

const CATEGORY_TABS: Array<{ id: string; label: string }> = [
  { id: 'all', label: 'All Keys' },
  { id: 'llm', label: 'AI Providers' },
  { id: 'broker', label: 'Broker & Execution' },
  { id: 'search_data', label: 'Data & Search' },
  { id: 'notifications', label: 'Notifications & Webhooks' },
  { id: 'social_workspace', label: 'Social & Workspace' },
  { id: 'system_protected', label: 'Host-Protected' },
];

export const CredentialVaultTab: React.FC = () => {
  const isAdmin = useDashboardStore((s) => s.userRole) === 'admin';
  const cfgCtx = useOptionalSettingsConfig();

  const [envItems, setEnvItems] = useState<CredentialEnvItem[]>([]);
  const [protectedItems, setProtectedItems] = useState<CredentialEnvItem[]>([]);
  const [vaultLoaded, setVaultLoaded] = useState(false);
  const [envEdits, setEnvEdits] = useState<Record<string, string>>({});
  const [revealedDrafts, setRevealedDrafts] = useState<Record<string, boolean>>({});
  const [confirmClearKey, setConfirmClearKey] = useState<string | null>(null);
  const [confirmDeleteCookie, setConfirmDeleteCookie] = useState<string | null>(null);
  const [catFilter, setCatFilter] = useState('all');
  const [envSearch, setEnvSearch] = useState('');
  const [highlightedKey, setHighlightedKey] = useState<string | null>(null);
  const [savingEnvs, setSavingEnvs] = useState(false);

  const [sessions, setSessions] = useState<CookieSessionItem[]>([]);
  const [twHealth, setTwHealth] = useState<Record<string, unknown>>({});
  const [cookieForm, setCookieForm] = useState({
    platform: 'twitter' as 'twitter' | 'tradingview',
    name: 'primary',
    cookiesText: '',
  });
  const [feedback, setFeedback] = useState<{ type: 'ok' | 'err'; msg: string } | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const loadVault = useCallback(async () => {
    if (!isAdmin) return;
    try {
      const [eRes, sRes] = await Promise.all([api.credentialEnvs(), api.cookieSessions()]);
      setEnvItems(eRes.items || []);
      setProtectedItems(eRes.protected_items || []);
      setSessions(sRes.sessions || []);
      setTwHealth((sRes.twitter_health as Record<string, unknown>) || {});
    } catch (err) {
      setFeedback({ type: 'err', msg: err instanceof Error ? err.message : 'Failed loading Credential Vault.' });
    } finally {
      setVaultLoaded(true);
    }
  }, [isAdmin]);

  useEffect(() => {
    void loadVault();
  }, [loadVault]);

  useEffect(() => {
    if (!vaultLoaded || !cfgCtx?.focusTarget || cfgCtx.focusTarget.tab !== 'settings_credential') return;
    const targetKey = cfgCtx.focusTarget.credentialKey;
    if (targetKey) {
      const upper = targetKey.toUpperCase();
      const inProtected = protectedItems.some((p) => p.key === upper);
      setCatFilter(inProtected ? 'system_protected' : 'all');
      setEnvSearch(upper);
      setHighlightedKey(upper);
      const timer = window.setTimeout(() => setHighlightedKey(null), 2800);
      cfgCtx.clearFocusTarget();
      return () => window.clearTimeout(timer);
    }
    cfgCtx.clearFocusTarget();
  }, [cfgCtx, protectedItems, vaultLoaded]);

  const pendingEntries = useMemo(() => {
    const entries: Record<string, string> = {};
    for (const [k, v] of Object.entries(envEdits)) {
      const trimmed = v.trim();
      if (trimmed) {
        const item = envItems.find((it) => it.key === k);
        entries[k] =
          item?.input_kind === 'key_pool'
            ? trimmed
                .split(/[\r\n,]+/)
                .map((tok) => tok.trim())
                .filter(Boolean)
                .join(',')
            : trimmed;
      }
    }
    return entries;
  }, [envEdits, envItems]);

  const pendingCount = Object.keys(pendingEntries).length;

  const categoryCounts = useMemo(() => {
    const counts: Record<string, { set: number; total: number }> = {
      all: { set: 0, total: envItems.length },
      system_protected: { set: protectedItems.filter((i) => i.is_set).length, total: protectedItems.length },
    };
    for (const it of envItems) {
      if (it.is_set) counts.all.set += 1;
      const bucket = counts[it.category] || { set: 0, total: 0 };
      bucket.total += 1;
      if (it.is_set) bucket.set += 1;
      counts[it.category] = bucket;
    }
    return counts;
  }, [envItems, protectedItems]);

  const normalizedEnvSearch = envSearch.trim().toLowerCase();

  const groupedVisibleItems = useMemo(() => {
    const sourceList =
      catFilter === 'system_protected'
        ? protectedItems
        : catFilter === 'all'
          ? envItems
          : envItems.filter((item) => item.category === catFilter);
    const filtered = sourceList.filter((item) => {
      const haystack = `${item.key} ${item.label || ''} ${item.group || ''} ${item.description || ''}`.toLowerCase();
      return !normalizedEnvSearch || haystack.includes(normalizedEnvSearch);
    });

    const groups = new Map<string, CredentialEnvItem[]>();
    for (const it of filtered) {
      const gName = it.group || it.category.toUpperCase();
      const list = groups.get(gName) || [];
      list.push(it);
      groups.set(gName, list);
    }
    return Array.from(groups.entries());
  }, [envItems, protectedItems, catFilter, normalizedEnvSearch]);

  if (!isAdmin) {
    return (
      <div className="ws-surface">
        <div className="ws-section-body" style={{ fontSize: '13px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
          Credential &amp; Cookie Vault is restricted to authenticated Admin sessions (blocked during Operator/Viewer Safe Mode).
        </div>
      </div>
    );
  }

  const handleSaveEnvs = async (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    if (pendingCount === 0) return;
    setSavingEnvs(true);
    setFeedback(null);
    try {
      const res = await api.updateCredentialEnvs(pendingEntries);
      setEnvEdits({});
      setRevealedDrafts({});
      setFeedback({ type: 'ok', msg: res.message || 'Credentials updated and runtime refreshed.' });
      await loadVault();
    } catch (err) {
      setFeedback({ type: 'err', msg: err instanceof Error ? err.message : 'Failed saving credentials.' });
    } finally {
      setSavingEnvs(false);
    }
  };

  const handleDeleteEnv = async (key: string) => {
    setFeedback(null);
    try {
      const res = await api.deleteCredentialEnv(key);
      setConfirmClearKey(null);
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

  const handleCookieFileSelect = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const text = await file.text();
      setCookieForm((prev) => ({ ...prev, cookiesText: text }));
      setFeedback({ type: 'ok', msg: `Loaded ${file.name}. Review platform/slug and click Store Cookie Session.` });
    } catch {
      setFeedback({ type: 'err', msg: `Could not read ${file.name}.` });
    } finally {
      e.target.value = '';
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

  const isViewingProtected = catFilter === 'system_protected';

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
          <div className="ws-toolbar-group" style={{ flexWrap: 'wrap' }}>
            <span className="ws-pill ws-pill--gain" style={{ fontFamily: 'var(--font-mono)' }}>
              <ShieldCheck size={11} /> {categoryCounts.all.set}/{categoryCounts.all.total} CONFIGURED
            </span>
            <input
              type="search"
              aria-label="Search credential keys"
              placeholder="Search keys or providers..."
              value={envSearch}
              onChange={(e) => setEnvSearch(e.target.value)}
              className="ws-field-control"
              style={{ width: '210px', fontFamily: 'var(--font-mono)' }}
            />
          </div>
        </div>

        {/* Category Pill Strip */}
        <div
          style={{
            padding: '10px 16px',
            borderBottom: '1px solid var(--color-rule-soft)',
            background: 'var(--color-well)',
            display: 'flex',
            gap: '6px',
            flexWrap: 'wrap',
          }}
          role="tablist"
          aria-label="Credential categories"
        >
          {CATEGORY_TABS.map((tab) => {
            const active = catFilter === tab.id;
            const c = categoryCounts[tab.id] || { set: 0, total: 0 };
            return (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={active}
                className={`ws-btn-subtle ${active ? 'ws-btn-subtle--active' : ''}`}
                onClick={() => setCatFilter(tab.id)}
                style={{ fontSize: '11.5px', gap: '6px' }}
              >
                {tab.id === 'system_protected' && <Lock size={11} />}
                <span>{tab.label}</span>
                <span style={{ opacity: 0.72, fontFamily: 'var(--font-mono)', fontSize: '10.5px' }}>
                  {c.set}/{c.total}
                </span>
              </button>
            );
          })}
        </div>

        <div className="ws-section-body">
          {isViewingProtected && (
            <div
              style={{
                marginBottom: '14px',
                padding: '10px 14px',
                borderRadius: '10px',
                border: '1px solid var(--color-warn-border)',
                background: 'var(--color-warn-bg)',
                color: 'var(--color-ink)',
                fontSize: '12px',
                lineHeight: 1.5,
              }}
            >
              <strong style={{ display: 'inline-flex', alignItems: 'center', gap: '6px' }}>
                <Lock size={13} color="var(--color-warn)" /> Host-Protected System Variables (Read-Only Status)
              </strong>
              <div style={{ color: 'var(--color-ink-muted)', marginTop: '3px' }}>
                These safety-critical database, auth, live-mode, path, and HMAC trust-anchor keys are intentionally locked against browser editing. Edit them directly in your host <code>.env</code> file and restart Monika.
              </div>
            </div>
          )}

          <form onSubmit={handleSaveEnvs} autoComplete="off" style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
            {groupedVisibleItems.length === 0 ? (
              <div style={{ padding: '18px', textAlign: 'center', fontSize: '12px', color: 'var(--color-ink-muted)' }}>
                No credential keys match the selected category or search filter.
              </div>
            ) : (
              groupedVisibleItems.map(([groupName, groupItems]) => (
                <div key={groupName} style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                  <div style={{ fontSize: '11.5px', fontWeight: 700, color: 'var(--color-ink-muted)', letterSpacing: '0.04em', textTransform: 'uppercase' }}>
                    {groupName} ({groupItems.filter((i) => i.is_set).length}/{groupItems.length})
                  </div>

                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(340px, 1fr))', gap: '10px' }}>
                    {groupItems.map((item) => {
                      const draftVal = envEdits[item.key] || '';
                      const isDirty = Boolean(draftVal.trim());
                      const isHighlighted = highlightedKey === item.key;
                      const isSensitive = item.is_sensitive !== false;
                      const isKeyPool = item.input_kind === 'key_pool';
                      const isRevealed = Boolean(revealedDrafts[item.key]);
                      const poolKeyCount = isKeyPool && draftVal.trim()
                        ? draftVal.split(/[\r\n,]+/).map((s) => s.trim()).filter(Boolean).length
                        : 0;

                      return (
                        <div
                          key={item.key}
                          className={`ws-field-card ${isDirty ? 'ws-field-card--dirty' : ''} ${isHighlighted ? 'ws-field-card--highlight' : ''}`}
                          style={{ padding: '12px 14px', gap: '8px' }}
                        >
                          <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', gap: '8px' }}>
                            <div style={{ minWidth: 0 }}>
                              <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
                                {isDirty && <span className="ws-dirty-dot" />}
                                <span style={{ fontSize: '12.5px', fontWeight: 700, color: 'var(--color-ink)' }}>
                                  {item.label || item.key}
                                </span>
                                {item.doc_url && (
                                  <a
                                    href={item.doc_url}
                                    target="_blank"
                                    rel="noopener noreferrer"
                                    title={`Get key at ${item.doc_url}`}
                                    style={{ color: 'var(--color-ink-muted)', display: 'inline-flex', alignItems: 'center' }}
                                  >
                                    <ExternalLink size={11} />
                                  </a>
                                )}
                              </div>
                              <div style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-ink-muted)', marginTop: '1px' }}>
                                {item.key}
                              </div>
                            </div>

                            <span
                              className={`ws-pill ${item.is_set ? 'ws-pill--gain' : ''}`}
                              style={{ fontFamily: 'var(--font-mono)', fontSize: '10px', flexShrink: 0 }}
                            >
                              {item.is_set ? (
                                <>
                                  <CheckCircle2 size={10} /> {item.masked_preview || 'SET'}
                                </>
                              ) : (
                                'UNSET'
                              )}
                            </span>
                          </div>

                          {item.description && (
                            <p style={{ margin: 0, fontSize: '11.5px', color: 'var(--color-ink-muted)', lineHeight: 1.4 }}>
                              {item.description}
                            </p>
                          )}

                          {item.read_only ? (
                            <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
                              <Lock size={11} />
                              <span>{item.protection_reason || 'Host-managed in .env'}</span>
                            </div>
                          ) : (
                            <div style={{ display: 'flex', flexDirection: 'column', gap: '6px', marginTop: 'auto' }}>
                              <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                                {isKeyPool ? (
                                  <textarea
                                    aria-label={`Secret value for ${item.key}`}
                                    name={`monika_vault_${item.key}`}
                                    autoComplete="off"
                                    data-lpignore="true"
                                    data-1p-ignore="true"
                                    spellCheck={false}
                                    rows={2}
                                    placeholder={item.is_set ? `Replace pool (${item.masked_preview})` : 'Paste comma or newline separated keys...'}
                                    value={draftVal}
                                    onChange={(e) => setEnvEdits({ ...envEdits, [item.key]: e.target.value })}
                                    className="ws-field-control ws-field-control--full"
                                    style={{ background: 'var(--color-canvas)', fontSize: '11.5px', fontFamily: 'var(--font-mono)', resize: 'vertical' }}
                                  />
                                ) : (
                                  <input
                                    aria-label={`Secret value for ${item.key}`}
                                    name={`monika_vault_${item.key}`}
                                    type={isSensitive && !isRevealed ? 'password' : item.input_kind === 'number' ? 'number' : 'text'}
                                    autoComplete={isSensitive ? 'new-password' : 'off'}
                                    data-lpignore="true"
                                    data-1p-ignore="true"
                                    spellCheck={false}
                                    placeholder={item.is_set ? item.masked_preview || '********' : 'Enter value'}
                                    value={draftVal}
                                    onChange={(e) => setEnvEdits({ ...envEdits, [item.key]: e.target.value })}
                                    className="ws-field-control ws-field-control--full"
                                    style={{ background: 'var(--color-canvas)', fontSize: '11.5px', fontFamily: 'var(--font-mono)' }}
                                  />
                                )}

                                {isSensitive && !isKeyPool && draftVal && (
                                  <button
                                    type="button"
                                    aria-label={isRevealed ? `Hide draft ${item.key}` : `Show draft ${item.key}`}
                                    className="ws-icon-btn"
                                    onClick={() => setRevealedDrafts((p) => ({ ...p, [item.key]: !p[item.key] }))}
                                  >
                                    {isRevealed ? <EyeOff size={12} /> : <Eye size={12} />}
                                  </button>
                                )}

                                {item.is_set && confirmClearKey !== item.key && (
                                  <button
                                    type="button"
                                    aria-label={`Clear ${item.key}`}
                                    onClick={() => setConfirmClearKey(item.key)}
                                    className="ws-icon-btn"
                                    style={{ color: 'var(--color-loss)' }}
                                  >
                                    <Trash2 size={12} />
                                  </button>
                                )}
                              </div>

                              {poolKeyCount > 0 && (
                                <div style={{ fontSize: '10.5px', fontFamily: 'var(--font-mono)', color: 'var(--color-gain)' }}>
                                  {poolKeyCount} key(s) detected · auto-rotation ready
                                </div>
                              )}

                              {confirmClearKey === item.key && (
                                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '8px', padding: '6px 8px', borderRadius: '8px', background: 'var(--color-loss-bg)', border: '1px solid var(--color-loss-border)', fontSize: '11px' }}>
                                  <span style={{ color: 'var(--color-loss)', fontWeight: 600 }}>Remove from .env?</span>
                                  <div style={{ display: 'flex', gap: '6px' }}>
                                    <button type="button" className="ws-btn-subtle" onClick={() => setConfirmClearKey(null)}>Cancel</button>
                                    <button
                                      type="button"
                                      className="ws-btn-subtle"
                                      style={{ color: 'var(--color-loss)', borderColor: 'var(--color-loss-border)' }}
                                      onClick={() => void handleDeleteEnv(item.key)}
                                    >
                                      Confirm Clear
                                    </button>
                                  </div>
                                </div>
                              )}
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                </div>
              ))
            )}

            {!isViewingProtected && (
              <div style={{ display: 'flex', alignItems: 'center', gap: '10px', paddingTop: '6px' }}>
                <button type="submit" className="ws-btn-primary" disabled={pendingCount === 0 || savingEnvs}>
                  <Save size={12} /> {savingEnvs ? 'SAVING...' : pendingCount > 0 ? `SAVE ${pendingCount} CREDENTIAL(S)` : 'SAVE UPDATED CREDENTIALS'}
                </button>
                {pendingCount > 0 && (
                  <button
                    type="button"
                    className="ws-btn-subtle"
                    onClick={() => {
                      setEnvEdits({});
                      setRevealedDrafts({});
                    }}
                  >
                    <RotateCcw size={12} /> Discard Drafts
                  </button>
                )}
              </div>
            )}
          </form>
        </div>
      </div>

      {/* Playwright Cookie Sessions */}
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
            <button type="button" className="ws-btn-subtle" onClick={() => void handleClearQuarantine()}>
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
              <input
                ref={fileInputRef}
                type="file"
                accept=".json,application/json"
                aria-label="Upload cookie JSON file"
                onChange={(e) => void handleCookieFileSelect(e)}
                style={{ display: 'none' }}
              />
              <button type="button" className="ws-btn-subtle" onClick={() => fileInputRef.current?.click()}>
                <Upload size={12} /> Load .json File
              </button>
              <button type="submit" className="ws-btn-primary">STORE COOKIE SESSION</button>
            </div>
            <textarea
              aria-label="Cookies JSON payload"
              rows={4}
              placeholder='Paste JSON cookies array or {"auth_token":"...","ct0":"..."} — or use Load .json File above'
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
                  style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '9px 12px', gap: '8px', flexWrap: 'wrap' }}
                >
                  <div>
                    <div style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 700, color: 'var(--color-ink)' }}>
                      {s.name} ({s.platform})
                    </div>
                    <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                      {s.cookie_count ?? 0} cookies · {(s.domains || []).join(', ') || 'no domains'} · {s.quarantined ? 'QUARANTINED' : 'ACTIVE'}
                    </div>
                  </div>
                  <div style={{ display: 'flex', gap: '6px', flexShrink: 0 }}>
                    <button
                      type="button"
                      className="ws-btn-subtle"
                      onClick={async () => {
                        try {
                          const res = await api.testCookieSession(s.name);
                          setFeedback({ type: res.ok ? 'ok' : 'err', msg: res.message || s.name });
                        } catch (err) {
                          setFeedback({
                            type: 'err',
                            msg: err instanceof Error ? err.message : 'Cookie test failed.',
                          });
                        }
                      }}
                    >
                      <Zap size={11} /> TEST
                    </button>
                    {confirmDeleteCookie === s.name ? (
                      <>
                        <button
                          type="button"
                          className="ws-btn-subtle"
                          style={{ color: 'var(--color-loss)', borderColor: 'var(--color-loss-border)' }}
                          onClick={async () => {
                            try {
                              await api.deleteCookieSession(s.name);
                              setConfirmDeleteCookie(null);
                              await loadVault();
                            } catch (err) {
                              setFeedback({
                                type: 'err',
                                msg: err instanceof Error ? err.message : 'Failed deleting cookie session.',
                              });
                            }
                          }}
                        >
                          Confirm Delete
                        </button>
                        <button type="button" className="ws-btn-subtle" onClick={() => setConfirmDeleteCookie(null)}>
                          Cancel
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        aria-label={`Delete cookie ${s.name}`}
                        onClick={() => setConfirmDeleteCookie(s.name)}
                        className="ws-icon-btn"
                        style={{ color: 'var(--color-loss)' }}
                      >
                        <Trash2 size={12} />
                      </button>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      {pendingCount > 0 && !isViewingProtected && (
        <div className="ws-sticky-save-bar" role="region" aria-label="Pending credential updates">
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <span className="ws-dirty-dot" />
            <span style={{ fontSize: '12.5px', fontWeight: 600, color: 'var(--color-ink)' }}>
              {pendingCount} credential {pendingCount === 1 ? 'update' : 'updates'} ready
            </span>
          </div>
          <div style={{ display: 'flex', gap: '8px' }}>
            <button type="button" className="ws-btn-subtle" disabled={savingEnvs} onClick={() => setEnvEdits({})}>
              <RotateCcw size={12} /> Discard
            </button>
            <button type="button" className="ws-btn-primary" disabled={savingEnvs} onClick={() => void handleSaveEnvs()}>
              <Save size={12} /> {savingEnvs ? 'Saving...' : 'Save to .env'}
            </button>
          </div>
        </div>
      )}
    </div>
  );
};
