import { useEffect, useRef, useState } from 'react';
import { Check, ChevronDown, Palette, X } from 'lucide-react';
import { useThemeContext } from '../../theme/ThemeProvider';
import { PlaqueHeader } from './GuofengOrnaments';

/**
 * 六套圆拱形织锦色卡选择器（单一实现）：
 * 复刻参考图底部圆拱色卡形态——上半截呈现真实工笔描金织锦花卉与角花，
 * 中段经流纱波浪渐变自然过渡至下半截温润浅绢底，展示主题名与 4 颗色点。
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
            style={{
              background: item.preview.surface,
              borderColor: active ? item.preview.accent : item.ornament.gold,
            }}
            onClick={() => {
              setTheme(item.id);
              onSelect?.();
            }}
          >
            <span
              className="gf-arch-window"
              style={{
                backgroundColor: item.preview.accent,
                backgroundImage: `url("${item.assets.brocadeTile}")`,
                borderColor: item.ornament.gold,
              }}
              aria-hidden="true"
            >
              <img
                src={item.assets.cornerFloral}
                alt=""
                className="gf-arch-floral"
                loading="lazy"
                decoding="async"
              />
              <span
                className="gf-arch-silk-wave"
                style={{
                  background: `linear-gradient(180deg, rgba(255, 250, 240, 0) 0%, rgba(255, 250, 240, 0.42) 48%, ${item.preview.surface} 100%)`,
                }}
              />
            </span>

            <span className="gf-arch-body">
              <span className="theme-card-title gf-arch-title" style={{ color: item.preview.text }}>
                <span className="gf-arch-name">{item.name}</span>
                {active && (
                  <span
                    className="theme-card-current"
                    style={{ background: item.preview.accent, color: item.preview.onAccent }}
                  >
                    <Check size={10} aria-hidden="true" />
                    当前
                  </span>
                )}
              </span>
              <span className="gf-arch-motif">{item.ornament.motifLabel}</span>
              <span className="gf-arch-swatches" aria-hidden="true">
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

            {!compact && <span className="theme-card-desc">{item.description}</span>}
          </button>
        );
      })}
    </div>
  );
}

/** 顶栏圆拱织锦色卡国风主题切换器（挂载于导演工作台顶栏与素材中心顶栏）。 */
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
        <span
          className="gf-switcher-swatch-chip"
          style={{ backgroundImage: `url("${definition.assets.brocadeTile}")` }}
          aria-hidden="true"
        />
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
            <PlaqueHeader compact as="span" title="国风华彩 · 六色织锦" />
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
            六套工笔描金织锦外观，切换同步更新底纹、花卉与鎏金匾额；预览画面与成片校色始终纯净。
          </p>
          <div style={{ marginTop: 12 }}>
            <ThemeArchGrid compact onSelect={() => setOpen(false)} />
          </div>
        </div>
      )}
    </div>
  );
}
