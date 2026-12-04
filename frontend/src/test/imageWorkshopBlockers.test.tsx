import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';
import { AssetsWorkspace } from '../asset-center/AssetsWorkspace';
import type { CapabilityReport } from '../asset-center/api';

/** 环境整备与体检唯一收敛在「基础配置」页：图片工坊不再展示重复的环境阻塞码清单，
 *  也不因环境状态提前灰掉提交按钮；按钮只受表单自身条件约束。 */

const capabilitiesMock = vi.hoisted(() => ({ current: {} as Record<string, unknown> }));

vi.mock('../asset-center/api', () => ({
  createImageJobs: vi.fn(async () => ({ items: [], notice: '任务已排入本机生成队列。' })),
  createVoiceJob: vi.fn(async () => ({ item: {}, capability: {}, notice: '' })),
  saveProjectAssetToLibrary: vi.fn(async () => ({ id: 'library-1', title: 'locked' })),
  listLibraryAssets: vi.fn(async () => ({ items: [], limit: 100, offset: 0 })),
  listLibraryImageTasks: vi.fn(async () => ({ items: [], total: 0, limit: 4, offset: 0, has_more: false })),
  listLibraryVoices: vi.fn(async () => ({ items: [] })),
  getLibraryAsset: vi.fn(async () => { throw new Error('asset not found'); }),
  grantVersionPromotion: vi.fn(async () => ({ grant_id: 'g', snapshot: 's', expires_at: '' })),
  promoteLibraryVersion: vi.fn(async () => ({})),
  assignLibraryVersion: vi.fn(async () => ({})),
  getCapabilities: vi.fn(async () => capabilitiesMock.current),
  getSetupCapabilities: vi.fn(async () => ({})),
  listAssignments: vi.fn(async () => ({ items: [] })),
  getLibraryTask: vi.fn(async () => { throw new Error('task not found'); }),
}));

function report(blockers: Array<Record<string, unknown>>): CapabilityReport {
  const unready = { state: 'MISSING', can_generate: false, can_validate: false, reason: '本机尚未在基础配置中完成出图环境整备。' };
  return {
    workspaces: ['director', 'assets'],
    image_capabilities: {
      QWEN_IMAGE_T2I: unready,
      QWEN_IMAGE_I2I: unready,
      QWEN_IMAGE_INPAINT: unready,
      QWEN_IMAGE_MULTIREF: unready,
      QWEN_IMAGE_WARDROBE: unready,
      QWEN_IMAGE_RGBA: unready,
    },
    voice_capabilities: { TTS_MANDARIN: { state: 'PENDING_LOCAL_VALIDATION', reason: '' } },
    t2i_runtime: { layer: 'NOT_CONFIGURED', blockers },
  };
}

function renderWorkshop() {
  render(<AssetsWorkspace page="images" onNavigate={vi.fn()} onWorkspace={vi.fn()}
    projects={[]} projectId="" projectAssets={[]} onOpenImageSetup={vi.fn()} />);
}

afterEach(() => { cleanup(); localStorage.clear(); vi.clearAllMocks(); });

it('图片工坊不展示重复的机器阻塞码审核清单，也不因能力状态把按钮改成「出图环境尚未准备好」', async () => {
  capabilitiesMock.current = report([
    { code: 'IMAGE_RUNTIME_NOT_BOUND', layer: 'NOT_CONFIGURED' },
    { code: 'IMAGE_MODEL_FILE_MISSING', path_present: false },
    { code: 'IMAGE_GRAPH_NOT_VERIFIED', layer: 'GRAPH_VERIFIED' },
  ]);
  const user = userEvent.setup();
  renderWorkshop();

  expect(await screen.findByLabelText('画面描述')).toBeInTheDocument();
  for (const code of ['IMAGE_RUNTIME_NOT_BOUND', 'IMAGE_MODEL_FILE_MISSING', 'IMAGE_GRAPH_NOT_VERIFIED']) {
    expect(screen.queryByText(code)).toBeNull();
  }
  expect(screen.queryByRole('button', { name: '出图环境尚未准备好' })).toBeNull();

  // 填好画面描述后即可提交，仅受表单自身条件约束。
  const submit = screen.getByRole('button', { name: '生成图片候选' });
  expect(submit).toBeDisabled();
  await user.type(screen.getByLabelText('画面描述'), '雨后的老街');
  expect(submit).toBeEnabled();
});

it('切到图生图时不显示编辑图节点审核清单', async () => {
  const base = report([{ code: 'IMAGE_RUNTIME_NOT_BOUND' }]);
  base.image_capabilities.QWEN_IMAGE_I2I = {
    ...base.image_capabilities.QWEN_IMAGE_I2I,
    graph_report: { complete: false, missing_nodes: ['QwenImageEditLoader'], missing_inputs: [] },
  };
  capabilitiesMock.current = base;
  const user = userEvent.setup();
  renderWorkshop();

  await user.click(await screen.findByRole('button', { name: /图生图/ }));
  expect(screen.queryByText(/QwenImageEditLoader/)).toBeNull();
  expect(screen.queryByText('IMAGE_RUNTIME_NOT_BOUND')).toBeNull();
  expect(screen.getByRole('button', { name: '生成图片候选' })).toBeInTheDocument();
});
