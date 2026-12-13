/** LLM 准备的写入与刷新是两个结果：
 *  写入成功但刷新失败时，界面必须说“已保存”，不能诱导用户重复添加；
 *  密钥草稿只在服务端确认后清空；文本工种一次事务绑定。 */
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { LLMConfiguration } from '../components/LLMConfiguration';
import { LLMSetupPanel } from '../components/LLMSetupPanel';
import { StudioStub, jsonResponse, type StubResponse } from './studioStub';

const PROFILE = {
  id: 'profile-1', name: '本地文本模型', kind: 'openai_compatible',
  base_url: 'http://127.0.0.1:11434/v1', model: 'qwen2.5:7b',
  has_api_key: true, secret_status: 'stored', capabilities: {},
  timeout_s: 180, max_retries: 2, temperature: 0.2, enabled: true,
  created_at: '', updated_at: '',
};

let stub: StudioStub;

beforeEach(() => {
  stub = new StudioStub([
    { method: 'GET', pattern: /\/api\/v1\/provider-profiles$/, respond: () => jsonResponse([]) },
    { method: 'GET', pattern: /\/api\/v1\/agent-routes$/, respond: () => jsonResponse([]) },
    { method: 'GET', pattern: /\/api\/v1\/setup\/llm-readiness$/, respond: () => jsonResponse({ status: 'BLOCKED', roles: [] }) },
  ]);
});

afterEach(() => {
  stub.restore();
  vi.restoreAllMocks();
});

describe('LLM 写入与状态刷新是两个结果', () => {
  it('写入成功但刷新失败时显示已保存，不诱导重复添加', async () => {
    const user = userEvent.setup();
    stub.add({ method: 'POST', pattern: /\/api\/v1\/provider-profiles$/, respond: () => jsonResponse(PROFILE, 201) });
    // 保存成功，但随后的状态读取失败。
    stub.add({ method: 'GET', pattern: /\/api\/v1\/provider-profiles$/, respond: () => jsonResponse({ detail: 'boom' }, 503) });

    render(<LLMSetupPanel />);
    await user.type(await screen.findByLabelText('模型配置名称'), '本地模型');
    await user.type(screen.getByLabelText('接口地址'), 'http://127.0.0.1:11434/v1');
    await user.type(screen.getByLabelText('Model ID'), 'qwen-local');
    await user.click(screen.getByRole('button', { name: '添加' }));

    const alert = await screen.findByRole('alert');
    await waitFor(() => {
      expect(alert.textContent).toContain('配置已保存');
    });
    expect(alert.textContent).not.toContain('LLM 配置未完成');
  });

  it('写入失败时如实显示未完成', async () => {
    const user = userEvent.setup();
    stub.add({ method: 'POST', pattern: /\/api\/v1\/provider-profiles$/, respond: () => jsonResponse({ detail: '名称已存在' }, 409) });

    render(<LLMSetupPanel />);
    await user.type(await screen.findByLabelText('模型配置名称'), '本地模型');
    await user.type(screen.getByLabelText('接口地址'), 'http://127.0.0.1:11434/v1');
    await user.type(screen.getByLabelText('Model ID'), 'qwen-local');
    await user.click(screen.getByRole('button', { name: '添加' }));

    const alert = await screen.findByRole('alert');
    await waitFor(() => {
      expect(alert.textContent).toContain('操作未完成');
    });
    expect(alert.textContent).not.toContain('配置已保存');
  });
});

describe('密钥草稿只在服务端确认后清空', () => {
  it('保存失败时保留草稿', async () => {
    const user = userEvent.setup();
    render(<LLMConfiguration profiles={[PROFILE]} routes={[]} busy={false}
      onCreateProfile={vi.fn()} onUpdateProfile={vi.fn()} onTestProfile={vi.fn()}
      onDuplicateProfile={vi.fn()} onTestGeneration={vi.fn()}
      onSetKey={() => Promise.resolve(false)} onDeleteProfile={vi.fn()} />);

    await user.click(screen.getByText('更新密钥'));
    const keyField = screen.getByLabelText('更新密钥 本地文本模型');
    await user.type(keyField, 'sk-new');
    await user.click(screen.getByRole('button', { name: '保存新密钥' }));
    await waitFor(() => {
      expect((screen.getByLabelText('更新密钥 本地文本模型') as HTMLInputElement).value).toBe('sk-new');
    });
  });

  it('保存成功后清空草稿', async () => {
    const user = userEvent.setup();
    render(<LLMConfiguration profiles={[PROFILE]} routes={[]} busy={false}
      onCreateProfile={vi.fn()} onUpdateProfile={vi.fn()} onTestProfile={vi.fn()}
      onDuplicateProfile={vi.fn()} onTestGeneration={vi.fn()}
      onSetKey={() => Promise.resolve(true)} onDeleteProfile={vi.fn()} />);

    await user.click(screen.getByText('更新密钥'));
    const keyField = screen.getByLabelText('更新密钥 本地文本模型');
    await user.type(keyField, 'sk-new');
    await user.click(screen.getByRole('button', { name: '保存新密钥' }));
    await waitFor(() => {
      expect((screen.getByLabelText('更新密钥 本地文本模型') as HTMLInputElement).value).toBe('');
    });
  });
});

