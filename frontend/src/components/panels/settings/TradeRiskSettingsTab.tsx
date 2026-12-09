import React, { useEffect, useState } from 'react';
import {
  Activity,
  AlertCircle,
  Bot,
  Briefcase,
  CheckCircle2,
  ChevronRight,
  Clock,
  FileText,
  Layers,
  Shield,
  TrendingUp,
} from 'lucide-react';
import { Skeleton } from '../../ui/Skeleton';
import { ConfigDiffModal } from '../config/ConfigDiffModal';
import { ConfigEditorMasthead } from '../config/ConfigEditorMasthead';
import { PaperConfigSection } from '../config/PaperConfigSection';
import { SettingsConfigProvider } from '../config/SettingsConfigContext';
import { useOptionalSettingsConfig, useSettingsConfig } from '../config/settingsConfigHook';
import { SettingsSectionRenderer } from '../config/SettingsSectionRenderer';
import { StickySaveBar } from '../config/StickySaveBar';
import { StrategyProfileGovernanceCard } from '../config/StrategyProfileGovernanceCard';
import { SymbolsConfigSection } from '../config/SymbolsConfigSection';
import { TRADE_RISK_SECTIONS, getSectionFieldPaths } from '../config/settingsFieldCatalog';

const SECTION_ICONS: Record<string, React.ElementType> = {
  strategy: Layers,
  risk: Shield,
  symbols: TrendingUp,
  automation: Bot,
  broker: Briefcase,
  paper: FileText,
  schedule: Clock,
  indicators_backtest: Activity,
};

