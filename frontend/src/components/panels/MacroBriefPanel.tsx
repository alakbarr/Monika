import React, { useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { Card } from '../ui/Card';
import { fmt } from '../../lib/formatters';
import { cleanDisplayText } from '../../lib/editorialFormatters';
import { useDashboardStore } from '../../store/dashboardStore';
import type { BriefItem } from '../../types/openapi';
import {
  BriefDriversAndCounterThesis,
  CouncilPillarsAndTimesFM,
  CurrencyAndAssetMatrix,
} from './brief/MacroBriefSections';

export const MacroBriefPanel: React.FC<{ brief: BriefItem | null }> = ({ brief }) => {
  const briefHistory = useDashboardStore((s) => s.briefHistory);
  const briefRefreshing = useDashboardStore((s) => s.briefRefreshing);
  const userRole = useDashboardStore((s) => s.userRole);
  const refreshBrief = useDashboardStore((s) => s.refreshBrief);

  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [refreshStatusMsg, setRefreshStatusMsg] = useState<string | null>(null);

  const activeBrief: BriefItem | null =
    (selectedId != null ? briefHistory.find((item) => item.id === selectedId) : null) ?? brief;

  const structured =
    activeBrief?.structured && typeof activeBrief.structured === 'object'
      ? (activeBrief.structured as Record<string, unknown>)
      : null;

  const narrative = activeBrief?.structured?.macro_narrative || activeBrief?.content_markdown;
  const fullMarkdown =
    activeBrief?.content_markdown && activeBrief.content_markdown !== narrative
      ? activeBrief.content_markdown
      : null;

  const confidenceVal =
    activeBrief?.confidence ?? activeBrief?.structured?.confidence ?? null;
  const riskSentiment =
    activeBrief?.risk_sentiment ?? activeBrief?.structured?.risk_sentiment ?? null;

  const handleRefresh = async () => {
    setRefreshStatusMsg(null);
    const res = await refreshBrief();
    if (!res) {
      setRefreshStatusMsg('Brief refresh request failed.');
      return;
    }
    setSelectedId(null);
    setRefreshStatusMsg(res.message || `Refresh status: ${res.status}`);
  };

  return (
    <Card title="MACROECONOMIC INTELLIGENCE BRIEF">
      {activeBrief ? (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
          <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: '12px' }}>
            <div>
              <h2 className="editorial-headline" style={{ margin: 0 }}>Daily Quantitative Macro Synthesis</h2>
              <span className="tabular-nums" style={{ fontSize: 'var(--text-xs)', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                Generated: {fmt.utc(activeBrief.generated_at)}
                {activeBrief.valid_until ? ` · Valid Until: ${fmt.utc(activeBrief.valid_until)}` : ''}
              </span>
            </div>

            <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
              {briefHistory.length > 0 && (
                <select
                  aria-label="Brief archive history"
                  value={selectedId ?? activeBrief.id}
                  onChange={(e) => setSelectedId(Number(e.target.value))}
                  style={{
                    fontFamily: 'var(--font-mono)',
                    fontSize: 'var(--text-xs)',
                    padding: '6px 8px',
                    background: 'var(--color-paper-raised)',
                    border: '1px solid var(--color-rule)',
                    color: 'var(--color-ink)',
                  }}
                >
                  {briefHistory.map((item) => (
                    <option key={item.id} value={item.id}>
                      #{item.id} · {fmt.utc(item.generated_at)}
                    </option>
                  ))}
                </select>
              )}

              {userRole === 'admin' && (
                <button
                  type="button"
                  className="editorial-btn"
                  disabled={briefRefreshing}
                  onClick={handleRefresh}
                >
                  {briefRefreshing ? 'Refreshing Brief...' : 'Refresh Global Brief'}
                </button>
              )}
            </div>
          </div>

          {refreshStatusMsg && (
            <div style={{ fontSize: 'var(--text-xs)', fontFamily: 'var(--font-mono)', color: 'var(--color-text-info)' }}>
              {refreshStatusMsg}
            </div>
          )}

          {(Boolean(riskSentiment) || confidenceVal != null || Boolean(structured?.yield_curve_regime) || Boolean(structured?.systemic_liquidity_trend)) && (
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))', gap: '10px', padding: '12px', background: 'var(--color-paper-raised)', border: '1px solid var(--color-rule)' }}>
              <div>
                <span style={{ display: 'block', fontSize: 'var(--text-caption)', color: 'var(--color-ink-soft)' }}>RISK SENTIMENT</span>
                <strong style={{ fontFamily: 'var(--font-mono)', textTransform: 'uppercase' }}>{riskSentiment || 'N/A'}</strong>
              </div>
              <div>
                <span style={{ display: 'block', fontSize: 'var(--text-caption)', color: 'var(--color-ink-soft)' }}>BRIEF CONFIDENCE</span>
                <strong style={{ fontFamily: 'var(--font-mono)' }}>
                  {confidenceVal != null ? `${(confidenceVal <= 1 ? confidenceVal * 100 : confidenceVal).toFixed(0)}%` : 'N/A'}
                </strong>
              </div>
              <div>
                <span style={{ display: 'block', fontSize: 'var(--text-caption)', color: 'var(--color-ink-soft)' }}>YIELD CURVE REGIME</span>
                <strong style={{ fontFamily: 'var(--font-mono)', textTransform: 'uppercase' }}>
                  {cleanDisplayText(String(structured?.yield_curve_regime ?? 'N/A'))}
                </strong>
              </div>
              <div>
                <span style={{ display: 'block', fontSize: 'var(--text-caption)', color: 'var(--color-ink-soft)' }}>SYSTEMIC LIQUIDITY</span>
                <strong style={{ fontFamily: 'var(--font-mono)', textTransform: 'uppercase' }}>
                  {cleanDisplayText(String(structured?.systemic_liquidity_trend ?? 'N/A'))}
                </strong>
              </div>
            </div>
          )}

          {narrative && (
            <div style={{ padding: '18px 22px', background: 'var(--color-paper-raised)', border: '1px solid var(--color-rule)', borderRadius: 'var(--radius-sm)', fontFamily: 'var(--font-sans)', fontSize: '14px', lineHeight: 1.65, color: 'var(--color-ink)' }}>
              <div className="editorial-markdown">
                <ReactMarkdown remarkPlugins={[remarkGfm]}>
                  {cleanDisplayText(narrative)}
                </ReactMarkdown>
              </div>
            </div>
          )}

          {fullMarkdown && (
            <div style={{ padding: '16px 20px', background: 'var(--color-canvas)', border: '1px solid var(--color-rule)', borderRadius: 'var(--radius-sm)', fontFamily: 'var(--font-sans)', fontSize: '13.5px', lineHeight: 1.65, color: 'var(--color-ink)' }}>
              <div className="section-kicker" style={{ marginBottom: '10px' }}>INSTITUTIONAL GLOBAL MACRO MEMO</div>
              <div className="editorial-markdown">
                <ReactMarkdown remarkPlugins={[remarkGfm]}>
                  {cleanDisplayText(fullMarkdown)}
                </ReactMarkdown>
              </div>
            </div>
          )}

          {structured && <CouncilPillarsAndTimesFM structured={structured} />}
          {structured && <CurrencyAndAssetMatrix structured={structured} />}
          {structured && <BriefDriversAndCounterThesis structured={structured} brief={activeBrief} />}
        </div>
      ) : (
        <div style={{ textAlign: 'center', color: 'var(--color-ink-muted)', padding: '48px', fontFamily: 'var(--font-mono)' }}>
          <p style={{ margin: 0 }}>No daily brief generated yet.</p>
          {userRole === 'admin' && (
            <button
              type="button"
              className="editorial-btn"
              disabled={briefRefreshing}
              onClick={handleRefresh}
              style={{ marginTop: '14px' }}
            >
              {briefRefreshing ? 'Refreshing Brief...' : 'Generate Global Brief'}
            </button>
          )}
        </div>
      )}
    </Card>
  );
};
