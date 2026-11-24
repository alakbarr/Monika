import React from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import { fmt } from '../../../lib/formatters';
import type { MemorySearchResponse } from '../../../types/openapi';

export const MemorySearchResultsView: React.FC<{ searchResults: MemorySearchResponse }> = ({ searchResults }) => {
  const reflections = searchResults.reflections ?? [];
  const lessons = searchResults.lessons ?? [];

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
      <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)', fontWeight: 700 }}>
        SEARCH RESULTS FOR "{searchResults.query}": {searchResults.total_matches} TOTAL MATCHES
      </div>

      {reflections.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
          <span className="stamp-badge" style={{ width: 'fit-content' }}>
            MATCHING REFLECTIONS ({reflections.length})
          </span>
          {reflections.map((rawR) => {
            const r = rawR as {
              id?: number;
              symbol?: string;
              decision?: string;
              outcome_pnl_usd?: number | null;
              reflection_text?: string;
              specific_lesson?: string;
              next_trade_adjustment?: string;
            };
            return (
              <Card key={`search-ref-${r.id}`} padding="12px 16px" variant="gray">
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '6px' }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                    <Badge variant="active">{r.symbol || '—'}</Badge>
                    <Badge variant={r.decision === 'buy' ? 'active' : 'warn'}>{(r.decision || 'wait').toUpperCase()}</Badge>
                    {r.outcome_pnl_usd != null && (
                      <span style={{ fontWeight: 800, color: r.outcome_pnl_usd >= 0 ? 'var(--color-ledger-green)' : 'var(--color-ledger-red)' }}>
                        {fmt.usd(r.outcome_pnl_usd, true)}
                      </span>
                    )}
                  </div>
                </div>
                <div style={{ fontSize: 'var(--text-body-sm)', color: 'var(--color-ink)', lineHeight: '1.5' }}>
                  {r.reflection_text || r.specific_lesson || 'No detailed text available.'}
                </div>
                {r.next_trade_adjustment && (
                  <div style={{ marginTop: '6px', fontSize: 'var(--text-xs)', color: 'var(--color-brass)' }}>
                    <strong>Rule Adjustment:</strong> {r.next_trade_adjustment}
                  </div>
                )}
              </Card>
            );
          })}
        </div>
      )}

      {lessons.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', marginTop: '10px' }}>
          <span className="stamp-badge" style={{ width: 'fit-content' }}>
            MATCHING CANDIDATE LESSONS ({lessons.length})
          </span>
          {lessons.map((rawL) => {
            const l = rawL as { id?: number; symbol?: string; status?: string; win_rate_delta?: number; lesson_text?: string };
            return (
              <Card key={`search-les-${l.id}`} padding="12px 16px" variant="yellow">
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '6px' }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                    <Badge variant="active">{l.symbol || '—'}</Badge>
                    <Badge variant={l.status === 'promoted' ? 'active' : l.status === 'shadow' ? 'warn' : 'neutral'}>
                      {(l.status || 'shadow').toUpperCase()}
                    </Badge>
                  </div>
                  <span style={{ fontSize: 'var(--text-xs)', fontWeight: 700, color: 'var(--color-ledger-green)' }}>
                    WR Δ: {(Number(l.win_rate_delta ?? 0) * 100).toFixed(1)}%
                  </span>
                </div>
                <div style={{ fontSize: 'var(--text-body-sm)', color: 'var(--color-ink)' }}>{l.lesson_text}</div>
              </Card>
            );
          })}
        </div>
      )}

      {searchResults.total_matches === 0 && (
        <Card padding="32px" variant="gray">
          <div style={{ textAlign: 'center', color: 'var(--color-ink-soft)' }}>No memory entries matched the search query.</div>
        </Card>
      )}
    </div>
  );
};
