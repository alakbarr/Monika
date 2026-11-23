// ==============================================================================
// File: src/theme/tokens.ts
// Description: Swiss Editorial & Unboxed Sculptural Design System Tokens
// Centralizes all CSS variable references and Canvas/WebGL hex palettes so zero
// raw hex literals appear in component .tsx files (G1 Token Integrity).
// ==============================================================================

import type { ITheme } from '@xterm/xterm';
import {
  ALABASTER_TOKENS,
  CANONICAL_CHAPTERS,
  OBSIDIAN_TOKENS,
  SHARED_GLYPHS,
} from './generated-tokens';

export { ALABASTER_TOKENS, CANONICAL_CHAPTERS, OBSIDIAN_TOKENS, SHARED_GLYPHS };

export const colors = {
  // Architectural Surfaces & Swiss Liquid Glass v4.0
  canvas: 'var(--color-canvas)',
  well: 'var(--color-well)',
  wellHover: 'var(--color-well-hover)',
  wellSunken: 'var(--color-well-sunken)',
  surfaceElevated: 'var(--color-surface-elevated)',
  glassSurface: 'var(--color-glass-surface)',
  glassSurfaceElevated: 'var(--color-glass-surface-elevated)',
  glassChrome: 'var(--color-glass-chrome)',
  glassDock: 'var(--color-glass-dock)',
  glassBorder: 'var(--color-glass-border)',
  glassSpecularTop: 'var(--color-glass-specular-top)',
  dockBg: 'var(--color-dock-bg)',
  dockFg: 'var(--color-dock-fg)',

  // Backward-compatible surface aliases
  desktop: 'var(--color-canvas)',
  paper: 'var(--color-well)',
  paperRaised: 'var(--color-canvas)',
  surface: 'var(--color-well)',
  surfaceCard: 'var(--color-canvas)',
  surfaceHover: 'var(--color-well-hover)',
  surfaceSubtle: 'var(--color-well)',

  // Ink Hierarchy
  ink: 'var(--color-ink)',
  inkSecondary: 'var(--color-ink-secondary)',
  inkMuted: 'var(--color-ink-muted)',
  inkSoft: 'var(--color-ink-secondary)',
  textPrimary: 'var(--color-ink)',
  textSecondary: 'var(--color-ink-secondary)',
  textMuted: 'var(--color-ink-muted)',
  textWhite: 'var(--color-ink)',

  // Architectural Hairline Rules
  rule: 'var(--color-rule)',
  ruleStrong: 'var(--color-rule-strong)',
  border: 'var(--color-rule)',
  borderStrong: 'var(--color-rule-strong)',
  borderFocus: 'var(--color-ink)',

  // Semantic Financial Truth
  gain: 'var(--color-gain)',
  gainBg: 'var(--color-gain-bg)',
  gainBorder: 'var(--color-gain-border)',
  loss: 'var(--color-loss)',
  lossBg: 'var(--color-loss-bg)',
  lossBorder: 'var(--color-loss-border)',
  warn: 'var(--color-warn)',
  warnBg: 'var(--color-warn-bg)',
  warnBorder: 'var(--color-warn-border)',
  info: 'var(--color-info)',
  infoBg: 'var(--color-info-bg)',
  infoBorder: 'var(--color-info-border)',

  // Legacy Semantic Aliases
  primary: 'var(--color-ink)',
  primaryActive: 'var(--color-primary-active)',
  primaryDim: 'var(--color-primary-dim)',
  brass: 'var(--color-warn)',
  brassBright: 'var(--color-warn)',
  ledgerGreen: 'var(--color-gain)',
  ledgerRed: 'var(--color-loss)',
  profit: 'var(--color-gain)',
  profitDim: 'var(--color-gain-bg)',
  lossDim: 'var(--color-loss-bg)',
  warnDim: 'var(--color-warn-bg)',
  active: 'var(--color-gain)',
  paused: 'var(--color-warn)',
  error: 'var(--color-loss)',

  // Console
  consoleBg: 'var(--color-console-bg)',
  consolePhosphor: 'var(--color-console-phosphor)',
  consoleDim: 'var(--color-console-dim)',
} as const;

export const fonts = {
  editorial: 'var(--font-editorial)',
  sans: 'var(--font-sans)',
  mono: 'var(--font-mono)',
  precision: 'var(--font-mono)',
  narrative: 'var(--font-sans)',
  display: 'var(--font-editorial)',
  number: 'var(--font-mono)',
} as const;

