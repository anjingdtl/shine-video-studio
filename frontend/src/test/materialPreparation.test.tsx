import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { MaterialPreparationPanel } from '../components/MaterialPreparationPanel';
import { StudioStub, jsonResponse, type StubResponse } from './studioStub';

let stub: StudioStub;

const STATE = {
  project_id: 'p1',
  stage: 'confirm_requirements',
  plan_revision_id: 'plan-1',
  plan_status: 'CONFIRMED',
  document_id: 'doc-1',
  visual_direction: null,
  confirmation: { confirmation_id: 'c'.repeat(64), confirmation_hash: 'd'.repeat(64) },
  expected_snapshot: 'a'.repeat(64),
  requirements: [
    {
      requirement_id: 'req-1',
      family: 'character',
      entity_id: '林知远',
      strategy: 'generate',
      status: 'CONFIRMED',
      bound_asset_id: null,
      brief_note: '',
      description: '三十岁上下，长风衣。',
    },
  ],
  runs: [
    {
      run_id: 'run-1',
      status: 'RUNNING',
      kind: 'production',
      state_version: 3,
      counts: { total: 1, candidate_ready: 0, failed: 0, needs_review: 0, queued: 1, running: 0 },
      items: [
        {
          item_id: 'item-1',
          requirement_id: 'req-1',
          family: 'character',
          entity_id: '林知远',
          generation_revision: 1,
          status: 'CANDIDATE_READY',
          error_code: null,
          candidates: [
            {
              candidate_id: 'cand-1',
              status: 'READY_FOR_REVIEW',
              content_sha256: 'b'.repeat(64),
              is_mock: false,
              formal_asset_id: null,
              attempt_no: 1,
            },
          ],
        },
      ],
      allowed_actions: ['cancel'],
    },
  ],
  blockers: [],
};

function routes() {
  return [
    { method: 'GET', pattern: /projects\/p1\/material-preparation$/, respond: () => jsonResponse(STATE) },
    { method: 'GET', pattern: /projects\/p[12]\/assets$/, respond: () => jsonResponse([]) },
    { method: 'GET', pattern: /projects\/p1\/documents$/, respond: () => jsonResponse([{ id: 'doc-1', filename: '剧本.txt', sha256: 'a'.repeat(64) }]) },
    { method: 'GET', pattern: /material-preparation\/scenes\/status/, respond: () => jsonResponse({ scenes: [] }) },
    { method: 'GET', pattern: /projects\/p2\/material-preparation$/, respond: () => jsonResponse({ ...STATE, project_id: 'p2', requirements: [], runs: [] }) },
    { method: 'GET', pattern: /projects\/p2\/documents$/, respond: () => jsonResponse([]) },
    { method: 'POST', pattern: /material-preparation\/scenes\/prepare$/, respond: () => jsonResponse({ preparations: [], scenes: [{ scene_key: 'S1', status: 'PREPARED' }] }) },
    { method: 'POST', pattern: /material-preparation\/analyze$/, respond: () => jsonResponse({ plan_revision_id: 'plan-1', requirements: STATE.requirements, expected_snapshot: STATE.expected_snapshot }) },
    { method: 'POST', pattern: /material-preparation\/confirm$/, respond: () => jsonResponse({ confirmation_id: 'c'.repeat(64), confirmation_hash: 'd'.repeat(64) }) },
    { method: 'POST', pattern: /material-preparation\/generate$/, respond: () => jsonResponse({ run_id: 'run-1' }) },
    { method: 'POST', pattern: /material-preparation\/runs\/run-1\/cancel$/, respond: () => jsonResponse({ status: 'CANCEL_REQUESTED' }) },
    {
      method: 'POST',
      pattern: /material-preparation\/complete$/,
      respond: () => jsonResponse({
        materials_ready: false,
        requirements: [{
          requirement_id: 'req-1', family: 'character', entity_id: '林知远',
          asset_id: null, status: 'MISSING', reason: 'ASSET_OR_VOICE_MISSING',
        }],
        missing: [{
          requirement_id: 'req-1', family: 'character', entity_id: '林知远',
          asset_id: null, status: 'MISSING', reason: 'ASSET_OR_VOICE_MISSING',
        }],
        reason: 'MATERIAL_REQUIREMENT_UNBOUND',
      }),
    },
    { method: 'POST', pattern: /preparation\/rights$/, respond: () => jsonResponse({ id: 'rights-1' }) },
    { method: 'POST', pattern: /preparation\/rights\/rights-1\/approve$/, respond: () => jsonResponse({ id: 'rights-1' }) },
    { method: 'POST', pattern: /preparation\/approval-grants$/, respond: () => jsonResponse({ grant_id: 'g1', snapshot: 's1' }) },
    { method: 'POST', pattern: /candidate-assets\/cand-1\/promote$/, respond: () => jsonResponse({ detail: { code: 'APPROVAL_REQUIRED_OR_REPLAYED' } }, 409) },
  ];
}

