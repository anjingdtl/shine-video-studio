import { describe, expect, it } from 'vitest';
import {
  DEFAULT_THEME_ID,
  getThemeAssetCssVars,
  getThemeDefinition,
  parseThemeId,
  resolveActiveTheme,
  THEME_IDS,
  ThemeRegistry,
  THEMES,
} from '../theme/guofengThemes';

describe('six-theme Guofeng registry', () => {
  it('contains exactly the six stable Guofeng ids with qingdai as default', () => {
    expect(DEFAULT_THEME_ID).toBe('qingdai');
    expect(THEME_IDS).toEqual(['qingdai', 'danxia', 'cuiyu', 'ziyuan', 'hupo', 'baoxiang']);
    expect(new Set(THEME_IDS).size).toBe(6);
    expect(Object.keys(ThemeRegistry)).toEqual(THEME_IDS);
  });

  it('keeps metadata, four swatches, patterns and previews complete and unique', () => {
    for (const theme of THEMES) {
      expect(theme.name.trim()).not.toBe('');
      expect(theme.subtitle.trim()).not.toBe('');
      expect(theme.description.trim()).not.toBe('');
      expect(theme.appearance).toBe('light');
      expect(theme.swatches).toHaveLength(4);
      for (const swatch of theme.swatches) {
        expect(swatch.name.trim()).not.toBe('');
        expect(swatch.hex).toMatch(/^#[0-9a-f]{6}$/i);
      }
      expect(theme.preview.background).toMatch(/^#[0-9a-f]{6}$/i);
      expect(theme.preview.surface).toMatch(/^#[0-9a-f]{6}$/i);
      expect(theme.preview.accent).toMatch(/^#[0-9a-f]{6}$/i);
      expect(theme.preview.gold).toMatch(/^#[0-9a-f]{6}$/i);
      expect(theme.preview.text).toMatch(/^#[0-9a-f]{6}$/i);
      expect(theme.preview.onAccent).toMatch(/^#[0-9a-f]{6}$/i);
      expect(theme.ornament.motifLabel.trim()).not.toBe('');
      expect(theme.assets.bgSilk).toBe(`/themes/${theme.id}/bg-silk.webp`);
      expect(theme.assets.brocadeTile).toBe(`/themes/${theme.id}/brocade-tile.webp`);
      expect(theme.assets.cornerFloral).toBe(`/themes/${theme.id}/corner-floral.png`);
      expect(theme.assets.cloudOrnament).toBe(`/themes/${theme.id}/cloud-ornament.png`);
      expect(theme.assets.plaqueFrame).toBe(`/themes/${theme.id}/plaque-frame.png`);
      const cssVars = getThemeAssetCssVars(theme.id);
      expect(cssVars['--asset-bg-silk']).toContain(`/themes/${theme.id}/bg-silk.webp`);
      expect(cssVars['--asset-plaque-frame']).toContain(`/themes/${theme.id}/plaque-frame.png`);
    }
    expect(new Set(THEMES.map((theme) => theme.name)).size).toBe(6);
    expect(new Set(THEMES.map((theme) => theme.preview.background)).size).toBe(6);
    expect(new Set(THEMES.map((theme) => theme.ornament.patternId)).size).toBe(6);
  });

  it('parses known Guofeng ids and falls back to qingdai for legacy or invalid values', () => {
    for (const id of THEME_IDS) expect(parseThemeId(id)).toBe(id);
    for (const legacy of ['light', 'dark', 'xianxia', 'cyberpunk', 'cinema', 'comic']) {
      expect(parseThemeId(legacy)).toBe('qingdai');
    }
    expect(parseThemeId('')).toBe('qingdai');
    expect(parseThemeId(null)).toBe('qingdai');
    expect(parseThemeId(undefined)).toBe('qingdai');
    expect(parseThemeId(42)).toBe('qingdai');
  });

  it('resolves definitions cleanly from the single registry', () => {
    expect(getThemeDefinition('qingdai').name).toBe('青黛月华');
    expect(getThemeDefinition('danxia').name).toBe('丹霞金缕');
    expect(resolveActiveTheme('hupo').name).toBe('琥珀沉香');
    expect(resolveActiveTheme('unknown-id').id).toBe('qingdai');
  });
});
