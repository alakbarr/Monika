import { describe, it, expect } from 'vitest';
import {
  ALABASTER_TOKENS,
  CANONICAL_CHAPTERS,
  DARK_TERMINAL_THEME,
  LIGHT_TERMINAL_THEME,
  LIGHT_TERMINAL_THEME_ADJUSTED,
  OBSIDIAN_TOKENS,
  SHARED_GLYPHS,
  colors,
  fonts,
  fontSizes,
  getChartPalette,
  radii,
} from '../tokens';

describe('theme tokens & palettes', () => {
  it('exposes CSS variable references across colors, fonts, fontSizes, and radii', () => {
    for (const value of Object.values(colors)) {
      expect(value).toMatch(/^var\(--color-/);
    }
    for (const value of Object.values(fonts)) {
      expect(value).toMatch(/^var\(--font-/);
    }
    for (const value of Object.values(fontSizes)) {
      expect(value).toMatch(/^var\(--text-/);
    }
    for (const value of Object.values(radii)) {
      expect(value).toMatch(/^var\(--radius-/);
    }
  });

  it('re-exports generated obsidian/alabaster tokens, glyphs, and canonical chapters', () => {
    expect(OBSIDIAN_TOKENS['surface/0']).toBe('#121316');
    expect(ALABASTER_TOKENS['surface/0']).toBe('#FFFFFF');
    expect(SHARED_GLYPHS.mode_paper.ascii).toBe('[P]');
    expect(SHARED_GLYPHS.mode_live.ascii).toBe('[L]');
    expect(CANONICAL_CHAPTERS).toHaveLength(5);
    expect(CANONICAL_CHAPTERS.map((c) => c.id)).toEqual([
      'desk',
      'journal',
      'risk',
      'intelligence',
      'atelier',
    ]);
  });

  it('returns distinct light and dark canvas palettes from getChartPalette', () => {
    const light = getChartPalette(true);
    const dark = getChartPalette(false);

    expect(light.background).toBe(ALABASTER_TOKENS['surface/0']);
    expect(light.textColor).toBe(ALABASTER_TOKENS['text/secondary']);
    expect(light.gridColor).toBe('rgba(17, 18, 21, 0.05)');
    expect(light.upColor).toBe(ALABASTER_TOKENS['status/profit']);
    expect(light.downColor).toBe(ALABASTER_TOKENS['status/loss']);
    expect(light.ema9).toBe('#2563EB');
    expect(light.yzVolLine).toBe('#6366F1');
    expect(light.aiTp).toBe('#059669');

    expect(dark.background).toBe(OBSIDIAN_TOKENS['surface/0']);
    expect(dark.textColor).toBe(OBSIDIAN_TOKENS['text/secondary']);
    expect(dark.gridColor).toBe('rgba(243, 244, 246, 0.05)');
    expect(dark.upColor).toBe(OBSIDIAN_TOKENS['status/profit']);
    expect(dark.downColor).toBe(OBSIDIAN_TOKENS['status/loss']);
    expect(dark.ema9).toBe('#60A5FA');
    expect(dark.yzVolLine).toBe('#818CF8');
    expect(dark.aiTp).toBe('#34D399');

    expect(light.background).not.toBe(dark.background);
  });

  it('defines dark, light, and contrast-adjusted xterm themes', () => {
    expect(DARK_TERMINAL_THEME.background).toBe(OBSIDIAN_TOKENS['surface/0']);
    expect(LIGHT_TERMINAL_THEME.background).toBe(ALABASTER_TOKENS['surface/0']);
    expect(LIGHT_TERMINAL_THEME_ADJUSTED.background).toBe(LIGHT_TERMINAL_THEME.background);
    expect(LIGHT_TERMINAL_THEME_ADJUSTED.yellow).toBe('#92400E');
    expect(LIGHT_TERMINAL_THEME_ADJUSTED.brightYellow).toBe('#B45309');
  });
});
