import React from 'react';

interface WinRateGaugeProps {
  winRate: number; // 0-100
  label?: string;
  size?: number;
}

export const WinRateGauge: React.FC<WinRateGaugeProps> = ({
  winRate,
  label = 'WIN RATE',
  size = 148,
}) => {
  const isValid = typeof winRate === 'number' && Number.isFinite(winRate);
  const clamped = isValid ? Math.max(0, Math.min(100, winRate)) : 0;
  const r = 46;
  const circumference = 2 * Math.PI * r;
  const offset = circumference * (1 - clamped / 100);
  const strokeColor =
    clamped >= 55
      ? 'var(--color-gain)'
      : clamped >= 45
        ? 'var(--color-warn)'
        : 'var(--color-loss)';

  return (
    <div
      style={{
        display: 'inline-flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
        gap: '6px',
      }}
    >
      <svg
        width={size}
        height={size}
        viewBox="0 0 120 120"
        role="img"
        aria-label={`${label}: ${isValid ? clamped.toFixed(1) : 'N/A'}%`}
      >
        <circle
          cx="60"
          cy="60"
          r={r}
          fill="none"
          stroke="var(--color-rule-soft)"
          strokeWidth="10"
        />
        {clamped > 0 && (
          <circle
            cx="60"
            cy="60"
            r={r}
            fill="none"
            stroke={strokeColor}
            strokeWidth="10"
            strokeLinecap="round"
            strokeDasharray={circumference}
            strokeDashoffset={offset}
            transform="rotate(-90 60 60)"
            style={{ transition: 'stroke-dashoffset 220ms ease-out' }}
          />
        )}
        <text
          x="60"
          y="57"
          textAnchor="middle"
          fill="var(--color-ink)"
          fontSize="21"
          fontWeight="700"
          fontFamily="var(--font-mono)"
        >
          {isValid ? clamped.toFixed(1) : '—'}
          <tspan fontSize="13" fontWeight="600">
            {isValid ? '%' : ''}
          </tspan>
        </text>
        <text
          x="60"
          y="75"
          textAnchor="middle"
          fill="var(--color-ink-muted)"
          fontSize="10"
          fontWeight="600"
          fontFamily="var(--font-sans)"
        >
          {label}
        </text>
      </svg>
    </div>
  );
};
