import React, { useEffect, useState } from 'react';
import { X } from 'lucide-react';
import { api } from '../../../../lib/api';
import { formatErrorMessage } from '../../../../lib/safeCollection';
import type { ModelCatalogEntryItem } from '../../../../types/openapi';

interface ModelEditorModalProps {
  isOpen: boolean;
  providers: string[];
  initialModel: ModelCatalogEntryItem | null;
  onClose: () => void;
  onSaved: (msg: string) => Promise<void>;
  onError: (msg: string) => void;
}

export const ModelEditorModal: React.FC<ModelEditorModalProps> = ({
  isOpen,
  providers,
  initialModel,
  onClose,
  onSaved,
  onError,
}) => {
  const isEdit = Boolean(initialModel);
  const [modelId, setModelId] = useState('');
  const [provider, setProvider] = useState('openrouter');
  const [wireModel, setWireModel] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [costTier, setCostTier] = useState('balanced');
  const [contextWindow, setContextWindow] = useState('128000');
  const [maxOutputTokens, setMaxOutputTokens] = useState('8192');
  const [inputPer1m, setInputPer1m] = useState('0');
  const [outputPer1m, setOutputPer1m] = useState('0');
  const [isFree, setIsFree] = useState(false);
  const [baseUrl, setBaseUrl] = useState('');
  const [apiKeyEnv, setApiKeyEnv] = useState('');
  const [defaultThinking, setDefaultThinking] = useState('none');
  const [aliases, setAliases] = useState('');
  const [tags, setTags] = useState('');
  const [supportsTools, setSupportsTools] = useState(true);
  const [supportsCaching, setSupportsCaching] = useState(false);
  const [supportsVision, setSupportsVision] = useState(false);
  const [deprecated, setDeprecated] = useState(false);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!isOpen) return;
    if (initialModel) {
      const pr = initialModel.pricing || {};
      setModelId(initialModel.model_id);
      setProvider(initialModel.provider || providers[0] || 'openrouter');
      setWireModel(initialModel.wire_model || initialModel.model_name || initialModel.model_id);
      setDisplayName(initialModel.display_name || '');
      setCostTier(initialModel.cost_tier || 'balanced');
      setContextWindow(String(initialModel.context_window ?? 128000));
      setMaxOutputTokens(String(initialModel.max_output_tokens ?? 8192));
      setInputPer1m(String(pr.input_per_1m ?? 0));
      setOutputPer1m(String(pr.output_per_1m ?? 0));
      setIsFree(Boolean(pr.is_free));
      setBaseUrl(initialModel.base_url || '');
      setApiKeyEnv(initialModel.api_key_env || '');
      setDefaultThinking(initialModel.default_thinking || 'none');
      setAliases((initialModel.aliases || []).join(', '));
      setTags((initialModel.tags || []).join(', '));
      setSupportsTools(Boolean(initialModel.supports_tool_calling ?? true));
      setSupportsCaching(Boolean(initialModel.supports_caching));
      setSupportsVision(Boolean(initialModel.supports_vision));
      setDeprecated(Boolean(initialModel.deprecated));
    } else {
      setModelId('');
      setProvider(providers[0] || 'openrouter');
      setWireModel('');
      setDisplayName('');
      setCostTier('balanced');
      setContextWindow('128000');
      setMaxOutputTokens('8192');
      setInputPer1m('0');
      setOutputPer1m('0');
      setIsFree(false);
      setBaseUrl('');
      setApiKeyEnv('');
      setDefaultThinking('none');
      setAliases('');
      setTags('');
      setSupportsTools(true);
      setSupportsCaching(false);
      setSupportsVision(false);
      setDeprecated(false);
    }
  }, [isOpen, initialModel, providers]);

  if (!isOpen) return null;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleanId = modelId.trim();
    if (!cleanId) {
      onError('Model ID is required.');
      return;
    }
    setSaving(true);
    try {
      const aliasList = aliases.split(',').map((s) => s.trim()).filter(Boolean);
      const tagList = tags.split(',').map((s) => s.trim()).filter(Boolean);
      const common = {
        provider: provider.trim(),
        wire_model: wireModel.trim() || cleanId,
        display_name: displayName.trim() || null,
        cost_tier: costTier,
        context_window: Number(contextWindow),
        max_output_tokens: Number(maxOutputTokens),
        input_per_1m: Number(inputPer1m),
        output_per_1m: Number(outputPer1m),
        is_free: isFree,
        base_url: baseUrl.trim() || null,
        api_key_env: apiKeyEnv.trim() || null,
        default_thinking: defaultThinking,
        aliases: aliasList,
        tags: tagList,
        supports_tool_calling: supportsTools,
        supports_caching: supportsCaching,
        supports_vision: supportsVision,
        deprecated,
      };
      if (isEdit) {
        await api.updateCustomModel(cleanId, common);
      } else {
        await api.upsertCustomModel({ model_id: cleanId, ...common });
      }
      onClose();
      await onSaved(`Saved model '${cleanId}'.`);
    } catch (err) {
      onError(formatErrorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Model Editor"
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
      <div
        className="ws-surface"
        style={{ width: '100%', maxWidth: '680px', maxHeight: '90vh', overflowY: 'auto', padding: '18px' }}
      >
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '12px' }}>
          <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '13px' }}>
            {isEdit ? `EDIT MODEL: ${initialModel?.model_id}` : 'REGISTER ADVANCED MODEL'}
          </strong>
          <button type="button" aria-label="Close model editor" className="ws-icon-btn" onClick={onClose}>
            <X size={14} />
          </button>
        </div>

        <form onSubmit={handleSubmit} style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))', gap: '10px' }}>
          <input
            aria-label="Editor Model ID"
            placeholder="Model ID"
            disabled={isEdit}
            value={modelId}
            onChange={(e) => setModelId(e.target.value)}
            className="ws-field-control ws-field-control--full"
          />
          <select
            aria-label="Editor Provider"
            value={provider}
            onChange={(e) => setProvider(e.target.value)}
            className="ws-field-control ws-field-control--full"
          >
            {providers.map((p) => (
              <option key={p} value={p}>{p}</option>
            ))}
          </select>
          <input
            aria-label="Editor Wire Model"
            placeholder="Wire model"
            value={wireModel}
            onChange={(e) => setWireModel(e.target.value)}
            className="ws-field-control ws-field-control--full"
          />
          <input
            aria-label="Editor Display Name"
            placeholder="Display name"
            value={displayName}
            onChange={(e) => setDisplayName(e.target.value)}
            className="ws-field-control ws-field-control--full"
          />
          <select
            aria-label="Editor Cost Tier"
            value={costTier}
            onChange={(e) => setCostTier(e.target.value)}
            className="ws-field-control ws-field-control--full"
          >
            <option value="free">free</option>
            <option value="cheap">cheap</option>
            <option value="balanced">balanced</option>
            <option value="premium">premium</option>
            <option value="subscription">subscription</option>
          </select>
          <input
            aria-label="Editor Context Window"
            type="number"
            value={contextWindow}
            onChange={(e) => setContextWindow(e.target.value)}
            className="ws-field-control ws-field-control--full"
          />
          <input
            aria-label="Editor Max Output"
            type="number"
            value={maxOutputTokens}
            onChange={(e) => setMaxOutputTokens(e.target.value)}
            className="ws-field-control ws-field-control--full"
          />
          <input
            aria-label="Editor Input $/1M"
            type="number"
            step="0.0001"
            value={inputPer1m}
            onChange={(e) => setInputPer1m(e.target.value)}
            className="ws-field-control ws-field-control--full"
          />
          <input
            aria-label="Editor Output $/1M"
            type="number"
            step="0.0001"
            value={outputPer1m}
            onChange={(e) => setOutputPer1m(e.target.value)}
            className="ws-field-control ws-field-control--full"
          />
          <input
            aria-label="Editor Base URL"
            placeholder="Base URL override"
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
            className="ws-field-control ws-field-control--full"
          />
          <input
            aria-label="Editor API Key Env"
            placeholder="API key env override"
            value={apiKeyEnv}
            onChange={(e) => setApiKeyEnv(e.target.value)}
            className="ws-field-control ws-field-control--full"
          />
          <input
            aria-label="Editor Aliases"
            placeholder="Aliases (comma separated)"
            value={aliases}
            onChange={(e) => setAliases(e.target.value)}
            className="ws-field-control ws-field-control--full"
          />
          <input
            aria-label="Editor Tags"
            placeholder="Tags (comma separated)"
            value={tags}
            onChange={(e) => setTags(e.target.value)}
            className="ws-field-control ws-field-control--full"
          />
          <input
            aria-label="Editor Thinking"
            placeholder="Default thinking"
            value={defaultThinking}
            onChange={(e) => setDefaultThinking(e.target.value)}
            className="ws-field-control ws-field-control--full"
          />
          <label style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '12px' }}>
            <input type="checkbox" checked={supportsTools} onChange={(e) => setSupportsTools(e.target.checked)} /> Tools
          </label>
          <label style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '12px' }}>
            <input type="checkbox" checked={supportsCaching} onChange={(e) => setSupportsCaching(e.target.checked)} /> Caching
          </label>
          <label style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '12px' }}>
            <input type="checkbox" checked={supportsVision} onChange={(e) => setSupportsVision(e.target.checked)} /> Vision
          </label>
          <label style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '12px' }}>
            <input type="checkbox" checked={isFree} onChange={(e) => setIsFree(e.target.checked)} /> Free
          </label>
          <label style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '12px' }}>
            <input type="checkbox" checked={deprecated} onChange={(e) => setDeprecated(e.target.checked)} /> Deprecated
          </label>

          <div style={{ gridColumn: '1 / -1', display: 'flex', justifyContent: 'flex-end', gap: '8px', marginTop: '6px' }}>
            <button type="button" className="ws-btn-subtle" onClick={onClose}>CANCEL</button>
            <button type="submit" className="ws-btn-primary" disabled={saving}>
              {saving ? 'SAVING...' : 'SAVE MODEL SPEC'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
};
