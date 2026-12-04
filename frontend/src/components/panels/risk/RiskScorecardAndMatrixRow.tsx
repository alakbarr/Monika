import React from 'react';
import { Badge } from '../../ui/Badge';
import { CheckCircle, XCircle } from 'lucide-react';
import type { CorrelationMatrixResponse, RiskScorecardResponse } from '../../../types/openapi';

interface RiskScorecardAndMatrixRowProps {
  scorecardSymbol: string;
  setScorecardSymbol: (s: string) => void;
  scorecard: RiskScorecardResponse | null;
  correlation: CorrelationMatrixResponse | null;
  scorecardLoading: boolean;
  activeSymbols?: string[];
}

export const RiskScorecardAndMatrixRow: React.FC<RiskScorecardAndMatrixRowProps> = ({
  scorecardSymbol,
  setScorecardSymbol,
  scorecard,
  correlation,
  scorecardLoading,
  activeSymbols = [],
}) => {
  const dynamicChoices = Array.from(
    new Set(
      [
        ...activeSymbols,
        ...(correlation?.symbols ?? []),
        ...(scorecard?.symbol ? [scorecard.symbol] : []),
        ...(scorecardSymbol ? [scorecardSymbol] : []),
      ].filter(Boolean)
    )
  );
  const symbolChoices =
    dynamicChoices.length > 0 ? dynamicChoices : ['EURUSD', 'GBPUSD', 'USDJPY', 'XAUUSD', 'BTCUSD'];

  const checkEntries = scorecard?.checks
    ? Object.entries(scorecard.checks)
        .map(([checkName, rawCheckVal]) => {
          const checkVal = (rawCheckVal ?? {}) as { passed?: boolean; reason?: string };
          return {
            checkName,
            passed: Boolean(checkVal.passed),
            reason: checkVal.reason || '',
          };
        })
        .sort((a, b) => Number(a.passed) - Number(b.passed))
    : null;

  return (
    <div className="ws-sys-2col--wide-left">
      <section className="ws-surface">
        <div className="ws-section-head">
          <span className="ws-section-title">
            {scorecard?.total_checks ?? 22}-POINT DETERMINISTIC RISK GATE SCORECARD
            {scorecardSymbol ? ` · ${scorecardSymbol}` : ''}
          </span>
          {scorecard && (
            <div className="ws-toolbar-group">
              <span style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
                Pass Rate:{' '}
                <strong style={{ color: 'var(--color-ink)' }}>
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

        <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
          <div className="ws-toolbar-group">
            <span style={{ fontSize: '11px', fontWeight: 600, color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>SYMBOL:</span>
            {symbolChoices.map((s) => (
              <button
                key={s}
                type="button"
                className={`ws-chip ${scorecardSymbol === s ? 'ws-chip--active' : ''}`}
                onClick={() => setScorecardSymbol(s)}
              >
                {s}
              </button>
            ))}
          </div>

          {checkEntries ? (
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(230px, 1fr))', gap: '8px', maxHeight: '360px', overflowY: 'auto', paddingRight: '2px' }}>
              {checkEntries.map(({ checkName, passed, reason }) => (
                <div
                  key={checkName}
                  style={{
                    padding: '8px 10px',
                    background: passed ? 'var(--color-well)' : 'var(--color-loss-bg)',
                    border: `1px solid ${passed ? 'var(--color-rule-soft)' : 'var(--color-loss-border)'}`,
                    borderRadius: '8px',
                    fontSize: '11.5px',
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '2px', gap: '6px' }}>
                    <span style={{ fontWeight: 600, fontFamily: 'var(--font-mono)', color: 'var(--color-ink)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {checkName}
                    </span>
                    {passed ? (
                      <span style={{ color: 'var(--color-gain)', display: 'inline-flex', alignItems: 'center', gap: '3px', fontWeight: 600, fontSize: '11px', flexShrink: 0 }}>
                        <CheckCircle size={12} /> PASS
                      </span>
                    ) : (
                      <span style={{ color: 'var(--color-loss)', display: 'inline-flex', alignItems: 'center', gap: '3px', fontWeight: 700, fontSize: '11px', flexShrink: 0 }}>
                        <XCircle size={12} /> FAIL
                      </span>
                    )}
                  </div>
                  <div
                    style={{
                      fontSize: '11px',
                      color: passed ? 'var(--color-ink-muted)' : 'var(--color-loss)',
                      fontFamily: 'var(--font-mono)',
                      whiteSpace: 'nowrap',
                      overflow: 'hidden',
                      textOverflow: 'ellipsis',
                    }}
                    title={reason}
                  >
                    {reason}
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <div style={{ color: 'var(--color-ink-muted)', textAlign: 'center', padding: '18px', fontSize: '12px' }}>
              {scorecardLoading ? 'Evaluating 22-point deterministic rules...' : 'Scorecard unavailable'}
            </div>
          )}
        </div>
      </section>

      <section className="ws-surface">
        <div className="ws-section-head">
          <span className="ws-section-title">PORTFOLIO CORRELATION &amp; COVARIANCE HEATMAP</span>
          {correlation && (
            <Badge variant={correlation.status === 'normal' ? 'profit' : 'warn'} size="sm">
              {(correlation.status || 'unverified').toUpperCase()}
            </Badge>
          )}
        </div>
        <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
          {correlation && Array.isArray(correlation.symbols) ? (
            <>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: '12px' }}>
                <span style={{ color: 'var(--color-ink-muted)' }}>
                  Portfolio Heat:{' '}
                  <strong className="tabular-nums" style={{ color: 'var(--color-ink)', fontFamily: 'var(--font-mono)' }}>
                    {correlation.portfolio_heat != null ? correlation.portfolio_heat.toFixed(2) : '—'}
                  </strong>
                </span>
              </div>

              <div style={{ overflowX: 'auto', border: '1px solid var(--color-rule-soft)', borderRadius: '8px' }}>
                <table className="ws-clean-table" style={{ fontSize: '11px', textAlign: 'center' }}>
                  <thead>
                    <tr>
                      <th style={{ textAlign: 'left', padding: '7px 8px' }}>SYM</th>
                      {correlation.symbols.map((s) => (
                        <th key={s} style={{ padding: '7px 6px' }}>{s}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {correlation.symbols.map((rSym, _rIdx, corrSymbols) => (
                      <tr key={rSym}>
                        <td style={{ textAlign: 'left', padding: '7px 8px', fontWeight: 700, fontFamily: 'var(--font-mono)' }}>{rSym}</td>
                        {corrSymbols.map((cSym) => {
                          const val = correlation.matrix?.[rSym]?.[cSym] ?? 0;
                          const isSelf = rSym === cSym;
                          const isHigh = Math.abs(val) >= 0.65;
                          const isMed = Math.abs(val) >= 0.4;
                          const bg = isSelf ? 'transparent' : isHigh ? 'var(--color-loss-bg)' : isMed ? 'var(--color-warn-bg)' : 'transparent';
                          const color = isSelf ? 'var(--color-ink-muted)' : isHigh ? 'var(--color-loss)' : isMed ? 'var(--color-warn)' : 'var(--color-ink)';
                          return (
                            <td
                              key={cSym}
                              className="tabular-nums"
                              style={{ padding: '7px 6px', background: bg, color, fontFamily: 'var(--font-mono)', fontWeight: isHigh ? 700 : 500 }}
                            >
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
                <div style={{ display: 'flex', flexDirection: 'column', gap: '6px', fontSize: '11.5px' }}>
                  <span style={{ fontWeight: 600, fontSize: '11px', color: 'var(--color-warn)', fontFamily: 'var(--font-mono)' }}>
                    CORRELATED RISK PAIRS
                  </span>
                  {correlation.correlated_pairs.slice(0, 3).map((rawCp, idx) => {
                    const cp = rawCp as { pair?: string; correlation?: number };
                    return (
                      <div
                        key={idx}
                        className="ws-mini-card"
                        style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '7px 10px' }}
                      >
                        <span style={{ fontFamily: 'var(--font-mono)', fontWeight: 600 }}>{cp.pair ?? '—'}</span>
                        <span className="tabular-nums" style={{ color: 'var(--color-loss)', fontFamily: 'var(--font-mono)', fontWeight: 700 }}>
                          r = {Number(cp.correlation ?? 0).toFixed(2)}
                        </span>
                      </div>
                    );
                  })}
                </div>
              )}
            </>
          ) : (
            <div style={{ color: 'var(--color-ink-muted)', textAlign: 'center', padding: '18px', fontSize: '12px' }}>
              {scorecardLoading ? 'Loading correlation matrix...' : 'Correlation matrix unavailable (UNVERIFIED)'}
            </div>
          )}
        </div>
      </section>
    </div>
  );
};
