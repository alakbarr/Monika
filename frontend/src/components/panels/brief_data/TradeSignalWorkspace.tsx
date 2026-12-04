import React, { useCallback, useEffect, useState } from 'react';
import { RefreshCw, Search } from 'lucide-react';
import { api } from '../../../lib/api';
import { asArray, formatErrorMessage } from '../../../lib/safeCollection';
import type { UnifiedSignalItem, UnifiedSignalsResponse } from '../../../types/openapi';
import { DecisionDossierModal } from '../DecisionDossierModal';
import { SignalsTriggersPanel } from '../SignalsTriggersPanel';

type SignalBucket = 'all' | 'ai' | 'quant' | 'concordant';
type WorkspaceSection = 'unified' | 'triggers' | 'audit';

function decisionPillClass(decision: string): string {
  const lower = decision.toLowerCase();
  if (lower === 'buy') return 'ws-pill ws-pill--gain';
  if (lower === 'sell') return 'ws-pill ws-pill--loss';
  if (lower === 'wait') return 'ws-pill ws-pill--warn';
  return 'ws-pill';
}

function statusPillClass(status?: string | null): string {
  const lower = (status || '').toLowerCase();
  if (lower === 'executed' || lower === 'approved') return 'ws-pill ws-pill--gain';
  if (lower === 'held' || lower === 'suppressed') return 'ws-pill ws-pill--warn';
  if (lower === 'rejected' || lower === 'failed') return 'ws-pill ws-pill--loss';
  return 'ws-pill';
}

function categoryPillClass(category: string): string {
  if (category === 'quant') return 'ws-pill ws-pill--info';
  if (category === 'concordant') return 'ws-pill ws-pill--gain';
  return 'ws-pill';
}

