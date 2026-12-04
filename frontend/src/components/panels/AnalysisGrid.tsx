import React, { useState } from 'react';
import { Skeleton } from '../ui/Skeleton';
import { useDashboardStore } from '../../store/dashboardStore';
import { fmt } from '../../lib/formatters';
import { DecisionDossierModal } from './DecisionDossierModal';
import { cleanDisplayText } from '../../lib/editorialFormatters';
import { PhasedRationaleView } from '../ui/EditorialViews';
import type { AnalysisItem } from '../../types/openapi';

function decisionPillClass(decision?: string | null): string {
  const d = (decision || 'wait').toLowerCase();
  if (d === 'buy') return 'ws-pill ws-pill--gain';
  if (d === 'sell') return 'ws-pill ws-pill--loss';
  if (d === 'wait') return 'ws-pill ws-pill--warn';
  return 'ws-pill';
}

export const AnalysisGrid: React.FC = () => {
  const { analyses, loading, setSelectedSymbol } = useDashboardStore();
  const [dossierTarget, setDossierTarget] = useState<AnalysisItem | null>(null);
  const [viewMode, setViewMode] = useState<'unique' | 'all'>('unique');

  const displayAnalyses = React.useMemo(() => {
    if (viewMode === 'all') return analyses;
    const map = new Map<string, AnalysisItem>();
    for (const item of analyses) {
      if (!map.has(item.symbol)) {
        map.set(item.symbol, item);
      } else {
        const existing = map.get(item.symbol)!;
        const existingTime = existing.generated_at ? new Date(existing.generated_at).getTime() : 0;
        const itemTime = item.generated_at ? new Date(item.generated_at).getTime() : 0;
        if (itemTime > existingTime) {
          map.set(item.symbol, item);
        }
      }
    }
    return Array.from(map.values());
  }, [analyses, viewMode]);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
      <div className="ws-toolbar">
        <div className="ws-seg-group">
          <button
            type="button"
            className={`ws-seg-btn ${viewMode === 'unique' ? 'ws-seg-btn--active' : ''}`}
            onClick={() => setViewMode('unique')}
          >
            Latest per Symbol
          </button>
          <button
            type="button"
            className={`ws-seg-btn ${viewMode === 'all' ? 'ws-seg-btn--active' : ''}`}
            onClick={() => setViewMode('all')}
          >
            All Dispatches ({analyses.length})
          </button>
        </div>

        <span className="ws-pill tabular-nums" style={{ fontFamily: 'var(--font-mono)' }}>
          {displayAnalyses.length} symbols active
        </span>
      </div>

      {loading ? (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(290px, 1fr))', gap: '12px' }}>
          {[1, 2, 3].map((i) => (
            <div key={i} className="ws-surface ws-section-body">
              <Skeleton height="20px" width="40%" />
              <div style={{ height: '10px' }} />
              <Skeleton height="14px" />
              <div style={{ height: '6px' }} />
              <Skeleton height="14px" width="80%" />
            </div>
          ))}
        </div>
      ) : displayAnalyses.length === 0 ? (
        <div className="ws-surface" style={{ padding: '32px', textAlign: 'center', color: 'var(--color-ink-muted)', fontSize: '12.5px' }}>
          No market intelligence dispatches archived yet.
        </div>
      ) : (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(290px, 1fr))', gap: '12px' }}>
          {displayAnalyses.map((a) => (
            <AnalysisCard
              key={a.id}
              analysis={a}
              onClick={() => setSelectedSymbol(a.symbol)}
              onDossierClick={(target) => setDossierTarget(target)}
            />
          ))}
        </div>
      )}

      <DecisionDossierModal
        isOpen={Boolean(dossierTarget)}
        onClose={() => setDossierTarget(null)}
        analysisId={dossierTarget?.id}
        symbol={dossierTarget?.symbol}
      />
    </div>
  );
};

