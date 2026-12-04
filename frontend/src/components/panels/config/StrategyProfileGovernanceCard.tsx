import React from 'react';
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
    <div className="ws-surface">
      <div className="ws-section-head">
        <div>
          <span className="ws-section-title">QUANT STRATEGY PROFILE GOVERNANCE</span>
          <div className="ws-section-sub">
            Select a calibrated multi-asset profile or individual strategies. Changes stage into Diff Preview without altering Paper/Live state.
          </div>
        </div>
        <div className="ws-toolbar-group">
          <span
            className={`ws-pill ${paperEnabled ? '' : 'ws-pill--loss'}`}
            style={{ fontFamily: 'var(--font-mono)' }}
          >
            {paperEnabled ? 'MODE: PAPER SAFE' : 'MODE: LIVE BROKER'}
          </span>
          <select
            aria-label="Decision Mode"
            disabled={!isAdmin}
            value={currentMode}
            onChange={(e) => updateField(['trading', 'decision_mode'], e.target.value)}
            className="ws-field-control"
            style={{
              fontFamily: 'var(--font-mono)',
              fontSize: '11.5px',
              cursor: isAdmin ? 'pointer' : 'not-allowed',
            }}
          >
            <option value="quant_profile">decision_mode: quant_profile</option>
            <option value="hybrid">decision_mode: hybrid</option>
            <option value="ai_only">decision_mode: ai_only</option>
          </select>
        </div>
      </div>

      <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
        {profilesInfo?.profiles && (
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: '10px' }}>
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
                  className={`ws-mini-card ${selected ? 'ws-mini-card--active' : ''}`}
                  style={{
                    textAlign: 'left',
                    cursor: isAdmin ? 'pointer' : 'not-allowed',
                    display: 'flex',
                    flexDirection: 'column',
                    justifyContent: 'space-between',
                    gap: '6px',
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '6px', width: '100%' }}>
                    <span style={{ fontSize: '12.5px', fontWeight: 700, color: 'var(--color-ink)' }}>{prof.short_name}</span>
                    {isRec && (
                      <span className="ws-pill ws-pill--gain">
                        Recommended
                      </span>
                    )}
                  </div>
                  <div style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)', lineHeight: 1.45 }}>
                    {prof.expected_trades_per_year}/yr · WR {prof.expected_win_rate_pct} · {prof.expected_cagr_pct} CAGR · DD {prof.expected_max_dd_pct}
                  </div>
                </button>
              );
            })}
          </div>
        )}

        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '14px', borderTop: '1px solid var(--color-rule-soft)', paddingTop: '12px' }}>
          {CORE_STRATEGIES.map((st) => {
            const enabled = Boolean(
              getFieldValue(['trading', 'edge_strategy', 'strategies', st.id, 'enabled'], currentMode !== 'ai_only'),
            );
            return (
              <label
                key={st.id}
                className="ws-switch"
                style={{
                  fontSize: '11.5px',
                  fontFamily: 'var(--font-mono)',
                }}
              >
                <input
                  type="checkbox"
                  disabled={!isAdmin}
                  checked={enabled}
                  onChange={(e) => updateField(['trading', 'edge_strategy', 'strategies', st.id, 'enabled'], e.target.checked)}
                />
                <span className="ws-switch-track" aria-hidden="true" />
                <span>{st.title}</span>
              </label>
            );
          })}
        </div>
      </div>
    </div>
  );
};
