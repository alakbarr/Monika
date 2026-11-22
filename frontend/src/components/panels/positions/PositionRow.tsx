import React from 'react';
import { Badge } from '../../ui/Badge';
import { fmt, pipMultiplier } from '../../../lib/formatters';
import type { PositionItem as Position } from '../../../types/openapi';

export type SortField =
  | 'symbol'
  | 'direction'
  | 'volume'
  | 'entry_price'
  | 'price_current'
  | 'sl'
  | 'tp'
  | 'swap'
  | 'pnl'
  | 'opened_at';

const renderPnl = (pos: Position, unit: 'usd' | 'pips' | 'r') => {
  const pnlVal = pos.pnl ?? pos.floating_pnl ?? 0;
  const isPos = pnlVal >= 0;

  if (unit === 'usd') {
    return (
      <span style={{ color: isPos ? 'var(--color-profit)' : 'var(--color-loss)' }}>
        {isPos ? '▲ +' : '▼ −'}
        {fmt.usd(Math.abs(pnlVal))}
      </span>
    );
  }

  const mult = pipMultiplier(pos.symbol);
  const currentPrice = pos.price_current ?? pos.current_price ?? pos.entry_price;
  const priceDiff =
    pos.direction === 'buy' ? currentPrice - pos.entry_price : pos.entry_price - currentPrice;
  const pips = priceDiff * mult;

  if (unit === 'pips') {
    const pipsPositive = pips >= 0;
    return (
      <span style={{ color: pipsPositive ? 'var(--color-profit)' : 'var(--color-loss)' }}>
        {pipsPositive ? '▲ +' : '▼ −'}
        {Math.abs(pips).toFixed(1)} pips
      </span>
    );
  }

  if (pos.sl && Math.abs(pos.entry_price - pos.sl) > 0) {
    const riskDistance = Math.abs(pos.entry_price - pos.sl);
    const rMultiple = priceDiff / riskDistance;
    const rPos = rMultiple >= 0;
    return (
      <span style={{ color: rPos ? 'var(--color-profit)' : 'var(--color-loss)' }}>
        {rPos ? '▲ +' : '▼ −'}
        {Math.abs(rMultiple).toFixed(2)} R
      </span>
    );
  }

  return (
    <span style={{ color: isPos ? 'var(--color-profit)' : 'var(--color-loss)' }}>
      {isPos ? '▲ +' : '▼ −'}
      {fmt.usd(Math.abs(pnlVal))}
    </span>
  );
};

const computeRangeProgress = (pos: Position, marketPrice: number): number | null => {
  if (!pos.sl || !pos.tp || pos.sl === pos.tp) return null;
  const isBuy = pos.direction === 'buy';
  const span = isBuy ? pos.tp - pos.sl : pos.sl - pos.tp;
  if (Math.abs(span) < 1e-9) return null;
  const raw = isBuy ? ((marketPrice - pos.sl) / span) * 100 : ((pos.sl - marketPrice) / span) * 100;
  return Math.max(0, Math.min(100, raw));
};

interface PositionRowProps {
  pos: Position;
  isSelected: boolean;
  showClosed: boolean;
  pnlUnit: 'usd' | 'pips' | 'r';
  onSelect: () => void;
  onCloseClick: (pos: Position) => void;
  onEditClick: (pos: Position) => void;
  onBreakevenClick: (pos: Position) => void;
  onDossierClick: (pos: Position) => void;
}

