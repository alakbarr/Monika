// ==============================================================================
// File: src/components/ui/EditorialViews.tsx
// Description: Human-Centered Editorial Views & Modular Thesis Components
// ==============================================================================

import React from 'react';
import { fmt } from '../../lib/formatters';
import {
  cleanDisplayText,
  humanizeSlug,
  splitPhasedRationale,
  parseThesisPayload,
  parseCleanList,
  parsePriceLevels,
} from '../../lib/editorialFormatters';
import {
  TrendingUp,
  TrendingDown,
  AlertTriangle,
  Layers,
  Activity,
  CheckCircle2,
  XCircle,
} from 'lucide-react';

/**
 * Renders structured phased rationale with comfortable spacing, subtle kicker badges, and clean typography.
 */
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
    <div
      style={{
        display: 'flex',
        flexDirection: 'column',
        gap: isCard ? '8px' : isModal ? '10px' : '12px',
      }}
    >
      {phases.map((item, idx) => (
        <div
          key={idx}
          style={{
            padding: isCard ? '8px 10px' : '10px 14px',
            background: isCard
              ? 'var(--color-paper-subtle, rgba(0,0,0,0.03))'
              : 'var(--color-paper-raised)',
            border: '1px solid var(--color-rule)',
            borderRadius: 'var(--radius-xs, 2px)',
            display: 'flex',
            flexDirection: 'column',
            gap: '4px',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
            <span
              style={{
                fontFamily: 'var(--font-precision)',
                fontSize: '11px',
                fontWeight: 700,
                letterSpacing: '0.04em',
                color: 'var(--color-ink)',
                textTransform: 'uppercase',
              }}
            >
              {item.phaseLabel}
            </span>
          </div>
          <p
            style={{
              margin: 0,
              fontSize: isCard ? '12px' : '13px',
              lineHeight: 1.65,
              color: 'var(--color-ink)',
              fontFamily: 'var(--font-sans)',
            }}
          >
            {item.body}
          </p>
        </div>
      ))}
    </div>
  );
};

/**
 * Renders structured Bull Thesis or Bear Dissent with human-centered spacing,
 * metrics row, clean bulleted evidence lists, price chips, and zero brackets/braces.
 */
