import React, { useEffect, useMemo, useState } from 'react';
import { ArrowLeftRight, CheckCircle2, ShieldAlert, X } from 'lucide-react';
import { api } from '../../lib/api';
import { requestNodeDirect } from '../../lib/apiClient';
import { nodeRegistry, useNodeRegistry } from '../../lib/nodeRegistry';
import type { ApplyConfigSyncResponse, ConfigSyncBundleResponse } from '../../types/openapi';

interface SyncToVpsModalProps {
  isOpen: boolean;
  onClose: () => void;
}

export const SyncToVpsModal: React.FC<SyncToVpsModalProps> = ({ isOpen, onClose }) => {
  const { nodes, activeNodeId } = useNodeRegistry();
  const targetCandidates = useMemo(
    () => nodes.filter((n) => n.nodeId !== activeNodeId),
    [nodes, activeNodeId],
  );

  const [selectedTargetId, setSelectedTargetId] = useState<string>(targetCandidates[0]?.nodeId ?? '');
  const [bundle, setBundle] = useState<ConfigSyncBundleResponse | null>(null);
  const [preview, setPreview] = useState<ApplyConfigSyncResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!isOpen) return;
    setError(null);
    setPreview(null);
    setBundle(null);
  }, [isOpen]);

  useEffect(() => {
    if (!isOpen) return;
    if (!selectedTargetId && targetCandidates[0]) {
      setSelectedTargetId(targetCandidates[0].nodeId);
    }
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener('keydown', handleKey);
    return () => window.removeEventListener('keydown', handleKey);
  }, [isOpen, onClose, selectedTargetId, targetCandidates]);

  if (!isOpen) return null;

  const targetNode = targetCandidates.find((n) => n.nodeId === selectedTargetId) ?? targetCandidates[0];
  const changedKeys = preview?.changed_keys ?? [];
  const rejectedKeys = preview?.rejected_keys ?? [];

  const runSync = async (dryRun: boolean) => {
    if (!targetNode) {
      setError('Pair at least 2 nodes (e.g. Local PC + VPS) before syncing configuration.');
      return;
    }
    const endpoint = targetNode.lastHealthyEndpoint || targetNode.endpoints[0];
    if (!endpoint) {
      setError('Selected target node has no reachable endpoint URL.');
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const exported = bundle ?? (await api.exportConfigSync());
      setBundle(exported);
      const token = (await nodeRegistry.getNodeToken(targetNode.nodeId)) || undefined;
      const res = await requestNodeDirect<ApplyConfigSyncResponse>(
        endpoint,
        '/remote/config/apply-sync',
        {
          method: 'POST',
          body: { bundle: exported, dry_run: dryRun },
          token,
          targetNodeId: targetNode.nodeId,
          certPinSha256: targetNode.certPinSha256,
        },
      );
      setPreview(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Node configuration sync failed.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Sync Configuration to VPS"
      className="swiss-modal-scrim retro-modal-scrim"
      style={{ zIndex: 10020, padding: '16px' }}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        className="ws-surface"
        style={{
          width: '100%',
          maxWidth: '520px',
          background: 'var(--color-canvas)',
          border: '1px solid var(--color-rule-strong)',
        }}
      >
        <div className="ws-section-head">
          <div className="ws-toolbar-group">
            <ArrowLeftRight size={15} color="var(--color-info)" />
            <span className="ws-section-title">ALLOWLIST SYNC TO TARGET NODE (G45)</span>
          </div>
          <button type="button" aria-label="Close Sync Modal" className="ws-icon-btn" onClick={onClose}>
            <X size={14} />
          </button>
        </div>

        <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
          <p style={{ margin: 0, fontSize: '12.5px', color: 'var(--color-ink-secondary)', lineHeight: 1.5 }}>
            Only strategy, risk bounds, asset universe, and TRADING_SOUL/MACRO_REALITY markdown sync. Environment secrets,
            database URLs, and <code>paper_trading.enabled</code> stay strictly protected by the G45 DENYLIST.
          </p>

          {targetCandidates.length === 0 ? (
            <div style={{ fontSize: '12px', fontFamily: 'var(--font-mono)', color: 'var(--color-warn)' }}>
              No secondary target node registered. Use Add Node / VPS first.
            </div>
          ) : (
            <label style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
              <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                TARGET NODE
              </span>
              <select
                aria-label="Target Sync Node"
                className="ws-select"
                value={targetNode.nodeId}
                onChange={(e) => {
                  setSelectedTargetId(e.target.value);
                  setPreview(null);
                }}
              >
                {targetCandidates.map((n) => (
                  <option key={n.nodeId} value={n.nodeId}>
                    {n.label} ({n.mode.toUpperCase()})
                  </option>
                ))}
              </select>
            </label>
          )}

          <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
            <button
              type="button"
              className="ws-btn-subtle"
              disabled={busy}
              onClick={() => void runSync(true)}
            >
              {busy ? 'Checking...' : 'Preview Sync (Dry-Run)'}
            </button>
            <button
              type="button"
              className="ws-btn-primary"
              disabled={busy || !preview}
              onClick={() => void runSync(false)}
            >
              {busy ? 'Applying...' : 'Apply Sync Now'}
            </button>
          </div>

          {preview && (
            <div
              role="status"
              style={{
                padding: '10px',
                border: '1px solid var(--color-rule)',
                borderRadius: 'var(--radius-sm)',
                fontFamily: 'var(--font-mono)',
                fontSize: '11.5px',
                display: 'flex',
                flexDirection: 'column',
                gap: '6px',
              }}
            >
              <div style={{ display: 'flex', alignItems: 'center', gap: '6px', color: preview.applied ? 'var(--color-gain)' : 'var(--color-info)' }}>
                <CheckCircle2 size={14} />
                <span>
                  {preview.applied ? 'SYNC APPLIED' : 'DRY-RUN READY'} · Changed keys: {changedKeys.length}
                </span>
              </div>
              {changedKeys.length > 0 && (
                <div>Accepted: {changedKeys.join(', ')}</div>
              )}
              {rejectedKeys.length > 0 && (
                <div style={{ display: 'flex', alignItems: 'center', gap: '5px', color: 'var(--color-warn)' }}>
                  <ShieldAlert size={13} />
                  <span>Protected / Rejected: {rejectedKeys.join(', ')}</span>
                </div>
              )}
              {preview.backup_path && <div>Backup: {preview.backup_path}</div>}
            </div>
          )}

          {error && (
            <div role="alert" style={{ fontSize: '12px', fontFamily: 'var(--font-mono)', color: 'var(--color-loss)' }}>
              {error}
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
