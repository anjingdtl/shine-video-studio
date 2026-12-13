import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it } from 'vitest';
import { MaterialsStagePage } from '../manual4/pages/MaterialsStagePage';
import { ScheduleProduceStagePage } from '../manual4/pages/ScheduleProduceStagePage';
import { Manual4App } from '../manual4/Manual4App';
import type { M4MaterialsState, M4Overview, M4ProductionState } from '../manual4/api/client';
import { StudioStub, jsonResponse } from './studioStub';

let stub: StudioStub;

const REQUIREMENT = {
  id: 'req-1', project_id: 'p1', storyboard_revision_id: 'sb-1', family: 'character',
  entity_name: '林知远', variant_name: '', canonical_key: '林知远', description: '长风衣。',
  shot_ids: ['shot-1'], status: 'pending', bound_asset_version_id: null, user_declined: false,
  bound_asset: null, candidates: [], reusable_assets: [],
};

const STATE: M4MaterialsState = {
  confirmed_revision: null, requirements: [REQUIREMENT], assets: [], shots: [],
  readiness: {} as M4MaterialsState['readiness'],
};

const LIBRARY_ITEM = {
  library_asset_id: 'la-1', library_version_id: 'lv-1', content_sha256: 'e'.repeat(64),
  media_kind: 'image', category: 'character', rights_id: 'r-1', rights_status: 'approved',
  filename: 'lin.png', title: '林知远 · 长风衣', project_authorized: true,
  media_url: '/api/v1/asset-center/versions/lv-1/media',
};

function routes() {
  return [
    { method: 'GET', pattern: /manual4\/projects\/p1\/materials\/requirements$/, respond: () => jsonResponse(STATE) },
    { method: 'GET', pattern: /manual4\/projects\/p1\/materials\/library/, respond: () => jsonResponse({ items: [LIBRARY_ITEM], total: 1 }) },
    { method: 'POST', pattern: /manual4\/projects\/p1\/materials\/library\/adopt$/, respond: () => jsonResponse({ asset: { id: 'lv-1' }, bound_shots: ['shot-1'], state: STATE }) },
  ];
}

beforeEach(() => { localStorage.clear(); stub = new StudioStub(routes()); });
afterEach(() => { stub.restore(); localStorage.clear(); });

it('四阶单卡「素材库选用」弹窗选素材并走既有采纳执行者', async () => {
  const user = userEvent.setup();
  render(<MaterialsStagePage
    overview={{ project: { id: 'p1' } } as unknown as M4Overview}
    onRefresh={async () => {}} onNextStage={() => {}} />);
  const pickBtn = await screen.findByRole('button', { name: /素材库选用/ });
  await user.click(pickBtn);
  const dialog = await screen.findByRole('dialog', { name: /从素材中心导入 · 林知远/ });
  expect(dialog).toBeInTheDocument();
  await user.click(await screen.findByRole('option', { name: /林知远 · 长风衣/ }));
  await waitFor(() => expect(stub.callsOf('POST', /materials\/library\/adopt$/)).toHaveLength(1));
  expect(stub.callsOf('POST', /materials\/library\/adopt$/)[0].body).toMatchObject({
    version_id: 'lv-1', requirement_id: 'req-1', family: 'character',
  });
});

it('四阶归并素材需求支持全选/单选与上下文批量跳过操作', async () => {
  const req2 = {
    ...REQUIREMENT,
    id: 'req-2',
    family: 'scene',
    entity_name: '雪山营地',
    canonical_key: '雪山营地',
  };
  const multiState: M4MaterialsState = {
    ...STATE,
    requirements: [REQUIREMENT, req2],
  };
  stub.restore();
  stub = new StudioStub([
    { method: 'GET', pattern: /manual4\/projects\/p1\/materials\/requirements$/, respond: () => jsonResponse(multiState) },
    { method: 'GET', pattern: /manual4\/projects\/p1\/materials\/library/, respond: () => jsonResponse({ items: [], total: 0 }) },
    {
      method: 'POST',
      pattern: /manual4\/projects\/p1\/materials\/batch$/,
      respond: () => jsonResponse({ action: 'decline', applied_ids: ['req-1', 'req-2'], skipped: [], errors: [], state: multiState }),
    },
  ]);

  const user = userEvent.setup();
  render(<MaterialsStagePage
    overview={{ project: { id: 'p1' } } as unknown as M4Overview}
    onRefresh={async () => {}} onNextStage={() => {}} />);

  const selectAll = await screen.findByLabelText('全选归并素材需求');
  await user.click(selectAll);
  expect(screen.getByText('已选 2 项')).toBeInTheDocument();

  await user.click(screen.getByRole('button', { name: '跳过所选' }));

  await waitFor(() => expect(stub.callsOf('POST', /materials\/batch$/)).toHaveLength(1));
  expect(stub.callsOf('POST', /materials\/batch$/)[0].body).toMatchObject({
    action: 'decline',
    requirement_ids: ['req-1', 'req-2'],
  });
});

