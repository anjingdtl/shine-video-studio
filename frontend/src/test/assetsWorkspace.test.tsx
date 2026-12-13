import { cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';
import { AssetsWorkspace } from '../asset-center/AssetsWorkspace';

const apiMock = vi.hoisted(() => {
  // 默认实现单独留一份：clearAllMocks 只清调用记录，某个用例换过的返回值
  // 必须在 afterEach 里显式换回来，否则会漏进后面的用例。
  const qwenSetup = {
    key: 'image', label: '素材出图（Qwen-Image 2.1）', state: 'VERIFIED_RENDER', optional: false,
    summary: '已经在本机真实生成并留证。', next_step: null,
    two_step: { files: { state: 'READY', label: '文件已就绪并核验' }, run: { state: 'READY', label: '已验证可运行' } },
  };
  const mossSetup = {
    key: 'moss_krea2', label: 'MOSS + Krea 2 电影质感出图', state: 'BOUND', optional: true,
    summary: 'MOSS + Krea 2 权重与节点已核对，尚需生成验证样片（三类文生图 + 质感精修）。',
    next_step: { code: 'TRIAL_NOT_RUN', label: '生成 MOSS + Krea 2 验证样片', reason: '真实小样会占用显存。', action: 'TRIAL' },
    two_step: { files: { state: 'READY', label: '文件已就绪并核验' }, run: { state: 'UNVERIFIED', label: '运行合同已核对，待真实试镜' } },
  };
  const defaultSetupCapabilities = async (): Promise<Record<string, unknown>> => ({
    image: qwenSetup,
    character_sheet: {
      key: 'character_sheet', label: '角色二视图定妆照', state: 'READY', optional: true,
      summary: '角色二视图定妆照权重已核验，可在人物素材生成中开启。', next_step: null,
      two_step: { files: { state: 'READY', label: '文件已就绪并核验' }, run: { state: 'READY', label: '权重已核验，可生成 16:9 角色二视图定妆照' } },
    },
    moss_krea2: mossSetup,
    moss_fast_lora: {
      key: 'moss_fast_lora', label: 'MOSS 4步加速 LoRA', state: 'MISSING', optional: true,
      summary: '本机还没有这套资源。', next_step: { code: 'FILES_MISSING', label: '补齐缺失文件', action: 'PREPARE_ENVIRONMENT' },
      two_step: { files: { state: 'MISSING', label: '缺 1 个文件' }, run: { state: 'BLOCKED', label: '跑不通' } },
    },
    moss_base: {
      key: 'moss_base', label: 'MOSS Base 底座权重', state: 'MISSING', optional: true,
      summary: '本机还没有这套资源。', next_step: { code: 'FILES_MISSING', label: '补齐缺失文件', action: 'PREPARE_ENVIRONMENT' },
      two_step: { files: { state: 'MISSING', label: '缺 1 个文件' }, run: { state: 'BLOCKED', label: '跑不通' } },
    },
  });
  const defaultCapabilities = async (): Promise<Record<string, unknown>> => ({
    workspaces: ['director', 'assets'],
    image_capabilities: {
      ...Object.fromEntries(['T2I', 'I2I', 'INPAINT', 'MULTIREF', 'WARDROBE', 'RGBA'].map((mode) => [
        `QWEN_IMAGE_${mode}`, {
          state: 'READY', can_generate: true, can_validate: true,
          reason: '与「基础配置」同一结论：已经在本机真实生成并留证。', setup: qwenSetup,
        },
      ])),
      MOSS_KREA2_T2I: {
        state: 'READY', can_generate: true, can_validate: true,
        reason: '与「基础配置」同一结论：MOSS + Krea 2 权重与节点已核对，尚需生成验证样片（三类文生图 + 质感精修）。',
        setup: mossSetup,
      },
      MOSS_KREA2_I2I_REFINE: {
        state: 'READY', can_generate: true, can_validate: true,
        reason: '与「基础配置」同一结论：MOSS + Krea 2 权重与节点已核对，尚需生成验证样片（三类文生图 + 质感精修）。',
        setup: mossSetup,
      },
    },
    voice_capabilities: {
      VOICE_DESIGN: { state: 'PENDING_LOCAL_VALIDATION', can_queue: false, reason: '本机声音模型服务尚未完成此工作流的真人工验收。' },
      VOICE_CLONE: { state: 'PENDING_LOCAL_VALIDATION', can_queue: false, reason: '声音克隆需本机声音模型服务。' },
      TTS_MANDARIN: { state: 'PENDING_LOCAL_VALIDATION', can_queue: false, reason: '本机验证尚未完成。' },
    },
    t2i_runtime: {},
  });
  const taskMissing = async (): Promise<unknown> => { throw new Error('task not found'); };
  return {
    defaultCapabilities, defaultSetupCapabilities, taskMissing,
  createImageJobs: vi.fn(async (_body: Record<string, unknown>) => ({ items: [], notice: '任务已排入本机生成队列。' })),  createVoiceJob: vi.fn(async (_body: Record<string, unknown>) => ({
    item: { id: 'voice-task-1', kind: 'voice', mode: 'DESIGN', status: 'QUEUED', state_version: 0,
      error_code: null, external_outcome: 'NOT_SENT', external_prompt_id: null, result_version_id: null,
      capability: null, candidate_index: null, attempts: [], created_at: '', updated_at: '' },
    capability: {}, notice: '声音任务已恢复。',
  })),
  saveProjectAssetToLibrary: vi.fn(async () => ({ id: 'library-1', title: 'locked' })),
  listLibraryAssets: vi.fn(async () => ({ items: [] as unknown[], limit: 100, offset: 0 })),
  uploadLibraryMedia: vi.fn(async (_file: File, _purpose: string) => ({ id: 'imported-media' })),
  createLibraryAsset: vi.fn(async (_body: Record<string, unknown>): Promise<any> => ({
    id: 'imported-library', title: '导入素材', kind: 'video', category: 'other', tags: [],
    state_version: 1, status: 'ACTIVE', version_count: 0, current_version: null, versions: [],
  })),
  listLibraryImageTasks: vi.fn(async (limit = 4, offset = 0) => ({ items: [] as unknown[], limit, offset, total: 0, has_more: false })),
  deleteLibraryTaskCandidate: vi.fn(async (_id: string) => ({ deleted: true })),
  listLibraryVoices: vi.fn(async () => ({ items: [] as unknown[] })),
  getLibraryAsset: vi.fn(async (_id: string): Promise<unknown> => { throw new Error('asset not found'); }),
  grantVersionPromotion: vi.fn(async () => ({ grant_id: 'grant-1', snapshot: 'version-snapshot', expires_at: '2026-11-09' })),
  promoteLibraryVersion: vi.fn(async (id: string) => ({ id, status: 'PROMOTED' })),
  qcLibraryVersion: vi.fn(async (id: string) => ({ id, status: 'READY_FOR_REVIEW' })),
  reviewAndPromoteVersion: vi.fn(async (version: { id: string }) => ({ id: version.id, status: 'PROMOTED' })),
  // 基础配置各张出图能力卡的结论，形态与服务端 /setup/summary 的 capabilities 一致。
  getSetupCapabilities: vi.fn(defaultSetupCapabilities),
  assignLibraryVersion: vi.fn(async (_body: Record<string, unknown>) => ({
    id: 'assignment-1', project_id: 'project-a', title: 'Portrait', role: 'character',
    entity_id: '林岚', usage_scope: 'project', project_asset_id: 'project-asset-1',
  })),
  getVisualFacts: vi.fn(async (_id: string) => ({
    project_id: 'p1', project_title: '雾港', film_style: 'cel-shaded', film_type: 'animation',
    world: '中世纪欧洲，人物着长袍皮甲。', style_version: 1,
  })),
  getCapabilities: vi.fn(defaultCapabilities),
  getLibraryTask: vi.fn(taskMissing),
  };
});

vi.mock('../asset-center/api', () => ({
  // `reviewAndPromoteVersion` 是素材库详情与图片工坊结果卡共用的那一条晋升链。
  // 这里只替换它并断言「两个入口调的是同一个函数」；链路内部的
  // 检查 → 授权 → 晋升顺序由 assetPromotionChain.test.ts 直接对真实实现验证。
  reviewAndPromoteVersion: apiMock.reviewAndPromoteVersion,
  createImageJobs: apiMock.createImageJobs,
  createVoiceJob: apiMock.createVoiceJob,
  saveProjectAssetToLibrary: apiMock.saveProjectAssetToLibrary,
  listLibraryAssets: apiMock.listLibraryAssets,
  uploadLibraryMedia: apiMock.uploadLibraryMedia,
  createLibraryAsset: apiMock.createLibraryAsset,
  listLibraryImageTasks: apiMock.listLibraryImageTasks,
  deleteLibraryTaskCandidate: apiMock.deleteLibraryTaskCandidate,
  listLibraryVoices: apiMock.listLibraryVoices,
  getLibraryAsset: apiMock.getLibraryAsset,
  grantVersionPromotion: apiMock.grantVersionPromotion,
  promoteLibraryVersion: apiMock.promoteLibraryVersion,
  qcLibraryVersion: apiMock.qcLibraryVersion,
  getSetupCapabilities: apiMock.getSetupCapabilities,
  assignLibraryVersion: apiMock.assignLibraryVersion,
  getVisualFacts: apiMock.getVisualFacts,
  getCapabilities: apiMock.getCapabilities,
  listAssignments: vi.fn(async () => ({ items: [] })),
  getLibraryTask: apiMock.getLibraryTask,
}));

it('参考视频沿原素材库入口导入并保留用途，候选不会自动晋升', async () => {
  const user = userEvent.setup();
  render(<AssetsWorkspace page="library" onNavigate={vi.fn()} onWorkspace={vi.fn()}
    projects={[]} projectId="" projectAssets={[]} />);
  await user.selectOptions(screen.getByRole('combobox', { name: '导入视频用途' }), 'camera_reference');
  const video = new File(['local video fixture'], '横移.mp4', { type: 'video/mp4' });
  await user.upload(screen.getByLabelText('参考视频文件'), video);
  await waitFor(() => expect(apiMock.uploadLibraryMedia).toHaveBeenCalledWith(video, 'video_import'));
  await waitFor(() => expect(apiMock.createLibraryAsset).toHaveBeenCalledWith({
    title: '横移', kind: 'video', category: 'other', media_id: 'imported-media', tags: ['h3:camera_reference'],
  }));
  expect(apiMock.reviewAndPromoteVersion).not.toHaveBeenCalled();
});

it('切换到 MOSS 后限制创作模式，并提交所选引擎参数', async () => {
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
  await user.click(await screen.findByRole('button', { name: '生成图片候选' }));
  expect(apiMock.createImageJobs).toHaveBeenCalledWith(expect.objectContaining({
    mode: 'T2I', image_engine: 'moss_krea2', validation_only: false,
    engine_params: { refiner_denoise: 0.48, moss_variant: 'sft', use_moss_fast_lora: true },
  }));
  await user.click(qwen);
  expect(screen.getByRole('button', { name: '多图合成' })).toBeEnabled();
});

it('MOSS 引擎与 2K 尺寸在图片工坊直接可创作，不再挂侧栏能力审核卡或 2K 拦截门禁', async () => {
  const user = userEvent.setup();
  render(<AssetsWorkspace page="images" onNavigate={vi.fn()} onWorkspace={vi.fn()}
    projects={[]} projectId="" projectAssets={[]} />);
  await user.click(screen.getByRole('button', { name: 'MOSS + Krea 2 电影质感' }));
  expect(screen.queryByText('MOSS + Krea 2 本机能力')).toBeNull();
  expect(screen.queryByRole('button', { name: '出图环境尚未准备好' })).toBeNull();
  await user.click(screen.getByRole('checkbox', { name: '生成角色两视图定妆照' }));
  const widthInput = screen.getByRole('spinbutton', { name: '宽度（像素）' });
  await user.clear(widthInput);
  await user.type(widthInput, '2048');
  await user.type(screen.getByRole('textbox', { name: '画面描述' }), 'A hero portrait');
  expect(screen.getByRole('button', { name: '生成图片候选' })).toBeEnabled();
});

afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.clearAllMocks();
  // 列表默认实现必须复位：clearAllMocks 只清调用记录，不清实现，
  // 否则某个用例塞进去的素材会漏到下一个用例里。
  apiMock.listLibraryAssets.mockResolvedValue({ items: [], limit: 100, offset: 0 });
  apiMock.listLibraryImageTasks.mockReset();
  apiMock.listLibraryImageTasks.mockImplementation(async (limit = 4, offset = 0) => ({
    items: [], limit, offset, total: 0, has_more: false,
  }));
  apiMock.getCapabilities.mockImplementation(apiMock.defaultCapabilities);
  apiMock.getSetupCapabilities.mockImplementation(apiMock.defaultSetupCapabilities);
  apiMock.getLibraryTask.mockImplementation(apiMock.taskMissing);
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
  await user.click(await screen.findByRole('button', { name: /检查并确认入库/ }));
  // 素材库详情走的是那一条共用的晋升链，带着这个版本本身（库里的状态、字节、授权）。
  await waitFor(() => expect(apiMock.reviewAndPromoteVersion).toHaveBeenCalledWith(expect.objectContaining({
    id: 'version-1', status: 'READY_FOR_REVIEW', content_sha256: 'a'.repeat(64),
  })));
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


it.each([
  ['编辑一张图片', '图生图'],
  ['局部修订', '局部修订'],
])('首页快捷「%s」直接打开对应编辑模式，不回到文生图', async (label, mode) => {
  const user = userEvent.setup();
  const navigate = vi.fn();
  const view = (page: 'home' | 'images') => <AssetsWorkspace page={page} onNavigate={navigate}
    onWorkspace={vi.fn()} projects={[]} projectId="" projectAssets={[]} />;
  const { rerender } = render(view('home'));
  await user.click(await screen.findByRole('button', { name: new RegExp(label) }));
  expect(navigate).toHaveBeenCalledWith('images');
  rerender(view('images'));
  const editor = await screen.findByRole('button', { name: mode });
  await waitFor(() => expect(editor).toHaveAttribute('aria-pressed', 'true'));
  expect(screen.getByRole('button', { name: '文生图' })).toHaveAttribute('aria-pressed', 'false');
  expect(await screen.findByText('底图和参考图')).toBeVisible();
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
  expect(await screen.findByText(/还没有素材。在全局素材库点「导入图片」/)).toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: '去全局素材库导入图片' }));
  expect(onNavigate).toHaveBeenCalledWith('library');
  expect(window.location.hash).toBe('#a/library');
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
  const submit = await screen.findByRole('button', { name: '生成图片候选' });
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
  await user.click(await screen.findByRole('button', { name: '生成图片候选' }));
  expect(await screen.findByText('网络暂时不可用')).toBeInTheDocument();
  const firstRequest = apiMock.createImageJobs.mock.calls[0][0];
  const idempotencyKey = firstRequest.idempotency_key;
  expect(idempotencyKey).toBeTruthy();

  await user.click(screen.getByRole('button', { name: '核对并恢复上次请求' }));
  await waitFor(() => expect(apiMock.createImageJobs).toHaveBeenCalledTimes(2));
  expect(apiMock.createImageJobs.mock.calls[1][0]).toMatchObject({
    idempotency_key: idempotencyKey,
    prompt: '纸灯笼',
    validation_only: false,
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
  await user.click(await screen.findByRole('button', { name: '生成图片候选' }));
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
  await user.click(await screen.findByRole('button', { name: '生成图片候选' }));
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

it('图片工坊不再挂前置环境审核框或灰掉按钮，仅在提交收到基础配置提示时给出跳转入口', async () => {
  apiMock.getCapabilities.mockResolvedValueOnce({
    workspaces: ['director', 'assets'],
    image_capabilities: {
      QWEN_IMAGE_T2I: {
        state: 'MISSING', can_generate: false, can_validate: false,
        reason: '本机尚未在基础配置中完成出图环境整备。下一步：前往基础配置（基础配置）。',
      },
    },
    voice_capabilities: {}, t2i_runtime: { layer: 'NOT_CONFIGURED', blockers: [{ code: 'IMAGE_RUNTIME_NOT_BOUND' }] },
  });
  apiMock.createImageJobs.mockResolvedValueOnce({
    items: [],
    notice: '任务已保存，但没有排入生成队列：本机尚未在基础配置中完成出图环境整备。下一步：前往基础配置（基础配置）。',
  });
  const openSetup = vi.fn();
  const user = userEvent.setup();
  render(
    <AssetsWorkspace page="images" onNavigate={vi.fn()} onWorkspace={vi.fn()}
      projects={[]} projectId="" projectAssets={[]} onOpenImageSetup={openSetup} />,
  );

  // 工坊界面不挂机器码阻塞清单，也不出现「运行一次本机验证样例」或「出图环境尚未准备好」禁用按钮。
  expect(screen.queryByText('IMAGE_RUNTIME_NOT_BOUND')).toBeNull();
  expect(screen.queryByRole('button', { name: '运行一次本机验证样例' })).toBeNull();
  expect(screen.queryByRole('button', { name: '出图环境尚未准备好' })).toBeNull();

  await user.type(await screen.findByLabelText('画面描述'), '一盏纸灯笼');
  const submit = screen.getByRole('button', { name: '生成图片候选' });
  expect(submit).toBeEnabled();
  await user.click(submit);

  expect(await screen.findByText(/本机尚未在基础配置中完成出图环境整备/)).toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: '前往基础配置' }));
  expect(openSetup).toHaveBeenCalledTimes(1);
});

