import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { SetupEnvironmentStatus } from '../components/SetupEnvironmentStatus';
import { StudioStub, baseRoutes, jsonResponse, setupSummary } from './studioStub';

let stub: StudioStub;
afterEach(() => {
  stub?.restore();
  vi.restoreAllMocks();
});

describe('V3 P3 制作环境可选能力与外部 ComfyUI 复用显示', () => {
  it('如实展示按需可选增强状态且清晰说明外部 ComfyUI 复用不复制第二套', async () => {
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
        optional_capabilities: {
          pdd: { key: 'pdd', label: 'PDD 8步加速', optional: true, available: true, status: 'READY' },
          second_pass: { key: 'second_pass', label: '二次采样精修', optional: true, available: false, status: 'OPTIONAL_UNCONFIGURED' },
          relayvsr: { key: 'relayvsr', label: 'RelayVSR 2X 超分', optional: true, available: false, status: 'OPTIONAL_UNCONFIGURED' },
        },
      }),
    });

    render(<SetupEnvironmentStatus projectId="proj-1" />);
    const installLine = await screen.findByTestId('setup-installation', undefined, { timeout: 20000 });
    expect(installLine.textContent).toContain('复用本机 ComfyUI 的模型与节点包（受管启动与显存保护）');

    const optionalBox = await screen.findByTestId('setup-optional-capabilities', undefined, { timeout: 20000 });
    expect(optionalBox.textContent).toContain('PDD 8步加速：已就绪');
    expect(optionalBox.textContent).toContain('二次采样精修：可选未配置');
    expect(optionalBox.textContent).toContain('RelayVSR 2X 超分：可选未配置');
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
        run: { state: 'BLOCKED', label: '跑不通', reason: '核心节点缺失' } },
    };
    stub = new StudioStub(baseRoutes());
    stub.add({
      method: 'GET', pattern: /setup\/summary/,
      respond: () => jsonResponse({ ...base, capabilities: { ...base.capabilities, relayvsr: relay } }),
    });
    const prepare = vi.fn();
    render(<SetupEnvironmentStatus projectId="proj-1" onPrepare={prepare} />);
    fireEvent.click(await screen.findByRole('button', { name: '一键整备 RelayVSR' }));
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
        run: { state: 'BLOCKED', label: '跑不通', reason: '已核验字节尚未放入受管目录，点击整备即可复用落位（无需重新下载）' } },
    };
    const pendingSheet = {
      key: 'character_sheet', label: '角色五视图定妆照', optional: true, state: 'VERIFIED',
      facts: { FILES_FOUND: true, FILES_VERIFIED: true, RESOURCE_REGISTERED: false },
      missing_files: [], missing_bytes: 0,
      summary: '角色五视图定妆照权重已核验，待放入受管目录。',
      next_step: { code: 'FILES_PENDING_PLACEMENT', label: '整备角色五视图定妆照',
        reason: '复用已核验字节完成落位。', action: 'PREPARE_ENVIRONMENT' },
      two_step: { files: { state: 'READY', label: '文件已就绪并核验' },
        run: { state: 'BLOCKED', label: '跑不通', reason: '已核验字节尚未放入受管目录，点击整备即可复用落位（无需重新下载）' } },
    };
    stub = new StudioStub(baseRoutes());
    stub.add({
      method: 'GET', pattern: /setup\/summary/,
      respond: () => jsonResponse({
        ...base,
        capabilities: { ...base.capabilities, image_loras: pendingLora, character_sheet: pendingSheet },
        preparation: { status: 'RUNNING', task_id: 'setup-running-1', current: 'RELAYVSR', steps: [] },
      }),
    });
    const prepare = vi.fn();
    render(<SetupEnvironmentStatus projectId="proj-1" onPrepare={prepare} />);
    const loraBtn = await screen.findByRole('button', { name: '整备生图风格 LoRA' });
    const sheetBtn = await screen.findByRole('button', { name: '整备角色五视图定妆照' });
    expect((loraBtn as HTMLButtonElement).disabled).toBe(true);
    expect((sheetBtn as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(loraBtn);
    fireEvent.click(sheetBtn);
    expect(prepare).not.toHaveBeenCalled();
  });
});