it('四阶素材页支持一步到位一键 AI 生成待准备、已跳过折叠恢复、动态进度条、新增素材与 9+3+3 表头', async () => {
  const reqActive1 = {
    ...REQUIREMENT,
    id: 'req-a1',
    entity_name: '林知远',
    source_choice: '' as const,
    user_declined: false,
  };
  const reqActive2 = {
    ...REQUIREMENT,
    id: 'req-a2',
    family: 'scene',
    entity_name: '江南雨巷',
    canonical_key: '江南雨巷',
    source_choice: '' as const,
    user_declined: false,
  };
  const reqDeclined = {
    ...REQUIREMENT,
    id: 'req-d1',
    family: 'prop',
    entity_name: '旧油纸伞',
    canonical_key: '旧油纸伞',
    status: 'declined',
    source_choice: 'decline' as const,
    user_declined: true,
  };
  let currentState: M4MaterialsState = {
    confirmed_revision: { id: 'sb-1', revision: 1 },
    slot_limits: { image: 9, audio: 3, video: 3, total: 12 },
    requirements: [reqActive1, reqActive2, reqDeclined],
    assets: [],
    shots: [
      {
        id: 'shot-1',
        episode_id: 'ep-1',
        shot_no: 1,
        shot_code: 'ep01-s01',
        revision: 1,
        target_seconds: 5,
        summary: '开场',
        bindings: [],
        ref2va_ready: false,
      },
    ],
    readiness: {} as M4MaterialsState['readiness'],
  };

  stub.restore();
  stub = new StudioStub([
    { method: 'GET', pattern: /manual4\/projects\/p1\/materials\/requirements$/, respond: () => jsonResponse(currentState) },
    { method: 'GET', pattern: /manual4\/projects\/p1\/materials\/library/, respond: () => jsonResponse({ items: [], total: 0 }) },
    {
      method: 'POST',
      pattern: /manual4\/projects\/p1\/materials\/requirements$/,
      respond: (_url, init) => {
        const body = JSON.parse(String(init?.body ?? '{}')) as { family: string; entity_name: string; description?: string; shot_ids?: string[] };
        const added = {
          ...REQUIREMENT,
          id: 'req-new',
          family: body.family,
          entity_name: body.entity_name,
          canonical_key: body.entity_name,
          description: body.description ?? '',
          shot_ids: body.shot_ids ?? [],
          status: 'missing',
          user_declined: false,
        };
        currentState = { ...currentState, requirements: [...currentState.requirements, added] };
        return jsonResponse({ requirement_id: 'req-new', restored: false, state: currentState }, 201);
      },
    },
    {
      method: 'POST',
      pattern: /manual4\/projects\/p1\/materials\/batch$/,
      respond: (_url, init) => {
        const body = JSON.parse(String(init?.body ?? '{}')) as { action: string; requirement_ids: string[] };
        currentState = {
          ...currentState,
          requirements: currentState.requirements.map((r) =>
            body.requirement_ids.includes(r.id)
              ? {
                  ...r,
                  pending_task_id: `task-${r.id}`,
                  pending_task: { task_id: `task-${r.id}`, status: 'RUNNING', external_prompt_id: 'comfy-1' },
                }
              : r,
          ),
        };
        return jsonResponse({
          action: body.action,
          applied_ids: body.requirement_ids,
          skipped: [],
          errors: [],
          state: currentState,
        });
      },
    },
  ]);

  const user = userEvent.setup();
  render(
    <MaterialsStagePage
      overview={{ project: { id: 'p1' } } as unknown as M4Overview}
      onRefresh={async () => {}}
      onNextStage={() => {}}
    />,
  );

  // 逐镜 Ref2VA 表头展示 9 图 + 3 音频 + 3 视频，并明确列出本镜缺失的人物/场景/道具与画面摘要
  expect(await screen.findByText(/最多 9 图 \+ 3 音频 \+ 3 视频/)).toBeInTheDocument();
  expect(screen.getByText('开场')).toBeInTheDocument();
  expect(screen.getByText(/\[人物\] 林知远 · 待步骤2准备/)).toBeInTheDocument();
  expect(screen.getByText(/\[场景\] 江南雨巷 · 待步骤2准备/)).toBeInTheDocument();
  expect(screen.getByText(/缺参考图（待补：\[人物\]林知远、\[场景\]江南雨巷）/)).toBeInTheDocument();

  // 已跳过素材默认折叠在底部「已跳过」区，展开后可见
  const declinedRegion = screen.getByRole('region', { name: '已跳过' });
  expect(within(declinedRegion).queryByText(/旧油纸伞/)).toBeNull();
  await user.click(within(declinedRegion).getByRole('button', { name: /已跳过的素材（1 项）/ }));
  expect(within(declinedRegion).getByText(/旧油纸伞/)).toBeInTheDocument();

  // 不再需要逐卡改来源下拉：顶部「一键 AI 生成待准备」直接覆盖全部 2 项活跃待准备图片素材
  const startAiBtn = screen.getByRole('button', { name: /一键 AI 生成待准备（2 项）/ });
  expect(startAiBtn).toBeEnabled();
  await user.click(startAiBtn);

  await waitFor(() => expect(stub.callsOf('POST', /materials\/batch$/)).toHaveLength(1));
  expect(stub.callsOf('POST', /materials\/batch$/)[0].body).toMatchObject({
    action: 'generate',
    requirement_ids: ['req-a1', 'req-a2'],
  });

  // 动态进度条显示（总进度条 + 单卡进度条）
  const totalProgress = await screen.findByRole('progressbar', { name: '素材生成总进度' });
  expect(totalProgress).not.toHaveAttribute('aria-valuenow');
  expect(screen.getByRole('progressbar', { name: '林知远 素材生成进度' })).not.toHaveAttribute('aria-valuenow');
  expect(screen.getByRole('progressbar', { name: '江南雨巷 素材生成进度' })).not.toHaveAttribute('aria-valuenow');
  expect(screen.getByText('执行中 2 项')).toBeInTheDocument();

  // 阶段②直接「+ 新增素材」创建道具需求
  await user.click(screen.getByRole('button', { name: /新增素材/ }));
  const addDialog = await screen.findByRole('dialog', { name: '新增素材需求' });
  await user.selectOptions(within(addDialog).getByLabelText('新增素材分类'), 'prop');
  await user.type(within(addDialog).getByLabelText('新增素材名称'), '青铜灯笼');
  await user.type(within(addDialog).getByLabelText('新增素材视觉描述'), '暖黄微光雕花铜灯笼');
  await user.click(within(addDialog).getByRole('button', { name: '添加到素材清单' }));
  await waitFor(() => expect(stub.callsOf('POST', /materials\/requirements$/)).toHaveLength(1));
  expect(stub.callsOf('POST', /materials\/requirements$/)[0].body).toMatchObject({
    family: 'prop',
    entity_name: '青铜灯笼',
    description: '暖黄微光雕花铜灯笼',
    shot_ids: ['shot-1'],
  });
});

it('四阶素材页复用平台导演风格目录并持久化绑定', async () => {
  const styleOpt = {
    id: 'wong-kar-wai',
    name_zh: '王家卫风格',
    version: '1.0.0',
    summary_zh: '霓虹潮湿夜景与胶片颗粒色彩。',
    categories: ['live_action'],
    sha256: 'a'.repeat(64),
    source: 'builtin',
    technique_count: 6,
  };
  let styledState: M4MaterialsState = {
    ...STATE,
    director_style: null,
    available_director_styles: [styleOpt],
  };
  stub.restore();
  stub = new StudioStub([
    { method: 'GET', pattern: /manual4\/projects\/p1\/materials\/requirements$/, respond: () => jsonResponse(styledState) },
    { method: 'GET', pattern: /manual4\/projects\/p1\/materials\/library/, respond: () => jsonResponse({ items: [], total: 0 }) },
    {
      method: 'PUT',
      pattern: /manual4\/projects\/p1\/director-style$/,
      respond: (_url, init) => {
        const body = JSON.parse(String(init?.body ?? '{}')) as { profile_id: string | null; strength?: string };
        styledState = {
          ...styledState,
          director_style: body.profile_id
            ? {
                profile_id: body.profile_id,
                profile_version: '1.0.0',
                strength: body.strength ?? 'balanced',
                resolution_sha256: 'b'.repeat(64),
                name_zh: '王家卫风格',
                summary_zh: styleOpt.summary_zh,
              }
            : null,
        };
        return jsonResponse({ director_style: styledState.director_style, state: styledState });
      },
    },
  ]);

  const user = userEvent.setup();
  const view = render(
    <MaterialsStagePage
      overview={{ project: { id: 'p1' } } as unknown as M4Overview}
      onRefresh={async () => {}}
      onNextStage={() => {}}
    />,
  );

  const styleSelect = await screen.findByLabelText('选择导演风格');
  await user.selectOptions(styleSelect, 'wong-kar-wai');
  await user.selectOptions(screen.getByLabelText('导演风格强度'), 'strong');
  await user.selectOptions(screen.getByLabelText('选择影片类型'), 'animation');
  // App 的轮询更新会替换回调；不能因此重新载入旧值，覆盖尚未提交的三个选择。
  view.rerender(<MaterialsStagePage
    overview={{ project: { id: 'p1' } } as unknown as M4Overview}
    onRefresh={async () => {}} onNextStage={() => {}} onMessage={() => {}} />);
  await waitFor(() => expect(screen.getByLabelText('选择影片类型')).toHaveValue('animation'));
  expect(screen.getByLabelText('选择导演风格')).toHaveValue('wong-kar-wai');
  expect(screen.getByLabelText('导演风格强度')).toHaveValue('strong');
  expect(stub.callsOf('GET', /materials\/requirements$/)).toHaveLength(1);
  await user.click(screen.getByRole('button', { name: '应用导演风格' }));

  await waitFor(() => expect(stub.callsOf('PUT', /manual4\/projects\/p1\/director-style$/)).toHaveLength(1));
  expect(stub.callsOf('PUT', /manual4\/projects\/p1\/director-style$/)[0].body).toMatchObject({
    profile_id: 'wong-kar-wai',
    strength: 'strong',
    film_type: 'animation',
  });
  expect(await screen.findByText(/当前生效：王家卫风格（强烈）/)).toBeInTheDocument();
});

