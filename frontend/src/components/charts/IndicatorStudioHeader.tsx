import React from 'react';
import { X, SlidersHorizontal, RotateCcw, Sparkles, Check, Globe, Pin } from 'lucide-react';
import type { ChartPresetId, ChartWorkspaceConfig } from '../../types/ui';

const PRESET_OPTIONS: Array<{ id: ChartPresetId; label: string; desc: string }> = [
  { id: 'smc_institutional', label: 'SMC Institutional', desc: 'OB, FVG, Liquidity, VWAP & TimesFM Cone' },
  { id: 'trend_momentum', label: 'Trend & Momentum', desc: 'EMA Ribbon, Supertrend, MACD & ADX' },
  { id: 'volatility_reversion', label: 'Volatility & Reversion', desc: 'Bollinger, Keltner, Donchian, RSI & YZ Vol' },
  { id: 'quant_orderflow', label: 'Orderflow & Quant', desc: 'CVD, Volume Profile, VWAP & TimesFM' },
];

interface IndicatorStudioHeaderProps {
  symbol: string;
  scope: 'global' | 'symbol';
  setScope: (s: 'global' | 'symbol') => void;
  isSymbolOverride: boolean;
  activeConfig: ChartWorkspaceConfig;
  onResetOverride: () => void;
  onApplyPreset: (id: ChartPresetId) => void;
  onToggleVisionSync: () => void;
  onClose: () => void;
}

export const IndicatorStudioHeader: React.FC<IndicatorStudioHeaderProps> = ({
  symbol,
  scope,
  setScope,
  isSymbolOverride,
  activeConfig,
  onResetOverride,
  onApplyPreset,
  onToggleVisionSync,
  onClose,
}) => (
  <>
    <div style={{ padding: '14px 20px', borderBottom: '1px solid var(--color-rule)', background: 'var(--color-well)', display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '12px' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
        <SlidersHorizontal size={16} style={{ color: 'var(--color-ink)' }} />
        <div>
          <div id="indicator-studio-title" style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.08em', color: 'var(--color-ink)', display: 'flex', alignItems: 'center', gap: '8px' }}>
            <span>Indicator Studio</span>
            <span style={{ fontSize: '11px', padding: '1px 6px', borderRadius: '2px', background: 'var(--color-canvas)', border: '1px solid var(--color-rule)', color: 'var(--color-ink-secondary)' }}>
              {symbol}
            </span>
            {isSymbolOverride && (
              <span style={{ fontSize: '11px', padding: '1px 6px', background: 'var(--color-warn-bg, rgba(217, 119, 6, 0.15))', color: 'var(--color-warn)', border: '1px solid var(--color-warn)', fontWeight: 600, letterSpacing: '0.05em' }}>
                PINNED OVERRIDE
              </span>
            )}
          </div>
        </div>
      </div>

      <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
        <div style={{ display: 'inline-flex', background: 'var(--color-canvas)', border: '1px solid var(--color-rule)', padding: '2px', borderRadius: '3px' }}>
          <button
            type="button"
            onClick={() => setScope('global')}
            style={{ padding: '4px 8px', fontSize: '11px', fontFamily: 'var(--font-mono)', border: 'none', cursor: 'pointer', display: 'inline-flex', alignItems: 'center', gap: '4px', background: scope === 'global' ? 'var(--color-ink)' : 'transparent', color: scope === 'global' ? 'var(--color-canvas)' : 'var(--color-ink-secondary)', fontWeight: scope === 'global' ? 600 : 400, transition: 'all 0.15s ease' }}
            title="Save changes to global chart default for all symbols"
          >
            <Globe size={12} /> Global
          </button>
          <button
            type="button"
            onClick={() => setScope('symbol')}
            style={{ padding: '4px 8px', fontSize: '11px', fontFamily: 'var(--font-mono)', border: 'none', cursor: 'pointer', display: 'inline-flex', alignItems: 'center', gap: '4px', background: scope === 'symbol' ? 'var(--color-ink)' : 'transparent', color: scope === 'symbol' ? 'var(--color-canvas)' : 'var(--color-ink-secondary)', fontWeight: scope === 'symbol' ? 600 : 400, transition: 'all 0.15s ease' }}
            title={`Pin custom indicator workspace exclusively for ${symbol}`}
          >
            <Pin size={12} /> {symbol}
          </button>
        </div>

        {isSymbolOverride && (
          <button
            type="button"
            onClick={onResetOverride}
            style={{ padding: '4px 8px', fontSize: '11px', fontFamily: 'var(--font-mono)', border: '1px solid var(--color-rule)', background: 'var(--color-canvas)', color: 'var(--color-ink-secondary)', cursor: 'pointer', display: 'inline-flex', alignItems: 'center', gap: '4px' }}
            title="Discard custom override and inherit Global Workspace"
          >
            <RotateCcw size={12} /> Reset
          </button>
        )}

        <button type="button" onClick={onClose} aria-label="Close indicator studio" style={{ background: 'transparent', border: 'none', color: 'var(--color-ink-muted)', cursor: 'pointer', padding: '4px', display: 'inline-flex', alignItems: 'center' }}>
          <X size={16} />
        </button>
      </div>
    </div>

    <div style={{ padding: '12px 20px', borderBottom: '1px solid var(--color-rule)', background: 'var(--color-canvas)', display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between', gap: '12px' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
        <span style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-ink-muted)', textTransform: 'uppercase', letterSpacing: '0.05em', fontWeight: 600 }}>
          1-Click Presets:
        </span>
        {PRESET_OPTIONS.map((p) => {
          const isSelected = activeConfig.preset_id === p.id;
          return (
            <button
              key={p.id}
              type="button"
              onClick={() => onApplyPreset(p.id)}
              style={{
                padding: '4px 10px',
                fontSize: '11px',
                fontFamily: 'var(--font-mono)',
                border: `1px solid ${isSelected ? 'var(--color-ink)' : 'var(--color-rule)'}`,
                background: isSelected ? 'var(--color-well)' : 'var(--color-canvas)',
                color: isSelected ? 'var(--color-ink)' : 'var(--color-ink-secondary)',
                fontWeight: isSelected ? 600 : 400,
                cursor: 'pointer',
                display: 'inline-flex',
                alignItems: 'center',
                gap: '5px',
                transition: 'all 0.15s ease',
              }}
              title={p.desc}
            >
              {isSelected && <Check size={11} style={{ color: 'var(--color-gain)' }} />}
              {p.label}
            </button>
          );
        })}
      </div>

      <button
        type="button"
        onClick={onToggleVisionSync}
        style={{
          padding: '4px 10px',
          fontSize: '11px',
          fontFamily: 'var(--font-mono)',
          border: `1px solid ${activeConfig.vision_sync_enabled ? 'var(--color-gain)' : 'var(--color-rule)'}`,
          background: activeConfig.vision_sync_enabled ? 'var(--color-gain-bg, rgba(16, 185, 129, 0.1))' : 'var(--color-well)',
          color: activeConfig.vision_sync_enabled ? 'var(--color-gain)' : 'var(--color-ink-muted)',
          cursor: 'pointer',
          display: 'inline-flex',
          alignItems: 'center',
          gap: '6px',
          fontWeight: 600,
        }}
        title="Stage 2 AI Vision Sync: Transmits enabled technical indicators and SMC zones into LLM vision analysis context"
      >
        <Sparkles size={12} />
        <span>AI Stage 2 Vision Sync:</span>
        <span>{activeConfig.vision_sync_enabled ? 'ON' : 'OFF'}</span>
      </button>
    </div>
  </>
);
