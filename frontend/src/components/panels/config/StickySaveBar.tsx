import React from 'react';
import { RotateCcw, Save } from 'lucide-react';

interface StickySaveBarProps {
  changeCount: number;
  isAdmin: boolean;
  saving: boolean;
  onReset: () => void;
  onOpenReview: () => void;
}

export const StickySaveBar: React.FC<StickySaveBarProps> = ({
  changeCount,
  isAdmin,
  saving,
  onReset,
  onOpenReview,
}) => {
  if (changeCount === 0) return null;

  return (
    <div className="ws-sticky-save-bar" role="region" aria-label="Unsaved settings changes">
      <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
        <span className="ws-dirty-dot" />
        <span style={{ fontSize: '12.5px', fontWeight: 600, color: 'var(--color-ink)' }}>
          {changeCount} unsaved {changeCount === 1 ? 'change' : 'changes'}
        </span>
      </div>
      <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
        <button type="button" className="ws-btn-subtle" disabled={saving} onClick={onReset}>
          <RotateCcw size={12} /> Discard
        </button>
        <button type="button" className="ws-btn-primary" disabled={!isAdmin || saving} onClick={onOpenReview}>
          <Save size={12} /> {saving ? 'Saving...' : 'Review & Save'}
        </button>
      </div>
    </div>
  );
};