it('四阶排片生产支持一键批量冻结已输入提示词的镜头', async () => {
  const prodState: M4ProductionState = {
    confirmed_revision: { id: 'sb-1', revision: 1 },
    episodes: [
      {
        id: 'ep-1',
        episode_no: 1,
        episode_code: 'ep01',
        title: '大漠迷窟',
        planned_total_seconds: 16,
        shots: [
          {
            id: 'shot-1',
            episode_id: 'ep-1',
            shot_no: 1,
            shot_code: 'ep01-s01',
            revision: 1,
            target_seconds: 8,
            summary: '广角镜头',
            dialogue: [],
            aspect_ratio: '16:9',
            continuity_mode: 'cut',
            reference_manifest: [],
            frozen_prompt: null,
            draft_prompt: {
              id: 'p1', shot_id: 'shot-1', revision: 1, status: 'DRAFT',
              prompt_text: 'Shot 1 prompt', prompt_sha256: 'a'.repeat(64),
              shot_revision: 1, target_seconds: 8, generation_mode: 'Ref2VA',
              reference_manifest: [], reference_manifest_sha256: 'b'.repeat(64),
              warnings: [], frozen_by: null, frozen_at: null, invalidated_reason: null, updated_at: '',
            },
            active_prompt: {
              id: 'p1', shot_id: 'shot-1', revision: 1, status: 'DRAFT',
              prompt_text: 'Shot 1 prompt', prompt_sha256: 'a'.repeat(64),
              shot_revision: 1, target_seconds: 8, generation_mode: 'Ref2VA',
              reference_manifest: [], reference_manifest_sha256: 'b'.repeat(64),
              warnings: [], frozen_by: null, frozen_at: null, invalidated_reason: null, updated_at: '',
            },
            prompt_valid_for_run: false,
            prompt_invalid_reason: 'M4_PROMPT_NOT_FROZEN',
            latest_job: null,
          },
          {
            id: 'shot-2',
            episode_id: 'ep-1',
            shot_no: 2,
            shot_code: 'ep01-s02',
            revision: 1,
            target_seconds: 8,
            summary: '特写镜头',
            dialogue: [],
            aspect_ratio: '16:9',
            continuity_mode: 'cut',
            reference_manifest: [],
            frozen_prompt: null,
            draft_prompt: null,
            active_prompt: null,
            prompt_valid_for_run: false,
            prompt_invalid_reason: 'M4_PROMPT_NOT_FROZEN',
            latest_job: null,
          },
        ],
      },
    ],
    runs: [],
    options: { variants: [], accelerators: [], frames: [] },
    readiness: {} as M4Overview['readiness'],
  };
  stub.restore();
  stub = new StudioStub([
    { method: 'GET', pattern: /manual4\/projects\/p1\/production\/state$/, respond: () => jsonResponse(prodState) },
    {
      method: 'POST',
      pattern: /manual4\/projects\/p1\/prompts\/batch-freeze$/,
      respond: () => jsonResponse({ frozen_shot_ids: ['shot-1', 'shot-2'], skipped: [], errors: [], state: prodState }),
    },
  ]);

  const user = userEvent.setup();
  render(
    <ScheduleProduceStagePage
      overview={{ project: { id: 'p1' }, worker_online: true, gpu: { busy: false } } as unknown as M4Overview}
      onRefresh={async () => {}}
      onNextStage={() => {}}
    />,
  );

  // Initially only shot-1 has saved draft prompt (1 shot)
  const batchBtn = await screen.findByRole('button', { name: /批量冻结已输入提示词（1 镜）/ });
  expect(batchBtn).toBeEnabled();

  // Typing into shot-2 textarea updates target count to 2 shots
  const textareas = screen.getAllByPlaceholderText(/填写这一镜提交给 MiniMax-H3/);
  await user.type(textareas[1], 'Shot 2 entered prompt');
  const batchBtn2 = screen.getByRole('button', { name: /批量冻结已输入提示词（2 镜）/ });
  await user.click(batchBtn2);

  await waitFor(() => expect(stub.callsOf('POST', /prompts\/batch-freeze$/)).toHaveLength(1));
  expect(stub.callsOf('POST', /prompts\/batch-freeze$/)[0].body).toMatchObject({
    items: [
      { shot_id: 'shot-1', prompt_text: 'Shot 1 prompt' },
      { shot_id: 'shot-2', prompt_text: 'Shot 2 entered prompt' },
    ],
  });
});

it('四阶按集排片选择第一集时隐藏第二集未冻结阻滞，且首集通过即可进成片阶段', async () => {
  const prodState: M4ProductionState = {
    confirmed_revision: { id: 'sb-1', revision: 1 },
    episodes: [
      {
        id: 'ep-1',
        episode_no: 1,
        episode_code: 'ep01',
        title: '大漠迷窟',
        planned_total_seconds: 8,
        shots: [
          {
            id: 'shot-1', episode_id: 'ep-1', shot_no: 1, shot_code: 'ep01-s01',
            revision: 1, target_seconds: 8, summary: '第1集镜头', dialogue: [],
            aspect_ratio: '16:9', continuity_mode: 'cut', reference_manifest: [],
            frozen_prompt: null, draft_prompt: null, active_prompt: null,
            prompt_valid_for_run: true, prompt_invalid_reason: null,
            latest_job: {
              id: 'j1', run_id: 'r1', episode_id: 'ep-1', shot_id: 'shot-1',
              shot_revision: 1, ordinal: 0, status: 'PASSED', attempt_count: 1,
              target_seconds: 8, continuity_mode: 'cut', provider: 'mock',
              output_sha256: 'a'.repeat(64), output_bytes: 100,
              measured_duration_s: 8, measured_width: 672, measured_height: 384, measured_fps: 24,
              qc_result: {}, failure_code: null, failure_detail: '', media_url: null,
            },
          },
        ],
      },
      {
        id: 'ep-2',
        episode_no: 2,
        episode_code: 'ep02',
        title: '幽冥玄棺',
        planned_total_seconds: 8,
        shots: [
          {
            id: 'shot-2', episode_id: 'ep-2', shot_no: 1, shot_code: 'ep02-s01',
            revision: 1, target_seconds: 8, summary: '第2集镜头', dialogue: [],
            aspect_ratio: '16:9', continuity_mode: 'cut', reference_manifest: [],
            frozen_prompt: null, draft_prompt: null, active_prompt: null,
            prompt_valid_for_run: false, prompt_invalid_reason: 'M4_PROMPT_NOT_FROZEN',
            latest_job: null,
          },
        ],
      },
    ],
    runs: [],
    options: { variants: [], accelerators: [], frames: [] },
    readiness: { can_assemble_delivery: true } as M4Overview['readiness'],
  };
  stub.restore();
  stub = new StudioStub([
    { method: 'GET', pattern: /manual4\/projects\/p1\/production\/state$/, respond: () => jsonResponse(prodState) },
  ]);

  const user = userEvent.setup();
  const stage = {
    key: 'production' as const,
    title: '③ 排片生产',
    done: false,
    status: 'active' as const,
    blocker_count: 1,
    blockers: [
      {
        code: 'M4_SHOT_PROMPT_NOT_FROZEN',
        stage: 'production' as const,
        episode_id: 'ep-2',
        episode_code: 'ep02',
        shot_id: 'shot-2',
        shot_code: 'ep02-s01',
        message: '镜头 ep02-s01 尚未冻结有效的当前版本 H3 提示词。',
      },
    ],
    facts: { prompts_frozen: 1, shots_total: 2 },
  };
  render(
    <ScheduleProduceStagePage
      overview={{ project: { id: 'p1' }, worker_online: true, gpu: { busy: false } } as unknown as M4Overview}
      stage={stage}
      onRefresh={async () => {}}
      onNextStage={() => {}}
    />,
  );

  // Switch to 按集排片 -> defaults to ep01, so ep02 blocker is hidden and ep01 shows ready
  await user.selectOptions(await screen.findByLabelText(/排片范围/), 'episode');
  expect(screen.queryByText(/ep02-s01 尚未冻结/)).not.toBeInTheDocument();
  expect(screen.getByText('ep01 已就绪可开拍')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '下一步：产出成片' })).toBeEnabled();
});