beforeEach(() => { localStorage.clear(); stub = new StudioStub(routes()); });
afterEach(() => { stub.restore(); localStorage.clear(); });

it('素材页读取服务器的需求清单，刷新不会重新提交分析', async () => {
  render(<MaterialPreparationPanel projectId="p1" />);
  expect((await screen.findAllByText(/林知远/)).length).toBeGreaterThan(0);
  expect(stub.callsOf('POST', /material-preparation\/analyze$/)).toHaveLength(0);
  expect(stub.callsOf('GET', /material-preparation$/)).toHaveLength(1);
});

it('可以勾选需求先解析，显示服务端写入计数和锁定摘要', async () => {
  let parsed = false;
  stub.add({ method: 'GET', pattern: /projects\/p1\/material-preparation$/, respond: () => jsonResponse({
    ...STATE, requirements: STATE.requirements.map((req) => ({
      ...req, reparser_meta: parsed ? {
        version: 'v1', subject_mode: 'single', gender_and_age_lock: 'A 42-year-old male general',
      } : null,
    })),
  }) });
  stub.add({ method: 'POST', pattern: /material-preparation\/compile-prompts$/, respond: () => {
    parsed = true;
    return jsonResponse({ total: 1, items: [{ requirement_id: 'req-1', status: 'compiled' }] });
  } });
  const user = userEvent.setup();
  render(<MaterialPreparationPanel projectId="p1" />);
  await user.click(await screen.findByRole('checkbox', { name: '选择解析 林知远' }));
  await user.click(screen.getByRole('button', { name: '解析勾选项（1）' }));
  expect(await screen.findByText('已深度解析')).toBeInTheDocument();
  expect(screen.getByText(/A 42-year-old male general/)).toBeInTheDocument();
  expect(screen.getByText(/已写入 1 \/ 1 项/)).toBeInTheDocument();
  expect(stub.callsOf('POST', /compile-prompts$/)[0].body).toMatchObject({
    requirement_ids: ['req-1'], force_overwrite_manual: false,
  });
  expect(stub.callsOf('POST', /material-preparation\/generate$/)).toHaveLength(0);
});

it('来源下拉「从素材中心导入」弹窗选素材并走既有分配执行者', async () => {
  const libraryItem = {
    asset: { id: 'lib-asset-1', title: '林知远 · 长风衣', category: 'character', kind: 'image' },
    version: { id: 'lib-ver-1', ordinal: 2, content_sha256: 'e'.repeat(64), media_url: '/api/v1/asset-center/versions/lib-ver-1/media' },
  };
  stub.add({ method: 'GET', pattern: /projects\/p1\/asset-center\/search/, respond: () => jsonResponse({ items: [libraryItem] }) });
  stub.add({ method: 'POST', pattern: /asset-center\/assignments$/, respond: () => jsonResponse({ project_asset_id: 'proj-asset-9' }) });
  const user = userEvent.setup();
  render(<MaterialPreparationPanel projectId="p1" />);
  const source = await screen.findByLabelText('素材来源');
  await user.selectOptions(source, 'import_center');
  const dialog = await screen.findByRole('dialog', { name: /从素材中心导入 · 林知远/ });
  expect(dialog).toBeInTheDocument();
  await user.click(await screen.findByRole('option', { name: /林知远 · 长风衣/ }));
  await waitFor(() => expect(stub.callsOf('POST', /asset-center\/assignments$/)).toHaveLength(1));
  expect(stub.callsOf('POST', /asset-center\/assignments$/)[0].body).toMatchObject({
    project_id: 'p1',
    library_version_id: 'lib-ver-1',
    role: 'character',
    entity_id: '林知远',
    requirement_context: { project_id: 'p1', requirement_id: 'req-1' },
  });
  await waitFor(() => expect(screen.getByLabelText('素材来源')).toHaveValue('reuse_master'));
});

