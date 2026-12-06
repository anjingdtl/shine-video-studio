import type { SecondPassConfig, SecondPassOptions } from '../api';

const STANDARD = 'h3-tail-refine-v1';
const LMS = 'h3-lms-sharpness-v1';

export type SecondPassMode = 'off' | typeof STANDARD | typeof LMS;

/** Only for the moment before the server's option matrix arrives, or a frozen config that
 *  predates the field.  The default itself is the server's fact; a backend test pins this
 *  fallback to the contract's default so the two cannot drift apart. */
export const LMS_FALLBACK_STRENGTH = 0.8;

/** The default strength is read from the server's option matrix, never re-declared here. */
export function lmsDefaultStrength(options?: SecondPassOptions | null): number {
  return options?.recipe_options?.[LMS]?.lms_strength?.default ?? LMS_FALLBACK_STRENGTH;
}

export function readSecondPassMode(mode: unknown, enabled?: boolean): SecondPassMode {
  if (mode === 'off' || mode === STANDARD || mode === LMS) return mode;
  return enabled ? STANDARD : 'off';
}

export function buildSecondPass(mode: SecondPassMode, strength: number, standardScale = 1): SecondPassConfig {
  if (mode === 'off') return { enabled: false };
  if (mode === LMS) return { enabled: true, recipe_id: LMS, lms_strength: strength, latent_scale: 1 };
  return { enabled: true, recipe_id: STANDARD, denoise: 0.25, latent_scale: standardScale };
}

export function secondPassLabel(config?: SecondPassConfig | null): string {
  if (!config?.enabled) return '';
  return config.recipe_id === LMS ? `LMS 细节精修（${config.lms_strength ?? LMS_FALLBACK_STRENGTH}）` : '标准二采';
}

export function SecondPassSelector({ mode, strength, standardScale = 1, variantId, options, disabled, onMode,
  onStrength, onGoSetup }: {
  mode: SecondPassMode;
  strength: number;
  standardScale?: number;
  variantId: string;
  options?: SecondPassOptions;
  disabled?: boolean;
  onMode: (mode: SecondPassMode) => void;
  onStrength: (strength: number) => void;
  onGoSetup?: () => void;
}) {
  const recipe = options?.recipe_options?.[mode];
  const incompatible = recipe && !recipe.variant_ids.includes(variantId);
  const blocker = recipe?.blockers?.[0] ?? (mode === STANDARD ? options?.blockers?.[0] : undefined);
  const needsSetup = mode !== 'off' && !incompatible && options
    && (recipe ? !recipe.supported : mode === STANDARD && !options.supported);
  const strengthRange = options?.recipe_options?.[LMS]?.lms_strength;
  return <div className="strategy-row">
    <label className="strategy-toggle">
      <span className="strategy-label">二次精修</span>
      <select value={mode} disabled={disabled} onChange={(event) => onMode(readSecondPassMode(event.target.value))}>
        <option value="off">关闭</option>
        <option value={STANDARD}>标准二采</option>
        <option value={LMS}>LMS 细节精修（实验性）</option>
      </select>
    </label>
    {mode === LMS && <>
      <label className="strategy-toggle">
        LMS 强度 {strength.toFixed(2)}
        <input type="range" aria-label="LMS 强度" min={strengthRange?.min_exclusive ?? 0}
          max={strengthRange?.max ?? 1} step={0.05} value={strength} disabled={disabled}
          onChange={(event) => {
            const selected = Number(event.target.value);
            if (selected === 0) onMode('off');
            else onStrength(selected);
          }} />
      </label>
      <span className="run-hint">保持首采分辨率和音轨{standardScale !== 1 ? `，本次精修倍率为 1×` : ''}。</span>
    </>}
    {mode === STANDARD && standardScale !== 1 && <span className="run-hint">沿用精修倍率 {standardScale}×</span>}
    {incompatible && <span className="run-hint">所选模型变体不支持此精修配方。</span>}
    {needsSetup && <span className="run-hint">
      {blocker?.message || blocker?.detail || '本机还未准备此精修配方。'}
      {onGoSetup && <button type="button" className="btn-text" onClick={onGoSetup}>前往基础配置</button>}
    </span>}
  </div>;
}
