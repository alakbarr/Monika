import React, { useEffect, useRef, useState } from 'react';
import { useDashboardStore } from '../../store/dashboardStore';
import { ConfigDiffModal } from './config/ConfigDiffModal';
import { SettingsConfigProvider } from './config/SettingsConfigContext';
import { useSettingsConfig } from './config/settingsConfigHook';
import { StickySaveBar } from './config/StickySaveBar';
import type { SettingsTabId } from './config/settingsCatalogTypes';
import { AppPreferencesTab } from './settings/AppPreferencesTab';
import { BudgetSettingsTab } from './settings/BudgetSettingsTab';
import { CredentialVaultTab } from './settings/CredentialVaultTab';
import { EngineDataSettingsTab } from './settings/EngineDataSettingsTab';
import { GlobalSettingsSearch } from './settings/GlobalSettingsSearch';
import { LlmSettingsTab } from './settings/LlmSettingsTab';
import { PluginsMcpSettingsTab } from './settings/PluginsMcpSettingsTab';
import { TradeRiskSettingsTab } from './settings/TradeRiskSettingsTab';

export type { SettingsTabId };

const TAB_ID_SET = new Set<string>([
  'settings_trade_risk',
  'settings_engine_data',
  'settings_app',
  'settings_llm',
  'settings_budget',
  'settings_plugins_mcp',
  'settings_credential',
]);

interface SettingsWorkspaceProps {
  initialTab?: SettingsTabId;
  onOpenAuthModal?: () => void;
  onOpenSetup?: () => void;
}

const SettingsWorkspaceInner: React.FC<SettingsWorkspaceProps> = ({ initialTab, onOpenAuthModal, onOpenSetup }) => {
  const activeTab = useDashboardStore((s) => s.activeTab);
  const fetchAuthStatus = useDashboardStore((s) => s.fetchAuthStatus);
  const {
    isAuthenticated,
    saving,
    diffItems,
    showDiffModal,
    setShowDiffModal,
    resetChanges,
    saveChanges,
    navigateToTarget,
  } = useSettingsConfig();

  const [tab, setTab] = useState<SettingsTabId>(
    initialTab || (TAB_ID_SET.has(activeTab) ? (activeTab as SettingsTabId) : 'settings_trade_risk'),
  );
  const prevActiveTabRef = useRef<string>(activeTab);

  useEffect(() => {
    if (prevActiveTabRef.current !== activeTab) {
      prevActiveTabRef.current = activeTab;
      if (TAB_ID_SET.has(activeTab)) {
        setTab(activeTab as SettingsTabId);
      }
    }
  }, [activeTab]);

  useEffect(() => {
    fetchAuthStatus();
  }, [fetchAuthStatus]);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px', fontFamily: 'var(--font-sans)' }}>
      <GlobalSettingsSearch
        activeTab={tab}
        onSelect={(target) => {
          setTab(target.tab);
          navigateToTarget(target);
        }}
      />

      {tab === 'settings_trade_risk' && <TradeRiskSettingsTab />}
      {tab === 'settings_engine_data' && <EngineDataSettingsTab />}
      {tab === 'settings_app' && <AppPreferencesTab onOpenAuthModal={onOpenAuthModal} onOpenSetup={onOpenSetup} />}
      {tab === 'settings_llm' && <LlmSettingsTab />}
      {tab === 'settings_budget' && <BudgetSettingsTab />}
      {tab === 'settings_plugins_mcp' && <PluginsMcpSettingsTab />}
      {tab === 'settings_credential' && <CredentialVaultTab />}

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
    </div>
  );
};

export const SettingsWorkspace: React.FC<SettingsWorkspaceProps> = (props) => (
  <SettingsConfigProvider>
    <SettingsWorkspaceInner {...props} />
  </SettingsConfigProvider>
);
