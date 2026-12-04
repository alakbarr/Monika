import React, { useCallback, useEffect, useState } from 'react';
import { api } from '../../../lib/api';
import { useDashboardStore } from '../../../store/dashboardStore';
import { TokenAuditPanel } from '../TokenAuditPanel';
import type { BudgetAndLimitsResponse } from '../../../types/openapi';
import { ChevronDown, ChevronRight, DollarSign, ShieldAlert } from 'lucide-react';

const BUDGET_LABEL_STYLE: React.CSSProperties = {
  display: 'flex',
  flexDirection: 'column',
  gap: '4px',
  fontSize: '11px',
  fontWeight: 600,
  color: 'var(--color-ink-muted)',
  fontFamily: 'var(--font-mono)',
};

export const BudgetSettingsTab: React.FC = () => {
  const userRole = useDashboardStore((s) => s.userRole);
  const llmQuota = useDashboardStore((s) => s.llmQuota);
  const isAdmin = userRole === 'admin';

  const [budget, setBudget] = useState<BudgetAndLimitsResponse | null>(null);
  const [dailyUsd, setDailyUsd] = useState('3');
  const [weeklyUsd, setWeeklyUsd] = useState('18');
  const [monthlyUsd, setMonthlyUsd] = useState('60');
  const [dailyTokBudget, setDailyTokBudget] = useState('0');
  const [enforce, setEnforce] = useState(true);
  const [provConcurrency, setProvConcurrency] = useState<Record<string, number>>({});
  const [showAllProviders, setShowAllProviders] = useState(false);
  const [saving, setSaving] = useState(false);
  const [feedback, setFeedback] = useState<{ type: 'ok' | 'err'; msg: string } | null>(null);

  const loadBudget = useCallback(async () => {
    if (!isAdmin) return;
    try {
      const res = await api.budgetAndLimits();
      setBudget(res);
      setEnforce(Boolean(res.enforce ?? true));
      setDailyUsd(String(res.daily_budget_usd ?? 3));
      setWeeklyUsd(String(res.weekly_budget_usd ?? 18));
      setMonthlyUsd(String(res.monthly_budget_usd ?? 60));
      setDailyTokBudget(String(res.daily_token_budget ?? 0));
      const concMap: Record<string, number> = {};
      for (const [pName, cfg] of Object.entries(res.provider_rate_limits || {})) {
        concMap[pName] = Number(cfg.max_concurrent_per_key ?? 2);
      }
      setProvConcurrency(concMap);
    } catch (err) {
      setFeedback({ type: 'err', msg: err instanceof Error ? err.message : 'Unable to load budget controls.' });
    }
  }, [isAdmin]);

  useEffect(() => {
    loadBudget();
  }, [loadBudget]);

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setFeedback(null);
    try {
      const providerRateLimits: Record<string, Record<string, unknown>> = {};
      for (const [prov, conc] of Object.entries(provConcurrency)) {
        providerRateLimits[prov] = { max_concurrent_per_key: Math.max(1, Math.trunc(conc)) };
      }
      const res = await api.updateBudgetAndLimits({
        enforce,
        daily_budget_usd: Number(dailyUsd) || 0,
        weekly_budget_usd: Number(weeklyUsd) || 0,
        monthly_budget_usd: Number(monthlyUsd) || 0,
        daily_token_budget: Math.max(0, Math.trunc(Number(dailyTokBudget) || 0)),
        provider_rate_limits: providerRateLimits,
      });
      setBudget(res);
      setFeedback({ type: 'ok', msg: 'Budget ceilings & provider rate limiters updated.' });
    } catch (err) {
      setFeedback({ type: 'err', msg: err instanceof Error ? err.message : 'Failed updating budget.' });
    } finally {
      setSaving(false);
    }
  };

  const handleClearPause = async () => {
    setFeedback(null);
    try {
      const res = await api.clearBudgetPause();
      setFeedback({ type: 'ok', msg: res.message || 'Budget pause cleared.' });
      await loadBudget();
    } catch (err) {
      setFeedback({ type: 'err', msg: err instanceof Error ? err.message : 'Failed clearing budget pause.' });
    }
  };

  const providerEntries = Object.entries(provConcurrency);
  const collapseProviders = providerEntries.length > 6;
  const providersVisible = !collapseProviders || showAllProviders;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      {isAdmin ? (
        <div className="ws-surface">
          <div className="ws-section-head">
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <DollarSign size={14} color="var(--color-warn)" />
              <span className="ws-section-title">LLM BUDGET CIRCUIT BREAKER &amp; RATE LIMITERS</span>
            </div>
            <button type="button" className="ws-btn-subtle" onClick={handleClearPause}>
              <ShieldAlert size={12} /> CLEAR BUDGET PAUSE
            </button>
          </div>

          <div className="ws-section-body">
            <form onSubmit={handleSave} style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: '10px' }}>
                <label style={BUDGET_LABEL_STYLE}>
                  DAILY BUDGET (USD)
                  <input type="number" step="0.5" min="0" value={dailyUsd} onChange={(e) => setDailyUsd(e.target.value)} className="ws-field-control ws-field-control--full tabular-nums" style={{ fontFamily: 'var(--font-mono)' }} />
                </label>
                <label style={BUDGET_LABEL_STYLE}>
                  WEEKLY BUDGET (USD)
                  <input type="number" step="1" min="0" value={weeklyUsd} onChange={(e) => setWeeklyUsd(e.target.value)} className="ws-field-control ws-field-control--full tabular-nums" style={{ fontFamily: 'var(--font-mono)' }} />
                </label>
                <label style={BUDGET_LABEL_STYLE}>
                  MONTHLY BUDGET (USD)
                  <input type="number" step="1" min="0" value={monthlyUsd} onChange={(e) => setMonthlyUsd(e.target.value)} className="ws-field-control ws-field-control--full tabular-nums" style={{ fontFamily: 'var(--font-mono)' }} />
                </label>
                <label style={BUDGET_LABEL_STYLE}>
                  DAILY TOKEN BUDGET
                  <input type="number" step="1000" min="0" value={dailyTokBudget} onChange={(e) => setDailyTokBudget(e.target.value)} className="ws-field-control ws-field-control--full tabular-nums" style={{ fontFamily: 'var(--font-mono)' }} />
                </label>
              </div>

              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '12px', paddingTop: '4px' }}>
                <label className="ws-switch" style={{ fontSize: '12px', fontFamily: 'var(--font-mono)', fontWeight: 600 }}>
                  <input type="checkbox" checked={enforce} onChange={(e) => setEnforce(e.target.checked)} />
                  <span className="ws-switch-track" aria-hidden="true" />
                  <span>ENFORCE BUDGET BREAKER</span>
                </label>

                <button type="submit" className="ws-btn-primary" disabled={saving}>
                  {saving ? 'SAVING...' : 'SAVE BUDGET & LIMITS'}
                </button>
              </div>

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
                        <span>Provider Concurrency Limits ({providerEntries.length})</span>
                      </button>
                    </div>
                  )}

                  {providersVisible && (
                    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(185px, 1fr))', gap: '8px' }}>
                      {providerEntries.map(([prov, conc]) => (
                        <label
                          key={prov}
                          className="ws-mini-card"
                          style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '8px', padding: '7px 10px', fontSize: '11px', fontFamily: 'var(--font-mono)' }}
                        >
                          <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', color: 'var(--color-ink)' }} title={`${prov.toUpperCase()} MAX CONC`}>
                            {prov.toUpperCase()}
                          </span>
                          <input
                            aria-label={`${prov} max concurrent`}
                            type="number"
                            min={1}
                            max={32}
                            value={conc}
                            onChange={(e) => setProvConcurrency({ ...provConcurrency, [prov]: Number(e.target.value) || 1 })}
                            className="ws-field-control tabular-nums"
                            style={{ width: '58px', background: 'var(--color-canvas)', fontFamily: 'var(--font-mono)', textAlign: 'right' }}
                          />
                        </label>
                      ))}
                    </div>
                  )}
                </div>
              )}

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

              {budget?.live_status && Object.keys(budget.live_status).length > 0 && (
                <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
                  Live status active across tracked cost buckets.
                </div>
              )}
            </form>
          </div>
        </div>
      ) : (
        <div className="ws-surface">
          <div className="ws-section-body" style={{ fontSize: '12px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
            Budget &amp; Rate-Limiter editing requires Admin privileges. Showing live quota &amp; token telemetry below.
          </div>
        </div>
      )}

      {llmQuota && (
        <div className="ws-surface">
          <div className="ws-section-head">
            <span className="ws-section-title">LLM PROVIDER QUOTA POOL</span>
          </div>
          <div className="ws-section-body">
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px' }}>
              {Object.entries(llmQuota.slots || llmQuota.models || {}).map(([slotName, slot]) => {
                const rem = slot.remaining ?? 0;
                const maxRpd = slot.max_rpd ?? 0;
                const tone = rem === 0 ? 'ws-pill--loss' : maxRpd > 0 && rem / maxRpd < 0.2 ? 'ws-pill--warn' : '';
                return (
                  <span key={slotName} className={`ws-pill ${tone}`} style={{ fontFamily: 'var(--font-mono)' }}>
                    {slotName}: {rem}/{maxRpd} RPD
                  </span>
                );
              })}
            </div>
          </div>
        </div>
      )}

      <TokenAuditPanel />
    </div>
  );
};
