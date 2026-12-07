import React, { useEffect, useState } from 'react';
import {
  AlertCircle,
  Bell,
  Brain,
  CheckCircle2,
  ChevronRight,
  Database,
  Globe,
  LineChart,
  Sparkles,
} from 'lucide-react';
import { Skeleton } from '../../ui/Skeleton';
import { ConfigDiffModal } from '../config/ConfigDiffModal';
import { ConfigEditorMasthead } from '../config/ConfigEditorMasthead';
import { SettingsConfigProvider } from '../config/SettingsConfigContext';
import { useOptionalSettingsConfig, useSettingsConfig } from '../config/settingsConfigHook';
import { SettingsSectionRenderer } from '../config/SettingsSectionRenderer';
import { StickySaveBar } from '../config/StickySaveBar';
import { ENGINE_DATA_SECTIONS, getSectionFieldPaths } from '../config/settingsFieldCatalog';

const ENGINE_ICONS: Record<string, React.ElementType> = {
  ai_pipeline: Brain,
  evolution_benchmark: Sparkles,
  data_scrapers: Globe,
  timesfm: LineChart,
  notifications_workspace: Bell,
  security_system: Database,
};

const EngineDataSettingsInner: React.FC<{ standalone: boolean }> = ({ standalone }) => {
  const {
    loading,
    saving,
    isAdmin,
    userRole,
    hasChanges,
    diffItems,
    dirtyPathSet,
    validationErrors,
    feedback,
    showDiffModal,
    setShowDiffModal,
    focusTarget,
    clearFocusTarget,
    getFieldValue,
    updateField,
    resetChanges,
    loadConfig,
    saveChanges,
    navigateToCredential,
  } = useSettingsConfig();

  const [activeIdx, setActiveIdx] = useState<number>(0);
  const [highlightedFieldId, setHighlightedFieldId] = useState<string | null>(null);

  useEffect(() => {
    if (!focusTarget || focusTarget.tab !== 'settings_engine_data') return;
    if (focusTarget.sectionId) {
      const idx = ENGINE_DATA_SECTIONS.findIndex((s) => s.id === focusTarget.sectionId);
      if (idx >= 0) setActiveIdx(idx);
    }
    if (focusTarget.fieldId) {
      setHighlightedFieldId(focusTarget.fieldId);
      const timer = window.setTimeout(() => setHighlightedFieldId(null), 2600);
      clearFocusTarget();
      return () => window.clearTimeout(timer);
    }
    clearFocusTarget();
  }, [focusTarget, clearFocusTarget]);

  if (loading) {
    return (
      <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
        <Skeleton height={60} />
        <div style={{ display: 'grid', gridTemplateColumns: '248px 1fr', gap: '16px' }}>
          <Skeleton height={340} />
          <Skeleton height={480} />
        </div>
      </div>
    );
  }

  const activeSection = ENGINE_DATA_SECTIONS[activeIdx];
  const paperEnabled = Boolean(
    getFieldValue(['paper_trading', 'enabled'], true) && getFieldValue(['trading', 'paper_trading', 'enabled'], true),
  );

  const sectionHasDirty = (sec: (typeof ENGINE_DATA_SECTIONS)[number]): boolean => {
    for (const p of getSectionFieldPaths(sec)) {
      if (dirtyPathSet.has(p)) return true;
    }
    return false;
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <ConfigEditorMasthead
        userRole={userRole}
        isAdmin={isAdmin}
        hasChanges={hasChanges}
        changeCount={diffItems.length}
        saving={saving}
        paperEnabled={paperEnabled}
        onReset={resetChanges}
        onOpenDiffModal={() => setShowDiffModal(true)}
      />

      {feedback && (
        <div
          role="status"
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: '10px',
            padding: '10px 14px',
            borderRadius: '10px',
            border: `1px solid ${feedback.type === 'success' ? 'var(--color-gain-border)' : 'var(--color-loss-border)'}`,
            background: feedback.type === 'success' ? 'var(--color-gain-bg)' : 'var(--color-loss-bg)',
            color: feedback.type === 'success' ? 'var(--color-gain)' : 'var(--color-loss)',
            fontSize: '12px',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            {feedback.type === 'success' ? <CheckCircle2 size={15} /> : <AlertCircle size={15} />}
            <span>{feedback.message}</span>
          </div>
          {feedback.type === 'error' && (
            <button
              type="button"
              onClick={() => void loadConfig()}
              className="ws-btn-subtle"
              style={{ borderColor: 'var(--color-loss-border)', color: 'var(--color-loss)' }}
            >
              Retry
            </button>
          )}
        </div>
      )}

      <div className="ws-settings-split">
        <div className="ws-sidebar-pane">
          <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
            {ENGINE_DATA_SECTIONS.map((sec, idx) => {
              const active = idx === activeIdx;
              const Icon = ENGINE_ICONS[sec.id];
              const dirty = sectionHasDirty(sec);
              return (
                <button
                  key={sec.id}
                  type="button"
                  onClick={() => setActiveIdx(idx)}
                  className={`ws-sidebar-item ${active ? 'ws-sidebar-item--active' : ''}`}
                  style={{ flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', gap: '8px' }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', gap: '10px', minWidth: 0 }}>
                    <Icon size={15} style={{ flexShrink: 0, color: active ? 'var(--color-ink)' : 'var(--color-ink-muted)' }} />
                    <div style={{ minWidth: 0 }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontWeight: active ? 700 : 500, fontSize: '12px', color: 'var(--color-ink)' }}>
                        <span>{sec.label}</span>
                        {dirty && <span className="ws-dirty-dot" title="Contains unsaved edits" />}
                      </div>
                      <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>{sec.shortDesc}</div>
                    </div>
                  </div>
                  <ChevronRight size={12} style={{ opacity: active ? 1 : 0.35, flexShrink: 0 }} />
                </button>
              );
            })}
          </div>
        </div>

        <div className="ws-surface">
          <div className="ws-section-body" style={{ padding: '20px 22px' }}>
            <SettingsSectionRenderer
              section={activeSection}
              isAdmin={isAdmin}
              getFieldValue={getFieldValue}
              updateField={updateField}
              dirtyPathSet={dirtyPathSet}
              validationErrors={validationErrors}
              highlightedFieldId={highlightedFieldId}
              onNavigateCredential={navigateToCredential}
            />
          </div>
        </div>
      </div>

      {standalone && (
        <>
          <StickySaveBar
            changeCount={diffItems.length}
            isAdmin={isAdmin}
            saving={saving}
            onReset={resetChanges}
            onOpenReview={() => setShowDiffModal(true)}
          />
          <ConfigDiffModal
            isOpen={showDiffModal}
            onClose={() => setShowDiffModal(false)}
            onConfirm={() => void saveChanges()}
            saving={saving}
            diffItems={diffItems}
          />
        </>
      )}
    </div>
  );
};

export const EngineDataSettingsTab: React.FC = () => {
  const existingCtx = useOptionalSettingsConfig();
  if (existingCtx) {
    return <EngineDataSettingsInner standalone={false} />;
  }
  return (
    <SettingsConfigProvider>
      <EngineDataSettingsInner standalone={true} />
    </SettingsConfigProvider>
  );
};
