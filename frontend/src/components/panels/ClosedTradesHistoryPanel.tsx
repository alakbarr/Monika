import React, { useCallback, useEffect, useRef, useState } from 'react';
import { EmptyState } from '../ui/EmptyState';
import { DecisionDossierModal } from './DecisionDossierModal';
import { api } from '../../lib/api';
import { getNativeBridge } from '../../lib/nativeBridge';
import { fmt } from '../../lib/formatters';
import { humanizeSlug } from '../../lib/editorialFormatters';
import type { TradeHistoryItem } from '../../types/openapi';
import { ChevronLeft, ChevronRight, Download, FileText, RefreshCw } from 'lucide-react';

const PAGE_SIZE = 25;

function triggerCsvDownload(csvContent: string, filename: string): void {
  void getNativeBridge().saveOrShareFile(filename, 'text/csv;charset=utf-8;', csvContent);
}

const getExitReasonMeta = (reason?: string | null): { label: string; tone: string } | null => {
  if (!reason) return null;
  const norm = reason.toLowerCase();
  if (norm === 'tp' || norm === 'tp_hit') return { label: 'TP Hit', tone: 'ws-pill--gain' };
  if (norm === 'sl' || norm === 'sl_hit') return { label: 'SL Hit', tone: 'ws-pill--loss' };
  if (norm === 'data_healing') return { label: 'Data Healing', tone: 'ws-pill--warn' };
  return { label: humanizeSlug(reason), tone: '' };
};

const getSignedColor = (val: number): string =>
  Math.abs(val) < 0.005 ? 'var(--color-ink-muted)' : val > 0 ? 'var(--color-gain)' : 'var(--color-loss)';

const fieldLabelStyle: React.CSSProperties = {
  display: 'block',
  fontSize: '11px',
  fontWeight: 500,
  color: 'var(--color-ink-muted)',
  marginBottom: '4px',
};

const filterControlStyle: React.CSSProperties = {
  width: '100%',
  height: '30px',
  padding: '0 9px',
  background: 'var(--color-canvas)',
  border: '1px solid var(--color-rule-soft)',
  borderRadius: '8px',
  color: 'var(--color-ink)',
  fontSize: '12px',
  boxSizing: 'border-box',
};