export const fontSizes = {
  monument: 'var(--text-monument)',
  hero: 'var(--text-hero)',
  displayLg: 'var(--text-display-lg)',
  displayMd: 'var(--text-display-md)',
  displaySm: 'var(--text-display-sm)',
  titleLg: 'var(--text-title-lg)',
  titleMd: 'var(--text-title-md)',
  titleSm: 'var(--text-title-sm)',
  titleXs: 'var(--text-title-xs)',
  bodyLg: 'var(--text-body-lg)',
  bodyMd: 'var(--text-body-md)',
  bodySm: 'var(--text-body-sm)',
  caption: 'var(--text-caption)',
  xs: 'var(--text-xs)',
} as const;

export const radii = {
  xs: 'var(--radius-xs)',
  sm: 'var(--radius-sm)',
  md: 'var(--radius-md)',
  lg: 'var(--radius-lg)',
  xl: 'var(--radius-xl)',
  pill: 'var(--radius-pill)',
  card: 'var(--radius-card)',
} as const;

/**
 * Lightweight-Charts Canvas Palette (requires resolved hex/rgba strings for HTML5 Canvas)
 */
export const getChartPalette = (isLight: boolean) => {
  const t = isLight ? ALABASTER_TOKENS : OBSIDIAN_TOKENS;
  return {
    background: t['surface/0'],
    textColor: t['text/secondary'],
    gridColor: isLight ? 'rgba(17, 18, 21, 0.05)' : 'rgba(243, 244, 246, 0.05)',
    borderScale: t['border/default'],
    upColor: t['status/profit'],
    downColor: t['status/loss'],
    obBull: t['status/profit'],
    obBear: t['status/loss'],
    fvgBull: t['status/info'],
    fvgBear: t['status/warn'],
    chochColor: t['status/warn'],
    bosColor: t['text/primary'],
    timesfmMedian: t['status/info'],
    timesfmCone: isLight ? 'rgba(29, 78, 216, 0.28)' : 'rgba(96, 165, 250, 0.28)',

  // Moving Averages (EMA / SMA / WMA)
  ema9: isLight ? '#2563EB' : '#60A5FA',
  ema20: isLight ? '#D97706' : '#FBBF24',
  ema21: isLight ? '#F59E0B' : '#FCD34D',
  ema50: isLight ? '#7C3AED' : '#A78BFA',
  ema100: isLight ? '#0D9488' : '#2DD4BF',
  ema200: isLight ? '#E11D48' : '#FB7185',
  sma20: isLight ? '#4F46E5' : '#818CF8',
  sma50: isLight ? '#059669' : '#34D399',
  sma200: isLight ? '#DC2626' : '#F87171',
  wma20: isLight ? '#0891B2' : '#38BDF8',

  // Volatility Channels (Bollinger / Keltner / Donchian)
  bbUpper: isLight ? '#2563EB' : '#60A5FA',
  bbMid: isLight ? 'rgba(37, 99, 235, 0.45)' : 'rgba(96, 165, 250, 0.45)',
  bbLower: isLight ? '#2563EB' : '#60A5FA',
  kcUpper: isLight ? '#7C3AED' : '#A78BFA',
  kcMid: isLight ? 'rgba(124, 58, 237, 0.45)' : 'rgba(167, 139, 250, 0.45)',
  kcLower: isLight ? '#7C3AED' : '#A78BFA',
  dcUpper: isLight ? '#0D9488' : '#2DD4BF',
  dcMid: isLight ? 'rgba(13, 148, 136, 0.45)' : 'rgba(45, 212, 191, 0.45)',
  dcLower: isLight ? '#0D9488' : '#2DD4BF',

  // VWAP & Supertrend
  vwapColor: isLight ? '#EA580C' : '#FB923C',
  supertrendBull: isLight ? '#0D7A52' : '#10B981',
  supertrendBear: isLight ? '#C82838' : '#F43F5E',

  // Ichimoku Cloud
  ichimokuTenkan: isLight ? '#2563EB' : '#60A5FA',
  ichimokuKijun: isLight ? '#DC2626' : '#F87171',
  ichimokuSenkouA: isLight ? '#0D7A52' : '#34D399',
  ichimokuSenkouB: isLight ? '#C82838' : '#FB7185',

  // Pivot Points
  pivotP: isLight ? '#4B5563' : '#9CA3AF',
  pivotR: isLight ? '#C82838' : '#F43F5E',
  pivotS: isLight ? '#0D7A52' : '#10B981',

  // Volume Profile & Structure Liquidity
  pocColor: isLight ? '#D97706' : '#FBBF24',
  vahValColor: isLight ? '#4B5563' : '#9CA3AF',
  eqPoolColor: isLight ? '#8B5CF6' : '#C4B5FD',

  // Volume Bars & Volume MA
  volUp: isLight ? 'rgba(13, 122, 82, 0.4)' : 'rgba(16, 185, 129, 0.4)',
  volDown: isLight ? 'rgba(200, 40, 56, 0.4)' : 'rgba(244, 63, 94, 0.4)',
  volMa: isLight ? '#D97706' : '#FBBF24',

  // Sub-pane Oscillators
  rsiLine: isLight ? '#7C3AED' : '#A78BFA',
  rsiBand: isLight ? 'rgba(124, 58, 237, 0.15)' : 'rgba(167, 139, 250, 0.15)',
  macdLine: isLight ? '#2563EB' : '#60A5FA',
  macdSignal: isLight ? '#EA580C' : '#FB923C',
  macdHistBull: isLight ? 'rgba(13, 122, 82, 0.65)' : 'rgba(16, 185, 129, 0.65)',
  macdHistBear: isLight ? 'rgba(200, 40, 56, 0.65)' : 'rgba(244, 63, 94, 0.65)',
  stochK: isLight ? '#2563EB' : '#60A5FA',
  stochD: isLight ? '#EA580C' : '#FB923C',
  adxLine: isLight ? '#4B5563' : '#E5E7EB',
  plusDi: isLight ? '#0D7A52' : '#10B981',
  minusDi: isLight ? '#C82838' : '#F43F5E',
  atrLine: isLight ? '#0891B2' : '#38BDF8',
  cvdBull: isLight ? '#0D7A52' : '#10B981',
  cvdBear: isLight ? '#C82838' : '#F43F5E',
  yzVolLine: isLight ? '#6366F1' : '#818CF8',

  // Execution & AI Overlay Markers
  posEntry: t['status/info'],
  posSl: t['status/loss'],
  posTp: t['status/profit'],
  aiEntry: isLight ? '#7C3AED' : '#8B5CF6',
  aiSl: isLight ? '#B91C1C' : '#F87171',
  aiTp: isLight ? '#059669' : '#34D399',
  };
};

