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
    <div
      style={{
        padding: '13px 18px',
        borderBottom: '1px solid var(--color-rule-soft)',
        background: 'var(--color-well)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
        gap: '12px',
      }}
    >
      <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
        <SlidersHorizontal size={15} style={{ color: 'var(--color-ink)' }} />
        <div
          id="indicator-studio-title"
          style={{
            fontFamily: 'var(--font-sans)',
            fontSize: '14px',
            fontWeight: 600,
            color: 'var(--color-ink)',
            display: 'flex',
            alignItems: 'center',
            gap: '8px',
          }}
        >
          <span>Indicator Studio</span>
          <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>
            {symbol}
          </span>
          {isSymbolOverride && <span className="ws-pill ws-pill--warn">PINNED OVERRIDE</span>}
        </div>
      </div>

      <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
        <div className="ws-seg-group" style={{ padding: '2px', background: 'var(--color-canvas)' }}>
          <button
            type="button"
            onClick={() => setScope('global')}
            className={`ws-seg-btn ${scope === 'global' ? 'ws-seg-btn--active' : ''}`}
            style={{ height: '24px', padding: '0 9px', fontSize: '11.5px', display: 'inline-flex', alignItems: 'center', gap: '4px' }}
            title="Save changes to global chart default for all symbols"
          >
            <Globe size={11} /> Global
          </button>
          <button
            type="button"
            onClick={() => setScope('symbol')}
            className={`ws-seg-btn ${scope === 'symbol' ? 'ws-seg-btn--active' : ''}`}
            style={{ height: '24px', padding: '0 9px', fontSize: '11.5px', display: 'inline-flex', alignItems: 'center', gap: '4px' }}
            title={`Pin custom indicator workspace exclusively for ${symbol}`}
          >
            <Pin size={11} /> {symbol}
          </button>
        </div>

        {isSymbolOverride && (
          <button
            type="button"
            onClick={onResetOverride}
            className="ws-btn-subtle"
            title="Discard custom override and inherit Global Workspace"
          >
            <RotateCcw size={12} /> Reset
          </button>
        )}

        <button
          type="button"
          onClick={onClose}
          aria-label="Close indicator studio"
          className="ws-icon-btn"
          style={{ width: '28px', height: '28px', minWidth: '28px', minHeight: '28px' }}
        >
          <X size={15} />
        </button>
      </div>
    </div>

    <div
      style={{
        padding: '10px 18px',
        borderBottom: '1px solid var(--color-rule-soft)',
        background: 'var(--color-canvas)',
        display: 'flex',
        flexWrap: 'wrap',
        alignItems: 'center',
        justifyContent: 'space-between',
        gap: '8px',
      }}
    >
      <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
        <span style={{ fontFamily: 'var(--font-sans)', fontSize: '11.5px', color: 'var(--color-ink-muted)', fontWeight: 500 }}>
          Presets:
        </span>
        {PRESET_OPTIONS.map((p) => {
          const isSelected = activeConfig.preset_id === p.id;
          return (
            <button
              key={p.id}
              type="button"
              onClick={() => onApplyPreset(p.id)}
              className={`ws-chip ${isSelected ? 'ws-chip--active' : ''}`}
              style={{ display: 'inline-flex', alignItems: 'center', gap: '4px' }}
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
        className="ws-btn-subtle"
        style={{
          borderColor: activeConfig.vision_sync_enabled ? 'var(--color-gain-border)' : undefined,
          background: activeConfig.vision_sync_enabled ? 'var(--color-gain-bg)' : undefined,
          color: activeConfig.vision_sync_enabled ? 'var(--color-gain)' : 'var(--color-ink-muted)',
        }}
        title="Stage 2 AI Vision Sync: Transmits enabled technical indicators and SMC zones into LLM vision analysis context"
      >
        <Sparkles size={12} />
        <span>AI Stage 2 Vision Sync:</span>
        <strong>{activeConfig.vision_sync_enabled ? 'ON' : 'OFF'}</strong>
      </button>
    </div>
  </>
);