export const ClosedTradesHistoryPanel: React.FC = () => {
  const [items, setItems] = useState<TradeHistoryItem[]>([]);
  const [total, setTotal] = useState<number>(0);
  const [loading, setLoading] = useState<boolean>(true);
  const [exporting, setExporting] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const [mode, setMode] = useState<string>('all');
  const [source, setSource] = useState<string>('all');
  const [symbol, setSymbol] = useState<string>('');
  const [strategyId, setStrategyId] = useState<string>('');
  const [dateFrom, setDateFrom] = useState<string>('');
  const [dateTo, setDateTo] = useState<string>('');
  const [offset, setOffset] = useState<number>(0);

  const [dossierTarget, setDossierTarget] = useState<{
    analysisId?: number | null;
    symbol?: string | null;
    ticket?: number | null;
  } | null>(null);

  const buildFilterParams = useCallback(() => ({
    mode: mode === 'all' ? undefined : mode,
    source: source === 'all' ? undefined : source,
    symbol: symbol.trim() ? symbol.trim().toUpperCase() : undefined,
    strategy_id: strategyId.trim() || undefined,
    date_from: dateFrom ? `${dateFrom}T00:00:00Z` : undefined,
    date_to: dateTo ? `${dateTo}T23:59:59Z` : undefined,
  }), [mode, source, symbol, strategyId, dateFrom, dateTo]);

  const fetchSeqRef = useRef(0);
  const fetchHistory = useCallback(async (pageOffset: number) => {
    const seq = ++fetchSeqRef.current;
    setLoading(true);
    setError(null);
    try {
      const res = await api.tradeHistory({
        ...buildFilterParams(),
        limit: PAGE_SIZE,
        offset: pageOffset,
      });
      if (seq !== fetchSeqRef.current) return;
      setItems(res.items ?? []);
      setTotal(res.total ?? (res.items ?? []).length);
    } catch (err) {
      if (seq !== fetchSeqRef.current) return;
      setError(err instanceof Error ? err.message : 'Unable to load closed trades.');
      setItems([]);
    } finally {
      if (seq === fetchSeqRef.current) setLoading(false);
    }
  }, [buildFilterParams]);

  useEffect(() => {
    void fetchHistory(offset);
    return () => {
      fetchSeqRef.current += 1;
    };
  }, [fetchHistory, offset]);

  const handleResetFilters = () => {
    setMode('all');
    setSource('all');
    setSymbol('');
    setStrategyId('');
    setDateFrom('');
    setDateTo('');
    setOffset(0);
  };

  const handleExportCsv = async () => {
    setExporting(true);
    setError(null);
    try {
      const csvText = await api.exportTradeHistoryCsv(buildFilterParams());
      triggerCsvDownload(csvText, 'monika-trade-history.csv');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'CSV export failed.');
    } finally {
      setExporting(false);
    }
  };

  const pageNum = Math.floor(offset / PAGE_SIZE) + 1;
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <div className="ws-surface">
        <div className="ws-section-head">
          <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexWrap: 'wrap' }}>
            <h2
              className="ws-section-title"
              style={{ margin: 0, fontSize: '14px' }}
            >
              Closed Trade History ({total})
            </h2>
            <span className="ws-section-sub">Closed MT5 &amp; Paper execution archive</span>
          </div>

          <div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
            <button
              type="button"
              className="ws-icon-btn"
              disabled={loading}
              aria-label="REFRESH"
              title="Refresh closed trade history"
              onClick={() => void fetchHistory(offset)}
            >
              <RefreshCw size={13} className={loading ? 'animate-spin' : ''} />
            </button>
            <button
              type="button"
              disabled={exporting}
              onClick={() => void handleExportCsv()}
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: '6px',
                height: '30px',
                padding: '0 12px',
                borderRadius: '8px',
                border: 'none',
                background: 'var(--color-ink)',
                color: 'var(--color-on-inverted)',
                fontSize: '12px',
                fontWeight: 600,
                cursor: exporting ? 'not-allowed' : 'pointer',
                opacity: exporting ? 0.6 : 1,
              }}
            >
              <Download size={12} /> {exporting ? 'EXPORTING...' : 'EXPORT CSV'}
            </button>
          </div>
        </div>

        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(135px, 1fr))',
            gap: '8px',
            padding: '12px 16px',
            background: 'var(--color-well)',
            borderBottom: '1px solid var(--color-rule-soft)',
            alignItems: 'end',
          }}
        >
          <label style={{ fontSize: '11px' }}>
            <span style={fieldLabelStyle}>Mode</span>
            <select
              aria-label="Filter Mode"
              value={mode}
              onChange={(e) => {
                setMode(e.target.value);
                setOffset(0);
              }}
              style={filterControlStyle}
            >
              <option value="all">All Modes</option>
              <option value="paper">Paper Only</option>
              <option value="live">Live Only</option>
            </select>
          </label>

          <label style={{ fontSize: '11px' }}>
            <span style={fieldLabelStyle}>Source</span>
            <select
              aria-label="Filter Source"
              value={source}
              onChange={(e) => {
                setSource(e.target.value);
                setOffset(0);
              }}
              style={filterControlStyle}
            >
              <option value="all">All Sources</option>
              <option value="ai">AI Engine</option>
              <option value="quant">Quant Engine</option>
              <option value="manual">Manual Desk</option>
            </select>
          </label>

          <label style={{ fontSize: '11px' }}>
            <span style={fieldLabelStyle}>Symbol</span>
            <input
              type="text"
              aria-label="Filter Symbol"
              placeholder="e.g. EURUSD"
              value={symbol}
              onChange={(e) => {
                setSymbol(e.target.value);
                setOffset(0);
              }}
              style={filterControlStyle}
            />
          </label>

          <label style={{ fontSize: '11px' }}>
            <span style={fieldLabelStyle}>Strategy ID</span>
            <input
              type="text"
              aria-label="Filter Strategy ID"
              placeholder="e.g. connors_rsi2"
              value={strategyId}
              onChange={(e) => {
                setStrategyId(e.target.value);
                setOffset(0);
              }}
              style={filterControlStyle}
            />
          </label>

          <label style={{ fontSize: '11px' }}>
            <span style={fieldLabelStyle}>From</span>
            <input
              type="date"
              aria-label="Date From"
              value={dateFrom}
              onChange={(e) => {
                setDateFrom(e.target.value);
                setOffset(0);
              }}
              style={filterControlStyle}
            />
          </label>

          <label style={{ fontSize: '11px' }}>
            <span style={fieldLabelStyle}>To</span>
            <input
              type="date"
              aria-label="Date To"
              value={dateTo}
              onChange={(e) => {
                setDateTo(e.target.value);
                setOffset(0);
              }}
              style={filterControlStyle}
            />
          </label>

          <button
            type="button"
            className="ws-btn-subtle"
            style={{ height: '30px', justifyContent: 'center' }}
            onClick={handleResetFilters}
          >
            RESET FILTERS
          </button>
        </div>

        {error && (
          <div
            role="alert"
            style={{
              margin: '12px 16px 0',
              padding: '8px 12px',
              borderRadius: '8px',
              border: '1px solid var(--color-loss-border)',
              color: 'var(--color-loss)',
              background: 'var(--color-loss-bg)',
              fontSize: '12px',
            }}
          >
            {error}
          </div>
        )}

        {items.length === 0 ? (
          <div style={{ padding: '16px' }}>
            <EmptyState
              title="No archived closed trades match filters"
              message="Closed MT5 and Paper executions are unified here without duplicate counting."
            />
          </div>
        ) : (
          <div style={{ overflowX: 'auto' }}>
            <table className="ws-clean-table">
              <thead>
                <tr>
                  <th scope="col" style={{ textAlign: 'left' }}>Symbol</th>
                  <th scope="col" style={{ textAlign: 'left' }}>Mode / Source</th>
                  <th scope="col" style={{ textAlign: 'left' }}>Side</th>
                  <th scope="col" style={{ textAlign: 'right' }}>Lots</th>
                  <th scope="col" style={{ textAlign: 'right' }}>Entry → Exit</th>
                  <th scope="col" style={{ textAlign: 'right' }}>PnL</th>
                  <th scope="col" style={{ textAlign: 'right' }}>MAE / MFE</th>
                  <th scope="col" style={{ textAlign: 'left' }}>Exit Reason</th>
                  <th scope="col" style={{ textAlign: 'left' }}>Closed (UTC)</th>
                  <th scope="col" style={{ textAlign: 'right' }}>Audit</th>
                </tr>
              </thead>
              <tbody>
                {items.map((row) => {
                  const pnlUsd = row.pnl_usd;
                  const pnlPct = row.pnl_pct;
                  const exitMeta = getExitReasonMeta(row.exit_reason);

                  return (
                    <tr key={row.id}>
                      <td>
                        <strong style={{ fontFamily: 'var(--font-mono)' }}>{row.symbol}</strong>
                        {row.strategy_id && (
                          <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
                            {row.strategy_id}
                          </div>
                        )}
                      </td>
                      <td>
                        <div style={{ display: 'flex', gap: '4px', flexWrap: 'wrap' }}>
                          <span className={`ws-pill ${row.mode === 'live' ? 'ws-pill--info' : 'ws-pill--warn'}`}>
                            {row.mode.toUpperCase()}
                          </span>
                          <span className="ws-pill">{row.source_category.toUpperCase()}</span>
                        </div>
                      </td>
                      <td>
                        <span className={`ws-pill ${row.direction.toUpperCase() === 'BUY' ? 'ws-pill--gain' : 'ws-pill--loss'}`}>
                          {row.direction.toUpperCase()}
                        </span>
                      </td>
                      <td className="tabular-nums" style={{ textAlign: 'right', fontFamily: 'var(--font-mono)' }}>
                        {row.volume ?? '—'}
                      </td>
                      <td className="tabular-nums" style={{ textAlign: 'right', fontFamily: 'var(--font-mono)', fontSize: '11.5px' }}>
                        {fmt.price(row.entry_price, row.symbol)}
                        {' → '}
                        {fmt.price(row.exit_price, row.symbol)}
                      </td>
                      <td className="tabular-nums" style={{ textAlign: 'right', fontWeight: 700, fontFamily: 'var(--font-mono)' }}>
                        {pnlUsd == null && pnlPct == null ? (
                          <span style={{ color: 'var(--color-ink-muted)', fontWeight: 500 }}>—</span>
                        ) : (
                          <>
                            {pnlUsd != null && (
                              <div style={{ color: getSignedColor(pnlUsd) }}>
                                {fmt.usd(pnlUsd, false, 2)}
                              </div>
                            )}
                            {pnlPct != null && (
                              <div
                                style={{
                                  fontSize: pnlUsd != null ? '11px' : '12px',
                                  color: getSignedColor(pnlPct),
                                }}
                              >
                                {fmt.pct(pnlPct, Math.abs(pnlPct) >= 0.005, 2)}
                              </div>
                            )}
                          </>
                        )}
                      </td>
                      <td className="tabular-nums" style={{ textAlign: 'right', fontFamily: 'var(--font-mono)', fontSize: '11.5px', color: 'var(--color-ink-muted)' }}>
                        {fmt.num(row.mae_pips, 1)} / {fmt.num(row.mfe_pips, 1)}
                      </td>
                      <td>
                        {exitMeta ? (
                          <span className={`ws-pill ${exitMeta.tone}`}>{exitMeta.label}</span>
                        ) : (
                          <span style={{ color: 'var(--color-ink-muted)' }}>—</span>
                        )}
                      </td>
                      <td style={{ fontSize: '11.5px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                        {row.closed_at ? new Date(row.closed_at).toISOString().slice(0, 16).replace('T', ' ') : '—'}
                      </td>
                      <td style={{ textAlign: 'right' }}>
                        <button
                          type="button"
                          className="ws-btn-subtle"
                          onClick={() =>
                            setDossierTarget({
                              analysisId: row.analysis_id,
                              symbol: row.symbol,
                              ticket: row.ticket,
                            })
                          }
                        >
                          <FileText size={11} /> DOSSIER
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}

        <div
          className="ws-section-head"
          style={{
            borderTop: '1px solid var(--color-rule-soft)',
            borderBottom: 'none',
            background: 'var(--color-well)',
          }}
        >
          <span style={{ fontSize: '11.5px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
            Page {pageNum} of {totalPages} ({total} total)
          </span>
          <div style={{ display: 'flex', gap: '6px' }}>
            <button
              type="button"
              className="ws-btn-subtle"
              disabled={offset <= 0 || loading}
              onClick={() => setOffset((prev) => Math.max(0, prev - PAGE_SIZE))}
            >
              <ChevronLeft size={12} /> PREV
            </button>
            <button
              type="button"
              className="ws-btn-subtle"
              disabled={offset + PAGE_SIZE >= total || loading}
              onClick={() => setOffset((prev) => prev + PAGE_SIZE)}
            >
              NEXT <ChevronRight size={12} />
            </button>
          </div>
        </div>
      </div>

      <DecisionDossierModal
        isOpen={Boolean(dossierTarget)}
        onClose={() => setDossierTarget(null)}
        analysisId={dossierTarget?.analysisId}
        symbol={dossierTarget?.symbol}
        ticket={dossierTarget?.ticket}
      />
    </div>
  );
};
