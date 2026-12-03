import React, { useCallback, useEffect, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { api } from '../../../lib/api';
import type {
  AggregatedSentimentResponse,
  FearGreedResponse,
  SentimentCompositeResponse,
} from '../../../types/openapi';
import { Badge } from '../../ui/Badge';
import { Card } from '../../ui/Card';
import { FedWatchCotRow } from '../market_data/FedWatchCotRow';
import { SentimentYieldsRow } from '../market_data/SentimentYieldsRow';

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

  const currencyRows = newsSentiment?.currencies ? Object.entries(newsSentiment.currencies) : [];

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
      <Card title={`24H AGGREGATED NEWS SENTIMENT (${newsSentiment?.total_articles ?? 0} ARTICLES)`} variant="coral">
        <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
          <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
            <button type="button" className="editorial-btn" onClick={() => void loadSentiment()} disabled={loading}>
              <RefreshCw size={12} /> {loading ? 'SYNCING...' : 'REFRESH'}
            </button>
          </div>

          {currencyRows.length === 0 ? (
            <div style={{ padding: '16px', textAlign: 'center', color: 'var(--color-ink-muted)', fontSize: '12px' }}>
              — No 24-hour currency sentiment articles recorded yet —
            </div>
          ) : (
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(180px, 1fr))', gap: '10px' }}>
              {currencyRows.map(([cur, counts]) => {
                const bull = counts.bullish ?? 0;
                const bear = counts.bearish ?? 0;
                const neu = counts.neutral ?? 0;
                const netVariant = bull > bear ? 'profit' : bear > bull ? 'loss' : 'neutral';
                return (
                  <div key={cur} style={{ padding: '10px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', display: 'flex', flexDirection: 'column', gap: '6px' }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                      <strong style={{ fontFamily: 'var(--font-mono)' }}>{cur}</strong>
                      <Badge variant={netVariant} size="sm">
                        {bull > bear ? 'BULLISH' : bear > bull ? 'BEARISH' : 'BALANCED'}
                      </Badge>
                    </div>
                    <div className="tabular-nums" style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-soft)' }}>
                      +{bull} Bull · -{bear} Bear · {neu} Neutral
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </Card>

      <SentimentYieldsRow fearGreed={fearGreed} yields={null} />
      <FedWatchCotRow fedwatch={null} sentimentComp={sentimentComp} />
    </div>
  );
};
