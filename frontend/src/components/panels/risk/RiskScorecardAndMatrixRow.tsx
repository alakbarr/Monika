import React from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import { CheckCircle, XCircle } from 'lucide-react';
import type { CorrelationMatrixResponse, RiskScorecardResponse } from '../../../types/openapi';

interface RiskScorecardAndMatrixRowProps {
  scorecardSymbol: string;
  setScorecardSymbol: (s: string) => void;
  scorecard: RiskScorecardResponse | null;
  correlation: CorrelationMatrixResponse | null;
  scorecardLoading: boolean;
}

export const RiskScorecardAndMatrixRow: React.FC<RiskScorecardAndMatrixRowProps> = ({
  scorecardSymbol,
  setScorecardSymbol,
  scorecard,
  correlation,
  scorecardLoading,
}) => (
  <div style={{ display: 'grid', gridTemplateColumns: '1.4fr 1fr', gap: '20px' }}>
    <Card title={`22-POINT DETERMINISTIC RISK GATE SCORECARD · ${scorecardSymbol}`} variant="salmon">
      <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '8px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <span style={{ fontSize: '11px', fontWeight: 'bold', color: 'var(--color-ink-muted)' }}>SYMBOL:</span>
            {['EURUSD', 'GBPUSD', 'USDJPY', 'XAUUSD', 'BTCUSD'].map((s) => (
              <button
                key={s}
                type="button"
                className="touch-target-expand"
                onClick={() => setScorecardSymbol(s)}
                style={{
                  padding: '4px 9px',
                  minHeight: '24px',
                  background: scorecardSymbol === s ? 'var(--color-ink)' : 'transparent',
                  color: scorecardSymbol === s ? 'var(--color-on-inverted)' : 'var(--color-ink)',
                  border: '1px solid var(--color-rule)',
                  borderRadius: 'var(--radius-xs)',
                  fontSize: '11px',
                  fontWeight: 700,
                  cursor: 'pointer',
                }}
              >
                {s}
              </button>
            ))}
          </div>
          {scorecard && (
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <span style={{ fontSize: '11px', color: 'var(--color-ink-soft)' }}>
                Pass Rate:{' '}
                <strong>
                  {scorecard.passed_count ?? 0}/{scorecard.total_checks ?? 0} (
                  {scorecard.pass_rate_pct != null ? `${scorecard.pass_rate_pct}%` : 'UNVERIFIED'})
                </strong>
              </span>
              <Badge
                variant={scorecard.pass_rate_pct == null ? 'error' : scorecard.pass_rate_pct >= 90 ? 'profit' : scorecard.pass_rate_pct >= 70 ? 'warn' : 'error'}
                size="sm"
              >
                {scorecard.pass_rate_pct == null ? 'BLOCKED (UNVERIFIED)' : scorecard.pass_rate_pct >= 90 ? 'CLEAR' : scorecard.pass_rate_pct >= 70 ? 'CAUTION' : 'BLOCKED'}
              </Badge>
            </div>
          )}
        </div>

        {scorecard && scorecard.checks ? (
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(240px, 1fr))', gap: '8px', maxHeight: '340px', overflowY: 'auto' }}>
            {Object.entries(scorecard.checks).map(([checkName, rawCheckVal]) => {
              const checkVal = (rawCheckVal ?? {}) as { passed?: boolean; reason?: string };
              return (
                <div key={checkName} style={{ padding: '6px 8px', background: 'var(--color-paper)', border: `1px solid ${checkVal.passed ? 'var(--color-rule)' : 'var(--color-loss)'}`, borderRadius: '2px', fontSize: '11px' }}>
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '2px' }}>
                    <span style={{ fontWeight: 700, color: 'var(--color-ink)' }}>{checkName}</span>
                    {checkVal.passed ? (
                      <span style={{ color: 'var(--color-ledger-green)', display: 'flex', alignItems: 'center', gap: '2px' }}><CheckCircle size={12} /> PASS</span>
                    ) : (
                      <span style={{ color: 'var(--color-ledger-red)', display: 'flex', alignItems: 'center', gap: '2px' }}><XCircle size={12} /> FAIL</span>
                    )}
                  </div>
                  <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }} title={checkVal.reason || ''}>
                    {checkVal.reason || ''}
                  </div>
                </div>
              );
            })}
          </div>
        ) : (
          <div style={{ color: 'var(--color-ink-soft)', textAlign: 'center', padding: '16px', fontSize: '12px' }}>
            {scorecardLoading ? 'Evaluating 22-point deterministic rules...' : 'Scorecard unavailable'}
          </div>
        )}
      </div>
    </Card>

    <Card title="PORTFOLIO CORRELATION & COVARIANCE HEATMAP" variant="yellow">
      <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
        {correlation && Array.isArray(correlation.symbols) ? (
          <>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: '11px' }}>
              <span>Portfolio Heat: <strong className="tabular-nums">{correlation.portfolio_heat != null ? correlation.portfolio_heat.toFixed(2) : '—'}</strong></span>
              <Badge variant={correlation.status === 'normal' ? 'profit' : 'warn'} size="sm">
                {(correlation.status || 'unverified').toUpperCase()}
              </Badge>
            </div>

            <div style={{ overflowX: 'auto' }}>
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '11px', textAlign: 'center' }}>
                <thead>
                  <tr>
                    <th style={{ textAlign: 'left', padding: '4px' }}>SYM</th>
                    {correlation.symbols.map((s) => <th key={s} style={{ padding: '4px' }}>{s}</th>)}
                  </tr>
                </thead>
                <tbody>
                  {(correlation.symbols ?? []).map((rSym) => (
                    <tr key={rSym} style={{ borderBottom: '1px solid var(--color-rule)' }}>
                      <td style={{ textAlign: 'left', padding: '4px', fontWeight: 'bold' }}>{rSym}</td>
                      {(correlation.symbols ?? []).map((cSym) => {
                        const val = correlation.matrix?.[rSym]?.[cSym] ?? 0;
                        const isSelf = rSym === cSym;
                        const isHigh = Math.abs(val) >= 0.65;
                        const isMed = Math.abs(val) >= 0.4;
                        const bg = isSelf ? 'transparent' : isHigh ? 'rgba(239, 68, 68, 0.2)' : isMed ? 'rgba(234, 179, 8, 0.15)' : 'transparent';
                        const color = isSelf ? 'var(--color-ink-muted)' : isHigh ? 'var(--color-ledger-red)' : isMed ? 'var(--color-brass)' : 'var(--color-ink)';
                        return (
                          <td key={cSym} style={{ padding: '4px', background: bg, color, fontWeight: isHigh ? 'bold' : 'normal' }}>
                            {isSelf ? '1.0' : Number(val).toFixed(2)}
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {Array.isArray(correlation.correlated_pairs) && correlation.correlated_pairs.length > 0 && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '4px', fontSize: '11px' }}>
                <span style={{ fontWeight: 'bold', color: 'var(--color-brass)' }}>CORRELATED RISK PAIRS</span>
                {correlation.correlated_pairs.slice(0, 3).map((rawCp, idx) => {
                  const cp = rawCp as { pair?: string; correlation?: number };
                  return (
                    <div key={idx} style={{ display: 'flex', justifyContent: 'space-between', padding: '2px 4px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', borderRadius: '2px' }}>
                      <span>{cp.pair ?? '—'}</span>
                      <span className="tabular-nums" style={{ color: 'var(--color-ledger-red)', fontWeight: 'bold' }}>r = {Number(cp.correlation ?? 0).toFixed(2)}</span>
                    </div>
                  );
                })}
              </div>
            )}
          </>
        ) : (
          <div style={{ color: 'var(--color-ink-soft)', textAlign: 'center', padding: '16px', fontSize: '12px' }}>
            {scorecardLoading ? 'Loading correlation matrix...' : 'Correlation matrix unavailable (UNVERIFIED)'}
          </div>
        )}
      </div>
    </Card>
  </div>
);
