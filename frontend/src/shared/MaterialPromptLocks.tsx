import { ERROR_CODE_LABELS, type MaterialPromptCompileResult, type MaterialReparserMeta } from '../api';

const COMPILE_ERRORS: Record<string, string> = {
  MATERIAL_PROMPT_REQUEST_UNSETTLED: '已有解析请求等待核对',
  MATERIAL_PROMPT_EVIDENCE_CHANGED: '解析期间证据已更新，请重新读取',
  REMOTE_AGENT_CONSENT_REQUIRED: '请在剧本文本授权中确认出品人模型',
  LLM_NOT_CONFIGURED: '请先配置文本模型',
  SCHEMA_VALIDATION_FAILED: '模型结果未通过提示词校验',
};

export function summarizePromptCompilation(result: MaterialPromptCompileResult) {
  const count = (status: string) => result.items.filter((item) => item.status === status).length;
  const failures = [...new Set(result.items.filter((item) => item.status === 'failed').map(({ code }) =>
    COMPILE_ERRORS[code ?? ''] ?? ERROR_CODE_LABELS[code ?? ''] ?? code ?? '未收到解析结果'))];
  return `已写入 ${count('compiled')} / ${result.total} 项 · 复用 ${count('reused')} 项 · 手动锁定 ${count('manual_locked')} 项 · 失败 ${count('failed')} 项`
    + (failures.length ? `（${failures.join('、')}）` : '');
}

export function MaterialPromptLocks({ meta, showEvidence = false }: { meta: MaterialReparserMeta; showEvidence?: boolean }) {
  const anchors = [
    ['主体', meta.subject_mode === 'group' ? '群像' : '单个主体'],
    ['性别与年龄', meta.gender_and_age_lock],
    ['年代与服饰', meta.era_and_costume_lock],
    ['道具结构', meta.prop_structure_lock],
  ].filter(([, value]) => Boolean(value));
  return <div className="material-prompt-locks">
    {anchors.map(([name, value]) => <small key={name}>{name} · {value}</small>)}
    {meta.is_mock && <small>模拟解析</small>}
    {showEvidence && Boolean(meta.evidence_citations?.length) && <details>
      <summary>解析依据</summary>
      <ul>{meta.evidence_citations?.map((entry) => <li key={entry.id}>
        {entry.label}{entry.excerpt && <small>{entry.excerpt}</small>}
      </li>)}</ul>
    </details>}
  </div>;
}