it('创作首页不再重复展示分项「本机能力」审核表，仅在基础配置未整备时给一条轻量引导', async () => {
  const openSetup = vi.fn();
  const user = userEvent.setup();
  const first = render(<AssetsWorkspace page="home" onNavigate={vi.fn()} onWorkspace={vi.fn()}
    projects={[]} projectId="" projectAssets={[]} onOpenImageSetup={openSetup} />);

  // 基础配置已就绪时：首页干干净净，没有分项能力审核表，也没有待办横幅。
  expect(await screen.findByText('不需要先创建影视项目')).toBeInTheDocument();
  await waitFor(() => expect(apiMock.getSetupCapabilities).toHaveBeenCalled());
  expect(first.container.querySelector('.required-action')).toBeNull();
  expect(screen.queryByRole('region', { name: '本机能力' })).toBeNull();
  for (const retired of ['本机已验证', '待本机验证', '尚需验证样片', '2K 输出', '待配置', '未就绪']) {
    expect(screen.queryByText(retired)).toBeNull();
  }
  first.unmount();

  // 基础配置尚未整备时：只给一行轻量引导与「前往基础配置」按钮。
  apiMock.getSetupCapabilities.mockResolvedValueOnce({
    ...(await apiMock.defaultSetupCapabilities()),
    image: {
      key: 'image', label: '素材出图（Qwen-Image 2.1）', state: 'MISSING', optional: false,
      summary: '本机还没有这套资源。',
      next_step: { code: 'FILES_MISSING', label: '准备环境', action: 'PREPARE_ENVIRONMENT' },
      two_step: { files: { state: 'MISSING', label: '缺 4 个文件' }, run: { state: 'BLOCKED', label: '跑不通' } },
    },
  });
  render(<AssetsWorkspace page="home" onNavigate={vi.fn()} onWorkspace={vi.fn()}
    projects={[]} projectId="" projectAssets={[]} onOpenImageSetup={openSetup} />);
  const banner = (await screen.findByText(/本机尚未在「基础配置」完成出图环境整备/)).closest('.required-action') as HTMLElement;
  await user.click(within(banner).getByRole('button', { name: '前往基础配置' }));
  expect(openSetup).toHaveBeenCalledTimes(1);
});

