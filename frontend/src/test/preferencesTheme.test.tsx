import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import PreferencesPanel from '../components/PreferencesPanel';
import { ThemeSwitcher } from '../components/ornaments/ThemeSwitcher';
import { ThemeProvider } from '../theme/ThemeProvider';
import { __resetThemeStoreForTests, getTheme, setTheme } from '../theme/themeStore';

beforeEach(() => {
  window.localStorage.clear();
  __resetThemeStoreForTests();
  setTheme('qingdai');
  document.documentElement.style.zoom = '';
});

afterEach(() => {
  cleanup();
  document.documentElement.style.zoom = '';
});

describe('six-theme Guofeng preference picker & topbar switcher', () => {
  it('renders six arch-swatch theme cards in PreferencesPanel and switches on click', async () => {
    const user = userEvent.setup();
    render(
      <ThemeProvider>
        <PreferencesPanel />
      </ThemeProvider>,
    );
    const cards = document.querySelectorAll('.theme-card');
    expect(cards).toHaveLength(6);
    expect(screen.getByText('青黛月华')).toBeInTheDocument();
    expect(screen.getByText('丹霞金缕')).toBeInTheDocument();
    expect(screen.getByText('翠羽流光')).toBeInTheDocument();
    expect(screen.getByText('紫苑烟岚')).toBeInTheDocument();
    expect(screen.getByText('琥珀沉香')).toBeInTheDocument();
    expect(screen.getByText('宝相华彩')).toBeInTheDocument();

    const danxia = screen.getByRole('button', { name: /丹霞金缕主题/ });
    await user.click(danxia);
    expect(getTheme()).toBe('danxia');
    expect(document.documentElement.dataset.theme).toBe('danxia');
    expect(window.localStorage.getItem('shine-theme')).toBe('danxia');
    expect(danxia).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByText('当前')).toBeInTheDocument();

    const baoxiang = screen.getByRole('button', { name: /宝相华彩主题/ });
    await user.click(baoxiang);
    expect(getTheme()).toBe('baoxiang');
    expect(baoxiang).toHaveAttribute('aria-pressed', 'true');
    expect(danxia).toHaveAttribute('aria-pressed', 'false');
  });

  it('switches via topbar ThemeSwitcher arch popover and closes on selection or Escape', async () => {
    const user = userEvent.setup();
    render(
      <ThemeProvider>
        <ThemeSwitcher />
      </ThemeProvider>,
    );
    const trigger = screen.getByRole('button', { name: /切换国风主题，当前为青黛月华/ });
    await user.click(trigger);
    expect(screen.getByRole('dialog', { name: '切换国风主题' })).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /翠羽流光主题/ }));
    expect(getTheme()).toBe('cuiyu');
    expect(document.documentElement.dataset.theme).toBe('cuiyu');
    expect(screen.queryByRole('dialog', { name: '切换国风主题' })).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /切换国风主题，当前为翠羽流光/ }));
    expect(screen.getByRole('dialog', { name: '切换国风主题' })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog', { name: '切换国风主题' })).not.toBeInTheDocument();
  });

  it('switches with the keyboard and keeps a visible focus target', async () => {
    const user = userEvent.setup();
    render(
      <ThemeProvider>
        <PreferencesPanel />
      </ThemeProvider>,
    );
    const card = screen.getByRole('button', { name: /琥珀沉香主题/ });
    card.focus();
    expect(document.activeElement).toBe(card);
    await user.keyboard('{Enter}');
    expect(getTheme()).toBe('hupo');
    expect(document.documentElement.dataset.theme).toBe('hupo');
  });

  it('keeps the existing text-size preference and explains theme isolation', async () => {
    const user = userEvent.setup();
    render(
      <ThemeProvider>
        <PreferencesPanel />
      </ThemeProvider>,
    );
    await user.click(screen.getByRole('button', { name: '大' }));
    expect(document.documentElement.style.zoom).toBe('1.12');
    expect(window.localStorage.getItem('shine-font')).toBe('large');
    expect(window.localStorage.getItem('shine-font-zoom')).toBe('1.12');
    expect(screen.getByText(/界面主题仅调整工作台外观/)).toBeInTheDocument();
  });
});
