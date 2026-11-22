import React, { useEffect, useState, useMemo, useCallback } from 'react';
import { Card } from '../ui/Card';
import { Skeleton } from '../ui/Skeleton';
import { api } from '../../lib/api';
import { useDashboardStore } from '../../store/dashboardStore';
import {
  Shield,
  Clock,
  Cpu,
  AlertCircle,
  CheckCircle2,
  FileCode,
  ChevronRight,
  TrendingUp,
  FileText,
} from 'lucide-react';
import { ConfigDiffModal, type DiffItem } from './config/ConfigDiffModal';
import { ConfigSection, type ConfigSectionType } from './config/ConfigSection';
import { ConfigEditorMasthead } from './config/ConfigEditorMasthead';
import { StrategyProfileGovernanceCard } from './config/StrategyProfileGovernanceCard';
import type { StrategyProfilesResponse } from '../../types/openapi';
import YAML from 'yaml';

export const ConfigEditorPanel: React.FC = () => {
  const { userRole, fetchUserRole } = useDashboardStore();
  const [loading, setLoading] = useState<boolean>(true);
  const [saving, setSaving] = useState<boolean>(false);
  const [activeSection, setActiveSection] = useState<ConfigSectionType>('risk');
  const [rawViewMode, setRawViewMode] = useState<'yaml' | 'schema'>('yaml');
  const [initialConfig, setInitialConfig] = useState<Record<string, unknown>>({});
  const [config, setConfig] = useState<Record<string, unknown>>({});
  const [rawYaml, setRawYaml] = useState<string>('');
  const [initialRawYaml, setInitialRawYaml] = useState<string>('');
  const [feedback, setFeedback] = useState<{ type: 'success' | 'error'; message: string } | null>(null);
  const [schema, setSchema] = useState<Record<string, unknown> | null>(null);
  const [profilesInfo, setProfilesInfo] = useState<StrategyProfilesResponse | null>(null);
  const [showDiffModal, setShowDiffModal] = useState<boolean>(false);

  const isAdmin = userRole === 'admin';

  const loadConfig = useCallback(async () => {
    setLoading(true);
    setFeedback(null);
    try {
      await fetchUserRole();
      const [res, schemaRes, profRes] = await Promise.all([
        api.configSettings(),
        api.configSchema().catch(() => null),
        api.strategyProfiles().catch(() => null),
      ]);
      const loaded = res.settings || {};
      setConfig(JSON.parse(JSON.stringify(loaded)));
      setInitialConfig(JSON.parse(JSON.stringify(loaded)));
      setRawYaml(res.raw_yaml || '');
      setInitialRawYaml(res.raw_yaml || '');
      if (schemaRes) setSchema(schemaRes);
      if (profRes) setProfilesInfo(profRes);
    } catch (err) {
      setFeedback({ type: 'error', message: `Failed to load config: ${err instanceof Error ? err.message : String(err)}` });
    } finally {
      setLoading(false);
    }
  }, [fetchUserRole]);

  useEffect(() => {
    loadConfig();
  }, [loadConfig]);

  const hasChanges = useMemo(
    () => JSON.stringify(config) !== JSON.stringify(initialConfig) || rawYaml !== initialRawYaml,
    [rawYaml, initialRawYaml, config, initialConfig],
  );

  useEffect(() => {
    if (!hasChanges) return;
    const handleBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = '';
    };
    window.addEventListener('beforeunload', handleBeforeUnload);
    return () => window.removeEventListener('beforeunload', handleBeforeUnload);
  }, [hasChanges]);

  const effectiveTargetConfig = useMemo(() => {
    if (activeSection === 'raw' && rawViewMode === 'yaml' && rawYaml !== initialRawYaml) {
      try {
        const parsed = YAML.parse(rawYaml);
        if (parsed && typeof parsed === 'object') return parsed as Record<string, unknown>;
      } catch {
        // invalid YAML fallback
      }
    }
    return config;
  }, [activeSection, rawViewMode, rawYaml, initialRawYaml, config]);

  const diffItems = useMemo(() => {
    const diffs: DiffItem[] = [];
    const walk = (o1: Record<string, unknown>, o2: Record<string, unknown>, prefix = '') => {
      const keys = Array.from(new Set([...Object.keys(o1 || {}), ...Object.keys(o2 || {})]));
      for (const k of keys) {
        const p = prefix ? `${prefix}.${k}` : k;
        const v1 = o1?.[k];
        const v2 = o2?.[k];
        if (v1 === undefined && v2 !== undefined) {
          diffs.push({ path: p, oldVal: undefined, newVal: v2 });
        } else if (v1 !== undefined && v2 === undefined) {
          diffs.push({ path: p, oldVal: v1, newVal: undefined });
        } else if (
          typeof v1 === 'object' &&
          v1 !== null &&
          typeof v2 === 'object' &&
          v2 !== null &&
          !Array.isArray(v1) &&
          !Array.isArray(v2)
        ) {
          walk(v1 as Record<string, unknown>, v2 as Record<string, unknown>, p);
        } else if (JSON.stringify(v1) !== JSON.stringify(v2)) {
          diffs.push({ path: p, oldVal: v1, newVal: v2 });
        }
      }
    };
    walk(initialConfig, effectiveTargetConfig);
    return diffs;
  }, [initialConfig, effectiveTargetConfig]);

  const getFieldValue = (path: string[], fallback: unknown = ''): unknown => {
    let curr: unknown = config;
    for (const key of path) {
      if (curr === undefined || curr === null || typeof curr !== 'object') return fallback;
      curr = (curr as Record<string, unknown>)[key];
    }
    return curr !== undefined && curr !== null ? curr : fallback;
  };

  const updateField = (path: string[], val: unknown) => {
    setConfig((prev) => {
      const copy = JSON.parse(JSON.stringify(prev)) as Record<string, unknown>;
      let curr = copy;
      for (let i = 0; i < path.length - 1; i++) {
        const k = path[i];
        if (!curr[k] || typeof curr[k] !== 'object') curr[k] = {};
        curr = curr[k] as Record<string, unknown>;
      }
      curr[path[path.length - 1]] = val;
      return copy;
    });
  };

  const handleReset = () => {
    setConfig(JSON.parse(JSON.stringify(initialConfig)));
    setRawYaml(initialRawYaml);
    setFeedback(null);
  };

  const handleSave = async () => {
    if (!isAdmin) {
      setFeedback({ type: 'error', message: 'Forbidden: Saving settings requires Admin privileges.' });
      return;
    }
    setSaving(true);
    setFeedback(null);
    try {
      let payload = config;
      if (activeSection === 'raw' && rawViewMode === 'yaml' && rawYaml !== initialRawYaml) {
        try {
          const parsed = YAML.parse(rawYaml);
          if (!parsed || typeof parsed !== 'object') {
            throw new Error('Root of YAML document must be a dictionary/object.');
          }
          const isPaperEnabledIn = (obj: Record<string, unknown> | null | undefined): boolean => {
            if (!obj || typeof obj !== 'object') return true;
            const topPt = obj.paper_trading;
            if (topPt && typeof topPt === 'object' && 'enabled' in topPt && (topPt as Record<string, unknown>).enabled === false) {
              return false;
            }
            const tradingObj = obj.trading;
            if (tradingObj && typeof tradingObj === 'object') {
              const nestedPt = (tradingObj as Record<string, unknown>).paper_trading;
              if (nestedPt && typeof nestedPt === 'object' && 'enabled' in nestedPt && (nestedPt as Record<string, unknown>).enabled === false) {
                return false;
              }
            }
            return true;
          };
          const wasPaper = isPaperEnabledIn(initialConfig);
          const nextPaper = isPaperEnabledIn(parsed as Record<string, unknown>);
          if (wasPaper && !nextPaper) {
            const confirmed = window.confirm(
              'WARNING: Raw YAML disables paper_trading.enabled (LIVE mode). Backend Paper Graduation Gate (FR-5.3) will enforce graduation eligibility. Proceed?',
            );
            if (!confirmed) {
              setSaving(false);
              return;
            }
          }
          payload = parsed as Record<string, unknown>;
        } catch (yamlErr: unknown) {
          setFeedback({
            type: 'error',
            message: `Invalid YAML syntax: ${yamlErr instanceof Error ? yamlErr.message : String(yamlErr)}`,
          });
          setShowDiffModal(false);
          setSaving(false);
          return;
        }
      }
      const res = await api.updateConfigSettings(payload, 'Updated via Dashboard Config Editor');
      setFeedback({
        type: 'success',
        message: `Success: Configuration persisted and backed up to ${res.backup_path || 'settings.yaml.bak'}. Hot-reloaded: ${res.reloaded ? 'YES' : 'NO'}.`,
      });
      setInitialConfig(JSON.parse(JSON.stringify(payload)));
      setConfig(JSON.parse(JSON.stringify(payload)));
      setShowDiffModal(false);
      api.configSettings().then((r) => {
        setRawYaml(r.raw_yaml || '');
        setInitialRawYaml(r.raw_yaml || '');
      });
      api.strategyProfiles().then(setProfilesInfo).catch(() => {});
    } catch (err: unknown) {
      setFeedback({
        type: 'error',
        message: `Failed to save settings: ${err instanceof Error ? err.message : String(err)}`,
      });
      setShowDiffModal(false);
    } finally {
      setSaving(false);
    }
  };

  if (loading) {
    return (
      <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
        <Skeleton height={80} />
        <div style={{ display: 'grid', gridTemplateColumns: '240px 1fr', gap: '20px' }}>
          <Skeleton height={360} />
          <Skeleton height={500} />
        </div>
      </div>
    );
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
      <ConfigEditorMasthead
        userRole={userRole}
        isAdmin={isAdmin}
        hasChanges={hasChanges}
        saving={saving}
        onReset={handleReset}
        onOpenDiffModal={() => setShowDiffModal(true)}
      />

      {feedback && (
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: '10px',
            padding: '12px 16px',
            borderRadius: '2px',
            border: `1px solid ${feedback.type === 'success' ? 'var(--color-profit)' : 'var(--color-loss)'}`,
            background: feedback.type === 'success' ? 'var(--color-gain-bg)' : 'var(--color-loss-bg)',
            color: feedback.type === 'success' ? 'var(--color-profit)' : 'var(--color-loss)',
            fontSize: '12px',
            fontFamily: 'var(--font-precision)',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
            {feedback.type === 'success' ? <CheckCircle2 size={16} /> : <AlertCircle size={16} />}
            <span>{feedback.message}</span>
          </div>
          {feedback.type === 'error' && (
            <button
              type="button"
              onClick={loadConfig}
              style={{
                padding: '4px 10px',
                background: 'transparent',
                border: '1px solid var(--color-loss)',
                borderRadius: '2px',
                color: 'var(--color-loss)',
                fontFamily: 'var(--font-mono)',
                fontSize: '11px',
                fontWeight: 600,
                cursor: 'pointer',
                textTransform: 'uppercase',
              }}
            >
              Retry
            </button>
          )}
        </div>
      )}

      <StrategyProfileGovernanceCard
        isAdmin={isAdmin}
        profilesInfo={profilesInfo}
        getFieldValue={getFieldValue}
        updateField={updateField}
        setConfig={setConfig}
      />

      <div style={{ display: 'grid', gridTemplateColumns: '260px 1fr', gap: '16px', alignItems: 'start' }}>
        <Card className="ledger-card" padding="12px">
          <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
            {[
              { id: 'risk', label: 'Risk Management', icon: Shield, desc: 'Drawdown, limits & sizing' },
              { id: 'symbols', label: 'Symbol Watchlist', icon: TrendingUp, desc: 'Monitored pairs & assets' },
              { id: 'llm', label: 'LLM Task Roles', icon: Cpu, desc: 'Model routing & fallbacks' },
              { id: 'scheduler', label: 'Scheduler Intervals', icon: Clock, desc: 'Cycle & news frequencies' },
              { id: 'paper', label: 'Paper Trading', icon: FileText, desc: 'Simulation guardrails' },
              { id: 'raw', label: 'Raw YAML Viewer', icon: FileCode, desc: 'Direct settings.yaml' },
            ].map((sec) => {
              const active = activeSection === sec.id;
              const Icon = sec.icon;
              return (
                <button
                  key={sec.id}
                  onClick={() => setActiveSection(sec.id as ConfigSectionType)}
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    padding: '10px 12px',
                    borderRadius: '2px',
                    background: active ? 'var(--color-surface-card)' : 'transparent',
                    border: `1px solid ${active ? 'var(--color-brass)' : 'transparent'}`,
                    borderLeft: active ? '3px solid var(--color-brass)' : '1px solid transparent',
                    color: active ? 'var(--color-brass)' : 'var(--color-ink-muted)',
                    cursor: 'pointer',
                    textAlign: 'left',
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
                    <Icon size={16} />
                    <div>
                      <div style={{ fontWeight: active ? 700 : 500, fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.04em' }}>
                        {sec.label}
                      </div>
                      <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-precision)' }}>
                        {sec.desc}
                      </div>
                    </div>
                  </div>
                  <ChevronRight size={12} style={{ opacity: active ? 1 : 0.4 }} />
                </button>
              );
            })}
          </div>
        </Card>

        <Card className="ledger-card" padding="20px">
          <ConfigSection
            activeSection={activeSection}
            isAdmin={isAdmin}
            getFieldValue={getFieldValue}
            updateField={updateField}
            rawViewMode={rawViewMode}
            setRawViewMode={setRawViewMode}
            rawYaml={rawYaml}
            setRawYaml={setRawYaml}
            schema={schema}
          />
        </Card>
      </div>

      <ConfigDiffModal
        isOpen={showDiffModal}
        onClose={() => setShowDiffModal(false)}
        onConfirm={handleSave}
        saving={saving}
        diffItems={diffItems}
        targetConfig={effectiveTargetConfig}
      />
    </div>
  );
};
