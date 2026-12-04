import React from 'react';
import { fmt } from '../../../lib/formatters';
import type { PaperTradingStatsResponse } from '../../../types/openapi';
import { Lock, Unlock, CheckCircle2, AlertTriangle, GraduationCap } from 'lucide-react';

interface PaperGraduationCardProps {
  paperStats: PaperTradingStatsResponse | null;
  totalTrades: number;
  targetTrades: number;
  targetWinRate: number;
  tradeProgress: number;
  winRate: number;
  tradesPassed: boolean;
  winRatePassed: boolean;
  edgePassed: boolean;
  isGraduated: boolean;
}

export const PaperGraduationCard: React.FC<PaperGraduationCardProps> = ({
  paperStats,
  totalTrades,
  targetTrades,
  targetWinRate,
  tradeProgress,
  winRate,
  tradesPassed,
  winRatePassed,
  edgePassed,
  isGraduated,
}) => (
  <div className="ws-surface">
    <div className="ws-section-head">
      <div style={{ display: 'flex', flexDirection: 'column', gap: '2px' }}>
        <span className="ws-section-title">
          <GraduationCap size={15} color={isGraduated ? 'var(--color-gain)' : 'var(--color-warn)'} />
          Paper Trading Graduation Gate
        </span>
        <span className="ws-section-sub">
          Out-of-sample live readiness gate · Requires 50 trades @ ≥55% Market-Exit WR &amp; positive edge
        </span>
      </div>
      <span className={`ws-pill ${!paperStats ? '' : isGraduated ? 'ws-pill--gain' : 'ws-pill--warn'}`} style={{ fontFamily: 'var(--font-mono)' }}>
        {!paperStats
          ? 'UNVERIFIED'
          : isGraduated
            ? 'GRADUATION READY (55%+ WR & 50+ TRADES)'
            : `LOCKED (${Math.max(0, targetTrades - totalTrades)} TRADES REMAINING)`}
      </span>
    </div>

    <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
      <div>
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            marginBottom: '6px',
            fontSize: '12px',
          }}
        >
          <span style={{ fontWeight: 600, color: 'var(--color-ink)' }}>
            Sample Size Progress:{' '}
            <span className="tabular-nums" style={{ fontFamily: 'var(--font-mono)' }}>
              {totalTrades} / {targetTrades}
            </span>{' '}
            Completed Trades (<span style={{ fontFamily: 'var(--font-mono)' }}>{tradeProgress}%</span>)
          </span>
          <span style={{ color: 'var(--color-ink-muted)', fontSize: '11.5px' }}>
            Requirement: 50 Out-of-Sample Trades @ ≥55% Win Rate
          </span>
        </div>
        <div
          style={{
            width: '100%',
            height: '7px',
            background: 'var(--color-well)',
            border: '1px solid var(--color-rule-soft)',
            borderRadius: '999px',
            overflow: 'hidden',
          }}
        >
          <div
            style={{
              width: `${tradeProgress}%`,
              height: '100%',
              borderRadius: '999px',
              background: isGraduated ? 'var(--color-gain)' : 'var(--color-warn)',
              transition: 'width 0.4s ease',
            }}
          />
        </div>
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: '10px' }}>
        <div className={`ws-mini-card ${tradesPassed ? 'ws-mini-card--active' : ''}`} style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
          {tradesPassed ? <CheckCircle2 size={16} color="var(--color-gain)" /> : <AlertTriangle size={16} color="var(--color-warn)" />}
          <div>
            <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Target Sample Size</div>
            <div
              className="tabular-nums"
              style={{
                fontSize: '13px',
                fontWeight: 700,
                color: tradesPassed ? 'var(--color-gain)' : 'var(--color-ink)',
                fontFamily: 'var(--font-mono)',
                marginTop: '2px',
              }}
            >
              {totalTrades} / {targetTrades} Trades {tradesPassed ? '✓' : `(${tradeProgress}%)`}
            </div>
          </div>
        </div>

        <div className={`ws-mini-card ${winRatePassed ? 'ws-mini-card--active' : ''}`} style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
          {winRatePassed ? <CheckCircle2 size={16} color="var(--color-gain)" /> : <AlertTriangle size={16} color="var(--color-warn)" />}
          <div>
            <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Market-Exit Win Rate</div>
            <div
              className="tabular-nums"
              style={{
                fontSize: '13px',
                fontWeight: 700,
                color: winRatePassed ? 'var(--color-gain)' : 'var(--color-ink)',
                fontFamily: 'var(--font-mono)',
                marginTop: '2px',
              }}
            >
              {fmt.pct(winRate)} / ≥{targetWinRate.toFixed(1)}% {winRatePassed ? '✓' : '✗'}
            </div>
          </div>
        </div>

        <div className={`ws-mini-card ${edgePassed ? 'ws-mini-card--active' : ''}`} style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
          {edgePassed ? <CheckCircle2 size={16} color="var(--color-gain)" /> : <AlertTriangle size={16} color="var(--color-warn)" />}
          <div>
            <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Positive Edge</div>
            <div
              className="tabular-nums"
              style={{
                fontSize: '13px',
                fontWeight: 700,
                color: edgePassed ? 'var(--color-gain)' : 'var(--color-ink)',
                fontFamily: 'var(--font-mono)',
                marginTop: '2px',
              }}
            >
              {fmt.r(paperStats?.expectancy_per_trade_R)} {edgePassed ? '✓ (Positive)' : '✗ (Negative)'}
            </div>
          </div>
        </div>

        <div className={`ws-mini-card ${isGraduated ? 'ws-mini-card--active' : ''}`} style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
          {isGraduated ? <Unlock size={16} color="var(--color-gain)" /> : <Lock size={16} color="var(--color-warn)" />}
          <div>
            <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>Live Mode Lock Status</div>
            <div
              style={{
                fontSize: '13px',
                fontWeight: 700,
                color: isGraduated ? 'var(--color-gain)' : 'var(--color-warn)',
                fontFamily: 'var(--font-mono)',
                marginTop: '2px',
              }}
            >
              {isGraduated ? 'UNLOCKED' : 'LOCKED'}
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
);
