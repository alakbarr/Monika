import React from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { Card } from '../ui/Card';
import { fmt, assessmentColor } from '../../lib/formatters';
import { cleanDisplayText } from '../../lib/editorialFormatters';
import type { BriefItem } from '../../types/openapi';

export const MacroBriefPanel: React.FC<{ brief: BriefItem | null }> = ({ brief }) => {
  const narrative = brief?.structured?.macro_narrative || brief?.content_markdown;
  return (
    <Card title="MACROECONOMIC INTELLIGENCE BRIEF">
      {brief ? (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <h2 className="editorial-headline" style={{ margin: 0 }}>Daily Quantitative Macro Synthesis</h2>
            <span className="tabular-nums" style={{ fontSize: 'var(--text-xs)', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
              {fmt.utc(brief.generated_at)}
            </span>
          </div>

          {narrative && (
            <div style={{ padding: '18px 22px', background: 'var(--color-paper-raised)', border: '1px solid var(--color-rule)', borderRadius: 'var(--radius-sm)', fontFamily: 'var(--font-sans)', fontSize: '14px', lineHeight: 1.65, color: 'var(--color-ink)' }}>
              <div className="editorial-markdown">
                <ReactMarkdown remarkPlugins={[remarkGfm]}>
                  {cleanDisplayText(narrative)}
                </ReactMarkdown>
              </div>
            </div>
          )}

        {brief.structured?.currency_bias && (
          <div>
            <div className="section-kicker" style={{ marginBottom: '12px' }}>CURRENCY BIAS MATRIX</div>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(220px, 1fr))', gap: '12px' }}>
              {Object.entries(brief.structured.currency_bias).map(([pair, bias]) => {
                const assessment = String(bias);
                return (
                  <div key={pair} style={{ border: '1px solid var(--color-rule)', padding: '14px', background: 'var(--color-canvas)' }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                      <span style={{ fontFamily: 'var(--font-mono)', fontWeight: 700, fontSize: 'var(--text-body-md)' }}>{pair}</span>
                      <span style={{ fontFamily: 'var(--font-mono)', fontSize: 'var(--text-xs)', fontWeight: 600, color: assessmentColor(assessment), textTransform: 'uppercase' }}>
                        {cleanDisplayText(assessment).toUpperCase()}
                      </span>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        )}
      </div>
    ) : (
      <div style={{ textAlign: 'center', color: 'var(--color-ink-muted)', padding: '48px', fontFamily: 'var(--font-mono)' }}>
        No daily brief generated yet.
      </div>
    )}
    </Card>
  );
};
