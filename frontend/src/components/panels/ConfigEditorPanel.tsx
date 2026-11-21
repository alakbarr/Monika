import React, { useEffect, useState, useMemo, useCallback } from 'react';
import { Card } from '../ui/Card';
import { Badge } from '../ui/Badge';
import { Skeleton } from '../ui/Skeleton';
import { api } from '../../lib/api';
import { useDashboardStore } from '../../store/dashboardStore';
import {
  Shield,
  Clock,
  Cpu,
  Save,
  RotateCcw,
  AlertCircle,
  CheckCircle2,
  FileCode,
  ChevronRight,
  TrendingUp,
  FileText,
} from 'lucide-react';
import { ConfigDiffModal, type DiffItem } from './config/ConfigDiffModal';
import { ConfigSection, type ConfigSectionType } from './config/ConfigSection';
import type { StrategyProfilesResponse, StrategyProfileSpec } from '../../types/openapi';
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

  // Check unsaved changes
  const hasChanges = useMemo(() => {
    return (
      JSON.stringify(config) !== JSON.stringify(initialConfig) ||
      rawYaml !== initialRawYaml
    );
  }, [rawYaml, initialRawYaml, config, initialConfig]);

  // Unsaved changes beforeunload protection
  useEffect(() => {
    if (!hasChanges) return;
    const handleBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = '';
    };
    window.addEventListener('beforeunload', handleBeforeUnload);
    return () => window.removeEventListener('beforeunload', handleBeforeUnload);
  }, [hasChanges]);

  // If user is editing raw YAML, parse it to reflect in diff and payload
  const effectiveTargetConfig = useMemo(() => {
    if (activeSection === 'raw' && rawViewMode === 'yaml' && rawYaml !== initialRawYaml) {
      try {
        const parsed = YAML.parse(rawYaml);
        if (parsed && typeof parsed === 'object') return parsed;
      } catch {}
    }
    return config;
  }, [activeSection, rawViewMode, rawYaml, initialRawYaml, config]);

  // Compute key-by-key differences between initial and current config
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
          typeof v1 === 'object' && v1 !== null &&
          typeof v2 === 'object' && v2 !== null &&
          !Array.isArray(v1) && !Array.isArray(v2)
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

  // Helper to get nested field value safely
  const getFieldValue = (path: string[], fallback: unknown = ''): unknown => {
    let curr: unknown = config;
    for (const key of path) {
      if (curr === undefined || curr === null || typeof curr !== 'object') return fallback;
      curr = (curr as Record<string, unknown>)[key];
    }
    return curr !== undefined && curr !== null ? curr : fallback;
  };

  // Helper to mutate nested field in state immutably
  const updateField = (path: string[], val: unknown) => {
    setConfig((prev) => {
      const copy = JSON.parse(JSON.stringify(prev));
      let curr = copy;
      for (let i = 0; i < path.length - 1; i++) {
        const k = path[i];
        if (!curr[k] || typeof curr[k] !== 'object') curr[k] = {};
        curr = curr[k];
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
              'WARNING: Raw YAML disables paper_trading.enabled (LIVE mode). Backend Paper Graduation Gate (FR-5.3) will enforce graduation eligibility. Proceed?'
            );
            if (!confirmed) {
              setSaving(false);
              return;
            }
          }
          payload = parsed;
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
      // Reload raw yaml & strategy profiles from backend
      api.configSettings().then(r => {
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
      {/* Swiss Liquid Glass Masthead */}
      <div
        className="liquid-glass-panel"
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          padding: '16px 20px',
          flexWrap: 'wrap',
          gap: '12px',
          borderLeft: '3px solid var(--color-brass)',
        }}
      >
        <div>
          <span className="editorial-kicker">
            I. HOT-RELOADABLE GOVERNANCE · SYSTEM SETTINGS
          </span>
          <div style={{ display: 'flex', alignItems: 'center', gap: '10px', marginTop: '2px' }}>
            <h2
              style={{
                fontFamily: 'var(--font-display)',
                fontSize: 'var(--text-title-lg)',
                fontWeight: 400,
                margin: 0,
                color: 'var(--color-ink)',
                letterSpacing: '-0.02em',
              }}
            >
              System Configuration &amp; Parameter Vault
            </h2>
            <Badge variant={isAdmin ? 'profit' : 'neutral'} size="sm">
              ROLE: {(userRole || 'VIEWER').toUpperCase()}
            </Badge>
            {hasChanges && (
              <Badge variant="warn" size="sm">
                UNSAVED CHANGES
              </Badge>
            )}
          </div>
          <p style={{ fontSize: '12px', color: 'var(--color-text-muted)', margin: '4px 0 0 0', fontFamily: 'var(--font-precision)' }}>
            Real-time validation against TradingAgentConfig schema with automated backup (.bak) & hot-reload.
          </p>
        </div>

        {/* Global Toolbar Actions */}
        <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
          <button
            onClick={handleReset}
            disabled={!hasChanges || saving}
            className="typewriter-btn"
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: '6px',
              padding: '6px 14px',
              background: 'transparent',
              border: '1px solid var(--color-border)',
              borderRadius: '2px',
              color: hasChanges ? 'var(--color-ink)' : 'var(--color-ink-muted)',
              cursor: hasChanges ? 'pointer' : 'not-allowed',
              fontSize: '11px',
              textTransform: 'uppercase',
              letterSpacing: '0.04em',
              fontFamily: 'var(--font-precision)',
            }}
          >
            <RotateCcw size={12} />
            Reset Changes
          </button>

          <button
            onClick={() => setShowDiffModal(true)}
            disabled={!hasChanges || !isAdmin || saving}
            className="typewriter-btn"
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: '6px',
              padding: '6px 16px',
              background: hasChanges && isAdmin ? 'var(--color-brass)' : 'var(--color-surface)',
              border: '1px solid var(--color-border)',
              borderRadius: '2px',
              color: hasChanges && isAdmin ? 'var(--color-paper-dark)' : 'var(--color-ink-muted)',
              fontWeight: 700,
              fontSize: '11px',
              cursor: hasChanges && isAdmin ? 'pointer' : 'not-allowed',
              textTransform: 'uppercase',
              letterSpacing: '0.04em',
              fontFamily: 'var(--font-precision)',
            }}
          >
            <Save size={12} />
            {saving ? 'Saving...' : 'Review & Save'}
          </button>
        </div>
      </div>

      {/* Feedback Banner */}
      {feedback && (
        <div style={{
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
        }}>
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

      {/* Strategy Profile Selector & Execution Mode Panel */}
      {(() => {
        const currentProfile = String(getFieldValue(['trading', 'strategy_profile'], profilesInfo?.active_profile || 'ai_only'));
        const currentMode = String(getFieldValue(['trading', 'decision_mode'], profilesInfo?.decision_mode || 'ai_only'));
        const paperEnabled = Boolean(
          getFieldValue(['trading', 'paper_trading', 'enabled'], getFieldValue(['paper_trading', 'enabled'], true))
        );
        const coreStrategies = [
          { id: 'connors_rsi2_equity', title: 'Connors RSI(2) D1 Equities (303 US CFDs)' },
          { id: 'asia_brk_metals', title: 'Asia Breakout M15 Metals (XAU/XAG)' },
          { id: 'metals_donchian_trend', title: 'Donchian(20) H4 Trend Metals (XAU/XAG)' },
          { id: 'london_gold_breakout', title: 'London Gold Breakout H1 (XAUUSD)' },
        ];
        const stageProfile = (prof: StrategyProfileSpec) => {
          if (!isAdmin) return;
          setConfig((prev) => {
            const next = JSON.parse(JSON.stringify(prev));
            const trading = next.trading && typeof next.trading === 'object' ? next.trading : {};
            trading.strategy_profile = prof.profile_id;
            trading.decision_mode = prof.decision_mode;
            trading.allow_hedging = false;
            if (typeof prof.auto_execute_min_confluence === 'number') {
              trading.auto_execute_min_confluence = prof.auto_execute_min_confluence;
            }
            trading.asset_universe = [...(prof.asset_universe || [])];
            trading.symbols = [...(prof.asset_universe || [])];
            trading.risk = { ...(trading.risk || {}), ...(prof.risk || {}) };
            const prevEdge = trading.edge_strategy && typeof trading.edge_strategy === 'object' ? trading.edge_strategy : {};
            const disabledExisting = Object.fromEntries(
              Object.keys(prevEdge.strategies && typeof prevEdge.strategies === 'object' ? prevEdge.strategies : {}).map((sid) => [
                sid,
                { enabled: false },
              ])
            );
            trading.edge_strategy = {
              ...prevEdge,
              strategies: { ...disabledExisting, ...(prof.strategies || {}) },
            };
            // Strictly preserve paper_trading.enabled (separate governance control)
            const prevTrading =
              prev?.trading && typeof prev.trading === 'object'
                ? (prev.trading as Record<string, unknown>)
                : null;
            if (prevTrading?.paper_trading !== undefined) {
              trading.paper_trading = JSON.parse(JSON.stringify(prevTrading.paper_trading));
            }
            next.trading = trading;
            return next;
          });
        };

        return (
          <Card className="ledger-card" padding="16px">
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '10px', marginBottom: '12px' }}>
              <div>
                <div style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-brass)', fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.06em' }}>
                  QUANT STRATEGY PROFILE GOVERNANCE
                </div>
                <div style={{ fontSize: '12px', color: 'var(--color-ink-muted)', marginTop: '2px' }}>
                  Select a calibrated multi-asset profile or individual strategies. Changes stage into Diff Preview without altering Paper/Live state.
                </div>
              </div>
              <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                <Badge variant={paperEnabled ? 'neutral' : 'loss'} size="sm">
                  {paperEnabled ? 'MODE: PAPER SAFE' : 'MODE: LIVE BROKER'}
                </Badge>
                <select
                  aria-label="Decision Mode"
                  disabled={!isAdmin}
                  value={currentMode}
                  onChange={(e) => updateField(['trading', 'decision_mode'], e.target.value)}
                  style={{
                    padding: '4px 10px',
                    borderRadius: '2px',
                    border: '1px solid var(--color-border)',
                    background: 'var(--color-surface)',
                    color: 'var(--color-ink)',
                    fontFamily: 'var(--font-mono)',
                    fontSize: '11px',
                    cursor: isAdmin ? 'pointer' : 'not-allowed',
                  }}
                >
                  <option value="quant_profile">decision_mode: quant_profile</option>
                  <option value="hybrid">decision_mode: hybrid</option>
                  <option value="ai_only">decision_mode: ai_only</option>
                </select>
              </div>
            </div>

            {profilesInfo?.profiles && (
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: '10px', marginBottom: '12px' }}>
                {profilesInfo.profiles.map((prof) => {
                  const selected = currentProfile === prof.profile_id;
                  const isRec = prof.profile_id === 'hybrid_optimal' || prof.profile_id === 'profile_b_optimal';
                  return (
                    <button
                      key={prof.profile_id}
                      type="button"
                      disabled={!isAdmin}
                      onClick={() => stageProfile(prof)}
                      style={{
                        textAlign: 'left',
                        padding: '12px',
                        borderRadius: '2px',
                        background: selected ? 'var(--color-surface-card)' : 'var(--color-surface)',
                        border: `1px solid ${selected ? 'var(--color-brass)' : 'var(--color-rule)'}`,
                        borderLeft: selected ? '3px solid var(--color-brass)' : '1px solid var(--color-rule)',
                        cursor: isAdmin ? 'pointer' : 'not-allowed',
                      }}
                    >
                      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '6px' }}>
                        <span style={{ fontSize: '12px', fontWeight: 700, color: 'var(--color-ink)' }}>
                          {prof.short_name}
                        </span>
                        {isRec && (
                          <Badge variant="profit" size="sm">
                            Recommended
                          </Badge>
                        )}
                      </div>
                      <div style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)', marginTop: '6px' }}>
                        {prof.expected_trades_per_year}/yr · WR {prof.expected_win_rate_pct} · {prof.expected_cagr_pct} CAGR · DD {prof.expected_max_dd_pct}
                      </div>
                    </button>
                  );
                })}
              </div>
            )}

            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '14px', borderTop: '1px solid var(--color-rule)', paddingTop: '10px' }}>
              {coreStrategies.map((st) => {
                const enabled = Boolean(
                  getFieldValue(['trading', 'edge_strategy', 'strategies', st.id, 'enabled'], currentMode !== 'ai_only')
                );
                return (
                  <label
                    key={st.id}
                    style={{
                      display: 'inline-flex',
                      alignItems: 'center',
                      gap: '6px',
                      fontSize: '11px',
                      fontFamily: 'var(--font-mono)',
                      color: 'var(--color-ink)',
                      cursor: isAdmin ? 'pointer' : 'not-allowed',
                    }}
                  >
                    <input
                      type="checkbox"
                      disabled={!isAdmin}
                      checked={enabled}
                      onChange={(e) =>
                        updateField(['trading', 'edge_strategy', 'strategies', st.id, 'enabled'], e.target.checked)
                      }
                    />
                    {st.title}
                  </label>
                );
              })}
            </div>
          </Card>
        );
      })()}

      {/* Main Layout: Nav Sidebar + Form Body */}
      <div style={{ display: 'grid', gridTemplateColumns: '260px 1fr', gap: '16px', alignItems: 'start' }}>
        {/* Navigation Sidebar */}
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
                      <div style={{ fontWeight: active ? 700 : 500, fontSize: '12px', textTransform: 'uppercase', letterSpacing: '0.04em' }}>{sec.label}</div>
                      <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-precision)' }}>{sec.desc}</div>
                    </div>
                  </div>
                  <ChevronRight size={12} style={{ opacity: active ? 1 : 0.4 }} />
                </button>
              );
            })}
          </div>
        </Card>

        {/* Section Body Card */}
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

      {/* Confirmation Diff Modal */}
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
