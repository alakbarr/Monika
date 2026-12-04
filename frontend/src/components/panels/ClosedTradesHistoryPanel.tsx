import React, { useCallback, useEffect, useState } from 'react';
import { Card } from '../ui/Card';
import { Badge } from '../ui/Badge';
import { TypewriterButton } from '../ui/TypewriterButton';
import { EmptyState } from '../ui/EmptyState';
import { DecisionDossierModal } from './DecisionDossierModal';
import { api } from '../../lib/api';
import { fmt } from '../../lib/formatters';
import type { TradeHistoryItem } from '../../types/openapi';
import { ChevronLeft, ChevronRight, Download, FileText, RefreshCw } from 'lucide-react';

const PAGE_SIZE = 25;

function triggerCsvDownload(csvContent: string, filename: string): void {
  const blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8;' });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  anchor.click();
  URL.revokeObjectURL(url);
}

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

  const fetchHistory = useCallback(async (pageOffset: number) => {
    setLoading(true);
    setError(null);
    try {
      const res = await api.tradeHistory({
        ...buildFilterParams(),
        limit: PAGE_SIZE,
        offset: pageOffset,
      });
      setItems(res.items ?? []);
      setTotal(res.total ?? (res.items ?? []).length);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to load closed trades.');
      setItems([]);
    } finally {
      setLoading(false);
    }
  }, [buildFilterParams]);

  useEffect(() => {
    void fetchHistory(offset);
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
      <div
        className="liquid-glass-panel"
        style={{
          padding: '16px 20px',
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: '12px',
          borderLeft: '3px solid var(--color-brass)',
        }}
      >
        <div>
          <span className="editorial-kicker">II. CLOSED EXECUTION ARCHIVE &amp; RECONCILIATION</span>
          <h2
            style={{
              fontFamily: 'var(--font-display)',
              fontSize: 'var(--text-title-lg)',
              fontWeight: 400,
              margin: '2px 0 0 0',
              color: 'var(--color-ink)',
            }}
          >
            Closed Trade History ({total})
          </h2>
        </div>

        <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
          <TypewriterButton size="sm" variant="secondary" disabled={loading} onClick={() => void fetchHistory(offset)}>
            <RefreshCw size={12} /> {loading ? 'LOADING...' : 'REFRESH'}
          </TypewriterButton>
          <TypewriterButton size="sm" variant="primary" disabled={exporting} onClick={() => void handleExportCsv()}>
            <Download size={12} /> {exporting ? 'EXPORTING...' : 'EXPORT CSV'}
          </TypewriterButton>
        </div>
      </div>

      <Card>
        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))',
            gap: '10px',
            marginBottom: '14px',
            alignItems: 'end',
          }}
        >
          <label style={{ fontSize: '11px' }}>
            <span style={{ display: 'block', color: 'var(--color-ink-muted)', marginBottom: '3px' }}>MODE</span>
            <select
              aria-label="Filter Mode"
              value={mode}
              onChange={(e) => {
                setMode(e.target.value);
                setOffset(0);
              }}
              style={{ width: '100%', padding: '5px 8px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)' }}
            >
              <option value="all">All Modes</option>
              <option value="paper">Paper Only</option>
              <option value="live">Live Only</option>
            </select>
          </label>

          <label style={{ fontSize: '11px' }}>
            <span style={{ display: 'block', color: 'var(--color-ink-muted)', marginBottom: '3px' }}>SOURCE</span>
            <select
              aria-label="Filter Source"
              value={source}
              onChange={(e) => {
                setSource(e.target.value);
                setOffset(0);
              }}
              style={{ width: '100%', padding: '5px 8px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)' }}
            >
              <option value="all">All Sources</option>
              <option value="ai">AI Engine</option>
              <option value="quant">Quant Engine</option>
              <option value="manual">Manual Desk</option>
            </select>
          </label>

          <label style={{ fontSize: '11px' }}>
            <span style={{ display: 'block', color: 'var(--color-ink-muted)', marginBottom: '3px' }}>SYMBOL</span>
            <input
              type="text"
              aria-label="Filter Symbol"
              placeholder="e.g. EURUSD"
              value={symbol}
              onChange={(e) => {
                setSymbol(e.target.value);
                setOffset(0);
              }}
              style={{ width: '100%', padding: '5px 8px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)' }}
            />
          </label>

          <label style={{ fontSize: '11px' }}>
            <span style={{ display: 'block', color: 'var(--color-ink-muted)', marginBottom: '3px' }}>STRATEGY ID</span>
            <input
              type="text"
              aria-label="Filter Strategy ID"
              placeholder="e.g. connors_rsi2"
              value={strategyId}
              onChange={(e) => {
                setStrategyId(e.target.value);
                setOffset(0);
              }}
              style={{ width: '100%', padding: '5px 8px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)' }}
            />
          </label>

          <label style={{ fontSize: '11px' }}>
            <span style={{ display: 'block', color: 'var(--color-ink-muted)', marginBottom: '3px' }}>FROM</span>
            <input
              type="date"
              aria-label="Date From"
              value={dateFrom}
              onChange={(e) => {
                setDateFrom(e.target.value);
                setOffset(0);
              }}
              style={{ width: '100%', padding: '5px 8px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)' }}
            />
          </label>

          <label style={{ fontSize: '11px' }}>
            <span style={{ display: 'block', color: 'var(--color-ink-muted)', marginBottom: '3px' }}>TO</span>
            <input
              type="date"
              aria-label="Date To"
              value={dateTo}
              onChange={(e) => {
                setDateTo(e.target.value);
                setOffset(0);
              }}
              style={{ width: '100%', padding: '5px 8px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)' }}
            />
          </label>

          <TypewriterButton size="sm" variant="secondary" onClick={handleResetFilters}>
            RESET FILTERS
          </TypewriterButton>
        </div>

        {error && (
          <div
            role="alert"
            style={{
              marginBottom: '12px',
              padding: '8px 12px',
              border: '1px solid var(--color-loss)',
              color: 'var(--color-loss)',
              background: 'var(--color-loss-bg)',
              fontSize: '12px',
            }}
          >
            {error}
          </div>
        )}

        {items.length === 0 ? (
          <EmptyState
            title="No archived closed trades match filters"
            message="Closed MT5 and Paper executions are unified here without duplicate counting."
          />
        ) : (
          <div style={{ overflowX: 'auto' }}>
            <table className="ledger-table" style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12px' }}>
              <thead>
                <tr>
                  <th scope="col">Symbol</th>
                  <th scope="col">Mode / Source</th>
                  <th scope="col">Side</th>
                  <th scope="col" style={{ textAlign: 'right' }}>Lots</th>
                  <th scope="col" style={{ textAlign: 'right' }}>Entry → Exit</th>
                  <th scope="col" style={{ textAlign: 'right' }}>PnL (USD / %)</th>
                  <th scope="col" style={{ textAlign: 'right' }}>MAE / MFE</th>
                  <th scope="col">Exit Reason</th>
                  <th scope="col">Closed</th>
                  <th scope="col" style={{ textAlign: 'right' }}>Audit</th>
                </tr>
              </thead>
              <tbody>
                {items.map((row) => {
                  const pnlUsd = row.pnl_usd;
                  const pnlPct = row.pnl_pct;
                  const pnlColor =
                    pnlUsd != null
                      ? pnlUsd >= 0
                        ? 'var(--color-profit)'
                        : 'var(--color-loss)'
                      : pnlPct != null
                        ? pnlPct >= 0
                          ? 'var(--color-profit)'
                          : 'var(--color-loss)'
                        : 'var(--color-ink-muted)';
                  return (
                    <tr key={row.id}>
                      <td>
                        <strong>{row.symbol}</strong>
                        {row.strategy_id && (
                          <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>{row.strategy_id}</div>
                        )}
                      </td>
                      <td>
                        <div style={{ display: 'flex', gap: '4px', flexWrap: 'wrap' }}>
                          <Badge variant={row.mode === 'live' ? 'active' : 'warn'}>
                            {row.mode.toUpperCase()}
                          </Badge>
                          <Badge variant="neutral">{row.source_category.toUpperCase()}</Badge>
                        </div>
                      </td>
                      <td>
                        <Badge variant={row.direction.toUpperCase() === 'BUY' ? 'profit' : 'loss'}>
                          {row.direction.toUpperCase()}
                        </Badge>
                      </td>
                      <td style={{ textAlign: 'right' }}>{row.volume ?? '—'}</td>
                      <td style={{ textAlign: 'right', fontFamily: 'var(--font-precision)', fontSize: '11px' }}>
                        {fmt.price(row.entry_price, row.symbol)}
                        {' → '}
                        {fmt.price(row.exit_price, row.symbol)}
                      </td>
                      <td style={{ textAlign: 'right', fontWeight: 700, fontFamily: 'var(--font-precision)', color: pnlColor }}>
                        <div>{fmt.usd(pnlUsd, false, 2)}</div>
                        <div style={{ fontSize: '11px' }}>{fmt.pct(pnlPct, false, 2)}</div>
                      </td>
                      <td style={{ textAlign: 'right', fontFamily: 'var(--font-precision)', fontSize: '11px' }}>
                        {fmt.num(row.mae_pips, 1)} / {fmt.num(row.mfe_pips, 1)}
                      </td>
                      <td style={{ fontSize: '11px' }}>{row.exit_reason || '—'}</td>
                      <td style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                        {row.closed_at ? new Date(row.closed_at).toISOString().slice(0, 16) : '—'}
                      </td>
                      <td style={{ textAlign: 'right' }}>
                        <TypewriterButton
                          size="sm"
                          variant="secondary"
                          onClick={() =>
                            setDossierTarget({
                              analysisId: row.analysis_id,
                              symbol: row.symbol,
                              ticket: row.ticket,
                            })
                          }
                        >
                          <FileText size={11} /> DOSSIER
                        </TypewriterButton>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}

        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            marginTop: '12px',
            paddingTop: '10px',
            borderTop: '1px solid var(--color-rule)',
            fontSize: '11px',
            fontFamily: 'var(--font-precision)',
          }}
        >
          <span>
            Page {pageNum} of {totalPages} ({total} total)
          </span>
          <div style={{ display: 'flex', gap: '8px' }}>
            <TypewriterButton
              size="sm"
              variant="secondary"
              disabled={offset <= 0 || loading}
              onClick={() => setOffset((prev) => Math.max(0, prev - PAGE_SIZE))}
            >
              <ChevronLeft size={12} /> PREV
            </TypewriterButton>
            <TypewriterButton
              size="sm"
              variant="secondary"
              disabled={offset + PAGE_SIZE >= total || loading}
              onClick={() => setOffset((prev) => prev + PAGE_SIZE)}
            >
              NEXT <ChevronRight size={12} />
            </TypewriterButton>
          </div>
        </div>
      </Card>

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
