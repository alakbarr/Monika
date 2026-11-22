import { useMemo } from 'react';
import type { OverviewResponse, PaperTradingStatsResponse, PositionItem, RiskStateResponse } from '../../../types/openapi';
import { deriveExecutionMode } from '../../../store/dashboardStore';

export interface ScrubPoint {
  index: number;
  equity: number;
  returnPct: number;
  label: string;
}

export function useCockpitEquity(
  overview: OverviewResponse | null,
  paperStats: PaperTradingStatsResponse | null,
  riskState: RiskStateResponse | null,
  positions: PositionItem[],
  scrubIndex: number | null,
) {
  const isLiveTrading = deriveExecutionMode(overview, riskState) === 'LIVE';
  const isPaperTrading = !isLiveTrading;

  const paperUnrealizedPnl = useMemo(
    () => (positions || []).reduce((acc, p) => acc + (p.floating_pnl ?? p.pnl ?? 0), 0),
    [positions]
  );

  const effectiveDailyPnl = useMemo(() => {
    if (overview?.daily_pnl != null && overview.daily_pnl !== 0) return overview.daily_pnl;
    if (riskState?.daily_pnl != null && riskState.daily_pnl !== 0) return riskState.daily_pnl;
    if (isPaperTrading && paperUnrealizedPnl !== 0) return paperUnrealizedPnl;
    return overview?.daily_pnl ?? (riskState?.daily_pnl ?? 0);
  }, [overview?.daily_pnl, riskState?.daily_pnl, isPaperTrading, paperUnrealizedPnl]);

  const dailyPnl = effectiveDailyPnl;
  const totalPnlPct = paperStats?.total_pnl_pct ?? overview?.daily_pnl_pct ?? 0;

  const verifiedCurrentEquity = useMemo<number | null>(() => {
    if (overview?.account_equity != null && overview.account_equity > 0) return overview.account_equity;
    if (riskState?.account_equity != null && riskState.account_equity > 0) return riskState.account_equity;
    if (riskState?.margin_used != null && riskState?.margin_free != null && riskState.margin_used + riskState.margin_free > 0) {
      return Number((riskState.margin_used + riskState.margin_free).toFixed(2));
    }
    if (overview?.account_balance != null && overview.account_balance > 0) {
      return Number((overview.account_balance + dailyPnl).toFixed(2));
    }
    if (riskState?.account_balance != null && riskState.account_balance > 0) {
      return Number((riskState.account_balance + dailyPnl).toFixed(2));
    }
    return null;
  }, [overview, riskState, dailyPnl]);

  const hasVerifiedEquity = verifiedCurrentEquity !== null;
  const hasVerifiedSnapshot = overview != null || riskState != null || hasVerifiedEquity;
  const sessionBaseEquity =
    verifiedCurrentEquity !== null ? Math.max(1, Number((verifiedCurrentEquity - dailyPnl).toFixed(2))) : null;

  const series = useMemo<ScrubPoint[]>(() => {
    const recent = paperStats?.recent_20 ?? [];
    if (verifiedCurrentEquity !== null && sessionBaseEquity !== null) {
      if (recent.length === 0) {
        const pct = ((verifiedCurrentEquity - sessionBaseEquity) / sessionBaseEquity) * 100;
        return [
          { index: 0, equity: sessionBaseEquity, returnPct: 0, label: 'SESSION OPEN' },
          { index: 1, equity: verifiedCurrentEquity, returnPct: Number(pct.toFixed(2)), label: 'LIVE SNAPSHOT' },
        ];
      }
      const relMultipliers: number[] = [1.0];
      let mult = 1.0;
      recent.forEach((t) => {
        mult = mult * (1 + Number(t.pnl_pct ?? 0) / 100);
        relMultipliers.push(mult);
      });
      const finalMult = relMultipliers[relMultipliers.length - 1] || 1.0;
      const startAnchor = verifiedCurrentEquity / finalMult;

      const pts: ScrubPoint[] = [{ index: 0, equity: Number(startAnchor.toFixed(2)), returnPct: 0, label: 'WINDOW BASELINE' }];
      recent.forEach((t, idx) => {
        const eqVal = startAnchor * relMultipliers[idx + 1];
        const retPct = ((eqVal - startAnchor) / startAnchor) * 100;
        pts.push({
          index: idx + 1,
          equity: Number(eqVal.toFixed(2)),
          returnPct: Number(retPct.toFixed(2)),
          label: `TRADE #${idx + 1} · ${t.symbol} (${t.exit_reason || 'CLOSED'})`,
        });
      });
      pts[pts.length - 1] = {
        ...pts[pts.length - 1],
        equity: verifiedCurrentEquity,
        returnPct:
          overview?.daily_pnl_pct != null
            ? Number(overview.daily_pnl_pct.toFixed(2))
            : Number((((verifiedCurrentEquity - sessionBaseEquity) / sessionBaseEquity) * 100).toFixed(2)),
        label: 'LIVE VERIFIED EQUITY',
      };
      return pts;
    }

    let idxVal = 100.0;
    const pts: ScrubPoint[] = [{ index: 0, equity: 100.0, returnPct: 0, label: 'INDEX BASE (100.0)' }];
    recent.forEach((t, idx) => {
      idxVal = idxVal * (1 + Number(t.pnl_pct ?? 0) / 100);
      pts.push({
        index: idx + 1,
        equity: Number(idxVal.toFixed(2)),
        returnPct: Number((idxVal - 100.0).toFixed(2)),
        label: `TRADE #${idx + 1} · ${t.symbol} (${t.exit_reason || 'CLOSED'})`,
      });
    });
    return pts;
  }, [paperStats, verifiedCurrentEquity, sessionBaseEquity, overview]);

  const activePoint = scrubIndex !== null && series[scrubIndex] ? series[scrubIndex] : series[series.length - 1];
  const displayedEquity = hasVerifiedEquity ? (activePoint?.equity ?? verifiedCurrentEquity!) : 0;
  const displayedReturnPct = activePoint?.returnPct ?? totalPnlPct;
  const displayedDeltaUsd =
    hasVerifiedEquity && sessionBaseEquity !== null
      ? scrubIndex !== null && series[0]
        ? displayedEquity - series[0].equity
        : dailyPnl
      : dailyPnl;

  return {
    isLiveTrading,
    dailyPnl,
    hasVerifiedEquity,
    hasVerifiedSnapshot,
    series,
    activePoint,
    displayedEquity,
    displayedReturnPct,
    displayedDeltaUsd,
  };
}
