import { useEffect, useState } from 'react';
import { Sparkles } from 'lucide-react';
import { getCapabilities, type CapabilityReport, type ImageEngine, type MossEngineParams } from '../asset-center/api';

export type { ImageEngine, MossEngineParams };

export const DEFAULT_MOSS_ENGINE_PARAMS: MossEngineParams = {
  refiner_denoise: 0.35,
  moss_variant: 'sft',
  use_moss_fast_lora: false,
};

export function normalizeClientMossParams(raw?: Partial<MossEngineParams> | null): MossEngineParams {
  const variant = raw?.moss_variant === 'base' ? 'base' : 'sft';
  const denoiseRaw = typeof raw?.refiner_denoise === 'number' ? raw.refiner_denoise : DEFAULT_MOSS_ENGINE_PARAMS.refiner_denoise;
  const denoise = Math.min(0.6, Math.max(0.15, Math.round(denoiseRaw * 100) / 100));
  return {
    refiner_denoise: denoise,
    moss_variant: variant,
    use_moss_fast_lora: variant === 'sft' && Boolean(raw?.use_moss_fast_lora),
  };
}

const BLOCKER_TEXT: Record<string, string> = {
  IMAGE_MODEL_FILE_MISSING: '模型权重文件在本机缺失',
  IMAGE_MODEL_BYTES_NOT_VERIFIED: '权重字节校验未通过',
  IMAGE_GRAPH_NOT_VERIFIED: '原生节点合同尚未在本机核对',
  IMAGE_RUNTIME_NOT_BOUND: '尚未绑定本机 ComfyUI 出图运行时',
  IMAGE_RENDERER_RECIPE_MISSING: '受管渲染器运行配置缺失',
};

type Props = {
  engine: ImageEngine;
  onEngineChange: (next: ImageEngine) => void;
  params: MossEngineParams;
  onParamsChange: (next: MossEngineParams) => void;
  disabled?: boolean;
  onGoSetup?: () => void;
};

/**
 * 四阶与七阶素材生产共用的生图工作流选择器（Qwen-Image 2.1 vs MOSS + Krea 2）。
 *
 * 三原则：
 * - 一套事实：只读服务端 `/api/v1/asset-center/capabilities` 的权威能力投影，
 *   不在前端另算第二套权重或验证就绪状态。
 * - 统一入口：未整备时直接给出「前往 设置 → 制作环境」一键整备入口。
 */
