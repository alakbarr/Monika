import React from 'react';
import { History, RotateCcw } from 'lucide-react';
import { fmt } from '../../../lib/formatters';
import type { CandidateLessonItem, PlaybookHistoryEntry, PlaybookRuleItem } from '../../../types/openapi';

export const MemoryLessonsView: React.FC<{ lessons: CandidateLessonItem[]; selectedSymbol: string }> = ({
  lessons,
  selectedSymbol,
}) => (
  <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
    {lessons.length === 0 ? (
      <div className="ws-surface" style={{ padding: '36px', textAlign: 'center', color: 'var(--color-ink-muted)', fontSize: '12.5px' }}>
        No empirical candidate lessons recorded for {selectedSymbol === 'ALL' ? 'All Assets' : selectedSymbol}.
      </div>
    ) : (
      lessons.map((lesson) => (
        <div
          key={lesson.id}
          className="ws-surface"
          style={{ padding: '15px 18px', display: 'flex', flexDirection: 'column', gap: '8px' }}
        >
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '8px' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
              <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '13px', color: 'var(--color-ink)' }}>
                {lesson.symbol}
              </strong>
              <span
                className={`ws-pill ${
                  lesson.status === 'promoted'
                    ? 'ws-pill--gain'
                    : lesson.status === 'shadow'
                      ? 'ws-pill--warn'
                      : ''
                }`}
              >
                {lesson.status.toUpperCase()}
              </span>
              {lesson.condition_tags && (
                <span style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                  {lesson.condition_tags}
                </span>
              )}
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '12px', fontSize: '11.5px', fontFamily: 'var(--font-mono)' }}>
              <span style={{ color: 'var(--color-ink-muted)' }}>
                Trades: <strong style={{ color: 'var(--color-ink)' }}>{lesson.evaluated_trades_count}</strong>
              </span>
              <span
                style={{
                  color: (lesson.win_rate_delta ?? 0) >= 0 ? 'var(--color-gain)' : 'var(--color-loss)',
                  fontWeight: 600,
                }}
              >
                WR Δ {((lesson.win_rate_delta ?? 0) * 100).toFixed(1)}%
              </span>
              <span style={{ color: 'var(--color-ink-muted)' }}>
                Sharpe Δ {(lesson.sharpe_delta ?? 0).toFixed(2)}
              </span>
            </div>
          </div>

          <div style={{ fontSize: '13px', color: 'var(--color-ink)', lineHeight: '1.6', fontFamily: 'var(--font-sans)' }}>
            {lesson.lesson_text}
          </div>

          {lesson.rejection_reason && (
            <div style={{ fontSize: '12px', color: 'var(--color-loss)', fontFamily: 'var(--font-sans)' }}>
              <strong>Rejection Reason:</strong> {lesson.rejection_reason}
            </div>
          )}
        </div>
      ))
    )}
  </div>
);

interface MemoryPlaybooksViewProps {
  playbooks: PlaybookRuleItem[];
  selectedSymbol: string;
  selectedPlaybookForHistory: string | null;
  playbookHistoryEntries: PlaybookHistoryEntry[];
  historyLoading: boolean;
  rollbackStatus: { type: 'ok' | 'err'; text: string } | null;
  onOpenHistory: (symbol: string) => void;
  onRequestRollback: (symbol: string, hash: string) => void;
}

