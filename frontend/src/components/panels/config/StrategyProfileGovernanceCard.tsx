import React, { useEffect, useState } from 'react';
import { RotateCcw, Sparkles } from 'lucide-react';
import { api } from '../../../lib/api';
import { formatErrorMessage } from '../../../lib/safeCollection';
import type { StrategyProfileSchema, StrategyProfilesResponse } from '../../../types/openapi';

interface StrategyProfileGovernanceCardProps {
  canEdit: boolean;
  profilesInfo: StrategyProfilesResponse | null;
  getFieldValue: (path: string[], fallback?: unknown) => unknown;
  updateField: (path: string[], val: unknown) => void;
  setConfig: React.Dispatch<React.SetStateAction<Record<string, unknown>>>;
  onProfilesRefresh?: () => Promise<void> | void;
}

const CORE_STRATEGIES = [
  { id: 'connors_rsi2_equity', title: 'S1: Connors RSI(2) D1 Equities', scope: '303 US CFDs · +2 ATR lock & 15:55 ET SMA5' },
  { id: 'index_ibs_pullback', title: 'S2: Index IBS Pullback D1', scope: 'US100 / US500 / US30 · VIX(D-1)<=33' },
  { id: 'metals_donchian_trend', title: 'S3: Metals Donchian(20) H4 Trend', scope: '5 Metals · 260-bar D1 52w>=0.96 + Soft DXY' },
  { id: 'london_gold_breakout', title: 'S6: London Gold Breakout', scope: 'XAUUSD exclusive · 06-09 UTC, 14h & Fri 20:30' },
  { id: 'crypto_donchian_h4', title: 'S4: Crypto Donchian(20) H4 Trend', scope: 'BTC / ETH / SOL · US500>SMA200 + VIX<28' },
  { id: 'equity_intraday_gap_fade', title: 'S5: Intraday Equity Gap Fade', scope: '303 US CFDs · 09:30-15:55 ET (0 Swap, S1>S5)' },
  { id: 'equity_gap_fade_bear_short', title: 'E8: Bear Gap-Fade Short', scope: '303 US CFDs · 09:30-09:38 ET, Track 1 veto' },
  { id: 'fx_yield_carry_jpy', title: 'E5: FX Yield-Carry JPY Trend', scope: '7 JPY pairs · D1 US10Y slope + ATR trail' },
  { id: 'crypto_asymmetric_trend', title: 'E3: Crypto Asymmetric D1 Trend', scope: 'BTC / ETH / SOL · Long-only EMA + 45d trail' },
];

const PROFILE_RESET_RISK_KEYS = [
  'index_ibs_max_concurrent',
  'ai_council_max_concurrent',
  'ai_council_risk_percent_per_trade',
  'ai_council_use_judge_tier_sizing',
  'quant_max_concurrent',
  'quant_daily_new_entry_heat_pct',
  'ai_daily_new_entry_heat_pct',
  'quant_max_daily_trades',
  'ai_max_daily_trades',
  'max_single_trade_risk_pct',
  'max_spread_to_tp_ratio',
  'group_position_limits',
  'index_overlap_policy',
  'sleeve_vol_parity_multipliers',
  'group_slot_decay_weights',
  'metals_trend_max_concurrent',
  'crypto_max_concurrent',
  'cppi_governor',
  'selective_vix_shield',
  'max_usd_exposure',
  'max_jpy_exposure',
] as const;

function compactMetric(raw: string | number | null | undefined, fallback = '—'): string {
  if (raw === null || raw === undefined || raw === '') return fallback;
  const trimmed = String(raw).trim();
  const parenIdx = trimmed.indexOf('(');
  if (trimmed.toLowerCase().startsWith('not claimed')) return 'OOS Verified';
  if (parenIdx > 0 && trimmed.length > 26) return trimmed.slice(0, parenIdx).trim();
  return trimmed;
}

