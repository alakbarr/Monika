import React from 'react';
import { History, RotateCcw } from 'lucide-react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import { TypewriterButton } from '../../ui/TypewriterButton';
import { fmt } from '../../../lib/formatters';
import type { CandidateLessonItem, PlaybookHistoryEntry, PlaybookRuleItem } from '../../../types/openapi';

export const MemoryLessonsView: React.FC<{ lessons: CandidateLessonItem[]; selectedSymbol: string }> = ({ lessons, selectedSymbol }) => (
  <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
    {lessons.length === 0 ? (
      <Card padding="36px" variant="gray">
        <div style={{ textAlign: 'center', color: 'var(--color-ink-soft)' }}>
          — No empirical candidate lessons currently recorded for {selectedSymbol} —
        </div>
      </Card>
    ) : (
      lessons.map((lesson) => (
        <Card key={lesson.id} padding="14px 18px" variant="yellow">
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '8px', marginBottom: '8px' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <Badge variant="active">{lesson.symbol}</Badge>
              <Badge variant={lesson.status === 'promoted' ? 'active' : lesson.status === 'shadow' ? 'warn' : 'neutral'}>{lesson.status.toUpperCase()}</Badge>
              {lesson.condition_tags && <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)' }}>TAGS: {lesson.condition_tags}</span>}
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '12px', fontSize: 'var(--text-xs)' }}>
              <span>Trades: <strong>{lesson.evaluated_trades_count}</strong></span>
              <span style={{ color: (lesson.win_rate_delta ?? 0) >= 0 ? 'var(--color-ledger-green)' : 'var(--color-ledger-red)', fontWeight: 800 }}>
                Win Rate Δ: {((lesson.win_rate_delta ?? 0) * 100).toFixed(1)}%
              </span>
              <span style={{ color: 'var(--color-ink-soft)' }}>Sharpe Δ: {(lesson.sharpe_delta ?? 0).toFixed(2)}</span>
            </div>
          </div>
          <div style={{ fontSize: 'var(--text-body-sm)', color: 'var(--color-ink)', lineHeight: '1.6', fontWeight: 500 }}>{lesson.lesson_text}</div>
          {lesson.rejection_reason && (
            <div style={{ marginTop: '8px', fontSize: 'var(--text-xs)', color: 'var(--color-ledger-red)' }}>
              <strong>Rejection Reason:</strong> {lesson.rejection_reason}
            </div>
          )}
        </Card>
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
  <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
    {playbooks.length === 0 ? (
      <Card padding="36px" variant="gray">
        <div style={{ textAlign: 'center', color: 'var(--color-ink-soft)' }}>
          — No empirical playbook rules currently active for {selectedSymbol} —
        </div>
      </Card>
    ) : (
      playbooks.map((rule) => {
        const statusVariant = rule.status === 'golden' ? 'active' : rule.status === 'deprecated' ? 'neutral' : 'warn';
        return (
          <Card key={rule.id} padding="14px 18px" variant={rule.status === 'golden' ? 'green' : rule.status === 'deprecated' ? 'gray' : 'yellow'}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '8px', marginBottom: '8px' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                <Badge variant="active">{rule.symbol}</Badge>
                <Badge variant={statusVariant}>{rule.status.toUpperCase()}</Badge>
                <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-muted)', fontFamily: 'monospace' }}>#{rule.rule_hash.substring(0, 8)}</span>
              </div>
              <div style={{ display: 'flex', alignItems: 'center', gap: '12px', fontSize: 'var(--text-xs)' }}>
                <span>Triggers: <strong>{rule.times_triggered}</strong></span>
                <span>Wins / Losses: <strong style={{ color: 'var(--color-ledger-green)' }}>{rule.wins_count}</strong> / <strong style={{ color: 'var(--color-ledger-red)' }}>{rule.losses_count}</strong></span>
                <span style={{ fontWeight: 800, color: (rule.win_rate ?? 0) >= 0.5 ? 'var(--color-ledger-green)' : 'var(--color-ledger-red)' }}>Win Rate: {((rule.win_rate ?? 0) * 100).toFixed(1)}%</span>
                <span style={{ fontWeight: 800, color: (rule.total_pnl ?? 0) >= 0 ? 'var(--color-ledger-green)' : 'var(--color-ledger-red)' }}>PnL: {fmt.usd(rule.total_pnl ?? 0, true)}</span>
              </div>
              <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                <TypewriterButton size="sm" variant={selectedPlaybookForHistory === rule.symbol ? 'primary' : 'secondary'} onClick={() => onOpenHistory(rule.symbol)} title="View mutation history and 1-click rollback">
                  <History size={12} /> REVISIONS / ROLLBACK
                </TypewriterButton>
              </div>
            </div>

            <div style={{ fontSize: 'var(--text-body-sm)', color: 'var(--color-ink)', lineHeight: '1.6', fontWeight: 500 }}>{rule.rule_text}</div>

            {rule.deprecated_at && rule.deprecation_reason && (
              <div style={{ marginTop: '8px', fontSize: 'var(--text-xs)', color: 'var(--color-ledger-red)' }}>
                <strong>Deprecated ({new Date(rule.deprecated_at).toLocaleDateString()}):</strong> {rule.deprecation_reason}
              </div>
            )}
            {rule.last_triggered_at && (
              <div style={{ marginTop: '6px', fontSize: '11px', color: 'var(--color-ink-muted)' }}>Last Triggered: {new Date(rule.last_triggered_at).toLocaleString()}</div>
            )}

            {selectedPlaybookForHistory === rule.symbol && (
              <div style={{ marginTop: '12px', padding: '10px 12px', background: 'var(--color-paper-raised)', border: '1px solid var(--color-rule)', borderRadius: 'var(--radius-sm)' }}>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '8px' }}>
                  <span style={{ fontSize: 'var(--text-xs)', fontWeight: 800, color: 'var(--color-ink)' }}>MUTATION AUDIT TRAIL · {rule.symbol}</span>
                  {rollbackStatus && <span style={{ fontSize: 'var(--text-xs)', fontWeight: 700, color: rollbackStatus.type === 'ok' ? 'var(--color-ledger-green)' : 'var(--color-ledger-red)' }}>{rollbackStatus.text}</span>}
                </div>
                {historyLoading ? (
                  <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)' }}>Retrieving content-addressed version history...</div>
                ) : playbookHistoryEntries.length === 0 ? (
                  <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)' }}>— No version history entries found in audit ledger for {rule.symbol} —</div>
                ) : (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
                    {playbookHistoryEntries.map((h, idx) => (
                      <div key={`${h.sha256_hash}-${idx}`} style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '6px 10px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', borderRadius: 'var(--radius-sm)', fontSize: 'var(--text-xs)', gap: '8px', flexWrap: 'wrap' }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
                          <span style={{ fontFamily: 'monospace', fontWeight: 800 }}>#{h.sha256_hash.substring(0, 8)}</span>
                          <Badge variant={h.action === 'rollback' ? 'warn' : h.action === 'deprecate' ? 'neutral' : 'active'}>{h.action.toUpperCase()}</Badge>
                          <span>{h.reason || 'Version commit'}</span>
                          <span style={{ color: 'var(--color-ink-soft)' }}>({new Date(h.timestamp).toLocaleString()} by {h.author})</span>
                        </div>
                        <div>
                          {idx === 0 ? (
                            <span style={{ fontSize: '11px', color: 'var(--color-ledger-green)', fontWeight: 800 }}>ACTIVE HEAD</span>
                          ) : (
                            <TypewriterButton size="sm" variant="danger" onClick={() => onRequestRollback(rule.symbol, h.sha256_hash)} title="Roll back playbook rule to this historical snapshot">
                              <RotateCcw size={10} /> ROLLBACK TO THIS
                            </TypewriterButton>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </Card>
        );
      })
    )}
  </div>
);
