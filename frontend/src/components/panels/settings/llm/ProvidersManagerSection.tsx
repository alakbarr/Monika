import React, { useState } from 'react';
import { RefreshCw, Plus, SlidersHorizontal, Trash2, Zap } from 'lucide-react';
import { api } from '../../../../lib/api';
import { formatErrorMessage } from '../../../../lib/safeCollection';
import type { ProviderSpecItem } from '../../../../types/openapi';

interface ProvidersManagerSectionProps {
  isAdmin: boolean;
  providers: ProviderSpecItem[];
  onChanged: () => Promise<void>;
  onFeedback: (fb: { type: 'ok' | 'err'; msg: string } | null) => void;
  onOpenDiscovery: (providerId?: string) => void;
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

export const ProvidersManagerSection: React.FC<ProvidersManagerSectionProps> = ({
  isAdmin,
  providers,
  onChanged,
  onFeedback,
  onOpenDiscovery,
}) => {
  const [showForm, setShowForm] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [syncingAll, setSyncingAll] = useState(false);
  const [saving, setSaving] = useState(false);
  const [form, setForm] = useState(EMPTY_FORM);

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
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          <SlidersHorizontal size={14} color="var(--color-warn)" />
          <span className="ws-section-title">PROVIDER, ROUTER &amp; HARNESS STUDIO ({providers.length} PROVIDERS)</span>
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
        {showForm && isAdmin && (
          <form
            onSubmit={handleSave}
            style={{
              border: '1px solid var(--color-rule-soft)',
              borderRadius: '10px',
              padding: '12px',
              background: 'var(--color-well)',
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fit, minmax(175px, 1fr))',
              gap: '8px',
              alignItems: 'center',
            }}
          >
            <input
              aria-label="Provider ID"
              placeholder="Provider ID (e.g. vllm_lan)"
              disabled={Boolean(editingId)}
              value={form.id}
              onChange={(e) => setForm({ ...form, id: e.target.value })}
              className="ws-field-control ws-field-control--full"
            />
            <input
              aria-label="Provider display name"
              placeholder="Display Name"
              value={form.display_name}
              onChange={(e) => setForm({ ...form, display_name: e.target.value })}
              className="ws-field-control ws-field-control--full"
            />
            <select
              aria-label="Provider kind"
              value={form.kind}
              onChange={(e) => setForm({ ...form, kind: e.target.value })}
              className="ws-field-control ws-field-control--full"
            >
              <option value="direct">Direct</option>
              <option value="router">Router</option>
              <option value="harness">Harness</option>
              <option value="local">Local</option>
            </select>
            <select
              aria-label="Provider protocol"
              value={form.protocol}
              onChange={(e) => setForm({ ...form, protocol: e.target.value })}
              className="ws-field-control ws-field-control--full"
            >
              <option value="openai_chat">openai_chat</option>
              <option value="openai_responses">openai_responses</option>
              <option value="anthropic_messages">anthropic_messages</option>
              <option value="google_gemini">google_gemini</option>
              <option value="opencode_harness">opencode_harness</option>
              <option value="antigravity_acp">antigravity_acp</option>
              <option value="claude_agent_cli">claude_agent_cli</option>
              <option value="typesafe_decisions">typesafe_decisions</option>
            </select>
            <select
              aria-label="Provider auth mode"
              value={form.auth_mode}
              onChange={(e) => setForm({ ...form, auth_mode: e.target.value })}
              className="ws-field-control ws-field-control--full"
            >
              <option value="api_key">api_key</option>
              <option value="oauth_bridge">oauth_bridge</option>
              <option value="cli_harness">cli_harness</option>
              <option value="cli_subscription">cli_subscription</option>
              <option value="none">none</option>
            </select>
            <input
              aria-label="Provider base URL"
              placeholder="Base URL (https://... or http://127.0.0.1:...)"
              value={form.base_url}
              onChange={(e) => setForm({ ...form, base_url: e.target.value })}
              className="ws-field-control ws-field-control--full"
            />
            <input
              aria-label="Provider API key env"
              placeholder="API Key Env (e.g. CUSTOM_API_KEY)"
              value={form.api_key_env}
              onChange={(e) => setForm({ ...form, api_key_env: e.target.value })}
              className="ws-field-control ws-field-control--full"
            />
            <input
              aria-label="Provider discovery URL"
              placeholder="Discovery models URL (optional)"
              value={form.discovery_url}
              onChange={(e) => setForm({ ...form, discovery_url: e.target.value })}
              className="ws-field-control ws-field-control--full"
            />
            <label style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '11.5px' }}>
              <input
                type="checkbox"
                checked={form.allow_local_endpoint}
                onChange={(e) => setForm({ ...form, allow_local_endpoint: e.target.checked })}
              />
              Allow Local / LAN
            </label>
            <label style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '11.5px' }}>
              <input
                type="checkbox"
                checked={form.enabled}
                onChange={(e) => setForm({ ...form, enabled: e.target.checked })}
              />
              Enabled
            </label>
            <div style={{ display: 'flex', gap: '6px' }}>
              <button type="submit" className="ws-btn-primary" disabled={saving}>
                {saving ? 'SAVING...' : 'SAVE PROVIDER'}
              </button>
              <button type="button" className="ws-btn-subtle" onClick={() => setShowForm(false)}>
                CANCEL
              </button>
            </div>
          </form>
        )}

        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: '8px' }}>
          {providers.map((p) => (
            <div key={p.id} className="ws-mini-card" style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '6px' }}>
                <div style={{ minWidth: 0 }}>
                  <strong style={{ fontSize: '12px', fontFamily: 'var(--font-mono)' }}>{p.display_name}</strong>
                  <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                    {p.id} · {p.kind} · {p.protocol}
                  </div>
                </div>
                <span className="ws-pill" style={{ fontSize: '10px' }}>
                  {p.enabled ? 'ACTIVE' : 'DISABLED'}
                </span>
              </div>
              <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
                models: {p.model_count ?? 0} · disc: {p.discovered_count ?? 0} ({p.discovery_status || 'n/a'})
              </div>
              <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap' }}>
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
                    <button
                      type="button"
                      className="ws-icon-btn"
                      disabled={busyId === p.id}
                      aria-label={`Delete provider ${p.id}`}
                      style={{ color: 'var(--color-loss)' }}
                      onClick={() => handleDeleteProvider(p.id)}
                    >
                      <Trash2 size={12} />
                    </button>
                  </>
                )}
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
};