it('普通陈设默认随场景生成，核心道具才加入出图批次', async () => {
  const prop = { ...STATE.requirements[0], family: 'prop', strategy: null, description: '' };
  stub.add({
    method: 'GET', pattern: /projects\/p1\/material-preparation$/,
    respond: () => jsonResponse({
      ...STATE, runs: [], requirements: [
        { ...prop, requirement_id: 'stool', entity_id: '凳子' },
        { ...prop, requirement_id: 'watch', entity_id: '怀表', core_prop_reason: '表盖刻字是破案线索' },
      ],
    }),
  });
  const user = userEvent.setup();
  render(<MaterialPreparationPanel projectId="p1" />);
  expect(await screen.findByText(/表盖刻字是破案线索/)).toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: '确认清单并补齐' }));
  await waitFor(() => expect(stub.callsOf('POST', /material-preparation\/generate$/)).toHaveLength(1));
  expect(stub.callsOf('POST', /material-preparation\/confirm$/)[0].body).toMatchObject({
    decisions: [
      { requirement_id: 'stool', strategy: 'omit_prop', asset_id: null },
      { requirement_id: 'watch', strategy: 'generate' },
    ],
  });
  expect(stub.callsOf('POST', /material-preparation\/generate$/)[0].body).toMatchObject({
    requirement_ids: ['watch'],
  });
});

it('切换作品不会带出上一个作品的需求', async () => {
  const view = render(<MaterialPreparationPanel projectId="p1" />);
  expect((await screen.findAllByText(/林知远/)).length).toBeGreaterThan(0);
  view.rerender(<MaterialPreparationPanel projectId="p2" />);
  await waitFor(() => expect(screen.queryByText('林知远')).toBeNull());
  expect(stub.callsOf('GET', /projects\/p2\/material-preparation$/)).toHaveLength(1);
});

it('服务器拒绝时给出可读原因，而不是只显示错误码', async () => {
  stub.add({
    method: 'POST',
    pattern: /material-preparation\/scenes\/prepare$/,
    respond: () => jsonResponse({ detail: { code: 'LLM_NOT_CONFIGURED' } }, 409),
  });
  const user = userEvent.setup();
  render(<MaterialPreparationPanel projectId="p1" />);
  await screen.findAllByText(/林知远/);
  await user.selectOptions(await screen.findByLabelText('剧本文件'), 'doc-1');
  await user.click(screen.getByRole('button', { name: /分析剧本/ }));
  expect(await screen.findByText(/还没有给这个角色配置模型服务/)).toBeTruthy();
});

it('UNKNOWN 分场只核对原任务，重发必须用户明确确认', async () => {
  stub.add({ method: 'GET', pattern: /material-preparation\/scenes\/status/, respond: () => jsonResponse({
    scenes: [{ scene_key: 'S1', title: '房间', task_id: 'scene-task', status: 'NEEDS_REVIEW',
      error_code: 'LLM_CONNECTION', external_outcome: 'UNKNOWN', phase: 'FAILED',
      state_version: 4, reconciliation: null, dead_worker: false, created_at: null }],
  }) });
  stub.add({ method: 'POST', pattern: /material-preparation\/scenes\/prepare$/, respond: () => jsonResponse({
    preparations: [], scenes: [{ scene_key: 'S1', status: 'NEEDS_REVIEW', task_id: 'scene-task',
      state_version: 4, external_outcome: 'UNKNOWN' }],
  }) });
  stub.add({ method: 'POST', pattern: /material-preparation\/scenes\/scene-task\/reconcile$/, respond: () => jsonResponse({
    outcome: 'UNCONFIRMABLE', external_outcome: 'UNKNOWN', resubmittable: false,
  }) });
  const user = userEvent.setup();
  const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false);
  render(<MaterialPreparationPanel projectId="p1" />);
  await screen.findAllByText(/林知远/);
  expect(await screen.findByText(/逐场分析 0\/1 场完成/)).toBeTruthy();
  expect(screen.getByText(/结果未知 · 待核对/)).toBeTruthy();
  await user.selectOptions(await screen.findByLabelText('剧本文件'), 'doc-1');
  await user.click(screen.getByRole('button', { name: /分析剧本/ }));
  const inspect = await screen.findByRole('button', { name: '核对已有结果' });
  expect(screen.queryByRole('button', { name: /重新请求此场/ })).toBeNull();
  await user.click(screen.getByRole('button', { name: '明确重发这一场' }));
  expect(confirmSpy).toHaveBeenCalled();
  expect(stub.callsOf('POST', /resend-unknown$/)).toHaveLength(0);
  await user.click(inspect);
  await waitFor(() => expect(stub.callsOf('POST', /scenes\/scene-task\/reconcile$/)).toHaveLength(1));
  expect(stub.callsOf('POST', /scenes\/scene-task\/reconcile$/)[0].body).toEqual({ expected_state_version: 4 });
  expect(stub.callsOf('POST', /scenes\/prepare$/)).toHaveLength(1);
  expect(stub.callsOf('POST', /replace_unknown|replacement_key/)).toHaveLength(0);
  expect(await screen.findByText(/仍为 UNKNOWN；原任务保留，不会创建新请求/)).toBeTruthy();
  confirmSpy.mockRestore();
});

