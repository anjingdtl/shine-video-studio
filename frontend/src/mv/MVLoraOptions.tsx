import { useState } from 'react';
import { MotionLoraBadge, MotionLoraPresetPanel } from '../shared/MotionLoraPresetPanel';
import { StyleLoraAssemblyPanel } from '../shared/StyleLoraAssemblyPanel';
import type { MVFrozenLoras, MVLoraSelection } from './api';
import { dancePresetLabel } from './MVDanceDirector';

/** Reuse both H3 editors. Only open panels read the registry; ordinary MV use does not probe it. */
export function MVLoraOptions({ value, defaults, onChange, supported, disabled, danceOwnsMotion }: {
  value?: MVLoraSelection | null;
  defaults?: MVLoraSelection;
  onChange: (selection: MVLoraSelection) => void;
  supported: boolean;
  disabled: boolean;
  danceOwnsMotion?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const segment = defaults !== undefined;
  const followStyle = segment && !value?.style_loras;
  const scope = segment ? '本段' : '全片';
  const update = (patch: Partial<MVLoraSelection>) => onChange({ ...value, ...patch });
  const preset = value?.motion_lora_preset;
  const empty = !preset && !value?.style_loras;
  return <details className="mv-prep-options" onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary>{scope}动作与风格 · 可选{empty ? segment ? '（跟随全片）' : '（默认关闭）' : '（已设置）'}</summary>
    {open && <>
      <p>{segment ? '只改这一段，保存时间轴后用于下次拍摄。' : '保存设置后用于跟随全片的段落。'}
        已拍版本不变。演唱特写建议先保持原生，舞蹈镜头可单独试用动作修复。</p>
      {!supported && <p role="status">当前模型变体不支持此装配，动作预设将回退原生画面。</p>}
      {danceOwnsMotion ? <p>本段动作已由舞蹈导演管理；风格仍可单独设置。</p> : <MotionLoraPresetPanel label={`${scope}动作预设`} disabled={disabled}
        allowAuto={false} showSelection={supported} inheritLabel={segment ? '跟随全片' : undefined}
        value={preset === 'auto' ? 'none' : preset ?? (segment ? '' : 'none')}
        onChange={(next) => update({ motion_lora_preset: next || undefined })} />}
      {segment && <label className="mv-row">
        <input type="checkbox" disabled={disabled} checked={followStyle}
          onChange={(event) => update({ style_loras: event.target.checked ? undefined : [...(defaults.style_loras ?? [])] })} />
        风格跟随全片（{defaults.style_loras?.length ?? 0} 项）
      </label>}
      {!followStyle && <StyleLoraAssemblyPanel value={value?.style_loras ?? []}
        disabled={disabled} loraSupported={supported} onChange={(style_loras) => update({ style_loras })} />}
    </>}
  </details>;
}

export function MVLoraReceipt({ frozen }: { frozen?: MVFrozenLoras | null }) {
  if (!frozen) return null;
  const resolution = frozen.motion_lora_resolution;
  const label = dancePresetLabel(resolution.resolved_preset);
  return <div className="mv-advisory info">
    {label ? <div>
      <strong>{label}</strong>
      {resolution.motion_loras.map(spec => <div key={spec.sha256} title={spec.sha256}>
        {spec.lora_id === 'mv-dance-groove' ? '舞感' : '卡点'} × {spec.strength_model}
      </div>)}
      {resolution.fallback_reason && <small>{resolution.fallback_reason}</small>}
    </div> : <MotionLoraBadge resolution={resolution} />}
    {frozen.style_loras.map((spec) => <div key={spec.sha256} title={spec.sha256}>
      {spec.lora_name} × {spec.strength_model}
    </div>)}
  </div>;
}