export const PositionRow: React.FC<PositionRowProps> = ({
  pos,
  isSelected,
  showClosed,
  pnlUnit,
  onSelect,
  onCloseClick,
  onEditClick,
  onBreakevenClick,
  onDossierClick,
}) => {
  const slDist = pos.entry_price && pos.sl ? Math.abs(pos.entry_price - pos.sl) : null;
  const tpDist = pos.entry_price && pos.tp ? Math.abs(pos.entry_price - pos.tp) : null;
  const rr = slDist && tpDist && slDist > 0 ? (tpDist / slDist).toFixed(2) : null;
  const marketPrice = pos.price_current ?? pos.current_price ?? pos.entry_price;
  const rangePct = computeRangeProgress(pos, marketPrice);

  return (
    <tr
      className={isSelected ? 'retro-row-selected' : ''}
      aria-selected={isSelected}
      onClick={onSelect}
      style={{ cursor: 'pointer' }}
    >
      <td>
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          <span style={{ fontWeight: 600, color: 'var(--color-ink)' }}>{pos.symbol}</span>
          <Badge variant={pos.is_paper ? 'neutral' : 'active'}>{pos.is_paper ? 'PAPER' : 'LIVE'}</Badge>
        </div>
        {pos.mt5_ticket && (
          <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)', display: 'flex', alignItems: 'center', gap: '8px', marginTop: '3px' }}>
            <span>#{pos.mt5_ticket}</span>
            <button
              type="button"
              className="table-action-btn"
              onClick={(e) => {
                e.stopPropagation();
                onDossierClick(pos);
              }}
              style={{
                padding: '1px 6px',
                minHeight: '24px',
                fontSize: '11px',
                fontFamily: 'var(--font-mono)',
                fontWeight: 600,
                background: 'transparent',
                color: 'var(--color-ink-muted)',
                border: '1px solid var(--color-border)',
                borderRadius: '2px',
                cursor: 'pointer',
                display: 'inline-flex',
                alignItems: 'center',
              }}
              title="Inspect Decision Dossier"
            >
              DOSSIER
            </button>
          </div>
        )}
      </td>
      <td>
        <Badge variant={pos.direction === 'buy' ? 'buy' : 'sell'}>{pos.direction.toUpperCase()}</Badge>
      </td>
      <td className="tabular-nums" style={{ textAlign: 'right' }}>{fmt.lots(pos.volume)}</td>
      <td className="tabular-nums" style={{ textAlign: 'right' }}>{fmt.price(pos.entry_price, pos.symbol)}</td>
      <td className="tabular-nums" style={{ textAlign: 'right' }}>
        <div>{fmt.price(marketPrice, pos.symbol)}</div>
        {rangePct !== null && (
          <div title={`SL → TP Range Progress: ${rangePct.toFixed(0)}%`} style={{ display: 'inline-flex', alignItems: 'center', gap: '4px', marginTop: '4px' }}>
            <span style={{ fontSize: '11px', color: 'var(--color-loss)' }}>SL</span>
            <div style={{ width: '56px', height: '3px', background: 'var(--color-border)', position: 'relative', borderRadius: '1px' }}>
              <div style={{ position: 'absolute', left: 0, top: 0, bottom: 0, width: `${rangePct}%`, background: rangePct >= 50 ? 'var(--color-profit)' : 'var(--color-warning)' }} />
            </div>
            <span style={{ fontSize: '11px', color: 'var(--color-profit)' }}>TP</span>
          </div>
        )}
      </td>
      <td className="tabular-nums" style={{ color: 'var(--color-loss)', textAlign: 'right' }}>{fmt.price(pos.sl, pos.symbol)}</td>
      <td className="tabular-nums" style={{ color: 'var(--color-profit)', textAlign: 'right' }}>{fmt.price(pos.tp, pos.symbol)}</td>
      <td className="tabular-nums" style={{ color: 'var(--color-ink-soft)', fontSize: '11px', textAlign: 'right' }}>
        {pos.swap !== undefined && pos.swap !== null ? fmt.usd(pos.swap) : '—'}
      </td>
      <td style={{ textAlign: 'right', paddingRight: '12px' }}>
        <div className="tabular-nums" style={{ fontWeight: 600 }}>{renderPnl(pos, pnlUnit)}</div>
        {rr && <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)', marginTop: '2px' }}>1 : {rr} R</div>}
      </td>
      <td style={{ whiteSpace: 'nowrap', color: 'var(--color-ink-soft)', fontSize: '11px' }} title={fmt.localTooltip(pos.opened_at)}>
        {fmt.utc(pos.opened_at)} ({fmt.relativeTime(pos.opened_at)})
      </td>
      {!showClosed && (
        <td
          style={{
            textAlign: 'right',
            whiteSpace: 'nowrap',
            position: 'sticky',
            right: 0,
            background: 'var(--bg-surface, var(--color-surface))',
            zIndex: 2,
            boxShadow: '-1px 0 0 var(--border-subtle, var(--color-rule))',
            paddingLeft: '12px',
          }}
        >
          <div style={{ display: 'inline-flex', alignItems: 'center', gap: '4px' }}>
            <button
              type="button"
              className="table-action-btn"
              onClick={(e) => {
                e.stopPropagation();
                onBreakevenClick(pos);
              }}
              aria-label={`Set break even for ${pos.symbol}`}
              style={{ padding: '3px 8px', minHeight: '24px', fontSize: '11px', fontFamily: 'var(--font-mono)', fontWeight: 600, background: 'transparent', color: 'var(--color-ink)', border: '1px solid var(--color-border)', borderRadius: '2px', cursor: 'pointer', display: 'inline-flex', alignItems: 'center' }}
              title="Set Stop Loss to Break-Even"
            >
              BE
            </button>
            <button
              type="button"
              className="table-action-btn"
              onClick={(e) => {
                e.stopPropagation();
                onEditClick(pos);
              }}
              aria-label={`Modify SL/TP for ${pos.symbol}`}
              style={{ padding: '3px 8px', minHeight: '24px', fontSize: '11px', fontFamily: 'var(--font-mono)', fontWeight: 600, background: 'transparent', color: 'var(--color-ink)', border: '1px solid var(--color-border)', borderRadius: '2px', cursor: 'pointer', display: 'inline-flex', alignItems: 'center' }}
              title="Modify Stop Loss and Take Profit"
            >
              EDIT
            </button>
            <button
              type="button"
              className="table-action-btn"
              onClick={(e) => {
                e.stopPropagation();
                onCloseClick(pos);
              }}
              aria-label={`Liquidate position ${pos.symbol}`}
              style={{ padding: '3px 8px', minHeight: '24px', fontSize: '11px', fontFamily: 'var(--font-mono)', fontWeight: 600, background: 'var(--color-loss-soft)', color: 'var(--color-loss)', border: '1px solid var(--color-loss)', borderRadius: '2px', cursor: 'pointer', display: 'inline-flex', alignItems: 'center' }}
              title="Liquidate or partially close this position"
            >
              CLOSE
            </button>
          </div>
        </td>
      )}
    </tr>
  );
};