it('刷新后仍能看到逐场进度，分析进行中禁止重复提交', async () => {
  stub.add({ method: 'GET', pattern: /material-preparation\/scenes\/status/, respond: () => jsonResponse({
    scenes: [{ scene_key: 'S1', title: '房间', task_id: 'scene-task', status: 'RUNNING',
      error_code: null, external_outcome: 'UNKNOWN', phase: 'WAITING_PROVIDER',
      state_version: 1, reconciliation: null, dead_worker: false, created_at: null }],
  }) });
  render(<MaterialPreparationPanel projectId="p1" />);
  expect(await screen.findByText(/逐场分析 0\/1 场完成/)).toBeTruthy();
  expect(screen.getByText(/分析中 · 等待模型回答/)).toBeTruthy();
  expect(screen.getByRole('button', { name: /分析剧本/ })).toBeDisabled();
  expect(stub.callsOf('POST', /scenes\/prepare$/)).toHaveLength(0);
  expect(stub.callsOf('GET', /scenes\/status/).length).toBeGreaterThanOrEqual(1);
});

it('用户确认后登记一次授权重发，旧任务保持未知历史', async () => {
  let scene: Record<string, unknown> = { scene_key: 'S1', title: '房间', task_id: 'scene-task',
    status: 'NEEDS_REVIEW', error_code: 'LLM_CONNECTION', external_outcome: 'UNKNOWN', phase: 'FAILED',
    state_version: 4, reconciliation: null, dead_worker: false, created_at: null };
  stub.add({ method: 'GET', pattern: /material-preparation\/scenes\/status/, respond: () => jsonResponse({ scenes: [scene] }) });
  stub.add({ method: 'POST', pattern: /material-preparation\/scenes\/scene-task\/resend-unknown$/, respond: () => {
    scene = { ...scene, status: 'SUPERSEDED', state_version: 5, reconciliation: 'USER_AUTHORIZED_NEW_REQUEST' };
    return jsonResponse({ task_id: 'scene-task', state_version: 5, outcome: 'USER_AUTHORIZED_NEW_REQUEST',
      note: '已登记你的确认：再次「分析剧本」时这一场会以一次新的模型请求重问。' });
  } });
  const user = userEvent.setup();
  const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(true);
  render(<MaterialPreparationPanel projectId="p1" />);
  await screen.findAllByText(/林知远/);
  await user.click(await screen.findByRole('button', { name: '明确重发这一场' }));
  await waitFor(() => expect(stub.callsOf('POST', /resend-unknown$/)).toHaveLength(1));
  expect(stub.callsOf('POST', /resend-unknown$/)[0].body).toMatchObject({ expected_state_version: 4 });
  expect(await screen.findByText(/已授权重发 · 点「分析剧本」继续/)).toBeTruthy();
  expect(screen.queryByRole('button', { name: '明确重发这一场' })).toBeNull();
  confirmSpy.mockRestore();
});

