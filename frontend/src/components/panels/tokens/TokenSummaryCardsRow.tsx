import React from 'react';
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
    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: '12px' }}>
      <div className="ws-surface" style={{ padding: '14px 16px' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
          <div>
            <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontWeight: 600 }}>Est. Total Cost ({hours}h)</div>
            <div className="tabular-nums" style={{ fontSize: '21px', fontWeight: 700, color: 'var(--color-warn)', marginTop: '4px', fontFamily: 'var(--font-mono)' }}>
              ${(summary?.total_cost_usd || 0).toFixed(4)}
            </div>
          </div>
          <DollarSign size={16} color="var(--color-warn)" />
        </div>
        <div style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)', marginTop: '6px' }}>
          {fmt.num(summary?.total_calls || 0, 0)} total LLM calls
        </div>
      </div>

      <div className="ws-surface" style={{ padding: '14px 16px' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
          <div>
            <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontWeight: 600 }}>Prompt Cache Hit Rate</div>
            <div className="tabular-nums" style={{ fontSize: '21px', fontWeight: 700, color: (summary?.cache_hit_rate_pct || 0) >= 70 ? 'var(--color-gain)' : 'var(--color-warn)', marginTop: '4px', fontFamily: 'var(--font-mono)' }}>
              {(summary?.cache_hit_rate_pct || 0).toFixed(1)}%
            </div>
          </div>
          <Zap size={16} color="var(--color-gain)" />
        </div>
        <div style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)', marginTop: '6px' }}>
          {fmt.num(summary?.cached_tokens || 0, 0)} cached tokens
        </div>
      </div>

      <div className="ws-surface" style={{ padding: '14px 16px' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
          <div>
            <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontWeight: 600 }}>Total Tokens ({hours}h)</div>
            <div className="tabular-nums" style={{ fontSize: '21px', fontWeight: 700, color: 'var(--color-ink)', marginTop: '4px', fontFamily: 'var(--font-mono)' }}>
              {fmt.num(summary?.total_tokens || 0, 0)}
            </div>
          </div>
          <Layers size={16} color="var(--color-ink-muted)" />
        </div>
        <div style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)', marginTop: '6px' }}>
          Thinking: {fmt.num(summary?.thinking_tokens || 0, 0)} ({(summary?.thinking_pct_of_output || 0).toFixed(1)}% output)
        </div>
      </div>

      <div className="ws-surface" style={{ padding: '14px 16px' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
          <div>
            <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontWeight: 600 }}>Avg Latency &amp; Health</div>
            <div className="tabular-nums" style={{ fontSize: '21px', fontWeight: 700, color: 'var(--color-ink)', marginTop: '4px', fontFamily: 'var(--font-mono)' }}>
              {(summary?.avg_latency_ms || 0).toFixed(0)} ms
            </div>
          </div>
          <Clock size={16} color="var(--color-warn)" />
        </div>
        <div style={{ display: 'flex', gap: '8px', fontSize: '11.5px', marginTop: '6px', alignItems: 'center', fontFamily: 'var(--font-mono)' }}>
          <span style={{ color: 'var(--color-gain)' }}>✓ {summary?.success_count || 0}</span>
          <span style={{ color: 'var(--color-warn)' }}>⤾ {summary?.fallback_count || 0} fb</span>
          {(summary?.error_count || 0) > 0 && <span style={{ color: 'var(--color-loss)' }}>✗ {summary?.error_count} err</span>}
        </div>
      </div>

      <div className="ws-surface" style={{ padding: '14px 16px' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
          <div>
            <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontWeight: 600 }}>Context Window Headroom</div>
            <div className="tabular-nums" style={{ fontSize: '21px', fontWeight: 700, color: contextTracker?.utilization_pct !== undefined && 100 - Number(contextTracker.utilization_pct) < 20 ? 'var(--color-loss)' : 'var(--color-gain)', marginTop: '4px', fontFamily: 'var(--font-mono)' }}>
              {contextTracker?.utilization_pct != null ? `${Math.max(0, 100 - Number(contextTracker.utilization_pct)).toFixed(1)}%` : '—'}
            </div>
          </div>
          <Layers size={16} color="var(--color-gain)" />
        </div>
        <div style={{ marginTop: '8px' }}>
          <div style={{ height: '6px', width: '100%', background: 'var(--color-well)', border: '1px solid var(--color-rule-soft)', borderRadius: '999px', overflow: 'hidden' }}>
            <div
              style={{
                width: contextTracker?.utilization_pct != null ? `${Math.min(100, Math.max(0, 100 - Number(contextTracker.utilization_pct)))}%` : '0%',
                height: '100%',
                background: contextTracker?.utilization_pct != null && 100 - Number(contextTracker.utilization_pct) < 20 ? 'var(--color-loss)' : 'var(--color-gain)',
              }}
            />
          </div>
          <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', marginTop: '4px', fontFamily: 'var(--font-mono)' }}>
            {contextTracker ? `${fmt.num(Number(contextTracker.used_tokens ?? 0), 0)} / ${fmt.num(Number(contextTracker.max_context_window ?? 0), 0)} tok (${String(contextTracker.model || 'active')})` : 'UNVERIFIED — telemetry offline'}
          </div>
        </div>
      </div>

      <div className="ws-surface" style={{ padding: '14px 16px' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
          <div>
            <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontWeight: 600 }}>Avg Turn Cost ({hours}h)</div>
            <div className="tabular-nums" style={{ fontSize: '21px', fontWeight: 700, color: 'var(--color-ink)', marginTop: '4px', fontFamily: 'var(--font-mono)' }}>
              ${(turnCost?.avg_cost_per_turn_usd || 0).toFixed(4)}
            </div>
          </div>
          <DollarSign size={16} color="var(--color-warn)" />
        </div>
        <div style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)', marginTop: '6px' }}>
          {fmt.num(turnCost?.total_turns || 0, 0)} turns across {fmt.num(turnCost?.cycle_count || 0, 0)} cycles
        </div>
      </div>
    </div>

    <div className="ws-surface">
      <div className="ws-section-head">
        <div>
          <span className="ws-section-title">Subsystem Quota Budgets &amp; Dynamic Degradation</span>
          <div className="ws-section-sub">Enforced token allocation thresholds across agent execution stages.</div>
        </div>
        <div className="ws-toolbar-group">
          <span style={{ fontSize: '11px', fontWeight: 600, color: 'var(--color-ink-muted)' }}>DEGRADATION TIER:</span>
          <span className={`ws-pill ${budgetTier === 'NORMAL' ? 'ws-pill--gain' : budgetTier === 'DEGRADED' ? 'ws-pill--loss' : 'ws-pill--warn'}`}>
            {budgetTier}
          </span>
        </div>
      </div>

      <div className="ws-section-body">
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: '10px' }}>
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
              <div key={quota.key} className="ws-mini-card">
                <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '12px', fontWeight: 700, gap: '6px' }}>
                  <span>{quota.name}</span>
                  <span className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', color: isOver ? 'var(--color-loss)' : 'var(--color-gain)' }}>
                    {actualPct}% / {quota.targetPct}%
                  </span>
                </div>
                <div style={{ height: '5px', width: '100%', background: 'var(--color-canvas)', borderRadius: '999px', overflow: 'hidden', marginTop: '8px' }}>
                  <div style={{ height: '100%', width: `${Math.min(100, (actualPct / quota.targetPct) * 100)}%`, background: isOver ? 'var(--color-loss)' : 'var(--color-warn)' }} />
                </div>
                <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', marginTop: '5px' }}>
                  {isOver ? `⚠ Exceeds budget by +${(actualPct - quota.targetPct).toFixed(1)}%` : `✓ Within ${quota.targetPct}% quota limit`}
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  </>
);
