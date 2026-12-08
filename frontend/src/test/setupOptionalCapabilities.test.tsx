import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { SetupEnvironmentStatus } from '../components/SetupEnvironmentStatus';
import { StudioStub, baseRoutes, jsonResponse, setupSummary } from './studioStub';

let stub: StudioStub;
afterEach(() => {
  stub?.restore();
  vi.restoreAllMocks();
});

describe('V3 P3 制作环境三类分组卡片与外部 ComfyUI 复用显示', () => {
  it('按视频生成、图片生成、可选增强三类分组并清晰说明外部 ComfyUI 复用，同时过滤裸 409 字典错误', async () => {
    const base = setupSummary();
    stub = new StudioStub(baseRoutes());
    stub.add({
      method: 'GET',
      pattern: /setup\/summary/,
      respond: () => jsonResponse({
        ...base,
        installation: {
          ...base.installation,
          selected: {
            root: 'F:\\ComfyUI-Mie-V7.0\\ComfyUI',
            port: 8188,
            managed: false,
            adopted: true,
            source: 'adopted',
            reason: '已经确认复用的本机 ComfyUI',
            exists: true,
          },
        },
        preparation: {
          status: 'FAILED', task_id: 'prep-1', current: 'RECIPE', steps: [],
          capabilities: ['moss_fast_lora'],
          message: "409: {'code': 'ADOPTED_INSTALLATION_CHANGED', 'blockers': ['ADOPTED_CAPABILITY_MODEL_EVIDENCE_INCOMPLETE']}",
          error: 'ADOPTED_INSTALLATION_CHANGED',
        },
      }),
    });

    render(<SetupEnvironmentStatus projectId="proj-1" />);
    const installLine = await screen.findByTestId('setup-installation', undefined, { timeout: 20000 });
    expect(installLine.textContent).toContain('复用本机模型与插件');

    const sections = ['视频生成', '图片生成', '可选增强'].map((title) => screen.getByRole('region', { name: title }));
    expect(sections).toHaveLength(3);
    expect(sections[0].textContent).toContain('H3 视频生成');
    expect(sections[1].textContent).toContain('素材出图（Qwen）');
    expect(sections[2].textContent).toContain('RelayVSR 2X 超分');
    expect(sections[2].textContent).toContain('画面审片');
    expect(sections[2].textContent).toContain('语音核对');
    // 裸 Python 字典 409 错误不会直接暴露到界面
    expect(screen.queryByText(/ADOPTED_INSTALLATION_CHANGED/)).toBeNull();
    expect(screen.getAllByText(/该能力的模型文件尚未完成落位核验/).length).toBeGreaterThan(0);
  });

  it('权重已在本机时，核心节点缺失仍可使用同一个整备入口', async () => {
    const base = setupSummary();
    const relay = {
      key: 'relayvsr', label: 'RelayVSR 2X 精修', optional: true, state: 'VERIFIED',
      facts: { FILES_FOUND: true, FILES_VERIFIED: true }, missing_files: [], missing_bytes: 0,
      summary: '已找到权重',
      next_step: { code: 'RELAYVSR_NODES_MISSING_IN_LIVE', label: '一键整备 RelayVSR',
        reason: '核心节点缺失', action: 'PREPARE_ENVIRONMENT' },
      two_step: { files: { state: 'READY', label: '文件已核验' },
        run: { state: 'BLOCKED', label: '待核对', reason: '核心节点缺失' } },
    };
    stub = new StudioStub(baseRoutes());
    stub.add({
      method: 'GET', pattern: /setup\/summary/,
      respond: () => jsonResponse({ ...base, capabilities: { ...base.capabilities, relayvsr: relay } }),
    });
    const prepare = vi.fn();
    render(<SetupEnvironmentStatus projectId="proj-1" onPrepare={prepare} />);
    const card = await screen.findByRole('article', { name: 'RelayVSR 2X 精修' });
    fireEvent.click(card.querySelector('button.setup-cap-fix') as HTMLButtonElement);
    expect(prepare).toHaveBeenCalledOnce();
    expect(prepare.mock.calls[0][0]).toBe('relayvsr');
  });

  it('后台整备任务进行中时，其他能力卡片的整备按钮保持禁用以免覆盖当前任务', async () => {
    const base = setupSummary();
    const pendingLora = {
      key: 'image_loras', label: '生图风格 LoRA 包', optional: true, state: 'VERIFIED',
      facts: { FILES_FOUND: true, FILES_VERIFIED: true, RESOURCE_REGISTERED: false },
      missing_files: [], missing_bytes: 0,
      summary: '风格 LoRA 已核验，待放入受管目录。',
      next_step: { code: 'FILES_PENDING_PLACEMENT', label: '整备风格 LoRA',
        reason: '复用已核验字节完成落位。', action: 'PREPARE_ENVIRONMENT' },
      two_step: { files: { state: 'READY', label: '文件已就绪并核验' },
        run: { state: 'BLOCKED', label: '待核对', reason: '已核验字节尚未放入受管目录' } },
    };
    const pendingVlm = {
      key: 'vlm', label: '画面审片', optional: true, state: 'MISSING',
      facts: { FILES_FOUND: false, FILES_VERIFIED: false },
      missing_files: [], missing_bytes: 1024 ** 3,
      summary: '本机还没有这套资源。',
      next_step: { code: 'FILES_MISSING', label: '补齐缺失文件',
        reason: '缺少文件', action: 'PREPARE_ENVIRONMENT' },
      two_step: { files: { state: 'MISSING', label: '缺 1 个文件' },
        run: { state: 'BLOCKED', label: '待整备', reason: '文件未就绪' } },
    };
    stub = new StudioStub(baseRoutes());
    stub.add({
      method: 'GET', pattern: /setup\/summary/,
      respond: () => jsonResponse({
        ...base,
        capabilities: { ...base.capabilities, image_loras: pendingLora, vlm: pendingVlm },
        preparation: { status: 'RUNNING', task_id: 'setup-running-1', current: 'RELAYVSR', steps: [] },
      }),
    });
    const prepare = vi.fn();
    render(<SetupEnvironmentStatus projectId="proj-1" onPrepare={prepare} />);
    const loraCard = await screen.findByRole('article', { name: '生图风格 LoRA 包' });
    const vlmCard = await screen.findByRole('article', { name: '画面审片' });
    const loraBtn = loraCard.querySelector('button.setup-cap-fix') as HTMLButtonElement;
    const vlmBtn = vlmCard.querySelector('button.setup-cap-fix') as HTMLButtonElement;
    expect(loraBtn.disabled).toBe(true);
    expect(vlmBtn.disabled).toBe(true);
    fireEvent.click(loraBtn);
    fireEvent.click(vlmBtn);
    expect(prepare).not.toHaveBeenCalled();
  });
});
