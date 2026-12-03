import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';
import { AssetsWorkspace } from '../asset-center/AssetsWorkspace';

const apiMock = vi.hoisted(() => ({
  createImageJobs: vi.fn(async (_body: Record<string, unknown>) => ({ items: [], notice: '本机验证样例已建立。' })),
  createVoiceJob: vi.fn(async (_body: Record<string, unknown>) => ({
    item: { id: 'voice-task-1', kind: 'voice', mode: 'DESIGN', status: 'QUEUED', state_version: 0,
      error_code: null, external_outcome: 'NOT_SENT', external_prompt_id: null, result_version_id: null,
      capability: null, candidate_index: null, attempts: [], created_at: '', updated_at: '' },
    capability: {}, notice: '声音任务已恢复。',
  })),
  saveProjectAssetToLibrary: vi.fn(async () => ({ id: 'library-1', title: 'locked' })),
  listLibraryAssets: vi.fn(async () => ({ items: [] as unknown[], limit: 100, offset: 0 })),
  listLibraryVoices: vi.fn(async () => ({ items: [] as unknown[] })),
  getLibraryAsset: vi.fn(async (_id: string): Promise<unknown> => { throw new Error('asset not found'); }),
  grantVersionPromotion: vi.fn(async () => ({ grant_id: 'grant-1', snapshot: 'version-snapshot', expires_at: '2026-11-09' })),
  promoteLibraryVersion: vi.fn(async () => ({})),
  assignLibraryVersion: vi.fn(async (_body: Record<string, unknown>) => ({
    id: 'assignment-1', project_id: 'project-a', title: 'Portrait', role: 'character',
    entity_id: '林岚', usage_scope: 'project', project_asset_id: 'project-asset-1',
  })),
  getVisualFacts: vi.fn(async (_id: string) => ({
    project_id: 'p1', project_title: '雾港', film_style: 'cel-shaded', film_type: 'animation',
    world: '中世纪欧洲，人物着长袍皮甲。', style_version: 1,
  })),
  getCapabilities: vi.fn(async (): Promise<Record<string, unknown>> => ({
    workspaces: ['director', 'assets'],
    image_capabilities: {
      ...Object.fromEntries(['T2I', 'I2I', 'INPAINT', 'MULTIREF', 'WARDROBE', 'RGBA'].map((mode) => [
        `QWEN_IMAGE_${mode}`, { state: 'PENDING_LOCAL_VALIDATION', can_generate: false, can_validate: mode === 'T2I', reason: '本机验证尚未完成。' },
      ])),
      MOSS_KREA2_T2I: { state: 'PENDING_LOCAL_VALIDATION', can_generate: false, can_validate: true, reason: '需要三类小样。' },
    },
    voice_capabilities: { TTS_MANDARIN: { state: 'PENDING_LOCAL_VALIDATION', reason: '本机验证尚未完成。' } },
    t2i_runtime: {},
  })),
}));

vi.mock('../asset-center/api', () => ({
  createImageJobs: apiMock.createImageJobs,
  createVoiceJob: apiMock.createVoiceJob,
  saveProjectAssetToLibrary: apiMock.saveProjectAssetToLibrary,
  listLibraryAssets: apiMock.listLibraryAssets,
  listLibraryVoices: apiMock.listLibraryVoices,
  getLibraryAsset: apiMock.getLibraryAsset,
  grantVersionPromotion: apiMock.grantVersionPromotion,
  promoteLibraryVersion: apiMock.promoteLibraryVersion,
  assignLibraryVersion: apiMock.assignLibraryVersion,
  getVisualFacts: apiMock.getVisualFacts,
  getCapabilities: apiMock.getCapabilities,
  listAssignments: vi.fn(async () => ({ items: [] })),
  getLibraryTask: vi.fn(async () => { throw new Error('task not found'); }),
}));

