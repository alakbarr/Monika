import React, { useEffect, useRef, useState } from 'react';
import { useDashboardStore } from '../../store/dashboardStore';
import { TradeRiskSettingsTab } from './settings/TradeRiskSettingsTab';
import { AppPreferencesTab } from './settings/AppPreferencesTab';
import { LlmSettingsTab } from './settings/LlmSettingsTab';
import { BudgetSettingsTab } from './settings/BudgetSettingsTab';
import { PluginsMcpSettingsTab } from './settings/PluginsMcpSettingsTab';
import { CredentialVaultTab } from './settings/CredentialVaultTab';

export type SettingsTabId =
  | 'settings_trade_risk'
  | 'settings_app'
  | 'settings_llm'
  | 'settings_budget'
  | 'settings_plugins_mcp'
  | 'settings_credential';

const TAB_ID_SET = new Set<string>([
  'settings_trade_risk',
  'settings_app',
  'settings_llm',
  'settings_budget',
  'settings_plugins_mcp',
  'settings_credential',
]);

interface SettingsWorkspaceProps {
  initialTab?: SettingsTabId;
  onOpenAuthModal?: () => void;
}

export const SettingsWorkspace: React.FC<SettingsWorkspaceProps> = ({ initialTab, onOpenAuthModal }) => {
  const activeTab = useDashboardStore((s) => s.activeTab);
  const fetchUserRole = useDashboardStore((s) => s.fetchUserRole);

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
    fetchUserRole();
  }, [fetchUserRole]);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px', fontFamily: 'var(--font-sans)' }}>
      {tab === 'settings_trade_risk' && <TradeRiskSettingsTab />}
      {tab === 'settings_app' && <AppPreferencesTab onOpenAuthModal={onOpenAuthModal} />}
      {tab === 'settings_llm' && <LlmSettingsTab />}
      {tab === 'settings_budget' && <BudgetSettingsTab />}
      {tab === 'settings_plugins_mcp' && <PluginsMcpSettingsTab />}
      {tab === 'settings_credential' && <CredentialVaultTab />}
    </div>
  );
};
