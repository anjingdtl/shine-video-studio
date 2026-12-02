/**
 * Shine Video Studio — 国风六色主题唯一事实源（V2 华彩织锦满饰版 · Single Source of Truth）.
 *
 * 统一收口 6 套国风主题的色板、鎏金渐变、专属纹样元数据与 5 类真实高清视觉资产路径：
 *   - bg-silk.webp       流金薄纱织锦大背景
 *   - brocade-tile.webp  无缝平铺工笔描金织锦纹
 *   - corner-floral.png  透明底主题专属工笔角花
 *   - cloud-ornament.png 立体发光鎏金祥云饰件
 *   - plaque-frame.png   九宫格双线鎏金花角匾额框
 *
 * 界面主题仅调整工作台视觉层，绝不触及导演风格引擎、作品数据、提示词编译器或渲染参数。
 */

export type ThemeId = 'qingdai' | 'danxia' | 'cuiyu' | 'ziyuan' | 'hupo' | 'baoxiang';

export type ThemeAppearance = 'light';

export type ThemePatternId =
  | 'cloud_moon'
  | 'peony_vine'
  | 'peacock_feather'
  | 'mist_mountain'
  | 'ice_crackle'
  | 'baoxiang_lotus';

export type ThemeSwatch = {
  name: string;
  hex: string;
};

export type ThemePreview = {
  background: string;
  surface: string;
  accent: string;
  gold: string;
  text: string;
  onAccent: string;
};

export type ThemeOrnamentMeta = {
  patternId: ThemePatternId;
  motifLabel: string;
  tint: string;
  gold: string;
};

export type ThemeAssetSet = {
  bgSilk: string;
  brocadeTile: string;
  cornerFloral: string;
  cloudOrnament: string;
  plaqueFrame: string;
};

export type ThemeGilding = {
  titleGradient: string;
  borderGradient: string;
  silkVeil: string;
};

export type ThemeDefinition = {
  id: ThemeId;
  name: string;
  subtitle: string;
  description: string;
  appearance: ThemeAppearance;
  swatches: readonly [ThemeSwatch, ThemeSwatch, ThemeSwatch, ThemeSwatch];
  preview: ThemePreview;
  ornament: ThemeOrnamentMeta;
  assets: ThemeAssetSet;
  gilding: ThemeGilding;
};

export const THEME_ASSET_FILES = [
  'bg-silk.webp',
  'brocade-tile.webp',
  'corner-floral.png',
  'cloud-ornament.png',
  'plaque-frame.png',
] as const;

export const DEFAULT_THEME_ID: ThemeId = 'qingdai';

function makeThemeAssets(id: ThemeId): ThemeAssetSet {
  const base = `/themes/${id}`;
  return {
    bgSilk: `${base}/bg-silk.webp`,
    brocadeTile: `${base}/brocade-tile.webp`,
    cornerFloral: `${base}/corner-floral.png`,
    cloudOrnament: `${base}/cloud-ornament.png`,
    plaqueFrame: `${base}/plaque-frame.png`,
  };
}