it('切换到 MOSS 后限制创作模式，并提交独立验证参数', async () => {
  const user = userEvent.setup();
  render(<AssetsWorkspace page="images" onNavigate={vi.fn()} onWorkspace={vi.fn()}
    projects={[]} projectId="" projectAssets={[]} />);
  const qwen = screen.getByRole('button', { name: 'Qwen-Image 2.1 标准' });
  expect(qwen).toHaveAttribute('aria-pressed', 'true');
  await user.click(screen.getByRole('button', { name: /局部修订/ }));
  const moss = screen.getByRole('button', { name: 'MOSS + Krea 2 电影质感' });
  await user.click(moss);
  expect(moss).toHaveAttribute('aria-pressed', 'true');
  for (const name of ['局部修订', '多图合成', '人物穿戴', '透明背景']) {
    expect(screen.getByRole('button', { name })).toBeDisabled();
  }
  await user.click(screen.getByRole('button', { name: '质感精修' }));
  expect(screen.queryByRole('switch', { name: '启用角色定妆照生成' })).toBeNull();
  await user.click(screen.getByRole('button', { name: '文生图' }));
  await user.click(screen.getByRole('button', { name: '强质感 0.48' }));
  expect(screen.getByRole('slider', { name: '精修强度' })).toHaveValue('0.48');
  await user.click(screen.getByRole('checkbox', { name: 'MOSS 4 步快速起底' }));
  await user.type(screen.getByRole('textbox', { name: '画面描述' }), 'An actor in a neutral studio.');
  await user.click(await screen.findByRole('button', { name: '运行一次本机验证样例' }));
  expect(apiMock.createImageJobs).toHaveBeenCalledWith(expect.objectContaining({
    mode: 'T2I', image_engine: 'moss_krea2', validation_only: true,
    engine_params: { refiner_denoise: 0.48, moss_variant: 'sft', use_moss_fast_lora: true },
  }));
  await user.click(qwen);
  expect(screen.getByRole('button', { name: '多图合成' })).toBeEnabled();
});

it('MOSS 节点枚举缺口展示 invalid_options，且 2K 角色五视图受 MOSS_KREA2_2K 门禁约束', async () => {
  apiMock.getCapabilities.mockResolvedValueOnce({
    workspaces: ['director', 'assets'],
    image_capabilities: {
      MOSS_KREA2_T2I: {
        state: 'PENDING_LOCAL_VALIDATION', can_generate: false, can_validate: false, reason: '缺少原生节点枚举。',
        blockers: [{
          code: 'IMAGE_GRAPH_NOT_VERIFIED',
          stages: { moss_stage1: { invalid_options: [{ node_id: '552', input: 'type', value: 'moss_image' }] } },
        }],
      },
      MOSS_KREA2_2K: { state: 'PENDING_LOCAL_VALIDATION', can_generate: false, can_validate: true, reason: '2K 尚未验证。' },
    },
    image_engines: {
      default_engine: 'qwen_image_2_1',
      engines: {
        qwen_image_2_1: { label: 'Qwen-Image 2.1 标准', supported_modes: ['T2I', 'I2I'], runtime: {} },
        moss_krea2: {
          label: 'MOSS + Krea 2 电影质感', supported_modes: ['T2I', 'I2I'], runtime: {},
          sheet_capabilities: {
            character: { state: 'READY', can_generate: true, can_validate: false, reason: '已就绪。' },
            scene: { state: 'READY', can_generate: true, can_validate: false, reason: '已就绪。' },
          },
        },
      },
    },
    voice_capabilities: {},
    t2i_runtime: {},
  });
  const user = userEvent.setup();
  render(<AssetsWorkspace page="images" onNavigate={vi.fn()} onWorkspace={vi.fn()}
    projects={[]} projectId="" projectAssets={[]} />);
  await user.click(screen.getByRole('button', { name: 'MOSS + Krea 2 电影质感' }));
  expect(await screen.findByText(/type=moss_image/)).toBeInTheDocument();
  await user.click(screen.getByRole('checkbox', { name: '生成角色五视图定妆照' }));
  const widthInput = screen.getByRole('spinbutton', { name: '宽度（像素）' });
  await user.clear(widthInput);
  await user.type(widthInput, '2048');
  expect(screen.getByText('2K 尚未验证。')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '等待本机能力验证' })).toBeDisabled();
});

afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.clearAllMocks();
  // 列表默认实现必须复位：clearAllMocks 只清调用记录，不清实现，
  // 否则某个用例塞进去的素材会漏到下一个用例里。
  apiMock.listLibraryAssets.mockResolvedValue({ items: [], limit: 100, offset: 0 });
  window.history.replaceState(null, '', '/');
});

