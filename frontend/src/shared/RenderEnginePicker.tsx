import type { ReactNode } from 'react';

export type RenderEngine = 'comfyui' | 'tela';

export type RenderEngineOption = {
  provider: RenderEngine | string;
  label: string;
  available: boolean;
  default?: boolean;
  status?: string;
  version?: string | null;
  supports_continuity?: boolean;
  supports_mv?: boolean;
  continuity_blockers?: Array<{ code?: string; detail?: string }>;
  blockers?: Array<{ code?: string; message?: string; detail?: string }>;
  limitations?: string[];
};

export function renderEngineLabel(engine: RenderEngine, protocol?: string | null) {
  if (engine === 'comfyui') return 'ComfyUI';
  if (protocol === 'tela-mie-v1') return 'Tela · Mie-Tela';
  if (protocol === 'tela-http-v1') return 'Tela · 独立';
  return 'Tela';
}

export function RenderEnginePicker({
  options, value, onChange, disabled, locked, mv, preset,
}: {
  options?: RenderEngineOption[];
  value: RenderEngine;
  onChange: (value: RenderEngine) => void;
  disabled?: boolean;
  locked?: boolean;
  mv?: boolean;
  preset?: ReactNode;
}) {
  const tela = options?.find((option) => option.provider === 'tela');
  const ready = Boolean(mv ? tela?.supports_mv : tela?.available);
  const notice = tela?.supports_continuity
    ? '接拍使用 Mie-Tela 原始尾段，明确切镜则独立生成。'
    : tela?.continuity_blockers?.[0]?.detail || '请在基础配置整备 Mie-Tela 接续。';
  return (
    <div className="render-engine-choice">
      <label>
        出镜执行引擎：
        <select
          className="m4-input"
          aria-label="出镜执行引擎"
          value={value}
          disabled={disabled}
          onChange={(event) => onChange(event.target.value === 'tela' ? 'tela' : 'comfyui')}
        >
          <option value="comfyui">ComfyUI（默认）</option>
          <option value="tela" disabled={!ready && !locked}>
            Tela{tela?.version ? ' v' + tela.version : ''}{!ready && !locked ? '（待整备）' : ''}
          </option>
        </select>
      </label>
      {!locked && value === 'tela' && (
        <div className="strategy-note" style={{ marginTop: 5 }}>
          {mv ? '本批按原生 20 步、锁定现有母带。这不会改动既有候选和已交付音轨。' :
            'Ref2VA INT8 · 原生 20 步。如需 PDD8、二采、额外 LoRA 或 FL2VA 首尾帧，请显式选择 ComfyUI；不会自动换引擎。'}
          {' '}{notice}
          {' '}{preset}
        </div>
      )}
      {locked && <small style={{ marginLeft: 7 }}>当前批次已锁定</small>}
    </div>
  );
}
