import { useEffect, useState } from 'react';
import { api, type MotionLoraResolution } from '../api';

export type MotionLoraPreset = MotionLoraResolution & {
  id: string;
  display_name: string;
  description?: string;
  explicit_only?: boolean;
  status: string;
  visibility_checked?: boolean;
  loras: Array<{ lora_id: string; stem: string; strength_model: number; ready: boolean; download_managed: boolean }>;
};

let pending: Promise<{ motion_presets?: MotionLoraPreset[] }> | null = null;

function useMotionPresets() {
  const [presets, setPresets] = useState<MotionLoraPreset[]>([]);
  const [error, setError] = useState('');
  useEffect(() => {
    let active = true;
    const load = () => {
      // Hidden workbench pages stay mounted. Refresh on return from Setup, sharing one in-flight read.
      const request = pending ??= api<{ motion_presets?: MotionLoraPreset[] }>('/loras?base_model=h3');
      void request.then((data) => {
        if (active) { setPresets(data.motion_presets ?? []); setError(''); }
      }, () => {
        if (active) setError('暂时无法读取 Motion LoRA 预设，请稍后重新打开。');
      }).finally(() => { if (pending === request) pending = null; });
    };
    load();
    window.addEventListener('hashchange', load);
    window.addEventListener('focus', load);
    return () => {
      active = false;
      window.removeEventListener('hashchange', load);
      window.removeEventListener('focus', load);
    };
  }, []);
  return { presets, error };
}

export function MotionLoraBadge({ resolution }: { resolution?: MotionLoraResolution | null }) {
  if (!resolution) return null;
  return resolution.motion_loras?.length
    ? <span className="status-badge" title={resolution.motion_loras.map((item) => `${item.lora_name} @ ${item.strength_model}`).join(' → ')}>
      Motion LoRA · {resolution.resolved_preset}{resolution.fallback_reason && ` · ${resolution.fallback_reason}`}
    </span>
    : resolution.fallback_reason
      ? <span className="status-badge" title={resolution.fallback_reason}>{resolution.fallback_reason}</span>
      : null;
}

export function MotionLoraPresetPanel({
  value = 'auto', onChange, disabled = false, label = 'Motion LoRA', resolution, allowAuto = true, inheritLabel, showSelection = true,
}: {
  value?: string;
  allowAuto?: boolean;
  showSelection?: boolean;
  inheritLabel?: string;
  onChange?: (preset: string) => void;
  disabled?: boolean;
  label?: string;
  resolution?: MotionLoraResolution | null;
}) {
  const { presets, error } = useMotionPresets();
  const selected = presets.find((item) => item.id === value);
  const weightCount = new Set(presets.flatMap((preset) => preset.loras.map((item) => item.lora_id))).size;
  if (onChange) return <div className="motion-lora-selector">
    <label>{label}： <select aria-label={label} value={value} disabled={disabled} onChange={(event) => onChange(event.target.value)}>
      {inheritLabel && <option value="">{inheritLabel}</option>}
      {allowAuto && <option value="auto">自动</option>}
      <option value="none">关闭</option>
      {presets.map((preset) => <option key={preset.id} value={preset.id}>{preset.display_name}</option>)}
      {value && value !== 'auto' && value !== 'none' && !presets.some((preset) => preset.id === value)
        && <option value={value}>{value}</option>}
    </select></label>
    {selected?.description && <small>{selected.description}</small>}
    {showSelection && <MotionLoraBadge resolution={resolution ?? selected} />}
    {error && <span role="status">{error}</span>}
  </div>;
  return <section className="motion-lora-panel" aria-label="H3 专用 Motion LoRA 预设">
    <strong>H3 专用 Motion LoRA{presets.length > 0 && ` · ${presets.length} 组预设 / ${weightCount} 个权重`}</strong>
    <p>按镜头选择，支持 Ref2VA + INT8。缺件或模式不适用时使用原生 H3，照常开拍。<a href="#setup">前往基础配置</a></p>
    {error && <p role="status">{error}</p>}
    <div className="motion-lora-presets">
      {presets.map((preset) => <article key={preset.id} className="motion-lora-preset">
        <b>{preset.display_name}</b>
        {preset.description && <small>{preset.description}</small>}
        <span>{preset.status === 'READY'
          ? preset.visibility_checked ? '已就绪' : '本地文件已就绪（运行时未探测）'
          : '缺件或不可读 · 回退原生 H3'}</span>
        {preset.loras.map((item) => <span key={item.lora_id} className="motion-lora-weight">
          {item.stem} @ {item.strength_model}{!item.download_managed ? ' · 本地导入' : ''}
        </span>)}
      </article>)}
    </div>
  </section>;
}
