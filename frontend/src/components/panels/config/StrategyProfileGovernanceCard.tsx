import React from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import type { StrategyProfilesResponse, StrategyProfileSpec } from '../../../types/openapi';

interface StrategyProfileGovernanceCardProps {
  isAdmin: boolean;
  profilesInfo: StrategyProfilesResponse | null;
  getFieldValue: (path: string[], fallback?: unknown) => unknown;
  updateField: (path: string[], val: unknown) => void;
  setConfig: React.Dispatch<React.SetStateAction<Record<string, unknown>>>;
}

const CORE_STRATEGIES = [
  { id: 'connors_rsi2_equity', title: 'Connors RSI(2) D1 Equities (303 US CFDs)' },
  { id: 'index_ibs_pullback', title: 'Index IBS Pullback D1 (US500/US100/US30)' },
  { id: 'asia_brk_metals', title: 'Asia Breakout M15 Metals (XAU/XAG)' },
  { id: 'metals_donchian_trend', title: 'Donchian(20) H4 Trend Metals (XAU/XAG)' },
  { id: 'london_gold_breakout', title: 'London Gold Breakout H1 (XAUUSD)' },
];

export const StrategyProfileGovernanceCard: React.FC<StrategyProfileGovernanceCardProps> = ({
  isAdmin,
  profilesInfo,
  getFieldValue,
  updateField,
  setConfig,
}) => {
  const currentProfile = String(getFieldValue(['trading', 'strategy_profile'], profilesInfo?.active_profile || 'ai_only'));
  const currentMode = String(getFieldValue(['trading', 'decision_mode'], profilesInfo?.decision_mode || 'ai_only'));
  const paperEnabled = Boolean(
    getFieldValue(['trading', 'paper_trading', 'enabled'], getFieldValue(['paper_trading', 'enabled'], true)),
  );

  const stageProfile = (prof: StrategyProfileSpec) => {
    setConfig((prev) => {
      const next = JSON.parse(JSON.stringify(prev)) as Record<string, unknown>;
      const trading =
        next.trading && typeof next.trading === 'object' ? (next.trading as Record<string, unknown>) : {};
      trading.strategy_profile = prof.profile_id;
      trading.decision_mode = prof.decision_mode;
      trading.ai_engine = prof.ai_engine || 'classic_confluence';
      trading.allow_hedging = false;
      if (typeof prof.auto_execute_min_confluence === 'number') {
        trading.auto_execute_min_confluence = prof.auto_execute_min_confluence;
      }
      trading.asset_universe = [...(prof.asset_universe || [])];
      trading.symbols = [...(prof.asset_universe || [])];
      const existingRisk = trading.risk && typeof trading.risk === 'object' ? (trading.risk as Record<string, unknown>) : {};
      trading.risk = { ...existingRisk, ...(prof.risk || {}) };
      const prevEdge =
        trading.edge_strategy && typeof trading.edge_strategy === 'object'
          ? (trading.edge_strategy as Record<string, unknown>)
          : {};
      const prevStrategies =
        prevEdge.strategies && typeof prevEdge.strategies === 'object'
          ? (prevEdge.strategies as Record<string, unknown>)
          : {};
      const disabledExisting = Object.fromEntries(Object.keys(prevStrategies).map((sid) => [sid, { enabled: false }]));
      trading.edge_strategy = {
        ...prevEdge,
        strategies: { ...disabledExisting, ...(prof.strategies || {}) },
      };
      const prevTrading =
        prev?.trading && typeof prev.trading === 'object' ? (prev.trading as Record<string, unknown>) : null;
      if (prevTrading?.paper_trading !== undefined) {
        trading.paper_trading = JSON.parse(JSON.stringify(prevTrading.paper_trading));
      }
      next.trading = trading;
      return next;
    });
  };

  return (
    <Card className="ledger-card" padding="16px">
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: '10px',
          marginBottom: '12px',
        }}
      >
        <div>
          <div
            style={{
              fontSize: '11px',
              fontFamily: 'var(--font-mono)',
              color: 'var(--color-brass)',
              fontWeight: 700,
              textTransform: 'uppercase',
              letterSpacing: '0.06em',
            }}
          >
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
            const isRec =
              prof.profile_id === 'hybrid_macro_council' ||
              prof.profile_id === 'hybrid_optimal' ||
              prof.profile_id === 'profile_b_optimal';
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
                  <span style={{ fontSize: '12px', fontWeight: 700, color: 'var(--color-ink)' }}>{prof.short_name}</span>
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
        {CORE_STRATEGIES.map((st) => {
          const enabled = Boolean(
            getFieldValue(['trading', 'edge_strategy', 'strategies', st.id, 'enabled'], currentMode !== 'ai_only'),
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
                onChange={(e) => updateField(['trading', 'edge_strategy', 'strategies', st.id, 'enabled'], e.target.checked)}
              />
              {st.title}
            </label>
          );
        })}
      </div>
    </Card>
  );
};
