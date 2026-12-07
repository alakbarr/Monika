// ==============================================================================
// File: src/components/layout/navigation.ts
// Description: 7 Swiss Editorial Workspaces (Zero-Stub Progressive Shell)
// ==============================================================================

import React from 'react';
import {
  MailDeskIcon,
  GlobeDeskIcon,
  CrtMonitorIcon,
  WaxSealDeskIcon,
  TelegraphDeskIcon,
  FloppyDiskIcon,
  NotebookDeskIcon,
} from '../ui/Icons';

export interface WorkspaceItem {
  id: string;
  roman: string;
  code: string;
  keyNum: string;
  label: string;
  subtitle: string;
  icon: React.ElementType;
  defaultTab: string;
  subTabs: { id: string; label: string }[];
}

export const WORKSPACES: WorkspaceItem[] = [
  {
    id: 'chat',
    roman: 'I',
    code: 'CHT',
    keyNum: '1',
    label: 'Chat',
    subtitle: 'Monika Orchestrator, Session History, Sub-Agents, Memories & Skills',
    icon: MailDeskIcon,
    defaultTab: 'chat',
    subTabs: [
      { id: 'chat', label: 'Chat' },
      { id: 'sessions', label: 'Session History' },
      { id: 'subagents', label: 'Sub-Agents' },
      { id: 'memories', label: 'Memories' },
      { id: 'skills', label: 'Skills' },
    ],
  },
  {
    id: 'brief_data',
    roman: 'II',
    code: 'BRF',
    keyNum: '2',
    label: 'Brief & Data',
    subtitle: 'Macro Fundamentals, Asset Analysis, Signals & Market Feeds',
    icon: GlobeDeskIcon,
    defaultTab: 'macro',
    subTabs: [
      { id: 'macro', label: 'Macro Fundamental' },
      { id: 'asset_analysis', label: 'Asset Analysis' },
      { id: 'trade_signals', label: 'Trade Signals' },
      { id: 'news', label: 'News' },
      { id: 'twitter', label: 'Twitter' },
      { id: 'vix', label: 'VIX' },
      { id: 'fedwatch', label: 'CME FedWatch' },
      { id: 'sentiment', label: 'Sentiment' },
      { id: 'calendar_cot', label: 'Calendar & COT' },
    ],
  },
  {
    id: 'terminal',
    roman: 'III',
    code: 'TRM',
    keyNum: '3',
    label: 'Terminal',
    subtitle: 'Interactive Technical Charting, Order Ticket & Active Ledger',
    icon: CrtMonitorIcon,
    defaultTab: 'trading_terminal',
    subTabs: [
      { id: 'trading_terminal', label: 'Chart & Active Ledger' },
    ],
  },
  {
    id: 'performance',
    roman: 'IV',
    code: 'PRF',
    keyNum: '4',
    label: 'Performance',
    subtitle: 'Graduation Gate, Attribution & Closed Trade Archive',
    icon: WaxSealDeskIcon,
    defaultTab: 'performance_metrics',
    subTabs: [
      { id: 'performance_metrics', label: 'Performance Metrics' },
      { id: 'trade_history', label: 'Trade History' },
    ],
  },
  {
    id: 'lab',
    roman: 'V',
    code: 'LAB',
    keyNum: '5',
    label: 'Lab',
    subtitle: 'Strategy Backtester & Multi-Model LLM Benchmark Lab',
    icon: TelegraphDeskIcon,
    defaultTab: 'strategy_backtest',
    subTabs: [
      { id: 'strategy_backtest', label: 'Strategy Backtest' },
      { id: 'llm_benchmark', label: 'LLM Benchmark' },
    ],
  },
  {
    id: 'settings',
    roman: 'VI',
    code: 'SET',
    keyNum: '6',
    label: 'Settings',
    subtitle: 'Trade & Risk, Engine & Data, LLM, Budget, Plugins/MCP, Credentials & App',
    icon: FloppyDiskIcon,
    defaultTab: 'settings_trade_risk',
    subTabs: [
      { id: 'settings_trade_risk', label: 'Trade & Risk' },
      { id: 'settings_engine_data', label: 'Engine & Data' },
      { id: 'settings_llm', label: 'LLM' },
      { id: 'settings_budget', label: 'Budget' },
      { id: 'settings_plugins_mcp', label: 'Plugins & MCP' },
      { id: 'settings_credential', label: 'Credential' },
      { id: 'settings_app', label: 'App' },
    ],
  },
  {
    id: 'system_obs',
    roman: 'VII',
    code: 'SYS',
    keyNum: '7',
    label: 'System',
    subtitle: 'Risk Fortress, Pipeline DAG, Traces, Diagnostics & PTY Shell',
    icon: NotebookDeskIcon,
    defaultTab: 'sys_risk_monitor',
    subTabs: [
      { id: 'sys_risk_monitor', label: 'Risk Fortress' },
      { id: 'sys_dag', label: 'Pipeline DAG' },
      { id: 'sys_observability', label: 'Traces & Activity' },
      { id: 'sys_diagnostics', label: 'Host Diagnostics' },
      { id: 'sys_pty', label: 'OS PTY Shell' },
    ],
  },
];

export interface NavItem {
  id: string;
  label: string;
  chapterId?: string;
  chapterRoman?: string;
  icon?: React.ElementType;
}

export const NAV_ITEMS: NavItem[] = WORKSPACES.flatMap((w) =>
  w.subTabs.map((s) => ({
    id: s.id,
    label: `${w.roman}. ${w.label} — ${s.label}`,
    chapterId: w.id,
    chapterRoman: w.roman,
    icon: w.icon,
  }))
);
