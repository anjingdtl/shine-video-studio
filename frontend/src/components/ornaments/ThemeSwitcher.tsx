import { useEffect, useRef, useState } from 'react';
import { Check, ChevronDown, Palette, X } from 'lucide-react';
import { useThemeContext } from '../../theme/ThemeProvider';
import { PlaqueHeader, ThemePatternSvg } from './GuofengOrnaments';

/**
 * 六套圆拱色卡选择器（单一实现）：
 * 顶栏主题切换器弹窗与「高级设置 → 显示与偏好」面板共同复用此组件。
 */
export function ThemeArchGrid({
  compact = false,
  onSelect,
}: {
  compact?: boolean;
  onSelect?: () => void;
}) {
  const { theme, themes, setTheme } = useThemeContext();

  return (
    <div className={`theme-grid ${compact ? 'is-popover' : ''}`.trim()} role="group" aria-label="界面主题">
      {themes.map((item) => {
        const active = theme === item.id;
        return (
          <button
            key={item.id}
            type="button"
            className={`theme-card gf-arch-card ${active ? 'active' : ''}`}
            aria-pressed={active}
            aria-label={`${item.name}主题：${item.description}`}
            onClick={() => {
              setTheme(item.id);
              onSelect?.();
            }}
          >
            <span
              className="gf-arch-window"
              style={{
                background: `linear-gradient(180deg, ${item.preview.background} 0%, ${item.preview.surface} 100%)`,
                borderColor: item.ornament.gold,
              }}
              aria-hidden="true"
            >
              <span className="gf-arch-pattern" style={{ color: item.ornament.tint }}>
                <ThemePatternSvg patternId={item.ornament.patternId} />
              </span>
              <span className="gf-arch-swatches">
                {item.swatches.map((swatch) => (
                  <span
                    key={swatch.name}
                    className="gf-arch-swatch"
                    title={`${swatch.name} ${swatch.hex}`}
                    style={{ background: swatch.hex }}
                  />
                ))}
              </span>
            </span>

            <span className="gf-arch-body">
              <span className="theme-card-title gf-arch-title">
                <span className="gf-arch-name">{item.name}</span>
                {active && (
                  <span className="theme-card-current">
                    <Check size={10} aria-hidden="true" />
                    当前
                  </span>
                )}
              </span>
              <span className="gf-arch-motif">{item.ornament.motifLabel}</span>
            </span>

            {!compact && <span className="theme-card-desc">{item.description}</span>}
          </button>
        );
      })}
    </div>
  );
}

/** 顶栏圆拱色卡国风主题切换器（挂载于导演工作台顶栏与素材中心顶栏）。 */
export function ThemeSwitcher() {
  const { definition } = useThemeContext();
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setOpen(false);
        triggerRef.current?.focus();
      }
    };
    document.addEventListener('mousedown', onPointerDown);
    window.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onPointerDown);
      window.removeEventListener('keydown', onKeyDown);
    };
  }, [open]);

  return (
    <div className="gf-switcher" ref={rootRef}>
      <button
        ref={triggerRef}
        type="button"
        className="gf-switcher-trigger"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label={`切换国风主题，当前为${definition.name}`}
        title={`当前国风主题：${definition.name}（点击切换）`}
        onClick={() => setOpen((prev) => !prev)}
      >
        <Palette size={13} aria-hidden="true" />
        <span className="gf-switcher-dots" aria-hidden="true">
          {definition.swatches.slice(0, 3).map((swatch) => (
            <span key={swatch.name} className="gf-switcher-dot" style={{ background: swatch.hex }} />
          ))}
        </span>
        <span className="gf-switcher-name">{definition.name}</span>
        <ChevronDown size={12} aria-hidden="true" />
      </button>

      {open && (
        <div className="gf-switcher-popover" role="dialog" aria-label="切换国风主题">
          <div className="gf-switcher-pop-head">
            <PlaqueHeader compact as="span" title="国风雅韵 · 六色主题" />
            <button
              type="button"
              className="modal-close"
              aria-label="关闭主题切换器"
              onClick={() => {
                setOpen(false);
                triggerRef.current?.focus();
              }}
            >
              <X size={14} />
            </button>
          </div>
          <p className="gf-switcher-pop-hint">
            温润浅绢六套配色，点击即刻切换；预览画布与成片校色始终保持纯净。
          </p>
          <div style={{ marginTop: 10 }}>
            <ThemeArchGrid compact onSelect={() => setOpen(false)} />
          </div>
        </div>
      )}
    </div>
  );
}
