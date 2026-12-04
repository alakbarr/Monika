import React from 'react';
import {
  MousePointer,
  TrendingUp,
  Minus,
  MoveUpRight,
  Square,
  SlidersHorizontal,
  Type,
  Trash2,
} from 'lucide-react';
import type { DrawingToolId } from './types';

interface DrawingToolbarProps {
  activeTool: DrawingToolId;
  onSelectTool: (tool: DrawingToolId) => void;
  selectedDrawingId: string | null;
  draftPointCount: number;
  drawingCount: number;
  textDraftLabel: string;
  onTextDraftLabelChange: (val: string) => void;
  onDeleteSelected: () => void;
  onClearAll: () => void;
  busy?: boolean;
}

const TOOL_BUTTONS: ReadonlyArray<{
  id: DrawingToolId;
  label: string;
  short: string;
  icon: React.ReactNode;
}> = [
  { id: 'cursor', label: 'Cursor / Select Drawing', short: 'SEL', icon: <MousePointer size={12} /> },
  { id: 'trendline', label: 'Trendline (2 clicks)', short: 'TREND', icon: <TrendingUp size={12} /> },
  { id: 'horizontal', label: 'Horizontal Level (1 click)', short: 'H-LINE', icon: <Minus size={12} /> },
  { id: 'ray', label: 'Ray (2 clicks)', short: 'RAY', icon: <MoveUpRight size={12} /> },
  { id: 'rect', label: 'Rectangle Zone (2 clicks)', short: 'RECT', icon: <Square size={12} /> },
  { id: 'fib', label: 'Fibonacci Retracement (2 clicks)', short: 'FIB', icon: <SlidersHorizontal size={12} /> },
  { id: 'text', label: 'Text Annotation (1 click)', short: 'TEXT', icon: <Type size={12} /> },
];

export const DrawingToolbar: React.FC<DrawingToolbarProps> = ({
  activeTool,
  onSelectTool,
  selectedDrawingId,
  draftPointCount,
  drawingCount,
  textDraftLabel,
  onTextDraftLabelChange,
  onDeleteSelected,
  onClearAll,
  busy = false,
}) => (
  <div
    style={{
      display: 'flex',
      alignItems: 'center',
      justifyContent: 'space-between',
      flexWrap: 'wrap',
      gap: '8px',
      padding: '6px 12px',
      background: 'var(--color-paper-raised)',
      borderBottom: '1px solid var(--color-rule)',
      fontSize: '11px',
      fontFamily: 'var(--font-precision)',
    }}
  >
    <div style={{ display: 'flex', alignItems: 'center', gap: '4px', flexWrap: 'wrap' }}>
      <span style={{ color: 'var(--color-ink-muted)', marginRight: '4px', fontWeight: 700 }}>
        DRAW:
      </span>
      {TOOL_BUTTONS.map((btn) => {
        const active = activeTool === btn.id;
        return (
          <button
            key={btn.id}
            type="button"
            title={btn.label}
            aria-label={btn.label}
            aria-pressed={active}
            onClick={() => onSelectTool(btn.id)}
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: '4px',
              padding: '4px 8px',
              borderRadius: '2px',
              border: `1px solid ${active ? 'var(--color-brass)' : 'var(--color-rule)'}`,
              background: active ? 'var(--color-ink)' : 'var(--color-surface)',
              color: active ? 'var(--color-canvas)' : 'var(--color-ink)',
              cursor: 'pointer',
              fontSize: '11px',
              fontWeight: active ? 700 : 500,
            }}
          >
            {btn.icon}
            <span>{btn.short}</span>
          </button>
        );
      })}

      {activeTool === 'text' && (
        <input
          type="text"
          aria-label="Drawing Note Text"
          placeholder="Annotation label..."
          value={textDraftLabel}
          onChange={(e) => onTextDraftLabelChange(e.target.value)}
          style={{
            marginLeft: '4px',
            padding: '3px 8px',
            fontSize: '11px',
            borderRadius: '2px',
            border: '1px solid var(--color-rule)',
            background: 'var(--color-surface)',
            color: 'var(--color-ink)',
            width: '140px',
          }}
        />
      )}
    </div>

    <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
      {activeTool !== 'cursor' && (
        <span style={{ color: 'var(--color-brass)', fontWeight: 700 }}>
          {activeTool === 'horizontal' || activeTool === 'text'
            ? 'Click chart to place'
            : draftPointCount === 0
              ? 'Click point 1/2'
              : 'Click point 2/2 (Esc cancels)'}
        </span>
      )}
      <span style={{ color: 'var(--color-ink-muted)' }}>
        OBJECTS: {drawingCount}
      </span>
      {selectedDrawingId && (
        <button
          type="button"
          disabled={busy}
          onClick={onDeleteSelected}
          aria-label="Delete Selected Drawing"
          style={{
            display: 'inline-flex',
            alignItems: 'center',
            gap: '4px',
            padding: '3px 8px',
            borderRadius: '2px',
            border: '1px solid var(--color-loss)',
            background: 'transparent',
            color: 'var(--color-loss)',
            cursor: busy ? 'not-allowed' : 'pointer',
            fontSize: '11px',
            fontWeight: 700,
          }}
        >
          <Trash2 size={11} />
          DELETE
        </button>
      )}
      {drawingCount > 0 && (
        <button
          type="button"
          disabled={busy}
          onClick={onClearAll}
          aria-label="Clear All Drawings"
          style={{
            padding: '3px 8px',
            borderRadius: '2px',
            border: '1px solid var(--color-rule)',
            background: 'var(--color-surface)',
            color: 'var(--color-ink-secondary)',
            cursor: busy ? 'not-allowed' : 'pointer',
            fontSize: '11px',
          }}
        >
          CLEAR ALL
        </button>
      )}
    </div>
  </div>
);
