import React, { useState, useEffect } from 'react';
import { Layers, Activity, Cpu, TrendingUp, Sliders } from 'lucide-react';
import { useDashboardStore } from '../../store/dashboardStore';
import type { ChartPresetId, ChartWorkspaceConfig } from '../../types/ui';
import { countActiveIndicators, countCustomIndicators } from '../../lib/chartWorkspaceHelpers';
import { IndicatorStudioHeader } from './IndicatorStudioHeader';
import { OverlaysTab } from './indicator_studio/tabs/OverlaysTab';
import { OscillatorsTab } from './indicator_studio/tabs/OscillatorsTab';
import { SmcTab } from './indicator_studio/tabs/SmcTab';
import { ExecutionTab } from './indicator_studio/tabs/ExecutionTab';
import { CustomIndicatorsTab } from './indicator_studio/tabs/CustomIndicatorsTab';

interface IndicatorStudioPopoverProps {
  isOpen: boolean;
  onClose: () => void;
  symbol: string;
}

type StudioTab = 'overlays' | 'oscillators' | 'smc' | 'execution' | 'custom';

export const IndicatorStudioPopover: React.FC<IndicatorStudioPopoverProps> = ({ isOpen, onClose, symbol }) => {
  useDashboardStore((s) => s.chartConfigs);
  const getEffectiveChartConfig = useDashboardStore((s) => s.getEffectiveChartConfig);
  const saveChartWorkspaceConfig = useDashboardStore((s) => s.saveChartWorkspaceConfig);
  const applyChartPreset = useDashboardStore((s) => s.applyChartPreset);
  const resetSymbolChartOverride = useDashboardStore((s) => s.resetSymbolChartOverride);

  const { config: activeConfig, isSymbolOverride } = getEffectiveChartConfig(symbol);
  const [scope, setScope] = useState<'global' | 'symbol'>(isSymbolOverride ? 'symbol' : 'global');
  const [activeTab, setActiveTab] = useState<StudioTab>('overlays');

  useEffect(() => {
    if (isSymbolOverride) setScope('symbol');
  }, [isSymbolOverride, symbol]);

  useEffect(() => {
    if (!isOpen) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isOpen, onClose]);

  if (!isOpen) return null;

  const counts = countActiveIndicators(activeConfig);
  const customCount = countCustomIndicators(activeConfig);
  const commitConfig = (mutator: (prev: ChartWorkspaceConfig) => ChartWorkspaceConfig) => {
    const updated = mutator(JSON.parse(JSON.stringify(activeConfig)));
    updated.preset_id = 'custom';
    saveChartWorkspaceConfig(symbol, updated, scope);
  };

  const tabButton = (id: StudioTab, icon: React.ReactNode, label: string, count?: number) => {
    const active = activeTab === id;
    return (
      <button
        type="button"
        onClick={() => setActiveTab(id)}
        className={`ws-seg-btn ${active ? 'ws-seg-btn--active' : ''}`}
        style={{
          flex: 1,
          height: '30px',
          display: 'inline-flex',
          alignItems: 'center',
          justifyContent: 'center',
          gap: '6px',
          whiteSpace: 'nowrap',
        }}
      >
        {icon}
        <span>{label}</span>
        {count !== undefined && (
          <span
            style={{
              fontSize: '10.5px',
              fontFamily: 'var(--font-mono)',
              padding: '0 5px',
              borderRadius: '999px',
              background: active ? 'rgba(255,255,255,0.2)' : 'var(--color-canvas)',
              color: active ? 'inherit' : 'var(--color-ink-muted)',
            }}
          >
            {count}
          </span>
        )}
      </button>
    );
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="indicator-studio-title"
      className="editorial-modal-scrim"
      style={{ zIndex: 10000, padding: '16px', display: 'flex', alignItems: 'center', justifyContent: 'center' }}
      onClick={onClose}
    >
      <div
        onClick={(e) => e.stopPropagation()}
        style={{
          width: '100%',
          maxWidth: '720px',
          maxHeight: '90vh',
          background: 'var(--color-canvas)',
          border: '1px solid var(--color-rule)',
          borderRadius: '14px',
          boxShadow: '0 24px 56px rgba(0, 0, 0, 0.28)',
          display: 'flex',
          flexDirection: 'column',
          overflow: 'hidden',
        }}
      >
        <IndicatorStudioHeader
          symbol={symbol}
          scope={scope}
          setScope={setScope}
          isSymbolOverride={isSymbolOverride}
          activeConfig={activeConfig}
          onResetOverride={async () => {
            await resetSymbolChartOverride(symbol);
            setScope('global');
          }}
          onApplyPreset={(id: ChartPresetId) => applyChartPreset(symbol, id, scope)}
          onToggleVisionSync={() =>
            commitConfig((prev) => {
              prev.vision_sync_enabled = !prev.vision_sync_enabled;
              return prev;
            })
          }
          onClose={onClose}
        />

        <div style={{ padding: '10px 18px', borderBottom: '1px solid var(--color-rule-soft)', background: 'var(--color-canvas)', flexShrink: 0 }}>
          <div className="ws-seg-group" style={{ display: 'flex', width: '100%' }}>
            {tabButton('overlays', <Layers size={13} />, 'Overlays', counts.overlaysCount)}
            {tabButton('oscillators', <Activity size={13} />, 'Oscillators', counts.oscillatorsCount)}
            {tabButton('smc', <TrendingUp size={13} />, 'SMC & Structure', counts.smcCount)}
            {tabButton('execution', <Cpu size={13} />, 'AI & Execution')}
            {tabButton('custom', <Sliders size={13} />, 'Custom', customCount)}
          </div>
        </div>

        <div
          style={{
            flex: 1,
            minHeight: 0,
            padding: '16px 18px',
            overflowY: 'auto',
          }}
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
            {activeTab === 'overlays' && <OverlaysTab activeConfig={activeConfig} commitConfig={commitConfig} />}
            {activeTab === 'oscillators' && <OscillatorsTab activeConfig={activeConfig} commitConfig={commitConfig} />}
            {activeTab === 'smc' && <SmcTab activeConfig={activeConfig} commitConfig={commitConfig} />}
            {activeTab === 'execution' && <ExecutionTab activeConfig={activeConfig} commitConfig={commitConfig} />}
            {activeTab === 'custom' && (
              <CustomIndicatorsTab activeConfig={activeConfig} commitConfig={commitConfig} symbol={symbol} />
            )}
          </div>
        </div>

        <div
          style={{
            padding: '12px 18px',
            borderTop: '1px solid var(--color-rule-soft)',
            background: 'var(--color-well)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: '12px',
            flexShrink: 0,
          }}
        >
          <div
            style={{
              fontFamily: 'var(--font-sans)',
              fontSize: '12px',
              color: 'var(--color-ink-muted)',
              display: 'flex',
              alignItems: 'center',
              gap: '8px',
            }}
          >
            <span>
              Target:{' '}
              <strong style={{ color: 'var(--color-ink)' }}>
                {scope === 'global' ? 'All Assets (Global Default)' : `${symbol} Only`}
              </strong>
            </span>
            <span>·</span>
            <span style={{ fontFamily: 'var(--font-mono)', fontSize: '11.5px' }}>{counts.total} active</span>
          </div>
          <button
            type="button"
            onClick={onClose}
            style={{
              height: '32px',
              padding: '0 18px',
              fontSize: '12.5px',
              fontFamily: 'var(--font-sans)',
              fontWeight: 600,
              background: 'var(--color-ink)',
              color: 'var(--color-on-inverted)',
              border: 'none',
              borderRadius: '8px',
              cursor: 'pointer',
            }}
          >
            Done
          </button>
        </div>
      </div>
    </div>
  );
};
