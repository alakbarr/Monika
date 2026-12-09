import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Check, Cpu } from 'lucide-react';
import { ApiError, api } from '../../../lib/api';
import { useDashboardStore } from '../../../store/dashboardStore';
import type {
  AgentGroupItem,
  AgentRoleMetaItem,
  ModelCatalogEntryItem,
  ModelTestResponse,
  ProviderSpecItem,
} from '../../../types/openapi';
import { useOptionalSettingsConfig } from '../config/settingsConfigHook';
import { SettingsSectionRenderer } from '../config/SettingsSectionRenderer';
import { LLM_RUNTIME_SECTION } from '../config/settingsFieldCatalog';
import { DiscoveryBrowserModal } from './llm/DiscoveryBrowserModal';
import { ModelCatalogSection } from './llm/ModelCatalogSection';
import { ModelEditorModal } from './llm/ModelEditorModal';
import { ProvidersManagerSection } from './llm/ProvidersManagerSection';
import { ReplaceDeleteModal } from './llm/ReplaceDeleteModal';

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

type LlmSubView = 'all' | 'routing' | 'providers' | 'catalog' | 'runtime';

const CATALOG_INITIAL_CAP = 24;
const THINKING_OPTIONS = ['none', 'low', 'medium', 'high', 'xhigh', 'auto'];

const ROLE_HINTS: Record<string, string> = {
  chat_medium: 'Primary interactive Monika chat & command reasoning',
  stage1_fundamental: 'Global macro thesis & cross-asset bias synthesis',
  stage1_escalation: 'Deep escalation reasoning when macro uncertainty is high',
  stage1_delta_revision: 'Fast incremental macro brief updates',
  stage1_shadow_check: 'Lightweight shadow verification of macro consistency',
  stage2_per_asset_primary: 'Lead per-symbol technical & macro trade evaluation',
  stage2_per_asset_secondary: 'Secondary verification pass on candidate setups',
  stage2_prescreen: 'Fast pre-filter rejecting weak setups before deep debate',
  debate_bull: 'Constructive bull-case thesis advocate',
  debate_bear: 'Skeptical bear-case risk challenger',
  debate_judge: 'Final arbitration judge weighing bull vs bear evidence',
  adversarial_check: 'Pre-trade red-team sanity check',
  portfolio_synthesis: 'Cross-asset correlation & portfolio balance review',
  strategy_discovery: 'Autonomous Strategy Lab hypothesis & code generator',
  news_classification: 'High-throughput breaking news impact classifier',
  news_digest: 'Macro news digest synthesizer',
  deep_research_synthesizer: 'Long-form multi-source research report writer',
};