it('本机候选可以直接进行人工晋升', async () => {
  const version = {
    id: 'version-1', ordinal: 1, parent_version_id: null, filename: 'portrait.png', kind: 'image',
    content_type: 'image/png', content_sha256: 'a'.repeat(64), byte_size: 10, width: 32, height: 32,
    duration_s: null, source_mode: 'T2I', prompt: 'portrait', workflow_revision_hash: 'hash',
    rights_snapshot_hash: 'rights-snapshot', references_manifest: [],
    rights: { id: 'rights-1', status: 'DECLARED', license_kind: 'QWEN_RESEARCH_ONLY', allowed_project_ids: [],
      permitted_uses: ['research'], commercial_allowed: false, expires_at: null, revoked_at: null },
    provenance: {}, qc: { technical: 'pass' }, status: 'READY_FOR_REVIEW', is_mock: false,
    media_url: '/api/v1/asset-center/versions/version-1/media',
  };
  const asset = { id: 'asset-1', title: 'Portrait', kind: 'image', category: 'character', tags: [], collection: null,
    favorite: false, status: 'ACTIVE', state_version: 1, version_count: 1, current_version: null, versions: [version] };
  apiMock.listLibraryAssets.mockResolvedValueOnce({ items: [asset], limit: 100, offset: 0 });
  apiMock.getLibraryAsset.mockResolvedValue(asset);
  const user = userEvent.setup();
  render(
    <AssetsWorkspace page="library" onNavigate={vi.fn()} onWorkspace={vi.fn()}
      projects={[{ id: 'project-a', title: '作品 A' } as never]} projectId="" projectAssets={[]} />,
  );

  await user.click(await screen.findByRole('button', { name: /Portrait/ }));
  expect(await screen.findByRole('img', { name: 'Portrait V1 预览' })).toHaveAttribute('src', version.media_url);
  await user.click(await screen.findByRole('button', { name: /检查并人工晋升/ }));
  await waitFor(() => expect(apiMock.promoteLibraryVersion).toHaveBeenCalledWith('version-1',
    { grant_id: 'grant-1', snapshot: 'version-snapshot', evidence: expect.any(String) }));
});

it('可以直接收藏已锁定的项目素材', async () => {
  apiMock.saveProjectAssetToLibrary.mockClear();
  const user = userEvent.setup();
  const projectAsset = {
    id: 'asset-1', project_id: 'project-1', filename: 'portrait.png', sha256: 'a'.repeat(64),
    kind: 'image', role: 'character', tags: [], approved: true, locked: true,
  } as never;
  render(
    <AssetsWorkspace
      page="assignments"
      onNavigate={vi.fn()}
      onWorkspace={vi.fn()}
      projects={[]}
      projectId="project-1"
      projectAssets={[projectAsset]}
    />,
  );

  const saveButton = await screen.findByRole('button', { name: '收藏到全局库' });
  await user.click(saveButton);
  await waitFor(() => expect(apiMock.saveProjectAssetToLibrary).toHaveBeenCalledWith('project-1', 'asset-1', { title: 'portrait', category: 'character', tags: [] }));
});

it('直接进入项目分配页：作品异步到达后也能真的分配到作品', async () => {
  // 症状：全新会话直接打开 #a/assignments 时，App 传入的 projectId 为空、
  // 作品列表随后才异步到达；「目标作品」看着已选（浏览器回落的第一项），
  // 但 state 是空串，点「分配到作品」不发任何请求。
  apiMock.assignLibraryVersion.mockClear();
  const promoted = {
    id: 'asset-1', title: 'Portrait', kind: 'image', category: 'character', tags: [],
    collection: null, favorite: false, status: 'ACTIVE', state_version: 1, version_count: 1,
    current_version: { id: 'version-1', ordinal: 1, status: 'PROMOTED', is_mock: false },
    versions: [],
  };
  apiMock.listLibraryAssets.mockResolvedValue({ items: [promoted], limit: 100, offset: 0 });
  const user = userEvent.setup();
  const { rerender } = render(
    <AssetsWorkspace page="assignments" onNavigate={vi.fn()} onWorkspace={vi.fn()}
      projects={[]} projectId="" projectAssets={[]} />,
  );
  // 作品列表在首帧之后才到达。
  rerender(
    <AssetsWorkspace page="assignments" onNavigate={vi.fn()} onWorkspace={vi.fn()}
      projects={[{ id: 'project-a', title: '作品 A' } as never]} projectId="" projectAssets={[]} />,
  );

  await waitFor(() => expect(screen.getByLabelText('目标作品')).toHaveDisplayValue('作品 A'));
  await user.selectOptions(await screen.findByLabelText('全局素材版本'), 'version-1');
  await user.type(screen.getByPlaceholderText('例如：林岚'), '林岚');
  await user.click(screen.getByRole('button', { name: '分配到作品' }));

  await waitFor(() => expect(apiMock.assignLibraryVersion).toHaveBeenCalledTimes(1));
  expect(apiMock.assignLibraryVersion.mock.calls[0][0]).toMatchObject({
    project_id: 'project-a', library_version_id: 'version-1', entity_id: '林岚',
  });
  expect(await screen.findByText(/已分配到作品/)).toBeInTheDocument();
});

