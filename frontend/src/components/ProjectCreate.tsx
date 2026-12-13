import { Plus } from 'lucide-react';
import type { WorkflowKind } from '../api';

type Props = {
  projectTitle: string;
  setProjectTitle: (value: string) => void;
  newWorkflowKind?: WorkflowKind;
  onChangeNewWorkflowKind?: (kind: WorkflowKind) => void;
  busy: boolean;
  onCreate: () => void;
  inline?: boolean;
};

/** First use, setup and the portfolio all create exactly the selected kind of work. */
export function ProjectCreate({
  projectTitle, setProjectTitle, newWorkflowKind = 'director7', onChangeNewWorkflowKind, busy, onCreate,
  inline = false,
}: Props) {
  const disabled = busy || !projectTitle.trim();
  const fieldClass = inline ? 'new-project-inline' : undefined;
  return <div className={inline ? 'portfolio-create-actions' : 'create-project'}>
    {onChangeNewWorkflowKind && (
      <select
        className={fieldClass}
        aria-label="选择生产线"
        value={newWorkflowKind}
        disabled={busy}
        onChange={(event) => onChangeNewWorkflowKind(event.target.value as WorkflowKind)}
      >
        <option value="director7">AI 导演 · 七阶段</option>
        <option value="manual4">H3 自主制片 · 四阶段</option>
        <option value="mv">Shine MV · 音乐驱动四阶段</option>
      </select>
    )}
    <input className={fieldClass} value={projectTitle}
      onChange={(event) => setProjectTitle(event.target.value)}
      placeholder={inline ? '新作品名称' : '给作品起个名字（如：巷口的灯）'}
      onKeyDown={(event) => {
        if (event.key !== 'Enter' || event.nativeEvent.isComposing || event.keyCode === 229 || event.repeat) return;
        event.preventDefault();
        if (!disabled) onCreate();
      }}
      aria-label="新作品名称" />
    <button type="button" className="btn-primary" disabled={disabled} onClick={onCreate}>
      {inline ? <><Plus size={15} aria-hidden="true" />新建作品</> : '创建作品'}
    </button>
  </div>;
}
