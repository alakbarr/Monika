import React, { useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { MarkdownRenderer } from '../ui/MarkdownRenderer';
import { fmt } from '../../lib/formatters';
import { cleanDisplayText } from '../../lib/editorialFormatters';
import { useDashboardStore } from '../../store/dashboardStore';
import type { BriefItem } from '../../types/openapi';
import {
  BriefDriversAndCounterThesis,
  CouncilPillarsAndTimesFM,
  CurrencyAndAssetMatrix,
} from './brief/MacroBriefSections';

type BriefView = 'overview' | 'dossier';

function sentimentColor(sentiment: string | null): string {
  const lower = (sentiment || '').toLowerCase();
  if (/risk[-_ ]?on|bull/.test(lower)) return 'var(--color-gain)';
  if (/risk[-_ ]?off|bear/.test(lower)) return 'var(--color-loss)';
  return 'var(--color-ink)';
}

export const MacroBriefPanel: React.FC<{ brief: BriefItem | null }> = ({ brief }) => {
  const briefHistory = useDashboardStore((s) => s.briefHistory);
  const briefRefreshing = useDashboardStore((s) => s.briefRefreshing);
  const isAuthenticated = useDashboardStore((s) => s.isAuthenticated);
  const refreshBrief = useDashboardStore((s) => s.refreshBrief);

  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [refreshStatusMsg, setRefreshStatusMsg] = useState<string | null>(null);
  const [view, setView] = useState<BriefView>('overview');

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

  if (!activeBrief) {
    return (
      <div className="ws-surface" style={{ textAlign: 'center', color: 'var(--color-ink-muted)', padding: '48px 24px' }}>
        <p style={{ margin: 0, fontSize: '13px' }}>No daily brief generated yet.</p>
        {isAuthenticated && (
          <button
            type="button"
            className="ws-btn-subtle"
            disabled={briefRefreshing}
            onClick={handleRefresh}
            style={{ marginTop: '14px' }}
          >
            <RefreshCw size={12} className={briefRefreshing ? 'spin-anim' : ''} />
            {briefRefreshing ? 'Refreshing Brief...' : 'Generate Global Brief'}
          </button>
        )}
      </div>
    );
  }

  const activeView: BriefView = fullMarkdown ? view : 'overview';

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <div className="ws-toolbar">
        <div className="ws-toolbar-group">
          {fullMarkdown ? (
            <div className="ws-seg-group" role="tablist" aria-label="Macro brief view">
              <button
                type="button"
                role="tab"
                aria-selected={activeView === 'overview'}
                className={`ws-seg-btn ${activeView === 'overview' ? 'ws-seg-btn--active' : ''}`}
                onClick={() => setView('overview')}
              >
                Overview
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={activeView === 'dossier'}
                className={`ws-seg-btn ${activeView === 'dossier' ? 'ws-seg-btn--active' : ''}`}
                onClick={() => setView('dossier')}
              >
                Full Dossier Memo
              </button>
            </div>
          ) : (
            <span className="ws-section-title">Daily Macro Synthesis</span>
          )}
          <span className="tabular-nums ws-section-sub" style={{ fontFamily: 'var(--font-mono)' }}>
            {fmt.utc(activeBrief.generated_at)}
          </span>
        </div>

        <div className="ws-toolbar-group">
          {briefHistory.length > 0 && (
            <select
              aria-label="Brief archive history"
              className="ws-select tabular-nums"
              value={selectedId ?? activeBrief.id}
              onChange={(e) => setSelectedId(Number(e.target.value))}
              style={{ fontFamily: 'var(--font-mono)', fontSize: '11.5px' }}
            >
              {briefHistory.map((item) => (
                <option key={item.id} value={item.id}>
                  #{item.id} · {fmt.utc(item.generated_at)}
                </option>
              ))}
            </select>
          )}

          {activeBrief.valid_until && (
            <span className="ws-pill tabular-nums" style={{ fontFamily: 'var(--font-mono)' }}>
              Valid until {fmt.utc(activeBrief.valid_until)}
            </span>
          )}

          {isAuthenticated && (
            <button
              type="button"
              className="ws-icon-btn monika-tooltip"
              aria-label="Refresh Global Brief"
              data-tooltip={briefRefreshing ? 'Refreshing Brief...' : 'Refresh Global Brief'}
              disabled={briefRefreshing}
              onClick={handleRefresh}
            >
              <RefreshCw size={14} className={briefRefreshing ? 'spin-anim' : ''} />
            </button>
          )}
        </div>
      </div>

      {refreshStatusMsg && (
        <div className="ws-pill ws-pill--info" style={{ width: 'fit-content' }}>
          {refreshStatusMsg}
        </div>
      )}

      {(Boolean(riskSentiment) || confidenceVal != null || Boolean(structured?.yield_curve_regime) || Boolean(structured?.systemic_liquidity_trend)) && (
        <div className="ws-kpi-strip">
          <div className="ws-kpi-cell">
            <span className="ws-kpi-label">Risk Sentiment</span>
            <strong className="ws-kpi-val" style={{ textTransform: 'uppercase', color: sentimentColor(riskSentiment) }}>
              {riskSentiment ? cleanDisplayText(riskSentiment) : 'N/A'}
            </strong>
          </div>
          <div className="ws-kpi-cell">
            <span className="ws-kpi-label">Brief Confidence</span>
            <strong className="ws-kpi-val tabular-nums">
              {confidenceVal != null ? `${(confidenceVal <= 1 ? confidenceVal * 100 : confidenceVal).toFixed(0)}%` : 'N/A'}
            </strong>
          </div>
          <div className="ws-kpi-cell">
            <span className="ws-kpi-label">Yield Curve Regime</span>
            <strong className="ws-kpi-val" style={{ textTransform: 'uppercase' }}>
              {cleanDisplayText(String(structured?.yield_curve_regime ?? 'N/A'))}
            </strong>
          </div>
          <div className="ws-kpi-cell">
            <span className="ws-kpi-label">Systemic Liquidity</span>
            <strong className="ws-kpi-val" style={{ textTransform: 'uppercase' }}>
              {cleanDisplayText(String(structured?.systemic_liquidity_trend ?? 'N/A'))}
            </strong>
          </div>
        </div>
      )}

      {activeView === 'dossier' && fullMarkdown ? (
        <div className="ws-surface">
          <div className="ws-section-head">
            <span className="ws-section-title">Institutional Global Macro Memo</span>
            <span className="ws-section-sub">Full markdown dossier</span>
          </div>
          <div className="ws-section-body" style={{ fontFamily: 'var(--font-sans)', fontSize: '13.5px', lineHeight: 1.65 }}>
            <MarkdownRenderer content={cleanDisplayText(fullMarkdown)} />
          </div>
        </div>
      ) : (
        <>
          {narrative && (
            <div className="ws-surface">
              <div className="ws-section-head">
                <span className="ws-section-title">Executive Macro Synthesis</span>
              </div>
              <div className="ws-section-body" style={{ fontFamily: 'var(--font-sans)', fontSize: '13.5px', lineHeight: 1.65 }}>
                <MarkdownRenderer content={cleanDisplayText(narrative)} />
              </div>
            </div>
          )}

          {structured && <CouncilPillarsAndTimesFM structured={structured} />}
          {structured && <CurrencyAndAssetMatrix structured={structured} />}
          {structured && <BriefDriversAndCounterThesis structured={structured} brief={activeBrief} />}
        </>
      )}
    </div>
  );
};
