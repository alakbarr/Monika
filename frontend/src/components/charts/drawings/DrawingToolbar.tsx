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
  { id: 'cursor', label: 'Cursor / Select Drawing', short: 'Select', icon: <MousePointer size={12} /> },
  { id: 'trendline', label: 'Trendline (2 clicks)', short: 'Trend', icon: <TrendingUp size={12} /> },
  { id: 'horizontal', label: 'Horizontal Level (1 click)', short: 'H-Line', icon: <Minus size={12} /> },
  { id: 'ray', label: 'Ray (2 clicks)', short: 'Ray', icon: <MoveUpRight size={12} /> },
  { id: 'rect', label: 'Rectangle Zone (2 clicks)', short: 'Rect', icon: <Square size={12} /> },
  { id: 'fib', label: 'Fibonacci Retracement (2 clicks)', short: 'Fib', icon: <SlidersHorizontal size={12} /> },
  { id: 'text', label: 'Text Annotation (1 click)', short: 'Text', icon: <Type size={12} /> },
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
      padding: '6px 14px',
      background: 'var(--color-canvas)',
      borderBottom: '1px solid var(--color-rule-soft)',
      flexShrink: 0,
    }}
  >
    <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
      <div className="ws-seg-group" style={{ padding: '2px' }}>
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
              className={`ws-seg-btn ${active ? 'ws-seg-btn--active' : ''}`}
              style={{
                height: '24px',
                padding: '0 8px',
                fontSize: '11px',
                display: 'inline-flex',
                alignItems: 'center',
                gap: '4px',
              }}
            >
              {btn.icon}
              <span>{btn.short}</span>
            </button>
          );
        })}
      </div>

      {activeTool === 'text' && (
        <div className="ws-input-box" style={{ height: '26px' }}>
          <input
            type="text"
            aria-label="Drawing Note Text"
            placeholder="Annotation label..."
            value={textDraftLabel}
            onChange={(e) => onTextDraftLabelChange(e.target.value)}
            style={{ width: '130px', fontSize: '11.5px' }}
          />
        </div>
      )}
    </div>

    <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
      {activeTool !== 'cursor' && (
        <span className="ws-pill ws-pill--warn">
          {activeTool === 'horizontal' || activeTool === 'text'
            ? 'Click chart to place'
            : draftPointCount === 0
              ? 'Click point 1/2'
              : 'Click point 2/2 (Esc cancels)'}
        </span>
      )}
      <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>
        OBJECTS: {drawingCount}
      </span>
      {selectedDrawingId && (
        <button
          type="button"
          disabled={busy}
          onClick={onDeleteSelected}
          aria-label="Delete Selected Drawing"
          className="ws-btn-subtle"
          style={{
            borderColor: 'var(--color-loss-border)',
            color: 'var(--color-loss)',
            background: 'var(--color-loss-bg)',
          }}
        >
          <Trash2 size={11} />
          <span>Delete</span>
        </button>
      )}
      {drawingCount > 0 && (
        <button
          type="button"
          disabled={busy}
          onClick={onClearAll}
          aria-label="Clear All Drawings"
          className="ws-btn-subtle"
        >
          Clear All
        </button>
      )}
    </div>
  </div>
);
