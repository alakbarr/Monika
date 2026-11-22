import React from 'react';
import { Badge } from '../../ui/Badge';
import { TypewriterButton } from '../../ui/TypewriterButton';
import type { TradeApprovalRequest } from '../../ui/ApprovalModal';
import { Check, X, ShieldCheck, Maximize2 } from 'lucide-react';
import { buildApprovalRequest } from './chatApprovalHelpers';

interface ChatApprovalCardProps {
  pendingAction: { action_id: string; action_type: string; params?: Record<string, unknown> };
  msgTimestamp: string;
  nowMs: number;
  isOperatorOrAdmin: boolean;
  onApproval: (actionId: string, decision: 'allow_once' | 'allow_session' | 'deny') => void;
  onExpandModal: (req: TradeApprovalRequest) => void;
}

export const ChatApprovalCard: React.FC<ChatApprovalCardProps> = ({
  pendingAction,
  msgTimestamp,
  nowMs,
  isOperatorOrAdmin,
  onApproval,
  onExpandModal,
}) => {
  const approvalReq = buildApprovalRequest(pendingAction);
  const createdMs = Date.parse(msgTimestamp);
  const elapsedSec = Number.isFinite(createdMs) ? Math.max(0, Math.floor((nowMs - createdMs) / 1000)) : 0;
  const remainingSec = Math.max(0, 90 - elapsedSec);
  const isExpired = remainingSec === 0;
  const canAuthorize = isOperatorOrAdmin && !isExpired && approvalReq !== null;

  return (
    <div style={{ marginTop: '14px', padding: '14px', background: 'var(--color-paper)', border: '1px solid var(--color-rule-strong)', color: 'var(--color-ink)', fontFamily: 'var(--font-precision)', display: 'flex', flexDirection: 'column', gap: '8px' }}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
        <span className="editorial-kicker" style={{ color: 'var(--color-accent)' }}>HITL — ORDER AUTHORIZATION SLIP</span>
        <Badge variant={isExpired ? 'loss' : 'warn'}>{isExpired ? 'EXPIRED' : `EXPIRES ${remainingSec}S`}</Badge>
      </div>

      {!approvalReq && (
        <div style={{ fontSize: '11px', color: 'var(--color-ledger-red)', fontWeight: 700 }}>
          Proposal blocked (Fail-Closed): missing valid instrument symbol or positive volume.
        </div>
      )}

      <div style={{ fontSize: '11px', color: 'var(--color-ink)', fontFamily: 'var(--font-precision)', lineHeight: 1.5, display: 'flex', flexDirection: 'column', gap: '6px' }}>
        <div><strong>ACTION:</strong> {pendingAction.action_type.toUpperCase()}</div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px' }}>
          {Object.entries(pendingAction.params || {}).map(([pk, pv]) => (
            <span key={pk} style={{ padding: '2px 8px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', borderRadius: '2px', fontSize: '11px' }}>
              <strong style={{ color: 'var(--color-ink-muted)', textTransform: 'uppercase' }}>{pk}:</strong>{' '}
              {typeof pv === 'object' && pv !== null ? JSON.stringify(pv) : String(pv ?? '—')}
            </span>
          ))}
        </div>
      </div>

      <div style={{ display: 'flex', gap: '8px', marginTop: '6px', flexWrap: 'wrap' }}>
        <TypewriterButton size="sm" variant="primary" onClick={() => onApproval(pendingAction.action_id, 'allow_once')} disabled={!canAuthorize}>
          <Check size={12} /> AUTHORIZE ONCE
        </TypewriterButton>
        <TypewriterButton size="sm" onClick={() => onApproval(pendingAction.action_id, 'allow_session')} disabled={!canAuthorize}>
          <ShieldCheck size={12} /> 4H SESSION PERMIT
        </TypewriterButton>
        <TypewriterButton size="sm" onClick={() => { if (approvalReq) onExpandModal(approvalReq); }} disabled={!approvalReq} title="Open interactive R:R ladder and order review modal">
          <Maximize2 size={12} /> EXPAND ORDER LADDER
        </TypewriterButton>
        <TypewriterButton size="sm" variant="danger" onClick={() => onApproval(pendingAction.action_id, 'deny')} disabled={!isOperatorOrAdmin}>
          <X size={12} /> REJECT PROPOSAL
        </TypewriterButton>
      </div>

      {!isOperatorOrAdmin && (
        <span style={{ fontSize: '11px', color: 'var(--color-ledger-red)' }}>
          * Operator or Admin privileges required to authorize trade execution.
        </span>
      )}
    </div>
  );
};