it('四阶已完成镜头显示拍摄耗时并支持打开所在文件夹', async () => {
  const prodState: M4ProductionState = {
    confirmed_revision: { id: 'sb-1', revision: 1 },
    episodes: [
      {
        id: 'ep-1',
        episode_no: 1,
        episode_code: 'ep01',
        title: '大漠迷窟',
        planned_total_seconds: 8,
        shots: [
          {
            id: 'shot-1', episode_id: 'ep-1', shot_no: 1, shot_code: 'ep01-s01',
            revision: 1, target_seconds: 8, summary: '沙丘全景', dialogue: [],
            aspect_ratio: '16:9', continuity_mode: 'cut', reference_manifest: [],
            frozen_prompt: null, draft_prompt: null, active_prompt: null,
            prompt_valid_for_run: true, prompt_invalid_reason: null,
            latest_job: {
              id: 'j1', run_id: 'r1', episode_id: 'ep-1', shot_id: 'shot-1',
              shot_revision: 1, ordinal: 0, status: 'PASSED', attempt_count: 1,
              target_seconds: 8, continuity_mode: 'cut', provider: 'comfyui',
              output_sha256: 'a'.repeat(64), output_bytes: 100,
              measured_duration_s: 8, measured_width: 2016, measured_height: 1152, measured_fps: 24,
              qc_result: {}, failure_code: null, failure_detail: '',
              elapsed_seconds: 125,
              media_url: '/api/v1/manual4/projects/p1/jobs/j1/media',
            },
          },
        ],
      },
    ],
    runs: [],
    options: { variants: [], accelerators: [], frames: [] },
    readiness: {} as M4Overview['readiness'],
  };
  stub.restore();
  stub = new StudioStub([
    { method: 'GET', pattern: /manual4\/projects\/p1\/production\/state$/, respond: () => jsonResponse(prodState) },
    { method: 'POST', pattern: /manual4\/projects\/p1\/jobs\/j1\/open-folder$/, respond: () => jsonResponse({ folder: 'F:/renders', file: 'F:/renders/ep01-s01.mp4' }) },
  ]);

  const user = userEvent.setup();
  render(
    <ScheduleProduceStagePage
      overview={{ project: { id: 'p1' }, worker_online: true, gpu: { busy: false } } as unknown as M4Overview}
      onRefresh={async () => {}}
      onNextStage={() => {}}
    />,
  );

  expect(await screen.findByText(/拍摄耗时 2分5秒（125秒）/)).toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: /打开所在文件夹/ }));
  await waitFor(() => expect(stub.callsOf('POST', /jobs\/j1\/open-folder$/)).toHaveLength(1));
});

it('四阶开拍后全局顶部显示动态进度条与当前执行阶段', async () => {
  const overviewWithProgress: M4Overview = {
    project: {
      id: 'p1', title: '手搓1122', description: '', language: 'Chinese',
      max_shot_seconds: 15, workflow_kind: 'manual4', created_at: '2026-11-22T00:00:00Z',
    },
    readiness: {
      project_id: 'p1',
      workflow_kind: 'manual4',
      next_stage: 'production',
      all_done: false,
      stages: [
        { key: 'storyboard', title: '① 人工分镜书', done: true, status: 'done', blocker_count: 0, blockers: [], facts: {} },
        { key: 'materials', title: '② 素材生成', done: true, status: 'done', blocker_count: 0, blockers: [], facts: {} },
        { key: 'production', title: '③ 排片生产', done: false, status: 'active', blocker_count: 0, blockers: [], facts: {} },
        { key: 'delivery', title: '④ 产出成片', done: false, status: 'pending', blocker_count: 0, blockers: [], facts: {} },
      ],
      can_confirm_storyboard: true,
      can_start_production: true,
      can_assemble_delivery: false,
      summary: {},
    },
    worker_online: true,
    gpu: { busy: true, active_leases: [], reconcile_required: [] },
    production_progress: {
      run_id: 'run-1',
      status: 'RUNNING',
      created_at: '2026-12-07T00:00:00Z',
      updated_at: '2026-12-07T00:00:10Z',
      scope_kind: 'episode',
      provider: 'comfyui',
      phase: 'RENDERING',
      phase_label: 'H3 正在渲染视频',
      is_working: true,
      progress_pct: 32,
      total_jobs: 8,
      passed_jobs: 2,
      failed_jobs: 0,
      needs_review_jobs: 0,
      queued_jobs: 5,
      current_shot_no: 3,
      active_job: { id: 'j3', shot_id: 's3', shot_code: 'ep01-s03', status: 'RUNNING', ordinal: 2 },
    },
    recent_events: [],
  };
  stub.restore();
  stub = new StudioStub([
    { method: 'GET', pattern: /manual4\/system\/status$/, respond: () => jsonResponse({ line: 'manual4', runtime_version: '2.0', schema_version: '1', environment: { capabilities: {} } }) },
    { method: 'GET', pattern: /manual4\/projects\/p1\/overview$/, respond: () => jsonResponse(overviewWithProgress) },
    { method: 'GET', pattern: /manual4\/projects\/p1\/production\/state$/, respond: () => jsonResponse({ confirmed_revision: null, episodes: [], runs: [], options: { variants: [], accelerators: [], frames: [] }, readiness: overviewWithProgress.readiness }) },
  ]);

  render(<Manual4App projectId="p1" initialStage="production" onBackToProjects={() => {}} />);
  const bar = await screen.findByRole('progressbar', { name: '四阶视频生产进度' });
  expect(screen.getByLabelText('运行耗时（含排队）')).toBeInTheDocument();
  expect(bar).toHaveAttribute('aria-valuenow', '32');
  expect(screen.getByText('H3 正在渲染视频')).toBeInTheDocument();
  expect(screen.getByText(/正在生成第 3 \/ 8 镜（ep01-s03）/)).toBeInTheDocument();
  expect(screen.getByText('3. H3 渲染')).toHaveClass('active');
});

