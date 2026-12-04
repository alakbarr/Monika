import React from 'react';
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
    <div style={{ display: 'inline-flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
      <div className="ws-seg-group" style={{ padding: '2px', background: 'var(--color-canvas)' }}>
        {([
          [1, '1P', '1 · FULL CHART'],
          [2, '2P', '2 · CHART + 1 IND'],
          [3, '3P', '3 · CHART + 2 IND'],
        ] as const).map(([count, shortLabel, ariaLabel]) => {
          const active = paneCount === count;
          return (
            <button
              key={count}
              type="button"
              aria-label={ariaLabel}
              aria-pressed={active}
              title={ariaLabel}
              onClick={() => onChangePaneCount(count)}
              className={`ws-seg-btn ${active ? 'ws-seg-btn--active' : ''}`}
              style={{
                height: '22px',
                padding: '0 7px',
                fontSize: '11px',
                fontFamily: 'var(--font-mono)',
              }}
            >
              {shortLabel}
            </button>
          );
        })}
      </div>

      {paneCount >= 2 && (
        <select
          aria-label="Pane 1 Indicator"
          className="ws-select"
          value={slot0}
          onChange={(e) => onChangePaneOscillator(0, e.target.value as OscillatorPaneId)}
          style={{
            height: '26px',
            padding: '0 6px',
            fontSize: '11px',
            background: 'var(--color-canvas)',
          }}
        >
          {OSCILLATOR_OPTIONS.map((opt) => (
            <option key={opt.id} value={opt.id}>
              P1: {opt.label}
            </option>
          ))}
        </select>
      )}

      {paneCount >= 3 && (
        <select
          aria-label="Pane 2 Indicator"
          className="ws-select"
          value={slot1}
          onChange={(e) => onChangePaneOscillator(1, e.target.value as OscillatorPaneId)}
          style={{
            height: '26px',
            padding: '0 6px',
            fontSize: '11px',
            background: 'var(--color-canvas)',
          }}
        >
          {OSCILLATOR_OPTIONS.map((opt) => (
            <option key={opt.id} value={opt.id}>
              P2: {opt.label}
            </option>
          ))}
        </select>
      )}
    </div>
  );
};