export const THEMES: readonly ThemeDefinition[] = [
  {
    id: 'qingdai',
    name: '青黛月华',
    subtitle: '青花白牡丹 · 祥云月影',
    description: '青花织锦青黛蓝底配金丝月白牡丹、雾金流纱与祥云皎月，清雅护眼适合长时审片。',
    appearance: 'light',
    swatches: [
      { name: '青黛蓝', hex: '#2C4F8E' },
      { name: '雾金', hex: '#D1A156' },
      { name: '月白', hex: '#F3F0E7' },
      { name: '云灰', hex: '#B5BBC8' },
    ],
    preview: {
      background: '#f3f0e7',
      surface: '#faf8f2',
      accent: '#2c4f8e',
      gold: '#d1a156',
      text: '#1e2c47',
      onAccent: '#f8f7f2',
    },
    ornament: {
      patternId: 'cloud_moon',
      motifLabel: '青花白牡丹 · 祥云月影',
      tint: '#2c4f8e',
      gold: '#d1a156',
    },
    assets: makeThemeAssets('qingdai'),
    gilding: {
      titleGradient: 'linear-gradient(180deg, #FFF7DC 0%, #E8C57B 54%, #C69342 100%)',
      borderGradient: 'linear-gradient(135deg, #E8C984 0%, #C69342 48%, #F4DFAA 100%)',
      silkVeil: 'rgba(243, 240, 231, 0.36)',
    },
  },
  {
    id: 'danxia',
    name: '丹霞金缕',
    subtitle: '盛唐缠枝牡丹 · 流金纱带',
    description: '盛唐朱砂织锦配工笔描金重瓣红牡丹、流金赤纱飘带与乌檀鎏金祥云匾额。',
    appearance: 'light',
    swatches: [
      { name: '朱砂红', hex: '#B9412E' },
      { name: '金箔赭', hex: '#D59B44' },
      { name: '月绢白', hex: '#F4E7D2' },
      { name: '乌檀褐', hex: '#4A2D26' },
    ],
    preview: {
      background: '#f4e7d2',
      surface: '#fbf4e8',
      accent: '#b9412e',
      gold: '#d59b44',
      text: '#4a2d26',
      onAccent: '#fff8f0',
    },
    ornament: {
      patternId: 'peony_vine',
      motifLabel: '朱砂红牡丹 · 流金纱带',
      tint: '#b9412e',
      gold: '#d59b44',
    },
    assets: makeThemeAssets('danxia'),
    gilding: {
      titleGradient: 'linear-gradient(180deg, #FFF4C8 0%, #EBC06A 52%, #C9892E 100%)',
      borderGradient: 'linear-gradient(135deg, #F3D184 0%, #C98A32 48%, #FCE3A6 100%)',
      silkVeil: 'rgba(244, 231, 210, 0.34)',
    },
  },
  {
    id: 'cuiyu',
    name: '翠羽流光',
    subtitle: '孔雀翎羽扇面 · 如意云纹',
    description: '孔雀翠与豆青相映象牙白，孔雀翎羽金线与如意云纹流光交织，温润清透。',
    appearance: 'light',
    swatches: [
      { name: '孔雀翠', hex: '#1F7C6D' },
      { name: '豆青', hex: '#8FB7A0' },
      { name: '象牙白', hex: '#F1E7D6' },
      { name: '茶褐', hex: '#7A5A3B' },
    ],
    preview: {
      background: '#f1e7d6',
      surface: '#faf5eb',
      accent: '#1f7c6d',
      gold: '#c29b58',
      text: '#23332e',
      onAccent: '#f7f5ee',
    },
    ornament: {
      patternId: 'peacock_feather',
      motifLabel: '孔雀翎羽 · 如意云纹',
      tint: '#1f7c6d',
      gold: '#c29b58',
    },
    assets: makeThemeAssets('cuiyu'),
    gilding: {
      titleGradient: 'linear-gradient(180deg, #FFF6D4 0%, #DFBE74 54%, #B58B42 100%)',
      borderGradient: 'linear-gradient(135deg, #E5C882 0%, #B38A44 48%, #F2DFAC 100%)',
      silkVeil: 'rgba(241, 231, 214, 0.36)',
    },
  },
  {
    id: 'ziyuan',
    name: '紫苑烟岚',
    subtitle: '远山烟岚叠影 · 淡紫牡丹',
    description: '暮紫烟岚远山意象配洒金香槟轻纱、淡紫描金重瓣牡丹与紫金祥云框。',
    appearance: 'light',
    swatches: [
      { name: '紫檀紫', hex: '#6C4A79' },
      { name: '香槟金', hex: '#D7BF8A' },
      { name: '乳玉白', hex: '#EFE8E0' },
      { name: '雾粉灰', hex: '#C9B7BC' },
    ],
    preview: {
      background: '#efe8e0',
      surface: '#f9f5f0',
      accent: '#6c4a79',
      gold: '#d7bf8a',
      text: '#35243d',
      onAccent: '#faf7f4',
    },
    ornament: {
      patternId: 'mist_mountain',
      motifLabel: '烟岚远山 · 淡紫牡丹',
      tint: '#6c4a79',
      gold: '#c5a569',
    },
    assets: makeThemeAssets('ziyuan'),
    gilding: {
      titleGradient: 'linear-gradient(180deg, #FFF8E2 0%, #E7D09D 54%, #BE9B5B 100%)',
      borderGradient: 'linear-gradient(135deg, #ECD8A8 0%, #BC9B5E 48%, #F7E8C4 100%)',
      silkVeil: 'rgba(239, 232, 224, 0.36)',
    },
  },
  {
    id: 'hupo',
    name: '琥珀沉香',
    subtitle: '瓷器冰裂开片 · 缠枝金花',
    description: '宋瓷冰裂开片釉面与琥珀金、墨青灰织锦撞色，工笔金线牡丹配云纹金边。',
    appearance: 'light',
    swatches: [
      { name: '琥珀黄', hex: '#C98A2E' },
      { name: '秋赭', hex: '#A85D2A' },
      { name: '麦绢白', hex: '#F3DEC0' },
      { name: '墨青灰', hex: '#4F5E67' },
    ],
    preview: {
      background: '#f3dec0',
      surface: '#fbf2e3',
      accent: '#a85d2a',
      gold: '#c98a2e',
      text: '#33251b',
      onAccent: '#fff9f0',
    },
    ornament: {
      patternId: 'ice_crackle',
      motifLabel: '瓷釉冰裂 · 琥珀金花',
      tint: '#a85d2a',
      gold: '#c98a2e',
    },
    assets: makeThemeAssets('hupo'),
    gilding: {
      titleGradient: 'linear-gradient(180deg, #FFF4C6 0%, #E9BA5C 52%, #BD7E22 100%)',
      borderGradient: 'linear-gradient(135deg, #F2CB78 0%, #BE8024 48%, #FBE09F 100%)',
      silkVeil: 'rgba(243, 222, 192, 0.35)',
    },
  },
  {
    id: 'baoxiang',
    name: '宝相华彩',
    subtitle: '敦煌对称宝相花 · 织锦飘带',
    description: '敦煌重瓣对称宝相花与青红蓝织锦飘带交映鎏金米宣纸底，金丝缠枝华贵庄重。',
    appearance: 'light',
    swatches: [
      { name: '宝相青', hex: '#278C97' },
      { name: '珊瑚赭', hex: '#C96B4D' },
      { name: '鎏金米', hex: '#E7D7B3' },
      { name: '玄灰蓝', hex: '#526174' },
    ],
    preview: {
      background: '#e7d7b3',
      surface: '#f6eee0',
      accent: '#1b6d76',
      gold: '#c96b4d',
      text: '#25323d',
      onAccent: '#fbf8f0',
    },
    ornament: {
      patternId: 'baoxiang_lotus',
      motifLabel: '敦煌宝相花 · 华彩织锦',
      tint: '#278c97',
      gold: '#c7954a',
    },
    assets: makeThemeAssets('baoxiang'),
    gilding: {
      titleGradient: 'linear-gradient(180deg, #FFF5CC 0%, #E7BE6A 54%, #BF8336 100%)',
      borderGradient: 'linear-gradient(135deg, #EECC82 0%, #C2883A 48%, #F7DF9E 100%)',
      silkVeil: 'rgba(231, 215, 179, 0.36)',
    },
  },
];