it('用户手动切换目标作品后，作品列表再次到达也不会把选择弹回第一项', async () => {
  // 回填必须读当前值：作品列表每来一次就重算的话，用户刚选好的作品会被弹回第一项。
  const promoted = {
    id: 'asset-1', title: 'Portrait', kind: 'image', category: 'character', tags: [],
    collection: null, favorite: false, status: 'ACTIVE', state_version: 1, version_count: 1,
    current_version: { id: 'version-1', ordinal: 1, status: 'PROMOTED', is_mock: false },
    versions: [],
  };
  apiMock.listLibraryAssets.mockResolvedValue({ items: [promoted], limit: 100, offset: 0 });
  const makeProjects = () => ([
    { id: 'project-a', title: '作品 A' } as never,
    { id: 'project-b', title: '作品 B' } as never,
  ]);
  const view = (projects: unknown[]) => (
    <AssetsWorkspace page="assignments" onNavigate={vi.fn()} onWorkspace={vi.fn()}
      projects={projects as never} projectId="" projectAssets={[]} />
  );
  const user = userEvent.setup();
  const { rerender } = render(view(makeProjects()));

  const select = await screen.findByLabelText('目标作品');
  await user.selectOptions(select, 'project-b');
  expect(select).toHaveValue('project-b');
  // 已选中时不再显示「请选择作品」这个占位项。
  expect(screen.queryByRole('option', { name: '请选择作品' })).toBeNull();

  // 作品列表随后又到达一次（新的数组引用）：回填不得改掉用户的选择。
  rerender(view(makeProjects()));
  await waitFor(() => expect(screen.getByLabelText('目标作品')).toHaveValue('project-b'));
});

it('素材中心可以在没有影视项目时独立打开并进入图片工坊', async () => {
  const onNavigate = vi.fn();
  const user = userEvent.setup();
  render(
    <AssetsWorkspace
      page="home"
      onNavigate={onNavigate}
      onWorkspace={vi.fn()}
      projects={[]}
      projectId=""
      projectAssets={[]}
    />,
  );

  expect(await screen.findByText('不需要先创建影视项目')).toBeInTheDocument();
  expect(await screen.findByText('素材库是空的。可以先在图片工坊导入一张图片。')).toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: '图片工坊' }));
  expect(onNavigate).toHaveBeenCalledWith('images');
  expect(window.location.hash).toBe('#a/images');
});

it('切回文生图时不会隐藏或静默提交保留的参考图', async () => {
  localStorage.setItem('shine-assets-image-draft-v1', JSON.stringify({
    references: [{ id: 'source', filename: 'source.png', sha256: 'a'.repeat(64), width: 32, height: 32,
      media_url: '/source', rights_id: 'rights-1', role: 'canvas', order: 0 }],
    maskMedia: null,
  }));
  const user = userEvent.setup();
  render(<AssetsWorkspace page="images" onNavigate={vi.fn()} onWorkspace={vi.fn()}
    projects={[]} projectId="" projectAssets={[]} />);

  expect(await screen.findByText('文生图不会使用参考图')).toBeInTheDocument();
  await user.type(screen.getByPlaceholderText(/例如：雨后的老街/), '一盏红色纸灯');
  const submit = screen.getByRole('button', { name: '运行一次本机验证样例' });
  expect(submit).toBeDisabled();
  expect(apiMock.createImageJobs).not.toHaveBeenCalled();
});

