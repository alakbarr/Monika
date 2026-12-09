import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { getSavedLocale, setSavedLocale, useLocale } from '../i18nCopy';

describe('i18nCopy locale store', () => {
  beforeEach(() => {
    localStorage.clear();
    setSavedLocale('id');
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    localStorage.clear();
    setSavedLocale('id');
  });

  it('switches between id and en, persists to localStorage, and handles blocked storage', () => {
    const { result } = renderHook(() => useLocale());
    expect(result.current[0]).toBe('id');
    expect(getSavedLocale()).toBe('id');

    act(() => {
      result.current[1]('en');
    });
    expect(result.current[0]).toBe('en');
    expect(localStorage.getItem('monika_locale')).toBe('en');

    // Invalid fallback -> 'id'
    setSavedLocale('fr' as never);
    expect(getSavedLocale()).toBe('id');

    // Storage blocked error handled cleanly
    const setSpy = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('storage blocked');
    });
    setSavedLocale('en');
    expect(getSavedLocale()).toBe('en');
    setSpy.mockRestore();
  });

  it('hydrates saved en locale on module init and falls back to id on SSR or storage error', async () => {
    localStorage.setItem('monika_locale', 'en');
    vi.resetModules();
    const modEn = await import('../i18nCopy');
    expect(modEn.getSavedLocale()).toBe('en');

    const getSpy = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('blocked');
    });
    vi.resetModules();
    const modErr = await import('../i18nCopy');
    expect(modErr.getSavedLocale()).toBe('id');
    getSpy.mockRestore();

    const origWin = globalThis.window;
    vi.stubGlobal('window', undefined);
    try {
      vi.resetModules();
      const modSsr = await import('../i18nCopy');
      expect(modSsr.getSavedLocale()).toBe('id');
      modSsr.setSavedLocale('en');
      expect(modSsr.getSavedLocale()).toBe('en');
    } finally {
      vi.stubGlobal('window', origWin);
    }
  });
});
