import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { SetupEnvironmentStatus, type CapabilityKey } from '../components/SetupEnvironmentStatus';
import { StudioStub, baseRoutes, jsonResponse, setupSummary } from './studioStub';

let stub: StudioStub;
afterEach(() => { stub?.restore(); vi.restoreAllMocks(); });

function pendingSummary(key: CapabilityKey, label: string) {
  const base = setupSummary();
  return setupSummary({ capabilities: { ...base.capabilities, [key]: {
    ...base.capabilities.image, key, label, state: 'MISSING', optional: true,
    summary: '缺少可选权重。', missing_bytes: 1024 ** 3, missing_files: [],
    next_step: { action: 'PREPARE_ENVIRONMENT', code: 'FILES_MISSING', label: '整备', reason: '补齐文件。' },
    two_step: { files: { state: 'MISSING', label: '缺 1 个文件' }, run: { state: 'BLOCKED', label: '待整备' } },
  } } });
}

describe('能力卡立即回显同一整备任务', () => {
  it.each([
    ['moss_fast_lora', 'MOSS 4步加速 LoRA'],
    ['h3_lms', 'H3 LMS 细节精修'],
    ['h3_motion_loras', 'H3 专用 Motion LoRA'],
  ] as const)('%s 慢请求期间显示提交中，随后挂载后台进度，重复点击只提交一次', async (key, label) => {
    let summary: Record<string, unknown> = pendingSummary(key, label);
    let finish!: () => void;
    const submitted = new Promise<void>((resolve) => { finish = resolve; });
    const prepare = vi.fn(() => submitted);
    stub = new StudioStub(baseRoutes());
    stub.add({ method: 'GET', pattern: /setup\/summary/, respond: () => jsonResponse(summary) });
    render(<SetupEnvironmentStatus projectId="" onPrepare={prepare} />);
    const card = within(await screen.findByRole('article', { name: label }));
    const button = card.getByRole('button', { name: /下载安装缺文件/ });
    fireEvent.click(button);
    expect(card.getByText(`正在提交${label}整备请求…`)).toBeVisible();
    expect(button).toBeDisabled();
    fireEvent.click(button);
    expect(prepare).toHaveBeenCalledOnce();
    summary = { ...summary,
      preparation: { status: 'RUNNING', task_id: 'setup-one', current: 'DOWNLOAD', steps: [],
        capabilities: [key], message: '正在下载安装缺件。' },
      machine_progress: { active: true, percent: 42, label: '下载', detail: '已下载 0.4 GiB / 1.0 GiB · 10 MiB/s', source: 'preparation' },
    };
    await act(async () => { finish(); await submitted; });
    expect(await card.findByText('已下载 0.4 GiB / 1.0 GiB · 10 MiB/s')).toBeVisible();
    expect(prepare).toHaveBeenCalledOnce();
  });

  it('请求被拒时在原卡片显示原因，按钮恢复可重试', async () => {
    stub = new StudioStub(baseRoutes());
    stub.add({ method: 'GET', pattern: /setup\/summary/, respond: () => jsonResponse(pendingSummary('h3_motion_loras', 'Motion LoRA')) });
    const prepare = vi.fn().mockRejectedValue(new Error('磁盘空间不足，请释放空间后重试。'));
    render(<SetupEnvironmentStatus projectId="" onPrepare={prepare} />);
    const card = within(await screen.findByRole('article', { name: 'Motion LoRA' }));
    fireEvent.click(card.getByRole('button', { name: /下载安装缺文件/ }));
    expect(await card.findByRole('alert')).toHaveTextContent('磁盘空间不足');
    await waitFor(() => expect(card.getByRole('button', { name: /下载安装缺文件/ })).toBeEnabled());
  });

  it('后台下载失败时原卡片显示停步原因，刷新也保留', async () => {
    const base = pendingSummary('moss_fast_lora', 'MOSS 4步加速 LoRA');
    stub = new StudioStub(baseRoutes());
    stub.add({ method: 'GET', pattern: /setup\/summary/, respond: () => jsonResponse({ ...base,
      preparation: { status: 'FAILED', task_id: 'setup-one', current: 'DOWNLOAD', steps: [],
        capabilities: ['moss_fast_lora'], message: '下载连接超时，已保留下载进度。', error: 'DOWNLOAD_FAILED' },
    }) });
    render(<SetupEnvironmentStatus projectId="" onPrepare={vi.fn()} />);
    const card = within(await screen.findByRole('article', { name: 'MOSS 4步加速 LoRA' }));
    expect(card.getByRole('alert')).toHaveTextContent('下载连接超时，已保留下载进度。');
    expect(card.getByRole('button', { name: /下载安装缺文件/ })).toBeEnabled();
  });

  it('同批整备已就绪的卡片不再显示其他能力的下载或失败提示', async () => {
    const base = pendingSummary('moss_base', 'MOSS Base');
    const summary = { ...base, capabilities: { ...base.capabilities, asr: {
      ...base.capabilities.image, key: 'asr', label: '语音核对', state: 'READY', next_step: null,
      two_step: { files: { state: 'READY', label: '文件已就绪并核验' }, run: { state: 'READY', label: '已验证可运行' } },
    } }, preparation: { status: 'RUNNING', task_id: 'setup-one', current: 'DOWNLOAD', steps: [],
      capabilities: ['asr', 'moss_base'], message: '正在下载 MOSS Base。' },
    machine_progress: { active: true, percent: 42, label: '下载', detail: '正在下载 MOSS Base。', source: 'preparation' } };
    stub = new StudioStub(baseRoutes());
    stub.add({ method: 'GET', pattern: /setup\/summary/, respond: () => jsonResponse(summary) });
    render(<SetupEnvironmentStatus projectId="" onPrepare={vi.fn()} />);
    const readyCard = within(await screen.findByRole('article', { name: '语音核对' }));
    expect(readyCard.queryByText('正在下载 MOSS Base。')).not.toBeInTheDocument();
    expect(within(screen.getByRole('article', { name: 'MOSS Base' })).getByText('正在下载 MOSS Base。')).toBeVisible();
  });
});
