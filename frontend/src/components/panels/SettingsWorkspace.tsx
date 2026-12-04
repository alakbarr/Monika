import React, { useEffect, useRef, useState } from 'react';
import { TypewriterButton } from '../ui/TypewriterButton';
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

const SETTINGS_TABS: Array<{ id: SettingsTabId; label: string }> = [
  { id: 'settings_trade_risk', label: 'Trade & Risk' },
  { id: 'settings_app', label: 'App' },
  { id: 'settings_llm', label: 'LLM' },
  { id: 'settings_budget', label: 'Budget' },
  { id: 'settings_plugins_mcp', label: 'Plugins & MCP' },
  { id: 'settings_credential', label: 'Credential' },
];

const TAB_ID_SET = new Set<string>(SETTINGS_TABS.map((t) => t.id));

interface SettingsWorkspaceProps {
  initialTab?: SettingsTabId;
  onOpenAuthModal?: () => void;
}

export const SettingsWorkspace: React.FC<SettingsWorkspaceProps> = ({ initialTab, onOpenAuthModal }) => {
  const activeTab = useDashboardStore((s) => s.activeTab);
  const setActiveTab = useDashboardStore((s) => s.setActiveTab);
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

  const handleSelectTab = (next: SettingsTabId) => {
    setTab(next);
    setActiveTab(next);
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <div
        className="liquid-glass-panel"
        style={{
          padding: '12px 16px',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: '8px',
        }}
      >
        <span className="editorial-kicker">VI. SETTINGS &amp; MASKED CREDENTIAL VAULT</span>
        <div role="tablist" aria-label="Settings sections" style={{ display: 'flex', gap: '6px', flexWrap: 'wrap' }}>
          {SETTINGS_TABS.map((item) => (
            <TypewriterButton
              key={item.id}
              role="tab"
              aria-selected={tab === item.id}
              size="sm"
              variant={tab === item.id ? 'primary' : 'secondary'}
              onClick={() => handleSelectTab(item.id)}
            >
              {item.label}
            </TypewriterButton>
          ))}
        </div>
      </div>

      {tab === 'settings_trade_risk' && <TradeRiskSettingsTab />}
      {tab === 'settings_app' && <AppPreferencesTab onOpenAuthModal={onOpenAuthModal} />}
      {tab === 'settings_llm' && <LlmSettingsTab />}
      {tab === 'settings_budget' && <BudgetSettingsTab />}
      {tab === 'settings_plugins_mcp' && <PluginsMcpSettingsTab />}
      {tab === 'settings_credential' && <CredentialVaultTab />}
    </div>
  );
};
