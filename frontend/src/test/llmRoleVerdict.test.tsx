/** 工种行与模型卡片必须读同一份就绪判定：
 *  卡片说「生成测试通过」，工种行就不能说「待测试」；
 *  真的被挡住时，写出原因，不是一句没有信息量的「待测试」。 */
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { AgentModelRouting } from '../components/AgentModelRouting';
import type { AgentRoute, LlmRole, ProviderProfile } from '../api';

const PROFILE = {
  id: 'profile-1', name: '本地文本模型', kind: 'openai_compatible',
  base_url: 'http://127.0.0.1:11434/v1', model: 'qwen2.5:7b',
  has_api_key: true, secret_status: 'stored', capabilities: {},
  timeout_s: 180, max_retries: 2, temperature: 0.2, enabled: true,
  created_at: '', updated_at: '',
} as unknown as ProviderProfile;

const ROUTE = { role: 'scriptwriter', provider_profile_id: 'profile-1' } as AgentRoute;

function role(overrides: Partial<LlmRole>): LlmRole {
  return {
    role: 'scriptwriter', label_zh: '故事大纲', group: '长文生产', business_entry: '剧本与故事准备',
    required: true, capability_type: 'structured_text', dependency_stages: ['script'],
    description: '整理故事大纲、人物和剧本结构。', profile_id: 'profile-1',
    profile_name: '本地文本模型', profile_kind: 'openai_compatible', profile_enabled: true,
    profile_valid: true, code: null, generation_code: null, readiness_status: 'GENERATION_READY',
    secret_status: 'stored', connection_status: 'CONNECTED', catalog_status: 'NOT_LISTED',
    generation_status: 'PASSED', last_connection_checked_at: null, last_generation_checked_at: null,
    ...overrides,
  };
}

function renderRoles(roles: LlmRole[]) {
  return render(
    <AgentModelRouting roles={roles} profiles={[PROFILE]} routes={[ROUTE]} revision={'r'.repeat(64)}
      busy={false} onPreview={vi.fn()} onApply={vi.fn()} />,
  );
}

describe('工种行与模型卡片同一份就绪判定', () => {
  it('生成测试通过时，工种行显示已就绪', () => {
    renderRoles([role({})]);
    expect(screen.getByText('已就绪')).toBeTruthy();
  });

  it('目录未列出但生成探测通过时，仍然是已就绪', () => {
    renderRoles([role({ catalog_status: 'NOT_LISTED' })]);
    expect(screen.getByText('已就绪')).toBeTruthy();
    expect(screen.queryByText('待测试')).toBeNull();
  });

  it('被挡住时写出真实原因，不是一句「待测试」', () => {
    renderRoles([role({ code: 'LLM_CONNECTION_TEST_REQUIRED', readiness_status: 'BLOCKED' })]);
    expect(screen.getByText('待连接与生成测试')).toBeTruthy();
    expect(screen.queryByText('待测试')).toBeNull();
  });

  it('连接通了但还没做生成测试时，说明下一步是什么', () => {
    renderRoles([role({ readiness_status: 'CONNECTION_READY', generation_status: 'NOT_CHECKED' })]);
    expect(screen.getByText('连接正常，待生成测试')).toBeTruthy();
  });
});
