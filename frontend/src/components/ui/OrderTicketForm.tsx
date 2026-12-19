import React, { useEffect, useMemo, useRef, useState } from 'react';
import { AUTH_TOKEN_CHANGED_EVENT, api, getStoredToken } from '../../lib/api';
import { sounds } from '../../lib/soundEffects';
import { useDashboardStore } from '../../store/dashboardStore';
import type { ManualOrderPreviewResponse } from '../../types/openapi';
import type { DraftOrderOverlay } from '../../types/ui';
import { AlertCircle, CheckCircle2, ShieldAlert } from 'lucide-react';

export type OrderExecutionMode = 'market' | 'limit' | 'stop';

export interface OrderTicketFormProps {
  initialSymbol?: string;
  isOpen?: boolean;
  variant?: 'drawer' | 'docked';
  onCancel?: () => void;
  onOrderSuccess?: () => void;
  onSelectSymbol?: (symbol: string) => void;
  onDraftChange?: (draft: DraftOrderOverlay | null) => void;
}

const POPULAR_SYMBOLS = ['EURUSD', 'GBPUSD', 'USDJPY', 'XAUUSD', 'US30', 'NAS100', 'BTCUSD'];
const LOT_PRESETS = [0.01, 0.05, 0.1, 0.25, 0.5, 1.0];

const fieldLabelStyle: React.CSSProperties = {
  display: 'block',
  fontSize: '11px',
  fontWeight: 500,
  fontFamily: 'var(--font-sans)',
  color: 'var(--color-ink-muted)',
  marginBottom: '4px',
};

const fieldInputStyle: React.CSSProperties = {
  width: '100%',
  height: '30px',
  padding: '0 9px',
  background: 'var(--color-well)',
  border: '1px solid var(--color-rule-soft)',
  color: 'var(--color-ink)',
  fontFamily: 'var(--font-mono)',
  fontSize: '12px',
  borderRadius: '8px',
  boxSizing: 'border-box',
};

function resolveNormalizedOrderType(
  executionMode: OrderExecutionMode,
  direction: 'BUY' | 'SELL'
): string {
  if (executionMode === 'market') return 'market';
  const sidePrefix = direction === 'BUY' ? 'buy' : 'sell';
  return executionMode === 'limit' ? `${sidePrefix}_limit` : `${sidePrefix}_stop`;
}

function getPipSize(symbol: string): number {
  const s = symbol.toUpperCase();
  if (s.includes('JPY')) return 0.01;
  if (s.includes('XAU') || s.includes('XAG')) return 0.1;
  if (s.includes('BTC') || s.includes('ETH') || s.includes('US30') || s.includes('NAS')) return 1.0;
  return 0.0001;
}