export const StructuredThesisView: React.FC<{
  content: unknown;
  type: 'bull' | 'bear';
  symbol?: string;
}> = ({ content, type, symbol }) => {
  if (!content) {
    return (
      <span style={{ color: 'var(--color-ink-muted)', fontStyle: 'italic', fontSize: '12px' }}>
        No {type === 'bull' ? 'bullish thesis' : 'bearish dissent'} recorded for this cycle.
      </span>
    );
  }

  const isBull = type === 'bull';
  const themeColor = isBull ? 'var(--color-profit)' : 'var(--color-loss)';
  const themeBg = isBull ? 'var(--color-profit-bg, rgba(46,125,50,0.06))' : 'var(--color-loss-bg, rgba(198,40,40,0.06))';

  const obj = parseThesisPayload(content);

  // Extract core narrative
  let mainNarrative = '';
  let score: number | null = null;
  let evidenceList: string[] = [];
  let keyLevels: string[] = [];
  let falsificationTriggers: string[] = [];
  let entry: string | null = null;
  let sl: string | null = null;
  let tp: string | null = null;
  let rr: string | null = null;
  let extraEntries: [string, unknown][] = [];

  if (obj) {
    mainNarrative = cleanDisplayText(
      obj.bull_thesis ||
        obj.bear_dissent ||
        obj.thesis ||
        obj.summary ||
        obj.claim ||
        obj.argument ||
        obj.core_thesis ||
        ''
    );

    score =
      typeof obj.strength_score === 'number'
        ? obj.strength_score
        : typeof obj.risk_severity === 'number'
        ? obj.risk_severity
        : null;

    if (obj.evidence_cited) {
      evidenceList = parseCleanList(obj.evidence_cited);
    }
    if (obj.key_levels) {
      keyLevels = parsePriceLevels(obj.key_levels, symbol);
    }
    if (obj.falsification_triggers) {
      falsificationTriggers = parseCleanList(obj.falsification_triggers);
    }

    if (obj.proposed_entry != null) entry = fmt.price(obj.proposed_entry, symbol);
    if (obj.proposed_sl != null) sl = fmt.price(obj.proposed_sl, symbol);
    if (obj.proposed_tp != null) tp = fmt.price(obj.proposed_tp, symbol);
    if (obj.rr_ratio != null) rr = `${cleanDisplayText(obj.rr_ratio)}x`;

    const knownKeys = new Set([
      'bull_thesis',
      'bear_dissent',
      'thesis',
      'summary',
      'claim',
      'argument',
      'core_thesis',
      'strength_score',
      'risk_severity',
      'evidence_cited',
      'key_levels',
      'falsification_triggers',
      'proposed_entry',
      'proposed_sl',
      'proposed_tp',
      'rr_ratio',
    ]);

    extraEntries = Object.entries(obj).filter(([k]) => !knownKeys.has(k));
  } else {
    mainNarrative = cleanDisplayText(content);
  }

  // Split long narrative into readable 2-sentence paragraphs
  const narrativeParagraphs = mainNarrative
    .split(/(?<=[.!?])\s+(?=[A-Z0-9])/)
    .map((s) => s.trim())
    .filter(Boolean);

  const paragraphs: string[] = [];
  for (let i = 0; i < narrativeParagraphs.length; i += 2) {
    paragraphs.push(narrativeParagraphs.slice(i, i + 2).join(' '));
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
      {/* Top Banner / Metrics Badge */}
      {score !== null && (
        <div
          style={{
            display: 'inline-flex',
            alignItems: 'center',
            gap: '8px',
            padding: '4px 10px',
            background: themeBg,
            border: `1px solid ${themeColor}`,
            borderRadius: 'var(--radius-xs, 2px)',
            width: 'fit-content',
          }}
        >
          {isBull ? <TrendingUp size={13} color={themeColor} /> : <TrendingDown size={13} color={themeColor} />}
          <span
            style={{
              fontFamily: 'var(--font-precision)',
              fontSize: '11px',
              fontWeight: 700,
              color: themeColor,
              letterSpacing: '0.04em',
            }}
          >
            {isBull ? 'STRENGTH CONVICTION' : 'RISK SEVERITY'}: {score}/10
          </span>
        </div>
      )}

      {/* Main Narrative - Split into digestible paragraphs */}
      <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
        {paragraphs.map((para, idx) => (
          <p
            key={idx}
            style={{
              margin: 0,
              fontSize: '13px',
              lineHeight: 1.65,
              color: 'var(--color-ink)',
              fontFamily: 'var(--font-sans)',
            }}
          >
            {para}
          </p>
        ))}
      </div>

      {/* Proposed Order Parameters */}
      {(entry || sl || tp || rr) && (
        <div
          style={{
            padding: '8px 12px',
            background: 'var(--color-paper-raised)',
            border: '1px solid var(--color-rule)',
            borderRadius: 'var(--radius-xs, 2px)',
            display: 'flex',
            flexWrap: 'wrap',
            alignItems: 'center',
            gap: '14px',
            fontSize: '12px',
            fontFamily: 'var(--font-precision)',
          }}
        >
          {entry && (
            <span>
              <span style={{ color: 'var(--color-ink-muted)', marginRight: '4px' }}>ENTRY:</span>
              <strong style={{ color: 'var(--color-ink)' }}>{entry}</strong>
            </span>
          )}
          {sl && (
            <span>
              <span style={{ color: 'var(--color-ink-muted)', marginRight: '4px' }}>SL:</span>
              <strong style={{ color: 'var(--color-loss)' }}>{sl}</strong>
            </span>
          )}
          {tp && (
            <span>
              <span style={{ color: 'var(--color-ink-muted)', marginRight: '4px' }}>TP:</span>
              <strong style={{ color: 'var(--color-profit)' }}>{tp}</strong>
            </span>
          )}
          {rr && (
            <span>
              <span style={{ color: 'var(--color-ink-muted)', marginRight: '4px' }}>R:R:</span>
              <strong style={{ color: 'var(--color-ink)' }}>{rr}</strong>
            </span>
          )}
        </div>
      )}

      {/* Evidence Cited - Clean Bulleted List */}
      {evidenceList.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
            <Layers size={12} color="var(--color-ink-soft)" />
            <span
              style={{
                fontFamily: 'var(--font-precision)',
                fontSize: '11px',
                fontWeight: 700,
                color: 'var(--color-ink-soft)',
                letterSpacing: '0.04em',
              }}
            >
              EVIDENCE CITED
            </span>
          </div>
          <ul
            style={{
              margin: 0,
              padding: 0,
              listStyle: 'none',
              display: 'flex',
              flexDirection: 'column',
              gap: '6px',
            }}
          >
            {evidenceList.map((item, idx) => (
              <li
                key={idx}
                style={{
                  display: 'flex',
                  alignItems: 'flex-start',
                  gap: '8px',
                  fontSize: '12px',
                  lineHeight: 1.55,
                  color: 'var(--color-ink-soft)',
                  fontFamily: 'var(--font-sans)',
                  paddingLeft: '4px',
                }}
              >
                <span style={{ color: themeColor, fontWeight: 700, lineHeight: 1.3 }}>•</span>
                <span>{item}</span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* Key Levels - Formatted Price Chips */}
      {keyLevels.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
            <Activity size={12} color="var(--color-ink-soft)" />
            <span
              style={{
                fontFamily: 'var(--font-precision)',
                fontSize: '11px',
                fontWeight: 700,
                color: 'var(--color-ink-soft)',
                letterSpacing: '0.04em',
              }}
            >
              KEY PRICE LEVELS
            </span>
          </div>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px' }}>
            {keyLevels.map((lvl, idx) => (
              <span
                key={idx}
                style={{
                  padding: '2px 8px',
                  background: 'var(--color-paper-raised)',
                  border: '1px solid var(--color-rule)',
                  borderRadius: 'var(--radius-xs, 2px)',
                  fontSize: '11px',
                  fontFamily: 'var(--font-precision)',
                  fontWeight: 600,
                  color: 'var(--color-ink)',
                }}
              >
                {lvl}
              </span>
            ))}
          </div>
        </div>
      )}

      {/* Falsification Triggers - Clean Alert Checkpoints */}
      {falsificationTriggers.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
            <AlertTriangle size={12} color="var(--color-text-warn, #d97706)" />
            <span
              style={{
                fontFamily: 'var(--font-precision)',
                fontSize: '11px',
                fontWeight: 700,
                color: 'var(--color-text-warn, #d97706)',
                letterSpacing: '0.04em',
              }}
            >
              FALSIFICATION TRIGGERS
            </span>
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: '5px' }}>
            {falsificationTriggers.map((trig, idx) => (
              <div
                key={idx}
                style={{
                  padding: '6px 10px',
                  background: 'var(--color-paper-subtle, rgba(0,0,0,0.02))',
                  borderLeft: '2px solid var(--color-text-warn, #d97706)',
                  borderTop: '1px solid var(--color-rule)',
                  borderRight: '1px solid var(--color-rule)',
                  borderBottom: '1px solid var(--color-rule)',
                  borderRadius: 'var(--radius-xs, 2px)',
                  fontSize: '12px',
                  lineHeight: 1.5,
                  color: 'var(--color-ink-soft)',
                  fontFamily: 'var(--font-sans)',
                }}
              >
                {trig}
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Any remaining unhandled metadata entries */}
      {extraEntries.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '6px', borderTop: '1px solid var(--color-rule)', paddingTop: '8px' }}>
          {extraEntries.map(([k, v]) => (
            <div key={k} style={{ display: 'flex', flexDirection: 'column', gap: '2px' }}>
              <span style={{ fontSize: '11px', fontWeight: 700, color: 'var(--color-ink-muted)', fontFamily: 'var(--font-precision)' }}>
                {humanizeSlug(k).toUpperCase()}
              </span>
              <span style={{ fontSize: '12px', color: 'var(--color-ink-soft)', lineHeight: 1.5 }}>
                {typeof v === 'object' ? parseCleanList(v).join(' · ') : cleanDisplayText(v)}
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
};

/**
 * Renders each item in SPECIALIST DIALECTIC ADJUDICATION MATRIX.
 * Multi-point components (BIASES, CONFIDENCE, TRUST WEIGHTS) are rendered
 * on separate lines with color-coded badges, and scalar fields are cleaned of underscores and formatted.
 */
export const SpecialistMatrixItemView: React.FC<{
  labelKey: string;
  value: unknown;
}> = ({ labelKey, value }) => {
  const label = humanizeSlug(labelKey).toUpperCase();

  // Handle multi-point objects (e.g. { technical: 'bearish', sentiment: 'bullish', macro: 'bullish' })
  if (value !== null && typeof value === 'object' && !Array.isArray(value)) {
    const entries = Object.entries(value as Record<string, unknown>);

    return (
      <div
        className="liquid-glass-panel"
        style={{
          padding: '12px 14px',
          display: 'flex',
          flexDirection: 'column',
          gap: '8px',
          background: 'var(--color-paper-raised)',
          border: '1px solid var(--color-rule)',
          borderRadius: 'var(--radius-xs, 2px)',
        }}
      >
        <span
          className="editorial-kicker"
          style={{ fontSize: '11px', color: 'var(--color-ink-soft)', fontWeight: 700 }}
        >
          {label}
        </span>
        <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
          {entries.map(([subKey, subVal]) => {
            const cleanSubKey = humanizeSlug(subKey);
            const strVal = cleanDisplayText(subVal);
            const lowerVal = strVal.toLowerCase();

            const isBull =
              lowerVal.includes('bull') ||
              lowerVal.includes('buy') ||
              lowerVal.includes('pass') ||
              lowerVal.includes('high') ||
              lowerVal.includes('favor');
            const isBear =
              lowerVal.includes('bear') ||
              lowerVal.includes('sell') ||
              lowerVal.includes('reject') ||
              lowerVal.includes('fail');

            const valColor = isBull
              ? 'var(--color-profit)'
              : isBear
              ? 'var(--color-loss)'
              : 'var(--color-ink)';

            return (
              <div
                key={subKey}
                style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  fontSize: '12px',
                  fontFamily: 'var(--font-precision)',
                  paddingBottom: '3px',
                  borderBottom: '1px dashed var(--color-rule)',
                }}
              >
                <span style={{ color: 'var(--color-ink-muted)', textTransform: 'capitalize' }}>
                  {cleanSubKey}:
                </span>
                <span style={{ fontWeight: 700, color: valColor, textTransform: 'capitalize' }}>
                  {strVal}
                </span>
              </div>
            );
          })}
        </div>
      </div>
    );
  }

  // Handle boolean values (unanimous_agreement, majority_agreement)
  if (typeof value === 'boolean') {
    return (
      <div
        className="liquid-glass-panel"
        style={{
          padding: '12px 14px',
          display: 'flex',
          flexDirection: 'column',
          gap: '6px',
          background: 'var(--color-paper-raised)',
          border: '1px solid var(--color-rule)',
          borderRadius: 'var(--radius-xs, 2px)',
        }}
      >
        <span
          className="editorial-kicker"
          style={{ fontSize: '11px', color: 'var(--color-ink-soft)', fontWeight: 700 }}
        >
          {label}
        </span>
        <div style={{ display: 'flex', alignItems: 'center', gap: '6px', marginTop: '2px' }}>
          {value ? (
            <span
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: '4px',
                fontSize: '12px',
                fontWeight: 700,
                color: 'var(--color-profit)',
                fontFamily: 'var(--font-precision)',
              }}
            >
              <CheckCircle2 size={13} color="var(--color-profit)" />
              TRUE (YES)
            </span>
          ) : (
            <span
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: '4px',
                fontSize: '12px',
                fontWeight: 700,
                color: 'var(--color-ink-muted)',
                fontFamily: 'var(--font-precision)',
              }}
            >
              <XCircle size={13} color="var(--color-ink-muted)" />
              FALSE (NO)
            </span>
          )}
        </div>
      </div>
    );
  }

  // Handle timestamp (e.g. computed_at)
  const strRaw = String(value ?? '—');
  const isDate =
    labelKey.toLowerCase().includes('at') ||
    labelKey.toLowerCase().includes('time') ||
    /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(strRaw);

  const displayVal = isDate ? fmt.utc(strRaw) : humanizeSlug(cleanDisplayText(strRaw));

  return (
    <div
      className="liquid-glass-panel"
      style={{
        padding: '12px 14px',
        display: 'flex',
        flexDirection: 'column',
        gap: '6px',
        background: 'var(--color-paper-raised)',
        border: '1px solid var(--color-rule)',
        borderRadius: 'var(--radius-xs, 2px)',
      }}
    >
      <span
        className="editorial-kicker"
        style={{ fontSize: '11px', color: 'var(--color-ink-soft)', fontWeight: 700 }}
      >
        {label}
      </span>
      <span
        style={{
          fontFamily: 'var(--font-precision)',
          fontSize: '12px',
          fontWeight: 700,
          color: 'var(--color-ink)',
          wordBreak: 'break-word',
        }}
      >
        {displayVal}
      </span>
    </div>
  );
};
