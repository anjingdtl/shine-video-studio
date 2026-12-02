/**
 * Shine Video Studio — 国风六色主题唯一注册表（ThemeRegistry · Single Source of Truth）.
 *
 * 界面主题仅调整工作台视觉层（色板、语义 Token、专属暗纹与花饰），
 * 绝不触及导演风格引擎、作品数据、提示词编译器或渲染参数。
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

export type ThemeDefinition = {
  id: ThemeId;
  name: string;
  subtitle: string;
  description: string;
  appearance: ThemeAppearance;
  swatches: readonly [ThemeSwatch, ThemeSwatch, ThemeSwatch, ThemeSwatch];
  preview: ThemePreview;
  ornament: ThemeOrnamentMeta;
};

export const DEFAULT_THEME_ID: ThemeId = 'qingdai';

export const THEMES: readonly ThemeDefinition[] = [
  {
    id: 'qingdai',
    name: '青黛月华',
    subtitle: '青花白牡丹 · 祥云月影',
    description: '青黛蓝与月白绢底，雾金勾线，清雅护眼适合长时间剪辑与审片。',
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
      motifLabel: '祥云月影',
      tint: '#2c4f8e',
      gold: '#d1a156',
    },
  },
  {
    id: 'danxia',
    name: '丹霞金缕',
    subtitle: '盛唐缠枝牡丹 · 流金纱带',
    description: '朱砂红与金箔赭点缀月绢白，乌檀褐为墨，华而不燥的盛唐气韵。',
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
      motifLabel: '缠枝牡丹',
      tint: '#b9412e',
      gold: '#d59b44',
    },
  },
  {
    id: 'cuiyu',
    name: '翠羽流光',
    subtitle: '孔雀翎羽扇面 · 如意云纹',
    description: '孔雀翠与豆青相映象牙白，茶褐收边，温润青绿缓解视疲劳。',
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
      motifLabel: '孔雀翎羽',
      tint: '#1f7c6d',
      gold: '#c29b58',
    },
  },
  {
    id: 'ziyuan',
    name: '紫苑烟岚',
    subtitle: '远山烟岚叠影 · 淡紫牡丹',
    description: '紫檀紫配香槟金与乳玉白，低饱和雾感层次，沉静雅逸。',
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
      motifLabel: '远山烟岚',
      tint: '#6c4a79',
      gold: '#c5a569',
    },
  },
  {
    id: 'hupo',
    name: '琥珀沉香',
    subtitle: '瓷器冰裂开片 · 缠枝金花',
    description: '琥珀黄与秋赭衬麦绢白，墨青灰压阵，温醇复古的宋瓷书房气质。',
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
      motifLabel: '冰裂开片',
      tint: '#a85d2a',
      gold: '#c98a2e',
    },
  },
  {
    id: 'baoxiang',
    name: '宝相华彩',
    subtitle: '敦煌对称宝相花 · 织锦飘带',
    description: '宝相青与珊瑚赭点染鎏金米，玄灰蓝定调，庄重典雅的敦煌色韵。',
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
      motifLabel: '对称宝相花',
      tint: '#278c97',
      gold: '#c7954a',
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
