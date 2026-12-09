import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ApiError, api } from '../../../lib/api';
import { useDashboardStore } from '../../../store/dashboardStore';
import type { StrategyProfilesResponse } from '../../../types/openapi';
import {
  computeConfigDiff,
  getAtPath,
  setAtPath,
} from './settingsCatalogTypes';
import {
  SettingsConfigContext,
  type SettingsConfigContextValue,
  type SettingsFocusTarget,
} from './settingsConfigHook';
import { FIELD_LABEL_BY_PATH } from './settingsFieldCatalog';

export const SettingsConfigProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const isAuthenticated = useDashboardStore((s) => s.isAuthenticated);
  const authMode = useDashboardStore((s) => s.authMode);
  const fetchAuthStatus = useDashboardStore((s) => s.fetchAuthStatus);
  const setActiveTab = useDashboardStore((s) => s.setActiveTab);

  const [loading, setLoading] = useState<boolean>(true);
  const hasLoadedRef = useRef<boolean>(false);
  const [saving, setSaving] = useState<boolean>(false);
  const [initialConfig, setInitialConfig] = useState<Record<string, unknown>>({});
  const [config, setConfig] = useState<Record<string, unknown>>({});
  const [profilesInfo, setProfilesInfo] = useState<StrategyProfilesResponse | null>(null);
  const [feedback, setFeedback] = useState<{ type: 'success' | 'error'; message: string } | null>(null);
  const [validationErrors, setValidationErrors] = useState<Record<string, string>>({});
  const [showDiffModal, setShowDiffModal] = useState<boolean>(false);
  const [focusTarget, setFocusTarget] = useState<SettingsFocusTarget | null>(null);

  const loadConfig = useCallback(async () => {
    if (!hasLoadedRef.current) setLoading(true);
    setFeedback(null);
    setValidationErrors({});
    try {
      await fetchAuthStatus();
      const [res, profRes] = await Promise.all([
        api.configSettings(),
        api.strategyProfiles().catch(() => null),
      ]);
      const loaded = res.settings || {};
      setConfig(JSON.parse(JSON.stringify(loaded)));
      setInitialConfig(JSON.parse(JSON.stringify(loaded)));
      if (profRes) setProfilesInfo(profRes);
      hasLoadedRef.current = true;
    } catch (err) {
      setFeedback({
        type: 'error',
        message: `Failed to load config: ${err instanceof Error ? err.message : String(err)}`,
      });
    } finally {
      setLoading(false);
    }
  }, [fetchAuthStatus]);

  useEffect(() => {
    void loadConfig();
  }, [loadConfig]);

  const diffItems = useMemo(
    () => computeConfigDiff(initialConfig, config, FIELD_LABEL_BY_PATH),
    [initialConfig, config],
  );

  const dirtyPathSet = useMemo(() => new Set(diffItems.map((d) => d.path)), [diffItems]);
  const hasChanges = diffItems.length > 0;

  useEffect(() => {
    if (!hasChanges) return;
    const handleBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = '';
    };
    window.addEventListener('beforeunload', handleBeforeUnload);
    return () => window.removeEventListener('beforeunload', handleBeforeUnload);
  }, [hasChanges]);

  const getFieldValue = useCallback(
    (path: string[], fallback: unknown = ''): unknown => {
      const val = getAtPath(config, path, undefined);
      return val !== undefined && val !== null ? val : fallback;
    },
    [config],
  );

  const updateField = useCallback((path: string[], val: unknown, syncPaths?: string[][]) => {
    setConfig((prev) => {
      let next = setAtPath(prev, path, val);
      for (const sp of syncPaths || []) {
        next = setAtPath(next, sp, val);
      }
      return next;
    });
    const dotPath = path.join('.');
    setValidationErrors((prev) => {
      if (!(dotPath in prev)) return prev;
      const copy = { ...prev };
      delete copy[dotPath];
      return copy;
    });
  }, []);

  const resetChanges = useCallback(() => {
    setConfig(JSON.parse(JSON.stringify(initialConfig)));
    setFeedback(null);
    setValidationErrors({});
  }, [initialConfig]);

  const saveChanges = useCallback(async () => {
    if (!useDashboardStore.getState().isAuthenticated) {
      setFeedback({ type: 'error', message: 'Authentication required: Saving settings requires an authenticated owner session.' });
      setShowDiffModal(false);
      return;
    }
    setSaving(true);
    setFeedback(null);
    setValidationErrors({});
    try {
      const res = await api.updateConfigSettings(config, 'Updated via Dashboard Settings');
      setFeedback({
        type: 'success',
        message: `Configuration saved and backed up to ${res.backup_path || 'settings.yaml.bak'}. Hot-reloaded: ${res.reloaded ? 'YES' : 'NO'}.`,
      });
      setInitialConfig(JSON.parse(JSON.stringify(config)));
      setConfig(JSON.parse(JSON.stringify(config)));
      setShowDiffModal(false);
      api.strategyProfiles().then(setProfilesInfo).catch(() => {});
    } catch (err: unknown) {
      if (err instanceof ApiError && Array.isArray(err.details?.validation_errors)) {
        const nextErrs: Record<string, string> = {};
        for (const item of err.details.validation_errors as Array<{ path?: string; message?: string }>) {
          if (item.path && item.message) nextErrs[item.path] = item.message;
        }
        setValidationErrors(nextErrs);
      }
      setFeedback({
        type: 'error',
        message: `Failed to save settings: ${err instanceof Error ? err.message : String(err)}`,
      });
      setShowDiffModal(false);
    } finally {
      setSaving(false);
    }
  }, [config]);

  const navigateToTarget = useCallback(
    (target: Omit<SettingsFocusTarget, 'nonce'>) => {
      setActiveTab(target.tab);
      setFocusTarget({ ...target, nonce: Date.now() });
    },
    [setActiveTab],
  );

  const navigateToCredential = useCallback(
    (credentialKey: string) => {
      navigateToTarget({ tab: 'settings_credential', credentialKey });
    },
    [navigateToTarget],
  );

  const clearFocusTarget = useCallback(() => setFocusTarget(null), []);

  const value = useMemo<SettingsConfigContextValue>(
    () => ({
      loading,
      saving,
      isAuthenticated,
      authMode,
      config,
      initialConfig,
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
      navigateToTarget,
      navigateToCredential,
    }),
    [
      loading,
      saving,
      isAuthenticated,
      authMode,
      config,
      initialConfig,
      profilesInfo,
      hasChanges,
      diffItems,
      dirtyPathSet,
      validationErrors,
      feedback,
      showDiffModal,
      focusTarget,
      clearFocusTarget,
      getFieldValue,
      updateField,
      resetChanges,
      loadConfig,
      saveChanges,
      navigateToTarget,
      navigateToCredential,
    ],
  );

  return <SettingsConfigContext.Provider value={value}>{children}</SettingsConfigContext.Provider>;
};
