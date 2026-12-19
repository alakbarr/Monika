import React, { useRef, useState } from 'react';
import { Skeleton } from '../ui/Skeleton';
import { ManualOrderDrawer } from '../ui/ManualOrderDrawer';
import { EmptyState } from '../ui/EmptyState';
import { useDashboardStore } from '../../store/dashboardStore';
import { fmt } from '../../lib/formatters';
import { api } from '../../lib/api';
import type { PositionItem as Position } from '../../types/openapi';
import { sounds } from '../../lib/soundEffects';
import { DecisionDossierModal } from './DecisionDossierModal';
import { PositionRow, type SortField } from './positions/PositionRow';
import { PositionModals } from './positions/PositionModals';

interface ColumnDef {
  key: SortField;
  label: string;
  align: 'left' | 'right' | 'center';
}

const COLUMNS: ColumnDef[] = [
  { key: 'symbol', label: 'Instrument', align: 'left' },
  { key: 'direction', label: 'Side', align: 'left' },
  { key: 'volume', label: 'Lots', align: 'right' },
  { key: 'entry_price', label: 'Entry', align: 'right' },
  { key: 'price_current', label: 'Mark & Range', align: 'right' },
  { key: 'sl', label: 'Stop Loss', align: 'right' },
  { key: 'tp', label: 'Take Profit', align: 'right' },
  { key: 'swap', label: 'Swap', align: 'right' },
  { key: 'pnl', label: 'Net P&L', align: 'right' },
  { key: 'opened_at', label: 'Opened', align: 'left' },
];

