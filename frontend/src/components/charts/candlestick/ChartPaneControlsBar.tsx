import React from 'react';
import { LayoutPanelTop } from 'lucide-react';
import type { OscillatorPaneId } from './renderOscillatorPanes';

const OSCILLATOR_OPTIONS: ReadonlyArray<{ id: OscillatorPaneId; label: string }> = [
  { id: 'volume', label: 'Volume' },
  { id: 'rsi', label: 'RSI (14)' },
  { id: 'macd', label: 'MACD' },
  { id: 'stochastic', label: 'Stochastic' },
  { id: 'adx', label: 'ADX / DI' },
  { id: 'atr', label: 'ATR' },
  { id: 'cvd', label: 'CVD / Volatility' },
];

interface ChartPaneControlsBarProps {
  paneCount: 1 | 2 | 3;
  paneOscillators: string[];
  onChangePaneCount: (count: 1 | 2 | 3) => void;
  onChangePaneOscillator: (slotIndex: 0 | 1, oscId: OscillatorPaneId) => void;
}

export const ChartPaneControlsBar: React.FC<ChartPaneControlsBarProps> = ({
  paneCount,
  paneOscillators,
  onChangePaneCount,
  onChangePaneOscillator,
}) => {
  const slot0 = (paneOscillators[0] || 'volume') as OscillatorPaneId;
  const slot1 = (paneOscillators[1] || 'rsi') as OscillatorPaneId;

  return (
    <div
      style={{
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
        flexWrap: 'wrap',
        gap: '10px',
        padding: '6px 12px',
        background: 'var(--color-paper-sunken)',
        borderBottom: '1px solid var(--color-rule)',
        fontSize: '11px',
        fontFamily: 'var(--font-precision)',
      }}
    >
      <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
        <LayoutPanelTop size={12} />
        <span style={{ color: 'var(--color-ink-muted)', fontWeight: 700 }}>PANES:</span>
        {([
          [1, '1 · FULL CHART'],
          [2, '2 · CHART + 1 IND'],
          [3, '3 · CHART + 2 IND'],
        ] as const).map(([count, label]) => {
          const active = paneCount === count;
          return (
            <button
              key={count}
              type="button"
              aria-pressed={active}
              onClick={() => onChangePaneCount(count)}
              style={{
                padding: '3px 9px',
                borderRadius: '2px',
                border: `1px solid ${active ? 'var(--color-ink)' : 'var(--color-rule)'}`,
                background: active ? 'var(--color-ink)' : 'var(--color-surface)',
                color: active ? 'var(--color-canvas)' : 'var(--color-ink)',
                cursor: 'pointer',
                fontSize: '11px',
                fontWeight: active ? 700 : 500,
              }}
            >
              {label}
            </button>
          );
        })}
      </div>

      {paneCount >= 2 && (
        <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexWrap: 'wrap' }}>
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: '5px' }}>
            <span style={{ color: 'var(--color-ink-muted)' }}>PANE 1:</span>
            <select
              aria-label="Pane 1 Indicator"
              value={slot0}
              onChange={(e) => onChangePaneOscillator(0, e.target.value as OscillatorPaneId)}
              style={{
                padding: '2px 6px',
                fontSize: '11px',
                borderRadius: '2px',
                border: '1px solid var(--color-rule)',
                background: 'var(--color-surface)',
                color: 'var(--color-ink)',
              }}
            >
              {OSCILLATOR_OPTIONS.map((opt) => (
                <option key={opt.id} value={opt.id}>
                  {opt.label}
                </option>
              ))}
            </select>
          </label>

          {paneCount >= 3 && (
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: '5px' }}>
              <span style={{ color: 'var(--color-ink-muted)' }}>PANE 2:</span>
              <select
                aria-label="Pane 2 Indicator"
                value={slot1}
                onChange={(e) => onChangePaneOscillator(1, e.target.value as OscillatorPaneId)}
                style={{
                  padding: '2px 6px',
                  fontSize: '11px',
                  borderRadius: '2px',
                  border: '1px solid var(--color-rule)',
                  background: 'var(--color-surface)',
                  color: 'var(--color-ink)',
                }}
              >
                {OSCILLATOR_OPTIONS.map((opt) => (
                  <option key={opt.id} value={opt.id}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>
      )}
    </div>
  );
};
