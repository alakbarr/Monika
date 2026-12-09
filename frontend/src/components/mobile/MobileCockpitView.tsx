import React from 'react';
import { RefreshCw } from 'lucide-react';
import { fmt } from '../../lib/formatters';
import { deriveExecutionMode, useDashboardStore } from '../../store/dashboardStore';
import { useCockpitEquity } from '../panels/cockpit/useCockpitEquity';

export const MobileCockpitView: React.FC = () => {
  const { overview, paperStats, riskState, positions, health, activity, wsConnected, fetchQuick } =
    useDashboardStore();

  const { hasVerifiedEquity, displayedEquity, dailyPnl, displayedReturnPct } = useCockpitEquity(
    overview,
    paperStats,
    riskState,
    positions,
    null,
  );

  const isLive = deriveExecutionMode(overview, riskState) === 'LIVE';
  const openPositions = positions.filter((p) => p.status === 'open');
  const floatingPnl = openPositions.reduce((acc, p) => acc + (p.floating_pnl ?? p.pnl ?? 0), 0);
  const totalPaperTrades = paperStats?.total_trades ?? 0;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
      <section className="ws-surface" aria-label="Mobile Cockpit Summary">
        <div className="ws-section-head">
          <div className="ws-toolbar-group">
            <span className={`monika-mode-pill ${isLive ? 'monika-mode-pill--live' : 'monika-mode-pill--paper'}`}>
              {isLive ? '■ LIVE' : `◆ PAPER ${totalPaperTrades}/50`}
            </span>
            <span className={`ws-pill ${wsConnected ? 'ws-pill--gain' : 'ws-pill--warn'}`}>
              {wsConnected ? 'WS LIVE' : 'POLLING'}
            </span>
            <span className={`ws-pill ${health?.mt5_connected ? 'ws-pill--gain' : 'ws-pill--loss'}`}>
              {health?.mt5_connected ? 'MT5 OK' : 'MT5 OFF'}
            </span>
          </div>
          <button type="button" aria-label="Refresh cockpit" className="ws-icon-btn" onClick={() => void fetchQuick()}>
            <RefreshCw size={13} />
          </button>
        </div>

        <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
          <div>
            <div style={{ fontSize: '10.5px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
              NET EQUITY
            </div>
            <div
              className="tabular-nums"
              style={{ fontSize: '28px', fontWeight: 700, fontFamily: 'var(--font-mono)', color: 'var(--color-ink)' }}
            >
              {hasVerifiedEquity ? fmt.usd(displayedEquity, false, 2) : 'UNVERIFIED'}
            </div>
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: '8px' }}>
            <div style={{ padding: '8px', border: '1px solid var(--color-rule-soft)', borderRadius: 'var(--radius-sm)' }}>
              <div style={{ fontSize: '10px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>DAILY PNL</div>
              <div className="tabular-nums" style={{ fontSize: '13px', fontWeight: 700, fontFamily: 'var(--font-mono)', color: dailyPnl >= 0 ? 'var(--color-gain)' : 'var(--color-loss)' }}>
                {hasVerifiedEquity ? `${fmt.usd(dailyPnl, true, 2)} (${fmt.pct(displayedReturnPct, true, 2)})` : 'UNVERIFIED'}
              </div>
            </div>
            <div style={{ padding: '8px', border: '1px solid var(--color-rule-soft)', borderRadius: 'var(--radius-sm)' }}>
              <div style={{ fontSize: '10px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>FLOATING</div>
              <div className="tabular-nums" style={{ fontSize: '13px', fontWeight: 700, fontFamily: 'var(--font-mono)', color: floatingPnl >= 0 ? 'var(--color-gain)' : 'var(--color-loss)' }}>
                {fmt.usd(floatingPnl, true, 2)}
              </div>
            </div>
            <div style={{ padding: '8px', border: '1px solid var(--color-rule-soft)', borderRadius: 'var(--radius-sm)' }}>
              <div style={{ fontSize: '10px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>POSITIONS</div>
              <div className="tabular-nums" style={{ fontSize: '13px', fontWeight: 700, fontFamily: 'var(--font-mono)' }}>
                {openPositions.length}
              </div>
            </div>
          </div>
        </div>
      </section>

      <section className="ws-surface" aria-label="Recent Activity">
        <div className="ws-section-head">
          <span className="ws-section-title">RECENT ACTIVITY</span>
        </div>
        <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
          {activity.length === 0 ? (
            <div style={{ fontSize: '12px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
              No recent telemetry events.
            </div>
          ) : (
            activity.slice(0, 5).map((item) => (
              <div
                key={item.id}
                style={{
                  fontSize: '12px',
                  paddingBottom: '6px',
                  borderBottom: '1px solid var(--color-rule-soft)',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: '2px',
                }}
              >
                <span style={{ color: 'var(--color-ink)' }}>{item.description}</span>
                <span style={{ fontSize: '10.5px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                  {item.category} · {item.timestamp}
                </span>
              </div>
            ))
          )}
        </div>
      </section>
    </div>
  );
};
