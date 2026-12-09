import type React from 'react';
import { createContext, useContext } from 'react';
import type { StrategyProfilesResponse } from '../../../types/openapi';
import type { ConfigDiffItem, SettingsTabId } from './settingsCatalogTypes';

export interface SettingsFocusTarget {
  tab: SettingsTabId;
  sectionId?: string;
  fieldId?: string;
  credentialKey?: string;
  nonce: number;
}

export interface SettingsConfigContextValue {
  loading: boolean;
  saving: boolean;
  isAuthenticated: boolean;
  authMode: string;
  config: Record<string, unknown>;
  initialConfig: Record<string, unknown>;
  profilesInfo: StrategyProfilesResponse | null;
  hasChanges: boolean;
  diffItems: ConfigDiffItem[];
  dirtyPathSet: Set<string>;
  validationErrors: Record<string, string>;
  feedback: { type: 'success' | 'error'; message: string } | null;
  showDiffModal: boolean;
  setShowDiffModal: (open: boolean) => void;
  focusTarget: SettingsFocusTarget | null;
  clearFocusTarget: () => void;
  getFieldValue: (path: string[], fallback?: unknown) => unknown;
  updateField: (path: string[], val: unknown, syncPaths?: string[][]) => void;
  setConfig: React.Dispatch<React.SetStateAction<Record<string, unknown>>>;
  resetChanges: () => void;
  loadConfig: () => Promise<void>;
  saveChanges: () => Promise<void>;
  navigateToTarget: (target: Omit<SettingsFocusTarget, 'nonce'>) => void;
  navigateToCredential: (credentialKey: string) => void;
}

export const SettingsConfigContext = createContext<SettingsConfigContextValue | null>(null);

export function useOptionalSettingsConfig(): SettingsConfigContextValue | null {
  return useContext(SettingsConfigContext);
}

export function useSettingsConfig(): SettingsConfigContextValue {
  const ctx = useContext(SettingsConfigContext);
  if (!ctx) {
    throw new Error('useSettingsConfig must be used inside SettingsConfigProvider');
  }
  return ctx;
}