it('分集合同已确认时，素材页不再重复勾选生产段落', async () => {
  stub.add({ method: 'GET', pattern: /projects\/p1\/pipeline$/, respond: () => jsonResponse({
    volumes: [{
      scripts: [{ section_id: 'sec-a', title: '卷标题场' }, { section_id: 'sec-b', title: '第0002章' }],
      episode_contracts: [
        { title: '第1集', sections: ['sec-a', 'sec-b'], confirmed: true },
      ],
    }],
  }) });
  stub.add({ method: 'GET', pattern: /projects\/p1\/story-preparation/, respond: () => jsonResponse([{
    task_id: 'outline-1', role: 'story_outline_run', status: 'SUCCEEDED', state_version: 1, error_code: null,
    progress: { stage: 'AWAITING_OUTLINE_CONFIRMATION', cursor: 1 },
    outline: { artifact_id: 'o'.repeat(64), sha256: 'e'.repeat(64), approved: true, stale: false,
      payload: { summary: '女巫与王子的故事。', story_line: [], timeline: [], relationships: [],
        locked_facts: [], characters: [], questions: [],
        production_sections: [{ production_section_id: 'sec-a', order: 1, title: '卷标题场',
          start_offset: 0, end_offset: 100, estimated_duration_s: 5 }] } },
  }]) });
  render(<MaterialPreparationPanel projectId="p1" />);
  expect(await screen.findByText(/总体大纲与分集范围 · 已确认（无需再勾选）/)).toBeTruthy();
  expect(await screen.findByText(/分集时已经确认过每集的场次/)).toBeTruthy();
  expect(screen.getByText('第1集')).toBeTruthy();
  expect(screen.getByText(/卷标题场、第0002章/)).toBeTruthy();
  expect(screen.queryByRole('button', { name: '准备所选段落的素材清单' })).toBeNull();
  expect(screen.queryByRole('button', { name: '为所选生产段落生成正式分镜' })).toBeNull();
  expect(screen.queryByText('可选择本次工作范围')).toBeNull();
  // 修订路径保留：补充锁定事实 + 重新提取大纲不是冗余勾选。
  expect(screen.getByRole('button', { name: '后台提取并归并总体大纲' })).toBeTruthy();
  expect(screen.getByLabelText(/补充锁定事实/)).toBeTruthy();
});

it('没有分集合同的作品保留旧的段落勾选入口', async () => {
  stub.add({ method: 'GET', pattern: /projects\/p1\/pipeline$/, respond: () => jsonResponse({ volumes: [] }) });
  stub.add({ method: 'GET', pattern: /projects\/p1\/story-preparation/, respond: () => jsonResponse([{
    task_id: 'outline-1', role: 'story_outline_run', status: 'SUCCEEDED', state_version: 1, error_code: null,
    progress: { stage: 'AWAITING_OUTLINE_CONFIRMATION', cursor: 1 },
    outline: { artifact_id: 'o'.repeat(64), sha256: 'e'.repeat(64), approved: true, stale: false,
      payload: { summary: '女巫与王子的故事。', story_line: [], timeline: [], relationships: [],
        locked_facts: [], characters: [], questions: [],
        production_sections: [{ production_section_id: 'sec-a', order: 1, title: '卷标题场',
          start_offset: 0, end_offset: 100, estimated_duration_s: 5 }] } },
  }]) });
  render(<MaterialPreparationPanel projectId="p1" />);
  expect(await screen.findByRole('button', { name: '准备所选段落的素材清单' })).toBeTruthy();
  expect(screen.getByText('可选择本次工作范围')).toBeTruthy();
});

it('已有分集合同时复用四阶段分析，不再提供二次逐场分析', async () => {
  stub.add({ method: 'GET', pattern: /projects\/p1\/pipeline$/, respond: () => jsonResponse({
    volumes: [{ episode_contracts: [{ title: '第1集', sections: ['sec-a'], confirmed: true, current: true }] }],
  }) });
  stub.add({ method: 'POST', pattern: /material-preparation\/derive$/, respond: () => jsonResponse({
    status: 'accepted', model_calls: 0, document_id: 'doc-1', plan_revision_id: 'plan-1',
    requirements: STATE.requirements, expected_snapshot: STATE.expected_snapshot,
  }) });
  const user = userEvent.setup();
  render(<MaterialPreparationPanel projectId="p1" />);
  const derive = await screen.findByRole('button', { name: '复用分镜分析生成素材清单' });
  expect(screen.queryByRole('button', { name: /分析剧本/ })).toBeNull();
  expect(screen.getByText(/同一人物（含别名）只定义一次/)).toBeTruthy();
  await user.click(derive);
  await waitFor(() => expect(stub.callsOf('POST', /material-preparation\/derive$/)).toHaveLength(1));
  expect(stub.callsOf('POST', /scenes\/prepare$/)).toHaveLength(0);
  expect(await screen.findByText(/已按全项目统揽目录生成需求清单/)).toBeTruthy();
  expect(await screen.findByRole('button', { name: '复用分镜分析重新生成清单' })).toBeTruthy();
});

