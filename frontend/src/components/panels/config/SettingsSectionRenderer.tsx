import React, { useEffect, useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import type { SettingsGroupDef, SettingsSectionDef } from './settingsCatalogTypes';
import { FieldControlRenderer } from './FieldControlRenderer';

interface SettingsSectionRendererProps {
  section: SettingsSectionDef;
  isAdmin: boolean;
  getFieldValue: (path: string[], fallback?: unknown) => unknown;
  updateField: (path: string[], val: unknown, syncPaths?: string[][]) => void;
  dirtyPathSet: Set<string>;
  validationErrors?: Record<string, string>;
  highlightedFieldId?: string | null;
  onNavigateCredential?: (key: string) => void;
  hideHeader?: boolean;
}

export const SettingsSectionRenderer: React.FC<SettingsSectionRendererProps> = ({
  section,
  isAdmin,
  getFieldValue,
  updateField,
  dirtyPathSet,
  validationErrors = {},
  highlightedFieldId = null,
  onNavigateCredential,
  hideHeader = false,
}) => {
  const [openGroups, setOpenGroups] = useState<Record<string, boolean>>({});

  useEffect(() => {
    if (!highlightedFieldId) return;
    const ownerGroup = section.groups.find((g) => g.fields.some((f) => f.id === highlightedFieldId));
    if (ownerGroup?.advanced) {
      setOpenGroups((prev) => ({ ...prev, [ownerGroup.id]: true }));
    }
  }, [highlightedFieldId, section.groups]);

  const countGroupDirty = (grp: SettingsGroupDef): number =>
    grp.fields.filter((f) => dirtyPathSet.has(f.path.join('.'))).length;

  const toggleGroup = (id: string) => {
    setOpenGroups((prev) => ({ ...prev, [id]: !prev[id] }));
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '18px' }}>
      {!hideHeader && (
        <div style={{ borderBottom: '1px solid var(--color-rule-soft)', paddingBottom: '12px' }}>
          <h3 style={{ fontSize: '15px', fontWeight: 700, color: 'var(--color-ink)', margin: '0 0 4px 0' }}>
            {section.title}
          </h3>
          <p style={{ fontSize: '12px', color: 'var(--color-ink-muted)', margin: 0 }}>{section.subtitle}</p>
        </div>
      )}

      {section.groups.map((grp) => {
        const dirtyCount = countGroupDirty(grp);
        const isOpen = !grp.advanced || Boolean(openGroups[grp.id]);

        const fieldsGrid = (
          <div className="ws-field-grid">
            {grp.fields.map((field) => {
              const dotPath = field.path.join('.');
              return (
                <FieldControlRenderer
                  key={field.id}
                  field={field}
                  value={getFieldValue(field.path, field.defaultVal)}
                  isAdmin={isAdmin}
                  isDirty={dirtyPathSet.has(dotPath)}
                  isHighlighted={highlightedFieldId === field.id}
                  errorText={validationErrors[dotPath]}
                  onChange={(nextVal) => updateField(field.path, nextVal, field.syncPaths)}
                  onNavigateCredential={onNavigateCredential}
                />
              );
            })}
          </div>
        );

        if (!grp.advanced) {
          return (
            <div key={grp.id} style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '8px' }}>
                <div>
                  <div style={{ fontSize: '12.5px', fontWeight: 700, color: 'var(--color-ink)' }}>{grp.title}</div>
                  <div style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)' }}>{grp.description}</div>
                </div>
                {dirtyCount > 0 && (
                  <span className="ws-pill ws-pill--warn" style={{ fontFamily: 'var(--font-mono)', fontSize: '10.5px' }}>
                    {dirtyCount} edited
                  </span>
                )}
              </div>
              {fieldsGrid}
            </div>
          );
        }

        return (
          <div key={grp.id} className="ws-settings-accordion">
            <button
              type="button"
              className="ws-settings-accordion-head"
              aria-expanded={isOpen}
              onClick={() => toggleGroup(grp.id)}
            >
              <div style={{ display: 'flex', alignItems: 'center', gap: '8px', minWidth: 0 }}>
                {isOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                <div style={{ minWidth: 0 }}>
                  <div style={{ fontSize: '12.5px', fontWeight: 700, color: 'var(--color-ink)' }}>{grp.title}</div>
                  <div style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)' }}>{grp.description}</div>
                </div>
              </div>
              <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexShrink: 0 }}>
                {dirtyCount > 0 && (
                  <span className="ws-pill ws-pill--warn" style={{ fontFamily: 'var(--font-mono)', fontSize: '10.5px' }}>
                    {dirtyCount} edited
                  </span>
                )}
                <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)', fontSize: '10.5px' }}>
                  {grp.fields.length} settings
                </span>
              </div>
            </button>
            {isOpen && <div className="ws-settings-accordion-body">{fieldsGrid}</div>}
          </div>
        );
      })}
    </div>
  );
};