/**
 * XTerm.js Terminal Themes (Monika Swiss Precision Obsidian & Alabaster)
 */
export const DARK_TERMINAL_THEME: ITheme = {
  background: OBSIDIAN_TOKENS['surface/0'],
  foreground: OBSIDIAN_TOKENS['text/primary'],
  cursor: OBSIDIAN_TOKENS['accent/primary'],
  cursorAccent: OBSIDIAN_TOKENS['surface/0'],
  selectionBackground: 'rgba(56, 189, 248, 0.22)',
  selectionForeground: '#FFFFFF',
  black: OBSIDIAN_TOKENS['surface/0'],
  red: OBSIDIAN_TOKENS['status/loss'],
  green: OBSIDIAN_TOKENS['status/profit'],
  yellow: OBSIDIAN_TOKENS['status/warn'],
  blue: OBSIDIAN_TOKENS['status/info'],
  magenta: '#A78BFA',
  cyan: OBSIDIAN_TOKENS['accent/primary'],
  white: OBSIDIAN_TOKENS['text/primary'],
  brightBlack: OBSIDIAN_TOKENS['text/muted'],
  brightRed: '#FB7185',
  brightGreen: '#34D399',
  brightYellow: '#FBBF24',
  brightBlue: '#93C5FD',
  brightMagenta: '#C4B5FD',
  brightCyan: '#6EE7B7',
  brightWhite: '#FFFFFF',
};

export const LIGHT_TERMINAL_THEME: ITheme = {
  background: ALABASTER_TOKENS['surface/0'],
  foreground: ALABASTER_TOKENS['text/primary'],
  cursor: ALABASTER_TOKENS['accent/primary'],
  cursorAccent: ALABASTER_TOKENS['surface/0'],
  selectionBackground: 'rgba(3, 105, 161, 0.16)',
  selectionForeground: ALABASTER_TOKENS['text/primary'],
  black: ALABASTER_TOKENS['text/primary'],
  red: ALABASTER_TOKENS['status/loss'],
  green: ALABASTER_TOKENS['status/profit'],
  yellow: ALABASTER_TOKENS['status/warn'],
  blue: ALABASTER_TOKENS['status/info'],
  magenta: '#6D28D9',
  cyan: ALABASTER_TOKENS['accent/primary'],
  white: ALABASTER_TOKENS['surface/1'],
  brightBlack: ALABASTER_TOKENS['text/muted'],
  brightRed: '#E11D48',
  brightGreen: '#059669',
  brightYellow: '#B45309',
  brightBlue: '#2563EB',
  brightMagenta: '#7C3AED',
  brightCyan: '#0D9488',
  brightWhite: '#FFFFFF',
};

export const LIGHT_TERMINAL_THEME_ADJUSTED: ITheme = {
  ...LIGHT_TERMINAL_THEME,
  yellow: '#92400E',
  brightYellow: '#B45309',
};
