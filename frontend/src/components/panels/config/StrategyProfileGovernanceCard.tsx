import React, { useEffect, useState } from 'react';
import { RotateCcw, Sparkles } from 'lucide-react';
import { api } from '../../../lib/api';
import { formatErrorMessage } from '../../../lib/safeCollection';
import type { StrategyProfilesResponse, StrategyProfileSpec } from '../../../types/openapi';

interface StrategyProfileGovernanceCardProps {
  canEdit: boolean;
  profilesInfo: StrategyProfilesResponse | null;
  getFieldValue: (path: string[], fallback?: unknown) => unknown;
  updateField: (path: string[], val: unknown) => void;
  setConfig: React.Dispatch<React.SetStateAction<Record<string, unknown>>>;
  onProfilesRefresh?: () => Promise<void> | void;
}

const CORE_STRATEGIES = [
  { id: 'connors_rsi2_equity', title: 'Connors RSI(2) D1 Equities', scope: '303 US CFDs · Daily mean reversion' },
  { id: 'index_ibs_pullback', title: 'Index IBS Pullback D1', scope: 'US500 / US100 / US30 · Pullback' },
  { id: 'asia_brk_metals', title: 'Asia Breakout M15 Metals', scope: 'XAU / XAG · Session breakout' },
  { id: 'metals_donchian_trend', title: 'Donchian(20) H4 Trend Metals', scope: 'XAU / XAG · Trend follower' },
  { id: 'london_gold_breakout', title: 'London Gold Breakout H1', scope: 'XAUUSD · London open momentum' },
];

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

  const currentProfile = String(getFieldValue(['trading', 'strategy_profile'], localProfilesInfo?.active_profile || 'ai_only'));
  const currentMode = String(getFieldValue(['trading', 'decision_mode'], localProfilesInfo?.decision_mode || 'ai_only'));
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
            const isRec =
              prof.profile_id === 'hybrid_macro_council' ||
              prof.profile_id === 'hybrid_optimal' ||
              prof.profile_id === 'profile_b_optimal';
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
