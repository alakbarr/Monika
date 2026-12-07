import React, { useMemo, useState } from 'react';
import { KeyRound, Plus, RefreshCw, SlidersHorizontal, Trash2, X, Zap } from 'lucide-react';
import { api } from '../../../../lib/api';
import { formatErrorMessage } from '../../../../lib/safeCollection';
import type { ProviderSpecItem } from '../../../../types/openapi';

interface ProvidersManagerSectionProps {
  isAdmin: boolean;
  providers: ProviderSpecItem[];
  onChanged: () => Promise<void>;
  onFeedback: (fb: { type: 'ok' | 'err'; msg: string } | null) => void;
  onOpenDiscovery: (providerId?: string) => void;
  onNavigateCredential?: (envKey: string) => void;
}

const EMPTY_FORM = {
  id: '',
  display_name: '',
  kind: 'direct',
  protocol: 'openai_chat',
  auth_mode: 'api_key',
  base_url: '',
  api_key_env: '',
  discovery_url: '',
  allow_local_endpoint: false,
  enabled: true,
};

type ProviderFilter = 'all' | 'active' | 'disabled';

export const ProvidersManagerSection: React.FC<ProvidersManagerSectionProps> = ({
  isAdmin,
  providers,
  onChanged,
  onFeedback,
  onOpenDiscovery,
  onNavigateCredential,
}) => {
  const [showForm, setShowForm] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [syncingAll, setSyncingAll] = useState(false);
  const [saving, setSaving] = useState(false);
  const [statusFilter, setStatusFilter] = useState<ProviderFilter>('all');
  const [form, setForm] = useState(EMPTY_FORM);

  const activeCount = useMemo(() => providers.filter((p) => p.enabled).length, [providers]);
  const disabledCount = providers.length - activeCount;

  const visibleProviders = useMemo(() => {
    const filtered = providers.filter((p) => {
      if (statusFilter === 'active') return Boolean(p.enabled);
      if (statusFilter === 'disabled') return !p.enabled;
      return true;
    });
    return [...filtered].sort((a, b) => Number(Boolean(b.enabled)) - Number(Boolean(a.enabled)));
  }, [providers, statusFilter]);

  const openCreate = () => {
    setEditingId(null);
    setForm(EMPTY_FORM);
    setShowForm(true);
  };

  const openEdit = (p: ProviderSpecItem) => {
    setEditingId(p.id);
    const discUrl = typeof p.discovery?.models_endpoint === 'string' ? p.discovery.models_endpoint : '';
    setForm({
      id: p.id,
      display_name: p.display_name,
      kind: p.kind ?? 'direct',
      protocol: p.protocol ?? 'openai_chat',
      auth_mode: p.auth_mode ?? 'api_key',
      base_url: p.base_url || '',
      api_key_env: p.api_key_env || '',
      discovery_url: discUrl,
      allow_local_endpoint: Boolean(p.allow_local_endpoint),
      enabled: Boolean(p.enabled ?? true),
    });
    setShowForm(true);
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    const pid = (editingId || form.id).trim().toLowerCase();
    if (!pid) {
      onFeedback({ type: 'err', msg: 'Provider ID is required.' });
      return;
    }
    setSaving(true);
    onFeedback(null);
    try {
      const payload = {
        id: pid,
        display_name: form.display_name.trim() || pid,
        kind: form.kind,
        protocol: form.protocol,
        auth_mode: form.auth_mode,
        base_url: form.base_url.trim() || null,
        api_key_env: form.api_key_env.trim() || null,
        allow_local_endpoint: form.allow_local_endpoint,
        enabled: form.enabled,
        discovery: form.discovery_url.trim() ? { models_endpoint: form.discovery_url.trim() } : undefined,
      };
      if (editingId) {
        await api.updateProvider(editingId, payload);
      } else {
        await api.upsertProvider(payload);
      }
      onFeedback({ type: 'ok', msg: `Provider '${pid}' saved cleanly.` });
      setShowForm(false);
      await onChanged();
    } catch (err) {
      onFeedback({ type: 'err', msg: formatErrorMessage(err) });
    } finally {
      setSaving(false);
    }
  };

  const handleSyncAll = async () => {
    setSyncingAll(true);
    onFeedback(null);
    try {
      const res = await api.discoverModels({});
      onFeedback({ type: 'ok', msg: `Discovery sync complete: ${res.total_discovered ?? 0} model(s) discovered.` });
      await onChanged();
    } catch (err) {
      onFeedback({ type: 'err', msg: formatErrorMessage(err) });
    } finally {
      setSyncingAll(false);
    }
  };

  const handleProbeProvider = async (providerId: string) => {
    setBusyId(providerId);
    onFeedback(null);
    try {
      const res = await api.testProviderConnection(providerId);
      onFeedback({
        type: res.ok ? 'ok' : 'err',
        msg: res.ok
          ? `Provider '${providerId}' OK: ${res.discovered_count ?? 0} discovered.`
          : `Provider '${providerId}' probe ${res.probe_status}: ${res.error || 'offline'}`,
      });
      await onChanged();
    } catch (err) {
      onFeedback({ type: 'err', msg: formatErrorMessage(err) });
    } finally {
      setBusyId(null);
    }
  };

  const handleDeleteProvider = async (providerId: string) => {
    setBusyId(providerId);
    onFeedback(null);
    try {
      await api.deleteProvider(providerId, false);
      onFeedback({ type: 'ok', msg: `Deleted provider '${providerId}'.` });
      await onChanged();
    } catch (err) {
      onFeedback({ type: 'err', msg: formatErrorMessage(err) });
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="ws-surface">
      <div className="ws-section-head">
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
          <SlidersHorizontal size={14} color="var(--color-warn)" />
          <span className="ws-section-title">PROVIDER, ROUTER &amp; HARNESS STUDIO ({providers.length} PROVIDERS)</span>
          <div className="ws-seg-group" role="group" aria-label="Filter providers by status">
            <button type="button" className={`ws-seg-btn ${statusFilter === 'all' ? 'ws-seg-btn--active' : ''}`} onClick={() => setStatusFilter('all')}>
              All ({providers.length})
            </button>
            <button type="button" className={`ws-seg-btn ${statusFilter === 'active' ? 'ws-seg-btn--active' : ''}`} onClick={() => setStatusFilter('active')}>
              Active ({activeCount})
            </button>
            <button type="button" className={`ws-seg-btn ${statusFilter === 'disabled' ? 'ws-seg-btn--active' : ''}`} onClick={() => setStatusFilter('disabled')}>
              Disabled ({disabledCount})
            </button>
          </div>
        </div>
        <div className="ws-toolbar-group">
          <button type="button" className="ws-btn-subtle" onClick={() => onOpenDiscovery()}>
            DISCOVERY BROWSER
          </button>
          {isAdmin && (
            <>
              <button type="button" className="ws-btn-subtle" disabled={syncingAll} onClick={handleSyncAll}>
                <RefreshCw size={11} /> {syncingAll ? 'SYNCING...' : 'SYNC ALL'}
              </button>
              <button type="button" className="ws-btn-primary" onClick={openCreate}>
                <Plus size={12} /> ADD PROVIDER
              </button>
            </>
          )}
        </div>
      </div>

      <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: '10px' }}>
          {visibleProviders.map((p) => {
            const discStatus = p.discovery_status || 'n/a';
            const discTone = discStatus === 'ok' ? 'ws-pill--gain' : discStatus === 'error' ? 'ws-pill--loss' : '';
            return (
              <div
                key={p.id}
                className="ws-mini-card"
                style={{
                  display: 'flex',
                  flexDirection: 'column',
                  justifyContent: 'space-between',
                  gap: '10px',
                  opacity: p.enabled ? 1 : 0.72,
                  padding: '12px 14px',
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '8px' }}>
                  <div style={{ minWidth: 0 }}>
                    <div style={{ fontSize: '13px', fontWeight: 700, color: 'var(--color-ink)' }}>{p.display_name}</div>
                    <div style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)', marginTop: '2px' }}>
                      {p.id} · {p.kind} · {p.protocol}
                    </div>
                  </div>
                  <span className={`ws-pill ${p.enabled ? 'ws-pill--gain' : ''}`} style={{ fontSize: '10px', fontFamily: 'var(--font-mono)', flexShrink: 0 }}>
                    {p.enabled ? 'ACTIVE' : 'DISABLED'}
                  </span>
                </div>

                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '6px', flexWrap: 'wrap', fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                  <span>{p.model_count ?? 0} models · {p.discovered_count ?? 0} discovered</span>
                  <span className={`ws-pill ${discTone}`} style={{ fontSize: '10px' }}>{discStatus}</span>
                </div>

                <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap', alignItems: 'center', paddingTop: '8px', borderTop: '1px solid var(--color-rule-soft)' }}>
                  <button type="button" className="ws-btn-subtle" onClick={() => onOpenDiscovery(p.id)}>
                    BROWSE
                  </button>
                  {isAdmin && (
                    <>
                      <button
                        type="button"
                        className="ws-btn-subtle"
                        disabled={busyId === p.id}
                        aria-label={`Sync provider ${p.id}`}
                        onClick={() => handleProbeProvider(p.id)}
                      >
                        <Zap size={11} /> SYNC
                      </button>
                      <button
                        type="button"
                        className="ws-btn-subtle"
                        aria-label={`Edit provider ${p.id}`}
                        onClick={() => openEdit(p)}
                      >
                        EDIT
                      </button>
                      {p.api_key_env && onNavigateCredential && (
                        <button
                          type="button"
                          className="ws-btn-subtle"
                          title={`Configure ${p.api_key_env} in Credential Vault`}
                          onClick={() => onNavigateCredential(p.api_key_env as string)}
                        >
                          <KeyRound size={11} /> KEY
                        </button>
                      )}
                      <button
                        type="button"
                        className="ws-icon-btn"
                        disabled={busyId === p.id}
                        aria-label={`Delete provider ${p.id}`}
                        style={{ color: 'var(--color-loss)', marginLeft: 'auto' }}
                        onClick={() => handleDeleteProvider(p.id)}
                      >
                        <Trash2 size={12} />
                      </button>
                    </>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {showForm && isAdmin && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Provider Editor"
          onClick={(e) => {
            if (e.target === e.currentTarget && !saving) setShowForm(false);
          }}
          style={{
            position: 'fixed',
            inset: 0,
            background: 'rgba(0, 0, 0, 0.55)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            zIndex: 10000,
            padding: '20px',
          }}
        >
          <div className="ws-surface" style={{ width: '100%', maxWidth: '620px', maxHeight: '88vh', overflowY: 'auto', boxShadow: 'var(--shadow-modal)' }}>
            <div className="ws-section-head">
              <span className="ws-section-title">{editingId ? `Edit Provider: ${editingId}` : 'Add LLM Provider / Router / Harness'}</span>
              <button type="button" className="ws-icon-btn" aria-label="Close provider editor" onClick={() => setShowForm(false)}>
                <X size={15} />
              </button>
            </div>
            <form onSubmit={handleSave} className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: '10px' }}>
                <label style={{ display: 'flex', flexDirection: 'column', gap: '4px', fontSize: '11.5px', fontWeight: 600 }}>
                  Provider ID
                  <input
                    aria-label="Provider ID"
                    placeholder="e.g. vllm_lan"
                    disabled={Boolean(editingId)}
                    value={form.id}
                    onChange={(e) => setForm({ ...form, id: e.target.value })}
                    className="ws-field-control ws-field-control--full"
                  />
                </label>
                <label style={{ display: 'flex', flexDirection: 'column', gap: '4px', fontSize: '11.5px', fontWeight: 600 }}>
                  Display Name
                  <input
                    aria-label="Provider display name"
                    placeholder="e.g. Local vLLM Cluster"
                    value={form.display_name}
                    onChange={(e) => setForm({ ...form, display_name: e.target.value })}
                    className="ws-field-control ws-field-control--full"
                  />
                </label>
                <label style={{ display: 'flex', flexDirection: 'column', gap: '4px', fontSize: '11.5px', fontWeight: 600 }}>
                  Kind
                  <select aria-label="Provider kind" value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value })} className="ws-field-control ws-field-control--full">
                    <option value="direct">Direct</option>
                    <option value="router">Router</option>
                    <option value="harness">Harness</option>
                    <option value="local">Local</option>
                  </select>
                </label>
                <label style={{ display: 'flex', flexDirection: 'column', gap: '4px', fontSize: '11.5px', fontWeight: 600 }}>
                  Wire Protocol
                  <select aria-label="Provider protocol" value={form.protocol} onChange={(e) => setForm({ ...form, protocol: e.target.value })} className="ws-field-control ws-field-control--full">
                    <option value="openai_chat">openai_chat</option>
                    <option value="openai_responses">openai_responses</option>
                    <option value="anthropic_messages">anthropic_messages</option>
                    <option value="google_gemini">google_gemini</option>
                    <option value="opencode_harness">opencode_harness</option>
                    <option value="antigravity_acp">antigravity_acp</option>
                    <option value="claude_agent_cli">claude_agent_cli</option>
                    <option value="typesafe_decisions">typesafe_decisions</option>
                  </select>
                </label>
                <label style={{ display: 'flex', flexDirection: 'column', gap: '4px', fontSize: '11.5px', fontWeight: 600 }}>
                  Auth Mode
                  <select aria-label="Provider auth mode" value={form.auth_mode} onChange={(e) => setForm({ ...form, auth_mode: e.target.value })} className="ws-field-control ws-field-control--full">
                    <option value="api_key">api_key</option>
                    <option value="oauth_bridge">oauth_bridge</option>
                    <option value="cli_harness">cli_harness</option>
                    <option value="cli_subscription">cli_subscription</option>
                    <option value="none">none</option>
                  </select>
                </label>
                <label style={{ display: 'flex', flexDirection: 'column', gap: '4px', fontSize: '11.5px', fontWeight: 600 }}>
                  API Key Env Variable
                  <input
                    aria-label="Provider API key env"
                    placeholder="e.g. CUSTOM_API_KEY"
                    value={form.api_key_env}
                    onChange={(e) => setForm({ ...form, api_key_env: e.target.value })}
                    className="ws-field-control ws-field-control--full"
                  />
                </label>
              </div>

              <label style={{ display: 'flex', flexDirection: 'column', gap: '4px', fontSize: '11.5px', fontWeight: 600 }}>
                Base URL
                <input
                  aria-label="Provider base URL"
                  placeholder="https://api.example.com/v1 or http://127.0.0.1:8000/v1"
                  value={form.base_url}
                  onChange={(e) => setForm({ ...form, base_url: e.target.value })}
                  className="ws-field-control ws-field-control--full"
                />
              </label>

              <label style={{ display: 'flex', flexDirection: 'column', gap: '4px', fontSize: '11.5px', fontWeight: 600 }}>
                Discovery Models URL (Optional)
                <input
                  aria-label="Provider discovery URL"
                  placeholder="https://api.example.com/v1/models"
                  value={form.discovery_url}
                  onChange={(e) => setForm({ ...form, discovery_url: e.target.value })}
                  className="ws-field-control ws-field-control--full"
                />
              </label>

              <div style={{ display: 'flex', gap: '18px', flexWrap: 'wrap', paddingTop: '4px' }}>
                <label className="ws-switch" style={{ fontSize: '12px' }}>
                  <input type="checkbox" checked={form.allow_local_endpoint} onChange={(e) => setForm({ ...form, allow_local_endpoint: e.target.checked })} />
                  <span className="ws-switch-track" aria-hidden="true" />
                  <span>Allow Local / LAN Endpoint</span>
                </label>
                <label className="ws-switch" style={{ fontSize: '12px' }}>
                  <input type="checkbox" checked={form.enabled} onChange={(e) => setForm({ ...form, enabled: e.target.checked })} />
                  <span className="ws-switch-track" aria-hidden="true" />
                  <span>Enabled</span>
                </label>
              </div>

              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '8px', paddingTop: '8px', borderTop: '1px solid var(--color-rule-soft)' }}>
                <button type="button" className="ws-btn-subtle" onClick={() => setShowForm(false)}>
                  CANCEL
                </button>
                <button type="submit" className="ws-btn-primary" disabled={saving}>
                  {saving ? 'SAVING...' : 'SAVE PROVIDER'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
};
