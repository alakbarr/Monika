import React, { useCallback, useEffect, useState } from 'react';
import { BarChart3, ChevronDown, ChevronRight, DollarSign, ShieldAlert, SlidersHorizontal } from 'lucide-react';
import { api } from '../../../lib/api';
import { useDashboardStore } from '../../../store/dashboardStore';
import type { BudgetAndLimitsResponse } from '../../../types/openapi';
import { TokenAuditPanel } from '../TokenAuditPanel';

const LABEL_STYLE: React.CSSProperties = {
  display: 'flex',
  flexDirection: 'column',
  gap: '4px',
  fontSize: '11px',
  fontWeight: 600,
  color: 'var(--color-ink-muted)',
  fontFamily: 'var(--font-mono)',
};

interface ProviderRateDraft {
  max_concurrent_per_key: number;
  hot_path_max_wait_seconds: string;
  interactive_max_wait_seconds: string;
  normal_max_wait_seconds: string;
  tpm_safety_factor: string;
  window_seconds: string;
  rpd_alert_threshold_pct: string;
}

interface BucketDraft {
  enforce: boolean;
  daily_budget_usd: string;
  weekly_budget_usd: string;
  monthly_budget_usd: string;
}

type BudgetViewMode = 'controls' | 'analytics';

export const BudgetSettingsTab: React.FC = () => {
  const isAuthenticated = useDashboardStore((s) => s.isAuthenticated);
  const llmQuota = useDashboardStore((s) => s.llmQuota);

  const [viewMode, setViewMode] = useState<BudgetViewMode>('controls');
  const [budget, setBudget] = useState<BudgetAndLimitsResponse | null>(null);
  const [dailyUsd, setDailyUsd] = useState('3');
  const [weeklyUsd, setWeeklyUsd] = useState('18');
  const [monthlyUsd, setMonthlyUsd] = useState('60');
  const [alertThresholdPct, setAlertThresholdPct] = useState('80');
  const [dailyTokBudget, setDailyTokBudget] = useState('0');
  const [dailyAnthropicLimit, setDailyAnthropicLimit] = useState('0');
  const [dailyGeminiLimit, setDailyGeminiLimit] = useState('0');
  const [dailyTokenLimit, setDailyTokenLimit] = useState('0');
  const [enforce, setEnforce] = useState(true);

  const [cycleEnforce, setCycleEnforce] = useState(true);
  const [maxCycleCostUsd, setMaxCycleCostUsd] = useState('');
  const [maxCycleTokens, setMaxCycleTokens] = useState('');

  const [tradingBucket, setTradingBucket] = useState<BucketDraft>({
    enforce: true,
    daily_budget_usd: '3',
    weekly_budget_usd: '18',
    monthly_budget_usd: '60',
  });
  const [generalBucket, setGeneralBucket] = useState<BucketDraft>({
    enforce: true,
    daily_budget_usd: '1',
    weekly_budget_usd: '5',
    monthly_budget_usd: '15',
  });
  const [autonomousBucket, setAutonomousBucket] = useState<BucketDraft>({
    enforce: false,
    daily_budget_usd: '',
    weekly_budget_usd: '',
    monthly_budget_usd: '',
  });

  const [provLimits, setProvLimits] = useState<Record<string, ProviderRateDraft>>({});
  const [showAdvancedBuckets, setShowAdvancedBuckets] = useState(false);
  const [showAllProviders, setShowAllProviders] = useState(false);
  const [saving, setSaving] = useState(false);
  const [feedback, setFeedback] = useState<{ type: 'ok' | 'err'; msg: string } | null>(null);

  const loadBudget = useCallback(async () => {
    if (!isAuthenticated) return;
    try {
      const res = await api.budgetAndLimits();
      setBudget(res);
      setEnforce(Boolean(res.enforce ?? true));
      setDailyUsd(String(res.daily_budget_usd ?? 3));
      setWeeklyUsd(String(res.weekly_budget_usd ?? 18));
      setMonthlyUsd(String(res.monthly_budget_usd ?? 60));
      setAlertThresholdPct(String(res.alert_threshold_pct ?? 80));
      setDailyTokBudget(String(res.daily_token_budget ?? 0));
      setDailyAnthropicLimit(String(res.daily_anthropic_limit ?? 0));
      setDailyGeminiLimit(String(res.daily_gemini_limit ?? 0));
      setDailyTokenLimit(String(res.daily_token_limit ?? 0));

      const cb = (res.cycle_budget || {}) as Record<string, unknown>;
      setCycleEnforce(Boolean(cb.enforce ?? true));
      setMaxCycleCostUsd(cb.max_cycle_cost_usd != null ? String(cb.max_cycle_cost_usd) : '');
      setMaxCycleTokens(cb.max_cycle_tokens != null ? String(cb.max_cycle_tokens) : '');

      const tb = res.buckets?.trading;
      if (tb) {
        setTradingBucket({
          enforce: Boolean(tb.enforce ?? true),
          daily_budget_usd: tb.daily_budget_usd != null ? String(tb.daily_budget_usd) : '',
          weekly_budget_usd: tb.weekly_budget_usd != null ? String(tb.weekly_budget_usd) : '',
          monthly_budget_usd: tb.monthly_budget_usd != null ? String(tb.monthly_budget_usd) : '',
        });
      }
      const gb = res.buckets?.general;
      if (gb) {
        setGeneralBucket({
          enforce: Boolean(gb.enforce ?? true),
          daily_budget_usd: gb.daily_budget_usd != null ? String(gb.daily_budget_usd) : '',
          weekly_budget_usd: gb.weekly_budget_usd != null ? String(gb.weekly_budget_usd) : '',
          monthly_budget_usd: gb.monthly_budget_usd != null ? String(gb.monthly_budget_usd) : '',
        });
      }
      const ab = (res.buckets as Record<string, { enforce?: boolean; daily_budget_usd?: number | null; weekly_budget_usd?: number | null; monthly_budget_usd?: number | null } | undefined> | undefined)?.autonomous;
      if (ab) {
        setAutonomousBucket({
          enforce: Boolean(ab.enforce ?? false),
          daily_budget_usd: ab.daily_budget_usd != null ? String(ab.daily_budget_usd) : '',
          weekly_budget_usd: ab.weekly_budget_usd != null ? String(ab.weekly_budget_usd) : '',
          monthly_budget_usd: ab.monthly_budget_usd != null ? String(ab.monthly_budget_usd) : '',
        });
      }

      const nextProv: Record<string, ProviderRateDraft> = {};
      for (const [pName, cfg] of Object.entries(res.provider_rate_limits || {})) {
        nextProv[pName] = {
          max_concurrent_per_key: Number(cfg.max_concurrent_per_key ?? 2),
          hot_path_max_wait_seconds: cfg.hot_path_max_wait_seconds != null ? String(cfg.hot_path_max_wait_seconds) : '',
          interactive_max_wait_seconds: cfg.interactive_max_wait_seconds != null ? String(cfg.interactive_max_wait_seconds) : '',
          normal_max_wait_seconds: cfg.normal_max_wait_seconds != null ? String(cfg.normal_max_wait_seconds) : '',
          tpm_safety_factor: cfg.tpm_safety_factor != null ? String(cfg.tpm_safety_factor) : '',
          window_seconds: cfg.window_seconds != null ? String(cfg.window_seconds) : '',
          rpd_alert_threshold_pct: cfg.rpd_alert_threshold_pct != null ? String(cfg.rpd_alert_threshold_pct) : '',
        };
      }
      setProvLimits(nextProv);
    } catch (err) {
      setFeedback({ type: 'err', msg: err instanceof Error ? err.message : 'Unable to load budget controls.' });
    }
  }, [isAuthenticated]);

  useEffect(() => {
    void loadBudget();
  }, [loadBudget]);

  const toOptNum = (raw: string): number | undefined => {
    const t = raw.trim();
    if (!t) return undefined;
    return Number(t);
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setFeedback(null);
    try {
      const providerRateLimits: Record<string, Record<string, unknown>> = {};
      for (const [prov, draft] of Object.entries(provLimits)) {
        const entry: Record<string, unknown> = {
          max_concurrent_per_key: Math.max(1, Math.trunc(draft.max_concurrent_per_key)),
        };
        const hotWait = toOptNum(draft.hot_path_max_wait_seconds);
        if (hotWait !== undefined) entry.hot_path_max_wait_seconds = hotWait;
        const intWait = toOptNum(draft.interactive_max_wait_seconds);
        if (intWait !== undefined) entry.interactive_max_wait_seconds = intWait;
        const normWait = toOptNum(draft.normal_max_wait_seconds);
        if (normWait !== undefined) entry.normal_max_wait_seconds = normWait;
        const tpm = toOptNum(draft.tpm_safety_factor);
        if (tpm !== undefined) entry.tpm_safety_factor = tpm;
        const win = toOptNum(draft.window_seconds);
        if (win !== undefined) entry.window_seconds = win;
        const rpd = toOptNum(draft.rpd_alert_threshold_pct);
        if (rpd !== undefined) entry.rpd_alert_threshold_pct = rpd;
        providerRateLimits[prov] = entry;
      }

      const cyclePayload: Record<string, unknown> = { enforce: cycleEnforce };
      const cCost = toOptNum(maxCycleCostUsd);
      if (cCost !== undefined) cyclePayload.max_cycle_cost_usd = cCost;
      const cTok = toOptNum(maxCycleTokens);
      if (cTok !== undefined) cyclePayload.max_cycle_tokens = Math.trunc(cTok);

      const res = await api.updateBudgetAndLimits({
        enforce,
        daily_budget_usd: Number(dailyUsd) || 0,
        weekly_budget_usd: Number(weeklyUsd) || 0,
        monthly_budget_usd: Number(monthlyUsd) || 0,
        alert_threshold_pct: Math.min(100, Math.max(0, Number(alertThresholdPct) || 80)),
        daily_token_budget: Math.max(0, Math.trunc(Number(dailyTokBudget) || 0)),
        daily_anthropic_limit: Math.max(0, Math.trunc(Number(dailyAnthropicLimit) || 0)),
        daily_gemini_limit: Math.max(0, Math.trunc(Number(dailyGeminiLimit) || 0)),
        daily_token_limit: Math.max(0, Math.trunc(Number(dailyTokenLimit) || 0)),
        cycle_budget: cyclePayload,
        buckets: {
          trading: {
            enforce: tradingBucket.enforce,
            daily_budget_usd: toOptNum(tradingBucket.daily_budget_usd) ?? null,
            weekly_budget_usd: toOptNum(tradingBucket.weekly_budget_usd) ?? null,
            monthly_budget_usd: toOptNum(tradingBucket.monthly_budget_usd) ?? null,
          },
          general: {
            enforce: generalBucket.enforce,
            daily_budget_usd: toOptNum(generalBucket.daily_budget_usd) ?? null,
            weekly_budget_usd: toOptNum(generalBucket.weekly_budget_usd) ?? null,
            monthly_budget_usd: toOptNum(generalBucket.monthly_budget_usd) ?? null,
          },
          autonomous: {
            enforce: autonomousBucket.enforce,
            daily_budget_usd: toOptNum(autonomousBucket.daily_budget_usd) ?? null,
            weekly_budget_usd: toOptNum(autonomousBucket.weekly_budget_usd) ?? null,
            monthly_budget_usd: toOptNum(autonomousBucket.monthly_budget_usd) ?? null,
          },
        },
        provider_rate_limits: providerRateLimits,
      });
      setBudget(res);
      setFeedback({ type: 'ok', msg: 'Budget ceilings, buckets & provider rate limiters updated.' });
    } catch (err) {
      setFeedback({ type: 'err', msg: err instanceof Error ? err.message : 'Failed updating budget.' });
    } finally {
      setSaving(false);
    }
  };

  const handleClearPause = async (bucket?: 'trading' | 'general' | 'autonomous') => {
    setFeedback(null);
    try {
      const res = await api.clearBudgetPause(bucket);
      setFeedback({ type: 'ok', msg: res.message || 'Budget pause cleared.' });
      await loadBudget();
    } catch (err) {
      setFeedback({ type: 'err', msg: err instanceof Error ? err.message : 'Failed clearing budget pause.' });
    }
  };

  const updateProvField = (prov: string, patch: Partial<ProviderRateDraft>) => {
    setProvLimits((prev) => ({
      ...prev,
      [prov]: { ...prev[prov], ...patch },
    }));
  };

  const providerEntries = Object.entries(provLimits);
  const collapseProviders = providerEntries.length > 6;
  const providersVisible = !collapseProviders || showAllProviders;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <div className="ws-toolbar" style={{ flexWrap: 'wrap' }}>
        <div className="ws-seg-group" role="tablist" aria-label="Budget view switcher">
          <button
            type="button"
            role="tab"
            aria-selected={viewMode === 'controls'}
            className={`ws-seg-btn ${viewMode === 'controls' ? 'ws-seg-btn--active' : ''}`}
            onClick={() => setViewMode('controls')}
          >
            <SlidersHorizontal size={12} /> Controls &amp; Rate Limiters
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={viewMode === 'analytics'}
            className={`ws-seg-btn ${viewMode === 'analytics' ? 'ws-seg-btn--active' : ''}`}
            onClick={() => setViewMode('analytics')}
          >
            <BarChart3 size={12} /> Usage &amp; Cost Ledger
          </button>
        </div>
        {budget?.live_status && Object.keys(budget.live_status).length > 0 && (
          <span className="ws-pill ws-pill--gain" style={{ fontFamily: 'var(--font-mono)' }}>
            LIVE TRACKER ACTIVE
          </span>
        )}
      </div>

      {viewMode === 'controls' ? (
        <>
          {isAuthenticated ? (
            <div className="ws-surface">
              <div className="ws-section-head">
                <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                  <DollarSign size={14} color="var(--color-warn)" />
                  <span className="ws-section-title">LLM BUDGET CIRCUIT BREAKER &amp; RATE LIMITERS</span>
                </div>
                <button type="button" className="ws-btn-subtle" onClick={() => void handleClearPause()}>
                  <ShieldAlert size={12} /> CLEAR BUDGET PAUSE
                </button>
              </div>

              <div className="ws-section-body">
                <form onSubmit={handleSave} style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '10px', padding: '8px 12px', borderRadius: '8px', background: 'var(--color-well)', border: '1px solid var(--color-rule-soft)' }}>
                    <label className="ws-switch" style={{ fontSize: '12px', fontFamily: 'var(--font-mono)', fontWeight: 600 }}>
                      <input type="checkbox" checked={enforce} onChange={(e) => setEnforce(e.target.checked)} />
                      <span className="ws-switch-track" aria-hidden="true" />
                      <span>ENFORCE BUDGET BREAKER</span>
                    </label>
                    <span className={`ws-pill ${enforce ? 'ws-pill--warn' : 'ws-pill--gain'}`} style={{ fontFamily: 'var(--font-mono)', fontSize: '11px' }}>
                      {enforce ? 'ENFORCED' : 'UNLIMITED MODE (NO CAP)'}
                    </span>
                  </div>

                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: '10px' }}>
                    <label style={LABEL_STYLE}>
                      DAILY BUDGET (USD)
                      <input type="number" step="0.5" min="0" value={dailyUsd} onChange={(e) => setDailyUsd(e.target.value)} className="ws-field-control ws-field-control--full tabular-nums" style={{ fontFamily: 'var(--font-mono)' }} />
                    </label>
                    <label style={LABEL_STYLE}>
                      WEEKLY BUDGET (USD)
                      <input type="number" step="1" min="0" value={weeklyUsd} onChange={(e) => setWeeklyUsd(e.target.value)} className="ws-field-control ws-field-control--full tabular-nums" style={{ fontFamily: 'var(--font-mono)' }} />
                    </label>
                    <label style={LABEL_STYLE}>
                      MONTHLY BUDGET (USD)
                      <input type="number" step="1" min="0" value={monthlyUsd} onChange={(e) => setMonthlyUsd(e.target.value)} className="ws-field-control ws-field-control--full tabular-nums" style={{ fontFamily: 'var(--font-mono)' }} />
                    </label>
                    <label style={LABEL_STYLE}>
                      ALERT THRESHOLD (%)
                      <input type="number" step="5" min="0" max="100" value={alertThresholdPct} onChange={(e) => setAlertThresholdPct(e.target.value)} className="ws-field-control ws-field-control--full tabular-nums" style={{ fontFamily: 'var(--font-mono)' }} />
                    </label>
                    <label style={LABEL_STYLE}>
                      DAILY TOKEN BUDGET
                      <input type="number" step="1000" min="0" value={dailyTokBudget} onChange={(e) => setDailyTokBudget(e.target.value)} className="ws-field-control ws-field-control--full tabular-nums" style={{ fontFamily: 'var(--font-mono)' }} />
                    </label>
                  </div>

                  {/* Advanced Buckets & Cycle Budget */}
                  <div className="ws-settings-accordion">
                    <button
                      type="button"
                      className="ws-settings-accordion-head"
                      aria-expanded={showAdvancedBuckets}
                      onClick={() => setShowAdvancedBuckets((v) => !v)}
                    >
                      <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                        {showAdvancedBuckets ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                        <div>
                          <div style={{ fontSize: '12.5px', fontWeight: 700, color: 'var(--color-ink)' }}>
                            Cost Buckets (Trading vs General), Cycle Budget &amp; Provider Caps
                          </div>
                          <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                            Fine-tune isolated trading/general spend ceilings and per-cycle token/USD caps.
                          </div>
                        </div>
                      </div>
                    </button>
                    {showAdvancedBuckets && (
                      <div className="ws-settings-accordion-body">
                        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: '12px' }}>
                          <div className="ws-field-card">
                            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                              <strong style={{ fontSize: '12px' }}>Trading Bucket</strong>
                              <label className="ws-switch" style={{ fontSize: '11px' }}>
                                <input type="checkbox" checked={tradingBucket.enforce} onChange={(e) => setTradingBucket({ ...tradingBucket, enforce: e.target.checked })} />
                                <span className="ws-switch-track" aria-hidden="true" />
                                <span>Enforce</span>
                              </label>
                            </div>
                            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: '6px' }}>
                              <label style={LABEL_STYLE}>Daily $<input type="number" step="0.5" min="0" aria-label="Trading bucket daily USD" value={tradingBucket.daily_budget_usd} onChange={(e) => setTradingBucket({ ...tradingBucket, daily_budget_usd: e.target.value })} className="ws-field-control ws-field-control--full tabular-nums" /></label>
                              <label style={LABEL_STYLE}>Weekly $<input type="number" step="1" min="0" aria-label="Trading bucket weekly USD" value={tradingBucket.weekly_budget_usd} onChange={(e) => setTradingBucket({ ...tradingBucket, weekly_budget_usd: e.target.value })} className="ws-field-control ws-field-control--full tabular-nums" /></label>
                              <label style={LABEL_STYLE}>Monthly $<input type="number" step="1" min="0" aria-label="Trading bucket monthly USD" value={tradingBucket.monthly_budget_usd} onChange={(e) => setTradingBucket({ ...tradingBucket, monthly_budget_usd: e.target.value })} className="ws-field-control ws-field-control--full tabular-nums" /></label>
                            </div>
                          </div>

                          <div className="ws-field-card">
                            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                              <strong style={{ fontSize: '12px' }}>General / Chat Bucket</strong>
                              <label className="ws-switch" style={{ fontSize: '11px' }}>
                                <input type="checkbox" checked={generalBucket.enforce} onChange={(e) => setGeneralBucket({ ...generalBucket, enforce: e.target.checked })} />
                                <span className="ws-switch-track" aria-hidden="true" />
                                <span>Enforce</span>
                              </label>
                            </div>
                            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: '6px' }}>
                              <label style={LABEL_STYLE}>Daily $<input type="number" step="0.5" min="0" aria-label="General bucket daily USD" value={generalBucket.daily_budget_usd} onChange={(e) => setGeneralBucket({ ...generalBucket, daily_budget_usd: e.target.value })} className="ws-field-control ws-field-control--full tabular-nums" /></label>
                              <label style={LABEL_STYLE}>Weekly $<input type="number" step="1" min="0" aria-label="General bucket weekly USD" value={generalBucket.weekly_budget_usd} onChange={(e) => setGeneralBucket({ ...generalBucket, weekly_budget_usd: e.target.value })} className="ws-field-control ws-field-control--full tabular-nums" /></label>
                              <label style={LABEL_STYLE}>Monthly $<input type="number" step="1" min="0" aria-label="General bucket monthly USD" value={generalBucket.monthly_budget_usd} onChange={(e) => setGeneralBucket({ ...generalBucket, monthly_budget_usd: e.target.value })} className="ws-field-control ws-field-control--full tabular-nums" /></label>
                            </div>
                          </div>

                          <div className="ws-field-card">
                            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                              <strong style={{ fontSize: '12px' }}>Autonomous Orchestrator Bucket</strong>
                              <label className="ws-switch" style={{ fontSize: '11px' }}>
                                <input type="checkbox" aria-label="Autonomous bucket enforce" checked={autonomousBucket.enforce} onChange={(e) => setAutonomousBucket({ ...autonomousBucket, enforce: e.target.checked })} />
                                <span className="ws-switch-track" aria-hidden="true" />
                                <span>Enforce</span>
                              </label>
                            </div>
                            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: '6px' }}>
                              <label style={LABEL_STYLE}>Daily $<input type="number" step="0.5" min="0" placeholder="∞" aria-label="Autonomous bucket daily USD" value={autonomousBucket.daily_budget_usd} onChange={(e) => setAutonomousBucket({ ...autonomousBucket, daily_budget_usd: e.target.value })} className="ws-field-control ws-field-control--full tabular-nums" /></label>
                              <label style={LABEL_STYLE}>Weekly $<input type="number" step="1" min="0" placeholder="∞" aria-label="Autonomous bucket weekly USD" value={autonomousBucket.weekly_budget_usd} onChange={(e) => setAutonomousBucket({ ...autonomousBucket, weekly_budget_usd: e.target.value })} className="ws-field-control ws-field-control--full tabular-nums" /></label>
                              <label style={LABEL_STYLE}>Monthly $<input type="number" step="1" min="0" placeholder="∞" aria-label="Autonomous bucket monthly USD" value={autonomousBucket.monthly_budget_usd} onChange={(e) => setAutonomousBucket({ ...autonomousBucket, monthly_budget_usd: e.target.value })} className="ws-field-control ws-field-control--full tabular-nums" /></label>
                            </div>
                            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: '6px', fontSize: '10.5px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                              <span>{autonomousBucket.enforce && enforce ? 'Cap Active' : 'Unlimited'}</span>
                              <button type="button" className="ws-btn-subtle" onClick={() => void handleClearPause('autonomous')}>
                                Clear Autonomous Pause
                              </button>
                            </div>
                          </div>

                          <div className="ws-field-card">
                            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                              <strong style={{ fontSize: '12px' }}>Per-Cycle Budget</strong>
                              <label className="ws-switch" style={{ fontSize: '11px' }}>
                                <input type="checkbox" checked={cycleEnforce} onChange={(e) => setCycleEnforce(e.target.checked)} />
                                <span className="ws-switch-track" aria-hidden="true" />
                                <span>Enforce</span>
                              </label>
                            </div>
                            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, 1fr)', gap: '6px' }}>
                              <label style={LABEL_STYLE}>Max Cycle USD<input type="number" step="0.1" min="0" aria-label="Max cycle cost USD" placeholder="Auto" value={maxCycleCostUsd} onChange={(e) => setMaxCycleCostUsd(e.target.value)} className="ws-field-control ws-field-control--full tabular-nums" /></label>
                              <label style={LABEL_STYLE}>Max Cycle Tokens<input type="number" step="1000" min="0" aria-label="Max cycle tokens" placeholder="Auto" value={maxCycleTokens} onChange={(e) => setMaxCycleTokens(e.target.value)} className="ws-field-control ws-field-control--full tabular-nums" /></label>
                            </div>
                          </div>
                        </div>

                        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: '8px' }}>
                          <label style={LABEL_STYLE}>Paid Anthropic Daily Cap (0=off)<input type="number" min="0" step="1000" value={dailyAnthropicLimit} onChange={(e) => setDailyAnthropicLimit(e.target.value)} className="ws-field-control ws-field-control--full tabular-nums" /></label>
                          <label style={LABEL_STYLE}>Paid Gemini Daily Cap (0=off)<input type="number" min="0" step="1000" value={dailyGeminiLimit} onChange={(e) => setDailyGeminiLimit(e.target.value)} className="ws-field-control ws-field-control--full tabular-nums" /></label>
                          <label style={LABEL_STYLE}>Legacy Daily Token Cap (0=off)<input type="number" min="0" step="1000" value={dailyTokenLimit} onChange={(e) => setDailyTokenLimit(e.target.value)} className="ws-field-control ws-field-control--full tabular-nums" /></label>
                        </div>
                      </div>
                    )}
                  </div>

                  {/* Provider Rate Limiters */}
                  {providerEntries.length > 0 && (
                    <div style={{ borderTop: '1px solid var(--color-rule-soft)', paddingTop: '12px', display: 'flex', flexDirection: 'column', gap: '10px' }}>
                      {collapseProviders && (
                        <div>
                          <button
                            type="button"
                            className="ws-btn-subtle"
                            aria-expanded={providersVisible}
                            onClick={() => setShowAllProviders((v) => !v)}
                          >
                            {providersVisible ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                            <span>Provider Concurrency &amp; Rate Limiters ({providerEntries.length})</span>
                          </button>
                        </div>
                      )}

                      {providersVisible && (
                        <div style={{ overflowX: 'auto', border: '1px solid var(--color-rule-soft)', borderRadius: '10px' }}>
                          <table className="ws-clean-table tabular-nums" style={{ fontSize: '11.5px' }}>
                            <thead>
                              <tr>
                                <th style={{ textAlign: 'left' }}>Provider</th>
                                <th style={{ textAlign: 'right' }}>Max Conc</th>
                                <th style={{ textAlign: 'right' }}>Hot Wait (s)</th>
                                <th style={{ textAlign: 'right' }}>Interactive (s)</th>
                                <th style={{ textAlign: 'right' }}>Normal (s)</th>
                                <th style={{ textAlign: 'right' }}>TPM Safety</th>
                                <th style={{ textAlign: 'right' }}>Window (s)</th>
                                <th style={{ textAlign: 'right' }}>RPD Alert %</th>
                              </tr>
                            </thead>
                            <tbody>
                              {providerEntries.map(([prov, draft]) => (
                                <tr key={prov}>
                                  <td style={{ fontFamily: 'var(--font-mono)', fontWeight: 700 }}>{prov.toUpperCase()}</td>
                                  <td><input aria-label={`${prov} max concurrent`} type="number" min={1} max={32} value={draft.max_concurrent_per_key} onChange={(e) => updateProvField(prov, { max_concurrent_per_key: Number(e.target.value) || 1 })} className="ws-field-control tabular-nums" style={{ width: '64px', textAlign: 'right', fontFamily: 'var(--font-mono)' }} /></td>
                                  <td><input aria-label={`${prov} hot wait`} type="number" min={0} max={300} step={1} placeholder="—" value={draft.hot_path_max_wait_seconds} onChange={(e) => updateProvField(prov, { hot_path_max_wait_seconds: e.target.value })} className="ws-field-control tabular-nums" style={{ width: '68px', textAlign: 'right', fontFamily: 'var(--font-mono)' }} /></td>
                                  <td><input aria-label={`${prov} interactive wait`} type="number" min={0} max={300} step={1} placeholder="—" value={draft.interactive_max_wait_seconds} onChange={(e) => updateProvField(prov, { interactive_max_wait_seconds: e.target.value })} className="ws-field-control tabular-nums" style={{ width: '68px', textAlign: 'right', fontFamily: 'var(--font-mono)' }} /></td>
                                  <td><input aria-label={`${prov} normal wait`} type="number" min={0} max={600} step={1} placeholder="—" value={draft.normal_max_wait_seconds} onChange={(e) => updateProvField(prov, { normal_max_wait_seconds: e.target.value })} className="ws-field-control tabular-nums" style={{ width: '68px', textAlign: 'right', fontFamily: 'var(--font-mono)' }} /></td>
                                  <td><input aria-label={`${prov} tpm safety`} type="number" min={0.1} max={1.0} step={0.05} placeholder="—" value={draft.tpm_safety_factor} onChange={(e) => updateProvField(prov, { tpm_safety_factor: e.target.value })} className="ws-field-control tabular-nums" style={{ width: '68px', textAlign: 'right', fontFamily: 'var(--font-mono)' }} /></td>
                                  <td><input aria-label={`${prov} window seconds`} type="number" min={10} max={300} step={5} placeholder="—" value={draft.window_seconds} onChange={(e) => updateProvField(prov, { window_seconds: e.target.value })} className="ws-field-control tabular-nums" style={{ width: '68px', textAlign: 'right', fontFamily: 'var(--font-mono)' }} /></td>
                                  <td><input aria-label={`${prov} rpd alert`} type="number" min={0} max={100} step={5} placeholder="—" value={draft.rpd_alert_threshold_pct} onChange={(e) => updateProvField(prov, { rpd_alert_threshold_pct: e.target.value })} className="ws-field-control tabular-nums" style={{ width: '68px', textAlign: 'right', fontFamily: 'var(--font-mono)' }} /></td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>
                      )}
                    </div>
                  )}

                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'flex-end', flexWrap: 'wrap', gap: '12px', paddingTop: '4px' }}>
                    <button type="submit" className="ws-btn-primary" disabled={saving}>
                      {saving ? 'SAVING...' : 'SAVE BUDGET & LIMITS'}
                    </button>
                  </div>

                  {feedback && (
                    <div
                      role="status"
                      style={{
                        padding: '8px 12px',
                        borderRadius: '8px',
                        fontSize: '12px',
                        fontFamily: 'var(--font-mono)',
                        background: feedback.type === 'ok' ? 'var(--color-gain-bg)' : 'var(--color-loss-bg)',
                        border: `1px solid ${feedback.type === 'ok' ? 'var(--color-gain-border)' : 'var(--color-loss-border)'}`,
                        color: feedback.type === 'ok' ? 'var(--color-gain)' : 'var(--color-loss)',
                      }}
                    >
                      {feedback.msg}
                    </div>
                  )}
                </form>
              </div>
            </div>
          ) : (
            <div className="ws-surface">
              <div className="ws-section-body" style={{ fontSize: '12px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                Budget &amp; Rate-Limiter editing requires an authenticated owner session. Switch to Usage &amp; Cost Ledger for read-only telemetry.
              </div>
            </div>
          )}

          {llmQuota && (
            <div className="ws-surface">
              <div className="ws-section-head">
                <span className="ws-section-title">LLM PROVIDER QUOTA POOL</span>
              </div>
              <div className="ws-section-body">
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(230px, 1fr))', gap: '10px' }}>
                  {Object.entries(llmQuota.slots || llmQuota.models || {}).map(([slotName, slot]) => {
                    const rem = slot.remaining ?? 0;
                    const maxRpd = slot.max_rpd ?? 0;
                    const pct = maxRpd > 0 ? Math.min(100, Math.round((rem / maxRpd) * 100)) : 0;
                    const toneColor = rem === 0 ? 'var(--color-loss)' : pct < 20 ? 'var(--color-warn)' : 'var(--color-gain)';
                    return (
                      <div key={slotName} className="ws-mini-card" style={{ display: 'flex', flexDirection: 'column', gap: '6px', padding: '10px 12px' }}>
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontFamily: 'var(--font-mono)', fontSize: '11.5px' }}>
                          <strong style={{ color: 'var(--color-ink)' }}>{slotName}</strong>
                          <span style={{ color: toneColor, fontWeight: 700 }}>{rem}/{maxRpd} RPD</span>
                        </div>
                        <div style={{ height: '5px', borderRadius: '999px', background: 'var(--color-rule-soft)', overflow: 'hidden' }}>
                          <div style={{ width: `${pct}%`, height: '100%', background: toneColor, borderRadius: '999px' }} />
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            </div>
          )}
        </>
      ) : (
        <TokenAuditPanel />
      )}
    </div>
  );
};