describe('文本工种事务性路由', () => {
  it('单模型自动补空位不覆盖旧分配：手动按钮共用同一把锁，连接和生成各发一次', async () => {
    const missing = { role: 'editor', profile_id: null, code: 'LLM_ROUTE_REQUIRED', required: true };
    const retained = { role: 'director', profile_id: 'older', profile_name: '原分配', required: true };
    const roles = [retained, missing];
    const updates = [{ role: 'editor', provider_profile_id: PROFILE.id }];
    const rev = 'r'.repeat(64);
    let finish!: (response: StubResponse) => void;
    const connection = new Promise<StubResponse>((resolve) => { finish = resolve; });
    stub.add({ method: 'GET', pattern: /\/llm\/overview$/, respond: () => jsonResponse({
      profiles: [PROFILE], roles, route_revision: rev, routes: [{ role: 'director', provider_profile_id: 'older' }],
      readiness: { status: 'BLOCKED', roles, role_count: 2, required_role_count: 2 },
    }) });
    stub.add({ method: 'POST', pattern: /\/agent-routes\/preview$/, respond: () => jsonResponse({
      updates, can_apply: true, expected_revision: rev,
    }) });
    stub.add({ method: 'PUT', pattern: /\/agent-routes\/batch$/, respond: () => jsonResponse({}) });
    stub.add({ method: 'POST', pattern: /\/profile-1\/test$/, respond: () => connection });
    stub.add({ method: 'POST', pattern: /\/profile-1\/test-generation$/, respond: () => jsonResponse({ ok: true }) });
    render(<LLMSetupPanel />);
    await screen.findByText(/正在自动测试连接/);
    const test = screen.getByRole('button', { name: '测试连接' });
    expect(test).toBeDisabled();
    await userEvent.setup().click(test);
    expect(stub.callsOf('POST', /\/agent-routes\/preview$/).map((call) => call.body)).toEqual([{ updates }]);
    expect(stub.callsOf('PUT', /\/agent-routes\/batch$/).map((call) => call.body)).toEqual([
      { updates, expected_revision: rev },
    ]);
    finish(jsonResponse({ ok: true }));
    expect(await screen.findByText(/已补齐 1 个环节/)).toBeVisible();
    expect(stub.callsOf('POST', /\/profile-1\/test$/)).toHaveLength(1);
    expect(stub.callsOf('POST', /\/profile-1\/test-generation$/)).toHaveLength(1);
    expect(test).toBeEnabled();
  });

  it('可选项缺失不改派也不重测，不把只连通误报为生成已验证', async () => {
    const roles = [
      { role: 'director', required: true, profile_id: PROFILE.id },
      { role: 'support_agent', required: false, profile_id: null, code: 'LLM_ROUTE_REQUIRED' },
    ];
    stub.add({ method: 'GET', pattern: /\/llm\/overview$/, respond: () => jsonResponse({
      profiles: [PROFILE], roles, route_revision: 'r'.repeat(64), routes: [{ role: 'director', provider_profile_id: PROFILE.id }],
      readiness: { status: 'READY', roles, role_count: 2, required_role_count: 1, text_agent_ready: false },
    }) });
    render(<LLMSetupPanel />);
    expect(await screen.findByText(/连接已就绪，尚未确认生成结果/)).toBeVisible();
    expect(screen.getByText(/1 个必需环节 · 1 个可选/)).toBeInTheDocument();
    expect(stub.callsOf('POST', /test|agent-routes/)).toHaveLength(0);
    expect(stub.callsOf('PUT', /agent-routes/)).toHaveLength(0);
  });

  it('先预览影响，再以版本号发送一笔异构批量保存', async () => {
    const user = userEvent.setup();
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    // 两个模型时不做自动分配：这里验证的是手动「先预览、再保存」的契约。
    stub.add({ method: 'GET', pattern: /\/api\/v1\/provider-profiles$/, respond: () => jsonResponse([
      PROFILE, { ...PROFILE, id: 'profile-2', name: '备用模型', model: 'qwen-local' },
    ]) });
    stub.add({ method: 'GET', pattern: /\/api\/v1\/llm\/roles$/, respond: () => jsonResponse({ route_revision: 'r'.repeat(64) }) });
    stub.add({ method: 'GET', pattern: /\/api\/v1\/setup\/llm-readiness$/, respond: () => jsonResponse({
      status: 'READY', generation_status: 'CONNECTION_READY', text_agent_ready: false,
      roles: [{ role: 'director', code: null }, { role: 'editor', code: null }],
    }) });
    stub.add({ method: 'POST', pattern: /\/api\/v1\/agent-routes\/preview$/, respond: () => jsonResponse({
      expected_revision: 'r'.repeat(64),
      updates: [{ role: 'director', provider_profile_id: 'profile-1' }, { role: 'editor', provider_profile_id: 'profile-1' }],
      changes: [
        { role: 'director', action: 'added', from_profile_id: null, to_profile_id: 'profile-1', from_profile_name: null, to_profile_name: '本地文本模型' },
        { role: 'editor', action: 'added', from_profile_id: null, to_profile_id: 'profile-1', from_profile_name: null, to_profile_name: '本地文本模型' },
      ], changed_role_count: 2, affected_tasks: [], blocking_tasks: [], blockers: [], can_apply: true,
    }) });
    stub.add({ method: 'PUT', pattern: /\/api\/v1\/agent-routes\/batch$/, respond: () => jsonResponse({
      routes: [], route_revision: 'n'.repeat(64), readiness: { status: 'READY', roles: [] }, changed_roles: ['director', 'editor'],
    }) });

    render(<LLMSetupPanel />);
    const routingFold = await waitFor(() => {
      const summary = document.querySelector('.llm-routing-fold > summary');
      expect(summary).not.toBeNull();
      return summary as HTMLElement;
    });
    await user.click(routingFold);
    await user.selectOptions(await screen.findByLabelText('批量分配模型'), 'profile-1');
    await user.click(screen.getByText('按工作阶段选择'));
    await user.click(screen.getByRole('button', { name: '全部文本 Agent' }));
    await user.click(screen.getByRole('button', { name: /分配给选中角色/ }));
    await user.click(screen.getByRole('button', { name: /预览改派影响/ }));
    await user.click(await screen.findByRole('button', { name: /确认保存 2 项分配/ }));

    await waitFor(() => {
      expect(stub.callsOf('POST', /agent-routes\/preview/)).toHaveLength(1);
      expect(stub.callsOf('PUT', /agent-routes\/batch/)).toHaveLength(1);
    });
    expect(stub.callsOf('PUT', /\/api\/v1\/agent-routes$/)).toHaveLength(0);
    expect(stub.callsOf('PUT', /agent-routes\/batch/)[0].body).toEqual({
      updates: [{ role: 'director', provider_profile_id: 'profile-1' }, { role: 'editor', provider_profile_id: 'profile-1' }],
      expected_revision: 'r'.repeat(64),
    });
  });

  it('预览接口失败时透出真实错误，不再吞掉为泛化刷新提示', async () => {
    const user = userEvent.setup();
    stub.add({ method: 'GET', pattern: /\/api\/v1\/provider-profiles$/, respond: () => jsonResponse([
      PROFILE, { ...PROFILE, id: 'profile-2', name: '备用模型', model: 'qwen-local' },
    ]) });
    stub.add({ method: 'GET', pattern: /\/api\/v1\/llm\/roles$/, respond: () => jsonResponse({ route_revision: 'r'.repeat(64) }) });
    stub.add({ method: 'GET', pattern: /\/api\/v1\/setup\/llm-readiness$/, respond: () => jsonResponse({
      status: 'BLOCKED', generation_status: 'NOT_CHECKED', text_agent_ready: false,
      roles: [{ role: 'director', code: 'LLM_ROUTE_REQUIRED' }],
    }) });
    stub.add({ method: 'POST', pattern: /\/api\/v1\/agent-routes\/preview$/, respond: () => jsonResponse({
      detail: '服务端拒绝了该改派请求',
    }, 422) });

    render(<LLMSetupPanel />);
    const routingFold = await waitFor(() => document.querySelector('.llm-routing-fold > summary') as HTMLElement);
    await user.click(routingFold);
    await user.selectOptions(await screen.findByLabelText(/为 .* 选择模型/), 'profile-1');
    await user.click(screen.getByRole('button', { name: /预览改派影响/ }));

    await waitFor(() => {
      const msg = document.querySelector('.route-preview-error')?.textContent ?? '';
      expect(msg).toContain('服务端拒绝了该改派请求');
      expect(msg).not.toContain('刷新模型和角色状态后重试');
    });
  });
});
