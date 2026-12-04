// ==============================================================================
// File: src/components/charts/candlestick/ChartControlsToolbar.tsx
// Description: Compact 2-row chart workstation toolbar:
// Row 1: Symbol dropdown, live quote/spread/source, timeframes, refresh, fullscreen.
// Row 2: Preset dropdown, Indicator Studio, Vision Sync, scope pill, pane controls, draw toggle.
// ==============================================================================

import React from 'react';
import {
  RefreshCw,
  Maximize2,
  Minimize2,
  Sparkles,
  SlidersHorizontal,
  Pin,
  Globe,
  Pencil,
} from 'lucide-react';
import { formatPrice, PRESET_BUTTONS, TIMEFRAMES } from './chartUtils';
import type { ChartPresetId, ChartWorkspaceConfig } from '../../../types/ui';

interface ChartControlsToolbarProps {
  symbol: string;
  displaySymbols: string[];
  lastPrice: number | null;
  spreadPips: number | null;
  source: string;
  timeframe: string;
  loading: boolean;
  activeConfig: ChartWorkspaceConfig;
  isSymbolPinned: boolean;
  isStudioOpen: boolean;
  isFullscreen: boolean;
  isDrawBarVisible: boolean;
  drawingCount: number;
  activeIndicatorsCount: { total: number };
  paneControls: React.ReactNode;
  onSelectSymbol: (s: string) => void;
  onSelectTimeframe: (tf: string) => void;
  onRefresh: () => void;
  onApplyPreset: (presetId: ChartPresetId) => void;
  onOpenStudio: () => void;
  onToggleVisionSync: () => void;
  onToggleFullscreen: () => void;
  onToggleDrawBar: () => void;
}

