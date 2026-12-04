import React, { useCallback, useEffect, useState } from 'react';
import { api } from '../../../lib/api';
import { useDashboardStore } from '../../../store/dashboardStore';
import type { MarketStructureResponse } from '../../../types/openapi';
import { AnalysisGrid } from '../AnalysisGrid';
import { DebateOutcomesPanel } from '../DebateOutcomesPanel';
import { TechnicalSmcCard } from '../market_data/TechnicalSmcCard';

const ASSET_SYMBOLS = ['XAUUSD', 'EURUSD', 'GBPUSD', 'USDJPY', 'BTCUSD', 'XTIUSD', 'XBRUSD'];

type AssetSubTab = 'dispatches' | 'technical' | 'debates';

export const AssetAnalysisWorkspace: React.FC = () => {
  const { selectedSymbol: storeSymbol, setSelectedSymbol } = useDashboardStore();
  const activeSymbol = storeSymbol || 'EURUSD';
  const [subTab, setSubTab] = useState<AssetSubTab>('dispatches');
  const [indicators, setIndicators] = useState<Record<string, unknown> | null>(null);
  const [structure, setStructure] = useState<MarketStructureResponse | null>(null);
  const [techLoading, setTechLoading] = useState(false);

  const loadTechnical = useCallback(async (symbol: string) => {
    setTechLoading(true);
    try {
      const [indRes, structRes] = await Promise.allSettled([
        api.marketIndicators(symbol, 'H1'),
        api.marketStructure(symbol, 'H4'),
      ]);
      setIndicators(indRes.status === 'fulfilled' && indRes.value?.indicators ? indRes.value.indicators : null);
      setStructure(structRes.status === 'fulfilled' ? structRes.value : null);
    } finally {
      setTechLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadTechnical(activeSymbol);
  }, [activeSymbol, loadTechnical]);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <div className="ws-toolbar">
        <div className="ws-seg-group" role="tablist" aria-label="Asset analysis sections">
          {(
            [
              ['dispatches', 'Dispatches'],
              ['technical', 'Technical & SMC'],
              ['debates', 'Debate Broadsheet'],
            ] as Array<[AssetSubTab, string]>
          ).map(([key, label]) => (
            <button
              key={key}
              type="button"
              role="tab"
              aria-selected={subTab === key}
              className={`ws-seg-btn ${subTab === key ? 'ws-seg-btn--active' : ''}`}
              onClick={() => setSubTab(key)}
            >
              {label}
            </button>
          ))}
        </div>

        <div className="ws-toolbar-group">
          {ASSET_SYMBOLS.map((sym) => {
            const selected = sym === activeSymbol;
            return (
              <button
                key={sym}
                type="button"
                onClick={() => setSelectedSymbol(sym)}
                className={`ws-chip ${selected ? 'ws-chip--active' : ''}`}
                style={{ fontFamily: 'var(--font-mono)' }}
              >
                {sym}
              </button>
            );
          })}
        </div>
      </div>

      {subTab === 'dispatches' && <AnalysisGrid />}

      {subTab === 'technical' && (
        <TechnicalSmcCard
          selectedSymbol={activeSymbol}
          techLoading={techLoading}
          indicators={indicators}
          structure={structure}
        />
      )}

      {subTab === 'debates' && <DebateOutcomesPanel />}
    </div>
  );
};