export function ImageEngineSelector({
  engine,
  onEngineChange,
  params,
  onParamsChange,
  disabled = false,
  onGoSetup,
}: Props) {
  const [report, setReport] = useState<CapabilityReport | null>(null);
  const [loaded, setLoaded] = useState(false);

  const isMoss = engine === 'moss_krea2';
  const variant = params.moss_variant;
  const fast = params.use_moss_fast_lora;

  useEffect(() => {
    let alive = true;
    const req = isMoss
      ? getCapabilities({ moss_variant: variant, use_moss_fast_lora: fast })
      : getCapabilities();
    req
      .then((res) => { if (alive) setReport(res); })
      .catch(() => { if (alive) setReport(null); })
      .finally(() => { if (alive) setLoaded(true); });
    return () => { alive = false; };
  }, [isMoss, variant, fast]);

  const qwenReady = Boolean(report?.image_capabilities?.QWEN_IMAGE_T2I?.can_generate);
  const mossCap = report?.image_capabilities?.MOSS_KREA2_T2I;
  const mossReady = Boolean(mossCap?.can_generate);

  function goSetup() {
    if (onGoSetup) {
      onGoSetup();
      return;
    }
    window.location.hash = '#d/setup';
  }

  return (
    <div className="character-sheet-toggle image-engine-selector" data-engine={engine} data-moss-ready={mossReady ? 'true' : 'false'}>
      <div className="image-engine-selector-head" role="group" aria-label="素材生图工作流">
        <span className="image-engine-selector-title">
          <Sparkles size={14} /> <b>素材生图工作流</b>
        </span>
        <button
          type="button"
          className={engine === 'qwen_image_2_1' ? 'btn-primary' : 'btn-secondary'}
          aria-pressed={engine === 'qwen_image_2_1'}
          disabled={disabled}
          onClick={() => onEngineChange('qwen_image_2_1')}
        >
          Qwen-Image 2.1 标准
        </button>
        <button
          type="button"
          className={isMoss ? 'btn-primary' : 'btn-secondary'}
          aria-pressed={isMoss}
          disabled={disabled}
          onClick={() => onEngineChange('moss_krea2')}
        >
          MOSS + Krea 2 电影质感
        </button>
      </div>

      {isMoss && (
        <div className="image-engine-moss-params">
          <div className="image-engine-param-group" role="group" aria-label="Krea 2 精修强度">
            <span>精修强度 · {params.refiner_denoise.toFixed(2)}</span>
            {([['轻度', 0.25], ['均衡', 0.35], ['强质感', 0.48]] as const).map(([label, value]) => (
              <button
                key={value}
                type="button"
                className="btn-secondary"
                aria-pressed={Math.abs(params.refiner_denoise - value) < 0.005}
                disabled={disabled}
                onClick={() => onParamsChange({ ...params, refiner_denoise: value })}
              >
                {label} {value.toFixed(2)}
              </button>
            ))}
          </div>
          <label className="image-engine-param-field">
            <span>MOSS 版本</span>
            <select
              aria-label="MOSS 版本"
              disabled={disabled}
              value={params.moss_variant}
              onChange={(event) => {
                const nextVariant = event.target.value === 'base' ? 'base' : 'sft';
                onParamsChange({
                  ...params,
                  moss_variant: nextVariant,
                  use_moss_fast_lora: nextVariant === 'base' ? false : params.use_moss_fast_lora,
                });
              }}
            >
              <option value="sft">SFT（默认 50 步）</option>
              <option value="base">Base（需另备 Base 权重）</option>
            </select>
          </label>
          <label className="character-sheet-toggle-label">
            <input
              type="checkbox"
              disabled={disabled || params.moss_variant === 'base'}
              checked={params.moss_variant === 'sft' && params.use_moss_fast_lora}
              onChange={(event) => onParamsChange({ ...params, use_moss_fast_lora: event.target.checked })}
            />
            <span>MOSS 4 步快速起底（需另备快速 LoRA）</span>
          </label>
        </div>
      )}

      {!loaded ? (
        <span className="material-hint">正在读取本机生图工作流就绪状态…</span>
      ) : isMoss ? (
        mossReady ? (
          <span className="material-hint">
            已就绪：单图走 MOSS 构图起底 + Krea 2 质感精修（单次显卡租约自动切换）；开启人物五视图或场景四视图时，由 MOSS + Krea 2 产出主图后自动衔接 Qwen 多视角编辑。
          </span>
        ) : (
          <span className="material-hint">
            {mossCap?.reason || (
              params.moss_variant === 'base'
                ? 'MOSS Base 底座模式尚未完成本机整备。'
                : params.use_moss_fast_lora
                  ? 'MOSS 4步加速 LoRA 尚未完成本机整备。'
                  : 'MOSS + Krea 2 尚未完成本机整备。'
            )}
            {mossCap?.blockers?.length ? `（${mossCap.blockers.map((b) => (b.filename ? `${b.filename}：${BLOCKER_TEXT[b.code] ?? b.code}` : (BLOCKER_TEXT[b.code] ?? b.code))).join('；')}）` : ''}
            {' '}
            <button type="button" className="btn-text" onClick={goSetup}>
              {params.moss_variant === 'base'
                ? '前往「设置 → 制作环境」下载并整备 MOSS Base 底座'
                : params.use_moss_fast_lora
                  ? '前往「设置 → 制作环境」下载并整备 MOSS 4步加速 LoRA'
                  : '前往「设置 → 制作环境」整备 MOSS + Krea 2'}
            </button>
          </span>
        )
      ) : (
        <span className="material-hint">
          {qwenReady
            ? '当前使用 Qwen-Image 2.1 标准工作流（已在本机验证就绪）。'
            : '当前使用 Qwen-Image 2.1 标准工作流；若本机尚未验证，请前往「设置 → 制作环境」完成整备。'}
        </span>
      )}
    </div>
  );
}
