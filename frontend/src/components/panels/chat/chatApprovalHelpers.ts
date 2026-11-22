import type { TradeApprovalRequest } from '../../ui/ApprovalModal';

export function buildApprovalRequest(action: {
  action_id: string;
  action_type: string;
  params?: Record<string, unknown>;
}): TradeApprovalRequest | null {
  const p = action.params || {};
  const sym = typeof p.symbol === 'string' ? p.symbol.trim().toUpperCase() : '';
  const vol = Number(p.volume ?? p.lot_size);
  if (!sym || !Number.isFinite(vol) || vol <= 0) return null;
  return {
    id: action.action_id,
    symbol: sym,
    direction: (String(p.direction || '').toLowerCase() === 'sell' ? 'sell' : 'buy') as 'buy' | 'sell',
    volume: vol,
    entry_price: typeof (p.entry_price ?? p.price) === 'number' ? Number(p.entry_price ?? p.price) : undefined,
    sl: typeof (p.sl ?? p.stop_loss) === 'number' ? Number(p.sl ?? p.stop_loss) : undefined,
    tp: typeof (p.tp ?? p.take_profit) === 'number' ? Number(p.tp ?? p.take_profit) : undefined,
    risk_usd: typeof p.risk_usd === 'number' ? p.risk_usd : undefined,
    risk_pct: typeof p.risk_pct === 'number' ? p.risk_pct : undefined,
    confluence_score: typeof p.confluence_score === 'number' ? p.confluence_score : undefined,
    debate_verdict: typeof p.debate_verdict === 'string' ? p.debate_verdict : undefined,
    reason: typeof p.reason === 'string' && p.reason ? p.reason : `Execute ${action.action_type}`,
    ttl_seconds: 90,
  };
}
