import React, { useMemo, useState, useEffect } from 'react';
import { useDashboardStore } from '../../store/dashboardStore';
import { fmt } from '../../lib/formatters';
import { api } from '../../lib/api';
import { useCockpitEquity } from './cockpit/useCockpitEquity';
import { CockpitTelemetryRibbon } from './cockpit/CockpitTelemetryRibbon';

interface CockpitBarProps {
  showSmcChart?: boolean;
  onToggleSmcChart?: () => void;
}

export const CockpitBar: React.FC<CockpitBarProps> = ({
  showSmcChart = false,
  onToggleSmcChart,
}) => {
  const { overview, paperStats, riskState, positions, loading, wsConnected, fetchAll } = useDashboardStore();
  const [scrubIndex, setScrubIndex] = useState<number | null>(null);
  const [triggeringCycle, setTriggeringCycle] = useState(false);
  const [isGracePeriod, setIsGracePeriod] = useState(true);

  useEffect(() => {
    const timer = setTimeout(() => setIsGracePeriod(false), 2000);
    return () => clearTimeout(timer);
  }, []);

  const {
    isLiveTrading,
    dailyPnl,
    hasVerifiedEquity,
    hasVerifiedSnapshot,
    series,
    activePoint,
    displayedEquity,
    displayedReturnPct,
    displayedDeltaUsd,
  } = useCockpitEquity(overview, paperStats, riskState, positions, scrubIndex);

  const wholeDollars = Math.floor(Math.abs(displayedEquity)).toLocaleString('en-US');
  const cents = Math.round((Math.abs(displayedEquity) % 1) * 100).toString().padStart(2, '0');
  const isPositive = displayedDeltaUsd >= 0;
  const deltaColor =
    Math.abs(displayedDeltaUsd) < 0.005 ? 'var(--color-ink-muted)' : isPositive ? 'var(--color-profit)' : 'var(--color-loss)';

  const totalTrades = paperStats?.total_trades ?? 0;
  const winRate = paperStats?.win_rate_pct ?? 0;
  const winRateDisplay = totalTrades > 0 ? `${winRate.toFixed(1)}%` : '—';

  const svgWidth = 1000;
  const svgHeight = 148;
  const { linePath, areaPath, coords } = useMemo(() => {
    if (series.length < 2) {
      return {
        linePath: `M 0 ${svgHeight / 2} L ${svgWidth} ${svgHeight / 2}`,
        areaPath: `M 0 ${svgHeight / 2} L ${svgWidth} ${svgHeight / 2} L ${svgWidth} ${svgHeight} L 0 ${svgHeight} Z`,
        coords: [{ x: 0, y: svgHeight / 2 }, { x: svgWidth, y: svgHeight / 2 }],
      };
    }
    const values = series.map((p) => p.equity);
    const minVal = Math.min(...values);
    const range = Math.max(Math.max(...values) - minVal, 1);
    const padTop = 18;
    const usableH = svgHeight - padTop - 18;
    const pts = series.map((p, i) => ({
      x: (i / (series.length - 1)) * svgWidth,
      y: padTop + usableH - ((p.equity - minVal) / range) * usableH,
    }));
    const d = pts.map((pt, i) => `${i === 0 ? 'M' : 'L'} ${pt.x.toFixed(1)} ${pt.y.toFixed(1)}`).join(' ');
    return { linePath: d, areaPath: `${d} L ${svgWidth} ${svgHeight} L 0 ${svgHeight} Z`, coords: pts };
  }, [series]);

  const handleMouseMove = (e: React.MouseEvent<SVGSVGElement>) => {
    if (series.length < 2) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const relX = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
    setScrubIndex(Math.round(relX * (series.length - 1)));
  };

  const handleTriggerCycle = async () => {
    if (triggeringCycle) return;
    setTriggeringCycle(true);
    try {
      await api.triggerCycle(true, 'Manual cycle triggered from Capital Desk');
      await fetchAll();
    } catch {
      // handled globally
    } finally {
      setTriggeringCycle(false);
    }
  };

  return (
    <section
      className="liquid-glass-panel editorial-section"
      aria-label="Portfolio Equity Monument & Telemetry Ribbon"
      style={{ display: 'flex', flexDirection: 'column', gap: '18px', padding: '20px 24px' }}
    >
      {!wsConnected && !isGracePeriod && (
        <div
          role="alert"
          style={{ padding: '6px 12px', background: 'var(--color-loss-soft)', border: '1px solid var(--color-loss)', borderRadius: '2px', display: 'flex', alignItems: 'center', justifyContent: 'space-between', fontSize: '11px', fontFamily: 'var(--font-mono)', fontWeight: 600, color: 'var(--color-loss)', letterSpacing: '0.06em' }}
        >
          <span>STALE TELEMETRY — REALTIME STREAM DISCONNECTED · DISPLAYING LAST RECORDED SNAPSHOT</span>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <span>RECONNECTING…</span>
            <button type="button" onClick={() => fetchAll()} style={{ padding: '2px 8px', minHeight: '24px', fontSize: '11px', fontFamily: 'var(--font-mono)', fontWeight: 700, color: 'var(--color-loss)', background: 'transparent', border: '1px solid var(--color-loss)', borderRadius: '2px', cursor: 'pointer' }}>
              [ Retry Now ]
            </button>
          </div>
        </div>
      )}

      <div style={{ display: 'flex', alignItems: 'flex-end', justifyContent: 'space-between', flexWrap: 'wrap', gap: '20px' }}>
        <div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '10px', marginBottom: '6px' }}>
            <span className="editorial-kicker">
              {scrubIndex !== null ? `HISTORICAL SCRUB · ${activePoint.label}` : 'NET PORTFOLIO LIQUIDATION VALUE'}
            </span>
            <span style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-ink-soft)', padding: '1px 6px', border: '1px solid var(--color-border)', borderRadius: '2px' }}>
              {isLiveTrading ? 'LIVE BROKER LEDGER' : 'PAPER SIMULATION LEDGER'}
            </span>
          </div>

          <div style={{ display: 'flex', alignItems: 'baseline', gap: '16px', flexWrap: 'wrap' }}>
            <div className="equity-monument tabular-nums">
              {loading ? '—' : !hasVerifiedEquity ? (
                <span style={{ fontSize: '36px', color: 'var(--color-warn)', fontFamily: 'var(--font-mono)' }}>UNVERIFIED</span>
              ) : (
                <>
                  {displayedEquity < 0 ? '-$' : '$'}
                  {wholeDollars}
                  <span className="cents">.{cents}</span>
                </>
              )}
            </div>

            {!hasVerifiedEquity && !loading && (
              <span style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', fontWeight: 600, color: 'var(--color-warn)', background: 'var(--color-warn-bg)', border: '1px solid var(--color-warn-border)', padding: '3px 8px', borderRadius: 'var(--radius-xs)' }}>
                ACCOUNT EQUITY TELEMETRY OFFLINE · FAIL-CLOSED
              </span>
            )}

            <div className="tabular-nums" style={{ display: 'inline-flex', alignItems: 'center', gap: '6px', fontFamily: 'var(--font-mono)', fontSize: '13px', fontWeight: 600, color: deltaColor, padding: '3px 8px', borderRadius: '2px', background: Math.abs(displayedDeltaUsd) < 0.005 ? 'var(--color-surface-well)' : isPositive ? 'var(--color-profit-soft)' : 'var(--color-loss-soft)' }}>
              <span>{isPositive ? '+' : ''}{fmt.usd(displayedDeltaUsd, false)}</span>
              <span>({isPositive ? '+' : ''}{displayedReturnPct.toFixed(2)}%)</span>
            </div>
          </div>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '24px', flexWrap: 'wrap' }}>
          <div style={{ display: 'flex', gap: '20px', flexWrap: 'wrap' }}>
            <div>
              <div className="editorial-kicker">EXPECTANCY / TRADE</div>
              <div className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', fontSize: '15px', fontWeight: 600, color: paperStats?.has_positive_edge ? 'var(--color-profit)' : 'var(--color-ink)', marginTop: '2px' }}>
                {fmt.pct(paperStats?.expectancy_per_trade_pct, true)}
              </div>
            </div>
            <div>
              <div className="editorial-kicker">AVG R:R ACHIEVED</div>
              <div className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', fontSize: '15px', fontWeight: 600, color: 'var(--color-ink)', marginTop: '2px' }}>
                {paperStats?.avg_rr_achieved != null ? `${paperStats.avg_rr_achieved.toFixed(2)}R` : '—'}
              </div>
            </div>
            <div>
              <div className="editorial-kicker">WIN RATE ({totalTrades}/50)</div>
              <div className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', fontSize: '15px', fontWeight: 600, color: winRate >= 55 ? 'var(--color-profit)' : 'var(--color-ink)', marginTop: '2px' }}>
                {winRateDisplay}
              </div>
            </div>
          </div>

          {onToggleSmcChart && (
            <button
              type="button"
              onClick={onToggleSmcChart}
              style={{ padding: '6px 12px', fontFamily: 'var(--font-mono)', fontSize: '11px', fontWeight: 600, letterSpacing: '0.06em', textTransform: 'uppercase', color: showSmcChart ? 'var(--color-surface)' : 'var(--color-ink)', background: showSmcChart ? 'var(--color-ink)' : 'transparent', border: '1px solid var(--color-border-strong)', borderRadius: '2px', cursor: 'pointer' }}
            >
              {showSmcChart ? 'HIDE SMC CHART' : 'INSPECT SMC & TIMESFM CHART'}
            </button>
          )}
        </div>
      </div>

      <div style={{ position: 'relative', width: '100%', height: `${svgHeight}px`, borderTop: '1px solid var(--color-border)', borderBottom: '1px solid var(--color-border)', cursor: 'crosshair' }}>
        <svg viewBox={`0 0 ${svgWidth} ${svgHeight}`} preserveAspectRatio="none" style={{ width: '100%', height: '100%', display: 'block', overflow: 'visible' }} onMouseMove={handleMouseMove} onMouseLeave={() => setScrubIndex(null)}>
          <defs>
            <linearGradient id="monika-equity-fill" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor={isPositive ? 'var(--color-profit)' : 'var(--color-loss)'} stopOpacity="0.14" />
              <stop offset="100%" stopColor={isPositive ? 'var(--color-profit)' : 'var(--color-loss)'} stopOpacity="0.0" />
            </linearGradient>
          </defs>
          <line x1={0} y1={svgHeight / 2} x2={svgWidth} y2={svgHeight / 2} stroke="var(--color-border)" strokeDasharray="3 3" strokeWidth={1} />
          <path d={areaPath} fill="url(#monika-equity-fill)" />
          <path d={linePath} fill="none" stroke={isPositive ? 'var(--color-profit)' : 'var(--color-loss)'} strokeWidth={1.75} vectorEffect="non-scaling-stroke" />
          {scrubIndex !== null && coords[scrubIndex] && (
            <g>
              <line x1={coords[scrubIndex].x} y1={0} x2={coords[scrubIndex].x} y2={svgHeight} stroke="var(--color-ink)" strokeWidth={1} strokeDasharray="2 2" vectorEffect="non-scaling-stroke" />
              <circle cx={coords[scrubIndex].x} cy={coords[scrubIndex].y} r={4} fill="var(--color-surface)" stroke="var(--color-ink)" strokeWidth={2} />
            </g>
          )}
        </svg>
        <div style={{ position: 'absolute', right: '8px', bottom: '6px', fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-ink-soft)', pointerEvents: 'none' }}>
          {scrubIndex !== null ? 'RELEASE CURSOR TO RETURN TO LIVE LEDGER' : 'HOVER CURVE TO SCRUB HISTORICAL EQUITY'}
        </div>
      </div>

      <CockpitTelemetryRibbon
        loading={loading}
        hasVerifiedSnapshot={hasVerifiedSnapshot}
        dailyPnl={dailyPnl}
        overview={overview}
        riskState={riskState}
        totalTrades={totalTrades}
        winRate={winRate}
        winRateDisplay={winRateDisplay}
        triggeringCycle={triggeringCycle}
        onTriggerCycle={handleTriggerCycle}
      />
    </section>
  );
};
