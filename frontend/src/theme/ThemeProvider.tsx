import { createContext, useContext, useEffect, useMemo, useSyncExternalStore, type ReactNode } from 'react';
import { bootstrapTheme, getTheme, setTheme, subscribeTheme } from './themeStore';
import { getThemeDefinition, THEMES, type ThemeDefinition, type ThemeId } from './guofengThemes';

export type ThemeContextValue = {
  theme: ThemeId;
  definition: ThemeDefinition;
  themes: readonly ThemeDefinition[];
  setTheme: (next: ThemeId) => void;
};

const ThemeContext = createContext<ThemeContextValue | null>(null);

/**
 * 单一 ThemeProvider（一个裁决 + 一个执行者）：
 * 挂载并订阅唯一的 themeStore，不另存平行 state，
 * 使 director7、manual4 与素材中心自动同步同一套 CSS Custom Properties。
 */
export function ThemeProvider({ children }: { children: ReactNode }) {
  const theme = useSyncExternalStore(subscribeTheme, getTheme, getTheme);

  useEffect(() => {
    bootstrapTheme();
  }, []);

  const value = useMemo<ThemeContextValue>(
    () => ({
      theme,
      definition: getThemeDefinition(theme),
      themes: THEMES,
      setTheme: (next: ThemeId) => setTheme(next),
    }),
    [theme],
  );

  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}

/** 读取完整主题上下文；即使在未包裹 Provider 的单测中也回退到同一 themeStore 事实。 */
export function useThemeContext(): ThemeContextValue {
  const ctx = useContext(ThemeContext);
  const storeTheme = useSyncExternalStore(subscribeTheme, getTheme, getTheme);
  if (ctx) return ctx;
  return {
    theme: storeTheme,
    definition: getThemeDefinition(storeTheme),
    themes: THEMES,
    setTheme: (next: ThemeId) => setTheme(next),
  };
}