export const LlmSettingsTab: React.FC<LlmSettingsTabProps> = ({ onConfigReloaded }) => {
  const isAuthenticated = useDashboardStore((s) => s.isAuthenticated);
  const cfgCtx = useOptionalSettingsConfig();

  const [subView, setSubView] = useState<LlmSubView>('all');
  const [models, setModels] = useState<ModelCatalogEntryItem[]>([]);
  const [providers, setProviders] = useState<string[]>([]);
  const [providerDetails, setProviderDetails] = useState<ProviderSpecItem[]>([]);
  const [groups, setGroups] = useState<AgentGroupItem[]>([]);
  const [initialRoleDrafts, setInitialRoleDrafts] = useState<Record<string, RoleDraft>>({});
  const [roleDrafts, setRoleDrafts] = useState<Record<string, RoleDraft>>({});
  const [loading, setLoading] = useState(true);
  const [busyRole, setBusyRole] = useState<string | null>(null);
  const [savingBatch, setSavingBatch] = useState(false);
  const [probingModel, setProbingModel] = useState<string | null>(null);
  const [probeResult, setProbeResult] = useState<ModelTestResponse | null>(null);
  const [feedback, setFeedback] = useState<{ type: 'ok' | 'err'; msg: string } | null>(null);

  const [roleSearch, setRoleSearch] = useState('');
  const [catalogSearch, setCatalogSearch] = useState('');
  const [catalogProvider, setCatalogProvider] = useState('all');
  const [showAllModels, setShowAllModels] = useState(false);

  const [editorOpen, setEditorOpen] = useState(false);
  const [editorTarget, setEditorTarget] = useState<ModelCatalogEntryItem | null>(null);
  const [discoveryOpen, setDiscoveryOpen] = useState(false);
  const [discoveryProvider, setDiscoveryProvider] = useState<string | undefined>(undefined);
  const [replaceTarget, setReplaceTarget] = useState<ModelCatalogEntryItem | null>(null);
  const [highlightedFieldId, setHighlightedFieldId] = useState<string | null>(null);

  const [newModel, setNewModel] = useState({
    model_id: '',
    provider: 'openrouter',
    model_name: '',
    base_url: '',
    api_key_env: '',
    context_window: '128000',
    max_output_tokens: '8192',
  });

  useEffect(() => {
    if (!cfgCtx?.focusTarget || cfgCtx.focusTarget.tab !== 'settings_llm') return;
    const sec = cfgCtx.focusTarget.sectionId;
    if (sec === 'routing' || sec === 'providers' || sec === 'catalog') {
      setSubView(sec);
    } else if (sec === 'llm_runtime') {
      setSubView('runtime');
    }
    if (cfgCtx.focusTarget.fieldId) {
      setHighlightedFieldId(cfgCtx.focusTarget.fieldId);
      const timer = window.setTimeout(() => setHighlightedFieldId(null), 2600);
      cfgCtx.clearFocusTarget();
      return () => window.clearTimeout(timer);
    }
    cfgCtx.clearFocusTarget();
  }, [cfgCtx]);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [catRes, hierRes, provRes] = await Promise.all([
        api.configModels(),
        api.agentsHierarchy(),
        api.configProviders().catch(() => ({ providers: [], count: 0 })),
      ]);
      setModels(catRes.models || []);
      setProviders(catRes.providers || []);
      setProviderDetails(provRes.providers || []);
      const gList = hierRes.groups || [];
      setGroups(gList);
      const nextDrafts: Record<string, RoleDraft> = {};
      const addMeta = (m: AgentRoleMetaItem) => {
        const key = m.effective_config_role || m.role;
        if (!key || nextDrafts[key]) return;
        nextDrafts[key] = {
          primary: m.primary_model || '',
          fallback_1: m.fallback_1 || '',
          temperature: m.temperature !== null && m.temperature !== undefined ? String(m.temperature) : '0',
          max_tokens: m.max_tokens !== null && m.max_tokens !== undefined ? String(m.max_tokens) : '8192',
          thinking: typeof m.thinking === 'string' ? m.thinking : 'none',
        };
      };
      for (const grp of gList) {
        if (grp.lead) addMeta(grp.lead);
        for (const sub of grp.subagents || []) addMeta(sub);
      }
      setRoleDrafts(nextDrafts);
      setInitialRoleDrafts(JSON.parse(JSON.stringify(nextDrafts)));
    } catch (err) {
      setFeedback({ type: 'err', msg: err instanceof Error ? err.message : 'Failed loading LLM catalog & roles.' });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadData();
    const onCatalogEvent = () => {
      void loadData();
    };
    window.addEventListener('monika:catalog-updated', onCatalogEvent);
    return () => window.removeEventListener('monika:catalog-updated', onCatalogEvent);
  }, [loadData]);

  const updateDraft = (roleKey: string, patch: Partial<RoleDraft>) => {
    setRoleDrafts((prev) => ({
      ...prev,
      [roleKey]: { ...prev[roleKey], ...patch },
    }));
  };

  const dirtyRoleKeys = useMemo(
    () =>
      Object.keys(roleDrafts).filter(
        (k) => JSON.stringify(roleDrafts[k]) !== JSON.stringify(initialRoleDrafts[k]),
      ),
    [roleDrafts, initialRoleDrafts],
  );

  const patchSingleRole = async (roleKey: string) => {
    const d = roleDrafts[roleKey];
    const tempTrim = d.temperature.trim();
    const tempNum = tempTrim === '' ? NaN : Number(tempTrim);
    const maxTokNum = Number(d.max_tokens);
    await api.patchTaskRole(roleKey, {
      primary: d.primary || null,
      fallback_1: d.fallback_1 || null,
      temperature: Number.isFinite(tempNum) ? tempNum : null,
      max_tokens: Number.isFinite(maxTokNum) && maxTokNum > 0 ? Math.trunc(maxTokNum) : null,
      thinking: d.thinking,
      reason: `Updated ${roleKey} via Settings -> LLM`,
    });
  };

  const handleSaveRole = async (roleKey: string) => {
    setBusyRole(roleKey);
    setFeedback(null);
    try {
      await patchSingleRole(roleKey);
      setFeedback({ type: 'ok', msg: `Role '${roleKey}' updated and hot-reloaded.` });
      await loadData();
      onConfigReloaded?.();
    } catch (err) {
      setFeedback({ type: 'err', msg: err instanceof Error ? err.message : `Failed updating role '${roleKey}'.` });
    } finally {
      setBusyRole(null);
    }
  };

  const handleApplyAllDirtyRoles = async () => {
    setSavingBatch(true);
    setFeedback(null);
    try {
      for (const rk of dirtyRoleKeys) {
        await patchSingleRole(rk);
      }
      setFeedback({ type: 'ok', msg: `Updated ${dirtyRoleKeys.length} task role(s) and hot-reloaded.` });
      await loadData();
      onConfigReloaded?.();
    } catch (err) {
      setFeedback({ type: 'err', msg: err instanceof Error ? err.message : 'Batch role update failed.' });
    } finally {
      setSavingBatch(false);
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

  const handleRequestDeleteModel = async (m: ModelCatalogEntryItem) => {
    setFeedback(null);
    try {
      await api.deleteCustomModel(m.model_id);
      setFeedback({ type: 'ok', msg: `Deleted model '${m.model_id}'.` });
      await loadData();
      onConfigReloaded?.();
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setReplaceTarget(m);
      }
      setFeedback({ type: 'err', msg: err instanceof Error ? err.message : `Cannot delete '${m.model_id}'.` });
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

  const handleRefreshWithFeedback = async (msg: string) => {
    setFeedback({ type: 'ok', msg });
    await loadData();
    onConfigReloaded?.();
  };

  const distinctCatalogProviders = useMemo(
    () => Array.from(new Set(models.map((m) => m.provider).filter((p): p is string => Boolean(p)))).sort(),
    [models],
  );

  const normalizedRoleQuery = roleSearch.trim().toLowerCase();
  const normalizedCatalogQuery = catalogSearch.trim().toLowerCase();

  const filteredCatalog = useMemo(
    () =>
      models.filter((m) => {
        const prov = m.provider || '';
        const matchesProv = catalogProvider === 'all' || prov === catalogProvider;
        const matchesQuery =
          !normalizedCatalogQuery ||
          m.model_id.toLowerCase().includes(normalizedCatalogQuery) ||
          prov.toLowerCase().includes(normalizedCatalogQuery);
        return matchesProv && matchesQuery;
      }),
    [models, catalogProvider, normalizedCatalogQuery],
  );

  const isCatalogFiltered = Boolean(normalizedCatalogQuery) || catalogProvider !== 'all';
  const displayedCatalog =
    !isCatalogFiltered && !showAllModels && filteredCatalog.length > CATALOG_INITIAL_CAP
      ? filteredCatalog.slice(0, CATALOG_INITIAL_CAP)
      : filteredCatalog;

  if (loading) {
    return <div style={{ padding: '16px', fontFamily: 'var(--font-mono)', fontSize: '12px', color: 'var(--color-ink-muted)' }}>Loading LLM Catalog &amp; Task Roles...</div>;
  }

  const showProviders = (subView === 'all' || subView === 'providers') && providerDetails.length > 0;
  const showRouting = subView === 'all' || subView === 'routing';
  const showCatalog = subView === 'all' || subView === 'catalog';
  const showRuntime = (subView === 'all' || subView === 'runtime') && Boolean(cfgCtx);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <div className="ws-toolbar" style={{ flexWrap: 'wrap' }}>
        <div className="ws-seg-group" role="tablist" aria-label="LLM settings view">
          {([
            { id: 'all', label: 'All Sections' },
            { id: 'providers', label: `Providers (${providerDetails.length})` },
            { id: 'routing', label: 'Task Routing' },
            { id: 'catalog', label: `Model Catalog (${models.length})` },
            ...(cfgCtx ? [{ id: 'runtime', label: 'Runtime & Cache' }] : []),
          ] as Array<{ id: LlmSubView; label: string }>).map((tab) => (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={subView === tab.id}
              className={`ws-seg-btn ${subView === tab.id ? 'ws-seg-btn--active' : ''}`}
              onClick={() => setSubView(tab.id)}
            >
              {tab.label}
            </button>
          ))}
        </div>

        {isAuthenticated && dirtyRoleKeys.length > 0 && (
          <button
            type="button"
            className="ws-btn-primary"
            disabled={savingBatch}
            onClick={() => void handleApplyAllDirtyRoles()}
          >
            <Check size={12} /> {savingBatch ? 'Applying...' : `Apply ${dirtyRoleKeys.length} Role Change(s)`}
          </button>
        )}
      </div>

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

      {probeResult && (
        <div
          style={{
            padding: '10px 14px',
            border: `1px solid ${probeResult.ok ? 'var(--color-gain-border)' : 'var(--color-loss-border)'}`,
            background: probeResult.ok ? 'var(--color-gain-bg)' : 'var(--color-loss-bg)',
            color: probeResult.ok ? 'var(--color-gain)' : 'var(--color-loss)',
            borderRadius: '10px',
            fontFamily: 'var(--font-mono)',
            fontSize: '12px',
          }}
        >
          PROBE <b>{probeResult.model_id}</b> ({probeResult.provider || 'unknown'}): {probeResult.ok ? `OK (${probeResult.latency_ms}ms) → "${probeResult.preview}"` : `FAIL (${probeResult.latency_ms}ms) → ${probeResult.error}`}
        </div>
      )}

      {showProviders && (
        <ProvidersManagerSection
          canEdit={isAuthenticated}
          providers={providerDetails}
          onChanged={loadData}
          onFeedback={setFeedback}
          onNavigateCredential={cfgCtx?.navigateToCredential}
          onOpenDiscovery={(pid) => {
            setDiscoveryProvider(pid);
            setDiscoveryOpen(true);
          }}
        />
      )}

      {showRouting && (
        <div className="ws-surface">
          <div className="ws-section-head">
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <Cpu size={14} color="var(--color-warn)" />
              <span className="ws-section-title">AGENT TASK ROLE ROUTING BY GROUP</span>
            </div>
            <input
              type="search"
              aria-label="Filter routing roles"
              placeholder="Filter roles..."
              value={roleSearch}
              onChange={(e) => setRoleSearch(e.target.value)}
              className="ws-field-control"
              style={{ width: '200px', fontFamily: 'var(--font-mono)' }}
            />
          </div>

          <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
            {groups.map((grp) => {
              const members: AgentRoleMetaItem[] = [
                ...(grp.lead ? [grp.lead] : []),
                ...(grp.subagents || []),
              ].filter((m) => {
                if (!normalizedRoleQuery) return true;
                const rKey = (m.effective_config_role || m.role).toLowerCase();
                return rKey.includes(normalizedRoleQuery) || grp.label.toLowerCase().includes(normalizedRoleQuery);
              });

              if (normalizedRoleQuery && members.length === 0) return null;

              return (
                <div
                  key={grp.group_id}
                  style={{
                    border: '1px solid var(--color-rule-soft)',
                    borderRadius: '10px',
                    padding: '12px 14px',
                    background: 'var(--color-well)',
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '10px' }}>
                    <strong style={{ fontSize: '12.5px', fontWeight: 700, color: 'var(--color-ink)' }}>{grp.label}</strong>
                    <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>{members.length} ROLES</span>
                  </div>

                  {members.length > 0 && (
                    <div style={{ overflowX: 'auto' }}>
                      <div
                        className="ws-llm-role-grid"
                        style={{
                          paddingBottom: '6px',
                          marginBottom: '8px',
                          borderBottom: '1px solid var(--color-rule-soft)',
                          fontSize: '11px',
                          fontWeight: 600,
                          color: 'var(--color-ink-muted)',
                        }}
                      >
                        <span>Role</span>
                        <span>Primary Model</span>
                        <span>Fallback 1</span>
                        <span>Temp</span>
                        <span>Max Tokens</span>
                        <span>Thinking</span>
                        <span>Action</span>
                      </div>

                      <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                        {members.map((m) => {
                          const rKey = m.effective_config_role || m.role;
                          const draft = roleDrafts[rKey];
                          const isDirty = dirtyRoleKeys.includes(rKey);
                          const thinkingChoices = THINKING_OPTIONS.includes(draft.thinking)
                            ? THINKING_OPTIONS
                            : [...THINKING_OPTIONS, draft.thinking].filter(Boolean);
                          return (
                            <div
                              key={m.role}
                              className="ws-llm-role-grid"
                              style={isDirty ? { background: 'var(--color-warn-bg)', borderRadius: '8px', padding: '4px 6px', margin: '0 -6px' } : undefined}
                            >
                              <div style={{ minWidth: 0 }}>
                                <div style={{ display: 'flex', alignItems: 'center', gap: '5px', fontFamily: 'var(--font-mono)', fontSize: '11.5px', fontWeight: 700, color: 'var(--color-ink)' }}>
                                  {isDirty && <span className="ws-dirty-dot" />}
                                  <span>{rKey}</span>
                                </div>
                                {ROLE_HINTS[rKey] && (
                                  <div style={{ fontSize: '10.5px', color: 'var(--color-ink-muted)', lineHeight: 1.3 }}>{ROLE_HINTS[rKey]}</div>
                                )}
                              </div>
                              <select
                                aria-label={`Primary model for ${rKey}`}
                                disabled={!isAuthenticated}
                                value={draft.primary}
                                onChange={(e) => updateDraft(rKey, { primary: e.target.value })}
                                className="ws-field-control ws-field-control--full"
                                style={{ background: 'var(--color-canvas)', fontSize: '11.5px', fontFamily: 'var(--font-mono)' }}
                              >
                                <option value="">(unchanged)</option>
                                {draft.primary && !models.some((mod) => mod.model_id === draft.primary) && (
                                  <option value={draft.primary}>{draft.primary}</option>
                                )}
                                {models.map((mod) => (
                                  <option key={mod.model_id} value={mod.model_id}>{mod.model_id}</option>
                                ))}
                              </select>
                              <select
                                aria-label={`Fallback 1 for ${rKey}`}
                                disabled={!isAuthenticated}
                                value={draft.fallback_1}
                                onChange={(e) => updateDraft(rKey, { fallback_1: e.target.value })}
                                className="ws-field-control ws-field-control--full"
                                style={{ background: 'var(--color-canvas)', fontSize: '11.5px', fontFamily: 'var(--font-mono)' }}
                              >
                                <option value="">No fallback</option>
                                {draft.fallback_1 && !models.some((mod) => mod.model_id === draft.fallback_1) && (
                                  <option value={draft.fallback_1}>{draft.fallback_1}</option>
                                )}
                                {models.map((mod) => (
                                  <option key={mod.model_id} value={mod.model_id}>{mod.model_id}</option>
                                ))}
                              </select>
                              <input
                                aria-label={`Temp for ${rKey}`}
                                disabled={!isAuthenticated}
                                type="number"
                                step={0.1}
                                value={draft.temperature}
                                onChange={(e) => updateDraft(rKey, { temperature: e.target.value })}
                                className="ws-field-control ws-field-control--full tabular-nums"
                                style={{ background: 'var(--color-canvas)', fontSize: '11.5px', fontFamily: 'var(--font-mono)' }}
                              />
                              <input
                                aria-label={`Max tokens for ${rKey}`}
                                disabled={!isAuthenticated}
                                type="number"
                                step={512}
                                value={draft.max_tokens}
                                onChange={(e) => updateDraft(rKey, { max_tokens: e.target.value })}
                                className="ws-field-control ws-field-control--full tabular-nums"
                                style={{ background: 'var(--color-canvas)', fontSize: '11.5px', fontFamily: 'var(--font-mono)' }}
                              />
                              <select
                                aria-label={`Thinking for ${rKey}`}
                                disabled={!isAuthenticated}
                                value={draft.thinking}
                                onChange={(e) => updateDraft(rKey, { thinking: e.target.value })}
                                className="ws-field-control ws-field-control--full"
                                style={{ background: 'var(--color-canvas)', fontSize: '11.5px', fontFamily: 'var(--font-mono)' }}
                              >
                                {thinkingChoices.map((lvl) => (
                                  <option key={lvl} value={lvl}>{lvl}</option>
                                ))}
                              </select>
                              <button
                                type="button"
                                className={isDirty ? 'ws-btn-primary' : 'ws-btn-subtle'}
                                disabled={!isAuthenticated || busyRole === rKey}
                                onClick={() => void handleSaveRole(rKey)}
                                style={{ justifyContent: 'center' }}
                              >
                                {busyRole === rKey ? '...' : 'APPLY'}
                              </button>
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}

      {showCatalog && (
        <ModelCatalogSection
          canEdit={isAuthenticated}
          models={models}
          displayedCatalog={displayedCatalog}
          filteredCount={filteredCatalog.length}
          isCatalogFiltered={isCatalogFiltered}
          showAllModels={showAllModels}
          setShowAllModels={setShowAllModels}
          catalogSearch={catalogSearch}
          setCatalogSearch={setCatalogSearch}
          catalogProvider={catalogProvider}
          setCatalogProvider={setCatalogProvider}
          distinctCatalogProviders={distinctCatalogProviders}
          providers={providers}
          newModel={newModel}
          setNewModel={setNewModel}
          probingModel={probingModel}
          onAddModel={handleAddModel}
          onProbeModel={handleProbeModel}
          onRequestDeleteModel={handleRequestDeleteModel}
          onOpenReplaceModel={(m) => setReplaceTarget(m)}
          onOpenAdvancedCreate={() => {
            setEditorTarget(null);
            setEditorOpen(true);
          }}
          onOpenEditModel={(m) => {
            setEditorTarget(m);
            setEditorOpen(true);
          }}
          onOpenDiscovery={() => {
            setDiscoveryProvider(undefined);
            setDiscoveryOpen(true);
          }}
          initialCap={CATALOG_INITIAL_CAP}
        />
      )}

      {showRuntime && cfgCtx && (
        <div className="ws-surface">
          <div className="ws-section-body" style={{ padding: '20px 22px' }}>
            <SettingsSectionRenderer
              section={LLM_RUNTIME_SECTION}
              canEdit={cfgCtx.isAuthenticated}
              getFieldValue={cfgCtx.getFieldValue}
              updateField={cfgCtx.updateField}
              dirtyPathSet={cfgCtx.dirtyPathSet}
              validationErrors={cfgCtx.validationErrors}
              highlightedFieldId={highlightedFieldId}
              onNavigateCredential={cfgCtx.navigateToCredential}
            />
          </div>
        </div>
      )}

      <ModelEditorModal
        isOpen={editorOpen}
        providers={providers}
        initialModel={editorTarget}
        onClose={() => setEditorOpen(false)}
        onSaved={handleRefreshWithFeedback}
        onError={(msg) => setFeedback({ type: 'err', msg })}
      />

      <DiscoveryBrowserModal
        isOpen={discoveryOpen}
        canEdit={isAuthenticated}
        initialProvider={discoveryProvider}
        onClose={() => setDiscoveryOpen(false)}
        onImported={handleRefreshWithFeedback}
        onError={(msg) => setFeedback({ type: 'err', msg })}
      />

      <ReplaceDeleteModal
        targetModel={replaceTarget}
        catalogModels={models}
        onClose={() => setReplaceTarget(null)}
        onDeleted={handleRefreshWithFeedback}
        onError={(msg) => setFeedback({ type: 'err', msg })}
      />
    </div>
  );
};