it('未晋升的候选也有预览：首页最近素材与全局素材库读同一份最新版本，详情大图可点击放大', async () => {
  // 症状：刚生成的图在首页和素材库里都是占位块。采用版本只在人工晋升时写入，
  // 「还没有采用版本」不等于「没有图」——封面读采用版本，没有就读最新版本。
  const candidate = {
    id: 'v-candidate', ordinal: 1, parent_version_id: null, filename: 'baiyujing.png', kind: 'image',
    content_type: 'image/png', content_sha256: 'c'.repeat(64), byte_size: 10, width: 1024, height: 1024,
    duration_s: null, source_mode: 'T2I', prompt: '白玉京', workflow_revision_hash: 'hash',
    references_manifest: [], rights: null, provenance: {}, qc: { technical: 'pass' }, status: 'CANDIDATE', is_mock: false,
    media_url: '/api/v1/asset-center/versions/v-candidate/media',
  };
  const asset = {
    id: 'a-candidate', title: '白玉京', kind: 'image', category: 'scene', tags: [], collection: null,
    favorite: false, status: 'ACTIVE', state_version: 1, version_count: 1,
    current_version: null, latest_version: candidate, versions: [candidate],
  };
  apiMock.listLibraryAssets.mockResolvedValue({ items: [asset], limit: 100, offset: 0 });
  apiMock.getLibraryAsset.mockResolvedValue(asset);
  const user = userEvent.setup();

  const home = render(<AssetsWorkspace page="home" onNavigate={vi.fn()} onWorkspace={vi.fn()}
    projects={[]} projectId="" projectAssets={[]} />);
  expect(await screen.findByRole('img', { name: '白玉京' })).toHaveAttribute('src', candidate.media_url);
  expect(screen.getByText('V1 · 待技术检查')).toBeInTheDocument();
  expect(screen.queryByText('还没有版本')).toBeNull();
  home.unmount();

  render(<AssetsWorkspace page="library" onNavigate={vi.fn()} onWorkspace={vi.fn()}
    projects={[]} projectId="" projectAssets={[]} />);
  expect(await screen.findByRole('img', { name: '白玉京' })).toHaveAttribute('src', candidate.media_url);
  expect(screen.getByText('待技术检查')).toBeInTheDocument();

  // 详情大图是「点击放大」的入口（与七阶、四阶素材卡同一个预览组件）；
  // 顶部大图已经显示的这个版本，版本卡里不再重复贴一遍。
  await user.click(screen.getByRole('button', { name: /白玉京 scene/ }));
  expect(await screen.findByRole('button', { name: '放大查看 白玉京' })).toBeInTheDocument();
  expect(screen.queryByRole('img', { name: '白玉京 V1 预览' })).toBeNull();
});

