import React, { useCallback, useEffect, useState } from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import { TypewriterButton } from '../../ui/TypewriterButton';
import { api } from '../../../lib/api';
import { useDashboardStore } from '../../../store/dashboardStore';
import type {
  AgentGroupItem,
  AgentRoleMetaItem,
  ModelCatalogEntryItem,
  ModelTestResponse,
} from '../../../types/openapi';
import { Cpu, Plus, Trash2, Zap } from 'lucide-react';

interface LlmSettingsTabProps {
  onConfigReloaded?: () => void;
}

interface RoleDraft {
  primary: string;
  fallback_1: string;
  temperature: string;
  max_tokens: string;
  thinking: string;
}

export const LlmSettingsTab: React.FC<LlmSettingsTabProps> = ({ onConfigReloaded }) => {
  const isAdmin = useDashboardStore((s) => s.userRole) === 'admin';
  const [models, setModels] = useState<ModelCatalogEntryItem[]>([]);
  const [providers, setProviders] = useState<string[]>([]);
  const [groups, setGroups] = useState<AgentGroupItem[]>([]);
  const [roleDrafts, setRoleDrafts] = useState<Record<string, RoleDraft>>({});
  const [loading, setLoading] = useState(true);
  const [busyRole, setBusyRole] = useState<string | null>(null);
  const [probingModel, setProbingModel] = useState<string | null>(null);
  const [probeResult, setProbeResult] = useState<ModelTestResponse | null>(null);
  const [feedback, setFeedback] = useState<{ type: 'ok' | 'err'; msg: string } | null>(null);

  const [newModel, setNewModel] = useState({
    model_id: '',
    provider: 'openrouter',
    model_name: '',
    base_url: '',
    api_key_env: '',
    context_window: '128000',
    max_output_tokens: '8192',
  });

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [catRes, hierRes] = await Promise.all([api.configModels(), api.agentsHierarchy()]);
      setModels(catRes.models || []);
      setProviders(catRes.providers || []);
      const gList = hierRes.groups || [];
      setGroups(gList);
      const nextDrafts: Record<string, RoleDraft> = {};
      const addMeta = (m: AgentRoleMetaItem) => {
        const key = m.effective_config_role || m.role;
        if (!key || nextDrafts[key]) return;
        nextDrafts[key] = {
          primary: m.primary_model || '',
          fallback_1: '',
          temperature: m.temperature !== null && m.temperature !== undefined ? String(m.temperature) : '0',
          max_tokens: m.max_tokens !== null && m.max_tokens !== undefined ? String(m.max_tokens) : '8192',
          thinking: typeof m.thinking === 'string' ? m.thinking : '',
        };
      };
      for (const grp of gList) {
        if (grp.lead) addMeta(grp.lead);
        for (const sub of grp.subagents || []) addMeta(sub);
      }
      setRoleDrafts(nextDrafts);
    } catch (err) {
      setFeedback({ type: 'err', msg: err instanceof Error ? err.message : 'Failed loading LLM catalog & roles.' });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadData();
  }, [loadData]);

  const updateDraft = (roleKey: string, patch: Partial<RoleDraft>) => {
    setRoleDrafts((prev) => ({
      ...prev,
      [roleKey]: { ...(prev[roleKey] || { primary: '', fallback_1: '', temperature: '0', max_tokens: '8192', thinking: '' }), ...patch },
    }));
  };

  const handleSaveRole = async (roleKey: string) => {
    const d = roleDrafts[roleKey];
    if (!d) return;
    setBusyRole(roleKey);
    setFeedback(null);
    try {
      const tempTrim = d.temperature.trim();
      const tempNum = tempTrim === '' ? NaN : Number(tempTrim);
      const maxTokNum = Number(d.max_tokens);
      await api.patchTaskRole(roleKey, {
        primary: d.primary || null,
        fallback_1: d.fallback_1 || null,
        temperature: Number.isFinite(tempNum) ? tempNum : null,
        max_tokens: Number.isFinite(maxTokNum) && maxTokNum > 0 ? Math.trunc(maxTokNum) : null,
        thinking: d.thinking.trim() ? d.thinking.trim() : null,
        reason: `Updated ${roleKey} via Settings -> LLM`,
      });
      setFeedback({ type: 'ok', msg: `Role '${roleKey}' updated and hot-reloaded.` });
      await loadData();
      onConfigReloaded?.();
    } catch (err) {
      setFeedback({ type: 'err', msg: err instanceof Error ? err.message : `Failed updating role '${roleKey}'.` });
    } finally {
      setBusyRole(null);
    }
  };

  const handleAddModel = async (e: React.FormEvent) => {
    e.preventDefault();
    const mid = newModel.model_id.trim();
    if (!mid) {
      setFeedback({ type: 'err', msg: 'Model ID is required.' });
      return;
    }
    setFeedback(null);
    try {
      await api.upsertCustomModel({
        model_id: mid,
        provider: newModel.provider,
        model_name: newModel.model_name.trim() || mid,
        base_url: newModel.base_url.trim() || null,
        api_key_env: newModel.api_key_env.trim() || null,
        context_window: Number(newModel.context_window),
        max_output_tokens: Number(newModel.max_output_tokens),
      });
      setNewModel({ ...newModel, model_id: '', model_name: '', base_url: '', api_key_env: '' });
      setFeedback({ type: 'ok', msg: `Saved custom model '${mid}'.` });
      await loadData();
      onConfigReloaded?.();
    } catch (err) {
      setFeedback({ type: 'err', msg: err instanceof Error ? err.message : 'Failed saving custom model.' });
    }
  };

  const handleDeleteModel = async (modelId: string) => {
    setFeedback(null);
    try {
      await api.deleteCustomModel(modelId);
      setFeedback({ type: 'ok', msg: `Deleted model '${modelId}'.` });
      await loadData();
    } catch (err) {
      setFeedback({ type: 'err', msg: err instanceof Error ? err.message : `Cannot delete '${modelId}'.` });
    }
  };

  const handleProbeModel = async (modelId: string) => {
    setProbingModel(modelId);
    setProbeResult(null);
    try {
      const res = await api.testConfigModel(modelId);
      setProbeResult(res);
    } catch (err) {
      setProbeResult({
        ok: false,
        model_id: modelId,
        provider: '',
        latency_ms: 0,
        error: err instanceof Error ? err.message : 'Probe failed.',
      });
    } finally {
      setProbingModel(null);
    }
  };

  if (loading) {
    return <div style={{ padding: '16px', fontFamily: 'var(--font-mono)', fontSize: '12px' }}>Loading LLM Catalog &amp; Task Roles...</div>;
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      {feedback && (
        <div
          role="status"
          style={{
            padding: '10px 14px',
            borderRadius: '2px',
            border: `1px solid ${feedback.type === 'ok' ? 'var(--color-profit)' : 'var(--color-loss)'}`,
            color: feedback.type === 'ok' ? 'var(--color-profit)' : 'var(--color-loss)',
            fontFamily: 'var(--font-mono)',
            fontSize: '12px',
          }}
        >
          {feedback.msg}
        </div>
      )}

      {probeResult && (
        <div
          style={{
            padding: '10px 14px',
            border: `1px solid ${probeResult.ok ? 'var(--color-profit)' : 'var(--color-loss)'}`,
            borderRadius: '2px',
            fontFamily: 'var(--font-mono)',
            fontSize: '12px',
          }}
        >
          PROBE <b>{probeResult.model_id}</b> ({probeResult.provider || 'unknown'}): {probeResult.ok ? `OK (${probeResult.latency_ms}ms) → "${probeResult.preview}"` : `FAIL (${probeResult.latency_ms}ms) → ${probeResult.error}`}
        </div>
      )}

      <Card
        header={
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 700 }}>
            <Cpu size={15} color="var(--color-brass)" />
            <span>AGENT TASK ROLE ROUTING BY GROUP</span>
          </div>
        }
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
          {groups.map((grp) => {
            const members: AgentRoleMetaItem[] = [
              ...(grp.lead ? [grp.lead] : []),
              ...(grp.subagents || []),
            ];
            return (
              <div key={grp.group_id} style={{ border: '1px solid var(--color-rule)', borderRadius: '2px', padding: '12px' }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: '8px' }}>
                  <strong style={{ fontSize: '13px', fontFamily: 'var(--font-mono)' }}>{grp.label}</strong>
                  <Badge variant="neutral" size="sm">{members.length} ROLES</Badge>
                </div>
                <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                  {members.map((m) => {
                    const rKey = m.effective_config_role || m.role;
                    const draft = roleDrafts[rKey] || { primary: '', fallback_1: '', temperature: '0', max_tokens: '8192', thinking: '' };
                    return (
                      <div key={m.role} style={{ display: 'grid', gridTemplateColumns: 'minmax(160px, 1.3fr) minmax(150px, 1.4fr) minmax(140px, 1.2fr) 70px 88px 90px auto', gap: '6px', alignItems: 'center' }}>
                        <span style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', fontWeight: 700 }}>{rKey}</span>
                        <select
                          aria-label={`Primary model for ${rKey}`}
                          disabled={!isAdmin}
                          value={draft.primary}
                          onChange={(e) => updateDraft(rKey, { primary: e.target.value })}
                          style={{ padding: '4px 6px', fontSize: '11px', fontFamily: 'var(--font-mono)', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)' }}
                        >
                          <option value="">(unchanged)</option>
                          {models.map((mod) => (
                            <option key={mod.model_id} value={mod.model_id}>{mod.model_id}</option>
                          ))}
                        </select>
                        <select
                          aria-label={`Fallback 1 for ${rKey}`}
                          disabled={!isAdmin}
                          value={draft.fallback_1}
                          onChange={(e) => updateDraft(rKey, { fallback_1: e.target.value })}
                          style={{ padding: '4px 6px', fontSize: '11px', fontFamily: 'var(--font-mono)', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)' }}
                        >
                          <option value="">No fallback override</option>
                          {models.map((mod) => (
                            <option key={mod.model_id} value={mod.model_id}>{mod.model_id}</option>
                          ))}
                        </select>
                        <input
                          aria-label={`Temp for ${rKey}`}
                          disabled={!isAdmin}
                          type="number"
                          step={0.1}
                          value={draft.temperature}
                          onChange={(e) => updateDraft(rKey, { temperature: e.target.value })}
                          style={{ padding: '4px 6px', fontSize: '11px', fontFamily: 'var(--font-mono)', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)' }}
                        />
                        <input
                          aria-label={`Max tokens for ${rKey}`}
                          disabled={!isAdmin}
                          type="number"
                          step={512}
                          value={draft.max_tokens}
                          onChange={(e) => updateDraft(rKey, { max_tokens: e.target.value })}
                          style={{ padding: '4px 6px', fontSize: '11px', fontFamily: 'var(--font-mono)', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)' }}
                        />
                        <input
                          aria-label={`Thinking for ${rKey}`}
                          disabled={!isAdmin}
                          placeholder="thinking"
                          value={draft.thinking}
                          onChange={(e) => updateDraft(rKey, { thinking: e.target.value })}
                          style={{ padding: '4px 6px', fontSize: '11px', fontFamily: 'var(--font-mono)', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)' }}
                        />
                        <TypewriterButton size="sm" disabled={!isAdmin || busyRole === rKey} onClick={() => handleSaveRole(rKey)}>
                          {busyRole === rKey ? '...' : 'APPLY'}
                        </TypewriterButton>
                      </div>
                    );
                  })}
                </div>
              </div>
            );
          })}
        </div>
      </Card>

      <Card
        header={
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', width: '100%' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px', fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 700 }}>
              <Plus size={15} color="var(--color-brass)" />
              <span>CUSTOM MODEL CATALOG &amp; LIVE PROBE ({models.length} MODELS)</span>
            </div>
          </div>
        }
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
          {isAdmin && (
            <form onSubmit={handleAddModel} style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: '8px', alignItems: 'end' }}>
              <input placeholder="Model ID (e.g. gpt-6-custom)" value={newModel.model_id} onChange={(e) => setNewModel({ ...newModel, model_id: e.target.value })} style={{ padding: '6px 8px', fontSize: '12px', fontFamily: 'var(--font-mono)' }} />
              <select aria-label="Custom model provider" value={newModel.provider} onChange={(e) => setNewModel({ ...newModel, provider: e.target.value })} style={{ padding: '6px 8px', fontSize: '12px', fontFamily: 'var(--font-mono)' }}>
                {(providers.length ? providers : ['openrouter', 'openai', 'anthropic', 'gemini', 'groq', 'deepseek']).map((p) => (
                  <option key={p} value={p}>{p}</option>
                ))}
              </select>
              <input placeholder="Wire model_name" value={newModel.model_name} onChange={(e) => setNewModel({ ...newModel, model_name: e.target.value })} style={{ padding: '6px 8px', fontSize: '12px', fontFamily: 'var(--font-mono)' }} />
              <input placeholder="Base URL (optional)" value={newModel.base_url} onChange={(e) => setNewModel({ ...newModel, base_url: e.target.value })} style={{ padding: '6px 8px', fontSize: '12px', fontFamily: 'var(--font-mono)' }} />
              <input placeholder="API key env (e.g. CUSTOM_KEY)" value={newModel.api_key_env} onChange={(e) => setNewModel({ ...newModel, api_key_env: e.target.value })} style={{ padding: '6px 8px', fontSize: '12px', fontFamily: 'var(--font-mono)' }} />
              <TypewriterButton type="submit" size="sm" variant="primary">REGISTER MODEL</TypewriterButton>
            </form>
          )}

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: '8px' }}>
            {models.map((m) => (
              <div key={m.model_id} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '8px 10px', border: '1px solid var(--color-rule)', borderRadius: '2px', background: 'var(--color-surface)' }}>
                <div style={{ minWidth: 0 }}>
                  <div style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 700, overflow: 'hidden', textOverflow: 'ellipsis' }}>{m.model_id}</div>
                  <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>{m.provider} · roles: {(m.in_use_by || []).length}</div>
                </div>
                <div style={{ display: 'flex', gap: '4px' }}>
                  <TypewriterButton size="sm" disabled={!isAdmin || probingModel === m.model_id} onClick={() => handleProbeModel(m.model_id)}>
                    <Zap size={11} /> TEST
                  </TypewriterButton>
                  {isAdmin && (
                    <button
                      type="button"
                      aria-label={`Delete model ${m.model_id}`}
                      onClick={() => handleDeleteModel(m.model_id)}
                      style={{ background: 'transparent', border: '1px solid var(--color-rule)', color: 'var(--color-loss)', cursor: 'pointer', padding: '4px 6px' }}
                    >
                      <Trash2 size={12} />
                    </button>
                  )}
                </div>
              </div>
            ))}
          </div>
        </div>
      </Card>
    </div>
  );
};
