import React, { useCallback, useEffect, useState } from 'react';
import { api } from '../../../lib/api';
import { useDashboardStore } from '../../../store/dashboardStore';
import type { MarketStructureResponse } from '../../../types/openapi';
import { AnalysisGrid } from '../AnalysisGrid';
import { DebateOutcomesPanel } from '../DebateOutcomesPanel';
import { TechnicalSmcCard } from '../market_data/TechnicalSmcCard';

const ASSET_SYMBOLS = ['XAUUSD', 'EURUSD', 'GBPUSD', 'USDJPY', 'BTCUSD', 'XTIUSD', 'XBRUSD'];

export const AssetAnalysisWorkspace: React.FC = () => {
  const { selectedSymbol: storeSymbol, setSelectedSymbol } = useDashboardStore();
  const activeSymbol = storeSymbol || 'EURUSD';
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
    <div style={{ display: 'flex', flexDirection: 'column', gap: '24px' }}>
      <div
        className="liquid-glass-panel swiss-crosshair"
        style={{
          padding: '14px 18px',
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: '12px',
        }}
      >
        <div>
          <div className="editorial-kicker">II. ASSET CONVICTION &amp; SMC TECHNICAL SURVEILLANCE</div>
          <h2 style={{ fontFamily: 'var(--font-display)', fontSize: '22px', fontWeight: 400, margin: '2px 0 0 0', color: 'var(--color-ink)' }}>
            Per-Asset Analysis, Dialectics &amp; Market Structure
          </h2>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
          {ASSET_SYMBOLS.map((sym) => {
            const selected = sym === activeSymbol;
            return (
              <button
                key={sym}
                type="button"
                onClick={() => setSelectedSymbol(sym)}
                className="editorial-btn"
                style={{
                  background: selected ? 'var(--color-ink)' : 'var(--color-paper-raised)',
                  color: selected ? 'var(--color-surface)' : 'var(--color-ink)',
                  borderColor: selected ? 'var(--color-ink)' : 'var(--color-rule)',
                }}
              >
                {sym}
              </button>
            );
          })}
        </div>
      </div>

      <AnalysisGrid />
      <TechnicalSmcCard
        selectedSymbol={activeSymbol}
        techLoading={techLoading}
        indicators={indicators}
        structure={structure}
      />
      <DebateOutcomesPanel />
    </div>
  );
};