it('刷新后恢复局部修订底图、遮罩、模式和提示词', async () => {
  localStorage.setItem('shine-assets-image-draft-v1', JSON.stringify({
    mode: 'INPAINT', title: '窗边灯光', prompt: '只修改窗边灯光', category: 'scene',
    width: 32, height: 32, candidateCount: 1, transparent: false, targetAssetId: '',
    references: [{ id: 'source', filename: 'source.png', sha256: 'a'.repeat(64), width: 32, height: 32,
      media_url: '/source', rights_id: 'rights-1', role: 'canvas', order: 0 }],
    maskMedia: { id: 'mask-1', filename: 'shine-mask.png', sha256: 'b'.repeat(64), width: 32, height: 32,
      media_url: '/mask', rights_id: 'rights-2', role: 'mask', order: 0 },
  }));
  render(<AssetsWorkspace page="images" onNavigate={vi.fn()} onWorkspace={vi.fn()} projects={[]} projectId="" projectAssets={[]} />);

  expect(await screen.findByLabelText('修改指令')).toHaveValue('只修改窗边灯光');
  expect(screen.getByText('真实遮罩已保存：32 × 32 像素')).toBeInTheDocument();
  await waitFor(() => expect(JSON.parse(localStorage.getItem('shine-assets-image-draft-v1') ?? '{}').maskMedia.id).toBe('mask-1'));
});

it('断网后的图片恢复沿用同一幂等键，避免重复创建候选任务', async () => {
  apiMock.createImageJobs.mockClear();
  apiMock.createImageJobs
    .mockRejectedValueOnce(new Error('网络暂时不可用'))
    .mockResolvedValueOnce({ items: [], notice: '已恢复同一任务。' });
  const user = userEvent.setup();
  render(<AssetsWorkspace page="images" onNavigate={vi.fn()} onWorkspace={vi.fn()} projects={[]} projectId="" projectAssets={[]} />);

  await user.type(await screen.findByLabelText('画面描述'), '纸灯笼');
  await user.click(screen.getByRole('button', { name: '运行一次本机验证样例' }));
  expect(await screen.findByText('网络暂时不可用')).toBeInTheDocument();
  const firstRequest = apiMock.createImageJobs.mock.calls[0][0];
  const idempotencyKey = firstRequest.idempotency_key;
  expect(idempotencyKey).toBeTruthy();

  await user.click(screen.getByRole('button', { name: '核对并恢复上次请求' }));
  await waitFor(() => expect(apiMock.createImageJobs).toHaveBeenCalledTimes(2));
  expect(apiMock.createImageJobs.mock.calls[1][0]).toMatchObject({
    idempotency_key: idempotencyKey,
    prompt: '纸灯笼',
    validation_only: true,
  });
  expect(localStorage.getItem('shine-assets-pending-image-intent-v1')).toBeNull();
  expect(await screen.findByText('已按同一幂等请求恢复任务；不会重复创建生成任务。')).toBeInTheDocument();
});

it('生成请求未完成时禁用重复点击', async () => {
  apiMock.createImageJobs.mockClear();
  let finishRequest!: (value: any) => void;
  apiMock.createImageJobs.mockImplementationOnce(() => new Promise((resolve) => { finishRequest = resolve; }));
  const user = userEvent.setup();
  render(<AssetsWorkspace page="images" onNavigate={vi.fn()} onWorkspace={vi.fn()} projects={[]} projectId="" projectAssets={[]} />);

  await user.type(await screen.findByLabelText('画面描述'), '蓝色雨伞');
  await user.click(screen.getByRole('button', { name: '运行一次本机验证样例' }));
  const busyButton = await screen.findByRole('button', { name: /正在保存请求/ });
  expect(busyButton).toBeDisabled();
  await user.click(busyButton);
  expect(apiMock.createImageJobs).toHaveBeenCalledTimes(1);
  finishRequest({ items: [], notice: '请求已保存。' });
  expect(await screen.findByText('请求已保存。')).toBeInTheDocument();
});

