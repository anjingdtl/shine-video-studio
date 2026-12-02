import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { DEFAULT_THEME_ID, THEME_ASSET_FILES, THEMES, THEME_IDS, type ThemeId } from '../theme/guofengThemes';

const readCss = (relative: string) => readFileSync(new URL(relative, import.meta.url), 'utf8');
const themesCss = readCss('../theme/themes.css');
const guofengCss = readCss('../theme/guofeng.css');
const stylesCss = readCss('../styles.css');
const assetsCss = readCss('../asset-center/assets.css');
const manual4Css = readCss('../manual4/styles/manual4.css');
const indexHtml = readCss('../../index.html');

function blockFor(id: ThemeId): string {
  const marker = `html[data-theme='${id}']`;
  const start = themesCss.indexOf(marker);
  if (start < 0) return '';
  const open = themesCss.indexOf('{', start);
  const end = themesCss.indexOf('\n}', open);
  return themesCss.slice(open + 1, end);
}

function declarations(block: string): Map<string, string> {
  const map = new Map<string, string>();
  for (const match of block.matchAll(/(--[a-z0-9-]+)\s*:\s*([^;]+);/gi)) {
    map.set(match[1], match[2].trim());
  }
  return map;
}

function relativeLuminance(hex: string): number {
  const normalized = hex.replace('#', '');
  const n = Number.parseInt(normalized, 16);
  const channels = [(n >> 16) & 255, (n >> 8) & 255, n & 255].map((c) => {
    const s = c / 255;
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2];
}

function contrastRatio(fg: string, bg: string): number {
  const l1 = relativeLuminance(fg);
  const l2 = relativeLuminance(bg);
  return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
}

const REQUIRED_TOKENS = [
  '--ui-bg',
  '--ui-bg-elevated',
  '--ui-bg-raised',
  '--ui-field',
  '--ui-text',
  '--ui-text-secondary',
  '--ui-text-muted',
  '--ui-border',
  '--ui-accent',
  '--ui-accent-strong',
  '--ui-on-accent',
  '--ui-focus',
  '--ui-contrast',
  '--ornament-tint',
  '--ornament-gold',
  '--ornament-gold-soft',
  '--asset-bg-silk',
  '--asset-brocade',
  '--asset-corner-floral',
  '--asset-cloud-ornament',
  '--asset-plaque-frame',
  '--gild-title-gradient',
  '--gild-border-gradient',
  '--silk-bg-veil',
  '--status-ok-bg',
  '--status-ok-text',
  '--status-warning-bg',
  '--status-warning-text',
  '--status-danger-bg',
  '--status-danger-text',
  '--status-info-bg',
  '--status-info-text',
  '--glass-panel',
  '--glass-sidebar',
  '--glass-topbar',
  '--glass-dialog',
  '--glass-border',
  '--glass-fallback',
  '--control-bg',
  '--control-text',
  '--control-disabled-text',
  '--table-header',
  '--media-stage',
  '--sidebar-bg',
  '--sidebar-ink',
  '--sidebar-accent',
];

describe('six-theme Guofeng CSS contract', () => {
  it('defines every required semantic token for all six Guofeng themes', () => {
    for (const id of THEME_IDS) {
      const values = declarations(blockFor(id));
      expect(values.size, `${id} block is empty`).toBeGreaterThan(30);
      for (const token of REQUIRED_TOKENS) {
        expect(values.has(token), `${id} missing ${token}`).toBe(true);
      }
    }
  });

  it('keeps registry preview colours in sync with CSS base tokens', () => {
    for (const theme of THEMES) {
      const values = declarations(blockFor(theme.id));
      expect(values.get('--ui-bg')?.toLowerCase()).toBe(theme.preview.background);
      expect(values.get('--ui-bg-elevated')?.toLowerCase()).toBe(theme.preview.surface);
      expect(values.get('--ui-accent')?.toLowerCase()).toBe(theme.preview.accent);
      expect(values.get('--ui-text')?.toLowerCase()).toBe(theme.preview.text);
      expect(values.get('--ui-on-accent')?.toLowerCase()).toBe(theme.preview.onAccent);
    }
  });

  it('passes WCAG AA >= 4.5:1 contrast across all six themes for text, buttons and states', () => {
    for (const theme of THEMES) {
      const v = declarations(blockFor(theme.id));
      const pairs: Array<[string, string, string]> = [
        ['text/bg', v.get('--ui-text')!, v.get('--ui-bg')!],
        ['text/surface', v.get('--ui-text')!, v.get('--ui-bg-elevated')!],
        ['text/field', v.get('--ui-text')!, v.get('--ui-field')!],
        ['secondary/surface', v.get('--ui-text-secondary')!, v.get('--ui-bg-elevated')!],
        ['muted/surface', v.get('--ui-text-muted')!, v.get('--ui-bg-elevated')!],
        ['onAccent/accent', v.get('--ui-on-accent')!, v.get('--ui-accent')!],
        ['accentStrong/surface', v.get('--ui-accent-strong')!, v.get('--ui-bg-elevated')!],
        ['status-ok', v.get('--status-ok-text')!, v.get('--status-ok-bg')!],
        ['status-warning', v.get('--status-warning-text')!, v.get('--status-warning-bg')!],
        ['status-danger', v.get('--status-danger-text')!, v.get('--status-danger-bg')!],
        ['status-info', v.get('--status-info-text')!, v.get('--status-info-bg')!],
      ];
      for (const [label, fg, bg] of pairs) {
        const ratio = contrastRatio(fg, bg);
        expect(ratio, `${theme.id} ${label} (${fg} on ${bg}) = ${ratio.toFixed(2)}`).toBeGreaterThanOrEqual(4.5);
      }
    }
  });

  it('does not rely on !important overrides and keeps V2 silk background clearly visible', () => {
    expect(themesCss).not.toContain('!important');
    expect(guofengCss).not.toContain('!important');
    const rootTokens = declarations(themesCss.slice(0, themesCss.indexOf("html[data-theme='qingdai']")));
    const canvasOpacity = Number(rootTokens.get('--ornament-opacity-canvas'));
    expect(canvasOpacity).toBeGreaterThanOrEqual(0.5);
    expect(canvasOpacity).toBeLessThanOrEqual(1);
    const cornerOpacity = Number(rootTokens.get('--ornament-opacity-corner'));
    expect(cornerOpacity).toBeGreaterThanOrEqual(0.75);
  });

  it('ships all 5 real visual asset files in public/themes/<id>/ for every Guofeng theme', () => {
    for (const theme of THEMES) {
      for (const file of THEME_ASSET_FILES) {
        expect(readCss(`../../public/themes/${theme.id}/${file}`).length, `missing public/themes/${theme.id}/${file}`).toBeGreaterThan(1024);
      }
      const values = declarations(blockFor(theme.id));
      expect(values.get('--asset-bg-silk')).toContain(`/themes/${theme.id}/bg-silk.webp`);
      expect(values.get('--asset-brocade')).toContain(`/themes/${theme.id}/brocade-tile.webp`);
      expect(values.get('--asset-corner-floral')).toContain(`/themes/${theme.id}/corner-floral.png`);
      expect(values.get('--asset-cloud-ornament')).toContain(`/themes/${theme.id}/cloud-ornament.png`);
      expect(values.get('--asset-plaque-frame')).toContain(`/themes/${theme.id}/plaque-frame.png`);
    }
  });

  it('resolves every CSS variable used across all workbench stylesheets', () => {
    const all = stylesCss + themesCss + guofengCss + assetsCss + manual4Css;
    const defined = new Set<string>();
    for (const match of all.matchAll(/(--[a-z0-9-]+)\s*:/gi)) defined.add(match[1]);
    const missing: string[] = [];
    for (const match of all.matchAll(/var\((--[a-z0-9-]+)\s*(,)?/gi)) {
      if (!defined.has(match[1]) && !match[2]) missing.push(match[1]);
    }
    expect([...new Set(missing)]).toEqual([]);
  });

  it('ships reduced-motion, reduced-transparency, no-blur fallbacks and L3 media colour purity', () => {
    expect(guofengCss).toContain('prefers-reduced-motion');
    expect(guofengCss).toContain('prefers-reduced-transparency');
    expect(guofengCss).toContain('@supports not');
    expect(guofengCss).toContain('-webkit-backdrop-filter');
    expect(guofengCss).toContain('.theme-card');
    expect(guofengCss).toContain('.gf-arch-card');
    expect(guofengCss).toContain('filter: none');
    expect(guofengCss).toContain('mix-blend-mode: normal');
    expect(guofengCss).toContain('background-image: none');
    expect(themesCss).toContain('--font-serif');
    expect(themesCss).toContain('--font-sans');
    expect(themesCss).toContain('--font-mono');
  });

  it('keeps the first-paint bootstrap in sync with the Guofeng registry', () => {
    for (const id of THEME_IDS) expect(indexHtml).toContain(`'${id}'`);
    expect(indexHtml).toContain(`var id = '${DEFAULT_THEME_ID}'`);
    expect(indexHtml).toContain("localStorage.getItem('shine-theme')");
    expect(indexHtml).toContain('dataset.theme');
  });
});