export const THEME_IDS: readonly ThemeId[] = THEMES.map((theme) => theme.id);

/** 单一主题注册表（按 ID 索引与有序列表同源）。 */
export const ThemeRegistry: Readonly<Record<ThemeId, ThemeDefinition>> = Object.freeze(
  Object.fromEntries(THEMES.map((theme) => [theme.id, theme])) as Record<ThemeId, ThemeDefinition>,
);

/** 未知、空值或历史废弃主题 ID 一律安全回退至默认青黛月华。 */
export function parseThemeId(value: unknown): ThemeId {
  return typeof value === 'string' && (THEME_IDS as readonly string[]).includes(value)
    ? (value as ThemeId)
    : DEFAULT_THEME_ID;
}

export function getThemeDefinition(id: ThemeId): ThemeDefinition {
  return ThemeRegistry[id] ?? ThemeRegistry[DEFAULT_THEME_ID];
}

export function resolveActiveTheme(value: unknown): ThemeDefinition {
  return getThemeDefinition(parseThemeId(value));
}

/** 从单一事实源生成对应主题的美术资产与鎏金 CSS 变量映射。 */
export function getThemeAssetCssVars(id: ThemeId): Record<string, string> {
  const def = getThemeDefinition(id);
  return {
    '--asset-bg-silk': `url("${def.assets.bgSilk}")`,
    '--asset-brocade': `url("${def.assets.brocadeTile}")`,
    '--asset-corner-floral': `url("${def.assets.cornerFloral}")`,
    '--asset-cloud-ornament': `url("${def.assets.cloudOrnament}")`,
    '--asset-plaque-frame': `url("${def.assets.plaqueFrame}")`,
    '--gild-title-gradient': def.gilding.titleGradient,
    '--gild-border-gradient': def.gilding.borderGradient,
    '--silk-bg-veil': def.gilding.silkVeil,
  };
}

/** 统一向文档根节点下发主题视觉资产 CSS 变量。 */
export function applyThemeAssetsToRoot(root: HTMLElement, id: ThemeId): void {
  const vars = getThemeAssetCssVars(id);
  for (const [key, value] of Object.entries(vars)) {
    root.style.setProperty(key, value);
  }
}
