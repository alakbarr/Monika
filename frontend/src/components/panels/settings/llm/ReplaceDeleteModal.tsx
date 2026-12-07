import React, { useMemo, useState } from 'react';
import { X } from 'lucide-react';
import { api } from '../../../../lib/api';
import { formatErrorMessage } from '../../../../lib/safeCollection';
import type { ModelCatalogEntryItem } from '../../../../types/openapi';

interface ReplaceDeleteModalProps {
  targetModel: ModelCatalogEntryItem | null;
  catalogModels: ModelCatalogEntryItem[];
  onClose: () => void;
  onDeleted: (msg: string) => Promise<void>;
  onError: (msg: string) => void;
}

export const ReplaceDeleteModal: React.FC<ReplaceDeleteModalProps> = ({
  targetModel,
  catalogModels,
  onClose,
  onDeleted,
  onError,
}) => {
  const candidates = useMemo(
    () => catalogModels.filter((m) => m.model_id !== targetModel?.model_id),
    [catalogModels, targetModel],
  );
  const [replacementId, setReplacementId] = useState('');
  const [busy, setBusy] = useState(false);

  if (!targetModel) return null;

  const selectedReplacement = candidates.some((c) => c.model_id === replacementId)
    ? replacementId
    : candidates[0]?.model_id || '';

  const handleConfirm = async () => {
    setBusy(true);
    try {
      await api.deleteCustomModel(targetModel.model_id, selectedReplacement);
      onClose();
      await onDeleted(`Replaced references and deleted '${targetModel.model_id}' -> '${selectedReplacement}'.`);
    } catch (err) {
      onError(formatErrorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Replace and Delete Model"
      style={{
        position: 'fixed',
        inset: 0,
        background: 'rgba(0, 0, 0, 0.55)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        zIndex: 10000,
        padding: '20px',
      }}
    >
      <div className="ws-surface" style={{ width: '100%', maxWidth: '480px', padding: '18px', display: 'flex', flexDirection: 'column', gap: '12px' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '13px' }}>REPLACE &amp; DELETE ACTIVE MODEL</strong>
          <button type="button" aria-label="Close replace dialog" className="ws-icon-btn" onClick={onClose}>
            <X size={14} />
          </button>
        </div>

        <div style={{ fontSize: '12px', color: 'var(--color-ink-secondary)' }}>
          <b>{targetModel.model_id}</b> is actively used by: {(targetModel.in_use_by || []).join(', ')}.
        </div>

        <select
          aria-label="Replacement model selector"
          value={selectedReplacement}
          onChange={(e) => setReplacementId(e.target.value)}
          className="ws-field-control ws-field-control--full"
        >
          {candidates.map((c) => (
            <option key={c.model_id} value={c.model_id}>
              {c.model_id} ({c.provider})
            </option>
          ))}
        </select>

        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '8px' }}>
          <button type="button" className="ws-btn-subtle" onClick={onClose}>CANCEL</button>
          <button type="button" className="ws-btn-primary" disabled={busy || !selectedReplacement} onClick={handleConfirm}>
            {busy ? 'MIGRATING...' : 'REPLACE & DELETE'}
          </button>
        </div>
      </div>
    </div>
  );
};
