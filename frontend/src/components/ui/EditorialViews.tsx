import React from 'react';
import { fmt } from '../../lib/formatters';
import { cleanDisplayText, humanizeSlug, parseCleanList, splitPhasedRationale } from '../../lib/editorialFormatters';
import { CheckCircle2, XCircle } from 'lucide-react';

export { StructuredThesisView } from './StructuredThesisView';

function formatMatrixValue(subVal: unknown): string {
  if (subVal === null || subVal === undefined) return '—';
  if (typeof subVal === 'boolean') return subVal ? 'Yes' : 'No';
  if (typeof subVal === 'number') {
    if (!Number.isFinite(subVal)) return '—';
    return Number.isInteger(subVal) ? String(subVal) : Math.abs(subVal) >= 1 ? Number(subVal.toFixed(4)).toString() : String(subVal);
  }
  if (Array.isArray(subVal)) {
    const items = parseCleanList(subVal);
    return items.length > 0 ? items.join(', ') : '—';
  }
  if (typeof subVal === 'object') {
    const rec = subVal as Record<string, unknown>;
    const headline = rec.stance ?? rec.verdict ?? rec.decision ?? rec.action ?? rec.bias;
    const summary = rec.summary ?? rec.rationale ?? rec.reason ?? rec.thesis;
    if (headline != null && summary != null) {
      return `${cleanDisplayText(headline)} — ${cleanDisplayText(summary)}`;
    }
    if (headline != null) return cleanDisplayText(headline);
    if (summary != null) return cleanDisplayText(summary);
    const compact = Object.entries(rec)
      .filter(([, v]) => v !== null && v !== undefined && typeof v !== 'object')
      .slice(0, 3)
      .map(([k, v]) => `${humanizeSlug(k)}: ${cleanDisplayText(v)}`);
    return compact.length > 0 ? compact.join(' · ') : 'Recorded';
  }
  return cleanDisplayText(subVal);
}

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
          className="ws-mini-card"
          style={{
            padding: isCard ? '8px 10px' : '10px 14px',
            display: 'flex',
            flexDirection: 'column',
            gap: '4px',
          }}
        >
          <span style={{ fontFamily: 'var(--font-sans)', fontSize: '11px', fontWeight: 600, color: 'var(--color-ink-muted)' }}>
            {item.phaseLabel}
          </span>
          <p style={{ margin: 0, fontSize: isCard ? '12px' : '13px', lineHeight: 1.65, color: 'var(--color-ink)', fontFamily: 'var(--font-sans)' }}>
            {item.body}
          </p>
        </div>
      ))}
    </div>
  );
};

export const SpecialistMatrixItemView: React.FC<{ labelKey: string; value: unknown }> = ({ labelKey, value }) => {
  const label = humanizeSlug(labelKey);

  if (value !== null && typeof value === 'object' && !Array.isArray(value)) {
    const entries = Object.entries(value as Record<string, unknown>);
    return (
      <div className="ws-mini-card" style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
        <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontWeight: 600, textTransform: 'uppercase', letterSpacing: '0.03em' }}>
          {label}
        </span>
        <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
          {entries.map(([subKey, subVal]) => {
            const cleanSubKey = humanizeSlug(subKey);
            const strVal = formatMatrixValue(subVal);
            const isLongProse = strVal.length > 42;
            const lowerVal = strVal.toLowerCase();
            const isBull =
              !isLongProse &&
              (lowerVal.includes('bull') ||
                lowerVal.includes('buy') ||
                lowerVal.includes('support') ||
                lowerVal.includes('pass') ||
                lowerVal.includes('approve') ||
                lowerVal.includes('favor'));
            const isBear =
              !isLongProse &&
              (lowerVal.includes('bear') ||
                lowerVal.includes('sell') ||
                lowerVal.includes('reject') ||
                lowerVal.includes('fail') ||
                lowerVal.includes('oppose'));
            const valColor = isBull ? 'var(--color-gain)' : isBear ? 'var(--color-loss)' : 'var(--color-ink)';

            if (isLongProse) {
              return (
                <div key={subKey} style={{ display: 'flex', flexDirection: 'column', gap: '2px', paddingBottom: '5px', borderBottom: '1px solid var(--color-rule-soft)' }}>
                  <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontWeight: 500 }}>{cleanSubKey}</span>
                  <span style={{ fontSize: '12px', color: 'var(--color-ink-secondary)', lineHeight: 1.5, fontFamily: 'var(--font-sans)' }}>
                    {strVal}
                  </span>
                </div>
              );
            }

            return (
              <div
                key={subKey}
                style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  gap: '8px',
                  fontSize: '12px',
                  paddingBottom: '4px',
                  borderBottom: '1px solid var(--color-rule-soft)',
                }}
              >
                <span style={{ color: 'var(--color-ink-muted)', fontSize: '11.5px' }}>{cleanSubKey}</span>
                <span className="tabular-nums" style={{ fontWeight: 600, color: valColor, fontFamily: 'var(--font-mono)', fontSize: '11.5px', textAlign: 'right' }}>
                  {strVal}
                </span>
              </div>
            );
          })}
        </div>
      </div>
    );
  }

  if (typeof value === 'boolean') {
    return (
      <div className="ws-mini-card" style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
        <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontWeight: 600, textTransform: 'uppercase', letterSpacing: '0.03em' }}>
          {label}
        </span>
        <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
          {value ? (
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '4px', fontSize: '12px', fontWeight: 600, color: 'var(--color-gain)', fontFamily: 'var(--font-mono)' }}>
              <CheckCircle2 size={13} color="var(--color-gain)" /> TRUE (YES)
            </span>
          ) : (
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '4px', fontSize: '12px', fontWeight: 600, color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
              <XCircle size={13} color="var(--color-ink-muted)" /> FALSE (NO)
            </span>
          )}
        </div>
      </div>
    );
  }

  const strRaw = String(value ?? '—');
  const isDate = labelKey.toLowerCase().includes('at') || labelKey.toLowerCase().includes('time') || /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(strRaw);
  const displayVal = isDate ? fmt.utc(strRaw) : cleanDisplayText(strRaw);

  return (
    <div className="ws-mini-card" style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
      <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontWeight: 600, textTransform: 'uppercase', letterSpacing: '0.03em' }}>
        {label}
      </span>
      <span style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 600, color: 'var(--color-ink)', wordBreak: 'break-word' }}>
        {displayVal}
      </span>
    </div>
  );
};
