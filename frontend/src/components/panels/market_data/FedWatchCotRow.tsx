import React from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import type { FedWatchResponse, SentimentCompositeResponse } from '../../../types/openapi';

interface RatioPair {
  long_percent?: number;
  long_pct?: number;
  short_percent?: number;
  short_pct?: number;
}

interface FedWatchCotRowProps {
  fedwatch: FedWatchResponse | null;
  sentimentComp: SentimentCompositeResponse | null;
}

export const FedWatchCotRow: React.FC<FedWatchCotRowProps> = ({ fedwatch, sentimentComp }) => {
  const fwItem = fedwatch?.fedwatch?.[0] as { probabilities?: Record<string, unknown>; meeting_date?: string } | undefined;
  const fwRaw = (fwItem?.probabilities || {}) as {
    current_rate_ref?: number;
    most_likely?: string;
    probabilities?: Record<string, unknown>;
    [key: string]: unknown;
  };
  const cbList = (fedwatch?.central_banks || []) as Array<{ bank?: string; current_rate?: number | string; prob_cut?: number }>;
  const fedCBRate = cbList.find((cb) => cb.bank?.toUpperCase() === 'FED')?.current_rate;

  let currentRateRef = typeof fwRaw.current_rate_ref === 'number' && fwRaw.current_rate_ref > 0 ? fwRaw.current_rate_ref : null;
  if (currentRateRef != null && currentRateRef < 1.0) currentRateRef = currentRateRef * 100;
  if (currentRateRef == null && typeof fedCBRate === 'number' && fedCBRate > 0) currentRateRef = fedCBRate;

  const mostLikelyOutcome = fwRaw.most_likely ? String(fwRaw.most_likely) : null;
  const rawProbsMap: Record<string, unknown> =
    fwRaw.probabilities && typeof fwRaw.probabilities === 'object' ? fwRaw.probabilities : fwRaw;

  const rateBuckets: Array<{ bucket: string; label: string; prob: number; action?: string }> = [];
  Object.entries(rawProbsMap).forEach(([k, v]) => {
    if (k === 'current_rate_ref' || k === 'most_likely' || k === 'probabilities') return;
    let prob = 0;
    let action: string | undefined;
    if (typeof v === 'number') {
      prob = v;
    } else if (v && typeof v === 'object') {
      const vObj = v as { probability?: number; action?: string };
      if (typeof vObj.probability === 'number') prob = vObj.probability;
      if (typeof vObj.action === 'string') action = vObj.action;
    }
    let label = k.replace(/_/g, ' ');
    const match = k.match(/^(\d{3,4})-(\d{3,4})$/);
    if (match) {
      label = `${(parseInt(match[1], 10) / 100).toFixed(2)}% – ${(parseInt(match[2], 10) / 100).toFixed(2)}%`;
    }
    rateBuckets.push({ bucket: k, label, prob, action });
  });
  const maxProb = rateBuckets.length > 0 ? Math.max(...rateBuckets.map((b) => b.prob)) : 0;

  const cryptoObj = sentimentComp?.crypto as { ratios?: Record<string, RatioPair> } | undefined;
  const fxssiObj = sentimentComp?.forex_fxssi as { ratios?: Record<string, RatioPair>; EURUSD?: RatioPair } | undefined;
  const myfxObj = sentimentComp?.forex_myfxbook as { ratios?: Record<string, RatioPair> } | undefined;
  const btcLong = cryptoObj?.ratios?.BTCUSDT?.long_percent ?? cryptoObj?.ratios?.BTCUSDT?.long_pct;
  const btcShort = cryptoObj?.ratios?.BTCUSDT?.short_percent ?? cryptoObj?.ratios?.BTCUSDT?.short_pct;
  const eurusdLong = fxssiObj?.ratios?.EURUSD?.long_percent ?? fxssiObj?.EURUSD?.long_percent ?? fxssiObj?.EURUSD?.long_pct ?? myfxObj?.ratios?.EURUSD?.long_percent;
  const eurusdShort = fxssiObj?.ratios?.EURUSD?.short_percent ?? fxssiObj?.EURUSD?.short_percent ?? fxssiObj?.EURUSD?.short_pct ?? myfxObj?.ratios?.EURUSD?.short_percent;

  return (
    <div style={{ display: 'grid', gridTemplateColumns: '1.2fr 1fr', gap: '20px' }}>
      <Card title="CME FEDWATCH & CENTRAL BANK POLICY EXPECTATIONS" variant="green">
        <div style={{ display: 'flex', flexDirection: 'column', gap: '14px', fontSize: '12px' }}>
          {!fwItem ? (
            <div style={{ background: 'var(--color-paper)', padding: '14px', borderRadius: 'var(--radius-xs)', border: '1px solid var(--color-rule)', fontSize: '11px', color: 'var(--color-ink-muted)', textAlign: 'center' }}>
              CME FedWatch FOMC rate probability feed not yet synchronized (Fail-Closed).
            </div>
          ) : (
            <div style={{ background: 'var(--color-paper)', padding: '12px', borderRadius: '2px', border: '1px solid var(--color-rule)' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '10px' }}>
                <div>
                  <span style={{ fontSize: '11px', color: 'var(--color-ink-soft)', textTransform: 'uppercase', fontWeight: 700 }}>Next FOMC Meeting:</span>
                  <span style={{ fontWeight: 800, color: 'var(--color-brass)', marginLeft: '6px', fontSize: '13px' }}>{fwItem.meeting_date}</span>
                </div>
                <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>CME FedWatch Tool</span>
              </div>

              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1.5fr', gap: '10px', marginBottom: '12px' }}>
                <div style={{ background: 'var(--color-surface)', padding: '8px 10px', borderRadius: '2px', border: '1px solid var(--color-rule)' }}>
                  <div style={{ fontSize: '10px', color: 'var(--color-ink-soft)', textTransform: 'uppercase', fontWeight: 700 }}>Current Rate Ref</div>
                  <div className="tabular-nums" style={{ fontSize: '16px', fontWeight: 900, fontFamily: 'var(--font-mono)', marginTop: '2px', color: 'var(--color-ink)' }}>
                    {currentRateRef != null ? `${currentRateRef.toFixed(2)}%` : 'UNVERIFIED'}
                  </div>
                </div>
                <div style={{ background: 'var(--color-surface)', padding: '8px 10px', borderRadius: '2px', border: '1px solid var(--color-rule)' }}>
                  <div style={{ fontSize: '10px', color: 'var(--color-ink-soft)', textTransform: 'uppercase', fontWeight: 700 }}>Most Likely Decision</div>
                  <div style={{ fontSize: '13px', fontWeight: 800, marginTop: '4px', color: mostLikelyOutcome ? 'var(--color-warn)' : 'var(--color-ink-muted)' }}>
                    {mostLikelyOutcome ?? 'UNVERIFIED'}
                  </div>
                </div>
              </div>

              {rateBuckets.length > 0 && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
                  <div style={{ fontSize: '10px', fontWeight: 800, color: 'var(--color-ink-soft)', textTransform: 'uppercase', letterSpacing: '0.04em' }}>
                    Target Rate Probabilities Breakdown
                  </div>
                  <div style={{ display: 'grid', gridTemplateColumns: `repeat(${Math.min(rateBuckets.length, 5)}, 1fr)`, gap: '6px' }}>
                    {rateBuckets.slice(0, 5).map((b) => {
                      const isTop = b.prob === maxProb && b.prob > 0;
                      return (
                        <div key={b.bucket} style={{ background: isTop ? 'rgba(232, 185, 74, 0.12)' : 'var(--color-surface)', border: isTop ? '1px solid var(--color-brass)' : '1px solid var(--color-rule)', padding: '6px 8px', borderRadius: '2px', textAlign: 'center', display: 'flex', flexDirection: 'column', justifyContent: 'space-between' }}>
                          <div style={{ fontSize: '10px', fontWeight: 700, color: isTop ? 'var(--color-brass)' : 'var(--color-ink-soft)' }}>{b.label}</div>
                          <div className="tabular-nums" style={{ fontSize: '14px', fontWeight: 900, fontFamily: 'var(--font-mono)', margin: '3px 0', color: isTop ? 'var(--color-win-yellow)' : 'var(--color-ink)' }}>
                            {b.prob.toFixed(1)}%
                          </div>
                          <div style={{ width: '100%', height: '3px', background: 'var(--color-rule)', borderRadius: '2px', overflow: 'hidden' }}>
                            <div style={{ width: `${Math.min(b.prob, 100)}%`, height: '100%', background: isTop ? 'var(--color-brass)' : 'var(--color-ink-muted)' }} />
                          </div>
                          {b.action && <div style={{ fontSize: '9px', color: 'var(--color-ink-muted)', marginTop: '4px', textTransform: 'uppercase' }}>{b.action}</div>}
                        </div>
                      );
                    })}
                  </div>
                </div>
              )}
            </div>
          )}

          {cbList.length > 0 ? (
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(5, 1fr)', gap: '6px', textAlign: 'center' }}>
              {cbList.slice(0, 5).map((cb, idx) => (
                <div key={idx} style={{ background: 'var(--color-paper)', padding: '6px', border: '1px solid var(--color-rule)', borderRadius: '2px' }}>
                  <div style={{ fontWeight: 800, fontSize: '11px', color: 'var(--color-ink)' }}>{cb.bank ?? '—'}</div>
                  <div style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 700, marginTop: '2px' }}>
                    {typeof cb.current_rate === 'number' ? `${cb.current_rate.toFixed(2)}%` : String(cb.current_rate ?? '—')}
                  </div>
                  <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)', marginTop: '2px' }}>
                    Cut: {typeof cb.prob_cut === 'number' ? `${cb.prob_cut.toFixed(0)}%` : '—'}
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <div style={{ background: 'var(--color-paper)', padding: '10px', borderRadius: 'var(--radius-xs)', border: '1px solid var(--color-rule)', fontSize: '11px', color: 'var(--color-ink-muted)', textAlign: 'center' }}>
              Central Bank policy rate table awaiting scraper snapshot.
            </div>
          )}
        </div>
      </Card>

      <Card title="RETAIL VS SMART MONEY (COT) POSITIONING" variant="yellow">
        <div style={{ display: 'flex', flexDirection: 'column', gap: '10px', fontSize: '11px' }}>
          <div style={{ background: 'var(--color-paper)', padding: '8px 10px', borderRadius: '2px', border: '1px solid var(--color-rule)' }}>
            <div style={{ fontWeight: 800, color: 'var(--color-ink)', marginBottom: '6px', textTransform: 'uppercase', fontSize: '11px' }}>
              Retail Crowd Positioning (Contrarian Lens)
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '8px' }}>
              <div style={{ background: 'var(--color-surface)', padding: '6px 8px', borderRadius: '2px', border: '1px solid var(--color-rule)' }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <span style={{ fontWeight: 700, color: 'var(--color-ink)' }}>Crypto (Binance):</span>
                  {btcLong != null && (
                    <Badge variant={btcLong >= 75 ? 'error' : btcLong <= 25 ? 'profit' : 'neutral'} size="sm">
                      {btcLong >= 75 ? 'CROWD LONG' : btcLong <= 25 ? 'CROWD SHORT' : 'BALANCED'}
                    </Badge>
                  )}
                </div>
                <div className="tabular-nums" style={{ fontSize: '12px', fontWeight: 800, marginTop: '3px', color: 'var(--color-ink)' }}>
                  {btcLong != null ? (
                    <>
                      <span style={{ color: 'var(--color-profit)' }}>{btcLong.toFixed(1)}% Long</span>
                      {btcShort != null && <span style={{ color: 'var(--color-loss)', marginLeft: '6px' }}>/ {btcShort.toFixed(1)}% Short</span>}
                    </>
                  ) : (
                    <span style={{ color: 'var(--color-ink-muted)' }}>— (FEED SYNCHRONIZING)</span>
                  )}
                </div>
              </div>

              <div style={{ background: 'var(--color-surface)', padding: '6px 8px', borderRadius: '2px', border: '1px solid var(--color-rule)' }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <span style={{ fontWeight: 700, color: 'var(--color-ink)' }}>Forex (FXSSI):</span>
                  {eurusdLong != null && (
                    <Badge variant={eurusdLong >= 75 ? 'error' : eurusdLong <= 25 ? 'profit' : 'neutral'} size="sm">
                      {eurusdLong >= 75 ? 'CROWD LONG' : eurusdLong <= 25 ? 'CROWD SHORT' : 'BALANCED'}
                    </Badge>
                  )}
                </div>
                <div className="tabular-nums" style={{ fontSize: '12px', fontWeight: 800, marginTop: '3px', color: 'var(--color-ink)' }}>
                  {eurusdLong != null ? (
                    <>
                      <span style={{ color: 'var(--color-profit)' }}>{eurusdLong.toFixed(1)}% Long</span>
                      {eurusdShort != null && <span style={{ color: 'var(--color-loss)', marginLeft: '6px' }}>/ {eurusdShort.toFixed(1)}% Short</span>}
                    </>
                  ) : (
                    <span style={{ color: 'var(--color-ink-muted)' }}>— (FEED SYNCHRONIZING)</span>
                  )}
                </div>
              </div>
            </div>
          </div>

          <div style={{ background: 'var(--color-paper)', padding: '8px 10px', borderRadius: '2px', border: '1px solid var(--color-rule)' }}>
            <div style={{ fontWeight: 800, color: 'var(--color-brass)', marginBottom: '4px', textTransform: 'uppercase', fontSize: '11px' }}>
              CFTC Institutional Net Positioning
            </div>
            {sentimentComp?.institutional_cot && sentimentComp.institutional_cot.length > 0 ? (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '3px' }}>
                {sentimentComp.institutional_cot.slice(0, 3).map((cot, idx) => {
                  const netPos = cot.net_position ?? 0;
                  return (
                    <div key={idx} style={{ display: 'flex', justifyContent: 'space-between', fontFamily: 'var(--font-mono)', fontSize: '11px' }}>
                      <span style={{ color: 'var(--color-ink-soft)' }}>Market {cot.market_code.replace(/_/g, ' ')}:</span>
                      <span style={{ color: netPos >= 0 ? 'var(--color-profit)' : 'var(--color-loss)', fontWeight: 700 }}>
                        {netPos >= 0 ? '+' : ''}{netPos.toLocaleString()} contracts
                      </span>
                    </div>
                  );
                })}
              </div>
            ) : (
              <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                UNVERIFIED — CFTC institutional positioning feed not yet synchronized.
              </div>
            )}
          </div>

          <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontStyle: 'italic' }}>
            Contrarian rule: Extreme retail crowding (&gt;75%) triggers counter-trend screening.
          </div>
        </div>
      </Card>
    </div>
  );
};