it('刷新后的声音任务恢复使用原幂等键', async () => {
  apiMock.createVoiceJob.mockClear();
  const body = {
    mode: 'DESIGN', title: '新音色 预览', character: '新音色', description: '',
    text: '你好，欢迎来到我的故事。', reference_text: '', reference_media_id: null,
    voice_profile_id: null, speed: 1, pause: 0, emotion: 'neutral',
  };
  localStorage.setItem('shine-assets-pending-voice-intent-v1', JSON.stringify({
    idempotency_key: 'voice-request-pending-0001', fingerprint: JSON.stringify(body), body,
  }));
  const user = userEvent.setup();
  render(<AssetsWorkspace page="voices" onNavigate={vi.fn()} onWorkspace={vi.fn()} projects={[]} projectId="" projectAssets={[]} />);

  await user.click(await screen.findByRole('button', { name: '核对并恢复上次请求' }));
  await waitFor(() => expect(apiMock.createVoiceJob).toHaveBeenCalledTimes(1));
  expect(apiMock.createVoiceJob.mock.calls[0][0]).toMatchObject({ idempotency_key: 'voice-request-pending-0001', text: body.text });
  expect(localStorage.getItem('shine-assets-pending-voice-intent-v1')).toBeNull();
  expect(JSON.parse(localStorage.getItem('shine-assets-recent-tasks') ?? '[]')[0]).toMatchObject({ id: 'voice-task-1', kind: 'voice' });
});

it('选择人物穿戴时自动把首张底图映射为人物槽位', async () => {
  localStorage.setItem('shine-assets-image-draft-v1', JSON.stringify({
    references: [
      { id: 'person', filename: 'person.png', sha256: 'a'.repeat(64), width: 32, height: 32, media_url: '/person', rights_id: 'r1', role: 'canvas', order: 0 },
      { id: 'shirt', filename: 'shirt.png', sha256: 'b'.repeat(64), width: 32, height: 32, media_url: '/shirt', rights_id: 'r2', role: 'garment', order: 1 },
    ],
    maskMedia: null,
  }));
  const user = userEvent.setup();
  render(
    <AssetsWorkspace
      page="images"
      onNavigate={vi.fn()}
      onWorkspace={vi.fn()}
      projects={[]}
      projectId=""
      projectAssets={[]}
    />,
  );

  await user.click(screen.getByRole('button', { name: /人物穿戴/ }));
  const firstRole = await screen.findByLabelText('第 1 张图片用途');
  await waitFor(() => expect(firstRole).toHaveValue('subject'));
  expect(firstRole).toHaveDisplayValue('人物主体');
});

it('选中作品时文生图继承导演风格/类型/时代并随请求发送 project_id', async () => {
  apiMock.createImageJobs.mockClear();
  const user = userEvent.setup();
  render(<AssetsWorkspace page="images" onNavigate={vi.fn()} onWorkspace={vi.fn()}
    projects={[]} projectId="p1" projectAssets={[]} />);

  expect(await screen.findByText(/继承当前作品《雾港》的导演风格与类型/)).toBeInTheDocument();
  expect(screen.getByText(/动画/)).toBeInTheDocument();
  expect(screen.getByText(/中世纪欧洲/)).toBeInTheDocument();
  await user.type(screen.getByLabelText('画面描述'), '罗兰，青年男性，短发');
  await user.click(screen.getByRole('button', { name: '运行一次本机验证样例' }));
  await waitFor(() => expect(apiMock.createImageJobs).toHaveBeenCalledTimes(1));
  expect(apiMock.createImageJobs.mock.calls[0][0]).toMatchObject({ project_id: 'p1', mode: 'T2I' });
});

it('未选中作品时不读取也不注入项目风格', async () => {
  apiMock.getVisualFacts.mockClear();
  render(<AssetsWorkspace page="images" onNavigate={vi.fn()} onWorkspace={vi.fn()}
    projects={[]} projectId="" projectAssets={[]} />);
  await screen.findByLabelText('画面描述');
  expect(apiMock.getVisualFacts).not.toHaveBeenCalled();
  expect(screen.queryByText(/继承当前作品/)).not.toBeInTheDocument();
});

it('本机验证按钮提交单个 validation_only 样例', async () => {
  apiMock.createImageJobs.mockClear();
  const user = userEvent.setup();
  render(
    <AssetsWorkspace page="images" onNavigate={vi.fn()} onWorkspace={vi.fn()} projects={[]} projectId="" projectAssets={[]} />,
  );

  await user.type(await screen.findByLabelText('画面描述'), 'a paper lantern');
  await user.click(screen.getByRole('button', { name: '运行一次本机验证样例' }));
  await waitFor(() => expect(apiMock.createImageJobs).toHaveBeenCalledTimes(1));
  expect(apiMock.createImageJobs.mock.calls[0][0]).toMatchObject({ validation_only: true, candidate_count: 1 });
  expect(await screen.findByText('本机验证样例已建立。')).toBeInTheDocument();
});
