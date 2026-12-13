import type { LlmReadiness } from '../api';

/** One wording for the tab and panel. The server still decides readiness. */
export function textSetupSummary(state: LlmReadiness | null) {
  const rows = state?.roles ?? [];
  const required = rows.filter((role) => role.required !== false);
  const requiredCount = state?.required_role_count ?? required.length;
  const optionalCount = Math.max(0, (state?.role_count ?? rows.length) - requiredCount);
  const unassigned = required.filter((role) => !role.profile_id && !role.profile_name).length;
  const blocked = required.filter((role) => role.code).length;
  const ready = state?.status === 'READY';
  const summary = !state ? '正在读取文本模型…'
    : ready ? (state.text_agent_ready ? '必需环节已通过生成测试' : '连接已就绪，尚未确认生成结果')
    : unassigned ? `还有 ${unassigned} 个必需环节未分配模型`
    : blocked ? `还有 ${blocked} 个必需环节未通过检查` : '尚未配置文本模型';
  const scope = requiredCount ? `${requiredCount} 个必需环节${optionalCount ? ` · ${optionalCount} 个可选` : ''}` : '';
  return { ready, summary, blocked, scope };
}
