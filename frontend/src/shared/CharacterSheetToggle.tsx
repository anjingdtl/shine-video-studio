import { useEffect, useState } from 'react';
import { Sparkles } from 'lucide-react';

export type CharacterSheetProjection = {
  lora_id: string;
  lora_sha256: string;
  lora_status: string;
  lora_ready: boolean;
  comfy_reachable?: boolean;
  display_name?: string;
  setup_hint?: string;
};

const DEFAULT_SCENE_SETUP_HINT = '场景四视图需要「Qwen 多视角镜头」LoRA，请前往「设置 → 制作环境」勾选下载并完成纳管；场景四视图不会静默降级为无 LoRA 生图。';

type Props = {
  checked: boolean;
  onChange: (next: boolean) => void;
  sceneChecked?: boolean;
  onSceneChange?: (next: boolean) => void;
  disabled?: boolean;
  onGoSetup?: () => void;
};

/**
 * 人物 16:9 两视图定妆照 & 场景 16:9 四视图母版一步勾选开关。
 *
 * 三原则：
 * - 人物两视图（左侧肩上正面面容照 + 右侧无头全身形体照）使用基础 Qwen 图生图能力，
 *   不再依赖多视角镜头 LoRA，始终可直接勾选。
 * - 场景四视图仍读取服务端 `/api/v1/loras?base_model=qwen_image_21` 返回的 `scene_sheet`
 *   实时投影，未就绪时禁用场景开关并给出前往设置入口。
 */
export function CharacterSheetToggle({
  checked,
  onChange,
  sceneChecked = false,
  onSceneChange,
  disabled = false,
  onGoSetup,
}: Props) {
  const [sceneProjection, setSceneProjection] = useState<CharacterSheetProjection | null>(null);
  const [loaded, setLoaded] = useState(false);

  useEffect(() => {
    if (!onSceneChange) {
      setLoaded(true);
      return;
    }
    let alive = true;
    fetch('/api/v1/loras?base_model=qwen_image_21', {
      headers: { 'x-shine-local-action': '1' },
    })
      .then((res) => (res.ok ? res.json() : null))
      .then((payload) => {
        if (!alive) return;
        const ss =
          payload && typeof payload === 'object'
            ? (payload.scene_sheet ?? payload.character_sheet)
            : null;
        if (ss && typeof ss === 'object' && typeof ss.lora_ready === 'boolean') {
          setSceneProjection(ss as CharacterSheetProjection);
        } else {
          setSceneProjection(null);
        }
      })
      .catch(() => {
        if (alive) setSceneProjection(null);
      })
      .finally(() => {
        if (alive) setLoaded(true);
      });
    return () => {
      alive = false;
    };
  }, [onSceneChange]);

  const sceneReady = Boolean(sceneProjection?.lora_ready);

  useEffect(() => {
    if (loaded && !sceneReady && sceneChecked && onSceneChange) {
      onSceneChange(false);
    }
  }, [loaded, sceneReady, sceneChecked, onSceneChange]);

  const sceneHint = sceneProjection?.setup_hint || DEFAULT_SCENE_SETUP_HINT;

  function goSetup() {
    if (onGoSetup) {
      onGoSetup();
      return;
    }
    window.location.hash = '#d/setup';
  }

  return (
    <div
      className="character-sheet-toggle"
      data-ready="true"
      data-scene-ready={onSceneChange ? (sceneReady ? 'true' : 'false') : undefined}
    >
      <label className="character-sheet-toggle-label">
        <input
          type="checkbox"
          checked={checked}
          disabled={disabled}
          onChange={(event) => onChange(event.target.checked)}
        />
        <Sparkles size={14} />
        <span><b>人物生成 16:9 两视图定妆照</b></span>
      </label>
      {onSceneChange && (
        <label className="character-sheet-toggle-label">
          <input
            type="checkbox"
            checked={sceneReady ? sceneChecked : false}
            disabled={disabled || !sceneReady}
            onChange={(event) => onSceneChange(event.target.checked)}
          />
          <Sparkles size={14} />
          <span><b>场景生成 16:9 四视图母版</b></span>
        </label>
      )}
      <span className="material-hint">
        人物两视图已就绪（无需多视角 LoRA）：先生成基准肖像，再独立生成左侧肩上正面面容照与右侧无头全身形体照（含人体躯干、身材体态、四肢及完整服装）并合成为 16:9 母版；未勾选时走单步直出。
        {onSceneChange && sceneReady && (
          <> 场景四视图已就绪：产出四视角 1344×768 原图 + 4 合 1 母版，出片时按镜头朝向自动路由。</>
        )}
      </span>
      {onSceneChange && !sceneReady && (
        <span className="material-hint">
          {loaded ? sceneHint : '正在读取场景四视图多视角镜头 LoRA 权重状态…'}
          {loaded && (
            <>
              {' '}
              <button type="button" className="btn-text" onClick={goSetup}>
                前往「设置 → 制作环境」下载
              </button>
            </>
          )}
        </span>
      )}
    </div>
  );
}