it('停止批次带上服务端给的状态版本', async () => {
  const user = userEvent.setup();
  render(<MaterialPreparationPanel projectId="p1" />);
  await screen.findAllByText(/林知远/);
  await user.click(screen.getByRole('button', { name: '停止这个批次' }));
  await waitFor(() => expect(stub.callsOf('POST', /runs\/run-1\/cancel$/)).toHaveLength(1));
  expect(stub.callsOf('POST', /runs\/run-1\/cancel$/)[0].body).toMatchObject({ expected_state_version: 3 });
});

it('批量晋升逐项显示结果，不会整体宣称成功', async () => {
  const user = userEvent.setup();
  render(<MaterialPreparationPanel projectId="p1" />);
  await screen.findAllByText(/林知远/);
  await user.click(screen.getByRole('checkbox', { name: /选择 林知远/ }));
  await user.click(screen.getByRole('button', { name: '确认使用所选素材' }));
  const report = await screen.findByText(/APPROVAL_REQUIRED_OR_REPLAYED/);
  expect(report).toBeTruthy();
  // The failure is reported per item; the batch is not announced as done.
  expect(screen.queryByText(/全部已晋升/)).toBeNull();
});

it('素材是否齐备由服务端判定，界面只如实显示未绑定项', async () => {
  const user = userEvent.setup();
  render(<MaterialPreparationPanel projectId="p1" />);
  await screen.findAllByText(/林知远/);
  await user.click(screen.getByRole('checkbox', { name: /选择 林知远/ }));
  await user.click(screen.getByRole('button', { name: '确认使用所选素材' }));
  expect(await screen.findByText(/还没有绑定有效的主素材/)).toBeTruthy();
  expect(screen.queryByText(/素材齐备/)).toBeNull();
  expect(stub.callsOf('POST', /material-preparation\/complete$/)).toHaveLength(1);
});

it('切换作品后，旧作品的在途响应不会写进新作品', async () => {
  let release: (value: StubResponse) => void = () => undefined;
  const gate = new Promise<StubResponse>((resolve) => { release = resolve; });
  stub.add({ method: 'GET', pattern: /projects\/p1\/material-preparation$/, respond: () => gate });
  const view = render(<MaterialPreparationPanel projectId="p1" />);
  view.rerender(<MaterialPreparationPanel projectId="p2" />);
  release(jsonResponse(STATE));
  await waitFor(() => expect(screen.queryAllByText(/林知远/)).toHaveLength(0));
  expect(stub.callsOf('GET', /projects\/p2\/material-preparation$/)).toHaveLength(1);
});

it('确认清单与排队出图分别显示结果，不合并成一句成功', async () => {
  const user = userEvent.setup();
  render(<MaterialPreparationPanel projectId="p1" />);
  await screen.findAllByText(/林知远/);
  const button = screen.getByRole('button', { name: '确认清单并补齐' });
  expect(button).toBeTruthy();
  await user.click(button);
  expect(await screen.findByText(/清单已确认（1 项）/)).toBeTruthy();
  expect(await screen.findByText(/已排队 1 项出图/)).toBeTruthy();
  expect(stub.callsOf('POST', /material-preparation\/confirm$/)).toHaveLength(1);
  expect(stub.callsOf('POST', /material-preparation\/generate$/)).toHaveLength(1);
});

it('重新挂载只重新查询任务，不会重新提交', async () => {
  const first = render(<MaterialPreparationPanel projectId="p1" />);
  expect((await screen.findAllByText(/林知远/)).length).toBeGreaterThan(0);
  first.unmount();
  render(<MaterialPreparationPanel projectId="p1" />);
  expect((await screen.findAllByText(/林知远/)).length).toBeGreaterThan(0);
  expect(stub.callsOf('POST', /material-preparation/)).toHaveLength(0);
  expect(stub.callsOf('GET', /material-preparation$/).length).toBeGreaterThanOrEqual(2);
});

const FROZEN_STYLE = {
  id: 'style-1',
  project_id: 'p1',
  version: 3,
  sha256: 's'.repeat(64),
  snapshot: {
    photography_language: '平视中近景',
    shot_blocking: '对话保持视线轴线',
    color_palette: '暖色调',
    lighting_tone: '顶光',
    lens_texture: '干净',
    editing_rhythm: '对白停顿',
    sound_performance: '普通话自然语速',
  },
  approved_by: 'local-user',
  approval_note: '',
  frozen_at: '2026-11-04T10:00:00',
};

