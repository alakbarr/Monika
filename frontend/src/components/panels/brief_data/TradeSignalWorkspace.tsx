import React, { useCallback, useEffect, useState } from 'react';
import { RefreshCw, Search } from 'lucide-react';
import { api } from '../../../lib/api';
import { asArray, formatErrorMessage } from '../../../lib/safeCollection';
import type { UnifiedSignalItem, UnifiedSignalsResponse } from '../../../types/openapi';
import { Badge } from '../../ui/Badge';
import { Card } from '../../ui/Card';
import { DecisionDossierModal } from '../DecisionDossierModal';
import { SignalsTriggersPanel } from '../SignalsTriggersPanel';

type SignalBucket = 'all' | 'ai' | 'quant' | 'concordant';

function decisionBadgeVariant(decision: string): 'profit' | 'loss' | 'warn' | 'neutral' {
  const lower = decision.toLowerCase();
  if (lower === 'buy') return 'profit';
  if (lower === 'sell') return 'loss';
  if (lower === 'wait') return 'warn';
  return 'neutral';
}

function statusBadgeVariant(status?: string | null): 'profit' | 'warn' | 'error' | 'neutral' {
  const lower = (status || '').toLowerCase();
  if (lower === 'executed' || lower === 'approved') return 'profit';
  if (lower === 'held' || lower === 'suppressed') return 'warn';
  if (lower === 'rejected' || lower === 'failed') return 'error';
  return 'neutral';
}