export const ChartControlsToolbar: React.FC<ChartControlsToolbarProps> = ({
  symbol,
  displaySymbols,
  lastPrice,
  spreadPips,
  source,
  timeframe,
  loading,
  activeConfig,
  isSymbolPinned,
  isStudioOpen,
  isFullscreen,
  isDrawBarVisible,
  drawingCount,
  activeIndicatorsCount,
  paneControls,
  onSelectSymbol,
  onSelectTimeframe,
  onRefresh,
  onApplyPreset,
  onOpenStudio,
  onToggleVisionSync,
  onToggleFullscreen,
  onToggleDrawBar,
}) => {
  const renderSourcePill = (src: string) => {
    switch (src) {
      case 'mt5':
      case 'live_broker':
        return (
          <span className="ws-pill ws-pill--gain">
            <span style={{ width: '6px', height: '6px', borderRadius: '50%', background: 'var(--color-gain)' }} />
            MT5 LIVE
          </span>
        );
      case 'database':
        return <span className="ws-pill">DB HISTORICAL</span>;
      case 'synthetic_preview':
        return <span className="ws-pill ws-pill--warn">SYNTHETIC PREVIEW</span>;
      case 'unavailable':
      default:
        return <span className="ws-pill ws-pill--loss">UNAVAILABLE</span>;
    }
  };

  return (
    <div style={{ flexShrink: 0 }}>
      {/* Row 1: Symbol selector, live quote/spread/source, timeframes, refresh & expand */}
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: '8px',
          padding: '9px 14px',
          borderBottom: '1px solid var(--color-rule-soft)',
          background: 'var(--color-canvas)',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexWrap: 'wrap' }}>
          <select
            aria-label="Chart Symbol"
            className="ws-select"
            value={symbol.toUpperCase()}
            onChange={(e) => onSelectSymbol(e.target.value)}
            style={{
              height: '28px',
              padding: '0 8px',
              fontFamily: 'var(--font-mono)',
              fontWeight: 700,
              fontSize: '12px',
            }}
          >
            {displaySymbols.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>

          {lastPrice !== null && (
            <div style={{ display: 'flex', alignItems: 'center', gap: '7px', flexWrap: 'wrap' }}>
              <span
                className="tabular-nums"
                style={{
                  fontSize: '16px',
                  fontWeight: 700,
                  fontFamily: 'var(--font-mono)',
                  color: 'var(--color-ink)',
                }}
              >
                {formatPrice(lastPrice, symbol)}
              </span>
              {spreadPips !== null && (
                <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>
                  SPREAD {spreadPips.toFixed(1)}p
                </span>
              )}
              {renderSourcePill(source)}
            </div>
          )}
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
          <div className="ws-seg-group" style={{ padding: '2px' }}>
            {TIMEFRAMES.map((tf) => {
              const isTfSelected = timeframe === tf;
              return (
                <button
                  key={tf}
                  type="button"
                  aria-label={`Select ${tf} timeframe`}
                  onClick={() => onSelectTimeframe(tf)}
                  className={`ws-seg-btn ${isTfSelected ? 'ws-seg-btn--active' : ''}`}
                  style={{
                    height: '24px',
                    padding: '0 7px',
                    fontSize: '11px',
                    fontFamily: 'var(--font-mono)',
                  }}
                >
                  {tf}
                </button>
              );
            })}
          </div>

          <button
            type="button"
            onClick={onRefresh}
            disabled={loading}
            className="ws-icon-btn"
            style={{ width: '28px', height: '28px', minWidth: '28px', minHeight: '28px' }}
            aria-label="Refresh Market Candles & Telemetry"
            title="Refresh Market Candles & Telemetry"
          >
            <RefreshCw size={13} className={loading ? 'animate-spin' : ''} />
          </button>

          <button
            type="button"
            onClick={onToggleFullscreen}
            className="ws-icon-btn"
            style={{
              width: '28px',
              height: '28px',
              minWidth: '28px',
              minHeight: '28px',
              background: isFullscreen ? 'var(--color-ink)' : undefined,
              color: isFullscreen ? 'var(--color-on-inverted)' : undefined,
              borderColor: isFullscreen ? 'var(--color-ink)' : undefined,
            }}
            aria-label={isFullscreen ? 'Exit Fullscreen' : 'Enter Fullscreen Workstation'}
            title={isFullscreen ? 'Exit Fullscreen' : 'Enter Fullscreen Workstation'}
          >
            {isFullscreen ? <Minimize2 size={13} /> : <Maximize2 size={13} />}
          </button>
        </div>
      </div>

      {/* Row 2: Preset selector, Indicator Studio, Vision Sync, Scope pill, Panes & Draw toggle */}
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: '8px',
          padding: '6px 14px',
          borderBottom: '1px solid var(--color-rule-soft)',
          background: 'var(--color-well)',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
          <select
            aria-label="Chart Preset"
            className="ws-select"
            value={activeConfig.preset_id}
            onChange={(e) => onApplyPreset(e.target.value as ChartPresetId)}
            style={{
              height: '26px',
              padding: '0 8px',
              fontSize: '11.5px',
              background: 'var(--color-canvas)',
            }}
          >
            <option value="custom" disabled>
              Custom Preset
            </option>
            {PRESET_BUTTONS.map((p) => (
              <option key={p.id} value={p.id}>
                {p.label}
              </option>
            ))}
          </select>

          <button
            type="button"
            onClick={onOpenStudio}
            className={`ws-btn-subtle ${isStudioOpen ? 'ws-btn-subtle--active' : ''}`}
            title="Open Indicator Studio"
          >
            <SlidersHorizontal size={12} />
            <span>Indicators</span>
            <span
              style={{
                padding: '0 5px',
                borderRadius: '999px',
                fontSize: '10.5px',
                fontFamily: 'var(--font-mono)',
                fontWeight: 700,
                background: isStudioOpen ? 'var(--color-canvas)' : 'var(--color-well)',
                color: 'var(--color-ink)',
              }}
            >
              {activeIndicatorsCount.total}
            </span>
          </button>

          <button
            type="button"
            onClick={onToggleVisionSync}
            className="ws-btn-subtle"
            style={{
              borderColor: activeConfig.vision_sync_enabled ? 'var(--color-gain-border)' : undefined,
              background: activeConfig.vision_sync_enabled ? 'var(--color-gain-bg)' : undefined,
              color: activeConfig.vision_sync_enabled ? 'var(--color-gain)' : 'var(--color-ink-muted)',
            }}
            title="Toggle AI Vision & Quant Telemetry Synchronization"
          >
            <Sparkles size={12} />
            <span>{activeConfig.vision_sync_enabled ? 'Vision Sync' : 'Vision Off'}</span>
          </button>

          <span
            className={`ws-pill ${isSymbolPinned ? 'ws-pill--warn' : ''}`}
            title={isSymbolPinned ? 'This asset has a custom pinned configuration' : 'Using global workspace defaults'}
          >
            {isSymbolPinned ? <Pin size={10} /> : <Globe size={10} />}
            <span>{isSymbolPinned ? `Pinned (${symbol})` : 'Global'}</span>
          </span>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
          {paneControls}

          <button
            type="button"
            onClick={onToggleDrawBar}
            aria-label="Toggle Drawing Tools"
            aria-expanded={isDrawBarVisible}
            className={`ws-btn-subtle ${isDrawBarVisible ? 'ws-btn-subtle--active' : ''}`}
            title="Toggle Drawing Tools"
          >
            <Pencil size={12} />
            <span>Draw</span>
            {drawingCount > 0 && (
              <span
                style={{
                  padding: '0 5px',
                  borderRadius: '999px',
                  fontSize: '10.5px',
                  fontFamily: 'var(--font-mono)',
                  fontWeight: 700,
                  background: 'var(--color-canvas)',
                  color: 'var(--color-ink)',
                }}
              >
                {drawingCount}
              </span>
            )}
          </button>
        </div>
      </div>
    </div>
  );
};