it('四阶排片参数在切换页面后保留快照，且无本地缓存时从最近执行快照恢复', async () => {
  const prodState: M4ProductionState = {
    confirmed_revision: { id: 'sb-1', revision: 1 },
    episodes: [
      { id: 'ep-1', episode_no: 1, episode_code: 'ep01', title: '大漠迷窟', planned_total_seconds: 8, shots: [] },
      { id: 'ep-2', episode_no: 2, episode_code: 'ep02', title: '幽冥玄棺', planned_total_seconds: 8, shots: [] },
    ],
    runs: [
      {
        id: 'run-1',
        project_id: 'p1',
        execution_snapshot_id: 'snap-1',
        scope_kind: 'episode',
        scope_target_ids: ['ep-2'],
        provider: 'comfyui',
        config: {
          variant_id: 'h3-ref2va-int8-convrot',
          accelerator_id: 'pdd8',
          resolution_scale: 1.0,
          second_pass: { enabled: true, denoise: 0.25, latent_scale: 1.0, nfe: '8' },
          upscale: { enabled: true, engine: 'relayvsr', variant: 'x2', quality_preset: 'balanced' },
          seed: 123,
        },
        status: 'COMPLETED',
        worker_id: null,
        error_code: null,
        error_detail: '',
        jobs: [],
        created_at: '2026-11-22T00:00:00Z',
      },
    ],
    options: {
      variants: [{ variant_id: 'h3-ref2va-int8-convrot', label: 'H3 Ref2VA INT8 ConvRot', verified: true, accelerators: ['pdd8', 'native20'] }],
      accelerators: [
        { id: 'pdd8', steps: 8, requires_pdd: true, label: 'PDD 8 步', verified: true },
        { id: 'native20', steps: 20, requires_pdd: false, label: '原生 20 步', verified: true },
      ],
      second_pass: { supported: true },
      upscale: [{ engine: 'relayvsr', variant: 'x2', enabled: true, status: 'READY', blockers: [] }],
      frames: [
        { orientation: 'landscape', aspect_ratio: '16:9', scale: 0.5, width: 672, height: 384 },
        { orientation: 'landscape', aspect_ratio: '16:9', scale: 1.0, width: 1344, height: 768 },
      ],
    },
    readiness: {} as M4Overview['readiness'],
  };
  stub.restore();
  stub = new StudioStub([
    { method: 'GET', pattern: /manual4\/projects\/p1\/production\/state$/, respond: () => jsonResponse(prodState) },
  ]);

  // 1) With empty localStorage, seeds from latest backend execution snapshot runs[0].config
  const user = userEvent.setup();
  const first = render(
    <ScheduleProduceStagePage
      overview={{ project: { id: 'p1' }, worker_online: true, gpu: { busy: false } } as unknown as M4Overview}
      onRefresh={async () => {}}
      onNextStage={() => {}}
    />,
  );
  await waitFor(() => expect(screen.getByLabelText(/排片范围/)).toHaveValue('episode'));
  expect(screen.getByLabelText(/选择分集/)).toHaveValue('ep-2');
  expect(screen.getByLabelText(/Ref2VA 采样/)).toHaveValue('pdd8');
  expect(screen.getByLabelText(/分辨率档位/)).toHaveValue('1');
  expect(screen.getByLabelText(/随机种子/)).toHaveValue(123);
  expect(screen.getByLabelText(/二次精修/)).toHaveValue('h3-tail-refine-v1');
  expect(screen.getByLabelText(/RelayVSR 2 倍超分/)).toBeChecked();
  expect(screen.queryByLabelText(/放大倍率/)).not.toBeInTheDocument();

  // 2) User changes to ep-1 + seed 888, unmounts (simulating tab switch), and remounts -> preserved!
  await user.selectOptions(screen.getByLabelText(/选择分集/), 'ep-1');
  const seedInput = screen.getByLabelText(/随机种子/);
  await user.clear(seedInput);
  await user.type(seedInput, '888');
  first.unmount();

  render(
    <ScheduleProduceStagePage
      overview={{ project: { id: 'p1' }, worker_online: true, gpu: { busy: false } } as unknown as M4Overview}
      onRefresh={async () => {}}
      onNextStage={() => {}}
    />,
  );
  expect(await screen.findByLabelText(/选择分集/)).toHaveValue('ep-1');
  expect(screen.getByLabelText(/随机种子/)).toHaveValue(888);
  expect(screen.getByLabelText(/Ref2VA 采样/)).toHaveValue('pdd8');
  expect(screen.getByLabelText(/分辨率档位/)).toHaveValue('1');
  expect(screen.getByLabelText(/二次精修/)).toHaveValue('h3-tail-refine-v1');
  expect(screen.getByLabelText(/RelayVSR 2 倍超分/)).toBeChecked();
});

it('远程分镜解析默认发送辅助解析参数与文本授权，排片批次保留原对账入口', async () => {
  let importCalls = 0;
  let importForm: FormData | null = null;
  stub.restore();
  stub = new StudioStub([
    {
      method: 'GET',
      pattern: /manual4\/projects\/p1\/storyboard\/draft$/,
      respond: () =>
        jsonResponse({
          draft: {
            revision_id: null,
            revision: 0,
            status: 'EMPTY',
            source_sha256: '',
            summary_sha256: '',
            max_shot_seconds: 15,
            payload: { episodes: [], ambiguities: [], extractor: 'manual' },
            confirmed_at: null,
          },
          confirmed: null,
          source_documents: [],
          confirmed_episodes: [],
          confirmed_shots: [],
        }),
    },
    {
      method: 'GET',
      pattern: /manual4\/projects\/p1\/llm-options$/,
      respond: () =>
        jsonResponse([
          { id: 'llm-remote', name: 'DeepSeek', provider: 'deepseek', model: 'deepseek-chat', base_url: 'https://api.deepseek.com', is_local: false },
        ]),
    },
    {
      method: 'POST',
      pattern: /manual4\/projects\/p1\/storyboard\/import$/,
      respond: (_url, init) => {
        importCalls += 1;
        importForm = init?.body as FormData;
        return jsonResponse({ draft: {
          revision: 1, status: 'DRAFT', source_sha256: '',
          payload: { episodes: [], ambiguities: [], extractor: 'llm_assisted' },
        } });
      },
    },
  ]);

  const user = userEvent.setup();
  const { StoryboardStagePage } = await import('../manual4/pages/StoryboardStagePage');
  const sbView = render(
    <StoryboardStagePage
      overview={{ project: { id: 'p1', max_shot_seconds: 15 } } as unknown as M4Overview}
      onRefresh={async () => {}}
      onNextStage={() => {}}
    />,
  );
  await user.type(await screen.findByLabelText('粘贴分镜文本'), '第1集 第1镜 沙丘');
  expect(screen.queryByLabelText('使用辅助模型解析非结构化文本')).toBeNull();
  expect(screen.getByRole('button', { name: '解析粘贴文本' })).toBeEnabled();
  await user.click(screen.getByRole('button', { name: '解析粘贴文本' }));
  await waitFor(() => expect(importCalls).toBe(1));
  expect(importForm!.get('use_llm')).toBe('true');
  expect(importForm!.get('remote_consent')).toBe('true');
  expect(importForm!.get('llm_profile_id')).toBe('llm-remote');
  sbView.unmount();

  const prodState: M4ProductionState = {
    confirmed_revision: { id: 'sb-1', revision: 1 },
    episodes: [
      {
        id: 'ep-1',
        episode_no: 1,
        episode_code: 'ep01',
        title: '水乡雨夜',
        planned_total_seconds: 15,
        shots: [
          {
            id: 'shot-1', episode_id: 'ep-1', shot_no: 1, shot_code: 'ep01-s01',
            revision: 1, target_seconds: 15, summary: 'Water-Town Gaze', dialogue: [],
            aspect_ratio: '16:9', continuity_mode: 'cut', reference_manifest: [],
            frozen_prompt: null, draft_prompt: null, active_prompt: null,
            prompt_valid_for_run: true, prompt_invalid_reason: null,
            latest_job: null,
          },
        ],
      },
    ],
    runs: [
      {
        id: 'run-review-1',
        project_id: 'p1',
        execution_snapshot_id: 'snap-1',
        scope_kind: 'project',
        provider: 'comfyui',
        status: 'NEEDS_REVIEW',
        worker_id: null,
        error_code: null,
        error_detail: '',
        jobs: [
          {
            id: 'job-review-1',
            run_id: 'run-review-1',
            episode_id: 'ep-1',
            shot_id: 'shot-1',
            shot_revision: 1,
            ordinal: 0,
            status: 'NEEDS_REVIEW',
            attempt_count: 1,
            target_seconds: 15,
            continuity_mode: 'cut',
            provider: 'comfyui',
            output_sha256: '',
            output_bytes: 0,
            measured_duration_s: null,
            measured_width: null,
            measured_height: null,
            measured_fps: null,
            qc_result: {},
            failure_code: 'M4_COMFY_SUBMISSION_OUTCOME_UNKNOWN',
            failure_detail: 'ComfyUI 轮询超时，需要核对队列与历史。',
            media_url: null,
            attempts: [{ id: 'att-1', attempt_no: 1, status: 'NEEDS_REVIEW', prompt_id: 'eb4230d0-test', created_at: '2026-11-22T06:00:00Z' }],
          },
        ],
        created_at: '2026-11-22T06:00:00Z',
      },
    ],
    options: { variants: [], accelerators: [], frames: [] },
    readiness: {} as M4Overview['readiness'],
  };
  stub.restore();
  stub = new StudioStub([
    { method: 'GET', pattern: /manual4\/projects\/p1\/production\/state$/, respond: () => jsonResponse(prodState) },
  ]);
  render(
    <ScheduleProduceStagePage
      overview={{ project: { id: 'p1' }, worker_online: true, gpu: { busy: false } } as unknown as M4Overview}
      onRefresh={async () => {}}
      onNextStage={() => {}}
    />,
  );
  expect(await screen.findByText(/prompt_id=eb4230d0-test/)).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '人工对账重排' })).toBeEnabled();
  expect(screen.getByRole('button', { name: '确认失败' })).toBeEnabled();
});