export const PositionsTable: React.FC = () => {
  const { positions, loading, fetchAll, wsConnected } = useDashboardStore();
  const [showClosed, setShowClosed] = useState(false);
  const [sortField, setSortField] = useState<SortField>('opened_at');
  const [sortAsc, setSortAsc] = useState(false);
  const [pnlUnit, setPnlUnit] = useState<'usd' | 'pips' | 'r'>('usd');
  const [closingPos, setClosingPos] = useState<Position | null>(null);
  const [closePercentage, setClosePercentage] = useState<number>(100);
  const [closeVolume, setCloseVolume] = useState<string>('');
  const [isClosing, setIsClosing] = useState(false);
  const [isBulkBeRunning, setIsBulkBeRunning] = useState(false);
  const [editingPos, setEditingPos] = useState<Position | null>(null);
  const [editSl, setEditSl] = useState('');
  const [editTp, setEditTp] = useState('');
  const [isModifying, setIsModifying] = useState(false);
  const [actionMsg, setActionMsg] = useState<string | null>(null);
  const [isOrderDrawerOpen, setIsOrderDrawerOpen] = useState(false);
  const [orderDrawerSymbol, setOrderDrawerSymbol] = useState('EURUSD');
  const [isBatchClosing, setIsBatchClosing] = useState(false);
  const [batchCloseConfirmOpen, setBatchCloseConfirmOpen] = useState(false);
  const [dossierPos, setDossierPos] = useState<Position | null>(null);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const closingRef = useRef(false);
  const batchClosingRef = useRef(false);
  const modifyingRef = useRef(false);
  const bulkBeRef = useRef(false);
  const beTicketsRef = useRef<Set<number>>(new Set());

  const open = positions.filter((p) => p.status === 'open');
  const closed = positions.filter((p) => p.status === 'closed');
  const displayed = showClosed ? closed : open;

  const handleSort = (field: SortField) => {
    sounds.playClick('typewriter');
    if (sortField === field) {
      setSortAsc(!sortAsc);
    } else {
      setSortField(field);
      setSortAsc(false);
    }
  };

  const handleOpenEdit = (pos: Position) => {
    sounds.playClick('typewriter');
    setEditingPos(pos);
    setEditSl(pos.sl !== null && pos.sl !== undefined ? String(pos.sl) : '');
    setEditTp(pos.tp !== null && pos.tp !== undefined ? String(pos.tp) : '');
  };

  const handleConfirmModify = async (targetPos: Position) => {
    if (modifyingRef.current) return;
    const ticket = targetPos.mt5_ticket;
    if (!ticket) {
      setActionMsg(`Position #${targetPos.id} has no MT5 ticket.`);
      setEditingPos(null);
      return;
    }
    modifyingRef.current = true;
    setIsModifying(true);
    setActionMsg(null);
    try {
      sounds.playClick('toggle');
      const slVal = editSl.trim() === '' ? undefined : Number(editSl);
      const tpVal = editTp.trim() === '' ? undefined : Number(editTp);
      await api.positionModify(ticket, {
        sl: slVal !== undefined && !isNaN(slVal) ? slVal : undefined,
        tp: tpVal !== undefined && !isNaN(tpVal) ? tpVal : undefined,
      });
      setActionMsg(`Modified SL/TP for ${targetPos.symbol} (#${ticket}) successfully.`);
      await fetchAll();
    } catch (err: unknown) {
      setActionMsg(`Failed to modify position: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      modifyingRef.current = false;
      setIsModifying(false);
      setEditingPos(null);
    }
  };

  const handleBreakeven = async (pos: Position) => {
    const ticket = pos.mt5_ticket;
    if (!ticket) {
      setActionMsg(`Position #${pos.id} has no MT5 ticket.`);
      return;
    }
    if (beTicketsRef.current.has(ticket)) return;
    beTicketsRef.current.add(ticket);
    sounds.playClick('toggle');
    try {
      await api.breakevenPosition(ticket);
      setActionMsg(`Moved SL to Break-Even for ${pos.symbol} (#${ticket}).`);
      await fetchAll();
    } catch (err: unknown) {
      setActionMsg(`Failed to set Break-Even: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      beTicketsRef.current.delete(ticket);
    }
  };

  const handleBulkBreakeven = async () => {
    if (bulkBeRef.current) return;
    bulkBeRef.current = true;
    setIsBulkBeRunning(true);
    sounds.playClick('toggle');
    try {
      const res = await api.bulkBreakeven(true);
      setActionMsg(res.message || 'Set Break-Even on profitable positions.');
      await fetchAll();
    } catch (err: unknown) {
      setActionMsg(`Bulk Break-Even failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      bulkBeRef.current = false;
      setIsBulkBeRunning(false);
    }
  };

  const handleOpenClose = (pos: Position) => {
    sounds.playClick('typewriter');
    setClosingPos(pos);
    setClosePercentage(100);
    setCloseVolume(String(pos.volume));
  };

  const handleConfirmClose = async (targetPos: Position) => {
    if (closingRef.current) return;
    closingRef.current = true;
    setIsClosing(true);
    setActionMsg(null);
    try {
      sounds.playClick('toggle');
      const volNum = closeVolume ? Number(closeVolume) : undefined;
      const isCustomPartialVol =
        typeof volNum === 'number' && Number.isFinite(volNum) && volNum > 0 && volNum < targetPos.volume;
      const usePercentage = closePercentage < 100 && !isCustomPartialVol;
      await api.closePosition({
        ticket: targetPos.mt5_ticket ?? undefined,
        position_id: targetPos.id,
        percentage: usePercentage ? closePercentage : undefined,
        volume: isCustomPartialVol ? volNum : undefined,
        reason:
          usePercentage
            ? `Manual partial close (${closePercentage}%)`
            : isCustomPartialVol
              ? `Manual partial close (${volNum} lots)`
              : 'Manual close from Dashboard',
      });
      setActionMsg(
        `Closed ${closePercentage}% of position ${targetPos.symbol} (#${targetPos.mt5_ticket || targetPos.id}) successfully.`
      );
      await fetchAll();
    } catch (err: unknown) {
      setActionMsg(`Failed to close position: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      closingRef.current = false;
      setIsClosing(false);
      setClosingPos(null);
    }
  };

  const handleConfirmBatchClose = async () => {
    if (batchClosingRef.current) return;
    batchClosingRef.current = true;
    setIsBatchClosing(true);
    setActionMsg(null);
    sounds.playClick('toggle');
    try {
      const res = await api.closeBatchPositions({ filter_type: 'all', reason: 'Emergency Close All from Dashboard' });
      const resObj = (res.result ?? {}) as { closed_count?: number };
      setActionMsg(`Closed ${resObj.closed_count ?? res.closed_count ?? 0} positions successfully.`);
      await fetchAll();
    } catch (err: unknown) {
      setActionMsg(`Batch close failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      batchClosingRef.current = false;
      setIsBatchClosing(false);
      setBatchCloseConfirmOpen(false);
    }
  };

  const sorted = [...displayed].sort((a, b) => {
    const aVal = a[sortField];
    const bVal = b[sortField];
    if (aVal === null || aVal === undefined) return 1;
    if (bVal === null || bVal === undefined) return -1;
    if (typeof aVal === 'string' && typeof bVal === 'string') {
      return sortAsc ? aVal.localeCompare(bVal) : bVal.localeCompare(aVal);
    }
    return sortAsc ? Number(aVal) - Number(bVal) : Number(bVal) - Number(aVal);
  });

  const totalLots = displayed.reduce((acc, p) => acc + (p.volume || 0), 0);
  const totalSwap = displayed.reduce((acc, p) => acc + (p.swap || 0), 0);
  const totalPnlUsd = displayed.reduce((acc, p) => acc + (p.pnl ?? 0), 0);

  const handleTableKeyDown = (e: React.KeyboardEvent) => {
    const currentIndex = sorted.findIndex((p) => p.id === selectedId);
    if (e.key === 'j' || e.key === 'ArrowDown') {
      e.preventDefault();
      setSelectedId(sorted[currentIndex < sorted.length - 1 ? currentIndex + 1 : 0].id);
    } else if (e.key === 'k' || e.key === 'ArrowUp') {
      e.preventDefault();
      setSelectedId(sorted[currentIndex > 0 ? currentIndex - 1 : sorted.length - 1].id);
    } else if (e.key === 'Escape') {
      setSelectedId(null);
    }
  };

  return (
    <div className="ws-surface">
      <div className="ws-section-head">
        <div className="ws-toolbar-group">
          <span className="ws-section-title">Position Ledger</span>
          <span className={`ws-pill ${open.length > 0 ? 'ws-pill--info' : ''}`} style={{ fontFamily: 'var(--font-mono)' }}>
            {open.length} OPEN
          </span>
          {!wsConnected && (
            <span
              className="ws-pill ws-pill--loss"
              title="WebSocket disconnected. Live prices and unbooked P&L show last known recorded values."
            >
              STALE FEED
            </span>
          )}
        </div>

        <div className="ws-toolbar-group">
          <div className="ws-seg-group" style={{ padding: '2px' }}>
            <button
              type="button"
              onClick={() => setShowClosed(false)}
              className={`ws-seg-btn ${!showClosed ? 'ws-seg-btn--active' : ''}`}
              style={{ height: '24px', padding: '0 9px', fontSize: '11.5px' }}
            >
              ACTIVE
            </button>
            <button
              type="button"
              onClick={() => setShowClosed(true)}
              className={`ws-seg-btn ${showClosed ? 'ws-seg-btn--active' : ''}`}
              style={{ height: '24px', padding: '0 9px', fontSize: '11.5px' }}
            >
              HISTORICAL
            </button>
          </div>

          <div className="ws-seg-group" style={{ padding: '2px' }}>
            {(['usd', 'pips', 'r'] as const).map((u) => (
              <button
                key={u}
                type="button"
                aria-label={u === 'usd' ? 'Show P&L in USD' : u === 'pips' ? 'Show P&L in Pips' : 'Show P&L in R-multiples'}
                onClick={() => {
                  sounds.playClick('toggle');
                  setPnlUnit(u);
                }}
                className={`ws-seg-btn ${pnlUnit === u ? 'ws-seg-btn--active' : ''}`}
                style={{ height: '24px', padding: '0 9px', fontSize: '11px', fontFamily: 'var(--font-mono)' }}
              >
                {u === 'usd' ? '$ USD' : u.toUpperCase()}
              </button>
            ))}
          </div>

          {open.length > 0 && (
            <div style={{ display: 'inline-flex', alignItems: 'center', gap: '6px' }}>
              <button
                type="button"
                disabled={isBulkBeRunning}
                onClick={handleBulkBreakeven}
                className="ws-btn-subtle"
                title="Set Break-Even on all currently profitable positions"
              >
                {isBulkBeRunning ? 'SETTING…' : 'BULK BE'}
              </button>
              <button
                type="button"
                disabled={isBatchClosing}
                onClick={() => {
                  sounds.playClick('toggle');
                  setBatchCloseConfirmOpen(true);
                }}
                className="ws-btn-subtle"
                style={{
                  borderColor: 'var(--color-loss-border)',
                  background: 'var(--color-loss-bg)',
                  color: 'var(--color-loss)',
                }}
                title="Liquidate all open positions across all instruments immediately"
              >
                {isBatchClosing ? 'CLOSING…' : 'CLOSE ALL'}
              </button>
            </div>
          )}
        </div>
      </div>

      {actionMsg && (
        <div
          style={{
            padding: '8px 14px',
            background: 'var(--color-well)',
            borderBottom: '1px solid var(--color-rule-soft)',
            fontSize: '11.5px',
            color: 'var(--color-ink)',
            fontFamily: 'var(--font-mono)',
          }}
        >
          {actionMsg}
        </div>
      )}

      {loading ? (
        <div style={{ padding: '16px', display: 'flex', flexDirection: 'column', gap: '8px' }}>
          {[1, 2, 3].map((i) => <Skeleton key={i} height="36px" />)}
        </div>
      ) : sorted.length === 0 ? (
        <EmptyState
          compact
          title="LEDGER CLEAR · 0 OPEN EXPOSURE"
          message={showClosed ? 'No closed historical positions in MT5.' : 'No active market exposure in MT5 — watching target symbols.'}
          actionLabel="+ NEW ORDER"
          onAction={() => {
            sounds.playClick('typewriter');
            setOrderDrawerSymbol('EURUSD');
            setIsOrderDrawerOpen(true);
          }}
          style={{ minHeight: '44px', padding: '14px 18px' }}
        />
      ) : (
        <div
          className="table-responsive"
          tabIndex={0}
          onKeyDown={handleTableKeyDown}
          aria-label="Positions ledger. Press J and K or arrow keys to navigate rows."
          style={{ maxHeight: '520px', overflowY: 'auto', outline: 'none' }}
        >
          <table className="ws-clean-table">
            <thead style={{ position: 'sticky', top: 0, zIndex: 10 }}>
              <tr>
                {COLUMNS.map((col) => {
                  const isSorted = sortField === col.key;
                  return (
                    <th
                      key={col.key}
                      scope="col"
                      onClick={() => handleSort(col.key)}
                      aria-sort={isSorted ? (sortAsc ? 'ascending' : 'descending') : 'none'}
                      style={{
                        textAlign: col.align,
                        color: isSorted ? 'var(--color-ink)' : 'var(--color-ink-muted)',
                        whiteSpace: 'nowrap',
                        cursor: 'pointer',
                        userSelect: 'none',
                        ...(col.key === 'pnl' ? { paddingRight: '12px' } : {}),
                      }}
                      title={`Sort by ${col.label}`}
                    >
                      <span>{col.label}</span>
                      <span style={{ marginLeft: '4px', fontSize: '10px' }}>{isSorted ? (sortAsc ? '▲' : '▼') : '▿'}</span>
                    </th>
                  );
                })}
                {!showClosed && (
                  <th
                    scope="col"
                    style={{
                      textAlign: 'right',
                      whiteSpace: 'nowrap',
                      position: 'sticky',
                      right: 0,
                      background: 'var(--color-well)',
                      zIndex: 2,
                      boxShadow: '-1px 0 0 var(--color-rule-soft)',
                      paddingLeft: '12px',
                    }}
                  >
                    Execution
                  </th>
                )}
              </tr>
            </thead>
            <tbody>
              {sorted.map((pos) => (
                <PositionRow
                  key={pos.id}
                  pos={pos}
                  isSelected={selectedId === pos.id}
                  showClosed={showClosed}
                  pnlUnit={pnlUnit}
                  onSelect={() => setSelectedId(pos.id)}
                  onCloseClick={handleOpenClose}
                  onEditClick={handleOpenEdit}
                  onBreakevenClick={handleBreakeven}
                  onDossierClick={setDossierPos}
                />
              ))}
            </tbody>
            <tfoot style={{ position: 'sticky', bottom: 0, zIndex: 8, background: 'var(--color-well)', borderTop: '1px solid var(--color-rule)' }}>
              <tr style={{ fontWeight: 600 }}>
                <td style={{ padding: '10px 14px', fontFamily: 'var(--font-mono)', fontSize: '12px' }}>TOTAL ({displayed.length})</td>
                <td style={{ padding: '10px 14px', color: 'var(--color-ink-muted)' }}>—</td>
                <td className="tabular-nums" style={{ padding: '10px 14px', textAlign: 'right', fontFamily: 'var(--font-mono)' }}>{fmt.lots(totalLots)}</td>
                <td style={{ padding: '10px 14px', textAlign: 'right', color: 'var(--color-ink-muted)' }}>—</td>
                <td style={{ padding: '10px 14px', textAlign: 'right', color: 'var(--color-ink-muted)' }}>—</td>
                <td style={{ padding: '10px 14px', textAlign: 'right', color: 'var(--color-ink-muted)' }}>—</td>
                <td style={{ padding: '10px 14px', textAlign: 'right', color: 'var(--color-ink-muted)' }}>—</td>
                <td className="tabular-nums" style={{ padding: '10px 14px', textAlign: 'right', fontSize: '11.5px', fontFamily: 'var(--font-mono)' }}>{fmt.usd(totalSwap)}</td>
                <td className="tabular-nums" style={{ padding: '10px 14px', textAlign: 'right', fontFamily: 'var(--font-mono)' }}>
                  {Math.abs(totalPnlUsd) < 0.005 ? (
                    <span style={{ color: 'var(--color-ink-muted)' }}>{fmt.usd(0)}</span>
                  ) : (
                    <span style={{ color: totalPnlUsd > 0 ? 'var(--color-gain)' : 'var(--color-loss)' }}>
                      {totalPnlUsd > 0 ? '▲ +' : '▼ −'}
                      {fmt.usd(Math.abs(totalPnlUsd))}
                    </span>
                  )}
                </td>
                <td style={{ padding: '10px 14px', color: 'var(--color-ink-muted)', fontSize: '11px' }}>—</td>
                {!showClosed && (
                  <td
                    style={{
                      padding: '10px 14px',
                      textAlign: 'right',
                      color: 'var(--color-ink-muted)',
                      position: 'sticky',
                      right: 0,
                      background: 'var(--color-well)',
                      zIndex: 2,
                      boxShadow: '-1px 0 0 var(--color-rule-soft)',
                    }}
                  >
                    —
                  </td>
                )}
              </tr>
            </tfoot>
          </table>
        </div>
      )}

      <PositionModals
        editingPos={editingPos}
        editSl={editSl}
        setEditSl={setEditSl}
        editTp={editTp}
        setEditTp={setEditTp}
        isModifying={isModifying}
        onConfirmModify={handleConfirmModify}
        onCancelModify={() => setEditingPos(null)}
        closingPos={closingPos}
        closePercentage={closePercentage}
        setClosePercentage={setClosePercentage}
        closeVolume={closeVolume}
        setCloseVolume={setCloseVolume}
        isClosing={isClosing}
        onConfirmClose={handleConfirmClose}
        onCancelClose={() => setClosingPos(null)}
        openPositions={open}
        batchCloseConfirmOpen={batchCloseConfirmOpen}
        isBatchClosing={isBatchClosing}
        onConfirmBatchClose={handleConfirmBatchClose}
        onCancelBatchClose={() => setBatchCloseConfirmOpen(false)}
      />

      <ManualOrderDrawer isOpen={isOrderDrawerOpen} initialSymbol={orderDrawerSymbol} onClose={() => setIsOrderDrawerOpen(false)} onOrderSuccess={fetchAll} />
      <DecisionDossierModal isOpen={Boolean(dossierPos)} onClose={() => setDossierPos(null)} analysisId={dossierPos?.analysis_id} symbol={dossierPos?.symbol} ticket={dossierPos?.mt5_ticket} />
    </div>
  );
};