const TradeRiskSettingsInner: React.FC<{ standalone: boolean }> = ({ standalone }) => {
  const {
    loading,
    saving,
    isAuthenticated,
    profilesInfo,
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
    setConfig,
    resetChanges,
    loadConfig,
    saveChanges,
    navigateToCredential,
  } = useSettingsConfig();

  const [activeIdx, setActiveIdx] = useState<number>(0);
  const [highlightedFieldId, setHighlightedFieldId] = useState<string | null>(null);

  useEffect(() => {
    if (!focusTarget || focusTarget.tab !== 'settings_trade_risk') return;
    if (focusTarget.sectionId) {
      const idx = TRADE_RISK_SECTIONS.findIndex((s) => s.id === focusTarget.sectionId);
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
          <Skeleton height={380} />
          <Skeleton height={500} />
        </div>
      </div>
    );
  }

  const activeSection = TRADE_RISK_SECTIONS[activeIdx];
  const paperEnabled = Boolean(
    getFieldValue(['paper_trading', 'enabled'], true) && getFieldValue(['trading', 'paper_trading', 'enabled'], true),
  );
  const activeProfileId = String(
    getFieldValue(['trading', 'strategy_profile'], profilesInfo?.active_profile || 'ai_only'),
  );
  const activeProfileObj = profilesInfo?.profiles?.find((p) => p.profile_id === activeProfileId);
  const activeProfileLabel = activeProfileObj?.short_name || activeProfileId;

  const sectionHasDirty = (sec: (typeof TRADE_RISK_SECTIONS)[number]): boolean => {
    const secId = sec.id;
    const paths = getSectionFieldPaths(sec);
    if (secId === 'strategy') {
      for (const p of dirtyPathSet) {
        if (p === 'trading.strategy_profile' || p.startsWith('trading.edge_strategy.strategies')) return true;
      }
    }
    if (secId === 'symbols') {
      for (const p of dirtyPathSet) {
        if (
          p === 'trading.asset_universe' ||
          p === 'trading.symbols' ||
          p === 'trading.restricted_assets' ||
          p.startsWith('execution.max_spread_multiplier')
        ) {
          return true;
        }
      }
    }
    if (secId === 'paper' && (dirtyPathSet.has('paper_trading.enabled') || dirtyPathSet.has('trading.paper_trading.enabled'))) {
      return true;
    }
    for (const p of paths) {
      if (dirtyPathSet.has(p)) return true;
    }
    return false;
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <ConfigEditorMasthead
        isAuthenticated={isAuthenticated}
        hasChanges={hasChanges}
        changeCount={diffItems.length}
        saving={saving}
        activeProfileLabel={activeProfileLabel}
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
            {TRADE_RISK_SECTIONS.map((sec, idx) => {
              const active = idx === activeIdx;
              const Icon = SECTION_ICONS[sec.id];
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
          <div className="ws-section-body" style={{ padding: '20px 22px', display: 'flex', flexDirection: 'column', gap: '20px' }}>
            {activeSection.id === 'strategy' && (
              <>
                <div style={{ borderBottom: '1px solid var(--color-rule-soft)', paddingBottom: '12px' }}>
                  <h3 style={{ fontSize: '15px', fontWeight: 700, color: 'var(--color-ink)', margin: '0 0 4px 0' }}>
                    {activeSection.title}
                  </h3>
                  <p style={{ fontSize: '12px', color: 'var(--color-ink-muted)', margin: 0 }}>{activeSection.subtitle}</p>
                </div>
                <StrategyProfileGovernanceCard
                  canEdit={isAuthenticated}
                  profilesInfo={profilesInfo}
                  getFieldValue={getFieldValue}
                  updateField={updateField}
                  setConfig={setConfig}
                  onProfilesRefresh={loadConfig}
                />
                <SettingsSectionRenderer
                  section={activeSection}
                  canEdit={isAuthenticated}
                  getFieldValue={getFieldValue}
                  updateField={updateField}
                  dirtyPathSet={dirtyPathSet}
                  validationErrors={validationErrors}
                  highlightedFieldId={highlightedFieldId}
                  onNavigateCredential={navigateToCredential}
                  hideHeader={true}
                />
              </>
            )}

            {activeSection.id === 'symbols' && (
              <>
                <SymbolsConfigSection
                  canEdit={isAuthenticated}
                  getFieldValue={getFieldValue}
                  updateField={updateField}
                />
                <SettingsSectionRenderer
                  section={activeSection}
                  canEdit={isAuthenticated}
                  getFieldValue={getFieldValue}
                  updateField={updateField}
                  dirtyPathSet={dirtyPathSet}
                  validationErrors={validationErrors}
                  highlightedFieldId={highlightedFieldId}
                  onNavigateCredential={navigateToCredential}
                  hideHeader={true}
                />
              </>
            )}

            {activeSection.id === 'paper' && (
              <>
                <div style={{ borderBottom: '1px solid var(--color-rule-soft)', paddingBottom: '12px' }}>
                  <h3 style={{ fontSize: '15px', fontWeight: 700, color: 'var(--color-ink)', margin: '0 0 4px 0' }}>
                    {activeSection.title}
                  </h3>
                  <p style={{ fontSize: '12px', color: 'var(--color-ink-muted)', margin: 0 }}>{activeSection.subtitle}</p>
                </div>
                <PaperConfigSection
                  canEdit={isAuthenticated}
                  getFieldValue={getFieldValue}
                  updateField={updateField}
                />
                <SettingsSectionRenderer
                  section={activeSection}
                  canEdit={isAuthenticated}
                  getFieldValue={getFieldValue}
                  updateField={updateField}
                  dirtyPathSet={dirtyPathSet}
                  validationErrors={validationErrors}
                  highlightedFieldId={highlightedFieldId}
                  onNavigateCredential={navigateToCredential}
                  hideHeader={true}
                />
              </>
            )}

            {activeSection.id !== 'strategy' && activeSection.id !== 'symbols' && activeSection.id !== 'paper' && (
              <SettingsSectionRenderer
                section={activeSection}
                canEdit={isAuthenticated}
                getFieldValue={getFieldValue}
                updateField={updateField}
                dirtyPathSet={dirtyPathSet}
                validationErrors={validationErrors}
                highlightedFieldId={highlightedFieldId}
                onNavigateCredential={navigateToCredential}
              />
            )}
          </div>
        </div>
      </div>

      {standalone && (
        <>
          <StickySaveBar
            changeCount={diffItems.length}
            canEdit={isAuthenticated}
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

export const TradeRiskSettingsTab: React.FC = () => {
  const existingCtx = useOptionalSettingsConfig();
  if (existingCtx) {
    return <TradeRiskSettingsInner standalone={false} />;
  }
  return (
    <SettingsConfigProvider>
      <TradeRiskSettingsInner standalone={true} />
    </SettingsConfigProvider>
  );
};
