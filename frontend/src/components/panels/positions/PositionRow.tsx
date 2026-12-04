import React from 'react';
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

const renderSignedMetric = (val: number, formattedAbs: string, zeroThreshold: number) => {
  if (Math.abs(val) < zeroThreshold) {
    return <span style={{ color: 'var(--color-ink-muted)' }}>{formattedAbs}</span>;
  }
  const isPos = val > 0;
  return (
    <span style={{ color: isPos ? 'var(--color-gain)' : 'var(--color-loss)' }}>
      {isPos ? '▲ +' : '▼ −'}
      {formattedAbs}
    </span>
  );
};

const renderPnl = (pos: Position, unit: 'usd' | 'pips' | 'r') => {
  const pnlVal = pos.pnl ?? pos.floating_pnl ?? 0;

  if (unit === 'usd') {
    return renderSignedMetric(pnlVal, fmt.usd(Math.abs(pnlVal)), 0.005);
  }

  const mult = pipMultiplier(pos.symbol);
  const currentPrice = pos.price_current ?? pos.current_price ?? pos.entry_price;
  const priceDiff =
    pos.direction === 'buy' ? currentPrice - pos.entry_price : pos.entry_price - currentPrice;
  const pips = priceDiff * mult;

  if (unit === 'pips') {
    return renderSignedMetric(pips, `${Math.abs(pips).toFixed(1)} pips`, 0.05);
  }

  if (pos.sl && Math.abs(pos.entry_price - pos.sl) > 0) {
    const riskDistance = Math.abs(pos.entry_price - pos.sl);
    const rMultiple = priceDiff / riskDistance;
    return renderSignedMetric(rMultiple, `${Math.abs(rMultiple).toFixed(2)} R`, 0.005);
  }

  return renderSignedMetric(pnlVal, fmt.usd(Math.abs(pnlVal)), 0.005);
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
        <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
          <span style={{ fontWeight: 600, fontFamily: 'var(--font-mono)', color: 'var(--color-ink)' }}>{pos.symbol}</span>
          <span className={`ws-pill ${pos.is_paper ? '' : 'ws-pill--info'}`} style={{ fontSize: '10px', padding: '1px 6px' }}>
            {pos.is_paper ? 'PAPER' : 'LIVE'}
          </span>
        </div>
        {pos.mt5_ticket && (
          <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', display: 'flex', alignItems: 'center', gap: '6px', marginTop: '3px', fontFamily: 'var(--font-mono)' }}>
            <span>#{pos.mt5_ticket}</span>
            <button
              type="button"
              className="ws-btn-subtle"
              onClick={(e) => {
                e.stopPropagation();
                onDossierClick(pos);
              }}
              style={{
                padding: '1px 6px',
                minHeight: '20px',
                fontSize: '10.5px',
                color: 'var(--color-ink-muted)',
              }}
              title="Inspect Decision Dossier"
            >
              DOSSIER
            </button>
          </div>
        )}
      </td>
      <td>
        <span className={`ws-pill ${pos.direction === 'buy' ? 'ws-pill--gain' : 'ws-pill--loss'}`}>
          {pos.direction.toUpperCase()}
        </span>
      </td>
      <td className="tabular-nums" style={{ textAlign: 'right', fontFamily: 'var(--font-mono)' }}>{fmt.lots(pos.volume)}</td>
      <td className="tabular-nums" style={{ textAlign: 'right', fontFamily: 'var(--font-mono)' }}>{fmt.price(pos.entry_price, pos.symbol)}</td>
      <td className="tabular-nums" style={{ textAlign: 'right', fontFamily: 'var(--font-mono)' }}>
        <div>{fmt.price(marketPrice, pos.symbol)}</div>
        {rangePct !== null && (
          <div title={`SL → TP Range Progress: ${rangePct.toFixed(0)}%`} style={{ display: 'inline-flex', alignItems: 'center', gap: '4px', marginTop: '3px' }}>
            <span style={{ fontSize: '10px', color: 'var(--color-loss)' }}>SL</span>
            <div style={{ width: '52px', height: '4px', background: 'var(--color-rule-soft)', position: 'relative', borderRadius: '999px', overflow: 'hidden' }}>
              <div style={{ position: 'absolute', left: 0, top: 0, bottom: 0, width: `${rangePct}%`, background: rangePct >= 50 ? 'var(--color-gain)' : 'var(--color-warn)' }} />
            </div>
            <span style={{ fontSize: '10px', color: 'var(--color-gain)' }}>TP</span>
          </div>
        )}
      </td>
      <td className="tabular-nums" style={{ color: 'var(--color-loss)', textAlign: 'right', fontFamily: 'var(--font-mono)' }}>{fmt.price(pos.sl, pos.symbol)}</td>
      <td className="tabular-nums" style={{ color: 'var(--color-gain)', textAlign: 'right', fontFamily: 'var(--font-mono)' }}>{fmt.price(pos.tp, pos.symbol)}</td>
      <td className="tabular-nums" style={{ color: 'var(--color-ink-muted)', fontSize: '11.5px', textAlign: 'right', fontFamily: 'var(--font-mono)' }}>
        {pos.swap !== undefined && pos.swap !== null ? fmt.usd(pos.swap) : '—'}
      </td>
      <td style={{ textAlign: 'right', paddingRight: '12px' }}>
        <div className="tabular-nums" style={{ fontWeight: 600, fontFamily: 'var(--font-mono)' }}>{renderPnl(pos, pnlUnit)}</div>
        {rr && <div style={{ fontSize: '10.5px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)', marginTop: '2px' }}>1 : {rr} R</div>}
      </td>
      <td style={{ whiteSpace: 'nowrap', color: 'var(--color-ink-muted)', fontSize: '11.5px', fontFamily: 'var(--font-mono)' }} title={fmt.localTooltip(pos.opened_at)}>
        {fmt.utc(pos.opened_at)} ({fmt.relativeTime(pos.opened_at)})
      </td>
      {!showClosed && (
        <td
          style={{
            textAlign: 'right',
            whiteSpace: 'nowrap',
            position: 'sticky',
            right: 0,
            background: 'var(--color-canvas)',
            zIndex: 2,
            boxShadow: '-1px 0 0 var(--color-rule-soft)',
            paddingLeft: '12px',
          }}
        >
          <div style={{ display: 'inline-flex', alignItems: 'center', gap: '4px' }}>
            <button
              type="button"
              className="ws-btn-subtle"
              onClick={(e) => {
                e.stopPropagation();
                onBreakevenClick(pos);
              }}
              aria-label={`Set break even for ${pos.symbol}`}
              style={{ padding: '2px 8px', minHeight: '24px', fontSize: '11px', fontFamily: 'var(--font-mono)' }}
              title="Set Stop Loss to Break-Even"
            >
              BE
            </button>
            <button
              type="button"
              className="ws-btn-subtle"
              onClick={(e) => {
                e.stopPropagation();
                onEditClick(pos);
              }}
              aria-label={`Modify SL/TP for ${pos.symbol}`}
              style={{ padding: '2px 8px', minHeight: '24px', fontSize: '11px', fontFamily: 'var(--font-mono)' }}
              title="Modify Stop Loss and Take Profit"
            >
              Edit
            </button>
            <button
              type="button"
              className="ws-btn-subtle"
              onClick={(e) => {
                e.stopPropagation();
                onCloseClick(pos);
              }}
              aria-label={`Liquidate position ${pos.symbol}`}
              style={{
                padding: '2px 8px',
                minHeight: '24px',
                fontSize: '11px',
                fontFamily: 'var(--font-mono)',
                background: 'var(--color-loss-bg)',
                color: 'var(--color-loss)',
                borderColor: 'var(--color-loss-border)',
              }}
              title="Liquidate or partially close this position"
            >
              Close
            </button>
          </div>
        </td>
      )}
    </tr>
  );
};
