import { cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { M4MaterialsState, M4Overview, M4ProductionState, M4StoryboardState } from '../manual4/api/client';
import { MaterialsStagePage } from '../manual4/pages/MaterialsStagePage';
import { ScheduleProduceStagePage } from '../manual4/pages/ScheduleProduceStagePage';
import { StoryboardStagePage } from '../manual4/pages/StoryboardStagePage';
import { StudioStub, jsonResponse } from './studioStub';

let activeStub: StudioStub | null = null;

afterEach(() => {
  activeStub?.restore();
  activeStub = null;
  cleanup();
  vi.unstubAllGlobals();
  window.localStorage.clear();
});

const BASE_OVERVIEW = {
  project: { id: 'p-ux', title: '江南雨夜', description: '', language: 'Chinese', max_shot_seconds: 15, workflow_kind: 'manual4', created_at: '' },
  worker_online: true,
  gpu: { busy: false, active_leases: [], reconcile_required: [] },
  readiness: {} as M4Overview['readiness'],
  recent_events: [],
} as M4Overview;

describe('四阶流水线 7 项修复前端回归', () => {
  it('问题1+3：阶段①支持删除多余镜头，并在素材定义复核与去重面板中一键合并重复素材', async () => {
    const user = userEvent.setup();
    const draftState: M4StoryboardState = {
      project_id: 'p-ux',
      max_shot_seconds: 15,
      draft: {
        revision_id: 'rev-1',
        revision: 1,
        status: 'DRAFT',
        source_sha256: 'a'.repeat(64),
        summary_sha256: 'b'.repeat(64),
        max_shot_seconds: 15,
        confirmed_at: null,
        payload: {
          import_mode: 'storyboard',
          extractor: 'llm_assisted',
          ambiguities: [
            {
              code: 'M4_AMBIGUITY_DUPLICATE_MATERIAL_CANDIDATES',
              message: '同名人物变体',
              same_base: true,
              materials: [
                { family: 'character', name: '林晚', variant: '素裙' },
                { family: 'character', name: '林晚', variant: '持伞' },
              ],
            },
            {
              code: 'M4_AMBIGUITY_DUPLICATE_MATERIAL_CANDIDATES',
              message: '疑似道具重复',
              materials: [
                { family: 'prop', name: '油纸伞', variant: '' },
                { family: 'prop', name: '圆形油纸伞', variant: '' },
              ],
            },
          ],
          episodes: [
            {
              episode_no: 1,
              episode_code: 'ep01',
              title: '江南雨夜',
              target_total_seconds: null,
              shots: [
                {
                  episode_code: 'ep01',
                  shot_no: 1,
                  shot_code: 'ep01-s01',
                  target_seconds: 5,
                  summary: '石桥漫步',
                  dialogue: [],
                  requested_assets: [
                    { family: 'character', name: '林晚', variant: '素裙' },
                    { family: 'prop', name: '油纸伞', variant: '' },
                  ],
                },
                {
                  episode_code: 'ep01',
                  shot_no: 2,
                  shot_code: 'ep01-s02',
                  target_seconds: 5,
                  summary: '多余错镜',
                  dialogue: [],
                  requested_assets: [],
                },
                {
                  episode_code: 'ep01',
                  shot_no: 3,
                  shot_code: 'ep01-s03',
                  target_seconds: 5,
                  summary: '伞下回头',
                  dialogue: [],
                  requested_assets: [
                    { family: 'character', name: '林晚', variant: '持伞' },
                    { family: 'prop', name: '圆形油纸伞', variant: '' },
                  ],
                },
              ],
            },
          ],
        },
      },
      confirmed: null,
      source_documents: [],
      confirmed_episodes: [],
      confirmed_shots: [],
    };

    activeStub = new StudioStub([
      { method: 'GET', pattern: /manual4\/projects\/p-ux\/storyboard\/draft$/, respond: () => jsonResponse(draftState) },
      { method: 'GET', pattern: /manual4\/projects\/p-ux\/llm-options$/, respond: () => jsonResponse([]) },
    ]);

    render(
      <StoryboardStagePage
        overview={BASE_OVERVIEW}
        onRefresh={async () => {}}
        onNextStage={() => {}}
      />,
    );

    // Issue 1: delete the excess shot ep01-s02
    const delBtn = await screen.findByRole('button', { name: '删除镜头 ep01-s02' });
    await user.click(delBtn);
    expect(screen.queryByLabelText('镜号 ep01-s02')).toBeNull();
    expect(screen.getByLabelText('镜号 ep01-s01')).toBeInTheDocument();

    // Issue 3: duplicate material review panel shows suspected duplicates and merges them
    const reviewRegion = screen.getByRole('region', { name: '素材定义复核与去重' });
    expect(within(reviewRegion).getByText(/检测到 2 组疑似重复定义/)).toBeInTheDocument();
    await user.click(within(reviewRegion).getByRole('button', { name: '一键合并同名变体' }));
    // After merging 林晚(素裙) + 林晚(持伞) -> 林晚, only 1 duplicate group remains (油纸伞 vs 圆形油纸伞)
    expect(within(reviewRegion).getByText(/检测到 1 组疑似重复定义/)).toBeInTheDocument();
    await user.click(within(reviewRegion).getByRole('button', { name: /合并为「油纸伞」/ }));
    expect(within(reviewRegion).getByText('未检测到明显重复')).toBeInTheDocument();
  });

  it('问题2+4+7：阶段②支持影片类型（真人/动画）、人物五视图与场景四视图勾选，并展示素材生成耗时', async () => {
    const user = userEvent.setup();
    const materialsState: M4MaterialsState = {
      confirmed_revision: { id: 'sb-1', revision: 1 },
      director_style: null,
      available_director_styles: [
        { id: 'wong-kar-wai', name_zh: '王家卫参考风格', version: '1.0.0', summary_zh: '测试', categories: [], sha256: 'a'.repeat(64), source: 'builtin', technique_count: 3 },
      ],
      requirements: [
        {
          id: 'req-char',
          project_id: 'p-ux',
          storyboard_revision_id: 'sb-1',
          family: 'character',
          entity_name: '林晚',
          variant_name: '',
          canonical_key: '林晚',
          description: '',
          shot_ids: ['shot-1'],
          status: 'candidate',
          bound_asset_version_id: null,
          user_declined: false,
          bound_asset: null,
          candidates: [
            {
              id: 'cand-1',
              project_id: 'p-ux',
              requirement_id: 'req-char',
              family: 'character',
              entity_name: '林晚',
              variant_name: '',
              source_kind: 'qwen_t2i',
              filename: 'linwan.png',
              content_type: 'image/png',
              sha256: '1'.repeat(64),
              byte_size: 1024,
              width: 1024,
              height: 1024,
              duration_s: null,
              elapsed_seconds: 68,
              sheet_mode: 'character_sheet',
              status: 'candidate',
              is_mock: false,
              provenance: {},
              promoted_by: null,
              promoted_at: null,
              created_at: '',
              media_url: '/api/v1/manual4/projects/p-ux/assets/cand-1/media',
            },
          ],
          reusable_assets: [],
        },
        {
          id: 'req-scene',
          project_id: 'p-ux',
          storyboard_revision_id: 'sb-1',
          family: 'scene',
          entity_name: '石拱桥',
          variant_name: '',
          canonical_key: '石拱桥',
          description: '',
          shot_ids: ['shot-1'],
          status: 'missing',
          bound_asset_version_id: null,
          user_declined: false,
          bound_asset: null,
          candidates: [],
          reusable_assets: [],
        },
      ],
      assets: [],
      shots: [],
      readiness: {} as M4Overview['readiness'],
    };

    activeStub = new StudioStub([
      { method: 'GET', pattern: /manual4\/projects\/p-ux\/materials\/requirements$/, respond: () => jsonResponse(materialsState) },
      { method: 'GET', pattern: /manual4\/projects\/p-ux\/materials\/library/, respond: () => jsonResponse({ items: [], total: 0 }) },
      {
        method: 'GET',
        pattern: /\/api\/v1\/loras\?base_model=qwen_image_21$/,
        respond: () =>
          jsonResponse({
            character_sheet: {
              lora_id: 'qwen-image-2.1-lora-multiple-angles',
              lora_sha256: 'a'.repeat(64),
              lora_status: 'READY',
              lora_ready: true,
            },
          }),
      },
      {
        method: 'POST', pattern: /manual4\/projects\/p-ux\/materials\/compile-prompts$/,
        respond: () => {
          materialsState.requirements[0].compiled_prompt = {
            prompt: 'A solo performer in a navy cotton robe.', negative_prompt: 'modern clothing',
            prompt_sha256: 'c'.repeat(64), user_edited: false,
            reparser_meta: { version: 'v1', subject_mode: 'single', era_and_costume_lock: 'Period navy robe' },
          };
          return jsonResponse({ total: 2, items: [
            { status: 'compiled', requirement_id: 'req-char' }, { status: 'manual_locked', requirement_id: 'req-scene' },
          ], state: materialsState });
        },
      },
      {
        method: 'PUT', pattern: /manual4\/projects\/p-ux\/materials\/req-char\/compiled-prompt$/,
        respond: (_u, init) => {
          const { prompt, negative_prompt } = JSON.parse(String(init?.body));
          const saved = { ...materialsState.requirements[0].compiled_prompt!, prompt, negative_prompt, user_edited: true };
          materialsState.requirements[0].compiled_prompt = saved;
          return jsonResponse(saved);
        },
      },
      {
        method: 'PUT',
        pattern: /manual4\/projects\/p-ux\/director-style$/,
        respond: (_u, init) => {
          const body = JSON.parse(String(init?.body ?? '{}'));
          return jsonResponse({
            director_style: { profile_id: body.profile_id ?? '', strength: body.strength ?? 'balanced', film_type: body.film_type ?? null, name_zh: '中性基线' },
            state: { ...materialsState, director_style: { profile_id: body.profile_id ?? '', profile_version: '', strength: 'balanced', resolution_sha256: 'x', name_zh: '中性基线', film_type: body.film_type ?? null } },
          });
        },
      },
      {
        method: 'POST',
        pattern: /manual4\/projects\/p-ux\/materials\/req-char\/select-or-generate$/,
        respond: () => jsonResponse({ mode: 'generate', task_id: 't-1', asset: null, state: materialsState }),
      },
    ]);

    render(
      <MaterialsStagePage
        overview={BASE_OVERVIEW}
        onRefresh={async () => {}}
        onNextStage={() => {}}
      />,
    );

    // Issue 7: candidate displays elapsed time and sheet mode
    expect(await screen.findByText(/人物两视图.*生成耗时 1分8秒（68秒）/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '一键深度解析并写入生图提示词' }));
    expect(await screen.findByText(/已写入 1 \/ 2 项/)).toBeInTheDocument();
    expect(activeStub.callsOf('POST', /compile-prompts$/)[0].body).toMatchObject({ requirement_ids: ['req-char', 'req-scene'] });
    await user.click(screen.getByText('查看与微调出图提示词'));
    const positive = screen.getByLabelText('正向工作流提示词');
    expect(positive).toHaveValue('A solo performer in a navy cotton robe.');
    await user.type(positive, ' Worn cuffs.');
    await user.click(screen.getByRole('button', { name: '保存并锁定提示词' }));
    expect(await screen.findByText('已手动锁定')).toBeInTheDocument();
    expect(activeStub.callsOf('PUT', /compiled-prompt$/)[0].body).toMatchObject({ expected_sha256: 'c'.repeat(64) });

    // Issue 2: select animation film_type and apply
    await user.selectOptions(screen.getByLabelText('选择影片类型'), 'animation');
    await user.click(screen.getByRole('button', { name: '应用导演风格' }));
    await waitFor(() => expect(activeStub?.callsOf('PUT', /director-style$/)).toHaveLength(1));
    expect(activeStub.callsOf('PUT', /director-style$/)[0].body).toMatchObject({ film_type: 'animation' });

    // Issue 4: toggle 人物两视图 & 场景四视图 and trigger generate
    const charToggle = await screen.findByLabelText(/人物生成 16:9 两视图定妆照/);
    const sceneToggle = await screen.findByLabelText(/场景生成 16:9 四视图母版/);
    await waitFor(() => expect(charToggle).toBeEnabled());
    await user.click(charToggle);
    await user.click(sceneToggle);
    await user.click(screen.getByRole('button', { name: /重新生成（两视图）/ }));
    await waitFor(() => expect(activeStub?.callsOf('POST', /req-char\/select-or-generate$/)).toHaveLength(1));
    expect(activeStub.callsOf('POST', /req-char\/select-or-generate$/)[0].body).toMatchObject({
      mode: 'generate',
      character_sheet_mode: true,
      scene_sheet_mode: false,
    });
  });

  it('阶段④成片页支持「打开所在文件夹」与顶部「打开成片文件夹」直达按钮', async () => {
    const { DeliveryStagePage } = await import('../manual4/pages/DeliveryStagePage');
    const user = userEvent.setup();
    const deliveryState = {
      confirmed_revision: { id: 'sb-1', revision: 1 },
      deliveries: [
        {
          id: 'deliv-1',
          project_id: 'p-ux',
          run_id: 'run-1',
          episode_id: 'ep-1',
          version: 1,
          status: 'DELIVERED',
          shots_digest: 'a'.repeat(64),
          edl_json: [],
          sha256: 'b'.repeat(64),
          byte_size: 4096,
          duration_s: 10,
          width: 1280,
          height: 720,
          fps: 24,
          elapsed_seconds: 12,
          is_mock: false,
          has_subtitles: true,
          media_url: '/api/v1/manual4/projects/p-ux/deliveries/deliv-1/media',
          subtitle_url: '/api/v1/manual4/projects/p-ux/deliveries/deliv-1/subtitles.srt',
          acceptance: null,
          created_at: '',
        },
      ],
      episodes: [
        {
          id: 'ep-1',
          episode_no: 1,
          episode_code: 'ep01',
          title: '第 1 集',
          ready_to_assemble: true,
          shots: [],
          deliveries: [
            {
              id: 'deliv-1',
              project_id: 'p-ux',
              run_id: 'run-1',
              episode_id: 'ep-1',
              version: 1,
              status: 'DELIVERED',
              shots_digest: 'a'.repeat(64),
              edl_json: [],
              sha256: 'b'.repeat(64),
              byte_size: 4096,
              duration_s: 10,
              width: 1280,
              height: 720,
              fps: 24,
              elapsed_seconds: 12,
              is_mock: false,
              has_subtitles: true,
              media_url: '/api/v1/manual4/projects/p-ux/deliveries/deliv-1/media',
              subtitle_url: '/api/v1/manual4/projects/p-ux/deliveries/deliv-1/subtitles.srt',
              acceptance: null,
              created_at: '',
            },
          ],
        },
      ],
      readiness: {} as M4Overview['readiness'],
    };

    activeStub = new StudioStub([
      { method: 'GET', pattern: /manual4\/projects\/p-ux\/delivery\/state$/, respond: () => jsonResponse(deliveryState) },
      {
        method: 'POST',
        pattern: /manual4\/projects\/p-ux\/deliveries\/deliv-1\/open-folder$/,
        respond: () => jsonResponse({ folder: 'D:\\Shine\\deliveries', file: 'D:\\Shine\\deliveries\\ep01_v1.mp4' }),
      },
    ]);

    render(<DeliveryStagePage overview={BASE_OVERVIEW} onRefresh={async () => {}} />);

    const cardOpenBtn = await screen.findByRole('button', { name: /打开所在文件夹/ });
    await user.click(cardOpenBtn);
    await waitFor(() => expect(activeStub?.callsOf('POST', /deliveries\/deliv-1\/open-folder$/)).toHaveLength(1));

    const topOpenBtn = screen.getByRole('button', { name: /打开成片文件夹/ });
    await user.click(topOpenBtn);
    await waitFor(() => expect(activeStub?.callsOf('POST', /deliveries\/deliv-1\/open-folder$/)).toHaveLength(2));
  });

  it('阶段③支持勾选指定拍摄镜次提交 scope_kind=shot，并透传①阶段提示词支持补充修改与还原原文', async () => {
    const user = userEvent.setup();
    const makeShot = (id: string, no: number, frozen: boolean, stage1Prompt: string) => ({
      id,
      episode_id: 'ep-1',
      shot_no: no,
      shot_code: `ep01-s0${no}`,
      revision: 1,
      target_seconds: 5,
      summary: `第${no}镜画面`,
      dialogue: [],
      aspect_ratio: '16:9',
      continuity_mode: 'cut',
      stage1_source_prompt: stage1Prompt,
      stage1_prompt_origin: 'source_prompt' as const,
      reference_manifest: [],
      prompt_reference_alignment: {
        status: 'aligned' as const,
        referenced_labels: [],
        matched: [],
        unresolved_labels: [],
        slot_mismatches: [],
        unreferenced_bindings: [],
      },
      frozen_prompt: frozen
        ? {
            id: `pr-${no}`,
            shot_id: id,
            revision: 1,
            status: 'FROZEN',
            prompt_text: stage1Prompt,
            prompt_sha256: 'a'.repeat(64),
            shot_revision: 1,
            target_seconds: 5,
            generation_mode: 'Ref2VA',
            reference_manifest: [],
            reference_manifest_sha256: 'b'.repeat(64),
            warnings: [],
            frozen_by: 'local-user',
            frozen_at: '',
            invalidated_reason: null,
            updated_at: '',
          }
        : null,
      draft_prompt: frozen
        ? null
        : {
            id: `pr-d-${no}`,
            shot_id: id,
            revision: 1,
            status: 'DRAFT',
            prompt_text: stage1Prompt,
            prompt_sha256: 'c'.repeat(64),
            shot_revision: 1,
            target_seconds: 5,
            generation_mode: 'Ref2VA',
            reference_manifest: [],
            reference_manifest_sha256: 'b'.repeat(64),
            warnings: [],
            frozen_by: null,
            frozen_at: null,
            invalidated_reason: null,
            updated_at: '',
          },
      active_prompt: null,
      prompt_valid_for_run: frozen,
      prompt_invalid_reason: frozen ? null : 'M4_PROMPT_NOT_FROZEN',
      latest_job: null,
    });

    const prodState: M4ProductionState = {
      confirmed_revision: { id: 'sb-1', revision: 1 },
      promoted_assets: [],
      episodes: [
        {
          id: 'ep-1',
          episode_no: 1,
          episode_code: 'ep01',
          title: '第 1 集',
          planned_total_seconds: 15,
          shots: [
            makeShot('shot-1', 1, true, 'Stage1 Shot 1 original prompt'),
            makeShot('shot-2', 2, false, 'Stage1 Shot 2 original prompt'),
            makeShot('shot-3', 3, true, 'Stage1 Shot 3 original prompt'),
          ],
        },
      ],
      runs: [],
      options: {
        variants: [{ variant_id: 'h3-ref2va-int8-convrot', label: 'H3 基线', verified: true, accelerators: ['native20'], lora_supported: true }],
        accelerators: [{ id: 'native20', label: '原生 20 步', steps: 20, requires_pdd: false, verified: true }],
        frames: [{ orientation: 'landscape', aspect_ratio: '16:9', scale: 0.5, width: 672, height: 384 }],
      },
      readiness: {
        project_id: 'p-ux',
        workflow_kind: 'manual4',
        next_stage: 'production',
        all_done: false,
        stages: [],
        can_confirm_storyboard: true,
        can_start_production: false,
        can_assemble_delivery: false,
        summary: {},
      },
    };

    activeStub = new StudioStub([
      { method: 'GET', pattern: /manual4\/projects\/p-ux\/production\/state$/, respond: () => jsonResponse(prodState) },
      { method: 'GET', pattern: /manual4\/projects\/p-ux\/llm-options$/, respond: () => jsonResponse([]) },
      {
        method: 'POST',
        pattern: /manual4\/projects\/p-ux\/production\/runs$/,
        respond: () => jsonResponse({ run: { id: 'run-sel-1', jobs: [] }, state: prodState }, 201),
      },
    ]);

    render(
      <ScheduleProduceStagePage
        overview={BASE_OVERVIEW}
        stage={{
          key: 'production',
          title: '③ 排片生产',
          done: false,
          status: 'active',
          blocker_count: 1,
          blockers: [
            { code: 'M4_SHOT_PROMPT_NOT_FROZEN', stage: 'production', shot_id: 'shot-2', shot_code: 'ep01-s02', message: '镜头 ep01-s02 尚未冻结' },
          ],
          facts: { prompts_frozen: 2, shots_total: 3 },
        }}
        onRefresh={async () => {}}
        onNextStage={() => {}}
      />,
    );

    // Stage 1 prompt is pre-filled directly in textarea; edit & restore works
    const box1 = await screen.findByDisplayValue('Stage1 Shot 1 original prompt');
    await user.type(box1, ' + 补充镜头运动');
    expect(box1).toHaveValue('Stage1 Shot 1 original prompt + 补充镜头运动');
    await user.click(screen.getByRole('button', { name: '还原①阶段原文' }));
    expect(box1).toHaveValue('Stage1 Shot 1 original prompt');

    // Check shot 1 and shot 3 -> auto switches to shot scope, hides shot-2 blocker, submits scope_kind='shot'
    await user.click(screen.getByLabelText('勾选拍摄镜头 ep01-s01'));
    await user.click(screen.getByLabelText('勾选拍摄镜头 ep01-s03'));
    expect(screen.queryByText(/ep01-s02 尚未冻结/)).toBeNull();

    const startBtn = screen.getByRole('button', { name: '确认排片并开拍（已选 2 镜）' });
    expect(startBtn).toBeEnabled();
    await user.click(startBtn);
    await waitFor(() => expect(activeStub?.callsOf('POST', /production\/runs$/)).toHaveLength(1));
    expect(activeStub.callsOf('POST', /production\/runs$/)[0].body).toMatchObject({
      scope_kind: 'shot',
      scope_target_ids: ['shot-1', 'shot-3'],
    });
  });

  it('能力暂不可用时保留已选二次精修倍率和 RelayVSR，提交由服务端裁决', async () => {
    const user = userEvent.setup();
    window.localStorage.setItem('shine.m4.scheduleConfig.p-ux', JSON.stringify({
      scopeKind: 'project',
      secondPassEnabled: true,
      secondPassScale: 1.5,
      upscaleEnabled: true,
    }));
    const prodState: M4ProductionState = {
      confirmed_revision: null,
      episodes: [],
      runs: [],
      options: {
        variants: [],
        accelerators: [],
        frames: [],
        second_pass: { supported: false, blockers: [{ code: 'SECOND_PASS_BACKEND_UNAVAILABLE' }] },
        upscale: [{ engine: 'relayvsr', variant: 'x2', enabled: false }],
      },
      readiness: BASE_OVERVIEW.readiness,
    };
    activeStub = new StudioStub([
      { method: 'GET', pattern: /production\/state$/, respond: () => jsonResponse(prodState) },
      { method: 'GET', pattern: /llm-options$/, respond: () => jsonResponse([]) },
      {
        method: 'POST',
        pattern: /production\/snapshot\/preview$/,
        respond: () => jsonResponse({ detail: { code: 'STRATEGY_BLOCKED', message: '增强能力未就绪' } }, 409),
      },
    ]);
    render(<ScheduleProduceStagePage overview={BASE_OVERVIEW} onRefresh={async () => {}} onNextStage={() => {}} />);

    expect(await screen.findByRole('checkbox', { name: /RelayVSR 2 倍超分.*本机还没就绪/ })).toBeChecked();
    expect(screen.getByLabelText(/二次精修/)).toHaveValue('h3-tail-refine-v1');
    expect(screen.getByText('沿用精修倍率 1.5×')).toBeInTheDocument();
    expect(screen.getByText('本机还未准备此精修配方。')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '预览提交快照' }));
    await waitFor(() => expect(activeStub?.callsOf('POST', /snapshot\/preview$/)).toHaveLength(1));
    expect(activeStub.callsOf('POST', /snapshot\/preview$/)[0].body).toMatchObject({
      second_pass: { enabled: true, latent_scale: 1.5 },
      upscale: { enabled: true, variant: 'x2' },
    });
  });

  it('问题5+6：阶段③整份提示词导入默认折叠、点击后前置到提示词上方，且逐镜支持绑定/上传/替换/移除参考素材', async () => {
    const user = userEvent.setup();
    const asset1 = {
      id: 'asset-1',
      project_id: 'p-ux',
      requirement_id: null,
      family: 'character',
      entity_name: '林晚',
      variant_name: '',
      source_kind: 'upload',
      filename: 'linwan.png',
      content_type: 'image/png',
      sha256: '1'.repeat(64),
      byte_size: 100,
      width: 64,
      height: 64,
      duration_s: null,
      status: 'promoted',
      is_mock: false,
      provenance: {},
      promoted_by: 'local-user',
      promoted_at: '',
      created_at: '',
      media_url: '/api/v1/manual4/projects/p-ux/assets/asset-1/media',
    };
    const asset2 = { ...asset1, id: 'asset-2', entity_name: '石桥', family: 'scene', filename: 'bridge.png' };
    const asset3 = { ...asset2, id: 'asset-3', filename: 'bridge-new.png', sha256: '3'.repeat(64) };
    let uploadedFamily: FormDataEntryValue | null = null;
    let replacementBinding: { asset_version_id: string; role_label?: string; use_as?: string } | undefined;

    let currentState: M4ProductionState = {
      confirmed_revision: { id: 'sb-1', revision: 1 },
      promoted_assets: [asset1, asset2],
      episodes: [
        {
          id: 'ep-1',
          episode_no: 1,
          episode_code: 'ep01',
          title: '江南雨夜',
          planned_total_seconds: 5,
          shots: [
            {
              id: 'shot-5',
              episode_id: 'ep-1',
              shot_no: 5,
              shot_code: 'ep01-s05',
              revision: 1,
              target_seconds: 5,
              summary: '缺参考图镜头',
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

    activeStub = new StudioStub([
      { method: 'GET', pattern: /manual4\/projects\/p-ux\/production\/state$/, respond: () => jsonResponse(currentState) },
      { method: 'GET', pattern: /manual4\/projects\/p-ux\/llm-options$/, respond: () => jsonResponse([]) },
      {
        method: 'POST',
        pattern: /manual4\/projects\/p-ux\/assets\/upload$/,
        respond: (_u, init) => {
          uploadedFamily = (init?.body as FormData).get('family');
          return jsonResponse({ asset: asset3 });
        },
      },
      {
        method: 'POST',
        pattern: /manual4\/projects\/p-ux\/assets\/asset-3\/promote$/,
        respond: () => jsonResponse({ asset: asset3 }),
      },
      {
        method: 'PUT',
        pattern: /manual4\/projects\/p-ux\/shots\/shot-5\/bindings$/,
        respond: (_u, init) => {
          const body = JSON.parse(String(init?.body ?? '{}')) as {
            bindings: Array<{ asset_version_id: string; role_label?: string; use_as?: string }>;
          };
          replacementBinding = body.bindings.find((b) => b.asset_version_id === asset3.id);
          const manifest = body.bindings.map((b, i) => {
            const ast = [asset1, asset2, asset3].find((candidate) => candidate.id === b.asset_version_id)!;
            return {
              asset_version_id: ast.id,
              h3_label: ast.family === 'character' ? `<Subject ${i + 1}>` : `<Picture ${i + 1}>`,
              role_label: b.role_label ?? ast.entity_name,
              use_as: 'image',
              family: ast.family,
              sha256: ast.sha256,
              media_url: ast.media_url,
            };
          });
          currentState = {
            ...currentState,
            episodes: [{ ...currentState.episodes[0], shots: [{ ...currentState.episodes[0].shots[0], reference_manifest: manifest }] }],
          };
          return jsonResponse({ shot_id: 'shot-5', state: {} });
        },
      },
    ]);

    render(
      <ScheduleProduceStagePage
        overview={BASE_OVERVIEW}
        onRefresh={async () => {}}
        onNextStage={() => {}}
      />,
    );

    // Issue 5: bulk import panel is collapsed initially
    const firstPromptBox = await screen.findByPlaceholderText(/填写这一镜提交给 MiniMax-H3/);
    expect(screen.queryByRole('dialog', { name: '整份提示词批量导入' })).toBeNull();

    // Clicking button expands bulk import panel ABOVE the shot prompt textarea in DOM order
    await user.click(screen.getByRole('button', { name: '整份提示词导入' }));
    const bulkPanel = await screen.findByRole('dialog', { name: '整份提示词批量导入' });
    const pos = bulkPanel.compareDocumentPosition(firstPromptBox);
    expect(pos & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    // Clicking again collapses it
    await user.click(screen.getByRole('button', { name: '收起整份提示词导入' }));
    expect(screen.queryByRole('dialog', { name: '整份提示词批量导入' })).toBeNull();

    // Issue 6: shot ep01-s05 binds existing asset, replaces it, then removes it
    await user.selectOptions(screen.getByLabelText('为 ep01-s05 绑定已有主素材'), 'asset-1');
    await waitFor(() => expect(screen.getByText(/<Subject 1> = 林晚/)).toBeInTheDocument());

    await user.selectOptions(screen.getByLabelText('替换 ep01-s05 参考 林晚'), 'asset-2');
    await waitFor(() => expect(screen.getByText(/<Picture 1> = 石桥/)).toBeInTheDocument());

    await user.upload(
      screen.getByLabelText('上传替换 ep01-s05 参考 石桥'),
      new File(['new-picture'], 'bridge-new.png', { type: 'image/png' }),
    );
    await waitFor(() => expect(replacementBinding).toEqual({
      asset_version_id: 'asset-3', use_as: 'image', role_label: '石桥',
    }));
    expect(uploadedFamily).toBe('scene');
    expect(screen.getByText(/<Picture 1> = 石桥/)).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: '移除 ep01-s05 参考 石桥' }));
    await waitFor(() => expect(screen.getByText(/缺少参考素材（Ref2VA 必填/)).toBeInTheDocument());
  });

  it('Stage 3 renders server prompt-reference alignment mismatch, quick-binds via single executor, and highlights unreferenced refs', async () => {
    const user = userEvent.setup();
    const charAsset = {
      id: 'char-1',
      project_id: 'p-ux',
      requirement_id: 'r-char',
      family: 'character',
      entity_name: '<Subject 1>',
      variant_name: '',
      source_kind: 'qwen_t2i',
      filename: 'woman.png',
      content_type: 'image/png',
      sha256: 'a'.repeat(64),
      byte_size: 120,
      width: 512,
      height: 512,
      duration_s: null,
      status: 'promoted',
      is_mock: false,
      provenance: {},
      promoted_by: 'local-user',
      promoted_at: '2026-12-02T00:00:00Z',
      created_at: '2026-12-02T00:00:00Z',
      media_url: '/api/v1/manual4/projects/p-ux/assets/char-1/media',
    };
    const sceneAsset = {
      ...charAsset,
      id: 'scene-1',
      requirement_id: 'r-scene',
      family: 'scene',
      entity_name: '回廊入口',
      filename: 'corridor.png',
      sha256: 'b'.repeat(64),
      media_url: '/api/v1/manual4/projects/p-ux/assets/scene-1/media',
    };
    let boundIds = ['scene-1'];
    const buildShotState = (): M4ProductionState => {
      const manifest = [
        ...(boundIds.includes('char-1')
          ? [{ asset_version_id: 'char-1', h3_label: '<Subject 1>', role_label: '<Subject 1>', use_as: 'image', family: 'character', image_slot: 1, sha256: charAsset.sha256, media_url: charAsset.media_url }]
          : []),
        ...(boundIds.includes('scene-1')
          ? [{ asset_version_id: 'scene-1', h3_label: boundIds.includes('char-1') ? '<Picture 2>' : '<Picture 1>', role_label: '回廊入口', use_as: 'image', family: 'scene', image_slot: boundIds.includes('char-1') ? 2 : 1, sha256: sceneAsset.sha256, media_url: sceneAsset.media_url }]
          : []),
      ];
      const hasChar = boundIds.includes('char-1');
      const hasScene = boundIds.includes('scene-1');
      const alignment = !hasChar
        ? {
            status: 'mismatch' as const,
            referenced_labels: ['<Subject 1>'],
            matched: [],
            unresolved_labels: ['<Subject 1>'],
            slot_mismatches: [],
            unreferenced_bindings: manifest.map((m) => ({ ...m, entity_name: m.role_label })),
          }
        : hasScene
          ? {
              status: 'partial' as const,
              referenced_labels: ['<Subject 1>'],
              matched: [{ label: '<Subject 1>', h3_label: '<Subject 1>', image_slot: 1, asset_version_id: 'char-1', family: 'character', entity_name: '<Subject 1>', role_label: '<Subject 1>', use_as: 'image' }],
              unresolved_labels: [],
              slot_mismatches: [],
              unreferenced_bindings: [{ h3_label: '<Picture 2>', image_slot: 2, asset_version_id: 'scene-1', family: 'scene', entity_name: '回廊入口', role_label: '回廊入口', use_as: 'image' }],
            }
          : {
              status: 'aligned' as const,
              referenced_labels: ['<Subject 1>'],
              matched: [{ label: '<Subject 1>', h3_label: '<Subject 1>', image_slot: 1, asset_version_id: 'char-1', family: 'character', entity_name: '<Subject 1>', role_label: '<Subject 1>', use_as: 'image' }],
              unresolved_labels: [],
              slot_mismatches: [],
              unreferenced_bindings: [],
            };
      const prompt = {
        id: 'pr-1',
        shot_id: 'shot-1',
        revision: 1,
        status: 'DRAFT',
        prompt_text: 'subject_definitions:\n<Subject 1> is the young woman.\ndetailed_description:\n<Subject 1> walks.',
        prompt_sha256: 'c'.repeat(64),
        shot_revision: 1,
        target_seconds: 5,
        generation_mode: 'Ref2VA',
        reference_manifest: manifest,
        reference_manifest_sha256: 'd'.repeat(64),
        warnings: [],
        frozen_by: null,
        frozen_at: null,
        invalidated_reason: null,
        updated_at: '2026-12-02T00:00:00Z',
      };
      return {
        confirmed_revision: { id: 'rev-1', revision: 1 },
        promoted_assets: [charAsset, sceneAsset],
        episodes: [
          {
            id: 'ep-1',
            episode_no: 1,
            episode_code: 'ep01',
            title: '第 1 集',
            planned_total_seconds: 5,
            shots: [
              {
                id: 'shot-1',
                episode_id: 'ep-1',
                shot_no: 1,
                shot_code: 'ep01-s01',
                revision: 1,
                target_seconds: 5,
                summary: '临河街道',
                dialogue: [],
                aspect_ratio: '16:9',
                continuity_mode: 'cut',
                reference_manifest: manifest,
                prompt_reference_alignment: alignment,
                frozen_prompt: null,
                draft_prompt: prompt,
                active_prompt: prompt,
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
    };

    activeStub = new StudioStub([
      { method: 'GET', pattern: /manual4\/projects\/p-ux\/production\/state$/, respond: () => jsonResponse(buildShotState()) },
      { method: 'GET', pattern: /manual4\/projects\/p-ux\/llm-options$/, respond: () => jsonResponse([]) },
      {
        method: 'PUT',
        pattern: /manual4\/projects\/p-ux\/shots\/shot-1\/bindings$/,
        respond: (_u, init) => {
          const body = JSON.parse(String(init?.body ?? '{}')) as { bindings: Array<{ asset_version_id: string }> };
          boundIds = body.bindings.map((b) => b.asset_version_id);
          return jsonResponse({ shot_id: 'shot-1', state: {} });
        },
      },
    ]);

    render(
      <ScheduleProduceStagePage
        overview={BASE_OVERVIEW}
        onRefresh={async () => {}}
        onNextStage={() => {}}
      />,
    );

    // Mismatch banner and quick-bind button render from backend verdict
    expect(await screen.findByText(/提示词引用了未绑定标签 <Subject 1>/)).toBeInTheDocument();
    expect(screen.getByText(/标签未对齐：1 镜/)).toBeInTheDocument();

    // Quick-bind character via the single PUT /bindings executor -> flips to partial with unused scene highlight
    await user.click(screen.getByRole('button', { name: '绑定[人物] <Subject 1>' }));
    await waitFor(() => expect(screen.getByText(/本镜另绑定了未在提示词中引用的素材/)).toBeInTheDocument());
    expect(screen.getByText(/<Picture 2> = 回廊入口（提示词未引用）/)).toBeInTheDocument();

    // Remove unused scene -> flips to aligned
    await user.click(screen.getByRole('button', { name: '移除 ep01-s01 参考 回廊入口' }));
    await waitFor(() => expect(screen.getByText(/提示词与素材已对齐/)).toBeInTheDocument());
  });

  it('阶段④成片页支持单镜已完成视频预览、版本切换预览、打开镜头目录与单镜重制确认', async () => {
    const { DeliveryStagePage } = await import('../manual4/pages/DeliveryStagePage');
    const user = userEvent.setup();
    let retakePayload: Record<string, unknown> | null = null;
    let wentToProduction = 0;

    const deliveryState = {
      confirmed_revision: { id: 'sb-1', revision: 1 },
      has_active_run: false,
      deliveries: [],
      episodes: [
        {
          id: 'ep-1',
          episode_no: 1,
          episode_code: 'ep01',
          title: '第 1 集',
          ready_to_assemble: true,
          shots: [
            {
              shot_id: 'shot-1',
              shot_code: 'ep01-s01',
              target_seconds: 5,
              summary: '林晚撑油纸伞走过青石长街',
              can_retake: true,
              retake_blocker: null,
              latest_job: {
                id: 'job-2',
                status: 'PASSED',
                provider: 'comfyui',
                elapsed_seconds: 40,
                media_url: '/api/v1/manual4/projects/p-ux/jobs/job-2/media',
                created_at: '2026-12-02T01:00:00Z',
              },
              passed_jobs: [
                {
                  id: 'job-2',
                  output_sha256: '2'.repeat(64),
                  measured_duration_s: 5.0,
                  measured_width: 832,
                  measured_height: 480,
                  elapsed_seconds: 40,
                  provider: 'comfyui',
                  media_url: '/api/v1/manual4/projects/p-ux/jobs/job-2/media',
                  run_config: {
                    variant_id: 'h3-ref2va-int8-convrot',
                    accelerator_id: 'pdd8',
                    resolution_scale: 0.75,
                    second_pass: null,
                    seed: 88,
                    provider: 'comfyui',
                    style_loras: [],
                  },
                  created_at: '2026-12-02T01:00:00Z',
                },
                {
                  id: 'job-1',
                  output_sha256: '1'.repeat(64),
                  measured_duration_s: 5.1,
                  measured_width: 832,
                  measured_height: 480,
                  elapsed_seconds: 38,
                  provider: 'comfyui',
                  media_url: '/api/v1/manual4/projects/p-ux/jobs/job-1/media',
                  run_config: {
                    variant_id: 'h3-ref2va-int8-convrot',
                    accelerator_id: 'pdd8',
                    resolution_scale: 0.75,
                    second_pass: null,
                    seed: 77,
                    provider: 'comfyui',
                    style_loras: [],
                  },
                  created_at: '2026-12-02T00:30:00Z',
                },
              ],
            },
            {
              shot_id: 'shot-2',
              shot_code: 'ep01-s02',
              target_seconds: 4,
              summary: '待人工核对镜头',
              can_retake: false,
              retake_blocker: {
                code: 'M4_SHOT_NEEDS_REVIEW',
                message: '该镜存在待人工核对的外部提交（UNKNOWN），请先到③完成对账，不能盲目重发。',
              },
              latest_job: {
                id: 'job-3',
                status: 'NEEDS_REVIEW',
                provider: 'comfyui',
                created_at: '2026-12-02T01:10:00Z',
              },
              passed_jobs: [],
            },
          ],
          deliveries: [],
        },
      ],
      readiness: {} as M4Overview['readiness'],
    };

    activeStub = new StudioStub([
      { method: 'GET', pattern: /manual4\/projects\/p-ux\/delivery\/state$/, respond: () => jsonResponse(deliveryState) },
      {
        method: 'POST',
        pattern: /manual4\/projects\/p-ux\/jobs\/job-1\/open-folder$/,
        respond: () => jsonResponse({ folder: 'D:\\Shine\\jobs', file: 'D:\\Shine\\jobs\\ep01-s01.mp4' }),
      },
      {
        method: 'POST',
        pattern: /manual4\/projects\/p-ux\/shots\/shot-1\/retake$/,
        respond: (_u, init) => {
          retakePayload = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
          return jsonResponse({ run: { id: 'run-retake-1', status: 'PENDING', jobs: [] }, state: {} }, 201);
        },
      },
    ]);

    render(
      <DeliveryStagePage
        overview={BASE_OVERVIEW}
        onRefresh={async () => {}}
        onGoToProduction={() => {
          wentToProduction += 1;
        }}
      />,
    );

    // Completed shot renders inline video preview pointing to latest passed job
    const videoEl = (await screen.findByLabelText('预览 ep01-s01 已完成视频')) as HTMLVideoElement;
    expect(videoEl.getAttribute('src')).toBe('/api/v1/manual4/projects/p-ux/jobs/job-2/media');

    // Switching version dropdown immediately switches preview video src and folder target
    await user.selectOptions(screen.getByLabelText('ep01-s01 选用通过产物'), 'job-1');
    const switchedVideo = screen.getByLabelText('预览 ep01-s01 已完成视频') as HTMLVideoElement;
    expect(switchedVideo.getAttribute('src')).toBe('/api/v1/manual4/projects/p-ux/jobs/job-1/media');

    await user.click(screen.getByRole('button', { name: /打开镜头目录/ }));
    await waitFor(() => expect(activeStub?.callsOf('POST', /jobs\/job-1\/open-folder$/)).toHaveLength(1));

    // Retake opens confirmation dialog with bumped seed and submits via single /shots/{id}/retake executor
    const retakeButtons = screen.getAllByRole('button', { name: /重制此镜/ });
    expect(retakeButtons[0]).toBeEnabled();
    expect(retakeButtons[1]).toBeDisabled();
    await user.click(retakeButtons[0]);

    const dialog = await screen.findByRole('alertdialog', { name: '确认重制 ep01-s01' });
    expect(dialog).toHaveTextContent('原有通过视频完整保留');
    const seedInput = screen.getByLabelText('ep01-s01 重制随机种子');
    expect(seedInput).toHaveValue(78);

    await user.click(screen.getByRole('button', { name: '确认重制此镜' }));
    await waitFor(() => expect(retakePayload).not.toBeNull());
    expect(retakePayload).toMatchObject({
      scope_kind: 'shot',
      scope_target_ids: ['shot-1'],
      variant_id: 'h3-ref2va-int8-convrot',
      accelerator_id: 'pdd8',
      resolution_scale: 0.75,
      seed: 78,
      provider: 'comfyui',
    });

    // NEEDS_REVIEW shot shows server blocker and offers navigation to Stage 3
    expect(screen.getByText(/该镜存在待人工核对的外部提交/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '去③调整 / 处理' }));
    expect(wentToProduction).toBe(1);
  });

  it('阶段④在部分镜次完成时支持手动勾选与调序组合成片', async () => {
    const { DeliveryStagePage } = await import('../manual4/pages/DeliveryStagePage');
    const user = userEvent.setup();
    let assembleBody: Record<string, unknown> | null = null;

    const partialState = {
      confirmed_revision: { id: 'sb-1', revision: 1 },
      has_active_run: false,
      deliveries: [],
      episodes: [
        {
          id: 'ep-1',
          episode_no: 1,
          episode_code: 'ep01',
          title: '第 1 集',
          ready_to_assemble: false,
          passed_shots_count: 2,
          can_assemble_selected: true,
          shots: [
            {
              shot_id: 'shot-1',
              shot_code: 'ep01-s01',
              target_seconds: 5,
              summary: '第一镜',
              can_retake: true,
              retake_blocker: null,
              passed_jobs: [
                {
                  id: 'job-1',
                  output_sha256: 'a'.repeat(64),
                  measured_duration_s: 5,
                  provider: 'comfyui',
                  media_url: '/api/v1/manual4/projects/p-ux/jobs/job-1/media',
                  created_at: '',
                },
              ],
            },
            {
              shot_id: 'shot-2',
              shot_code: 'ep01-s02',
              target_seconds: 5,
              summary: '第二镜（尚未拍）',
              can_retake: false,
              retake_blocker: null,
              passed_jobs: [],
            },
            {
              shot_id: 'shot-3',
              shot_code: 'ep01-s03',
              target_seconds: 5,
              summary: '第三镜',
              can_retake: true,
              retake_blocker: null,
              passed_jobs: [
                {
                  id: 'job-3',
                  output_sha256: 'c'.repeat(64),
                  measured_duration_s: 5,
                  provider: 'comfyui',
                  media_url: '/api/v1/manual4/projects/p-ux/jobs/job-3/media',
                  created_at: '',
                },
              ],
            },
          ],
          deliveries: [],
        },
      ],
      readiness: {} as M4Overview['readiness'],
    };

    activeStub = new StudioStub([
      { method: 'GET', pattern: /manual4\/projects\/p-ux\/delivery\/state$/, respond: () => jsonResponse(partialState) },
      {
        method: 'POST',
        pattern: /manual4\/projects\/p-ux\/episodes\/ep-1\/deliveries\/assemble$/,
        respond: (_u, init) => {
          assembleBody = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
          return jsonResponse(
            {
              delivery: {
                id: 'deliv-custom',
                project_id: 'p-ux',
                run_id: 'run-1',
                episode_id: 'ep-1',
                version: 1,
                status: 'DELIVERED',
                shots_digest: 'd'.repeat(64),
                edl_json: [],
                included_shot_codes: ['ep01-s03', 'ep01-s01'],
                is_partial: true,
                sha256: 'e'.repeat(64),
                byte_size: 2048,
                duration_s: 10,
                width: 672,
                height: 384,
                fps: 24,
                is_mock: false,
                has_subtitles: true,
                media_url: '/api/v1/manual4/projects/p-ux/deliveries/deliv-custom/media',
                subtitle_url: null,
                acceptance: null,
                created_at: '',
              },
              state: partialState,
            },
            201,
          );
        },
      },
    ]);

    render(<DeliveryStagePage overview={BASE_OVERVIEW} onRefresh={async () => {}} />);

    // Completed shots 1 & 3 are pre-checked; unpassed shot 2 checkbox is disabled
    const cb1 = (await screen.findByLabelText('勾选 ep01-s01 加入成片组合')) as HTMLInputElement;
    const cb2 = screen.getByLabelText('勾选 ep01-s02 加入成片组合') as HTMLInputElement;
    const cb3 = screen.getByLabelText('勾选 ep01-s03 加入成片组合') as HTMLInputElement;
    expect(cb1.checked).toBe(true);
    expect(cb2.disabled).toBe(true);
    expect(cb3.checked).toBe(true);

    // Move shot 3 ahead of shot 1, then assemble selected 2 shots
    await user.click(screen.getByRole('button', { name: '前移 ep01-s03' }));
    const asmBtn = screen.getByRole('button', { name: '合成已选 2 镜成片' });
    expect(asmBtn).toBeEnabled();
    await user.click(asmBtn);

    await waitFor(() => expect(assembleBody).not.toBeNull());
    expect(assembleBody).toMatchObject({
      shot_ids: ['shot-3', 'shot-1'],
      include_subtitles: false,
      burn_subtitles: false,
    });

    // Clearing selection disables assemble button cleanly
    await user.click(screen.getByRole('button', { name: '清空勾选' }));
    expect(screen.getByRole('button', { name: '请先勾选已完成镜次' })).toBeDisabled();
  });
});
