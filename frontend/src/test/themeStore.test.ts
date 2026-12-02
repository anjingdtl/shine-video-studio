import { beforeEach, describe, expect, it, vi } from 'vitest';
import {
  __resetThemeStoreForTests,
  applyThemeToDocument,
  bootstrapTheme,
  getTheme,
  setTheme,
  subscribeTheme,
} from '../theme/themeStore';

beforeEach(() => {
  window.localStorage.clear();
  __resetThemeStoreForTests();
  document.documentElement.removeAttribute('data-theme');
  document.documentElement.removeAttribute('data-appearance');
  document.documentElement.style.colorScheme = '';
  document.querySelector('meta[name="theme-color"]')?.remove();
  window.history.replaceState(null, '', '/');
});

describe('single Guofeng theme store', () => {
  it('defaults to qingdai and safely migrates legacy stored preferences', () => {
    expect(getTheme()).toBe('qingdai');

    __resetThemeStoreForTests();
    window.localStorage.setItem('shine-theme', 'dark');
    expect(getTheme()).toBe('qingdai');

    __resetThemeStoreForTests();
    window.localStorage.setItem('shine-theme', 'cuiyu');
    expect(getTheme()).toBe('cuiyu');
  });

  it('applies a theme immediately to the document, storage and subscribers', () => {
    const listener = vi.fn();
    const unsubscribe = subscribeTheme(listener);
    setTheme('danxia');
    expect(getTheme()).toBe('danxia');
    expect(document.documentElement.dataset.theme).toBe('danxia');
    expect(document.documentElement.dataset.appearance).toBe('light');
    expect(document.documentElement.style.colorScheme).toBe('light');
    expect(window.localStorage.getItem('shine-theme')).toBe('danxia');
    expect(document.querySelector('meta[name="theme-color"]')?.getAttribute('content')).toBe('#f4e7d2');
    expect(listener).toHaveBeenCalledTimes(1);

    setTheme('danxia');
    expect(listener).toHaveBeenCalledTimes(1);
    unsubscribe();
    setTheme('baoxiang');
    expect(listener).toHaveBeenCalledTimes(1);
  });

  it('never changes the route or business URL while switching', () => {
    window.history.replaceState(null, '', '#d/creative');
    setTheme('ziyuan');
    expect(window.location.hash).toBe('#d/creative');
  });

  it('keeps working when localStorage throws', () => {
    const getItem = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('blocked');
    });
    const setItem = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('blocked');
    });
    try {
      expect(getTheme()).toBe('qingdai');
      expect(() => setTheme('hupo')).not.toThrow();
      expect(getTheme()).toBe('hupo');
      expect(document.documentElement.dataset.theme).toBe('hupo');
    } finally {
      getItem.mockRestore();
      setItem.mockRestore();
    }
  });

  it('restores the stored theme once at bootstrap', () => {
    window.localStorage.setItem('shine-theme', 'ziyuan');
    expect(bootstrapTheme()).toBe('ziyuan');
    expect(document.documentElement.dataset.theme).toBe('ziyuan');
    expect(window.localStorage.getItem('shine-theme')).toBe('ziyuan');
    expect(bootstrapTheme()).toBe('ziyuan');
  });

  it('follows storage events from other tabs', () => {
    bootstrapTheme();
    const listener = vi.fn();
    subscribeTheme(listener);
    window.dispatchEvent(new StorageEvent('storage', { key: 'shine-theme', newValue: 'baoxiang' }));
    expect(getTheme()).toBe('baoxiang');
    expect(document.documentElement.dataset.theme).toBe('baoxiang');
    expect(listener).toHaveBeenCalledTimes(1);

    window.dispatchEvent(new StorageEvent('storage', { key: 'shine-theme', newValue: 'not-a-theme' }));
    expect(getTheme()).toBe('qingdai');
    expect(document.documentElement.dataset.theme).toBe('qingdai');
  });

  it('ignores storage events for unrelated keys', () => {
    bootstrapTheme();
    const listener = vi.fn();
    subscribeTheme(listener);
    window.dispatchEvent(new StorageEvent('storage', { key: 'shine-font', newValue: 'large' }));
    expect(listener).not.toHaveBeenCalled();
  });

  it('applies silk-light appearance and browser colour without React', () => {
    applyThemeToDocument('cuiyu');
    expect(document.documentElement.dataset.theme).toBe('cuiyu');
    expect(document.documentElement.dataset.appearance).toBe('light');
    expect(document.documentElement.style.colorScheme).toBe('light');
    expect(document.documentElement.style.getPropertyValue('--asset-bg-silk')).toContain('/themes/cuiyu/bg-silk.webp');
    expect(document.documentElement.style.getPropertyValue('--asset-brocade')).toContain('/themes/cuiyu/brocade-tile.webp');
    expect(document.documentElement.style.getPropertyValue('--asset-corner-floral')).toContain('/themes/cuiyu/corner-floral.png');
    expect(document.querySelector('meta[name="theme-color"]')?.getAttribute('content')).toBe('#f1e7d6');
  });
});
