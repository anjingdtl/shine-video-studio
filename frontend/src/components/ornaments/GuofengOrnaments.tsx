import { useId, type HTMLAttributes, type ReactNode } from 'react';
import { useThemeContext } from '../../theme/ThemeProvider';
import type { ThemePatternId } from '../../theme/themes';

/**
 * 6 套主题专属极简线条 SVG Pattern（通过 currentColor 随主题自动换色）。
 * 使用 useId() 避免同页多个实例的 <pattern id> 冲突。
 */
export function ThemePatternSvg({
  patternId,
  className,
}: {
  patternId: ThemePatternId;
  className?: string;
}) {
  const uid = useId().replace(/:/g, '');
  const pid = `gf-pat-${patternId}-${uid}`;

  return (
    <svg
      className={className}
      aria-hidden="true"
      focusable="false"
      preserveAspectRatio="xMidYMid slice"
    >
      <defs>
        {patternId === 'cloud_moon' && (
          <pattern id={pid} width="96" height="64" patternUnits="userSpaceOnUse">
            <circle cx="72" cy="20" r="11" fill="none" stroke="currentColor" strokeWidth="1" opacity="0.65" />
            <path
              d="M8 42c6-9 18-9 24-2 5-5 15-4 18 3 6-2 12 2 12 7H8c-4 0-5-5 0-8Z"
              fill="none"
              stroke="currentColor"
              strokeWidth="1"
            />
            <path
              d="M52 54c5-5 13-5 17 0 4-3 10-2 12 2"
              fill="none"
              stroke="currentColor"
              strokeWidth="0.85"
              opacity="0.7"
            />
          </pattern>
        )}

        {patternId === 'peony_vine' && (
          <pattern id={pid} width="84" height="84" patternUnits="userSpaceOnUse">
            <path
              d="M0 42C16 20 34 20 42 42S68 64 84 42"
              fill="none"
              stroke="currentColor"
              strokeWidth="0.95"
            />
            <circle cx="42" cy="42" r="5" fill="none" stroke="currentColor" strokeWidth="1" />
            <path
              d="M42 27c5 3 7 9 0 15-7-6-5-12 0-15Zm0 30c-5-3-7-9 0-15 7 6 5 12 0 15Zm-15-15c3-5 9-7 15 0-6 7-12 5-15 0Zm30 0c-3 5-9 7-15 0 6-7 12-5 15 0Z"
              fill="none"
              stroke="currentColor"
              strokeWidth="0.85"
              opacity="0.8"
            />
          </pattern>
        )}

        {patternId === 'peacock_feather' && (
          <pattern id={pid} width="72" height="80" patternUnits="userSpaceOnUse">
            <path
              d="M36 76V18M36 20c-14 4-20 18-16 32M36 20c14 4 20 18 16 32M36 30c-10 4-14 14-12 24M36 30c10 4 14 14 12 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="0.9"
            />
            <ellipse cx="36" cy="22" rx="8" ry="11" fill="none" stroke="currentColor" strokeWidth="1" />
            <circle cx="36" cy="21" r="3.5" fill="none" stroke="currentColor" strokeWidth="0.9" />
          </pattern>
        )}

        {patternId === 'mist_mountain' && (
          <pattern id={pid} width="120" height="64" patternUnits="userSpaceOnUse">
            <path
              d="M0 46Q24 22 48 38T96 34T120 44"
              fill="none"
              stroke="currentColor"
              strokeWidth="1"
            />
            <path
              d="M0 56Q30 36 62 50T120 48"
              fill="none"
              stroke="currentColor"
              strokeWidth="0.85"
              opacity="0.65"
            />
            <circle cx="94" cy="18" r="8" fill="none" stroke="currentColor" strokeWidth="0.85" opacity="0.55" />
          </pattern>
        )}

        {patternId === 'ice_crackle' && (
          <pattern id={pid} width="76" height="76" patternUnits="userSpaceOnUse">
            <path
              d="M0 18L26 24L44 0M26 24L38 48L14 66L0 58M38 48L64 40L76 58M64 40L58 14L76 18M58 14L44 0M38 48L46 76M14 66L20 76"
              fill="none"
              stroke="currentColor"
              strokeWidth="0.9"
            />
          </pattern>
        )}

        {patternId === 'baoxiang_lotus' && (
          <pattern id={pid} width="84" height="84" patternUnits="userSpaceOnUse">
            <g transform="translate(42 42)" fill="none" stroke="currentColor" strokeWidth="0.9">
              <circle r="6" />
              <circle r="18" strokeDasharray="3 3" opacity="0.65" />
              <path d="M0-28L5-12L0-6L-5-12Z" />
              <path d="M0 28L5 12L0 6L-5 12Z" />
              <path d="M-28 0L-12-5L-6 0L-12 5Z" />
              <path d="M28 0L12-5L6 0L12 5Z" />
              <path d="M-19-19L-6-11L-11-6Z" opacity="0.8" />
              <path d="M19-19L6-11L11-6Z" opacity="0.8" />
              <path d="M-19 19L-6 11L-11 6Z" opacity="0.8" />
              <path d="M19 19L6 11L11 6Z" opacity="0.8" />
            </g>
          </pattern>
        )}
      </defs>
      <rect width="100%" height="100%" fill={`url(#${pid})`} />
    </svg>
  );
}