it('冻结风格与素材视觉方向并排展示，是否一致由用户判断', async () => {
  stub.add({
    method: 'GET',
    pattern: /material-preparation$/,
    respond: () => jsonResponse({
      ...STATE,
      visual_direction: { era: '1930年代', palette: '青灰', lighting: '单侧主光', texture: '颗粒', notes: '' },
    }),
  });
  render(<MaterialPreparationPanel projectId="p1" frozenStyle={FROZEN_STYLE} />);
  expect(await screen.findByText(/影视风格已冻结（版本 3）/)).toBeTruthy();
  expect(screen.getByText(/色调：素材方向「青灰」／已冻结风格「暖色调」/)).toBeTruthy();
  expect(screen.getByText(/请在下方「影视风格」新建一个版本/)).toBeTruthy();
});


it('没有逐项选图时不能申请晋升授权，只晋升明确选中的版本', async () => {
  const state = structuredClone(STATE);
  state.runs[0].items[0].candidates.push({ ...state.runs[0].items[0].candidates[0], candidate_id: 'cand-2', attempt_no: 2 });
  stub.add({ method: 'GET', pattern: /projects\/p1\/material-preparation$/, respond: () => jsonResponse(state) });
  const user = userEvent.setup();
  render(<MaterialPreparationPanel projectId="p1" />);
  await screen.findAllByText(/林知远/);
  expect(screen.getByRole('button', { name: '确认使用所选素材' })).toBeDisabled();
  expect(stub.callsOf('POST', /approval-grants$/)).toHaveLength(0);
  await user.click(screen.getByRole('checkbox', { name: /cand-2/ }));
  await user.click(screen.getByRole('button', { name: '确认使用所选素材' }));
  await waitFor(() => expect(stub.callsOf('POST', /approval-grants$/)).toHaveLength(1));
  expect(stub.callsOf('POST', /approval-grants$/)[0].body).toMatchObject({ target_id: 'cand-2' });
  expect(stub.callsOf('POST', /cand-1\/promote$/)).toHaveLength(0);
});

it('验证批次不能混入正式候选选择，来源策略从服务器恢复', async () => {
  const state = structuredClone(STATE);
  state.runs[0].kind = 'validation';
  state.requirements[0].strategy = 'upload';
  stub.add({ method: 'GET', pattern: /projects\/p1\/material-preparation$/, respond: () => jsonResponse(state) });
  render(<MaterialPreparationPanel projectId="p1" />);
  await screen.findAllByText(/林知远/);
  expect(screen.getByLabelText('素材来源')).toHaveValue('upload');
  expect(screen.queryByRole('checkbox', { name: /选择 林知远/ })).toBeNull();
  expect(screen.queryByRole('img', { name: /林知远.*生成/ })).toBeNull();
  expect(screen.getByText(/③ 选择素材/, { selector: 'summary' })).toHaveTextContent('0 项候选');
});

it('上传的主素材与生成候选同进候选栏，勾选后统一确认且不走候选晋升', async () => {
  const master = { id: 'asset-up', filename: '我的林知远.png', sha256: 'e'.repeat(64),
    approved: true, locked: true, role: 'character', entity_id: '林知远', kind: 'image' };
  stub.add({ method: 'GET', pattern: /projects\/p1\/assets$/, respond: () => jsonResponse([master]) });
  stub.add({ method: 'GET', pattern: /projects\/p1\/material-preparation$/,
    respond: () => jsonResponse({ ...STATE, stage: 'select_materials',
      requirements: [{ ...STATE.requirements[0], bound_asset_id: 'asset-up' }] }) });
  const user = userEvent.setup();
  render(<MaterialPreparationPanel projectId="p1" />);
  const uploadCheckbox = await screen.findByRole('checkbox', { name: /我上传的/ });
  await user.click(uploadCheckbox);
  await user.click(screen.getByRole('button', { name: '确认使用所选素材' }));
  await waitFor(() => expect(stub.callsOf('POST', /material-preparation\/confirm$/).length).toBeGreaterThan(0));
  const confirm = stub.callsOf('POST', /material-preparation\/confirm$/)[0];
  expect(confirm.body).toMatchObject({ decisions: [{ requirement_id: 'req-1', strategy: 'reuse_master', asset_id: 'asset-up' }] });
  expect(stub.callsOf('POST', /candidate-assets\/cand-1\/promote$/)).toHaveLength(0);
});

