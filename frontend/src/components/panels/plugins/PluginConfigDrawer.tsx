import React from 'react';
import { X } from 'lucide-react';
import type { PluginItem } from '../../../types/openapi';
import { useOptionalSettingsConfig } from '../config/settingsConfigHook';

interface PluginSchemaProp {
  type?: string;
  description?: string;
  default?: unknown;
  enum?: unknown[];
}

function resolvePluginConfigPath(category: string, pluginId: string): string[] {
  const cat = category.toLowerCase().trim().replace(/[\s-]+/g, '_');
  if (cat === 'analysis_pipeline' || cat === 'analysis_pipelines') {
    return ['plugins', 'analysis_pipeline', 'available', pluginId];
  }
  if (cat === 'broker' || cat === 'brokers') {
    return ['plugins', 'broker', 'available', pluginId];
  }
  if (cat === 'risk_rules' || cat === 'risk_rule') {
    return ['plugins', 'risk_rules', 'modular_rules', pluginId];
  }
  if (cat === 'schedulers' || cat === 'scheduler' || cat === 'task') {
    return ['plugins', 'schedulers', pluginId];
  }
  if (cat === 'data_sources' || cat === 'data_source' || cat === 'scraper' || cat === 'scrapers') {
    return ['plugins', 'data_sources', pluginId];
  }
  if (cat === 'notifications' || cat === 'notification' || cat === 'alert' || cat === 'alerts') {
    return ['plugins', 'notifications', pluginId];
  }
  return ['plugins', 'custom', pluginId];
}

interface PluginConfigDrawerProps {
  plugin: PluginItem;
  schema: Record<string, unknown> | null;
  loading: boolean;
  error: string | null;
  onClose: () => void;
}

export const PluginConfigDrawer: React.FC<PluginConfigDrawerProps> = ({
  plugin,
  schema,
  loading,
  error,
  onClose,
}) => {
  const cfgCtx = useOptionalSettingsConfig();
  const basePath = resolvePluginConfigPath(plugin.category, plugin.id);
  const canEdit = Boolean(cfgCtx?.isAuthenticated);
  const rawProps = schema?.properties;
  const entries =
    rawProps && typeof rawProps === 'object' && !Array.isArray(rawProps)
      ? (Object.entries(rawProps as Record<string, PluginSchemaProp>))
      : [];

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={`Configure ${plugin.name}`}
      style={{
        position: 'fixed',
        inset: 0,
        zIndex: 1300,
        background: 'rgba(15, 23, 42, 0.42)',
        display: 'flex',
        justifyContent: 'flex-end',
      }}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        className="ws-surface"
        style={{
          width: 'min(480px, 94vw)',
          height: '100%',
          borderRadius: 0,
          borderLeft: '1px solid var(--color-rule)',
          padding: '20px 22px',
          display: 'flex',
          flexDirection: 'column',
          gap: '14px',
          overflowY: 'auto',
          background: 'var(--color-surface)',
        }}
      >
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '12px' }}>
          <div>
            <div style={{ fontSize: '15px', fontWeight: 700, color: 'var(--color-ink)' }}>{plugin.name}</div>
            <div style={{ fontFamily: 'var(--font-mono)', fontSize: '11.5px', color: 'var(--color-ink-muted)', marginTop: '2px' }}>
              {basePath.join('.')}
            </div>
          </div>
          <button
            type="button"
            aria-label="Close plugin configuration"
            onClick={onClose}
            className="ws-btn-subtle"
            style={{ padding: '4px 8px' }}
          >
            <X size={14} />
          </button>
        </div>

        {loading && (
          <div style={{ fontSize: '12.5px', color: 'var(--color-ink-muted)' }}>Loading plugin schema...</div>
        )}

        {error && (
          <div
            style={{
              padding: '10px 12px',
              borderRadius: '8px',
              background: 'var(--color-loss-bg)',
              border: '1px solid var(--color-loss-border)',
              color: 'var(--color-loss)',
              fontSize: '12px',
            }}
          >
            {error}
          </div>
        )}

        {!loading && !error && entries.length === 0 && (
          <div style={{ fontSize: '12.5px', color: 'var(--color-ink-muted)' }}>
            This plugin has no additional configurable properties.
          </div>
        )}

        {!loading && !error && entries.length > 0 && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
            {entries.map(([key, spec]) => {
              const path = [...basePath, key];
              const val = cfgCtx ? cfgCtx.getFieldValue(path, spec.default) : spec.default;
              const isBool = spec.type === 'boolean';
              const isNum = spec.type === 'number' || spec.type === 'integer';
              const hasEnum = Array.isArray(spec.enum) && spec.enum.length > 0;
              return (
                <div key={key} className="ws-field-card" style={{ padding: '12px 14px' }}>
                  <div className="ws-field-card__label" style={{ textTransform: 'capitalize' }}>
                    {key.replace(/_/g, ' ')}
                  </div>
                  {spec.description && <div className="ws-field-card__hint">{spec.description}</div>}
                  {isBool ? (
                    <label className="ws-switch" style={{ marginTop: '4px' }}>
                      <input
                        type="checkbox"
                        checked={Boolean(val)}
                        disabled={!canEdit}
                        onChange={(e) => cfgCtx?.updateField(path, e.target.checked)}
                      />
                      <span className="ws-switch-track" aria-hidden="true" />
                      <span style={{ fontSize: '12px' }}>{val ? 'Enabled' : 'Disabled'}</span>
                    </label>
                  ) : hasEnum ? (
                    <select
                      className="ws-field-control"
                      value={String(val ?? '')}
                      disabled={!canEdit}
                      onChange={(e) => cfgCtx?.updateField(path, e.target.value)}
                    >
                      {(spec.enum as unknown[]).map((opt) => (
                        <option key={String(opt)} value={String(opt)}>
                          {String(opt)}
                        </option>
                      ))}
                    </select>
                  ) : isNum ? (
                    <input
                      type="number"
                      className="ws-field-control"
                      value={typeof val === 'number' ? val : Number(spec.default ?? 0)}
                      disabled={!canEdit}
                      onChange={(e) => {
                        const parsed = Number(e.target.value);
                        if (!Number.isNaN(parsed)) cfgCtx?.updateField(path, parsed);
                      }}
                    />
                  ) : (
                    <input
                      type="text"
                      className="ws-field-control"
                      value={String(val ?? '')}
                      disabled={!canEdit}
                      onChange={(e) => cfgCtx?.updateField(path, e.target.value)}
                    />
                  )}
                </div>
              );
            })}
          </div>
        )}

        <div style={{ marginTop: 'auto', paddingTop: '12px', borderTop: '1px solid var(--color-rule-soft)', display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px' }}>
          <span style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)' }}>
            {canEdit
              ? 'Changes stage into the Save bar below.'
              : 'Read-only preview. Elevate to Admin in Settings to save.'}
          </span>
          <button type="button" className="ws-btn-primary" onClick={onClose}>
            Done
          </button>
        </div>
      </div>
    </div>
  );
};