it('四阶排片重拍前提示用户是否需要调整提示词，产出成片允许设置字幕字号', async () => {
  let retakeCalls = 0;
  let freezeCalls = 0;
  let assemblePayload: Record<string, unknown> | null = null;

  const baseShot = {
    id: 'shot-1',
    episode_id: 'ep-1',
    shot_no: 1,
    shot_code: 'ep01-s01',
    revision: 1,
    target_seconds: 5,
    summary: '林晚撑伞走入雨巷',
    dialogue: [],
    aspect_ratio: '16:9',
    continuity_mode: 'cut',
    reference_manifest: [
      {
        asset_version_id: 'av-1',
        h3_label: '<Subject 1>',
        role_label: '林晚',
        use_as: 'image',
        media_url: '/api/v1/manual4/projects/p1/assets/av-1/media',
        sha256: 'c'.repeat(64),
      },
    ],
    frozen_prompt: {
      id: 'pr-1',
      shot_id: 'shot-1',
      revision: 1,
      status: 'FROZEN',
      prompt_text: 'subject_definitions:\n<Subject 1>: 林晚',
      prompt_sha256: 'a'.repeat(64),
      shot_revision: 1,
      target_seconds: 5,
      generation_mode: 'Ref2VA',
      reference_manifest: [],
      reference_manifest_sha256: 'b'.repeat(64),
      warnings: [],
      frozen_by: 'local-user',
      frozen_at: '2026-11-22T06:00:00Z',
      invalidated_reason: null,
      updated_at: '2026-11-22T06:00:00Z',
    },
    draft_prompt: null,
    active_prompt: {
      id: 'pr-1',
      shot_id: 'shot-1',
      revision: 1,
      status: 'FROZEN',
      prompt_text: 'subject_definitions:\n<Subject 1>: 林晚',
      prompt_sha256: 'a'.repeat(64),
      shot_revision: 1,
      target_seconds: 5,
      generation_mode: 'Ref2VA',
      reference_manifest: [],
      reference_manifest_sha256: 'b'.repeat(64),
      warnings: [],
      frozen_by: 'local-user',
      frozen_at: '2026-11-22T06:00:00Z',
      invalidated_reason: null,
      updated_at: '2026-11-22T06:00:00Z',
    },
    prompt_valid_for_run: true,
    prompt_invalid_reason: null,
    latest_job: {
      id: 'job-1',
      run_id: 'run-1',
      episode_id: 'ep-1',
      shot_id: 'shot-1',
      shot_revision: 1,
      ordinal: 0,
      status: 'PASSED',
      attempt_count: 1,
      target_seconds: 5,
      continuity_mode: 'cut',
      provider: 'comfyui',
      output_sha256: 'd'.repeat(64),
      output_bytes: 1024,
      measured_duration_s: 5,
      measured_width: 672,
      measured_height: 384,
      measured_fps: 24,
      qc_result: {},
      failure_code: null,
      failure_detail: '',
      media_url: null,
    },
  };

  const prodState = {
    confirmed_revision: { id: 'sb-1', revision: 1 },
    episodes: [
      { id: 'ep-1', episode_no: 1, episode_code: 'ep01', title: '雨巷', planned_total_seconds: 5, shots: [baseShot] },
    ],
    runs: [],
    options: { variants: [], accelerators: [], frames: [] },
    readiness: {} as M4Overview['readiness'],
  };

  const delivState = {
    confirmed_revision: { id: 'sb-1', revision: 1 },
    episodes: [
      {
        id: 'ep-1',
        episode_no: 1,
        episode_code: 'ep01',
        title: '雨巷',
        ready_to_assemble: true,
        shots: [
          {
            shot_id: 'shot-1',
            shot_code: 'ep01-s01',
            target_seconds: 5,
            passed_jobs: [
              { id: 'job-1', output_sha256: 'd'.repeat(64), measured_duration_s: 5, provider: 'comfyui', created_at: '2026-11-22T06:00:00Z' },
            ],
          },
        ],
        deliveries: [],
      },
    ],
    deliveries: [],
    readiness: {} as M4Overview['readiness'],
  };

  stub = new StudioStub([
    { method: 'GET', pattern: /manual4\/projects\/p1\/production\/state$/, respond: () => jsonResponse(prodState) },
    {
      method: 'POST',
      pattern: /manual4\/projects\/p1\/shots\/shot-1\/prompt\/freeze$/,
      respond: () => {
        freezeCalls += 1;
        return jsonResponse({ prompt: baseShot.frozen_prompt, state: prodState });
      },
    },
    {
      method: 'POST',
      pattern: /manual4\/projects\/p1\/shots\/shot-1\/retake$/,
      respond: () => {
        retakeCalls += 1;
        const run = { id: 'retake-run-1', status: 'PENDING', jobs: [], config: {} };
        return jsonResponse({ run, state: { ...prodState, runs: [run] } }, 201);
      },
    },
    { method: 'GET', pattern: /manual4\/projects\/p1\/delivery\/state$/, respond: () => jsonResponse(delivState) },
    {
      method: 'POST',
      pattern: /manual4\/projects\/p1\/episodes\/ep-1\/deliveries\/assemble$/,
      respond: (_url, init) => {
        assemblePayload = JSON.parse(String(init?.body ?? '{}'));
        return jsonResponse({
          delivery: {
            id: 'deliv-1',
            project_id: 'p1',
            run_id: 'run-1',
            episode_id: 'ep-1',
            version: 1,
            status: 'DELIVERED',
            sha256: 'e'.repeat(64),
            byte_size: 2048,
            duration_s: 5,
            width: 672,
            height: 384,
            fps: 24,
            is_mock: false,
            has_subtitles: true,
            media_url: null,
            subtitle_url: null,
            acceptance: null,
            created_at: '2026-11-22T06:00:00Z',
          },
          state: delivState,
        }, 201);
      },
    },
  ]);

  const user = userEvent.setup();
  const prodView = render(
    <ScheduleProduceStagePage
      overview={{ project: { id: 'p1' }, worker_online: true, gpu: { busy: false } } as unknown as M4Overview}
      onRefresh={async () => {}}
      onNextStage={() => {}}
    />,
  );

  // Clicking retake on a previously shot item MUST prompt before calling /retake
  await user.click(await screen.findByRole('button', { name: '单镜开拍 / 重拍' }));
  expect(retakeCalls).toBe(0);
  const dialog = await screen.findByRole('alertdialog', { name: '重拍 ep01-s01 提示词确认' });
  expect(dialog).toHaveTextContent('是否需要调整提示词');

  // Choosing "去调整提示词" closes dialog and focuses prompt textarea without submitting
  await user.click(screen.getByRole('button', { name: '去调整提示词' }));
  expect(retakeCalls).toBe(0);
  const textarea = screen.getByPlaceholderText(/填写这一镜提交给 MiniMax-H3/);
  expect(document.activeElement).toBe(textarea);

  // Edit prompt and click retake -> offers "冻结修改并重拍"
  await user.type(textarea, '\nClose-up shot.');
  await user.click(screen.getByRole('button', { name: '单镜开拍 / 重拍' }));
  await user.click(await screen.findByRole('button', { name: '冻结修改并重拍' }));
  expect(freezeCalls).toBe(1);
  expect(retakeCalls).toBe(1);
  // 复用原批次事实；一旦服务端已接单，不再提供会被其拒绝的单镜操作。
  const activeRetake = screen.getByRole('button', { name: '单镜开拍 / 重拍' });
  expect(activeRetake).toBeDisabled();
  expect(activeRetake).toHaveAttribute('title', expect.stringContaining('已有进行中的排片'));
  await user.click(activeRetake);
  expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
  expect(retakeCalls).toBe(1);
  prodView.unmount();

  const { DeliveryStagePage } = await import('../manual4/pages/DeliveryStagePage');
  render(
    <DeliveryStagePage
      overview={{ project: { id: 'p1' }, worker_online: true, gpu: { busy: false } } as unknown as M4Overview}
      onRefresh={async () => {}}
    />,
  );
  const includeSubCb = (await screen.findByLabelText('生成外挂 SRT 字幕')) as HTMLInputElement;
  expect(includeSubCb.checked).toBe(false);
  const fontInput = await screen.findByLabelText(/字幕字号/);
  expect(fontInput).toBeDisabled();
  await user.click(includeSubCb);
  expect(fontInput).toHaveValue(40);
  await user.click(screen.getByLabelText('烧录字幕进画面'));
  await user.clear(fontInput);
  await user.type(fontInput, '56');
  await user.click(screen.getByRole('button', { name: '合成当前集成片' }));
  expect(assemblePayload).toMatchObject({
    include_subtitles: true,
    burn_subtitles: true,
    subtitle_font_size: 56,
  });
});

