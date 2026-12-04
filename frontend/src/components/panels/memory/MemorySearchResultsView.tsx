import React from 'react';
import { fmt } from '../../../lib/formatters';
import type { MemorySearchResponse } from '../../../types/openapi';

export const MemorySearchResultsView: React.FC<{ searchResults: MemorySearchResponse }> = ({ searchResults }) => {
  const reflections = searchResults.reflections ?? [];
  const lessons = searchResults.lessons ?? [];

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
      <div style={{ fontSize: '12px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
        Search results for "{searchResults.query}" · {searchResults.total_matches} matches
      </div>

      {reflections.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
          <span className="ws-pill" style={{ width: 'fit-content' }}>
            Matching Reflections ({reflections.length})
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
              <div
                key={`search-ref-${r.id}`}
                className="ws-surface"
                style={{ padding: '13px 16px', display: 'flex', flexDirection: 'column', gap: '6px' }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
                  <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '12.5px' }}>{r.symbol || '—'}</strong>
                  <span className={`ws-pill ${r.decision === 'buy' ? 'ws-pill--gain' : 'ws-pill--warn'}`}>
                    {(r.decision || 'wait').toUpperCase()}
                  </span>
                  {r.outcome_pnl_usd != null && (
                    <span
                      style={{
                        fontFamily: 'var(--font-mono)',
                        fontWeight: 600,
                        fontSize: '12px',
                        color: r.outcome_pnl_usd >= 0 ? 'var(--color-gain)' : 'var(--color-loss)',
                      }}
                    >
                      {fmt.usd(r.outcome_pnl_usd, true)}
                    </span>
                  )}
                </div>
                <div style={{ fontSize: '13px', color: 'var(--color-ink)', lineHeight: '1.55' }}>
                  {r.reflection_text || r.specific_lesson || 'No detailed text available.'}
                </div>
                {r.next_trade_adjustment && (
                  <div style={{ fontSize: '12px', color: 'var(--color-ink-secondary)' }}>
                    <strong>Rule Adjustment:</strong> {r.next_trade_adjustment}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      {lessons.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', marginTop: '6px' }}>
          <span className="ws-pill" style={{ width: 'fit-content' }}>
            Matching Lessons ({lessons.length})
          </span>
          {lessons.map((rawL) => {
            const l = rawL as {
              id?: number;
              symbol?: string;
              status?: string;
              win_rate_delta?: number;
              lesson_text?: string;
            };
            return (
              <div
                key={`search-les-${l.id}`}
                className="ws-surface"
                style={{ padding: '13px 16px', display: 'flex', flexDirection: 'column', gap: '6px' }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px' }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                    <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '12.5px' }}>{l.symbol || '—'}</strong>
                    <span
                      className={`ws-pill ${
                        l.status === 'promoted'
                          ? 'ws-pill--gain'
                          : l.status === 'shadow'
                            ? 'ws-pill--warn'
                            : ''
                      }`}
                    >
                      {(l.status || 'shadow').toUpperCase()}
                    </span>
                  </div>
                  <span style={{ fontFamily: 'var(--font-mono)', fontSize: '11.5px', fontWeight: 600, color: 'var(--color-gain)' }}>
                    WR Δ {(Number(l.win_rate_delta ?? 0) * 100).toFixed(1)}%
                  </span>
                </div>
                <div style={{ fontSize: '13px', color: 'var(--color-ink)', lineHeight: '1.55' }}>{l.lesson_text}</div>
              </div>
            );
          })}
        </div>
      )}

      {searchResults.total_matches === 0 && (
        <div className="ws-surface" style={{ padding: '32px', textAlign: 'center', color: 'var(--color-ink-muted)', fontSize: '12.5px' }}>
          No memory entries matched the search query.
        </div>
      )}
    </div>
  );
};
