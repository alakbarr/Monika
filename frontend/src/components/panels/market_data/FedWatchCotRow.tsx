import React from 'react';
import { formatCftcMarket } from '../../../lib/editorialFormatters';
import type { FedWatchResponse, SentimentCompositeResponse } from '../../../types/openapi';

interface RatioPair {
  long_percent?: number;
  long_pct?: number;
  short_percent?: number;
  short_pct?: number;
}

export const FedWatchDetailCard: React.FC<{ fedwatch: FedWatchResponse | null }> = ({ fedwatch }) => {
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

  return (
    <div className="ws-surface">
      <div className="ws-section-head">
        <span className="ws-section-title">
          CME FedWatch &amp; Central Bank Policy
          {fwItem?.meeting_date && (
            <span className="ws-pill ws-pill--warn" style={{ fontFamily: 'var(--font-mono)' }}>
              {fwItem.meeting_date}
            </span>
          )}
        </span>
        <span className="ws-section-sub">CME FedWatch Tool</span>
      </div>

      <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
        {!fwItem ? (
          <div className="ws-mini-card" style={{ fontSize: '12px', color: 'var(--color-ink-muted)', textAlign: 'center' }}>
            CME FedWatch FOMC rate probability feed not yet synchronized (Fail-Closed).
          </div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: '10px' }}>
              <div className="ws-mini-card">
                <div className="ws-kpi-label">Current Rate Ref</div>
                <div className="ws-kpi-val tabular-nums" style={{ marginTop: '2px' }}>
                  {currentRateRef != null ? `${currentRateRef.toFixed(2)}%` : 'UNVERIFIED'}
                </div>
              </div>
              <div className="ws-mini-card">
                <div className="ws-kpi-label">Most Likely Decision</div>
                <div className="ws-kpi-val" style={{ marginTop: '2px', fontSize: '15px', color: mostLikelyOutcome ? 'var(--color-warn)' : 'var(--color-ink-muted)' }}>
                  {mostLikelyOutcome ?? 'UNVERIFIED'}
                </div>
              </div>
            </div>

            {rateBuckets.length > 0 && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                <span className="ws-kpi-label">Target Rate Probabilities Breakdown</span>
                <div style={{ display: 'grid', gridTemplateColumns: `repeat(${Math.min(rateBuckets.length, 5)}, minmax(0, 1fr))`, gap: '8px' }}>
                  {rateBuckets.slice(0, 5).map((b) => {
                    const isTop = b.prob === maxProb && b.prob > 0;
                    return (
                      <div
                        key={b.bucket}
                        className="ws-mini-card"
                        style={{
                          textAlign: 'center',
                          display: 'flex',
                          flexDirection: 'column',
                          justifyContent: 'space-between',
                          background: isTop ? 'var(--color-warn-bg)' : undefined,
                          borderColor: isTop ? 'var(--color-warn-border)' : undefined,
                        }}
                      >
                        <div style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: isTop ? 'var(--color-warn)' : 'var(--color-ink-muted)' }}>
                          {b.label}
                        </div>
                        <div className="tabular-nums" style={{ fontSize: '15px', fontWeight: 700, fontFamily: 'var(--font-mono)', margin: '4px 0', color: isTop ? 'var(--color-warn)' : 'var(--color-ink)' }}>
                          {b.prob.toFixed(1)}%
                        </div>
                        <div style={{ width: '100%', height: '4px', background: 'var(--color-rule-soft)', borderRadius: '99px', overflow: 'hidden' }}>
                          <div style={{ width: `${Math.min(b.prob, 100)}%`, height: '100%', background: isTop ? 'var(--color-warn)' : 'var(--color-ink-muted)' }} />
                        </div>
                        {b.action && (
                          <div style={{ fontSize: '10.5px', color: 'var(--color-ink-muted)', marginTop: '4px', textTransform: 'uppercase' }}>
                            {b.action}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
          </div>
        )}

        {cbList.length > 0 ? (
          <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', paddingTop: '10px', borderTop: '1px solid var(--color-rule-soft)' }}>
            <span className="ws-kpi-label">Global Central Bank Policy Rates</span>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(100px, 1fr))', gap: '8px', textAlign: 'center' }}>
              {cbList.slice(0, 5).map((cb, idx) => (
                <div key={idx} className="ws-mini-card">
                  <div style={{ fontWeight: 700, fontSize: '11.5px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink)' }}>
                    {cb.bank ?? '—'}
                  </div>
                  <div className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', fontSize: '13.5px', fontWeight: 700, marginTop: '2px' }}>
                    {typeof cb.current_rate === 'number' ? `${cb.current_rate.toFixed(2)}%` : String(cb.current_rate ?? '—')}
                  </div>
                  <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', marginTop: '2px' }}>
                    Cut: {typeof cb.prob_cut === 'number' ? `${cb.prob_cut.toFixed(0)}%` : '—'}
                  </div>
                </div>
              ))}
            </div>
          </div>
        ) : (
          <div className="ws-mini-card" style={{ fontSize: '12px', color: 'var(--color-ink-muted)', textAlign: 'center' }}>
            Central Bank policy rate table awaiting scraper snapshot.
          </div>
        )}
      </div>
    </div>
  );
};

function crowdPill(longPct: number): { label: string; cls: string } {
  if (longPct >= 75) return { label: 'CROWD LONG', cls: 'ws-pill ws-pill--loss' };
  if (longPct <= 25) return { label: 'CROWD SHORT', cls: 'ws-pill ws-pill--gain' };
  return { label: 'BALANCED', cls: 'ws-pill' };
}

export const RetailCotCard: React.FC<{ sentimentComp: SentimentCompositeResponse | null }> = ({ sentimentComp }) => {
  const cryptoObj = sentimentComp?.crypto as { ratios?: Record<string, RatioPair> } | undefined;
  const fxssiObj = sentimentComp?.forex_fxssi as { ratios?: Record<string, RatioPair>; EURUSD?: RatioPair } | undefined;
  const myfxObj = sentimentComp?.forex_myfxbook as { ratios?: Record<string, RatioPair> } | undefined;
  const btcLong = cryptoObj?.ratios?.BTCUSDT?.long_percent ?? cryptoObj?.ratios?.BTCUSDT?.long_pct;
  const btcShort = cryptoObj?.ratios?.BTCUSDT?.short_percent ?? cryptoObj?.ratios?.BTCUSDT?.short_pct;
  const eurusdLong = fxssiObj?.ratios?.EURUSD?.long_percent ?? fxssiObj?.EURUSD?.long_percent ?? fxssiObj?.EURUSD?.long_pct ?? myfxObj?.ratios?.EURUSD?.long_percent;
  const eurusdShort = fxssiObj?.ratios?.EURUSD?.short_percent ?? fxssiObj?.EURUSD?.short_percent ?? fxssiObj?.EURUSD?.short_pct ?? myfxObj?.ratios?.EURUSD?.short_percent;

  return (
    <div className="ws-surface">
      <div className="ws-section-head">
        <span className="ws-section-title">Retail Crowd &amp; Smart Money (COT)</span>
        <span className="ws-section-sub">Contrarian &gt;75% lens</span>
      </div>

      <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(185px, 1fr))', gap: '10px' }}>
          <div className="ws-mini-card" style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '6px' }}>
              <strong style={{ fontSize: '12px' }}>Crypto (Binance)</strong>
              {btcLong != null && <span className={crowdPill(btcLong).cls}>{crowdPill(btcLong).label}</span>}
            </div>
            {btcLong != null ? (
              <>
                <div className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 700 }}>
                  <span style={{ color: 'var(--color-gain)' }}>{btcLong.toFixed(1)}% Long</span>
                  {btcShort != null && <span style={{ color: 'var(--color-loss)', marginLeft: '6px' }}>/ {btcShort.toFixed(1)}% Short</span>}
                </div>
                <div style={{ display: 'flex', height: '5px', borderRadius: '99px', overflow: 'hidden', background: 'var(--color-rule-soft)' }}>
                  <div style={{ width: `${Math.min(100, Math.max(0, btcLong))}%`, background: 'var(--color-gain)' }} />
                  <div style={{ flex: 1, background: 'var(--color-loss)' }} />
                </div>
              </>
            ) : (
              <span style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)' }}>Feed synchronizing...</span>
            )}
          </div>

          <div className="ws-mini-card" style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '6px' }}>
              <strong style={{ fontSize: '12px' }}>Forex (FXSSI)</strong>
              {eurusdLong != null && <span className={crowdPill(eurusdLong).cls}>{crowdPill(eurusdLong).label}</span>}
            </div>
            {eurusdLong != null ? (
              <>
                <div className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 700 }}>
                  <span style={{ color: 'var(--color-gain)' }}>{eurusdLong.toFixed(1)}% Long</span>
                  {eurusdShort != null && <span style={{ color: 'var(--color-loss)', marginLeft: '6px' }}>/ {eurusdShort.toFixed(1)}% Short</span>}
                </div>
                <div style={{ display: 'flex', height: '5px', borderRadius: '99px', overflow: 'hidden', background: 'var(--color-rule-soft)' }}>
                  <div style={{ width: `${Math.min(100, Math.max(0, eurusdLong))}%`, background: 'var(--color-gain)' }} />
                  <div style={{ flex: 1, background: 'var(--color-loss)' }} />
                </div>
              </>
            ) : (
              <span style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)' }}>Feed synchronizing...</span>
            )}
          </div>
        </div>

        <div className="ws-mini-card" style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
          <span className="ws-kpi-label">CFTC Institutional Net Positioning</span>
          {sentimentComp?.institutional_cot && sentimentComp.institutional_cot.length > 0 ? (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
              {sentimentComp.institutional_cot.slice(0, 4).map((cot, idx) => {
                const netPos = cot.net_position ?? 0;
                const market = formatCftcMarket(cot.market_code);
                return (
                  <div key={idx} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: '12px' }}>
                    <span style={{ color: 'var(--color-ink-secondary)' }}>
                      {market.name}{' '}
                      <span style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                        ({market.code})
                      </span>
                    </span>
                    <span className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', color: netPos >= 0 ? 'var(--color-gain)' : 'var(--color-loss)', fontWeight: 700 }}>
                      {netPos >= 0 ? '+' : ''}{netPos.toLocaleString('en-US')}
                    </span>
                  </div>
                );
              })}
            </div>
          ) : (
            <div style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)' }}>
              CFTC institutional positioning feed awaiting synchronization.
            </div>
          )}
        </div>
      </div>
    </div>
  );
};

interface FedWatchCotRowProps {
  fedwatch: FedWatchResponse | null;
  sentimentComp: SentimentCompositeResponse | null;
}

export const FedWatchCotRow: React.FC<FedWatchCotRowProps> = ({ fedwatch, sentimentComp }) => (
  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(340px, 1fr))', gap: '16px' }}>
    <FedWatchDetailCard fedwatch={fedwatch} />
    <RetailCotCard sentimentComp={sentimentComp} />
  </div>
);