it('Manual4App 在无 initialStage 时仅首次自动落到推荐阶段，手动切换页签及刷新后不再跳回', async () => {
  const completedOverview: M4Overview = {
    project: {
      id: 'p-done',
      title: '已完结四阶',
      description: '',
      language: 'zh',
      max_shot_seconds: 8,
      workflow_kind: 'manual4',
      created_at: '2026-11-25T00:00:00Z',
    },
    worker_online: true,
    gpu: { busy: false, active_leases: [], reconcile_required: [] },
    readiness: {
      project_id: 'p-done',
      workflow_kind: 'manual4',
      all_done: true,
      next_stage: 'delivery',
      can_confirm_storyboard: true,
      can_start_production: true,
      can_assemble_delivery: true,
      summary: {},
      stages: [
        { key: 'storyboard', title: '① 人工分镜书', done: true, status: 'done', blocker_count: 0, blockers: [], facts: {} },
        { key: 'materials', title: '② 素材生成', done: true, status: 'done', blocker_count: 0, blockers: [], facts: {} },
        { key: 'production', title: '③ 排片生产', done: true, status: 'done', blocker_count: 0, blockers: [], facts: {} },
        { key: 'delivery', title: '④ 产出成片', done: true, status: 'done', blocker_count: 0, blockers: [], facts: {} },
      ],
    },
    production_progress: null,
    recent_events: [],
  };
  let overviewCalls = 0;
  stub.restore();
  stub = new StudioStub([
    { method: 'GET', pattern: /manual4\/system\/status$/, respond: () => jsonResponse({ line: 'manual4', runtime_version: '2.0', schema_version: '1', environment: { capabilities: {} } }) },
    {
      method: 'GET',
      pattern: /manual4\/projects\/p-done\/overview$/,
      respond: () => {
        overviewCalls += 1;
        return jsonResponse(completedOverview);
      },
    },
    { method: 'GET', pattern: /manual4\/projects\/p-done\/production\/state$/, respond: () => jsonResponse({ confirmed_revision: null, episodes: [], runs: [], options: { variants: [], accelerators: [], frames: [] }, readiness: completedOverview.readiness }) },
    { method: 'GET', pattern: /manual4\/projects\/p-done\/delivery\/state$/, respond: () => jsonResponse({ episodes: [], deliveries: [], readiness: completedOverview.readiness }) },
  ]);

  const user = userEvent.setup();
  const rendered = render(<Manual4App projectId="p-done" onBackToProjects={() => {}} onMessage={() => {}} />);
  await screen.findByRole('heading', { name: '④ 产出成片' });
  expect(screen.getByText(/系统会按①的分镜顺序拼接已通过的镜头/)).toBeVisible();
  expect(screen.queryByRole('button', { name: '成片验收完成' })).toBeNull();
  expect(overviewCalls).toBe(1);

  await user.click(screen.getByRole('button', { name: /③ 排片生产/ }));
  const prodTab = screen.getByRole('button', { name: /③ 排片生产/ });
  expect(prodTab).toHaveClass('active');
  expect(prodTab).toHaveAttribute('aria-current', 'step');

  // Re-rendering with a fresh inline onMessage callback must NOT re-trigger refresh or kick back to delivery.
  rendered.rerender(<Manual4App projectId="p-done" onBackToProjects={() => {}} onMessage={() => {}} />);
  await waitFor(() => expect(prodTab).toHaveClass('active'));
  expect(overviewCalls).toBe(1);

  // Explicit refresh while viewing stage 3 must ALSO preserve the user-selected stage.
  await user.click(screen.getByRole('button', { name: /刷新四阶状态/ }));
  await waitFor(() => expect(overviewCalls).toBe(2));
  expect(screen.getByRole('button', { name: /③ 排片生产/ })).toHaveClass('active');
});

it('素材卡片已绑定主图与候选图支持点击放大预览并关闭弹窗', async () => {
  const matState: M4MaterialsState = {
    confirmed_revision: { id: 'sb-1', revision: 1 },
    slot_limits: { image: 9, audio: 3, video: 3, total: 12 },
    director_style: null,
    available_director_styles: [],
    assets: [],
    requirements: [
      {
        id: 'req-prop-1',
        project_id: 'p1',
        storyboard_revision_id: 'sb-1',
        family: 'prop',
        entity_name: '纸灯笼',
        variant_name: '暗红色',
        canonical_key: '纸灯笼::暗红色',
        description: '',
        shot_ids: ['s1'],
        status: 'ready',
        bound_asset_version_id: 'asset-prop-1',
        user_declined: false,
        source_choice: 'generate',
        pending_task_id: null,
        pending_task: null,
        bound_asset: {
          id: 'asset-prop-1',
          project_id: 'p1',
          requirement_id: 'req-prop-1',
          family: 'prop',
          entity_name: '纸灯笼',
          variant_name: '暗红色',
          source_kind: 'qwen_t2i',
          filename: 'lantern_master.png',
          content_type: 'image/png',
          sha256: 'abc123',
          byte_size: 1024,
          width: 1024,
          height: 1024,
          duration_s: null,
          status: 'promoted',
          is_mock: false,
          promoted_by: 'local-user',
          promoted_at: '2026-12-02T00:00:00Z',
          provenance: {},
          media_url: '/api/v1/manual4/projects/p1/assets/asset-prop-1/media',
          created_at: '2026-12-02T00:00:00Z',
        },
        candidates: [
          {
            id: 'asset-prop-cand',
            project_id: 'p1',
            requirement_id: 'req-prop-1',
            family: 'prop',
            entity_name: '纸灯笼',
            variant_name: '暗红色',
            source_kind: 'qwen_t2i',
            filename: 'lantern_cand.png',
            content_type: 'image/png',
            sha256: 'def456',
            byte_size: 1024,
            width: 1024,
            height: 1024,
            duration_s: null,
            status: 'candidate',
            is_mock: false,
            promoted_by: null,
            promoted_at: null,
            provenance: {},
            media_url: '/api/v1/manual4/projects/p1/assets/asset-prop-cand/media',
            created_at: '2026-12-02T00:00:00Z',
          },
        ],
        reusable_assets: [],
      },
    ],
    shots: [
      {
        id: 's1',
        episode_id: 'ep-1',
        shot_no: 1,
        shot_code: 'ep01-s01',
        revision: 1,
        target_seconds: 5,
        summary: '江南雨夜',
        ref2va_ready: true,
        bindings: [],
      },
    ],
    readiness: {
      project_id: 'p1',
      workflow_kind: 'manual4',
      all_done: false,
      next_stage: 'production',
      can_confirm_storyboard: true,
      can_start_production: false,
      can_assemble_delivery: false,
      summary: {},
      stages: [],
    },
  };

  stub.restore();
  stub = new StudioStub([
    { method: 'GET', pattern: /manual4\/projects\/p1\/materials\/requirements$/, respond: () => jsonResponse(matState) },
    { method: 'GET', pattern: /manual4\/projects\/p1\/library\/search/, respond: () => jsonResponse([]) },
  ]);

  const user = userEvent.setup();
  render(
    <MaterialsStagePage
      overview={{ project: { id: 'p1', max_shot_seconds: 15 } } as unknown as M4Overview}
      onRefresh={async () => {}}
      onNextStage={() => {}}
    />,
  );

  const zoomBtn = await screen.findByRole('button', { name: '放大查看 纸灯笼' });
  await user.click(zoomBtn);
  const dialog = await screen.findByRole('dialog', { name: '图片预览 纸灯笼' });
  expect(dialog).toBeInTheDocument();
  expect(within(dialog).getByRole('img', { name: '纸灯笼' })).toHaveAttribute(
    'src',
    '/api/v1/manual4/projects/p1/assets/asset-prop-1/media',
  );
  await user.click(within(dialog).getByRole('button', { name: '关闭预览' }));
  expect(screen.queryByRole('dialog', { name: '图片预览 纸灯笼' })).not.toBeInTheDocument();

  const candZoomBtn = screen.getByRole('button', { name: '放大查看 纸灯笼 · lantern_cand.png' });
  await user.click(candZoomBtn);
  expect(await screen.findByRole('dialog', { name: '图片预览 纸灯笼 · lantern_cand.png' })).toBeInTheDocument();
});

