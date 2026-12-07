import React, { useState } from 'react';
import { Plus, Trash2, Zap } from 'lucide-react';
import type { ModelCatalogEntryItem } from '../../../../types/openapi';

interface NewModelQuickDraft {
  model_id: string;
  provider: string;
  model_name: string;
  base_url: string;
  api_key_env: string;
  context_window: string;
  max_output_tokens: string;
}

interface ModelCatalogSectionProps {
  isAdmin: boolean;
  models: ModelCatalogEntryItem[];
  displayedCatalog: ModelCatalogEntryItem[];
  filteredCount: number;
  isCatalogFiltered: boolean;
  showAllModels: boolean;
  setShowAllModels: React.Dispatch<React.SetStateAction<boolean>>;
  catalogSearch: string;
  setCatalogSearch: (v: string) => void;
  catalogProvider: string;
  setCatalogProvider: (v: string) => void;
  distinctCatalogProviders: string[];
  providers: string[];
  newModel: NewModelQuickDraft;
  setNewModel: React.Dispatch<React.SetStateAction<NewModelQuickDraft>>;
  probingModel: string | null;
  onAddModel: (e: React.FormEvent) => void;
  onProbeModel: (modelId: string) => void;
  onRequestDeleteModel: (m: ModelCatalogEntryItem) => void;
  onOpenReplaceModel: (m: ModelCatalogEntryItem) => void;
  onOpenAdvancedCreate: () => void;
  onOpenEditModel: (m: ModelCatalogEntryItem) => void;
  onOpenDiscovery: () => void;
  initialCap: number;
}

function fmtTokens(n: number | null | undefined): string {
  if (!n) return '—';
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000) return `${Math.round(n / 1_000)}K`;
  return String(n);
}