export const TradeSignalWorkspace: React.FC = () => {
  const [section, setSection] = useState<WorkspaceSection>('unified');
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
  const totalCount = aiSignals.length + quantSignals.length + concordantSignals.length;

  const visibleSignals: UnifiedSignalItem[] =
    bucket === 'ai'
      ? aiSignals
      : bucket === 'quant'
        ? quantSignals
        : bucket === 'concordant'
          ? concordantSignals
          : [...concordantSignals, ...aiSignals, ...quantSignals];

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <div className="ws-toolbar">
        <div className="ws-seg-group" role="tablist" aria-label="Trade signals sections">
          <button
            type="button"
            role="tab"
            aria-selected={section === 'unified'}
            className={`ws-seg-btn ${section === 'unified' ? 'ws-seg-btn--active' : ''}`}
            onClick={() => setSection('unified')}
          >
            AI &amp; Quant ({totalCount})
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={section === 'triggers'}
            className={`ws-seg-btn ${section === 'triggers' ? 'ws-seg-btn--active' : ''}`}
            onClick={() => setSection('triggers')}
          >
            Triggers &amp; MT5
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={section === 'audit'}
            className={`ws-seg-btn ${section === 'audit' ? 'ws-seg-btn--active' : ''}`}
            onClick={() => setSection('audit')}
          >
            Order Audit
          </button>
        </div>

        {section === 'unified' && (
          <div className="ws-toolbar-group">
            <div className="ws-input-box">
              <Search size={12} color="var(--color-ink-muted)" />
              <input
                type="text"
                aria-label="Filter unified signals by symbol"
                placeholder="Symbol (e.g. XAUUSD)"
                value={symbolQuery}
                onChange={(e) => setSymbolQuery(e.target.value)}
                style={{ width: '140px' }}
              />
            </div>
            <button
              type="button"
              onClick={() => void loadUnified()}
              className="ws-icon-btn monika-tooltip"
              aria-label="Refresh Signals"
              data-tooltip={loading ? 'Syncing...' : 'Refresh Signals'}
              disabled={loading}
            >
              <RefreshCw size={13} className={loading ? 'spin-anim' : ''} />
            </button>
          </div>
        )}
      </div>

      {section === 'unified' ? (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
          <div className="ws-toolbar-group">
            {(
              [
                ['all', `All (${totalCount})`],
                ['ai', `AI Council (${aiSignals.length})`],
                ['quant', `Quant & Held (${quantSignals.length})`],
                ['concordant', `Concordant (${concordantSignals.length})`],
              ] as Array<[SignalBucket, string]>
            ).map(([key, label]) => (
              <button
                key={key}
                type="button"
                onClick={() => setBucket(key)}
                className={`ws-chip ${bucket === key ? 'ws-chip--active' : ''}`}
              >
                {label}
              </button>
            ))}
          </div>

          {unified && (
            <div className="ws-kpi-strip">
              <div className="ws-kpi-cell">
                <span className="ws-kpi-label">AI Dispatches</span>
                <strong className="ws-kpi-val tabular-nums">{unified.summary.ai_total}</strong>
              </div>
              <div className="ws-kpi-cell">
                <span className="ws-kpi-label">Quant Evaluations</span>
                <strong className="ws-kpi-val tabular-nums">{unified.summary.quant_total}</strong>
              </div>
              <div className="ws-kpi-cell">
                <span className="ws-kpi-label">Quant Held / Suppressed</span>
                <strong className="ws-kpi-val tabular-nums" style={{ color: 'var(--color-warn)' }}>
                  {unified.summary.quant_suppressed_or_held}
                </strong>
              </div>
              <div className="ws-kpi-cell">
                <span className="ws-kpi-label">MT5 Executed</span>
                <strong className="ws-kpi-val tabular-nums" style={{ color: 'var(--color-gain)' }}>
                  {unified.summary.mt5_executed_total}
                </strong>
              </div>
            </div>
          )}

          {errorMsg && (
            <div role="alert" className="ws-surface ws-section-body" style={{ borderColor: 'var(--color-loss-border)', color: 'var(--color-loss)', fontSize: '12px', fontFamily: 'var(--font-mono)' }}>
              Failed to load unified signals: {errorMsg}
            </div>
          )}

          <div className="ws-surface" style={{ overflowX: 'auto' }}>
            {!loading && visibleSignals.length === 0 ? (
              <div style={{ padding: '28px', textAlign: 'center', color: 'var(--color-ink-muted)', fontSize: '12.5px' }}>
                No AI or Quant signal evaluations recorded for current filter.
              </div>
            ) : (
              <table className="ws-clean-table">
                <thead>
                  <tr>
                    <th scope="col" style={{ textAlign: 'left' }}>Symbol</th>
                    <th scope="col" style={{ textAlign: 'left' }}>Origin / Strategy</th>
                    <th scope="col" style={{ textAlign: 'left' }}>Decision</th>
                    <th scope="col" style={{ textAlign: 'right' }}>Confidence</th>
                    <th scope="col" style={{ textAlign: 'left' }}>Status &amp; Arbitration</th>
                    <th scope="col" style={{ textAlign: 'right' }}>Dossier</th>
                  </tr>
                </thead>
                <tbody>
                  {visibleSignals.map((sig) => (
                    <tr key={`${sig.signal_category}-${sig.dossier_id}`}>
                      <td style={{ fontFamily: 'var(--font-mono)', fontWeight: 700 }}>{sig.symbol}</td>
                      <td>
                        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
                          <span className={categoryPillClass(sig.signal_category)}>
                            {sig.signal_category.toUpperCase()}
                          </span>
                          <span style={{ fontFamily: 'var(--font-mono)', fontSize: '11.5px', color: 'var(--color-ink-secondary)' }}>
                            {sig.source_strategy_id || sig.signal_subtype}
                          </span>
                        </div>
                      </td>
                      <td>
                        <span className={decisionPillClass(sig.decision)}>
                          {sig.decision.toUpperCase()}
                        </span>
                      </td>
                      <td className="tabular-nums" style={{ textAlign: 'right', fontFamily: 'var(--font-mono)' }}>
                        {sig.confidence != null
                          ? `${(sig.confidence <= 1 ? sig.confidence * 100 : sig.confidence).toFixed(0)}%`
                          : '—'}
                      </td>
                      <td>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
                          <span className={statusPillClass(sig.execution_status)} style={{ width: 'fit-content' }}>
                            {(sig.execution_status || 'EVALUATED').toUpperCase()}
                          </span>
                          {sig.arbitration_reason && (
                            <span style={{ fontSize: '12px', color: 'var(--color-ink-secondary)', lineHeight: 1.45 }}>
                              {sig.arbitration_reason}
                            </span>
                          )}
                        </div>
                      </td>
                      <td style={{ textAlign: 'right' }}>
                        <button
                          type="button"
                          className="ws-btn-subtle tabular-nums"
                          style={{ fontFamily: 'var(--font-mono)' }}
                          onClick={() => setDossierTarget({ id: sig.dossier_id, symbol: sig.symbol })}
                        >
                          #{sig.dossier_id}
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </div>
      ) : (
        <SignalsTriggersPanel forcedTab={section === 'audit' ? 'orders' : 'signals'} />
      )}

      <DecisionDossierModal
        isOpen={dossierTarget !== null}
        onClose={() => setDossierTarget(null)}
        analysisId={dossierTarget?.id}
        symbol={dossierTarget?.symbol}
      />
    </div>
  );
};
