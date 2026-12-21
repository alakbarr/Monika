import React, { useState } from 'react';
import { CheckCircle2, ExternalLink, KeyRound, Sparkles } from 'lucide-react';
import { api } from '../../lib/api';
import { COPY, useLocale } from '../../lib/i18nCopy';
import { getNativeBridge } from '../../lib/nativeBridge';

interface StepAiBrainProps {
  aiReady: boolean;
  activeProviders: string[];
  onRefreshStatus: () => Promise<void>;
}

const PROVIDER_OPTIONS = [
  { id: 'gemini', label: 'Google Gemini (Recommended)', url: 'https://aistudio.google.com/apikey' },
  { id: 'openrouter', label: 'OpenRouter', url: 'https://openrouter.ai/keys' },
  { id: 'openai', label: 'OpenAI', url: 'https://platform.openai.com/api-keys' },
  { id: 'anthropic', label: 'Anthropic Claude', url: 'https://console.anthropic.com/' },
  { id: 'groq', label: 'Groq', url: 'https://console.groq.com/keys' },
  { id: 'deepseek', label: 'DeepSeek', url: 'https://platform.deepseek.com/' },
];

export const StepAiBrain: React.FC<StepAiBrainProps> = ({
  aiReady,
  activeProviders,
  onRefreshStatus,
}) => {
  const [locale] = useLocale();
  const t = COPY[locale];

  const [provider, setProvider] = useState('gemini');
  const [apiKey, setApiKey] = useState('');
  const [model, setModel] = useState('');
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; msg: string; reconciled: string[] } | null>(null);

  const selectedMeta = PROVIDER_OPTIONS.find((p) => p.id === provider) as (typeof PROVIDER_OPTIONS)[number];

  const handleOpenStudio = async () => {
    try {
      await getNativeBridge().openExternalUrl(selectedMeta.url);
    } catch {
      // ignore blocked opener
    }
  };

  const handleProbe = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!apiKey.trim()) {
      setResult({ ok: false, msg: 'API key is required.', reconciled: [] });
      return;
    }
    setBusy(true);
    setResult(null);
    try {
      const res = await api.probeLlm({
        provider,
        api_key: apiKey.trim(),
        model: model.trim() || undefined,
        save: true,
      });
      setResult({
        ok: Boolean(res.ok),
        msg: `${res.message || (res.ok ? 'Connected' : 'Verification failed')} (${Math.round(res.latency_ms ?? 0)} ms)`,
        reconciled: res.reconciled_disabled_providers ?? [],
      });
      if (res.ok) {
        setApiKey('');
        await onRefreshStatus();
      }
    } catch (err) {
      setResult({
        ok: false,
        msg: err instanceof Error ? err.message : 'LLM probe failed.',
        reconciled: [],
      });
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="ws-surface" aria-label={t.step1Title}>
      <div className="ws-section-head">
        <div className="ws-toolbar-group">
          <Sparkles size={15} color="var(--color-warn)" />
          <span className="ws-section-title">{t.step1Title.toUpperCase()}</span>
        </div>
        <span className={`ws-pill ${aiReady ? 'ws-pill--gain' : 'ws-pill--warn'}`}>
          {aiReady ? `READY (${activeProviders.join(', ') || 'configured'})` : 'PENDING'}
        </span>
      </div>

      <form onSubmit={(e) => void handleProbe(e)} className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
        <p style={{ margin: 0, fontSize: '13px', color: 'var(--color-ink-secondary)', lineHeight: 1.5 }}>
          {t.step1Desc}
        </p>

        <div style={{ display: 'flex', gap: '10px', flexWrap: 'wrap', alignItems: 'center' }}>
          <label style={{ display: 'flex', flexDirection: 'column', gap: '4px', flex: '1 1 220px' }}>
            <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>PROVIDER</span>
            <select
              aria-label="AI Provider"
              className="ws-select"
              value={provider}
              onChange={(e) => setProvider(e.target.value)}
            >
              {PROVIDER_OPTIONS.map((opt) => (
                <option key={opt.id} value={opt.id}>
                  {opt.label}
                </option>
              ))}
            </select>
          </label>

          <button type="button" className="ws-btn-subtle" onClick={() => void handleOpenStudio()} style={{ alignSelf: 'flex-end' }}>
            <ExternalLink size={13} />
            <span>{t.step1OpenStudio}</span>
          </button>
        </div>

        <label style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
          <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>API KEY</span>
          <input
            aria-label="AI API Key"
            type="password"
            className="ws-input"
            placeholder="AIza..."
            value={apiKey}
            onChange={(e) => setApiKey(e.target.value)}
          />
        </label>

        <label style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
          <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
            MODEL OVERRIDE (OPTIONAL)
          </span>
          <input
            aria-label="Model Override"
            type="text"
            className="ws-input"
            placeholder="gemini-3.5-flash-lite"
            value={model}
            onChange={(e) => setModel(e.target.value)}
          />
        </label>

        <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexWrap: 'wrap' }}>
          <button type="submit" className="ws-btn-primary" disabled={busy}>
            <KeyRound size={13} />
            <span>{busy ? 'Testing...' : t.step1SaveBtn}</span>
          </button>
        </div>

        {result && (
          <div
            role={result.ok ? 'status' : 'alert'}
            style={{
              padding: '10px 12px',
              borderRadius: 'var(--radius-sm)',
              border: `1px solid ${result.ok ? 'var(--color-gain-border)' : 'var(--color-loss-border)'}`,
              background: result.ok ? 'var(--color-gain-bg)' : 'var(--color-loss-bg)',
              color: result.ok ? 'var(--color-gain)' : 'var(--color-loss)',
              fontSize: '12px',
              fontFamily: 'var(--font-mono)',
            }}
          >
            <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
              {result.ok && <CheckCircle2 size={14} />}
              <span>{result.msg}</span>
            </div>
            {result.reconciled.length > 0 && (
              <div style={{ marginTop: '4px', fontSize: '11px', color: 'var(--color-ink-secondary)' }}>
                Auto-reconciled models.yaml (disabled unkeyed providers): {result.reconciled.join(', ')}
              </div>
            )}
          </div>
        )}
      </form>
    </section>
  );
};