it('勾选后统一重新生成只作用于勾选集，复用同一 regenerate-all 执行者', async () => {
  stub.add({ method: 'POST', pattern: /material-preparation\/regenerate-all$/,
    respond: () => jsonResponse({ items: ['item-2'], run_id: 'run-2' }) });
  const user = userEvent.setup();
  render(<MaterialPreparationPanel projectId="p1" />);
  await screen.findAllByText(/林知远/);
  await user.click(screen.getByRole('checkbox', { name: /选择 林知远 生成v1 cand-1/ }));
  await user.click(screen.getByRole('button', { name: /重新生成所选需求（1）/ }));
  await waitFor(() => expect(stub.callsOf('POST', /regenerate-all$/)).toHaveLength(1));
  expect(stub.callsOf('POST', /regenerate-all$/)[0].body).toMatchObject({ requirement_ids: ['req-1'] });
});

it('澄清问题可见，重新生成把回答并入描述并消费问题', async () => {
  const state = {
    ...STATE,
    stage: 'select_materials',
    runs: [{
      run_id: 'run-1', status: 'PARTIAL_FAILED', kind: 'production', state_version: 5,
      counts: { total: 1, candidate_ready: 0, failed: 1, needs_review: 0, queued: 0, running: 0 },
      allowed_actions: ['cancel'],
      items: [{
        item_id: 'item-2', requirement_id: 'req-1', family: 'prop', entity_id: '铜怀表',
        generation_revision: 1, status: 'FAILED', error_code: 'MATERIAL_BRIEF_NEEDS_CLARIFICATION',
        allowed_actions: ['resume', 'regenerate'],
        candidates: [],
        attempts: [],
        brief: {
          schema_version: '1.0', appearance: 'A worn brass pocket watch on a plain background.',
          must_keep: ['The complete watch outline'], avoid: ['Any person'],
          questions: ['Should the lid be open or closed?'],
        },
      }],
    }],
  };
  stub.add({ method: 'GET', pattern: /projects\/p1\/material-preparation$/, respond: () => jsonResponse(state) });
  stub.add({ method: 'POST', pattern: /material-preparation\/regenerate$/, respond: () => jsonResponse({ status: 'QUEUED', run_id: 'run-2' }, 202) });
  const user = userEvent.setup();
  render(<MaterialPreparationPanel projectId="p1" />);
  expect(await screen.findByText(/Should the lid be open or closed\?/)).toBeTruthy();
  expect(screen.getByText(/出品人需要澄清/)).toBeTruthy();
  const field = await screen.findByLabelText(/修改 铜怀表 的外观描述后生成新版本/);
  await user.clear(field);
  await user.type(field, 'A worn brass pocket watch, lid closed, on a plain background.');
  await user.click(screen.getByRole('button', { name: '再生成一版（保留旧图）' }));
  await waitFor(() => expect(stub.callsOf('POST', /material-preparation\/regenerate$/)).toHaveLength(1));
  const body = stub.callsOf('POST', /material-preparation\/regenerate$/)[0].body as { brief: { questions: unknown[]; appearance: string } };
  expect(body.brief.questions).toEqual([]);
  expect(body.brief.appearance).toContain('lid closed');
});

it('人物需求展示全貌定义：规范全名、别名、稳定身份与按场变体', async () => {
  stub.add({ method: 'GET', pattern: /projects\/p1\/material-preparation$/, respond: () => jsonResponse({
    ...STATE,
    requirements: [{
      ...STATE.requirements[0],
      character_definition: {
        canonical_name: '罗兰·温布顿',
        aliases: ['程岩', '罗兰', '殿下'],
        identity: '现代绘图员程岩穿越为边陲镇王子罗兰·温布顿，黑短发、蓝眼。',
        variants: [{ section_id: 's1', appearance: '现代加班衬衫。' }, { section_id: 's2', appearance: '王子礼服。' }],
      },
    }],
  }) });
  render(<MaterialPreparationPanel projectId="p1" />);
  expect(await screen.findByText(/人物定义 · 罗兰·温布顿/)).toBeTruthy();
  expect(screen.getByText(/又称：程岩、罗兰、殿下/)).toBeTruthy();
  expect(screen.getByText(/现代绘图员程岩穿越为边陲镇王子/)).toBeTruthy();
  expect(screen.getByText(/按场外貌\/服装变体（2）/)).toBeTruthy();
});
