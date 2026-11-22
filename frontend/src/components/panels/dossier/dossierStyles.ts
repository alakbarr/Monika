import React from 'react';

export const badgeStyle = (bg: string, fg: string): React.CSSProperties => ({
  background: bg,
  color: fg,
  padding: '2px 8px',
  fontSize: 'var(--text-xs)',
  fontWeight: 700,
  fontFamily: 'var(--font-precision)',
  border: '1px solid var(--color-rule)',
  borderRadius: 'var(--radius-xs)',
  display: 'inline-flex',
  alignItems: 'center',
  gap: '4px',
});
