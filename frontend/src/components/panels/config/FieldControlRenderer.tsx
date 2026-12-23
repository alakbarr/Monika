import React, { useState } from 'react';
import { ArrowUpRight, Lock, Plus, RotateCcw, Trash2 } from 'lucide-react';
import type { SettingsFieldDef } from './settingsCatalogTypes';

interface FieldControlRendererProps {
  field: SettingsFieldDef;
  value: unknown;
  canEdit: boolean;
  isDirty: boolean;
  isHighlighted?: boolean;
  errorText?: string;
  onChange: (val: unknown) => void;
  onNavigateCredential?: (key: string) => void;
}

export const FieldControlRenderer: React.FC<FieldControlRendererProps> = ({
  field,
  value,
  canEdit,
  isDirty,
  isHighlighted = false,
  errorText,
  onChange,
  onNavigateCredential,
}) => {
  const [tagDraft, setTagDraft] = useState('');
  const [mapKeyDraft, setMapKeyDraft] = useState('');
  const [mapValDraft, setMapValDraft] = useState('');
  const [mapError, setMapError] = useState<string | null>(null);

  const cardClasses = [
    'ws-field-card',
    isDirty ? 'ws-field-card--dirty' : '',
    errorText ? 'ws-field-card--error' : '',
    isHighlighted ? 'ws-field-card--highlight' : '',
  ]
    .filter(Boolean)
    .join(' ');

  const canReset = canEdit && isDirty && field.defaultVal !== undefined && field.kind !== 'secret_link' && field.kind !== 'readonly_guard';

  const renderControl = () => {
    if (field.kind === 'readonly_guard') {
      const raw = value ?? field.defaultVal;
      const display =
        typeof raw === 'string'
          ? raw.trim() || 'HOST-MANAGED'
          : raw
            ? 'ENFORCED (ON)'
            : 'DISABLED (LOCKED OFF)';
      return (
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', fontSize: '12px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
          <Lock size={13} />
          <span>{display}</span>
        </div>
      );
    }

    if (field.kind === 'secret_link') {
      const targetKey = field.credentialKey || field.label;
      return (
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '8px', flexWrap: 'wrap' }}>
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: '6px', fontSize: '11.5px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
            <Lock size={12} /> Managed in Credential Vault ({targetKey})
          </span>
          {onNavigateCredential && (
            <button
              type="button"
              className="ws-btn-subtle"
              onClick={() => onNavigateCredential(targetKey)}
            >
              Open Vault <ArrowUpRight size={12} />
            </button>
          )}
        </div>
      );
    }

    if (field.kind === 'boolean') {
      const checked = Boolean(value ?? field.defaultVal);
      return (
        <label className="ws-switch" style={{ fontSize: '12px', fontFamily: 'var(--font-mono)' }}>
          <input
            type="checkbox"
            aria-label={field.label}
            disabled={!canEdit}
            checked={checked}
            onChange={(e) => onChange(e.target.checked)}
          />
          <span className="ws-switch-track" aria-hidden="true" />
          <span>{checked ? 'Enabled' : 'Disabled'}</span>
        </label>
      );
    }

    if (field.kind === 'select') {
      const options = field.options || [];
      const curr = String(value ?? field.defaultVal ?? (options[0]?.value || ''));
      if (options.length <= 3) {
        return (
          <div className="ws-seg-group" role="group" aria-label={field.label} style={{ flexWrap: 'wrap' }}>
            {options.map((opt) => (
              <button
                key={opt.value}
                type="button"
                disabled={!canEdit}
                className={`ws-seg-btn ${curr === opt.value ? 'ws-seg-btn--active' : ''}`}
                onClick={() => onChange(opt.value)}
              >
                {opt.label}
              </button>
            ))}
          </div>
        );
      }
      return (
        <select
          aria-label={field.label}
          disabled={!canEdit}
          value={curr}
          onChange={(e) => onChange(e.target.value)}
          className="ws-field-control ws-field-control--full"
          style={{ background: 'var(--color-canvas)', fontFamily: 'var(--font-mono)', fontSize: '12px' }}
        >
          {options.map((opt) => (
            <option key={opt.value} value={opt.value}>{opt.label}</option>
          ))}
        </select>
      );
    }

    if (field.kind === 'nullable_number') {
      const isNull = value === null || value === undefined || value === '';
      const fallbackNum = typeof field.min === 'number' && field.min > 0 ? field.min : 100;
      const numericVal = isNull ? fallbackNum : Number(value);
      return (
        <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexWrap: 'wrap' }}>
          <label className="ws-switch" style={{ fontSize: '11.5px', fontFamily: 'var(--font-mono)' }}>
            <input
              type="checkbox"
              aria-label={`${field.label} uncapped`}
              disabled={!canEdit}
              checked={isNull}
              onChange={(e) => onChange(e.target.checked ? null : fallbackNum)}
            />
            <span className="ws-switch-track" aria-hidden="true" />
            <span>Auto / Uncapped</span>
          </label>
          {!isNull && (
            <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
              <input
                type="number"
                aria-label={field.label}
                disabled={!canEdit}
                min={field.min}
                max={field.max}
                step={field.step ?? 1}
                value={Number.isNaN(numericVal) ? fallbackNum : numericVal}
                onChange={(e) => {
                  const parsed = field.isInteger ? parseInt(e.target.value, 10) : parseFloat(e.target.value);
                  if (!Number.isNaN(parsed)) onChange(parsed);
                }}
                className="ws-field-control tabular-nums"
                style={{ width: '110px', background: 'var(--color-canvas)', fontFamily: 'var(--font-mono)', textAlign: 'right' }}
              />
              {field.unit && <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>{field.unit}</span>}
            </div>
          )}
        </div>
      );
    }

    if (field.kind === 'number') {
      const defNum = typeof field.defaultVal === 'number' ? field.defaultVal : 0;
      const numVal = value === '' || value === undefined || value === null ? defNum : Number(value);
      return (
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
          <input
            type="number"
            aria-label={field.label}
            disabled={!canEdit}
            min={field.min}
            max={field.max}
            step={field.step ?? 1}
            value={Number.isNaN(numVal) ? defNum : numVal}
            onChange={(e) => {
              const parsed = field.isInteger ? parseInt(e.target.value, 10) : parseFloat(e.target.value);
              onChange(Number.isNaN(parsed) ? defNum : parsed);
            }}
            className="ws-field-control tabular-nums"
            style={{ width: '112px', background: 'var(--color-canvas)', fontFamily: 'var(--font-mono)', fontSize: '13px', fontWeight: 600, textAlign: 'right' }}
          />
          {field.unit && (
            <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)', minWidth: '38px', justifyContent: 'center' }}>
              {field.unit}
            </span>
          )}
          {field.defaultVal !== undefined && (
            <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)', marginLeft: 'auto' }}>
              def: {String(field.defaultVal)}{field.unit === '%' ? '%' : ''}
            </span>
          )}
        </div>
      );
    }

    if (field.kind === 'tags') {
      const items = Array.isArray(value) ? value : Array.isArray(field.defaultVal) ? field.defaultVal : [];
      const addTag = () => {
        const clean = tagDraft.trim();
        if (!clean) return;
        const nextItem = field.tagValueType === 'number' ? Number(clean) : clean;
        if (field.tagValueType === 'number' && !Number.isFinite(nextItem as number)) return;
        if (!items.includes(nextItem)) {
          onChange([...items, nextItem]);
        }
        setTagDraft('');
      };
      return (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px' }}>
            {items.length === 0 ? (
              <span style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)' }}>None configured</span>
            ) : (
              items.map((item, idx) => (
                <span key={`${String(item)}-${idx}`} className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>
                  <span>{String(item)}</span>
                  {canEdit && (
                    <button
                      type="button"
                      aria-label={`Remove ${String(item)} from ${field.label}`}
                      onClick={() => onChange(items.filter((_, i) => i !== idx))}
                      style={{ background: 'transparent', border: 'none', color: 'var(--color-loss)', cursor: 'pointer', fontWeight: 700, padding: '0 2px' }}
                    >
                      ×
                    </button>
                  )}
                </span>
              ))
            )}
          </div>
          {canEdit && (
            <div style={{ display: 'flex', gap: '6px' }}>
              <input
                type="text"
                aria-label={`Add item to ${field.label}`}
                placeholder={field.placeholder || 'Add value...'}
                value={tagDraft}
                onChange={(e) => setTagDraft(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    e.preventDefault();
                    addTag();
                  }
                }}
                className="ws-field-control"
                style={{ flex: 1, background: 'var(--color-canvas)', fontFamily: 'var(--font-mono)', fontSize: '11.5px' }}
              />
              <button type="button" className="ws-btn-subtle" onClick={addTag}>
                <Plus size={12} /> Add
              </button>
            </div>
          )}
        </div>
      );
    }

    if (field.kind === 'kv_map') {
      const mapObj: Record<string, unknown> =
        value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
      const entries = Object.entries(mapObj);

      const parseMapValue = (raw: string): { ok: true; val: unknown } | { ok: false; err: string } => {
        if (field.mapValueType === 'number') {
          const n = parseFloat(raw);
          return Number.isFinite(n) ? { ok: true, val: n } : { ok: false, err: 'Enter a valid number.' };
        }
        if (field.mapValueType === 'integer') {
          const n = parseInt(raw, 10);
          return Number.isFinite(n) ? { ok: true, val: n } : { ok: false, err: 'Enter a whole integer.' };
        }
        if (field.mapValueType === 'json') {
          let parsed: unknown;
          try {
            parsed = JSON.parse(raw);
          } catch {
            return { ok: false, err: 'Enter valid JSON (e.g. true, 1.5, or {"enabled": true}).' };
          }
          if (
            field.mapValueSchema === 'decay_weight_array' &&
            (!Array.isArray(parsed) ||
              parsed.length === 0 ||
              parsed.some((w) => typeof w !== 'number' || !Number.isFinite(w) || w <= 0 || w > 1))
          ) {
            return {
              ok: false,
              err: 'Enter a non-empty JSON array of finite numbers in (0, 1], e.g. [1.0, 0.88, 0.78].',
            };
          }
          return { ok: true, val: parsed };
        }
        return { ok: true, val: raw };
      };

      const addRow = () => {
        const cleanK = mapKeyDraft.trim();
        if (!cleanK) return;
        const parsed = parseMapValue(mapValDraft.trim());
        if (!parsed.ok) {
          setMapError(parsed.err);
          return;
        }
        setMapError(null);
        onChange({ ...mapObj, [cleanK]: parsed.val });
        setMapKeyDraft('');
        setMapValDraft('');
      };

      return (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
          {entries.length > 0 ? (
            <table className="ws-settings-kv-table">
              <tbody>
                {entries.map(([k, v]) => {
                  const displayVal = typeof v === 'object' && v !== null ? JSON.stringify(v) : String(v ?? '');
                  return (
                    <tr key={k}>
                      <td style={{ fontFamily: 'var(--font-mono)', fontWeight: 600, width: '38%', color: 'var(--color-ink)' }}>{k}</td>
                      <td>
                        <input
                          type={field.mapValueType === 'number' || field.mapValueType === 'integer' ? 'number' : 'text'}
                          aria-label={`${field.label} value for ${k}`}
                          disabled={!canEdit}
                          defaultValue={displayVal}
                          key={`${k}-${displayVal}`}
                          onBlur={(e) => {
                            const nextRaw = e.target.value.trim();
                            if (nextRaw === displayVal) return;
                            const parsed = parseMapValue(nextRaw);
                            if (!parsed.ok) {
                              setMapError(parsed.err);
                              return;
                            }
                            setMapError(null);
                            onChange({ ...mapObj, [k]: parsed.val });
                          }}
                          className="ws-field-control ws-field-control--full"
                          style={{ background: 'var(--color-canvas)', fontFamily: 'var(--font-mono)', fontSize: '11.5px' }}
                        />
                      </td>
                      {canEdit && (
                        <td style={{ width: '32px', textAlign: 'right' }}>
                          <button
                            type="button"
                            aria-label={`Remove ${k} from ${field.label}`}
                            className="ws-icon-btn"
                            style={{ color: 'var(--color-loss)' }}
                            onClick={() => {
                              const next = { ...mapObj };
                              delete next[k];
                              onChange(next);
                            }}
                          >
                            <Trash2 size={12} />
                          </button>
                        </td>
                      )}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          ) : (
            <span style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)' }}>No custom entries configured.</span>
          )}

          {canEdit && (
            <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap' }}>
              <input
                type="text"
                aria-label={`New key for ${field.label}`}
                placeholder={field.mapKeyPlaceholder || 'Key'}
                value={mapKeyDraft}
                onChange={(e) => setMapKeyDraft(e.target.value)}
                className="ws-field-control"
                style={{ flex: '1 1 110px', background: 'var(--color-canvas)', fontFamily: 'var(--font-mono)', fontSize: '11.5px' }}
              />
              <input
                type="text"
                aria-label={`New value for ${field.label}`}
                placeholder={field.mapValPlaceholder || 'Value'}
                value={mapValDraft}
                onChange={(e) => setMapValDraft(e.target.value)}
                className="ws-field-control"
                style={{ flex: '1 1 130px', background: 'var(--color-canvas)', fontFamily: 'var(--font-mono)', fontSize: '11.5px' }}
              />
              <button type="button" className="ws-btn-subtle" onClick={addRow}>
                <Plus size={12} /> Set
              </button>
            </div>
          )}
          {mapError && (
            <span style={{ fontSize: '11px', color: 'var(--color-loss)', fontFamily: 'var(--font-mono)' }}>{mapError}</span>
          )}
        </div>
      );
    }

    // Default: text
    return (
      <input
        type="text"
        aria-label={field.label}
        disabled={!canEdit}
        placeholder={field.placeholder || ''}
        value={String(value ?? field.defaultVal ?? '')}
        onChange={(e) => onChange(e.target.value)}
        className="ws-field-control ws-field-control--full"
        style={{ background: 'var(--color-canvas)', fontFamily: 'var(--font-mono)', fontSize: '12px' }}
      />
    );
  };

  return (
    <div
      data-field-id={field.id}
      className={cardClasses}
      style={field.kind === 'kv_map' ? { gridColumn: '1 / -1' } : undefined}
    >
      <div>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '8px', marginBottom: '4px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '6px', minWidth: 0 }}>
            {isDirty && <span className="ws-dirty-dot" title="Unsaved change" />}
            <span style={{ fontSize: '12px', fontWeight: 700, color: 'var(--color-ink)' }}>{field.label}</span>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexShrink: 0 }}>
            {field.badge && (
              <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)', fontSize: '10px' }}>{field.badge}</span>
            )}
            {field.rangeText && (
              <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)', fontSize: '10.5px' }}>{field.rangeText}</span>
            )}
            {canReset && (
              <button
                type="button"
                aria-label={`Reset ${field.label} to default`}
                title={`Reset to default (${String(field.defaultVal)})`}
                className="ws-icon-btn"
                onClick={() => onChange(field.defaultVal)}
              >
                <RotateCcw size={11} />
              </button>
            )}
          </div>
        </div>
        <p style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)', margin: 0, lineHeight: 1.45 }}>
          {field.description}
        </p>
      </div>

      <div style={{ marginTop: 'auto' }}>{renderControl()}</div>

      {errorText && (
        <div role="alert" style={{ fontSize: '11px', color: 'var(--color-loss)', fontFamily: 'var(--font-mono)' }}>
          {errorText}
        </div>
      )}
    </div>
  );
};