export const MemoryPlaybooksView: React.FC<MemoryPlaybooksViewProps> = ({
  playbooks,
  selectedSymbol,
  selectedPlaybookForHistory,
  playbookHistoryEntries,
  historyLoading,
  rollbackStatus,
  onOpenHistory,
  onRequestRollback,
}) => (
  <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
    {playbooks.length === 0 ? (
      <div className="ws-surface" style={{ padding: '36px', textAlign: 'center', color: 'var(--color-ink-muted)', fontSize: '12.5px' }}>
        No active playbook rules for {selectedSymbol === 'ALL' ? 'All Assets' : selectedSymbol}.
      </div>
    ) : (
      playbooks.map((rule) => {
        const statusClass =
          rule.status === 'golden'
            ? 'ws-pill ws-pill--gain'
            : rule.status === 'deprecated'
              ? 'ws-pill'
              : 'ws-pill ws-pill--warn';

        return (
          <div
            key={rule.id}
            className="ws-surface"
            style={{ padding: '15px 18px', display: 'flex', flexDirection: 'column', gap: '10px' }}
          >
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '8px' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
                <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '13px', color: 'var(--color-ink)' }}>
                  {rule.symbol}
                </strong>
                <span className={statusClass}>{rule.status.toUpperCase()}</span>
                <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
                  #{rule.rule_hash.substring(0, 8)}
                </span>
              </div>

              <div style={{ display: 'flex', alignItems: 'center', gap: '12px', fontSize: '11.5px', fontFamily: 'var(--font-mono)', flexWrap: 'wrap' }}>
                <span style={{ color: 'var(--color-ink-muted)' }}>
                  Triggers <strong style={{ color: 'var(--color-ink)' }}>{rule.times_triggered}</strong>
                </span>
                <span>
                  <strong style={{ color: 'var(--color-gain)' }}>{rule.wins_count}W</strong> /{' '}
                  <strong style={{ color: 'var(--color-loss)' }}>{rule.losses_count}L</strong>
                </span>
                <span style={{ fontWeight: 600, color: (rule.win_rate ?? 0) >= 0.5 ? 'var(--color-gain)' : 'var(--color-loss)' }}>
                  {((rule.win_rate ?? 0) * 100).toFixed(1)}%
                </span>
                <span style={{ fontWeight: 600, color: (rule.total_pnl ?? 0) >= 0 ? 'var(--color-gain)' : 'var(--color-loss)' }}>
                  {fmt.usd(rule.total_pnl ?? 0, true)}
                </span>
                <button
                  type="button"
                  onClick={() => onOpenHistory(rule.symbol)}
                  className={selectedPlaybookForHistory === rule.symbol ? 'editorial-btn editorial-btn-primary' : 'editorial-btn'}
                  style={{
                    height: '26px',
                    padding: '0 10px',
                    borderRadius: '7px',
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: '5px',
                    fontSize: '11.5px',
                    fontFamily: 'var(--font-sans)',
                  }}
                >
                  <History size={12} /> Revisions
                </button>
              </div>
            </div>

            <div style={{ fontSize: '13px', color: 'var(--color-ink)', lineHeight: '1.6', fontFamily: 'var(--font-sans)' }}>
              {rule.rule_text}
            </div>

            {rule.deprecated_at && rule.deprecation_reason && (
              <div style={{ fontSize: '12px', color: 'var(--color-loss)', fontFamily: 'var(--font-sans)' }}>
                <strong>Deprecated ({new Date(rule.deprecated_at).toLocaleDateString()}):</strong> {rule.deprecation_reason}
              </div>
            )}
            {rule.last_triggered_at && (
              <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
                Last triggered: {new Date(rule.last_triggered_at).toLocaleString()}
              </div>
            )}

            {selectedPlaybookForHistory === rule.symbol && (
              <div
                style={{
                  padding: '12px 14px',
                  background: 'var(--color-well)',
                  border: '1px solid var(--color-rule-soft)',
                  borderRadius: '9px',
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '8px', flexWrap: 'wrap', gap: '6px' }}>
                  <span style={{ fontSize: '11.5px', fontWeight: 600, color: 'var(--color-ink)' }}>
                    Revision History · {rule.symbol}
                  </span>
                  {rollbackStatus && (
                    <span
                      style={{
                        fontSize: '11.5px',
                        fontWeight: 600,
                        color: rollbackStatus.type === 'ok' ? 'var(--color-gain)' : 'var(--color-loss)',
                      }}
                    >
                      {rollbackStatus.text}
                    </span>
                  )}
                </div>

                {historyLoading ? (
                  <div style={{ fontSize: '12px', color: 'var(--color-ink-muted)' }}>Loading version history...</div>
                ) : playbookHistoryEntries.length === 0 ? (
                  <div style={{ fontSize: '12px', color: 'var(--color-ink-muted)' }}>
                    No version history entries found for {rule.symbol}.
                  </div>
                ) : (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
                    {playbookHistoryEntries.map((h, idx) => (
                      <div
                        key={`${h.sha256_hash}-${idx}`}
                        style={{
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'space-between',
                          padding: '8px 10px',
                          background: 'var(--color-canvas)',
                          border: '1px solid var(--color-rule-soft)',
                          borderRadius: '8px',
                          fontSize: '12px',
                          gap: '8px',
                          flexWrap: 'wrap',
                        }}
                      >
                        <div style={{ display: 'flex', alignItems: 'center', gap: '7px', flexWrap: 'wrap' }}>
                          <span style={{ fontFamily: 'var(--font-mono)', fontWeight: 600 }}>
                            #{h.sha256_hash.substring(0, 8)}
                          </span>
                          <span
                            className={`ws-pill ${
                              h.action === 'rollback'
                                ? 'ws-pill--warn'
                                : h.action === 'deprecate'
                                  ? ''
                                  : 'ws-pill--gain'
                            }`}
                          >
                            {h.action.toUpperCase()}
                          </span>
                          <span>{h.reason || 'Version commit'}</span>
                          <span style={{ color: 'var(--color-ink-muted)', fontSize: '11px' }}>
                            ({new Date(h.timestamp).toLocaleString()} · {h.author})
                          </span>
                        </div>
                        <div>
                          {idx === 0 ? (
                            <span className="ws-pill ws-pill--gain">Active Head</span>
                          ) : (
                            <button
                              type="button"
                              onClick={() => onRequestRollback(rule.symbol, h.sha256_hash)}
                              className="editorial-btn editorial-btn-danger"
                              style={{
                                height: '26px',
                                padding: '0 9px',
                                borderRadius: '7px',
                                display: 'inline-flex',
                                alignItems: 'center',
                                gap: '4px',
                                fontSize: '11px',
                                fontFamily: 'var(--font-sans)',
                              }}
                            >
                              <RotateCcw size={11} /> Rollback
                            </button>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>
        );
      })
    )}
  </div>
);
