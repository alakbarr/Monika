import React from 'react';

export interface NumericParamConfig {
  key: string[];
  label: string;
  description: string;
  step: number;
  min: number;
  max: number;
  defaultVal: number;
  unit: string;
  rangeText: string;
  isInteger?: boolean;
}

export const inputStyle = (enabled: boolean): React.CSSProperties => ({
  width: '100%',
  padding: '8px 12px',
  borderRadius: '2px',
  background: enabled ? 'var(--color-surface)' : 'var(--color-surface-card)',
  border: `1px solid ${enabled ? 'var(--color-border)' : 'var(--color-rule)'}`,
  color: enabled ? 'var(--color-ink)' : 'var(--color-ink-muted)',
  fontFamily: 'var(--font-precision)',
  fontSize: '12px',
  outline: 'none',
  cursor: enabled ? 'text' : 'not-allowed',
});

export const RISK_PARAMS: NumericParamConfig[] = [
  {
    key: ['trading', 'risk', 'risk_percent_per_trade'],
    label: 'Risk Per Trade (%)',
    description: 'Percentage of account equity risked on slot #1 before slot-decay scaling',
    step: 0.05,
    min: 0.1,
    max: 5.0,
    defaultVal: 1.25,
    unit: '%',
    rangeText: '0.1% – 5.0%',
  },
  {
    key: ['trading', 'risk', 'max_daily_drawdown_percent'],
    label: 'Max Daily Drawdown',
    description: 'Intraday loss threshold halting autonomous execution for the session',
    step: 0.1,
    min: 0.5,
    max: 15.0,
    defaultVal: 3.0,
    unit: '%',
    rangeText: '0.5% – 15.0%',
  },
  {
    key: ['trading', 'risk', 'max_weekly_drawdown_percent'],
    label: 'Max Weekly Drawdown',
    description: 'Cumulative 5-day rolling capital defense ceiling before circuit break',
    step: 0.1,
    min: 1.0,
    max: 25.0,
    defaultVal: 6.0,
    unit: '%',
    rangeText: '1.0% – 25.0%',
  },
  {
    key: ['trading', 'risk', 'max_concurrent_positions'],
    label: 'Max Concurrent Positions',
    description: 'Ceiling on simultaneous open market tickets across all asset books',
    step: 1,
    min: 1,
    max: 50,
    defaultVal: 5,
    unit: 'POS',
    rangeText: '1 – 50',
    isInteger: true,
  },
  {
    key: ['trading', 'risk', 'max_portfolio_heat_pct'],
    label: 'Max Portfolio Heat',
    description: 'Maximum aggregate margin and open risk exposure across active pairs',
    step: 0.5,
    min: 0.5,
    max: 25.0,
    defaultVal: 4.0,
    unit: '%',
    rangeText: '0.5% – 25.0%',
  },
  {
    key: ['trading', 'risk', 'min_rr_ratio'],
    label: 'Minimum Risk-Reward Ratio',
    description: 'Required probabilistic reward-to-risk multiple to clear RiskGate',
    step: 0.1,
    min: 0.5,
    max: 10.0,
    defaultVal: 1.3,
    unit: 'R',
    rangeText: '0.5 – 10.0',
  },
  {
    key: ['trading', 'risk', 'consecutive_loss_pause_threshold'],
    label: 'Consecutive Loss Pause',
    description: 'Sequence of consecutive stopped trades triggering cooling suspension',
    step: 1,
    min: 1,
    max: 20,
    defaultVal: 3,
    unit: 'LOSSES',
    rangeText: '1 – 20',
    isInteger: true,
  },
];

export const SCHEDULER_PARAMS: NumericParamConfig[] = [
  {
    key: ['scheduler', 'cycle_interval_hours'],
    label: 'Cycle Interval',
    description: 'Cadence of full multi-asset LangGraph research and debate cycles',
    step: 0.5,
    min: 0.1,
    max: 72,
    defaultVal: 8.0,
    unit: 'HRS',
    rangeText: '0.1 – 72.0 hrs',
    isInteger: false,
  },
  {
    key: ['scheduler', 'news_check_minutes'],
    label: 'News Check Frequency',
    description: 'Polling interval for macroeconomic breaking news and alerts',
    step: 1,
    min: 1,
    max: 120,
    defaultVal: 5,
    unit: 'MIN',
    rangeText: '1 – 120 min',
    isInteger: true,
  },
  {
    key: ['scheduler', 'trigger_check_minutes'],
    label: 'Trigger Check Frequency',
    description: 'Evaluation cadence for pending price triggers and entry gates',
    step: 1,
    min: 1,
    max: 60,
    defaultVal: 2,
    unit: 'MIN',
    rangeText: '1 – 60 min',
    isInteger: true,
  },
];
