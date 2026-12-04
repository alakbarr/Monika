import React from 'react';
import { fmt } from '../../lib/formatters';
import { cleanDisplayText, humanizeSlug, parseCleanList, parsePriceLevels, parseThesisPayload } from '../../lib/editorialFormatters';
import { TrendingUp, TrendingDown, AlertTriangle, Layers, Activity } from 'lucide-react';

const REDUNDANT_THESIS_KEYS = new Set(['symbol', 'side', 'direction']);

const formatExtraEntryValue = (v: unknown): string => {
  if (v === null || v === undefined) return '';
  if (Array.isArray(v)) {
    return parseCleanList(v).join(', ');
  }
  if (typeof v === 'object') {
    return Object.entries(v as Record<string, unknown>)
      .map(([sk, sv]) => `${humanizeSlug(sk)}: ${cleanDisplayText(sv)}`)
      .join(' · ');
  }
  return cleanDisplayText(v);
};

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
  const themeColor = isBull ? 'var(--color-gain)' : 'var(--color-loss)';
  const obj = parseThesisPayload(content);

  let mainNarrative = '';
  let score: number | null = null;
  let evidenceList: string[] = [];
  let keyPoints: string[] = [];
  let keyLevels: string[] = [];
  let falsificationTriggers: string[] = [];
  let entry: string | null = null;
  let sl: string | null = null;
  let tp: string | null = null;
  let rr: string | null = null;
  let extraEntries: Array<{ key: string; formatted: string }> = [];

  if (obj) {
    mainNarrative = cleanDisplayText(obj.bull_thesis || obj.bear_dissent || obj.thesis || obj.summary || obj.claim || obj.argument || obj.core_thesis || '');
    score = typeof obj.strength_score === 'number' ? obj.strength_score : typeof obj.risk_severity === 'number' ? obj.risk_severity : null;
    if (obj.evidence_cited) evidenceList = parseCleanList(obj.evidence_cited);
    if (obj.key_points) keyPoints = parseCleanList(obj.key_points);
    if (obj.key_levels) keyLevels = parsePriceLevels(obj.key_levels, symbol);
    if (obj.falsification_triggers) falsificationTriggers = parseCleanList(obj.falsification_triggers);
    if (obj.proposed_entry != null) entry = fmt.price(obj.proposed_entry, symbol);
    if (obj.proposed_sl != null) sl = fmt.price(obj.proposed_sl, symbol);
    if (obj.proposed_tp != null) tp = fmt.price(obj.proposed_tp, symbol);
    if (obj.rr_ratio != null) rr = `${cleanDisplayText(obj.rr_ratio)}x`;

    const knownKeys = new Set([
      'bull_thesis', 'bear_dissent', 'thesis', 'summary', 'claim', 'argument', 'core_thesis',
      'strength_score', 'risk_severity', 'evidence_cited', 'key_points', 'key_levels', 'falsification_triggers',
      'proposed_entry', 'proposed_sl', 'proposed_tp', 'rr_ratio',
    ]);
    extraEntries = Object.entries(obj)
      .filter(([k]) => !knownKeys.has(k) && !REDUNDANT_THESIS_KEYS.has(k))
      .map(([key, v]) => ({ key, formatted: formatExtraEntryValue(v) }))
      .filter((item) => item.formatted !== '');
  } else {
    mainNarrative = cleanDisplayText(content);
  }

  const narrativeParagraphs = mainNarrative.split(/(?<=[.!?])\s+(?=[A-Z0-9])/).map((s) => s.trim()).filter(Boolean);
  const paragraphs: string[] = [];
  for (let i = 0; i < narrativeParagraphs.length; i += 2) {
    paragraphs.push(narrativeParagraphs.slice(i, i + 2).join(' '));
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
      {score !== null && (
        <span className={`ws-pill ${isBull ? 'ws-pill--gain' : 'ws-pill--loss'}`} style={{ width: 'fit-content' }}>
          {isBull ? <TrendingUp size={12} /> : <TrendingDown size={12} />}
          {isBull ? 'Strength' : 'Risk Severity'}: {score}/10
        </span>
      )}

      {paragraphs.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
          {paragraphs.map((para, idx) => (
            <p key={idx} style={{ margin: 0, fontSize: '13px', lineHeight: 1.65, color: 'var(--color-ink)', fontFamily: 'var(--font-sans)' }}>
              {para}
            </p>
          ))}
        </div>
      )}

      {keyPoints.length > 0 && (
        <ul style={{ margin: 0, paddingLeft: '16px', display: 'flex', flexDirection: 'column', gap: '5px', fontSize: '12.5px', lineHeight: 1.55, color: 'var(--color-ink-secondary)', fontFamily: 'var(--font-sans)' }}>
          {keyPoints.map((pt, idx) => (
            <li key={idx}>{pt}</li>
          ))}
        </ul>
      )}

      {(entry || sl || tp || rr) && (
        <div className="ws-mini-card" style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '14px', fontSize: '12px', fontFamily: 'var(--font-mono)' }}>
          {entry && <span><span style={{ color: 'var(--color-ink-muted)', marginRight: '4px' }}>ENTRY</span><strong style={{ color: 'var(--color-ink)' }}>{entry}</strong></span>}
          {sl && <span><span style={{ color: 'var(--color-ink-muted)', marginRight: '4px' }}>SL</span><strong style={{ color: 'var(--color-loss)' }}>{sl}</strong></span>}
          {tp && <span><span style={{ color: 'var(--color-ink-muted)', marginRight: '4px' }}>TP</span><strong style={{ color: 'var(--color-gain)' }}>{tp}</strong></span>}
          {rr && <span><span style={{ color: 'var(--color-ink-muted)', marginRight: '4px' }}>R:R</span><strong style={{ color: 'var(--color-ink)' }}>{rr}</strong></span>}
        </div>
      )}

      {evidenceList.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
            <Layers size={12} color="var(--color-ink-muted)" />
            <span style={{ fontFamily: 'var(--font-sans)', fontSize: '11px', fontWeight: 600, color: 'var(--color-ink-muted)', textTransform: 'uppercase' }}>Evidence Cited</span>
          </div>
          <ul style={{ margin: 0, padding: 0, listStyle: 'none', display: 'flex', flexDirection: 'column', gap: '5px' }}>
            {evidenceList.map((item, idx) => (
              <li key={idx} style={{ display: 'flex', alignItems: 'flex-start', gap: '8px', fontSize: '12px', lineHeight: 1.55, color: 'var(--color-ink-secondary)', fontFamily: 'var(--font-sans)' }}>
                <span style={{ color: themeColor, fontWeight: 700, lineHeight: 1.3 }}>•</span>
                <span>{item}</span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {keyLevels.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
            <Activity size={12} color="var(--color-ink-muted)" />
            <span style={{ fontFamily: 'var(--font-sans)', fontSize: '11px', fontWeight: 600, color: 'var(--color-ink-muted)', textTransform: 'uppercase' }}>Key Price Levels</span>
          </div>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px' }}>
            {keyLevels.map((lvl, idx) => (
              <span key={idx} className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>
                {lvl}
              </span>
            ))}
          </div>
        </div>
      )}

      {falsificationTriggers.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
            <AlertTriangle size={12} color="var(--color-warn)" />
            <span style={{ fontFamily: 'var(--font-sans)', fontSize: '11px', fontWeight: 600, color: 'var(--color-warn)', textTransform: 'uppercase' }}>Falsification Triggers</span>
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: '5px' }}>
            {falsificationTriggers.map((trig, idx) => (
              <div key={idx} style={{ padding: '6px 10px', background: 'var(--color-warn-bg)', borderLeft: '2px solid var(--color-warn)', borderRadius: '6px', fontSize: '12px', lineHeight: 1.5, color: 'var(--color-ink-secondary)', fontFamily: 'var(--font-sans)' }}>
                {trig}
              </div>
            ))}
          </div>
        </div>
      )}

      {extraEntries.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '6px', borderTop: '1px solid var(--color-rule-soft)', paddingTop: '8px' }}>
          {extraEntries.map(({ key, formatted }) => (
            <div key={key} style={{ display: 'flex', flexDirection: 'column', gap: '2px' }}>
              <span style={{ fontSize: '11px', fontWeight: 600, color: 'var(--color-ink-muted)', fontFamily: 'var(--font-sans)' }}>{humanizeSlug(key)}</span>
              <span style={{ fontSize: '12px', color: 'var(--color-ink-secondary)', lineHeight: 1.5 }}>
                {formatted}
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
};