export const OrderTicketForm: React.FC<OrderTicketFormProps> = ({
  initialSymbol = 'EURUSD',
  isOpen = true,
  variant = 'drawer',
  onCancel,
  onOrderSuccess,
  onSelectSymbol,
  onDraftChange,
}) => {
  const { marketQuotes, isAuthenticated } = useDashboardStore();
  const [hasToken, setHasToken] = useState<boolean>(() => Boolean(getStoredToken()));
  const [symbol, setSymbol] = useState(initialSymbol);
  const [direction, setDirection] = useState<'BUY' | 'SELL'>('BUY');
  const [executionMode, setExecutionMode] = useState<OrderExecutionMode>('market');
  const [volume, setVolume] = useState<number>(0.1);
  const [price, setPrice] = useState<string>('');
  const [sl, setSl] = useState<string>('');
  const [tp, setTp] = useState<string>('');
  const [expirationUtc, setExpirationUtc] = useState<string>('');
  const [comment, setComment] = useState<string>('Manual trade via Dashboard');
  const [submitting, setSubmitting] = useState(false);
  const [previewing, setPreviewing] = useState(false);
  const [preview, setPreview] = useState<ManualOrderPreviewResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);

  const previewTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const previewReqIdRef = useRef<number>(0);
  const previewAbortRef = useRef<AbortController | null>(null);
  const submittingRef = useRef<boolean>(false);
  const previewAuthBlocked =
    variant === 'docked' && !hasToken && !isAuthenticated;
  const isMarket = executionMode === 'market';

  useEffect(() => {
    const onTokenChanged = (ev: Event) => {
      const detail = (ev as CustomEvent<{ hasToken?: boolean }>).detail;
      setHasToken(Boolean(detail?.hasToken));
    };
    window.addEventListener(AUTH_TOKEN_CHANGED_EVENT, onTokenChanged);
    return () => window.removeEventListener(AUTH_TOKEN_CHANGED_EVENT, onTokenChanged);
  }, []);

  const normalizedOrderType = useMemo(
    () => resolveNormalizedOrderType(executionMode, direction),
    [executionMode, direction]
  );

  useEffect(() => {
    if (isOpen && initialSymbol) {
      setSymbol(initialSymbol);
      if (variant === 'drawer') {
        setError(null);
        setSuccessMsg(null);
        setPreview(null);
      }
    }
  }, [isOpen, initialSymbol, variant]);

  const parsedExpirationIso = useMemo(() => {
    if (isMarket || !expirationUtc.trim()) return undefined;
    return new Date(`${expirationUtc.trim()}Z`).toISOString();
  }, [isMarket, expirationUtc]);

  useEffect(() => {
    if (!onDraftChange) return;
    if (!isOpen) {
      onDraftChange(null);
      return;
    }
    const manualPrice = price.trim() === '' ? undefined : Number(price);
    const quoteEntry = marketQuotes[symbol.trim().toUpperCase()]?.price;
    const entryVal =
      manualPrice !== undefined && !Number.isNaN(manualPrice) && manualPrice > 0
        ? manualPrice
        : preview?.entry_price && preview.entry_price > 0
          ? preview.entry_price
          : quoteEntry;
    const slVal = sl.trim() === '' ? undefined : Number(sl);
    const tpVal = tp.trim() === '' ? undefined : Number(tp);
    onDraftChange({
      entry: entryVal ?? null,
      sl: slVal !== undefined && !Number.isNaN(slVal) ? slVal : null,
      tp: tpVal !== undefined && !Number.isNaN(tpVal) ? tpVal : null,
      direction,
      orderType: normalizedOrderType,
    });
  }, [onDraftChange, isOpen, symbol, direction, normalizedOrderType, price, sl, tp, preview, marketQuotes]);

  useEffect(() => {
    if (!isOpen || previewAuthBlocked) {
      if (previewAuthBlocked) setPreview(null);
      return;
    }
    if (previewTimerRef.current) clearTimeout(previewTimerRef.current);

    previewTimerRef.current = setTimeout(async () => {
      if (!symbol.trim() || volume <= 0) return;
      const pNum = price.trim() === '' ? undefined : Number(price);
      if (!isMarket && (pNum === undefined || Number.isNaN(pNum) || pNum <= 0)) {
        previewReqIdRef.current += 1;
        setPreview(null);
        setError(null);
        return;
      }

      const reqId = ++previewReqIdRef.current;
      const controller = new AbortController();
      previewAbortRef.current = controller;
      setPreviewing(true);
      setPreview(null);
      setError(null);
      try {
        const slNum = sl.trim() === '' ? undefined : Number(sl);
        const tpNum = tp.trim() === '' ? undefined : Number(tp);
        const res = await api.previewManualOrder(
          {
            symbol: symbol.trim().toUpperCase(),
            direction: direction.toLowerCase() as 'buy' | 'sell',
            volume,
            order_type: normalizedOrderType,
            price: pNum !== undefined && !Number.isNaN(pNum) ? pNum : undefined,
            sl: slNum !== undefined && !Number.isNaN(slNum) ? slNum : undefined,
            tp: tpNum !== undefined && !Number.isNaN(tpNum) ? tpNum : undefined,
            expiration_utc: parsedExpirationIso,
          },
          { signal: controller.signal }
        );
        if (reqId !== previewReqIdRef.current || controller.signal.aborted) return;
        setPreview(res);
      } catch (err: unknown) {
        if (
          reqId !== previewReqIdRef.current ||
          controller.signal.aborted ||
          (err instanceof Error && err.name === 'AbortError')
        ) {
          return;
        }
        setPreview(null);
        setError(err instanceof Error ? err.message : 'Preview failed — order submission blocked');
      } finally {
        if (reqId === previewReqIdRef.current) {
          setPreviewing(false);
        }
      }
    }, 350);

    return () => {
      if (previewTimerRef.current) clearTimeout(previewTimerRef.current);
      if (previewAbortRef.current) {
        previewAbortRef.current.abort();
        previewAbortRef.current = null;
      }
    };
  }, [
    isOpen,
    previewAuthBlocked,
    symbol,
    direction,
    executionMode,
    normalizedOrderType,
    isMarket,
    volume,
    price,
    sl,
    tp,
    parsedExpirationIso,
  ]);

  const applyPipOffset = (type: 'sl' | 'tp', pips: number) => {
    const sym = symbol.trim().toUpperCase();
    const quotePrice = marketQuotes[sym]?.price;
    const manualPrice = price.trim() ? Number(price) : NaN;
    const entryPrice = !Number.isNaN(manualPrice) && manualPrice > 0 ? manualPrice : quotePrice;

    if (!entryPrice || entryPrice <= 0) {
      setError(
        `Live market price for ${sym} is not yet available. Enter an Entry Price manually to calculate SL/TP pips.`
      );
      return;
    }

    const offset = pips * getPipSize(sym);
    const digits = sym.includes('JPY') ? 3 : sym.includes('XAU') ? 2 : sym.includes('BTC') ? 1 : 5;
    let targetVal: number;
    if (type === 'sl') {
      targetVal = direction === 'BUY' ? entryPrice - offset : entryPrice + offset;
      setSl(targetVal.toFixed(digits));
    } else {
      targetVal = direction === 'BUY' ? entryPrice + offset : entryPrice - offset;
      setTp(targetVal.toFixed(digits));
    }
    setError(null);
    sounds.playClick('typewriter');
  };

  const canSubmit = Boolean(preview && preview.risk_gate_allowed && preview.preview_token);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (submittingRef.current) return;
    if (!canSubmit || !preview?.preview_token) {
      setError('Order blocked: valid RiskGate preview and HMAC token required.');
      return;
    }
    submittingRef.current = true;
    setSubmitting(true);
    setError(null);
    setSuccessMsg(null);
    sounds.playClick('toggle');
    try {
      const pVal = price.trim() === '' ? undefined : Number(price);
      const slVal = sl.trim() === '' ? undefined : Number(sl);
      const tpVal = tp.trim() === '' ? undefined : Number(tp);
      const res = await api.submitManualOrder({
        symbol: symbol.trim().toUpperCase(),
        direction: direction.toLowerCase() as 'buy' | 'sell',
        volume,
        order_type: normalizedOrderType,
        price: pVal !== undefined && !Number.isNaN(pVal) ? pVal : undefined,
        sl: slVal !== undefined && !Number.isNaN(slVal) ? slVal : undefined,
        tp: tpVal !== undefined && !Number.isNaN(tpVal) ? tpVal : undefined,
        expiration_utc: parsedExpirationIso ?? null,
        comment: comment.trim() || 'Manual trade',
        preview_token: preview.preview_token,
        token_expires_at: preview.expires_at as unknown as number,
      });

      if (res.status === 'ok' || res.status === 'success') {
        const ticketDisplay = res.ticket || 'Placed';
        setPreview(null);
        setSuccessMsg(
          isMarket
            ? `Order executed successfully! Ticket: ${ticketDisplay}`
            : `Pending ${normalizedOrderType.toUpperCase()} placed! Ticket: ${ticketDisplay}`
        );
        onOrderSuccess?.();
      } else {
        const resultErr = typeof res.result?.error === 'string' ? res.result.error : undefined;
        setError(res.message || resultErr || 'Order execution rejected.');
      }
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to submit manual order.');
    } finally {
      submittingRef.current = false;
      setSubmitting(false);
    }
  };

  const isSubmitDisabled = submitting || previewing || !canSubmit;

  return (
    <form onSubmit={handleSubmit} style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
      <div>
        <label style={fieldLabelStyle}>Symbol</label>
        <input
          type="text"
          value={symbol}
          onChange={(e) => {
            const val = e.target.value.toUpperCase();
            setSymbol(val);
            onSelectSymbol?.(val);
          }}
          style={{ ...fieldInputStyle, fontWeight: 700 }}
          required
        />
        <div
          style={{
            display: 'flex',
            gap: '4px',
            marginTop: '5px',
            overflowX: 'auto',
            scrollbarWidth: 'none',
          }}
        >
          {POPULAR_SYMBOLS.map((s) => (
            <button
              key={s}
              type="button"
              onClick={() => {
                setSymbol(s);
                onSelectSymbol?.(s);
                sounds.playClick('typewriter');
              }}
              className={`ws-chip ${symbol === s ? 'ws-chip--active' : ''}`}
              style={{
                height: '22px',
                minHeight: '22px',
                padding: '0 7px',
                fontSize: '10.5px',
                fontFamily: 'var(--font-mono)',
                flexShrink: 0,
              }}
            >
              {s}
            </button>
          ))}
        </div>
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '8px' }}>
        <div>
          <label style={fieldLabelStyle}>Side</label>
          <div style={{ display: 'flex', gap: '5px' }}>
            <button
              type="button"
              onClick={() => {
                setDirection('BUY');
                sounds.playClick('typewriter');
              }}
              style={{
                flex: 1,
                height: '32px',
                borderRadius: '8px',
                fontSize: '12px',
                fontWeight: 700,
                fontFamily: 'var(--font-sans)',
                cursor: 'pointer',
                border: `1px solid ${direction === 'BUY' ? 'var(--color-gain-border)' : 'var(--color-rule-soft)'}`,
                background: direction === 'BUY' ? 'var(--color-gain-bg)' : 'var(--color-well)',
                color: direction === 'BUY' ? 'var(--color-gain)' : 'var(--color-ink-muted)',
              }}
            >
              BUY
            </button>
            <button
              type="button"
              onClick={() => {
                setDirection('SELL');
                sounds.playClick('typewriter');
              }}
              style={{
                flex: 1,
                height: '32px',
                borderRadius: '8px',
                fontSize: '12px',
                fontWeight: 700,
                fontFamily: 'var(--font-sans)',
                cursor: 'pointer',
                border: `1px solid ${direction === 'SELL' ? 'var(--color-loss-border)' : 'var(--color-rule-soft)'}`,
                background: direction === 'SELL' ? 'var(--color-loss-bg)' : 'var(--color-well)',
                color: direction === 'SELL' ? 'var(--color-loss)' : 'var(--color-ink-muted)',
              }}
            >
              SELL
            </button>
          </div>
        </div>

        <div>
          <label style={fieldLabelStyle}>Order Type</label>
          <select
            aria-label="Order Execution Type"
            className="ws-select"
            value={executionMode}
            onChange={(e) => {
              setExecutionMode(e.target.value as OrderExecutionMode);
              sounds.playClick('typewriter');
            }}
            style={{ width: '100%', height: '32px', fontSize: '12px' }}
          >
            <option value="market">Market (Instant)</option>
            <option value="limit">{direction === 'BUY' ? 'Buy Limit' : 'Sell Limit'}</option>
            <option value="stop">{direction === 'BUY' ? 'Buy Stop' : 'Sell Stop'}</option>
          </select>
        </div>
      </div>

      <div>
        <label style={fieldLabelStyle}>Lot Volume</label>
        <input
          type="number"
          step="0.01"
          min="0.01"
          max="50"
          value={volume}
          onChange={(e) => setVolume(Math.max(0.01, Number(e.target.value) || 0.01))}
          style={fieldInputStyle}
          required
        />
        <div style={{ display: 'flex', gap: '4px', marginTop: '5px' }}>
          {LOT_PRESETS.map((v) => (
            <button
              key={v}
              type="button"
              onClick={() => {
                setVolume(v);
                sounds.playClick('typewriter');
              }}
              className={`ws-chip ${volume === v ? 'ws-chip--active' : ''}`}
              style={{
                flex: 1,
                height: '22px',
                minHeight: '22px',
                padding: '0 4px',
                fontSize: '10.5px',
                fontFamily: 'var(--font-mono)',
                textAlign: 'center',
              }}
            >
              {v}
            </button>
          ))}
        </div>
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: '6px' }}>
        <div>
          <label style={fieldLabelStyle}>{isMarket ? 'Entry' : 'Trigger'}</label>
          <input
            type="number"
            step="0.00001"
            placeholder={isMarket ? 'Market' : 'Required Trigger'}
            value={price}
            onChange={(e) => setPrice(e.target.value)}
            style={{ ...fieldInputStyle, padding: '0 7px', fontSize: '11.5px' }}
          />
        </div>
        <div>
          <label style={fieldLabelStyle}>Stop Loss</label>
          <input
            type="number"
            step="0.00001"
            placeholder="Optional SL"
            value={sl}
            onChange={(e) => setSl(e.target.value)}
            style={{ ...fieldInputStyle, padding: '0 7px', fontSize: '11.5px', color: 'var(--color-loss)' }}
          />
          <div style={{ display: 'flex', gap: '2px', marginTop: '4px' }}>
            {[15, 20, 25, 40].map((pips) => (
              <button
                key={pips}
                type="button"
                onClick={() => applyPipOffset('sl', pips)}
                style={{
                  flex: 1,
                  height: '20px',
                  minHeight: '20px',
                  minWidth: '20px',
                  padding: 0,
                  fontSize: '10px',
                  fontFamily: 'var(--font-mono)',
                  borderRadius: '5px',
                  border: '1px solid var(--color-rule-soft)',
                  background: 'var(--color-well)',
                  color: 'var(--color-ink-muted)',
                  cursor: 'pointer',
                }}
              >
                {pips}p
              </button>
            ))}
          </div>
        </div>
        <div>
          <label style={fieldLabelStyle}>Take Profit</label>
          <input
            type="number"
            step="0.00001"
            placeholder="Optional TP"
            value={tp}
            onChange={(e) => setTp(e.target.value)}
            style={{ ...fieldInputStyle, padding: '0 7px', fontSize: '11.5px', color: 'var(--color-gain)' }}
          />
          <div style={{ display: 'flex', gap: '2px', marginTop: '4px' }}>
            {[40, 60, 80, 120].map((pips) => (
              <button
                key={pips}
                type="button"
                onClick={() => applyPipOffset('tp', pips)}
                style={{
                  flex: 1,
                  height: '20px',
                  minHeight: '20px',
                  minWidth: '20px',
                  padding: 0,
                  fontSize: '10px',
                  fontFamily: 'var(--font-mono)',
                  borderRadius: '5px',
                  border: '1px solid var(--color-rule-soft)',
                  background: 'var(--color-well)',
                  color: 'var(--color-ink-muted)',
                  cursor: 'pointer',
                }}
              >
                {pips}p
              </button>
            ))}
          </div>
        </div>
      </div>

      {!isMarket && (
        <div>
          <label style={fieldLabelStyle}>GTD Expiration (UTC, Optional)</label>
          <input
            type="datetime-local"
            aria-label="GTD Expiration UTC"
            value={expirationUtc}
            onChange={(e) => setExpirationUtc(e.target.value)}
            style={fieldInputStyle}
          />
        </div>
      )}

      <div>
        <label style={fieldLabelStyle}>Comment</label>
        <input
          type="text"
          value={comment}
          onChange={(e) => setComment(e.target.value)}
          style={{ ...fieldInputStyle, fontFamily: 'var(--font-sans)' }}
        />
      </div>

      <div
        className="ws-mini-card"
        style={{
          padding: '9px 11px',
          borderColor: preview
            ? preview.risk_gate_allowed
              ? 'var(--color-gain-border)'
              : 'var(--color-loss-border)'
            : undefined,
          background: preview
            ? preview.risk_gate_allowed
              ? 'var(--color-gain-bg)'
              : 'var(--color-loss-bg)'
            : 'var(--color-well)',
          fontSize: '11px',
        }}
      >
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '6px' }}>
          <span style={{ color: 'var(--color-ink-muted)', fontWeight: 600, fontFamily: 'var(--font-mono)', fontSize: '10.5px' }}>
            RISKGATE ({normalizedOrderType.toUpperCase()})
          </span>
          {previewing ? (
            <span className="ws-pill ws-pill--warn">Evaluating...</span>
          ) : preview ? (
            preview.risk_gate_allowed ? (
              <span className="ws-pill ws-pill--gain">APPROVED (READY)</span>
            ) : (
              <span className="ws-pill ws-pill--loss">
                <ShieldAlert size={11} /> BLOCKED
              </span>
            )
          ) : previewAuthBlocked ? (
            <button
              type="button"
              onClick={() => window.dispatchEvent(new CustomEvent('monika:auth-error'))}
              className="ws-btn-subtle"
              style={{
                borderColor: 'var(--color-warn-border)',
                color: 'var(--color-warn)',
                background: 'var(--color-warn-bg)',
                fontSize: '10.5px',
                fontWeight: 600,
                padding: '2px 8px',
                minHeight: '22px',
              }}
            >
              UNLOCK ORDER DESK
            </button>
          ) : (
            <span style={{ color: 'var(--color-ink-muted)', fontSize: '11px' }}>
              {!isMarket && !price.trim() ? 'Enter trigger price for preview' : 'Waiting input...'}
            </span>
          )}
        </div>
        {preview && (
          <div
            className="tabular-nums"
            style={{
              display: 'grid',
              gridTemplateColumns: '1fr 1fr 1fr',
              gap: '6px',
              marginTop: '6px',
              color: 'var(--color-ink)',
              fontFamily: 'var(--font-mono)',
            }}
          >
            <div>Risk: <b>${preview.estimated_risk_usd?.toFixed(2) ?? '0.00'}</b></div>
            <div>Reward: <b>${preview.estimated_reward_usd?.toFixed(2) ?? '0.00'}</b></div>
            <div>RR: <b>{preview.rr_ratio ? `${preview.rr_ratio}:1` : 'N/A'}</b></div>
          </div>
        )}
        {preview && !preview.risk_gate_allowed && preview.risk_gate_reason && (
          <div style={{ marginTop: '5px', color: 'var(--color-loss)', fontSize: '11px' }}>
            Reason: {preview.risk_gate_reason}
          </div>
        )}
      </div>

      {error && (
        <div
          style={{
            padding: '7px 10px',
            background: 'var(--color-loss-bg)',
            border: '1px solid var(--color-loss-border)',
            borderRadius: '8px',
            color: 'var(--color-loss)',
            fontSize: '11.5px',
            display: 'flex',
            alignItems: 'center',
            gap: '6px',
          }}
        >
          <AlertCircle size={13} style={{ flexShrink: 0 }} /> {error}
        </div>
      )}

      {successMsg && (
        <div
          style={{
            padding: '7px 10px',
            background: 'var(--color-gain-bg)',
            border: '1px solid var(--color-gain-border)',
            borderRadius: '8px',
            color: 'var(--color-gain)',
            fontSize: '11.5px',
            display: 'flex',
            alignItems: 'center',
            gap: '6px',
          }}
        >
          <CheckCircle2 size={13} style={{ flexShrink: 0 }} /> {successMsg}
        </div>
      )}

      <div style={{ display: 'flex', gap: '8px', justifyContent: 'flex-end', marginTop: '2px' }}>
        {onCancel && (
          <button
            type="button"
            className="ws-btn-subtle"
            style={{ height: '34px', padding: '0 14px', borderRadius: '8px' }}
            onClick={onCancel}
            disabled={submitting}
          >
            CANCEL
          </button>
        )}
        <button
          type="submit"
          disabled={isSubmitDisabled}
          style={{
            flex: onCancel ? undefined : 1,
            height: '34px',
            padding: '0 16px',
            borderRadius: '8px',
            border: 'none',
            background: direction === 'BUY' ? 'var(--color-gain)' : 'var(--color-loss)',
            color: '#ffffff',
            fontFamily: 'var(--font-sans)',
            fontSize: '12px',
            fontWeight: 600,
            cursor: isSubmitDisabled ? 'not-allowed' : 'pointer',
            opacity: isSubmitDisabled ? 0.45 : 1,
          }}
        >
          {submitting
            ? 'EXECUTING...'
            : isMarket
              ? `SUBMIT ${direction} ${volume} LOTS`
              : `SUBMIT ${direction} ${executionMode.toUpperCase()} ${volume} LOTS`}
        </button>
      </div>
    </form>
  );
};