it('任务完成后出现结果卡：可以放大、继续修改、重新生成，并走同一条链路确认入库', async () => {
  const result = {
    id: 'v-1', asset_id: 'a-1', asset_title: '灯笼', asset_category: 'prop', ordinal: 1, status: 'READY_FOR_REVIEW',
    kind: 'image', filename: 'lantern.png', content_type: 'image/png', width: 768, height: 1024,
    sha256: 'b'.repeat(64), is_mock: false, media_id: 'm-1', media_url: '/api/v1/asset-center/versions/v-1/media',
  };
  const request = {
    title: '灯笼', mode: 'T2I', prompt: 'a red lantern', category: 'prop', references: [], mask_media_id: null,
    output: { width: 1024, height: 1024 }, candidate_count: 1, transparent: false, validation_only: false,
    character_sheet: false, character_sheet_mode: false, scene_sheet_mode: false,
    image_engine: 'qwen_image_2_1', engine_params: {},
  };
  const finishedTask = {
    id: 'task-done', kind: 'image', mode: 'T2I', status: 'CANDIDATE_READY', state_version: 2, error_code: null,
    external_outcome: 'SUCCEEDED', external_prompt_id: 'p-1', result_version_id: 'v-1', elapsed_seconds: 42,
    capability: null, candidate_index: 0, result_version: result, request, attempts: [], created_at: '', updated_at: '',
  };
  apiMock.listLibraryImageTasks.mockResolvedValue({
    items: [finishedTask], total: 1, limit: 4, offset: 0, has_more: false,
  });
  apiMock.getCapabilities.mockResolvedValue({
    workspaces: ['director', 'assets'],
    image_capabilities: {
      QWEN_IMAGE_T2I: { state: 'READY', can_generate: true, can_validate: true, reason: 'ok' },
      QWEN_IMAGE_I2I: { state: 'READY', can_generate: true, can_validate: true, reason: 'ok' },
    },
    voice_capabilities: {}, t2i_runtime: {},
  });
  const user = userEvent.setup();
  render(<AssetsWorkspace page="images" onNavigate={vi.fn()} onWorkspace={vi.fn()}
    projects={[]} projectId="" projectAssets={[]} />);
  expect(await screen.findByTestId('image-task-result')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '放大查看 灯笼 V1' })).toBeInTheDocument();
  expect(screen.getByText('生成结果 · V1 · 等待人工审核')).toBeInTheDocument();
  expect(screen.getByText('灯笼 · 768 × 1024')).toBeInTheDocument();

  // 重新生成：按这个任务当初的要求、带新的请求编号走同一个入口。
  apiMock.createImageJobs.mockClear();
  await user.click(screen.getByRole('button', { name: '重新生成' }));
  await waitFor(() => expect(apiMock.createImageJobs).toHaveBeenCalledTimes(1));
  expect(apiMock.createImageJobs.mock.calls[0][0]).toEqual({ ...request, idempotency_key: expect.any(String) });
  await waitFor(() => expect(localStorage.getItem('shine-assets-pending-image-intent-v1')).toBeNull());

  // 继续修改：这张图成为底图，尺寸沿用，等用户写修改指令。
  await user.click(screen.getByRole('button', { name: '继续修改' }));
  expect(await screen.findByText(/已把「灯笼」V1 载入为底图/)).toBeInTheDocument();
  expect(screen.getByRole('button', { name: /图生图/ })).toHaveAttribute('aria-pressed', 'true');
  expect(screen.getByText('第 1 张 · lantern.png')).toBeInTheDocument();
  expect(screen.getByLabelText('宽度（像素）')).toHaveValue(768);
  expect(screen.getByLabelText('高度（像素）')).toHaveValue(1024);
  expect(screen.getByLabelText('修改指令')).toHaveValue('');

  // 确认入库：与素材库详情调用的是同一条晋升链，传的是这个结果版本在库里的状态。
  apiMock.reviewAndPromoteVersion.mockClear();
  apiMock.listLibraryImageTasks.mockResolvedValue({
    items: [{ ...finishedTask, result_version: { ...result, status: 'PROMOTED' } }],
    total: 1, limit: 4, offset: 0, has_more: false,
  });
  await user.click(screen.getByRole('button', { name: '检查并确认入库' }));
  await waitFor(() => expect(apiMock.reviewAndPromoteVersion).toHaveBeenCalledTimes(1));
  expect(apiMock.reviewAndPromoteVersion).toHaveBeenCalledWith(expect.objectContaining({ id: 'v-1', status: 'READY_FOR_REVIEW' }));
  expect(await screen.findByText(/「灯笼」V1 已通过检查并入库/)).toBeInTheDocument();
  expect(await screen.findByText('生成结果 · V1 · 已晋升')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '检查并确认入库' })).toBeNull();
  expect(screen.queryByRole('button', { name: '删除' })).toBeNull();
});