const AnalysisCard: React.FC<{
  analysis: AnalysisItem;
  onClick: () => void;
  onDossierClick: (analysis: AnalysisItem) => void;
}> = ({ analysis, onClick, onDossierClick }) => {
  const [isExpanded, setIsExpanded] = useState(false);
  const rawConf = analysis.confidence;
  const conf = rawConf !== null && rawConf !== undefined
    ? (rawConf <= 1 && rawConf > 0 ? rawConf * 100 : rawConf)
    : null;
  const confColor = conf !== null && conf >= 80 ? 'var(--color-gain)' : conf !== null && conf >= 60 ? 'var(--color-warn)' : 'var(--color-ink-muted)';
  const isStale = analysis.generated_at ? (Date.now() - new Date(analysis.generated_at).getTime() > 12 * 3600 * 1000) : false;

  return (
    <div
      className="ws-surface ws-section-body"
      onClick={onClick}
      style={{
        cursor: 'pointer',
        display: 'flex',
        flexDirection: 'column',
        gap: '10px',
        opacity: isStale ? 0.8 : 1,
      }}
    >
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '14px', color: 'var(--color-ink)' }}>
            {analysis.symbol}
          </strong>
          <span className={decisionPillClass(analysis.decision)}>
            {(analysis.decision || 'WAIT').toUpperCase()}
          </span>
          {isStale && (
            <span className="ws-pill ws-pill--warn" title="Signal is older than 12 hours">
              STALE
            </span>
          )}
        </div>
        {conf !== null && (
          <span className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 700, color: confColor }}>
            {conf.toFixed(0)}%
          </span>
        )}
      </div>

      <div>
        {isExpanded && analysis.rationale ? (
          <div style={{ marginTop: '4px', marginBottom: '6px' }}>
            <PhasedRationaleView text={analysis.rationale} variant="card" />
          </div>
        ) : (
          <p
            style={{
              fontFamily: 'var(--font-sans)',
              fontSize: '12.5px',
              color: 'var(--color-ink-secondary)',
              lineHeight: 1.55,
              margin: 0,
              display: '-webkit-box',
              WebkitLineClamp: 3,
              WebkitBoxOrient: 'vertical',
              overflow: 'hidden',
            }}
          >
            {cleanDisplayText(analysis.rationale) || 'No analytical rationale recorded.'}
          </p>
        )}
        {analysis.rationale && analysis.rationale.length > 80 && (
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              setIsExpanded(!isExpanded);
            }}
            style={{
              background: 'none',
              border: 'none',
              padding: '6px 0 0 0',
              fontSize: '11.5px',
              fontFamily: 'var(--font-sans)',
              color: 'var(--color-ink-muted)',
              cursor: 'pointer',
              fontWeight: 600,
            }}
          >
            {isExpanded ? 'Collapse thesis' : 'Expand thesis'}
          </button>
        )}
      </div>

      <div
        style={{
          display: 'flex',
          flexDirection: 'column',
          gap: '6px',
          marginTop: 'auto',
          paddingTop: '10px',
          borderTop: '1px solid var(--color-rule-soft)',
        }}
      >
        {(analysis.stop_loss || analysis.take_profit) && (
          <div className="tabular-nums" style={{ display: 'flex', justifyContent: 'space-between', fontSize: '11.5px', fontFamily: 'var(--font-mono)' }}>
            <span style={{ color: 'var(--color-loss)' }}>SL {fmt.price(analysis.stop_loss, analysis.symbol)}</span>
            <span style={{ color: 'var(--color-gain)' }}>TP {fmt.price(analysis.take_profit, analysis.symbol)}</span>
          </div>
        )}
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <span className="tabular-nums" style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
            {fmt.ago(analysis.generated_at)}
          </span>
          <button
            type="button"
            className="ws-btn-subtle"
            onClick={(e) => {
              e.stopPropagation();
              onDossierClick(analysis);
            }}
            title="Inspect Decision Dossier"
          >
            Dossier
          </button>
        </div>
      </div>
    </div>
  );
};
