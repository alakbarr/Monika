import React from 'react';
import { fmt } from '../../lib/formatters';
import { cleanDisplayText, humanizeSlug, splitPhasedRationale } from '../../lib/editorialFormatters';
import { CheckCircle2, XCircle } from 'lucide-react';

export { StructuredThesisView } from './StructuredThesisView';

export const PhasedRationaleView: React.FC<{
  text: string;
  variant?: 'broadsheet' | 'modal' | 'card';
}> = ({ text, variant = 'broadsheet' }) => {
  const phases = splitPhasedRationale(text);
  if (!phases.length) {
    return (
      <span style={{ color: 'var(--color-ink-muted)', fontStyle: 'italic', fontSize: '12px' }}>
        No detailed rationale recorded.
      </span>
    );
  }
  const isCard = variant === 'card';
  const isModal = variant === 'modal';

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: isCard ? '8px' : isModal ? '10px' : '12px' }}>
      {phases.map((item, idx) => (
        <div
          key={idx}
          style={{
            padding: isCard ? '8px 10px' : '10px 14px',
            background: isCard ? 'var(--color-paper-subtle, rgba(0,0,0,0.03))' : 'var(--color-paper-raised)',
            border: '1px solid var(--color-rule)',
            borderRadius: 'var(--radius-xs, 2px)',
            display: 'flex',
            flexDirection: 'column',
            gap: '4px',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
            <span style={{ fontFamily: 'var(--font-precision)', fontSize: '11px', fontWeight: 700, letterSpacing: '0.04em', color: 'var(--color-ink)', textTransform: 'uppercase' }}>
              {item.phaseLabel}
            </span>
          </div>
          <p style={{ margin: 0, fontSize: isCard ? '12px' : '13px', lineHeight: 1.65, color: 'var(--color-ink)', fontFamily: 'var(--font-sans)' }}>
            {item.body}
          </p>
        </div>
      ))}
    </div>
  );
};

export const SpecialistMatrixItemView: React.FC<{ labelKey: string; value: unknown }> = ({ labelKey, value }) => {
  const label = humanizeSlug(labelKey).toUpperCase();

  if (value !== null && typeof value === 'object' && !Array.isArray(value)) {
    const entries = Object.entries(value as Record<string, unknown>);
    return (
      <div className="liquid-glass-panel" style={{ padding: '12px 14px', display: 'flex', flexDirection: 'column', gap: '8px', background: 'var(--color-paper-raised)', border: '1px solid var(--color-rule)', borderRadius: 'var(--radius-xs, 2px)' }}>
        <span className="editorial-kicker" style={{ fontSize: '11px', color: 'var(--color-ink-soft)', fontWeight: 700 }}>{label}</span>
        <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
          {entries.map(([subKey, subVal]) => {
            const cleanSubKey = humanizeSlug(subKey);
            const strVal = cleanDisplayText(subVal);
            const lowerVal = strVal.toLowerCase();
            const isBull = lowerVal.includes('bull') || lowerVal.includes('buy') || lowerVal.includes('pass') || lowerVal.includes('high') || lowerVal.includes('favor');
            const isBear = lowerVal.includes('bear') || lowerVal.includes('sell') || lowerVal.includes('reject') || lowerVal.includes('fail');
            const valColor = isBull ? 'var(--color-profit)' : isBear ? 'var(--color-loss)' : 'var(--color-ink)';
            return (
              <div key={subKey} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: '12px', fontFamily: 'var(--font-precision)', paddingBottom: '3px', borderBottom: '1px dashed var(--color-rule)' }}>
                <span style={{ color: 'var(--color-ink-muted)', textTransform: 'capitalize' }}>{cleanSubKey}:</span>
                <span style={{ fontWeight: 700, color: valColor, textTransform: 'capitalize' }}>{strVal}</span>
              </div>
            );
          })}
        </div>
      </div>
    );
  }

  if (typeof value === 'boolean') {
    return (
      <div className="liquid-glass-panel" style={{ padding: '12px 14px', display: 'flex', flexDirection: 'column', gap: '6px', background: 'var(--color-paper-raised)', border: '1px solid var(--color-rule)', borderRadius: 'var(--radius-xs, 2px)' }}>
        <span className="editorial-kicker" style={{ fontSize: '11px', color: 'var(--color-ink-soft)', fontWeight: 700 }}>{label}</span>
        <div style={{ display: 'flex', alignItems: 'center', gap: '6px', marginTop: '2px' }}>
          {value ? (
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '4px', fontSize: '12px', fontWeight: 700, color: 'var(--color-profit)', fontFamily: 'var(--font-precision)' }}>
              <CheckCircle2 size={13} color="var(--color-profit)" /> TRUE (YES)
            </span>
          ) : (
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '4px', fontSize: '12px', fontWeight: 700, color: 'var(--color-ink-muted)', fontFamily: 'var(--font-precision)' }}>
              <XCircle size={13} color="var(--color-ink-muted)" /> FALSE (NO)
            </span>
          )}
        </div>
      </div>
    );
  }

  const strRaw = String(value ?? '—');
  const isDate = labelKey.toLowerCase().includes('at') || labelKey.toLowerCase().includes('time') || /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(strRaw);
  const displayVal = isDate ? fmt.utc(strRaw) : humanizeSlug(cleanDisplayText(strRaw));

  return (
    <div className="liquid-glass-panel" style={{ padding: '12px 14px', display: 'flex', flexDirection: 'column', gap: '6px', background: 'var(--color-paper-raised)', border: '1px solid var(--color-rule)', borderRadius: 'var(--radius-xs, 2px)' }}>
      <span className="editorial-kicker" style={{ fontSize: '11px', color: 'var(--color-ink-soft)', fontWeight: 700 }}>{label}</span>
      <span style={{ fontFamily: 'var(--font-precision)', fontSize: '12px', fontWeight: 700, color: 'var(--color-ink)', wordBreak: 'break-word' }}>{displayVal}</span>
    </div>
  );
};
