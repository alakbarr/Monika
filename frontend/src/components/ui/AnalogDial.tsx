import React from 'react';

interface AnalogDialProps {
  value: number;
  min?: number;
  max?: number;
  label?: string;
  unit?: string;
  size?: number;
  dangerZone?: number;
  dangerInverted?: boolean;
  style?: React.CSSProperties;
}

export const AnalogDial: React.FC<AnalogDialProps> = ({
  value,
  min = 0,
  max = 100,
  label,
  unit = '%',
  size = 140,
  dangerZone,
  dangerInverted = false,
  style,
}) => {
  const isValid = typeof value === 'number' && Number.isFinite(value);
  const clamped = isValid ? Math.max(min, Math.min(max, value)) : min;
  const ratio = isValid ? (clamped - min) / (max - min || 1) : 0;

  const startAngle = 135;
  const endAngle = 405;
  const currentAngle = startAngle + ratio * (endAngle - startAngle);

  const cx = 50;
  const cy = 52;
  const r = 36;

  const polarToCartesian = (centerX: number, centerY: number, radius: number, angleInDegrees: number) => {
    const angleInRadians = ((angleInDegrees - 90) * Math.PI) / 180.0;
    return {
      x: centerX + radius * Math.cos(angleInRadians),
      y: centerY + radius * Math.sin(angleInRadians),
    };
  };

  const needleTip = polarToCartesian(cx, cy, r - 4, currentAngle);
  const pStart = polarToCartesian(cx, cy, r, startAngle);
  const pEnd = polarToCartesian(cx, cy, r, endAngle);

  const dangerRatio = dangerZone !== undefined ? Math.min(1, Math.max(0, (dangerZone - min) / (max - min || 1))) : 0;
  const dangerAngle = startAngle + dangerRatio * (endAngle - startAngle);
  const pDanger = polarToCartesian(cx, cy, r, dangerAngle);
  const dangerArcSpan = dangerInverted ? dangerRatio * 270 : (1 - dangerRatio) * 270;
  const dangerLargeArc = dangerArcSpan > 180 ? 1 : 0;

  const ticks = [0, 0.25, 0.5, 0.75, 1].map((t) => {
    const angle = startAngle + t * (endAngle - startAngle);
    const outer = polarToCartesian(cx, cy, r + 2, angle);
    const inner = polarToCartesian(cx, cy, r - 2, angle);
    return { outer, inner, angle };
  });

  return (
    <div
      style={{
        display: 'inline-flex',
        flexDirection: 'column',
        alignItems: 'center',
        fontFamily: 'var(--font-precision)',
        ...style,
      }}
    >
      <svg
        width={size}
        height={size * 0.85}
        viewBox="0 0 100 85"
        style={{ overflow: 'visible' }}
      >
        {/* Outer casing retro bezel ring */}
        <circle
          cx={cx}
          cy={cy}
          r={r + 6}
          fill="none"
          stroke="var(--color-rule)"
          strokeWidth="2"
        />

        {/* Dial Face */}
        <circle
          cx={cx}
          cy={cy}
          r={r + 4}
          fill="var(--color-paper-raised)"
          stroke="var(--color-rule)"
          strokeWidth="1.5"
        />

        {/* Dial Track Arc */}
        <path
          d={`M ${pStart.x} ${pStart.y} A ${r} ${r} 0 1 1 ${pEnd.x} ${pEnd.y}`}
          fill="none"
          stroke="var(--color-paper)"
          strokeWidth="4"
          strokeLinecap="round"
        />

        {/* Danger zone arc if specified */}
        {dangerZone !== undefined && (
          <path
            d={
              dangerInverted
                ? `M ${pStart.x} ${pStart.y} A ${r} ${r} 0 ${dangerLargeArc} 1 ${pDanger.x} ${pDanger.y}`
                : `M ${pDanger.x} ${pDanger.y} A ${r} ${r} 0 ${dangerLargeArc} 1 ${pEnd.x} ${pEnd.y}`
            }
            fill="none"
            stroke="var(--color-win-coral)"
            strokeWidth="4"
            strokeLinecap="round"
          />
        )}

        {/* Scale Ticks */}
        {ticks.map((t, idx) => (
          <line
            key={idx}
            x1={t.inner.x}
            y1={t.inner.y}
            x2={t.outer.x}
            y2={t.outer.y}
            stroke="var(--color-rule)"
            strokeWidth="1.5"
          />
        ))}

        {/* Retro Needle */}
        <line
          x1={cx}
          y1={cy}
          x2={needleTip.x}
          y2={needleTip.y}
          stroke="var(--color-loss)"
          strokeWidth="2.5"
          strokeLinecap="round"
          style={{ transition: 'all 200ms ease-out' }}
        />

        {/* Needle Center Hub */}
        <circle cx={cx} cy={cy} r="4.5" fill="var(--color-warn)" stroke="var(--color-rule)" strokeWidth="1.5" />
        <circle cx={cx} cy={cy} r="1.5" fill="var(--color-rule)" />
      </svg>

      {/* Readout Value */}
      <div style={{ textAlign: 'center', marginTop: '-12px' }}>
        <span
          className="tabular-nums"
          style={{
            fontSize: 'var(--text-title-md)',
            fontWeight: 'var(--weight-bold)',
            color: 'var(--color-ink)',
          }}
        >
          {isValid ? value.toFixed(1) : '—'}
        </span>
        {unit && (
          <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)', marginLeft: '2px' }}>
            {unit}
          </span>
        )}
      </div>

      {label && (
        <span
          style={{
            fontSize: 'var(--text-xs)',
            color: 'var(--color-ink-soft)',
            textTransform: 'uppercase',
            letterSpacing: '0.06em',
            marginTop: '4px',
          }}
        >
          {label}
        </span>
      )}
    </div>
  );
};
