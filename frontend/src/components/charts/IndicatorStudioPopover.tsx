import React, { useState, useEffect } from 'react';
import { Layers, Activity, Cpu, TrendingUp } from 'lucide-react';
import { useDashboardStore } from '../../store/dashboardStore';
import type { ChartPresetId, ChartWorkspaceConfig } from '../../types/ui';
import { countActiveIndicators } from '../../lib/chartWorkspaceHelpers';
import { IndicatorStudioHeader } from './IndicatorStudioHeader';
import { OverlaysTab } from './indicator_studio/tabs/OverlaysTab';
import { OscillatorsTab } from './indicator_studio/tabs/OscillatorsTab';
import { SmcTab } from './indicator_studio/tabs/SmcTab';
import { ExecutionTab } from './indicator_studio/tabs/ExecutionTab';

interface IndicatorStudioPopoverProps {
  isOpen: boolean;
  onClose: () => void;
  symbol: string;
}

type StudioTab = 'overlays' | 'oscillators' | 'smc' | 'execution';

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
        style={{
          flex: 1,
          padding: '10px 14px',
          fontSize: '11px',
          fontFamily: 'var(--font-mono)',
          fontWeight: active ? 700 : 500,
          textTransform: 'uppercase',
          letterSpacing: '0.06em',
          background: active ? 'var(--color-canvas)' : 'transparent',
          color: active ? 'var(--color-ink)' : 'var(--color-ink-secondary)',
          border: 'none',
          borderBottom: `2px solid ${active ? 'var(--color-ink)' : 'transparent'}`,
          cursor: 'pointer',
          display: 'inline-flex',
          alignItems: 'center',
          justifyContent: 'center',
          gap: '6px',
        }}
      >
        {icon}
        <span>{label}</span>
        {count !== undefined && (
          <span style={{ fontSize: '11px', padding: '0 5px', borderRadius: '999px', background: 'var(--color-well-sunken, rgba(0,0,0,0.06))', color: 'var(--color-ink-muted)' }}>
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
        style={{ width: '100%', maxWidth: '720px', maxHeight: '90vh', background: 'var(--color-canvas)', border: '1px solid var(--color-rule-strong)', boxShadow: 'var(--shadow-modal, 0 20px 45px rgba(0,0,0,0.35))', display: 'flex', flexDirection: 'column', overflow: 'hidden' }}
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
          onToggleVisionSync={() => commitConfig((prev) => { prev.vision_sync_enabled = !prev.vision_sync_enabled; return prev; })}
          onClose={onClose}
        />

        <div style={{ display: 'flex', borderBottom: '1px solid var(--color-rule)', background: 'var(--color-well)', overflowX: 'auto' }}>
          {tabButton('overlays', <Layers size={13} />, 'Overlays', counts.overlaysCount)}
          {tabButton('oscillators', <Activity size={13} />, 'Oscillators', counts.oscillatorsCount)}
          {tabButton('smc', <TrendingUp size={13} />, 'SMC & Structure', counts.smcCount)}
          {tabButton('execution', <Cpu size={13} />, 'AI & Execution')}
        </div>

        <div style={{ padding: '20px', overflowY: 'auto', maxHeight: 'calc(90vh - 180px)', display: 'flex', flexDirection: 'column', gap: '16px' }}>
          {activeTab === 'overlays' && <OverlaysTab activeConfig={activeConfig} commitConfig={commitConfig} />}
          {activeTab === 'oscillators' && <OscillatorsTab activeConfig={activeConfig} commitConfig={commitConfig} />}
          {activeTab === 'smc' && <SmcTab activeConfig={activeConfig} commitConfig={commitConfig} />}
          {activeTab === 'execution' && <ExecutionTab activeConfig={activeConfig} commitConfig={commitConfig} />}
        </div>

        <div style={{ padding: '12px 20px', borderTop: '1px solid var(--color-rule)', background: 'var(--color-well)', display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '12px' }}>
          <div style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-ink-muted)', display: 'flex', alignItems: 'center', gap: '10px' }}>
            <span>Target: <strong style={{ color: 'var(--color-ink)' }}>{scope === 'global' ? 'All Assets (Global Default)' : `${symbol} Only`}</strong></span>
            <span>•</span>
            <span>{counts.total} active components</span>
          </div>
          <button
            type="button"
            onClick={onClose}
            style={{ padding: '6px 16px', fontSize: '12px', fontFamily: 'var(--font-mono)', fontWeight: 600, background: 'var(--color-ink)', color: 'var(--color-canvas)', border: 'none', borderRadius: '2px', cursor: 'pointer', letterSpacing: '0.04em' }}
          >
            Done
          </button>
        </div>
      </div>
    </div>
  );
};