it('结果不确定的任务没有结果卡，也不会出现「重新生成」', async () => {
  // UNKNOWN 只对账：结果不确定时绝不因为多了一个按钮就被重发。
  apiMock.listLibraryImageTasks.mockResolvedValue({ items: [{
    id: 'task-unknown', kind: 'image', mode: 'T2I', status: 'UNKNOWN', state_version: 1, error_code: null,
    external_outcome: 'UNKNOWN', external_prompt_id: 'p-1', result_version_id: null,
    capability: null, candidate_index: 0, attempts: [], created_at: '', updated_at: '',
  }], total: 1, limit: 4, offset: 0, has_more: false });
  render(<AssetsWorkspace page="images" onNavigate={vi.fn()} onWorkspace={vi.fn()}
    projects={[]} projectId="" projectAssets={[]} />);
  expect(await screen.findByRole('button', { name: '对账' })).toBeInTheDocument();
  expect(screen.queryByTestId('image-task-result')).toBeNull();
  expect(screen.queryByRole('button', { name: '重新生成' })).toBeNull();
});

it('任务记录每页四条，晋升结果隐藏删除按钮，删空末页会返回上一页', async () => {
  let items = Array.from({ length: 5 }, (_, index) => ({
    id: `task-${index}`, kind: 'image', mode: 'T2I', status: 'CANDIDATE_READY',
    result_version_id: `version-${index}`,
    result_version: {
      id: `version-${index}`, kind: 'image', status: index === 0 ? 'PROMOTED' : 'CANDIDATE',
      asset_title: `素材 ${index + 1}`, ordinal: 1, media_url: '/candidate.png',
    },
  }));
  apiMock.listLibraryImageTasks.mockImplementation(async (limit = 4, offset = 0) => ({
    items: items.slice(offset, offset + limit), limit, offset, total: items.length, has_more: offset + limit < items.length,
  }));
  apiMock.deleteLibraryTaskCandidate.mockImplementationOnce(async (id) => {
    items = items.filter((item) => item.id !== id);
    return { deleted: true };
  });
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
  try {
    const user = userEvent.setup();
    render(<AssetsWorkspace page="images" onNavigate={vi.fn()} onWorkspace={vi.fn()}
      projects={[]} projectId="" projectAssets={[]} />);
    expect(await screen.findByText('第 1 / 2 页 · 共 5 条')).toBeInTheDocument();
    expect(screen.getAllByTestId('image-task-result')).toHaveLength(4);
    expect(screen.getAllByRole('button', { name: '删除' })).toHaveLength(3);
    await user.click(screen.getByRole('button', { name: '下一页' }));
    expect(await screen.findByText('第 2 / 2 页 · 共 5 条')).toBeInTheDocument();
    expect(apiMock.listLibraryImageTasks).toHaveBeenCalledWith(4, 4);
    expect(screen.getAllByTestId('image-task-result')).toHaveLength(1);
    await user.click(screen.getByRole('button', { name: '删除' }));
    expect(await screen.findByText('第 1 / 1 页 · 共 4 条')).toBeInTheDocument();
    expect(apiMock.deleteLibraryTaskCandidate).toHaveBeenCalledWith('task-4');
    expect(screen.getAllByTestId('image-task-result')).toHaveLength(4);
  } finally {
    confirm.mockRestore();
  }
});
