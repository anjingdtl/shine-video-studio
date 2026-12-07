import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { SetupEnvironmentStatus } from '../components/SetupEnvironmentStatus';
import {
  DEFAULT_MOSS_ENGINE_PARAMS,
  ImageEngineSelector,
} from '../shared/ImageEngineSelector';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('MOSS + Krea 2 setup card and pipeline engine selector', () => {
  it('renders moss_krea2 capability card in SetupEnvironmentStatus and triggers onPrepare', async () => {
    const summary = {
      snapshot_version: 1,
      computed_at: '2026-12-03T12:00:00Z',
      project_id: null,
      installation: {
        selected: { root: 'F:/ComfyUI', instance_id: 'inst-1', port: 8188, source: 'adopted', reason: 'ok' },
        candidates: [],
        choice_required: false,
      },
      capabilities: {
        h3: {
          key: 'h3', label: 'H3 视频生成', state: 'READY', facts: { FILES_FOUND: true, FILES_VERIFIED: true },
          summary: '已就绪', next_step: null, missing_files: [],
          two_step: { files: { state: 'READY', label: '文件已就绪' }, run: { state: 'READY', label: '已验证可运行' } },
        },
        image: {
          key: 'image', label: '素材出图（Qwen-Image 2.1）', state: 'VERIFIED_RENDER',
          facts: { FILES_FOUND: true, FILES_VERIFIED: true, RENDER_VERIFIED: true },
          summary: '已验证', next_step: null, missing_files: [],
          two_step: { files: { state: 'READY', label: '文件已就绪' }, run: { state: 'READY', label: '已验证可运行' } },
        },
        moss_krea2: {
          key: 'moss_krea2', label: 'MOSS + Krea 2 电影质感出图', state: 'FOUND', optional: true,
          facts: { FILES_FOUND: true, FILES_VERIFIED: false },
          summary: '已找到资源，尚未核验并登记。',
          next_step: { code: 'FILES_NOT_VERIFIED', label: '核验已有文件', reason: '待核验', action: 'RECONCILE' },
          missing_files: [],
          two_step: {
            files: { state: 'UNVERIFIED', label: '文件已找到，待核验' },
            run: { state: 'BLOCKED', label: '跑不通', reason: '原生节点与验证小样未通过' },
          },
        },
      },
      progress: [],
      primary_capability: 'h3',
      action_required: null,
      blockers: [],
      preparation: { status: 'IDLE', task_id: null, current: null, steps: [] },
      manual_download_root: 'D:/Shine/data/comfyops/manual-downloads',
    };

    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify(summary), { status: 200, headers: { 'Content-Type': 'application/json' } }),
    );
    const onPrepare = vi.fn();

    render(<SetupEnvironmentStatus projectId="" onPrepare={onPrepare} />);

    expect(await screen.findByText('MOSS + Krea 2 电影质感出图')).toBeInTheDocument();
    const btn = await screen.findByRole('button', { name: /一键整备 MOSS \+ Krea 2/ });
    fireEvent.click(btn);
    expect(onPrepare).toHaveBeenCalledWith('moss_krea2', expect.objectContaining({ snapshot_version: 1 }));
  });

  it('switches engines and displays MOSS blockers with setup shortcut in ImageEngineSelector', async () => {
    const capPayload = {
      image_capabilities: {
        QWEN_IMAGE_T2I: { state: 'READY', can_generate: true, can_validate: true, reason: 'ok' },
        MOSS_KREA2_T2I: {
          state: 'PENDING_LOCAL_VALIDATION',
          can_generate: false,
          can_validate: true,
          reason: 'MOSS + Krea 2 文生图需要本机权重、原生节点与验证小样通过。',
          blockers: [{ code: 'IMAGE_MODEL_FILE_MISSING', filename: 'moss_image_base_int8_convrot.safetensors' }],
        },
      },
      voice_capabilities: {},
    };
    vi.spyOn(globalThis, 'fetch').mockImplementation(() => Promise.resolve(
      new Response(JSON.stringify(capPayload), { status: 200, headers: { 'Content-Type': 'application/json' } }),
    ));

    const onEngineChange = vi.fn();
    const onParamsChange = vi.fn();
    const onGoSetup = vi.fn();

    const { rerender } = render(
      <ImageEngineSelector
        engine="qwen_image_2_1"
        onEngineChange={onEngineChange}
        params={DEFAULT_MOSS_ENGINE_PARAMS}
        onParamsChange={onParamsChange}
        onGoSetup={onGoSetup}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: 'MOSS + Krea 2 电影质感' }));
    expect(onEngineChange).toHaveBeenCalledWith('moss_krea2');

    rerender(
      <ImageEngineSelector
        engine="moss_krea2"
        onEngineChange={onEngineChange}
        params={DEFAULT_MOSS_ENGINE_PARAMS}
        onParamsChange={onParamsChange}
        onGoSetup={onGoSetup}
      />,
    );

    expect(await screen.findByText(/moss_image_base_int8_convrot\.safetensors/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /前往「设置 → 制作环境」整备 MOSS \+ Krea 2/ }));
    expect(onGoSetup).toHaveBeenCalledTimes(1);
  });

  it('shows 整备中 while preparing and 已就绪 without forcing sample badge once READY', async () => {
    const summary = {
      snapshot_version: 2,
      computed_at: '2026-12-03T12:00:00Z',
      project_id: null,
      installation: {
        selected: { root: 'F:/ComfyUI', instance_id: 'inst-1', port: 8188, source: 'adopted', reason: 'ok' },
        candidates: [],
        choice_required: false,
      },
      capabilities: {
        moss_krea2: {
          key: 'moss_krea2',
          label: 'MOSS + Krea 2 电影质感出图',
          state: 'READY',
          optional: true,
          facts: { FILES_FOUND: true, FILES_VERIFIED: true, INSTANCE_BOUND: true, WORKFLOW_VALIDATED: true, RENDER_VERIFIED: false },
          summary: '权重与本机 ComfyUI 节点已就绪，可直接在素材中心与作品中使用。',
          next_step: null,
          missing_files: [],
          two_step: {
            files: { state: 'READY', label: '文件已就绪并核验' },
            run: { state: 'PREPARING', label: '后台整备中，完成后自动可用' },
          },
        },
      },
      progress: [],
      primary_capability: 'moss_krea2',
      action_required: null,
      blockers: [],
      preparation: { status: 'RUNNING', task_id: 't1', current: 'MOSS_VERIFY', steps: [] },
      manual_download_root: 'D:/Shine/data/comfyops/manual-downloads',
    };
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify(summary), { status: 200, headers: { 'Content-Type': 'application/json' } }),
    );
    render(<SetupEnvironmentStatus projectId="" />);
    expect(await screen.findByText('整备中')).toBeInTheDocument();
    expect(screen.queryByText('待验证小样')).not.toBeInTheDocument();

    // 整备完成且节点核对通过，直接显示「已就绪」，不再显示「待验证小样」卡住用户。
    cleanup();
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({
        ...summary,
        capabilities: {
          moss_krea2: {
            ...summary.capabilities.moss_krea2,
            two_step: { files: { state: 'READY', label: '文件已就绪并核验' }, run: { state: 'READY', label: '已验证可运行' } },
          },
        },
        preparation: { status: 'DONE', task_id: 't1', current: null, steps: [] },
      }), { status: 200, headers: { 'Content-Type': 'application/json' } }),
    );
    render(<SetupEnvironmentStatus projectId="" />);
    expect(await screen.findByText('已就绪')).toBeInTheDocument();
    expect(screen.queryByText('待验证小样')).not.toBeInTheDocument();
  });

  it('persists image engine and forwards engine + consented LLM on custom-prompt regeneration in M4', async () => {
    const { MaterialsStagePage } = await import('../manual4/pages/MaterialsStagePage');
    const { StudioStub, jsonResponse } = await import('./studioStub');

    const req = {
      id: 'req-bw',
      project_id: 'p-m4',
      storyboard_revision_id: 'sb-1',
      family: 'character',
      entity_name: '背嵬军骑兵',
      variant_name: '',
      canonical_key: '背嵬军骑兵',
      description: '随岳飞全速冲锋的精锐骑兵队列',
      shot_ids: ['shot-1'],
      status: 'pending',
      bound_asset_version_id: null,
      user_declined: false,
      bound_asset: null,
      candidates: [],
      reusable_assets: [],
    };
    const m4State = {
      confirmed_revision: { id: 'sb-1', revision: 1 },
      image_engine: 'moss_krea2',
      engine_params: { refiner_denoise: 0.48, moss_variant: 'sft', use_moss_fast_lora: false },
      requirements: [req],
      assets: [],
      shots: [],
      readiness: { blockers: [], summary: '', ready: false },
    };

    const stub = new StudioStub([
      { method: 'GET', pattern: /manual4\/projects\/p-m4\/materials\/requirements$/, respond: () => jsonResponse(m4State) },
      {
        method: 'GET',
        pattern: /manual4\/projects\/p-m4\/llm-options$/,
        respond: () => jsonResponse([
          { id: 'llm-1', name: 'Deepseek', provider: 'openai_compatible', model: 'deepseek-chat', base_url: 'https://api.deepseek.com', is_local: false },
        ]),
      },
      {
        method: 'GET',
        pattern: /asset-center\/capabilities/,
        respond: () => jsonResponse({
          image_capabilities: {
            QWEN_IMAGE_T2I: { state: 'READY', can_generate: true, can_validate: true, reason: 'ok' },
            MOSS_KREA2_T2I: { state: 'READY', can_generate: true, can_validate: true, reason: 'ok' },
          },
          voice_capabilities: {},
        }),
      },
      {
        method: 'POST',
        pattern: /manual4\/projects\/p-m4\/materials\/req-bw\/select-or-generate$/,
        respond: () => jsonResponse({ mode: 'generate', requirement_id: 'req-bw', asset: null, state: m4State }),
      },
    ]);

    try {
      render(
        <MaterialsStagePage
          overview={{ project: { id: 'p-m4', title: '尧山大战' } } as any}
          onRefresh={async () => {}}
          onNextStage={() => {}}
        />,
      );

      expect(await screen.findByRole('button', { name: /MOSS \+ Krea 2 生成/ })).toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: '自定义提示词' }));
      expect(await screen.findByPlaceholderText(/沿用当前选定的 MOSS \+ Krea 2 工作流生产/)).toBeInTheDocument();
      fireEvent.change(screen.getByLabelText('背嵬军骑兵 自定义生图提示词'), { target: { value: '宋朝背嵬军骑兵' } });
      expect(screen.queryByLabelText('授权发送素材描述至该远端模型编译英文视觉提示词')).toBeNull();
      fireEvent.click(screen.getByRole('button', { name: /MOSS \+ Krea 2 生成/ }));

      const calls = stub.callsOf('POST', /req-bw\/select-or-generate$/);
      expect(calls).toHaveLength(1);
      expect(calls[0].body).toMatchObject({
        mode: 'generate',
        prompt: '宋朝背嵬军骑兵',
        image_engine: 'moss_krea2',
        use_llm_prompt: true,
        llm_profile_id: 'llm-1',
        remote_consent: true,
      });
    } finally {
      stub.restore();
    }
  });

  it('unifies M4 Stage 3 enhancement options (second pass + RelayVSR 2X) and top shooting pause/resume controls', async () => {
    const { ScheduleProduceStagePage } = await import('../manual4/pages/ScheduleProduceStagePage');
    const { Manual4App } = await import('../manual4/Manual4App');
    const { StudioStub, jsonResponse } = await import('./studioStub');

    const overviewRunning = {
      project: { id: 'p-ctrl', title: '控制测试', description: '', language: 'Chinese', max_shot_seconds: 10, workflow_kind: 'manual4', created_at: '' },
      readiness: {
        project_id: 'p-ctrl', workflow_kind: 'manual4', next_stage: 'production', all_done: false,
        stages: [
          { key: 'storyboard', title: '① 人工分镜', done: true, status: 'done', blocker_count: 0, blockers: [], facts: {} },
          { key: 'materials', title: '② 素材生成', done: true, status: 'done', blocker_count: 0, blockers: [], facts: {} },
          { key: 'production', title: '③ 排片生产', done: false, status: 'active', blocker_count: 0, blockers: [], facts: { shots_total: 2, prompts_frozen: 2 } },
          { key: 'delivery', title: '④ 产出成片', done: false, status: 'pending', blocker_count: 1, blockers: [], facts: {} },
        ],
        can_confirm_storyboard: true, can_start_production: true, can_assemble_delivery: false, summary: {},
      },
      worker_online: true,
      gpu: { busy: true, active_leases: [], reconcile_required: [] },
      production_progress: {
        run_id: 'run-1', status: 'RUNNING', scope_kind: 'project', provider: 'comfyui',
        phase: 'RENDERING', phase_label: 'H3 正在渲染视频', is_working: true, progress_pct: 28,
        total_jobs: 2, passed_jobs: 0, failed_jobs: 0, needs_review_jobs: 0, queued_jobs: 1,
        current_shot_no: 1, active_job: { id: 'j1', shot_id: 's1', shot_code: 'ep01-s01', status: 'RUNNING', ordinal: 0 },
      },
      recent_events: [],
    };
    const prodState = {
      confirmed_revision: { id: 'sb1', revision: 1 },
      promoted_assets: [],
      episodes: [{ id: 'ep1', episode_no: 1, episode_code: 'ep01', title: '第1集', planned_total_seconds: 10, shots: [] }],
      runs: [],
      options: {
        variants: [{ variant_id: 'h3-ref2va-int8-convrot', label: 'INT8', verified: true, lora_supported: true, accelerators: ['native20'] }],
        accelerators: [{ id: 'native20', steps: 20, requires_pdd: false, label: '原生 20 步', verified: true }],
        second_pass: { supported: true, recipes: ['h3-tail-refine-v1'], blockers: [] },
        upscale: [{ engine: 'relayvsr', variant: 'x2', enabled: true, status: 'AVAILABLE', blockers: [] }],
        frames: [{ orientation: 'landscape', aspect_ratio: '16:9', scale: 0.5, width: 672, height: 384 }],
      },
      readiness: overviewRunning.readiness,
    };

    const stub = new StudioStub([
      { method: 'GET', pattern: /manual4\/projects\/p-ctrl\/overview$/, respond: () => jsonResponse(overviewRunning) },
      { method: 'GET', pattern: /system\/status$/, respond: () => jsonResponse({ environment: { services_verified: true, capabilities: {} } }) },
      { method: 'GET', pattern: /manual4\/projects\/p-ctrl\/production\/state$/, respond: () => jsonResponse(prodState) },
      {
        method: 'POST',
        pattern: /manual4\/projects\/p-ctrl\/production\/runs\/run-1\/pause$/,
        respond: () => jsonResponse({ run: { id: 'run-1', status: 'PAUSE_REQUESTED', jobs: [] }, state: prodState }),
      },
      { method: 'POST', pattern: /manual4\/projects\/p-ctrl\/production\/snapshot\/preview$/, respond: () => jsonResponse({ snapshot_sha256: 'abc', items: [] }) },
    ]);

    try {
      const { unmount } = render(<Manual4App projectId="p-ctrl" initialStage="production" onBackToProjects={() => {}} />);
      const pauseBtn = await screen.findByRole('button', { name: /暂停拍摄/ });
      fireEvent.click(pauseBtn);
      expect(stub.callsOf('POST', /runs\/run-1\/pause$/)).toHaveLength(1);
      unmount();

      render(
        <ScheduleProduceStagePage
          overview={overviewRunning as any}
          onRefresh={async () => {}}
          onNextStage={() => {}}
        />,
      );
      expect(screen.queryByLabelText(/放大倍率/)).not.toBeInTheDocument();
      const relayCheckbox = await screen.findByLabelText(/RelayVSR 2 倍超分/);
      fireEvent.click(relayCheckbox);
      fireEvent.click(screen.getByRole('button', { name: /预览提交快照/ }));
      const snaps = stub.callsOf('POST', /production\/snapshot\/preview$/);
      expect(snaps).toHaveLength(1);
      expect((snaps[0].body as any).upscale).toMatchObject({ enabled: true, engine: 'relayvsr', variant: 'x2' });
    } finally {
      stub.restore();
    }
  });
});