export const ModelCatalogSection: React.FC<ModelCatalogSectionProps> = ({
  isAdmin,
  models,
  displayedCatalog,
  filteredCount,
  isCatalogFiltered,
  showAllModels,
  setShowAllModels,
  catalogSearch,
  setCatalogSearch,
  catalogProvider,
  setCatalogProvider,
  distinctCatalogProviders,
  providers,
  newModel,
  setNewModel,
  probingModel,
  onAddModel,
  onProbeModel,
  onRequestDeleteModel,
  onOpenReplaceModel,
  onOpenAdvancedCreate,
  onOpenEditModel,
  onOpenDiscovery,
  initialCap,
}) => {
  const [showQuickAdd, setShowQuickAdd] = useState(false);

  return (
    <div className="ws-surface">
      <div className="ws-section-head">
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          <Plus size={14} color="var(--color-warn)" />
          <span className="ws-section-title">CUSTOM MODEL CATALOG &amp; LIVE PROBE ({models.length} MODELS)</span>
        </div>
        <div className="ws-toolbar-group" style={{ flexWrap: 'wrap' }}>
          <button type="button" className="ws-btn-subtle" onClick={onOpenDiscovery}>DISCOVERY</button>
          {isAdmin && (
            <>
              <button type="button" className="ws-btn-subtle" onClick={() => setShowQuickAdd((v) => !v)}>
                {showQuickAdd ? 'HIDE QUICK ADD' : '+ QUICK ADD'}
              </button>
              <button type="button" className="ws-btn-primary" onClick={onOpenAdvancedCreate}>
                + ADVANCED MODEL
              </button>
            </>
          )}
          {models.length > 0 && (
            <>
              <input
                type="search"
                aria-label="Search catalog models"
                placeholder="Search models..."
                value={catalogSearch}
                onChange={(e) => setCatalogSearch(e.target.value)}
                className="ws-field-control"
                style={{ width: '190px', fontFamily: 'var(--font-mono)' }}
              />
              <select
                aria-label="Filter catalog provider"
                value={catalogProvider}
                onChange={(e) => setCatalogProvider(e.target.value)}
                className="ws-field-control"
                style={{ fontFamily: 'var(--font-mono)' }}
              >
                <option value="all">All Providers ({distinctCatalogProviders.length})</option>
                {distinctCatalogProviders.map((p) => (
                  <option key={p} value={p}>{p}</option>
                ))}
              </select>
            </>
          )}
        </div>
      </div>

      <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
        {isAdmin && showQuickAdd && (
          <form
            onSubmit={onAddModel}
            style={{
              padding: '12px',
              borderRadius: '10px',
              border: '1px solid var(--color-rule-soft)',
              background: 'var(--color-well)',
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))',
              gap: '8px',
              alignItems: 'center',
            }}
          >
            <input
              placeholder="Model ID (e.g. gpt-6-custom)"
              value={newModel.model_id}
              onChange={(e) => setNewModel({ ...newModel, model_id: e.target.value })}
              className="ws-field-control ws-field-control--full"
              style={{ fontFamily: 'var(--font-mono)' }}
            />
            <select
              aria-label="Custom model provider"
              value={newModel.provider}
              onChange={(e) => setNewModel({ ...newModel, provider: e.target.value })}
              className="ws-field-control ws-field-control--full"
              style={{ fontFamily: 'var(--font-mono)' }}
            >
              {(providers.length ? providers : ['openrouter', 'openai', 'anthropic', 'gemini', 'groq', 'deepseek']).map((p) => (
                <option key={p} value={p}>{p}</option>
              ))}
            </select>
            <input
              placeholder="Wire model_name"
              value={newModel.model_name}
              onChange={(e) => setNewModel({ ...newModel, model_name: e.target.value })}
              className="ws-field-control ws-field-control--full"
              style={{ fontFamily: 'var(--font-mono)' }}
            />
            <input
              placeholder="Base URL (optional)"
              value={newModel.base_url}
              onChange={(e) => setNewModel({ ...newModel, base_url: e.target.value })}
              className="ws-field-control ws-field-control--full"
              style={{ fontFamily: 'var(--font-mono)' }}
            />
            <input
              placeholder="API key env (e.g. CUSTOM_KEY)"
              value={newModel.api_key_env}
              onChange={(e) => setNewModel({ ...newModel, api_key_env: e.target.value })}
              className="ws-field-control ws-field-control--full"
              style={{ fontFamily: 'var(--font-mono)' }}
            />
            <button type="submit" className="ws-btn-primary">REGISTER MODEL</button>
          </form>
        )}

        {displayedCatalog.length === 0 && models.length > 0 ? (
          <div style={{ padding: '16px', textAlign: 'center', fontSize: '12px', color: 'var(--color-ink-muted)' }}>
            No catalog models match the current filter.
          </div>
        ) : (
          <div style={{ overflowX: 'auto', border: '1px solid var(--color-rule-soft)', borderRadius: '10px' }}>
            <table className="ws-clean-table tabular-nums">
              <thead>
                <tr>
                  <th style={{ textAlign: 'left' }}>Model ID</th>
                  <th style={{ textAlign: 'left' }}>Provider</th>
                  <th style={{ textAlign: 'left' }}>Context / Out</th>
                  <th style={{ textAlign: 'left' }}>Capabilities</th>
                  <th style={{ textAlign: 'center' }}>Roles</th>
                  <th style={{ textAlign: 'right' }}>Actions</th>
                </tr>
              </thead>
              <tbody>
                {displayedCatalog.map((m) => {
                  const roleCount = (m.in_use_by || []).length;
                  return (
                    <tr key={m.model_id}>
                      <td>
                        <div style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 700, color: 'var(--color-ink)', wordBreak: 'break-word' }}>
                          {m.model_id}
                        </div>
                        {m.deprecated && (
                          <span className="ws-pill ws-pill--warn" style={{ fontSize: '9.5px', marginTop: '3px' }}>DEPRECATED</span>
                        )}
                      </td>
                      <td>
                        <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)', fontSize: '11px' }}>{m.provider}</span>
                      </td>
                      <td style={{ fontFamily: 'var(--font-mono)', fontSize: '11.5px', color: 'var(--color-ink-muted)', whiteSpace: 'nowrap' }}>
                        {fmtTokens(m.context_window)} / {fmtTokens(m.max_output_tokens)}
                      </td>
                      <td>
                        <div style={{ display: 'flex', gap: '4px', flexWrap: 'wrap' }}>
                          {m.supports_tool_calling && <span className="ws-pill" style={{ fontSize: '10px' }}>Tools</span>}
                          {m.supports_caching && <span className="ws-pill" style={{ fontSize: '10px' }}>Cache</span>}
                          {m.supports_vision && <span className="ws-pill" style={{ fontSize: '10px' }}>Vision</span>}
                        </div>
                      </td>
                      <td style={{ textAlign: 'center', fontFamily: 'var(--font-mono)', fontWeight: roleCount > 0 ? 700 : 400, color: roleCount > 0 ? 'var(--color-ink)' : 'var(--color-ink-muted)' }}>
                        {roleCount}
                      </td>
                      <td style={{ textAlign: 'right' }}>
                        <div style={{ display: 'inline-flex', gap: '6px', alignItems: 'center' }}>
                          <button
                            type="button"
                            className="ws-btn-subtle"
                            disabled={!isAdmin || probingModel === m.model_id}
                            onClick={() => onProbeModel(m.model_id)}
                          >
                            <Zap size={11} /> TEST
                          </button>
                          {isAdmin && (
                            <>
                              <button
                                type="button"
                                className="ws-btn-subtle"
                                aria-label={`Edit model ${m.model_id}`}
                                onClick={() => onOpenEditModel(m)}
                              >
                                EDIT
                              </button>
                              {roleCount > 0 && (
                                <button
                                  type="button"
                                  className="ws-btn-subtle"
                                  aria-label={`Replace model ${m.model_id}`}
                                  onClick={() => onOpenReplaceModel(m)}
                                >
                                  REPLACE
                                </button>
                              )}
                              <button
                                type="button"
                                aria-label={`Delete model ${m.model_id}`}
                                onClick={() => onRequestDeleteModel(m)}
                                className="ws-icon-btn"
                                style={{ color: 'var(--color-loss)' }}
                              >
                                <Trash2 size={12} />
                              </button>
                            </>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}

        {!isCatalogFiltered && filteredCount > initialCap && (
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', paddingTop: '6px', borderTop: '1px solid var(--color-rule-soft)' }}>
            <span style={{ fontSize: '11.5px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
              Showing {displayedCatalog.length} of {filteredCount} models
            </span>
            <button type="button" className="ws-btn-subtle" onClick={() => setShowAllModels((v) => !v)}>
              {showAllModels ? `Show Less (${initialCap})` : `Show All (${filteredCount})`}
            </button>
          </div>
        )}
      </div>
    </div>
  );
};