it('四阶排产页所有素材绑定写回入口均过滤虚拟连续性槽位，避免向绑定接口提交 continuity ID 导致 404', async () => {
  const putPayloads: Array<Array<Record<string, unknown>>> = [];
  const stateWithContinuity = {
    confirmed_revision: { id: 'sb-1', revision: 1 },
    project_id: 'p1',
    default_concurrency: 1,
    active_run: null,
    runs: [],
    options: { variants: [], accelerators: [], frames: [] },
    readiness: {} as M4Overview['readiness'],
    promoted_assets: [
      {
        id: 'asset-img-1',
        family: 'character',
        entity_name: '岳飞',
        variant_name: '',
        filename: 'yuefei.png',
        status: 'promoted',
        sha256: 'a'.repeat(64),
        is_mock: false,
      },
      {
        id: 'asset-img-2',
        family: 'scene',
        entity_name: '石厅',
        variant_name: '',
        filename: 'hall.png',
        status: 'promoted',
        sha256: 'b'.repeat(64),
        is_mock: false,
      },
      {
        id: 'asset-vid-1',
        family: 'reference_video',
        entity_name: '骑行参考',
        variant_name: '',
        filename: 'ride.mp4',
        status: 'promoted',
        sha256: 'c'.repeat(64),
        is_mock: false,
      },
    ],
    episodes: [
      {
        id: 'ep-1',
        episode_no: 1,
        title: '第1集',
        shots: [
          {
            id: 'shot-2',
            episode_id: 'ep-1',
            shot_no: 2,
            shot_code: 'ep01-s02',
            target_seconds: 5,
            aspect_ratio: '16:9',
            resolution_tier: 'preview_384p',
            continuity_mode: 'same_scene_cut',
            generation_mode: 'Ref2VA',
            status: 'ready',
            prompt_valid_for_run: false,
            latest_prompt: null,
            latest_job: null,
            frame_roles: {},
            reference_manifest: [
              {
                asset_version_id: 'asset-img-1',
                h3_label: '<Picture 1>',
                role_label: '岳飞',
                entity_name: '岳飞',
                use_as: 'image',
                family: 'character',
                media_url: '/api/v1/manual4/projects/p1/assets/asset-img-1/media',
                sha256: 'a'.repeat(64),
              },
              {
                asset_version_id: 'asset-vid-1',
                h3_label: '<Video 1>',
                role_label: '骑行参考',
                entity_name: '骑行参考',
                use_as: 'video',
                family: 'reference_video',
                media_url: '/api/v1/manual4/projects/p1/assets/asset-vid-1/media',
                sha256: 'c'.repeat(64),
              },
              {
                asset_version_id: 'continuity:scene_anchor:shot-1',
                h3_label: '<Picture 2>',
                role_label: '同场景定场静帧锚点(ep01-s01)',
                entity_name: 'same_scene_cut_scene_anchor',
                use_as: 'image',
                family: 'continuity',
                is_continuity_slot: true,
                sha256: 'continuity:scene_anchor:shot-1:r1',
              },
              {
                asset_version_id: 'continuity:prev_tail:shot-1',
                h3_label: '<Video 2>',
                role_label: '上一镜尾段空间更新(ep01-s01)',
                entity_name: 'same_scene_cut_prev_tail',
                use_as: 'video',
                family: 'continuity',
                is_continuity_slot: true,
                sha256: 'continuity:prev_tail:shot-1:r1',
              },
            ],
          },
        ],
      },
    ],
  };

  stub.restore();
  stub = new StudioStub([
    { method: 'GET', pattern: /manual4\/projects\/p1\/production\/state$/, respond: () => jsonResponse(stateWithContinuity) },
    { method: 'GET', pattern: /strategy\/options$/, respond: () => jsonResponse({ accelerators: [], second_pass_recipes: [] }) },
    {
      method: 'PUT',
      pattern: /manual4\/projects\/p1\/shots\/shot-2\/bindings$/,
      respond: (_url, init) => {
        const parsed = JSON.parse(String(init?.body ?? '{}'));
        putPayloads.push(parsed.bindings ?? []);
        return jsonResponse({ ok: true });
      },
    },
  ]);

  const user = userEvent.setup();
  render(
    <ScheduleProduceStagePage
      overview={{ project: { id: 'p1' }, worker_online: true, gpu: { busy: false } } as unknown as M4Overview}
      onRefresh={async () => {}}
      onNextStage={() => {}}
    />,
  );

  // Virtual continuity chips must not expose mutation controls.
  const purposeSelect = await screen.findByLabelText('ep01-s02 <Video 1> 视频用途');
  expect(purposeSelect).toHaveAttribute('title', expect.stringContaining('无法硬隔离'));
  expect(screen.queryByLabelText('ep01-s02 <Video 2> 视频用途')).not.toBeInTheDocument();
  expect(screen.queryByLabelText('移除 ep01-s02 参考 同场景定场静帧锚点(ep01-s01)')).not.toBeInTheDocument();
  expect(screen.queryByLabelText('移除 ep01-s02 参考 上一镜尾段空间更新(ep01-s01)')).not.toBeInTheDocument();

  // 1. handleVideoPurpose
  await user.selectOptions(purposeSelect, 'motion_reference');
  // 2. handleBindPromotedAssetToShot
  await user.selectOptions(screen.getByLabelText('为 ep01-s02 绑定已有主素材'), 'asset-img-2');
  // 3. handleReplaceRefOnShot
  await user.selectOptions(screen.getByLabelText('替换 ep01-s02 参考 岳飞'), 'asset-img-2');
  // 4. handleRemoveRefFromShot
  await user.click(screen.getByLabelText('移除 ep01-s02 参考 岳飞'));

  await waitFor(() => expect(putPayloads).toHaveLength(4));
  for (const bindings of putPayloads) {
    const ids = bindings.map((item) => String(item.asset_version_id));
    expect(ids.some((id) => id.startsWith('continuity:'))).toBe(false);
  }
  expect(putPayloads[0]).toEqual([
    { asset_version_id: 'asset-img-1', use_as: 'image', role_label: '岳飞' },
    { asset_version_id: 'asset-vid-1', use_as: 'video', role_label: 'motion_reference' },
  ]);
  expect(putPayloads[1].map((item) => item.asset_version_id)).toEqual(['asset-img-1', 'asset-vid-1', 'asset-img-2']);
  expect(putPayloads[2].map((item) => item.asset_version_id)).toEqual(['asset-img-2', 'asset-vid-1']);
  expect(putPayloads[3].map((item) => item.asset_version_id)).toEqual(['asset-vid-1']);
});
