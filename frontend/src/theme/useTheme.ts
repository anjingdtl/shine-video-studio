import { useThemeContext } from './ThemeProvider';
import type { ThemeId } from './themes';

/** Subscribe any component to the single Guofeng theme source. */
export function useTheme(): ThemeId {
  return useThemeContext().theme;
}

export { useThemeContext };
