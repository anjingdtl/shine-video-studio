import type { HTMLAttributes, ReactNode } from 'react';
import { useThemeContext } from '../../theme/ThemeProvider';

/**
 * 真实高清视觉资产氛围层（V2 华彩织锦满饰版）：
 * - topbar：无缝工笔描金织锦暗纹 + 流金祥云顶饰
 * - sidebar：大幅透明底主题专属工笔花卉枝蔓（牡丹/孔雀羽/宝相花等）
 * - hero：流金薄纱织锦大背景 + 两侧工笔大花角饰
 */
export function ThemeWatermark({
  placement,
}: {
  placement: 'topbar' | 'sidebar' | 'hero';
}) {
  const { definition } = useThemeContext();

  if (placement === 'sidebar') {
    return (
      <span className="gf-watermark is-sidebar" aria-hidden="true">
        <img
          src={definition.assets.cornerFloral}
          alt=""
          className="gf-watermark-floral"
          loading="lazy"
          decoding="async"
        />
      </span>
    );
  }

  if (placement === 'hero') {
    return (
      <span className="gf-watermark is-hero" aria-hidden="true">
        <span className="gf-watermark-silk" />
        <img
          src={definition.assets.cornerFloral}
          alt=""
          className="gf-watermark-hero-floral is-right"
          loading="lazy"
          decoding="async"
        />
        <img
          src={definition.assets.cornerFloral}
          alt=""
          className="gf-watermark-hero-floral is-left"
          loading="lazy"
          decoding="async"
        />
      </span>
    );
  }

  return (
    <span className="gf-watermark is-topbar" aria-hidden="true">
      <span className="gf-watermark-brocade" />
      <img
        src={definition.assets.cloudOrnament}
        alt=""
        className="gf-watermark-topbar-cloud"
        loading="lazy"
        decoding="async"
      />
    </span>
  );
}

/**
 * 立体鎏金祥云匾额标题框（<PlaqueHeader />）：
 * 复刻参考图正中「深色半透明云底 + 九宫格双线鎏金花角框 + 上下发光鎏金祥云结 + 鎏金衬线题字」。
 */
export function PlaqueHeader({
  title,
  kicker,
  compact = false,
  as = 'h2',
  className = '',
  titleClassName = '',
}: {
  title: ReactNode;
  kicker?: string;
  compact?: boolean;
  as?: 'h1' | 'h2' | 'h3' | 'span';
  className?: string;
  titleClassName?: string;
}) {
  const { definition } = useThemeContext();
  const Heading = as;
  return (
    <div className={`gf-plaque ${compact ? 'is-compact' : ''} ${className}`.trim()}>
      <img
        src={definition.assets.cloudOrnament}
        alt=""
        aria-hidden="true"
        className="gf-plaque-crest-img"
      />
      {kicker && <span className="gf-plaque-kicker">{kicker}</span>}
      <Heading className={`gf-plaque-title ${titleClassName}`.trim()}>{title}</Heading>
      {!compact && (
        <img
          src={definition.assets.cloudOrnament}
          alt=""
          aria-hidden="true"
          className="gf-plaque-foot-img"
        />
      )}
    </div>
  );
}

/**
 * 立体祥云分割线（<CloudDivider />）：
 * 两侧渐隐鎏金细丝 + 居中立体发光鎏金祥云结（cloud-ornament.png）。
 */
export function CloudDivider({
  label,
  className = '',
}: {
  label?: string;
  className?: string;
}) {
  const { definition } = useThemeContext();
  return (
    <div className={`gf-cloud-divider ${className}`.trim()} role="separator" aria-label={label}>
      <span className="gf-cloud-divider-label">
        <img
          src={definition.assets.cloudOrnament}
          alt=""
          aria-hidden="true"
          className="gf-cloud-divider-img"
        />
        {label && <span>{label}</span>}
      </span>
    </div>
  );
}

/**
 * 满饰国风卡片容器（<OrnateCard />）：
 * 顶部织锦花冠带 + 流纱羽化过渡 + 磨砂浅绢正文区 + 鎏金双线框 + 主题专属工笔角花。
 */
export function OrnateCard({
  variant = 'standard',
  className = '',
  children,
  ...rest
}: HTMLAttributes<HTMLDivElement> & {
  variant?: 'subtle' | 'standard' | 'hero';
  children: ReactNode;
}) {
  const { definition } = useThemeContext();
  const showFlorals = variant === 'standard' || variant === 'hero';
  return (
    <div className={`gf-ornate-card is-${variant} ${className}`.trim()} {...rest}>
      <span className="gf-card-crown" aria-hidden="true" />
      {variant === 'hero' && <ThemeWatermark placement="hero" />}
      {showFlorals && (
        <>
          <img
            src={definition.assets.cornerFloral}
            alt=""
            aria-hidden="true"
            className="gf-card-floral is-tr"
          />
          <img
            src={definition.assets.cornerFloral}
            alt=""
            aria-hidden="true"
            className="gf-card-floral is-br"
          />
        </>
      )}
      <div className="gf-ornate-card-body">{children}</div>
    </div>
  );
}

/**
 * 国风工笔大花空状态（<GuofengEmptyState />）：
 * 居中展示主题专属工笔大花/宝相花徽章 + 祥云匾额文案 + 可选引导操作。
 */
export function GuofengEmptyState({
  title,
  description,
  action,
  className = '',
}: {
  title: ReactNode;
  description?: ReactNode;
  action?: ReactNode;
  className?: string;
}) {
  const { definition } = useThemeContext();
  return (
    <div className={`gf-empty-state ${className}`.trim()}>
      <div className="gf-empty-medallion" aria-hidden="true">
        <img src={definition.assets.cornerFloral} alt="" className="gf-empty-floral" />
      </div>
      <PlaqueHeader compact as="h3" title={title} />
      {description && <p className="gf-empty-desc">{description}</p>}
      {action && <div className="gf-empty-action">{action}</div>}
    </div>
  );
}
