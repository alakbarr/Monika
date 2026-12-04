import React, { useCallback, useEffect, useState } from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import { TypewriterButton } from '../../ui/TypewriterButton';
import { api } from '../../../lib/api';
import { useDashboardStore } from '../../../store/dashboardStore';
import { TokenAuditPanel } from '../TokenAuditPanel';
import type { BudgetAndLimitsResponse } from '../../../types/openapi';
import { DollarSign, ShieldAlert } from 'lucide-react';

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

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
      {isAdmin ? (
        <Card
          header={
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', width: '100%' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '8px', fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 700 }}>
                <DollarSign size={15} color="var(--color-brass)" />
                <span>LLM BUDGET CIRCUIT BREAKER &amp; RATE LIMITERS</span>
              </div>
              <TypewriterButton size="sm" onClick={handleClearPause}>
                <ShieldAlert size={12} /> CLEAR BUDGET PAUSE
              </TypewriterButton>
            </div>
          }
        >
          <form onSubmit={handleSave} style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: '10px' }}>
              <label style={{ display: 'flex', flexDirection: 'column', gap: '4px', fontSize: '11px', fontFamily: 'var(--font-mono)' }}>
                DAILY BUDGET (USD)
                <input type="number" step="0.5" min="0" value={dailyUsd} onChange={(e) => setDailyUsd(e.target.value)} style={{ padding: '6px 8px' }} />
              </label>
              <label style={{ display: 'flex', flexDirection: 'column', gap: '4px', fontSize: '11px', fontFamily: 'var(--font-mono)' }}>
                WEEKLY BUDGET (USD)
                <input type="number" step="1" min="0" value={weeklyUsd} onChange={(e) => setWeeklyUsd(e.target.value)} style={{ padding: '6px 8px' }} />
              </label>
              <label style={{ display: 'flex', flexDirection: 'column', gap: '4px', fontSize: '11px', fontFamily: 'var(--font-mono)' }}>
                MONTHLY BUDGET (USD)
                <input type="number" step="1" min="0" value={monthlyUsd} onChange={(e) => setMonthlyUsd(e.target.value)} style={{ padding: '6px 8px' }} />
              </label>
              <label style={{ display: 'flex', flexDirection: 'column', gap: '4px', fontSize: '11px', fontFamily: 'var(--font-mono)' }}>
                DAILY TOKEN BUDGET
                <input type="number" step="1000" min="0" value={dailyTokBudget} onChange={(e) => setDailyTokBudget(e.target.value)} style={{ padding: '6px 8px' }} />
              </label>
            </div>

            <div style={{ display: 'flex', alignItems: 'center', gap: '14px', flexWrap: 'wrap' }}>
              <label style={{ display: 'inline-flex', alignItems: 'center', gap: '6px', fontSize: '12px', fontFamily: 'var(--font-mono)', cursor: 'pointer' }}>
                <input type="checkbox" checked={enforce} onChange={(e) => setEnforce(e.target.checked)} />
                ENFORCE BUDGET BREAKER
              </label>
              {Object.entries(provConcurrency).map(([prov, conc]) => (
                <label key={prov} style={{ display: 'inline-flex', alignItems: 'center', gap: '6px', fontSize: '12px', fontFamily: 'var(--font-mono)' }}>
                  {prov.toUpperCase()} MAX CONC:
                  <input
                    aria-label={`${prov} max concurrent`}
                    type="number"
                    min={1}
                    max={32}
                    value={conc}
                    onChange={(e) => setProvConcurrency({ ...provConcurrency, [prov]: Number(e.target.value) || 1 })}
                    style={{ width: '58px', padding: '4px 6px' }}
                  />
                </label>
              ))}
              <TypewriterButton type="submit" size="sm" variant="primary" disabled={saving}>
                {saving ? 'SAVING...' : 'SAVE BUDGET & LIMITS'}
              </TypewriterButton>
            </div>

            {feedback && (
              <div role="status" style={{ fontSize: '12px', fontFamily: 'var(--font-mono)', color: feedback.type === 'ok' ? 'var(--color-profit)' : 'var(--color-loss)' }}>
                {feedback.msg}
              </div>
            )}
            {budget?.live_status && Object.keys(budget.live_status).length > 0 && (
              <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
                Live status active across tracked cost buckets.
              </div>
            )}
          </form>
        </Card>
      ) : (
        <Card>
          <div style={{ fontSize: '12px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
            Budget &amp; Rate-Limiter editing requires Admin privileges. Showing live quota &amp; token telemetry below.
          </div>
        </Card>
      )}

      {llmQuota && (
        <Card
          header={
            <div style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 700 }}>
              LLM PROVIDER QUOTA POOL
            </div>
          }
        >
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px' }}>
            {Object.entries(llmQuota.slots || llmQuota.models || {}).map(([slotName, slot]) => (
              <Badge key={slotName} variant="neutral">
                {slotName}: {slot.remaining ?? 0}/{slot.max_rpd ?? 0} RPD
              </Badge>
            ))}
          </div>
        </Card>
      )}

      <TokenAuditPanel />
    </div>
  );
};
