import React, { useState } from 'react';
import { WindowFrame } from '../ui/WindowFrame';
import { Badge } from '../ui/Badge';
import { Skeleton } from '../ui/Skeleton';
import { FloppyDiskIcon } from '../ui/Icons';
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
  align?: 'left' | 'right' | 'center';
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

  const handleConfirmModify = async () => {
    if (!editingPos) return;
    const ticket = editingPos.mt5_ticket;
    if (!ticket) {
      setActionMsg(`Position #${editingPos.id} has no MT5 ticket.`);
      setEditingPos(null);
      return;
    }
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
      setActionMsg(`Modified SL/TP for ${editingPos.symbol} (#${ticket}) successfully.`);
      await fetchAll();
    } catch (err: unknown) {
      setActionMsg(`Failed to modify position: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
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
    sounds.playClick('toggle');
    try {
      await api.breakevenPosition(ticket);
      setActionMsg(`Moved SL to Break-Even for ${pos.symbol} (#${ticket}).`);
      await fetchAll();
    } catch (err: unknown) {
      setActionMsg(`Failed to set Break-Even: ${err instanceof Error ? err.message : String(err)}`);
    }
  };

  const handleBulkBreakeven = async () => {
    setIsBulkBeRunning(true);
    sounds.playClick('toggle');
    try {
      const res = await api.bulkBreakeven(true);
      setActionMsg(res.message || 'Set Break-Even on profitable positions.');
      await fetchAll();
    } catch (err: unknown) {
      setActionMsg(`Bulk Break-Even failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setIsBulkBeRunning(false);
    }
  };

  const handleOpenClose = (pos: Position) => {
    sounds.playClick('typewriter');
    setClosingPos(pos);
    setClosePercentage(100);
    setCloseVolume(String(pos.volume));
  };

  const handleConfirmClose = async () => {
    if (!closingPos) return;
    setIsClosing(true);
    setActionMsg(null);
    try {
      sounds.playClick('toggle');
      const volNum = closeVolume ? Number(closeVolume) : undefined;
      const isCustomPartialVol =
        typeof volNum === 'number' && Number.isFinite(volNum) && volNum > 0 && volNum < closingPos.volume;
      const usePercentage = closePercentage < 100 && !isCustomPartialVol;
      await api.closePosition({
        ticket: closingPos.mt5_ticket ?? undefined,
        position_id: closingPos.id,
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
        `Closed ${closePercentage}% of position ${closingPos.symbol} (#${closingPos.mt5_ticket || closingPos.id}) successfully.`
      );
      await fetchAll();
    } catch (err: unknown) {
      setActionMsg(`Failed to close position: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setIsClosing(false);
      setClosingPos(null);
    }
  };

  const handleConfirmBatchClose = async () => {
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
    if (sorted.length === 0) return;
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
    <WindowFrame
      title="POSITION LEDGER"
      icon={<FloppyDiskIcon size={16} />}
      toolbar={
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', width: '100%', flexWrap: 'wrap', gap: '8px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <div style={{ display: 'inline-flex', border: '1px solid var(--color-border)', borderRadius: '2px', overflow: 'hidden' }}>
              <button
                type="button"
                onClick={() => setShowClosed(false)}
                style={{ padding: '3px 10px', minHeight: '24px', fontSize: '11px', fontFamily: 'var(--font-mono)', fontWeight: !showClosed ? 600 : 500, background: !showClosed ? 'var(--color-ink)' : 'transparent', color: !showClosed ? 'var(--color-surface)' : 'var(--color-ink-muted)', border: 'none', borderRight: '1px solid var(--color-border)', cursor: 'pointer', display: 'inline-flex', alignItems: 'center' }}
              >
                ACTIVE
              </button>
              <button
                type="button"
                onClick={() => setShowClosed(true)}
                style={{ padding: '3px 10px', minHeight: '24px', fontSize: '11px', fontFamily: 'var(--font-mono)', fontWeight: showClosed ? 600 : 500, background: showClosed ? 'var(--color-ink)' : 'transparent', color: showClosed ? 'var(--color-surface)' : 'var(--color-ink-muted)', border: 'none', cursor: 'pointer', display: 'inline-flex', alignItems: 'center' }}
              >
                HISTORICAL
              </button>
            </div>

            <div style={{ display: 'inline-flex', border: '1px solid var(--color-border)', borderRadius: '2px', overflow: 'hidden' }}>
              {(['usd', 'pips', 'r'] as const).map((u) => (
                <button
                  key={u}
                  type="button"
                  aria-label={u === 'usd' ? 'Show P&L in USD' : u === 'pips' ? 'Show P&L in Pips' : 'Show P&L in R-multiples'}
                  onClick={() => {
                    sounds.playClick('toggle');
                    setPnlUnit(u);
                  }}
                  style={{ padding: '4px 10px', minWidth: '28px', minHeight: '24px', fontSize: '11px', fontFamily: 'var(--font-mono)', fontWeight: pnlUnit === u ? 600 : 500, background: pnlUnit === u ? 'var(--color-ink)' : 'transparent', color: pnlUnit === u ? 'var(--color-surface)' : 'var(--color-ink-muted)', border: 'none', borderRight: u !== 'r' ? '1px solid var(--color-border)' : 'none', cursor: 'pointer', textTransform: 'uppercase', display: 'inline-flex', alignItems: 'center', justifyContent: 'center' }}
                >
                  {u === 'usd' ? '$ USD' : u.toUpperCase()}
                </button>
              ))}
            </div>

            <Badge variant={open.length > 0 ? 'active' : 'neutral'}>{open.length} OPEN</Badge>

            {!wsConnected && (
              <span
                style={{ padding: '2px 8px', fontSize: '11px', fontWeight: 600, fontFamily: 'var(--font-mono)', background: 'var(--color-loss-soft)', color: 'var(--color-loss)', border: '1px solid var(--color-loss)', borderRadius: '2px', letterSpacing: '0.04em' }}
                title="WebSocket disconnected. Live prices and unbooked P&L show last known recorded values."
              >
                STALE FEED
              </span>
            )}
          </div>

          {open.length > 0 && (
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <button type="button" disabled={isBulkBeRunning} onClick={handleBulkBreakeven} className="editorial-btn" style={{ padding: '4px 10px' }} title="Set Break-Even on all currently profitable positions">
                {isBulkBeRunning ? 'SETTING…' : 'BULK BE'}
              </button>
              <button
                type="button"
                disabled={isBatchClosing}
                onClick={() => {
                  sounds.playClick('toggle');
                  setBatchCloseConfirmOpen(true);
                }}
                className="editorial-btn editorial-btn-danger"
                style={{ padding: '4px 10px' }}
                title="Liquidate all open positions across all instruments immediately"
              >
                {isBatchClosing ? 'CLOSING…' : 'CLOSE ALL'}
              </button>
            </div>
          )}
        </div>
      }
      padding="0"
    >
      {actionMsg && (
        <div style={{ padding: '8px 14px', background: 'var(--color-surface-well)', borderBottom: '1px solid var(--color-border)', fontSize: '11px', color: 'var(--color-ink)', fontFamily: 'var(--font-mono)' }}>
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
          icon={<FloppyDiskIcon size={16} />}
          actionLabel="+ NEW ORDER"
          onAction={() => {
            sounds.playClick('typewriter');
            setOrderDrawerSymbol('EURUSD');
            setIsOrderDrawerOpen(true);
          }}
          style={{ minHeight: '44px', padding: '14px 18px' }}
        />
      ) : (
        <div className="table-responsive" tabIndex={0} onKeyDown={handleTableKeyDown} aria-label="Positions ledger. Press J and K or arrow keys to navigate rows." style={{ maxHeight: '520px', overflowY: 'auto', outline: 'none' }}>
          <table className="ledger-table">
            <thead style={{ position: 'sticky', top: 0, zIndex: 10, background: 'var(--color-surface)' }}>
              <tr>
                {COLUMNS.map((col) => {
                  const isSorted = sortField === col.key;
                  return (
                    <th
                      key={col.key}
                      scope="col"
                      onClick={() => handleSort(col.key)}
                      aria-sort={isSorted ? (sortAsc ? 'ascending' : 'descending') : 'none'}
                      style={{ textAlign: col.align || 'left', color: isSorted ? 'var(--color-ink)' : 'var(--color-ink-muted)', whiteSpace: 'nowrap', cursor: 'pointer', userSelect: 'none', ...(col.key === 'pnl' ? { paddingRight: '12px' } : {}) }}
                      title={`Sort by ${col.label}`}
                    >
                      <span>{col.label}</span>
                      <span style={{ marginLeft: '4px', fontSize: '11px' }}>{isSorted ? (sortAsc ? '▲' : '▼') : '▿'}</span>
                    </th>
                  );
                })}
                {!showClosed && (
                  <th scope="col" style={{ textAlign: 'right', whiteSpace: 'nowrap', position: 'sticky', right: 0, background: 'var(--bg-surface, var(--color-surface))', zIndex: 2, boxShadow: '-1px 0 0 var(--border-subtle, var(--color-rule))', paddingLeft: '12px' }}>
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
            <tfoot style={{ position: 'sticky', bottom: 0, zIndex: 8, background: 'var(--color-surface-well)', borderTop: '1px solid var(--color-border-strong)' }}>
              <tr style={{ fontWeight: 600 }}>
                <td style={{ padding: '10px 12px' }}>TOTAL ({displayed.length})</td>
                <td style={{ padding: '10px 12px' }}>—</td>
                <td className="tabular-nums" style={{ padding: '10px 12px', textAlign: 'right' }}>{fmt.lots(totalLots)}</td>
                <td style={{ padding: '10px 12px', textAlign: 'right', color: 'var(--color-ink-soft)' }}>—</td>
                <td style={{ padding: '10px 12px', textAlign: 'right', color: 'var(--color-ink-soft)' }}>—</td>
                <td style={{ padding: '10px 12px', textAlign: 'right', color: 'var(--color-ink-soft)' }}>—</td>
                <td style={{ padding: '10px 12px', textAlign: 'right', color: 'var(--color-ink-soft)' }}>—</td>
                <td className="tabular-nums" style={{ padding: '10px 12px', textAlign: 'right', fontSize: '11px' }}>{fmt.usd(totalSwap)}</td>
                <td className="tabular-nums" style={{ padding: '10px 12px', textAlign: 'right' }}>
                  <span style={{ color: totalPnlUsd >= 0 ? 'var(--color-profit)' : 'var(--color-loss)' }}>
                    {totalPnlUsd >= 0 ? '▲ +' : '▼ −'}
                    {fmt.usd(Math.abs(totalPnlUsd))}
                  </span>
                </td>
                <td style={{ padding: '10px 12px', color: 'var(--color-ink-soft)', fontSize: '11px' }}>—</td>
                {!showClosed && (
                  <td style={{ padding: '10px 12px', textAlign: 'right', color: 'var(--color-ink-soft)', position: 'sticky', right: 0, background: 'var(--bg-surface, var(--color-surface-well))', zIndex: 2, boxShadow: '-1px 0 0 var(--border-subtle, var(--color-rule))' }}>—</td>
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
    </WindowFrame>
  );
};