export const TradeSignalWorkspace: React.FC = () => {
  const [unified, setUnified] = useState<UnifiedSignalsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [bucket, setBucket] = useState<SignalBucket>('all');
  const [symbolQuery, setSymbolQuery] = useState('');
  const [dossierTarget, setDossierTarget] = useState<{ id: number; symbol: string } | null>(null);

  const loadUnified = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    try {
      const res = await api.unifiedSignals({
        limit: 50,
        symbol: symbolQuery.trim() || undefined,
      });
      setUnified(res);
    } catch (err) {
      setErrorMsg(formatErrorMessage(err));
    } finally {
      setLoading(false);
    }
  }, [symbolQuery]);

  useEffect(() => {
    void loadUnified();
  }, [loadUnified]);

  const aiSignals = asArray<UnifiedSignalItem>(unified?.ai_signals);
  const quantSignals = asArray<UnifiedSignalItem>(unified?.quant_signals);
  const concordantSignals = asArray<UnifiedSignalItem>(unified?.concordant_signals);

  const visibleSignals: UnifiedSignalItem[] =
    bucket === 'ai'
      ? aiSignals
      : bucket === 'quant'
        ? quantSignals
        : bucket === 'concordant'
          ? concordantSignals
          : [...concordantSignals, ...aiSignals, ...quantSignals];

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '24px' }}>
      <Card title="UNIFIED AI VS QUANT TRADE SIGNALS" variant="blue">
        <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '10px' }}>
            <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap' }}>
              {(
                [
                  ['all', `ALL (${aiSignals.length + quantSignals.length + concordantSignals.length})`],
                  ['ai', `AI COUNCIL & LLM (${aiSignals.length})`],
                  ['quant', `QUANT & HELD (${quantSignals.length})`],
                  ['concordant', `CONCORDANT (${concordantSignals.length})`],
                ] as Array<[SignalBucket, string]>
              ).map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  onClick={() => setBucket(key)}
                  className="editorial-btn"
                  style={{
                    background: bucket === key ? 'var(--color-ink)' : 'var(--color-paper-raised)',
                    color: bucket === key ? 'var(--color-surface)' : 'var(--color-ink)',
                  }}
                >
                  {label}
                </button>
              ))}
            </div>

            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <div
                style={{
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: '6px',
                  padding: '0 8px',
                  height: '30px',
                  background: 'var(--color-paper)',
                  border: '1px solid var(--color-rule)',
                }}
              >
                <Search size={12} color="var(--color-ink-muted)" />
                <input
                  type="text"
                  aria-label="Filter unified signals by symbol"
                  placeholder="Symbol (e.g. XAUUSD)..."
                  value={symbolQuery}
                  onChange={(e) => setSymbolQuery(e.target.value)}
                  style={{
                    background: 'transparent',
                    border: 'none',
                    outline: 'none',
                    color: 'var(--color-ink)',
                    fontFamily: 'var(--font-mono)',
                    fontSize: '11px',
                    width: '130px',
                  }}
                />
              </div>
              <button type="button" onClick={() => void loadUnified()} className="editorial-btn" disabled={loading}>
                <RefreshCw size={12} /> {loading ? 'SYNCING...' : 'REFRESH'}
              </button>
            </div>
          </div>

          {unified && (
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: '8px', fontFamily: 'var(--font-mono)', fontSize: '11px' }}>
              <div style={{ padding: '8px 10px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)' }}>
                <div style={{ color: 'var(--color-ink-soft)' }}>AI DISPATCHES</div>
                <strong style={{ fontSize: '16px' }}>{unified.summary.ai_total}</strong>
              </div>
              <div style={{ padding: '8px 10px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)' }}>
                <div style={{ color: 'var(--color-ink-soft)' }}>QUANT EVALUATIONS</div>
                <strong style={{ fontSize: '16px' }}>{unified.summary.quant_total}</strong>
              </div>
              <div style={{ padding: '8px 10px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)' }}>
                <div style={{ color: 'var(--color-ink-soft)' }}>QUANT HELD / SUPPRESSED</div>
                <strong style={{ fontSize: '16px', color: 'var(--color-warn)' }}>{unified.summary.quant_suppressed_or_held}</strong>
              </div>
              <div style={{ padding: '8px 10px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)' }}>
                <div style={{ color: 'var(--color-ink-soft)' }}>MT5 EXECUTED</div>
                <strong style={{ fontSize: '16px', color: 'var(--color-profit)' }}>{unified.summary.mt5_executed_total}</strong>
              </div>
            </div>
          )}

          {errorMsg && (
            <div role="alert" style={{ padding: '10px', border: '1px solid var(--color-loss)', color: 'var(--color-loss)', fontFamily: 'var(--font-mono)', fontSize: '11px' }}>
              Failed to load unified signals: {errorMsg}
            </div>
          )}

          {!loading && visibleSignals.length === 0 ? (
            <div style={{ padding: '20px', textAlign: 'center', color: 'var(--color-ink-muted)', fontSize: '12px' }}>
              — No AI or Quant signal evaluations recorded for current filter —
            </div>
          ) : (
            <div style={{ overflowX: 'auto' }}>
              <table className="ledger-table" style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12px' }}>
                <thead>
                  <tr>
                    <th scope="col" style={{ textAlign: 'left', padding: '8px' }}>SYMBOL</th>
                    <th scope="col" style={{ textAlign: 'left', padding: '8px' }}>ORIGIN / STRATEGY</th>
                    <th scope="col" style={{ textAlign: 'left', padding: '8px' }}>DECISION</th>
                    <th scope="col" style={{ textAlign: 'right', padding: '8px' }}>CONFIDENCE</th>
                    <th scope="col" style={{ textAlign: 'left', padding: '8px' }}>STATUS &amp; ARBITRATION</th>
                    <th scope="col" style={{ textAlign: 'right', padding: '8px' }}>DOSSIER</th>
                  </tr>
                </thead>
                <tbody>
                  {visibleSignals.map((sig) => (
                    <tr key={`${sig.signal_category}-${sig.dossier_id}`} className="greenbar-row" style={{ borderBottom: '1px solid var(--color-rule)' }}>
                      <td style={{ padding: '8px', fontWeight: 800 }}>{sig.symbol}</td>
                      <td style={{ padding: '8px' }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                          <Badge variant={sig.signal_category === 'quant' ? 'info' : sig.signal_category === 'concordant' ? 'profit' : 'neutral'} size="sm">
                            {sig.signal_category.toUpperCase()}
                          </Badge>
                          <span style={{ fontFamily: 'var(--font-mono)', fontSize: '11px' }}>
                            {sig.source_strategy_id || sig.signal_subtype}
                          </span>
                        </div>
                      </td>
                      <td style={{ padding: '8px' }}>
                        <Badge variant={decisionBadgeVariant(sig.decision)} size="sm">
                          {sig.decision.toUpperCase()}
                        </Badge>
                      </td>
                      <td className="tabular-nums" style={{ padding: '8px', textAlign: 'right', fontFamily: 'var(--font-mono)' }}>
                        {sig.confidence != null
                          ? `${(sig.confidence <= 1 ? sig.confidence * 100 : sig.confidence).toFixed(0)}%`
                          : '—'}
                      </td>
                      <td style={{ padding: '8px', fontSize: '11px' }}>
                        <Badge variant={statusBadgeVariant(sig.execution_status)} size="sm">
                          {(sig.execution_status || 'EVALUATED').toUpperCase()}
                        </Badge>
                        {sig.arbitration_reason && (
                          <div style={{ color: 'var(--color-ink-soft)', marginTop: '2px' }}>{sig.arbitration_reason}</div>
                        )}
                      </td>
                      <td style={{ padding: '8px', textAlign: 'right' }}>
                        <button
                          type="button"
                          className="editorial-btn"
                          onClick={() => setDossierTarget({ id: sig.dossier_id, symbol: sig.symbol })}
                        >
                          DOSSIER #{sig.dossier_id}
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </Card>

      <SignalsTriggersPanel />

      <DecisionDossierModal
        isOpen={dossierTarget !== null}
        onClose={() => setDossierTarget(null)}
        analysisId={dossierTarget?.id}
        symbol={dossierTarget?.symbol}
      />
    </div>
  );
};