export const StrategyProfileGovernanceCard: React.FC<StrategyProfileGovernanceCardProps> = ({
  canEdit,
  profilesInfo,
  getFieldValue,
  updateField,
  setConfig,
  onProfilesRefresh,
}) => {
  const [localProfilesInfo, setLocalProfilesInfo] = useState<StrategyProfilesResponse | null>(profilesInfo);
  const [rollingBack, setRollingBack] = useState(false);
  const [rollbackNotice, setRollbackNotice] = useState<{ type: 'ok' | 'err'; text: string } | null>(null);

  useEffect(() => {
    setLocalProfilesInfo(profilesInfo);
  }, [profilesInfo]);

  const currentProfile = String(
    getFieldValue(['trading', 'strategy_profile'], localProfilesInfo?.active_profile || 'penta_multi_asset'),
  );
  const currentMode = String(getFieldValue(['trading', 'decision_mode'], localProfilesInfo?.decision_mode || 'hybrid'));
  const previousProfile = localProfilesInfo?.previous_strategy_profile;
  const stagedCustomIds = getFieldValue(['trading', 'edge_strategy', 'custom_strategy_ids'], []);
  const customStrategyIds = Array.from(
    new Set([
      ...(Array.isArray(localProfilesInfo?.custom_strategy_ids) ? localProfilesInfo.custom_strategy_ids : []),
      ...(Array.isArray(stagedCustomIds) ? stagedCustomIds.map(String) : []),
    ]),
  ).filter((sid) => !CORE_STRATEGIES.some((core) => core.id === sid));

  const handleRollback = async () => {
    setRollingBack(true);
    setRollbackNotice(null);
    try {
      const res = await api.rollbackStrategyProfile();
      setRollbackNotice({
        type: 'ok',
        text: res.message || `Rolled back to ${res.rolled_back_to}`,
      });
      const refreshed = await api.strategyProfiles().catch(() => null);
      if (refreshed) setLocalProfilesInfo(refreshed);
      if (onProfilesRefresh) await onProfilesRefresh();
    } catch (err: unknown) {
      setRollbackNotice({ type: 'err', text: formatErrorMessage(err) });
    } finally {
      setRollingBack(false);
    }
  };

  const stageProfile = (prof: StrategyProfileSchema) => {
    setConfig((prev) => {
      const next = JSON.parse(JSON.stringify(prev)) as Record<string, unknown>;
      const trading =
        next.trading && typeof next.trading === 'object' ? (next.trading as Record<string, unknown>) : {};
      trading.strategy_profile = prof.profile_id;
      const activeMode =
        typeof trading.decision_mode === 'string' && trading.decision_mode.trim()
          ? trading.decision_mode.trim()
          : '';
      trading.decision_mode = activeMode || prof.decision_mode;
      trading.ai_engine = prof.ai_engine || 'classic_confluence';
      trading.allow_hedging = false;
      if (typeof prof.auto_execute_min_confluence === 'number') {
        trading.auto_execute_min_confluence = prof.auto_execute_min_confluence;
      }
      trading.asset_universe = [...(prof.asset_universe || [])];
      trading.symbols = [...(prof.asset_universe || [])];
      const incomingQuantUniverse = (prof as StrategyProfileSchema & { quant_universe_file?: string | null })
        .quant_universe_file;
      trading.quant_universe_file = incomingQuantUniverse ?? null;
      const existingRisk = trading.risk && typeof trading.risk === 'object' ? (trading.risk as Record<string, unknown>) : {};
      const incomingRisk = prof.risk && typeof prof.risk === 'object' ? (prof.risk as Record<string, unknown>) : {};
      const nextRisk: Record<string, unknown> = { ...existingRisk, ...incomingRisk };
      for (const resetKey of PROFILE_RESET_RISK_KEYS) {
        if (!(resetKey in incomingRisk)) {
          delete nextRisk[resetKey];
        }
      }
      trading.risk = nextRisk;
      const prevEdge =
        trading.edge_strategy && typeof trading.edge_strategy === 'object'
          ? (trading.edge_strategy as Record<string, unknown>)
          : {};
      const prevStrategies =
        prevEdge.strategies && typeof prevEdge.strategies === 'object'
          ? (prevEdge.strategies as Record<string, unknown>)
          : {};
      const disabledExisting = Object.fromEntries(Object.keys(prevStrategies).map((sid) => [sid, { enabled: false }]));
      const certHmac =
        prof.statistical_certification && typeof prof.statistical_certification === 'object'
          ? (prof.statistical_certification as Record<string, unknown>).certification_hmac
          : undefined;
      const nextEdge: Record<string, unknown> = {
        ...prevEdge,
        strategies: { ...disabledExisting, ...(prof.strategies || {}) },
      };
      if (prof.is_custom) {
        nextEdge.custom_strategy_ids = Array.isArray(prof.custom_strategy_ids)
          ? [...prof.custom_strategy_ids]
          : Array.isArray(prevEdge.custom_strategy_ids)
            ? [...prevEdge.custom_strategy_ids]
            : [];
        if (typeof certHmac === 'string' && certHmac) {
          nextEdge.custom_profile_certification_hmac = certHmac;
        }
      }
      trading.edge_strategy = nextEdge;
      next.trading = trading;
      return next;
    });
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '10px', flexWrap: 'wrap' }}>
        <div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '13px', fontWeight: 700, color: 'var(--color-ink)' }}>
            <Sparkles size={14} color="var(--color-warn)" />
            <span>Calibrated Strategy Profiles</span>
          </div>
          <div style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)', marginTop: '2px' }}>
            Clicking a profile stages its calibrated risk &amp; universe preset into Diff Preview without changing Paper/Live mode.
          </div>
        </div>

        <div className="ws-toolbar-group">
          {previousProfile && (
            <button
              type="button"
              disabled={!canEdit || rollingBack}
              onClick={() => void handleRollback()}
              className="ws-btn-subtle"
            >
              <RotateCcw size={12} />
              {rollingBack ? 'Rolling back...' : `1-Click Rollback (${previousProfile})`}
            </button>
          )}
        </div>
      </div>

      {rollbackNotice && (
        <div
          role="alert"
          style={{
            padding: '8px 12px',
            borderRadius: '8px',
            border: `1px solid ${rollbackNotice.type === 'ok' ? 'var(--color-gain-border)' : 'var(--color-loss-border)'}`,
            background: rollbackNotice.type === 'ok' ? 'var(--color-gain-bg)' : 'var(--color-loss-bg)',
            color: rollbackNotice.type === 'ok' ? 'var(--color-gain)' : 'var(--color-loss)',
            fontSize: '12px',
          }}
        >
          {rollbackNotice.text}
        </div>
      )}

      {localProfilesInfo?.profiles && localProfilesInfo.profiles.length > 0 && (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(235px, 1fr))', gap: '10px' }}>
          {localProfilesInfo.profiles.map((prof) => {
            const selected = currentProfile === prof.profile_id;
            const isRec = prof.profile_id === 'penta_multi_asset';
            const fullNotes = `${prof.expected_trades_per_year}/yr · WR ${prof.expected_win_rate_pct} · CAGR ${prof.expected_cagr_pct} · DD ${prof.expected_max_dd_pct}`;
            return (
              <button
                key={prof.profile_id}
                type="button"
                disabled={!canEdit}
                title={fullNotes}
                onClick={() => stageProfile(prof)}
                className={`ws-mini-card ${selected ? 'ws-mini-card--active' : ''}`}
                style={{
                  textAlign: 'left',
                  cursor: canEdit ? 'pointer' : 'not-allowed',
                  display: 'flex',
                  flexDirection: 'column',
                  justifyContent: 'space-between',
                  gap: '10px',
                  padding: '12px 14px',
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '6px', width: '100%' }}>
                  <span style={{ fontSize: '12.5px', fontWeight: 700, color: 'var(--color-ink)' }}>{prof.short_name}</span>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '4px', flexShrink: 0 }}>
                    {prof.is_custom && (
                      <span className="ws-pill ws-pill--gain" style={{ fontFamily: 'var(--font-mono)', fontSize: '10px' }}>
                        CUSTOM · 8/8 CERTIFIED
                      </span>
                    )}
                    {isRec && (
                      <span className="ws-pill ws-pill--gain" style={{ fontSize: '10px' }}>
                        Recommended
                      </span>
                    )}
                  </div>
                </div>

                <div
                  className="tabular-nums"
                  style={{
                    display: 'grid',
                    gridTemplateColumns: 'repeat(3, minmax(0, 1fr))',
                    gap: '6px',
                    paddingTop: '8px',
                    borderTop: '1px solid var(--color-rule-soft)',
                    width: '100%',
                  }}
                >
                  <div>
                    <div style={{ fontSize: '10px', color: 'var(--color-ink-muted)', textTransform: 'uppercase' }}>Trades/yr</div>
                    <div style={{ fontSize: '11.5px', fontFamily: 'var(--font-mono)', fontWeight: 600, color: 'var(--color-ink)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {compactMetric(prof.expected_trades_per_year)}
                    </div>
                  </div>
                  <div>
                    <div style={{ fontSize: '10px', color: 'var(--color-ink-muted)', textTransform: 'uppercase' }}>Win Rate</div>
                    <div style={{ fontSize: '11.5px', fontFamily: 'var(--font-mono)', fontWeight: 600, color: 'var(--color-ink)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {compactMetric(prof.expected_win_rate_pct)}
                    </div>
                  </div>
                  <div>
                    <div style={{ fontSize: '10px', color: 'var(--color-ink-muted)', textTransform: 'uppercase' }}>Max DD</div>
                    <div style={{ fontSize: '11.5px', fontFamily: 'var(--font-mono)', fontWeight: 600, color: 'var(--color-ink)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {compactMetric(prof.expected_max_dd_pct)}
                    </div>
                  </div>
                </div>
              </button>
            );
          })}
        </div>
      )}

      {/* Individual Quant Strategy Toggles */}
      <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', paddingTop: '8px', borderTop: '1px solid var(--color-rule-soft)' }}>
        <div style={{ fontSize: '12px', fontWeight: 700, color: 'var(--color-ink)' }}>
          Individual Systematic Strategies
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: '8px' }}>
          {[
            ...CORE_STRATEGIES,
            ...customStrategyIds.map((sid) => ({ id: sid, title: `Custom: ${sid}`, scope: 'Certified custom strategy' })),
          ].map((st) => {
            const enabled = Boolean(
              getFieldValue(['trading', 'edge_strategy', 'strategies', st.id, 'enabled'], currentMode !== 'ai_only'),
            );
            return (
              <label
                key={st.id}
                className="ws-mini-card"
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  gap: '10px',
                  padding: '9px 12px',
                  cursor: canEdit ? 'pointer' : 'not-allowed',
                }}
              >
                <div style={{ minWidth: 0 }}>
                  <div style={{ fontSize: '12px', fontWeight: 600, color: 'var(--color-ink)' }}>{st.title}</div>
                  <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>{st.scope}</div>
                </div>
                <span className="ws-switch">
                  <input
                    type="checkbox"
                    aria-label={st.title}
                    disabled={!canEdit}
                    checked={enabled}
                    onChange={(e) => updateField(['trading', 'edge_strategy', 'strategies', st.id, 'enabled'], e.target.checked)}
                  />
                  <span className="ws-switch-track" aria-hidden="true" />
                </span>
              </label>
            );
          })}
        </div>
      </div>
    </div>
  );
};
