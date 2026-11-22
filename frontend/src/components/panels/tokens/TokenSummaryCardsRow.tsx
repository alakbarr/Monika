import React from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import { fmt } from '../../../lib/formatters';
import type { TokenPerTurnCostResponse, TokenSummaryResponse } from '../../../types/openapi';
import { Layers, DollarSign, Zap, Clock } from 'lucide-react';

interface TokenSummaryCardsRowProps {
  hours: number;
  summary: TokenSummaryResponse | null;
  contextTracker: Record<string, unknown> | null;
  turnCost: TokenPerTurnCostResponse | null;
  subsystems: Array<{ subsystem: string; pct_tokens: number }>;
  budgetTier: 'NORMAL' | 'COMPRESSED' | 'DEGRADED' | 'UNVERIFIED';
}

export const TokenSummaryCardsRow: React.FC<TokenSummaryCardsRowProps> = ({
  hours,
  summary,
  contextTracker,
  turnCost,
  subsystems,
  budgetTier,
}) => (
  <>
    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: '16px' }}>
      <Card>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
          <div>
            <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', textTransform: 'uppercase', letterSpacing: '0.05em', fontFamily: 'var(--font-precision)' }}>Est. Total Cost ({hours}h)</div>
            <div style={{ fontSize: '24px', fontWeight: 700, color: 'var(--color-brass)', marginTop: '4px', fontFamily: 'var(--font-precision)', fontVariantNumeric: 'tabular-nums' }}>
              ${(summary?.total_cost_usd || 0).toFixed(4)}
            </div>
          </div>
          <div style={{ padding: '6px', borderRadius: '2px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', color: 'var(--color-brass)' }}>
            <DollarSign size={18} />
          </div>
        </div>
        <div style={{ fontSize: '12px', color: 'var(--color-ink-muted)', marginTop: '8px', fontFamily: 'var(--font-precision)' }}>
          {fmt.num(summary?.total_calls || 0, 0)} total LLM calls
        </div>
      </Card>

      <Card>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
          <div>
            <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', textTransform: 'uppercase', letterSpacing: '0.05em', fontFamily: 'var(--font-precision)' }}>Prompt Cache Hit Rate</div>
            <div style={{ fontSize: '24px', fontWeight: 700, color: (summary?.cache_hit_rate_pct || 0) >= 70 ? 'var(--color-profit)' : 'var(--color-brass)', marginTop: '4px', fontFamily: 'var(--font-precision)', fontVariantNumeric: 'tabular-nums' }}>
              {(summary?.cache_hit_rate_pct || 0).toFixed(1)}%
            </div>
          </div>
          <div style={{ padding: '6px', borderRadius: '2px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', color: 'var(--color-profit)' }}>
            <Zap size={18} />
          </div>
        </div>
        <div style={{ fontSize: '12px', color: 'var(--color-ink-muted)', marginTop: '8px', fontFamily: 'var(--font-precision)' }}>
          {fmt.num(summary?.cached_tokens || 0, 0)} cached tokens
        </div>
      </Card>

      <Card>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
          <div>
            <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', textTransform: 'uppercase', letterSpacing: '0.05em', fontFamily: 'var(--font-precision)' }}>Total Tokens ({hours}h)</div>
            <div style={{ fontSize: '24px', fontWeight: 700, color: 'var(--color-ink)', marginTop: '4px', fontFamily: 'var(--font-precision)', fontVariantNumeric: 'tabular-nums' }}>
              {fmt.num(summary?.total_tokens || 0, 0)}
            </div>
          </div>
          <div style={{ padding: '6px', borderRadius: '2px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', color: 'var(--color-ink-muted)' }}>
            <Layers size={18} />
          </div>
        </div>
        <div style={{ fontSize: '12px', color: 'var(--color-ink-muted)', marginTop: '8px', fontFamily: 'var(--font-precision)' }}>
          Thinking: {fmt.num(summary?.thinking_tokens || 0, 0)} ({(summary?.thinking_pct_of_output || 0).toFixed(1)}% output)
        </div>
      </Card>

      <Card>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
          <div>
            <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', textTransform: 'uppercase', letterSpacing: '0.05em', fontFamily: 'var(--font-precision)' }}>Avg Latency &amp; Health</div>
            <div style={{ fontSize: '24px', fontWeight: 700, color: 'var(--color-ink)', marginTop: '4px', fontFamily: 'var(--font-precision)', fontVariantNumeric: 'tabular-nums' }}>
              {(summary?.avg_latency_ms || 0).toFixed(0)} ms
            </div>
          </div>
          <div style={{ padding: '6px', borderRadius: '2px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', color: 'var(--color-brass)' }}>
            <Clock size={18} />
          </div>
        </div>
        <div style={{ display: 'flex', gap: '8px', fontSize: '12px', marginTop: '8px', alignItems: 'center', fontFamily: 'var(--font-precision)' }}>
          <span style={{ color: 'var(--color-profit)' }}>✓ {summary?.success_count || 0}</span>
          <span style={{ color: 'var(--color-brass)' }}>⤾ {summary?.fallback_count || 0} fb</span>
          {(summary?.error_count || 0) > 0 && <span style={{ color: 'var(--color-loss)' }}>✗ {summary?.error_count} err</span>}
        </div>
      </Card>

      <Card>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
          <div>
            <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', textTransform: 'uppercase', letterSpacing: '0.05em', fontFamily: 'var(--font-precision)' }}>Context Window Headroom</div>
            <div style={{ fontSize: '24px', fontWeight: 700, color: contextTracker?.utilization_pct !== undefined && 100 - Number(contextTracker.utilization_pct) < 20 ? 'var(--color-loss)' : 'var(--color-profit)', marginTop: '4px', fontFamily: 'var(--font-precision)', fontVariantNumeric: 'tabular-nums' }}>
              {contextTracker?.utilization_pct != null ? `${Math.max(0, 100 - Number(contextTracker.utilization_pct)).toFixed(1)}%` : '—'}
            </div>
          </div>
          <div style={{ padding: '6px', borderRadius: '2px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', color: 'var(--color-profit)' }}>
            <Layers size={18} />
          </div>
        </div>
        <div style={{ marginTop: '8px' }}>
          <div style={{ height: '6px', width: '100%', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', borderRadius: '2px', overflow: 'hidden' }}>
            <div
              style={{
                width: contextTracker?.utilization_pct != null ? `${Math.min(100, Math.max(0, 100 - Number(contextTracker.utilization_pct)))}%` : '0%',
                height: '100%',
                background: contextTracker?.utilization_pct != null && 100 - Number(contextTracker.utilization_pct) < 20 ? 'var(--color-loss)' : 'var(--color-profit)',
              }}
            />
          </div>
          <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', marginTop: '4px', fontFamily: 'var(--font-precision)' }}>
            {contextTracker ? `${fmt.num(Number(contextTracker.used_tokens ?? 0), 0)} / ${fmt.num(Number(contextTracker.max_context_window ?? 0), 0)} tok (${String(contextTracker.model || 'active')})` : 'UNVERIFIED — telemetry offline'}
          </div>
        </div>
      </Card>

      <Card>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
          <div>
            <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', textTransform: 'uppercase', letterSpacing: '0.05em', fontFamily: 'var(--font-precision)' }}>Avg Turn Cost ({hours}h)</div>
            <div style={{ fontSize: '24px', fontWeight: 700, color: 'var(--color-ink)', marginTop: '4px', fontFamily: 'var(--font-precision)', fontVariantNumeric: 'tabular-nums' }}>
              ${(turnCost?.avg_cost_per_turn_usd || 0).toFixed(4)}
            </div>
          </div>
          <div style={{ padding: '6px', borderRadius: '2px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', color: 'var(--color-brass)' }}>
            <DollarSign size={18} />
          </div>
        </div>
        <div style={{ fontSize: '12px', color: 'var(--color-ink-muted)', marginTop: '8px', fontFamily: 'var(--font-precision)' }}>
          {fmt.num(turnCost?.total_turns || 0, 0)} turns across {fmt.num(turnCost?.cycle_count || 0, 0)} cycles
        </div>
      </Card>
    </div>

    <div className="ledger-card" style={{ padding: '16px 20px', background: 'var(--color-surface-card)', borderRadius: '2px', border: '1px solid var(--color-border)' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '14px', flexWrap: 'wrap', gap: '8px' }}>
        <div>
          <div style={{ fontSize: '13px', fontWeight: 'bold', textTransform: 'uppercase', fontFamily: 'var(--font-precision)' }}>Subsystem Quota Budgets &amp; Dynamic Degradation</div>
          <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', marginTop: '2px' }}>Enforced token allocation thresholds across agent execution stages.</div>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
          <span style={{ fontSize: '11px', fontWeight: 'bold', color: 'var(--color-ink-muted)' }}>DEGRADATION TIER:</span>
          <Badge variant={budgetTier === 'NORMAL' ? 'profit' : budgetTier === 'DEGRADED' ? 'loss' : 'warn'}>{budgetTier}</Badge>
        </div>
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: '14px' }}>
        {[
          { name: 'Stage 1 Macro', targetPct: 20, key: 'stage1' },
          { name: 'Stage 2 Asset Analysis', targetPct: 45, key: 'stage2' },
          { name: 'Debate Arbitration', targetPct: 15, key: 'debate' },
          { name: 'Schedulers & Guardians', targetPct: 10, key: 'scheduler' },
          { name: 'Reserve / Buffer', targetPct: 10, key: 'reserve' },
        ].map((quota) => {
          const subMatch = subsystems.find((s) => s.subsystem.toLowerCase().includes(quota.key));
          const actualPct = subMatch ? subMatch.pct_tokens : 0;
          const isOver = actualPct > quota.targetPct;
          return (
            <div key={quota.key} style={{ padding: '10px 12px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', borderRadius: '2px' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '12px', fontWeight: 'bold' }}>
                <span>{quota.name}</span>
                <span style={{ color: isOver ? 'var(--color-loss)' : 'var(--color-profit)' }}>{actualPct}% / {quota.targetPct}%</span>
              </div>
              <div style={{ height: '5px', width: '100%', background: 'var(--color-paper-dark)', borderRadius: '2px', overflow: 'hidden', marginTop: '8px' }}>
                <div style={{ height: '100%', width: `${Math.min(100, (actualPct / quota.targetPct) * 100)}%`, background: isOver ? 'var(--color-loss)' : 'var(--color-brass)' }} />
              </div>
              <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', marginTop: '4px' }}>
                {isOver ? `⚠ Exceeds budget by +${(actualPct - quota.targetPct).toFixed(1)}%` : `✓ Within ${quota.targetPct}% quota limit`}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  </>
);