/** 主题专属低饱和暗纹水印（仅用于 L1 顶栏右侧、侧边栏底部、欢迎/空状态区）。 */
export function ThemeWatermark({
  placement,
}: {
  placement: 'topbar' | 'sidebar' | 'hero';
}) {
  const { definition } = useThemeContext();
  return (
    <span className={`gf-watermark is-${placement}`} aria-hidden="true">
      <ThemePatternSvg patternId={definition.ornament.patternId} />
    </span>
  );
}

/** L1 祥云匾额标题框：复刻参考卡顶部双金线与对称祥云结。 */
export function PlaqueHeader({
  title,
  kicker,
  compact = false,
  as = 'h2',
  className = '',
}: {
  title: ReactNode;
  kicker?: string;
  compact?: boolean;
  as?: 'h1' | 'h2' | 'h3' | 'span';
  className?: string;
}) {
  const Heading = as;
  return (
    <div className={`gf-plaque ${compact ? 'is-compact' : ''} ${className}`.trim()}>
      <span className="gf-plaque-crest" aria-hidden="true">
        <svg width="42" height="12" viewBox="0 0 42 12" fill="none">
          <path
            d="M3 10C8 10 11 5 16 5C18.5 5 19.8 2 21 2C22.2 2 23.5 5 26 5C31 5 34 10 39 10"
            stroke="currentColor"
            strokeWidth="1.2"
            strokeLinecap="round"
          />
          <circle cx="21" cy="6.5" r="1.6" fill="currentColor" />
        </svg>
      </span>
      {kicker && <span className="gf-plaque-kicker">{kicker}</span>}
      <Heading className="gf-plaque-title">{title}</Heading>
      {!compact && (
        <span className="gf-plaque-foot" aria-hidden="true">
          <svg width="30" height="8" viewBox="0 0 30 8" fill="none">
            <path d="M2 2C7 2 10 6 15 6C20 6 23 2 28 2" stroke="currentColor" strokeWidth="1" strokeLinecap="round" />
          </svg>
        </span>
      )}
    </div>
  );
}

/** L2 极简祥云分割线：两侧渐隐细金线 + 居中祥云结。 */
export function CloudDivider({
  label,
  className = '',
}: {
  label?: string;
  className?: string;
}) {
  return (
    <div className={`gf-cloud-divider ${className}`.trim()} role="separator" aria-label={label}>
      <span className="gf-cloud-divider-label">
        <svg width="24" height="10" viewBox="0 0 24 10" fill="none" aria-hidden="true">
          <path
            d="M1 5C4 5 5.5 2 8.5 2C10.5 2 11.2 4 12 4C12.8 4 13.5 2 15.5 2C18.5 2 20 5 23 5C20 5 18.5 8 15.5 8C13.5 8 12.8 6 12 6C11.2 6 10.5 8 8.5 8C5.5 8 4 5 1 5Z"
            stroke="currentColor"
            strokeWidth="1"
          />
        </svg>
        {label && <span>{label}</span>}
      </span>
    </div>
  );
}

function CornerGlyph({ position }: { position: 'tl' | 'tr' | 'bl' | 'br' }) {
  return (
    <svg className={`gf-corner ${position}`} viewBox="0 0 18 18" fill="none" aria-hidden="true">
      <path d="M1 12V3.5C1 2.1 2.1 1 3.5 1H12" stroke="currentColor" strokeWidth="1.2" />
      <path d="M4.5 9.5V5.5C4.5 4.9 4.9 4.5 5.5 4.5H9.5" stroke="currentColor" strokeWidth="0.9" />
    </svg>
  );
}

/** L1/L2 统一花饰容器：subtle 仅双线描边；standard 带极淡四角回纹；hero 含氛围暗纹。 */
export function OrnateCard({
  variant = 'subtle',
  className = '',
  children,
  ...rest
}: HTMLAttributes<HTMLDivElement> & {
  variant?: 'subtle' | 'standard' | 'hero';
  children: ReactNode;
}) {
  const showCorners = variant === 'standard' || variant === 'hero';
  return (
    <div className={`gf-ornate-card is-${variant} ${className}`.trim()} {...rest}>
      {variant === 'hero' && <ThemeWatermark placement="hero" />}
      {showCorners && (
        <>
          <CornerGlyph position="tl" />
          <CornerGlyph position="tr" />
          <CornerGlyph position="bl" />
          <CornerGlyph position="br" />
        </>
      )}
      {children}
    </div>
  );
}
