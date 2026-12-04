import React, { useCallback, useEffect, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { api } from '../../../lib/api';
import type {
  AggregatedSentimentResponse,
  FearGreedResponse,
  SentimentCompositeResponse,
} from '../../../types/openapi';
import { RetailCotCard } from '../market_data/FedWatchCotRow';
import { FearGreedCard } from '../market_data/SentimentYieldsRow';

const INVALID_CURRENCY_KEYS = new Set(['NON', 'NONE', 'N/A', 'NULL', '']);

export const SentimentWorkspace: React.FC = () => {
  const [newsSentiment, setNewsSentiment] = useState<AggregatedSentimentResponse | null>(null);
  const [fearGreed, setFearGreed] = useState<FearGreedResponse | null>(null);
  const [sentimentComp, setSentimentComp] = useState<SentimentCompositeResponse | null>(null);
  const [loading, setLoading] = useState(true);

  const loadSentiment = useCallback(async () => {
    setLoading(true);
    try {
      const [nsRes, fgRes, scRes] = await Promise.allSettled([
        api.newsSentiment(),
        api.marketFearGreed(),
        api.marketSentimentComposite(),
      ]);
      if (nsRes.status === 'fulfilled') setNewsSentiment(nsRes.value);
      if (fgRes.status === 'fulfilled') setFearGreed(fgRes.value);
      if (scRes.status === 'fulfilled') setSentimentComp(scRes.value);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadSentiment();
  }, [loadSentiment]);

  const currencyRows = newsSentiment?.currencies
    ? Object.entries(newsSentiment.currencies).filter(([cur]) => !INVALID_CURRENCY_KEYS.has(cur.trim().toUpperCase()))
    : [];

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <div className="ws-toolbar">
        <span className="ws-section-title">Market Sentiment &amp; Contrarian Positioning</span>
        <button
          type="button"
          className="ws-icon-btn monika-tooltip"
          aria-label="Refresh Sentiment"
          data-tooltip={loading ? 'Syncing...' : 'Refresh Sentiment'}
          onClick={() => void loadSentiment()}
          disabled={loading}
        >
          <RefreshCw size={13} className={loading ? 'spin-anim' : ''} />
        </button>
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(340px, 1fr))', gap: '16px' }}>
        <FearGreedCard fearGreed={fearGreed} />
        <RetailCotCard sentimentComp={sentimentComp} />
      </div>

      <div className="ws-surface">
        <div className="ws-section-head">
          <span className="ws-section-title">24h Aggregated News Sentiment</span>
          <span className="ws-section-sub tabular-nums" style={{ fontFamily: 'var(--font-mono)' }}>
            {newsSentiment?.total_articles ?? 0} articles scored
          </span>
        </div>
        <div className="ws-section-body">
          {currencyRows.length === 0 ? (
            <div style={{ padding: '16px', textAlign: 'center', color: 'var(--color-ink-muted)', fontSize: '12.5px' }}>
              No 24-hour currency sentiment articles recorded yet.
            </div>
          ) : (
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(185px, 1fr))', gap: '10px' }}>
              {currencyRows.map(([cur, counts]) => {
                const bull = counts.bullish ?? 0;
                const bear = counts.bearish ?? 0;
                const neu = counts.neutral ?? 0;
                const pillClass = bull > bear ? 'ws-pill ws-pill--gain' : bear > bull ? 'ws-pill ws-pill--loss' : 'ws-pill';
                return (
                  <div key={cur} className="ws-mini-card" style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                      <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '13px' }}>{cur}</strong>
                      <span className={pillClass}>
                        {bull > bear ? 'BULLISH' : bear > bull ? 'BEARISH' : 'BALANCED'}
                      </span>
                    </div>
                    <div className="tabular-nums" style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                      +{bull} Bull · -{bear} Bear · {neu} Neu
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
