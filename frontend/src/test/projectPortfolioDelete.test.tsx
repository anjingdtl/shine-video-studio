import { cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type {
  ProjectDeletionPreview, ProjectDeletionPreviewItem, ProjectDeletionResult, ProjectDeletionResultItem,
  ProjectLockReleaseResult, WorkflowKind,
} from '../api';
import { ProjectPortfolio } from '../components/ProjectPortfolio';
import { StudioStub, baseProject, jsonResponse } from './studioStub';

const IDLE = 'p-idle';
const BUSY = 'p-busy';

/** Every read the portfolio makes for one seven-stage work: empty and settled. */
function reads() {
  return [
    { method: 'GET', pattern: /\/assets$/, respond: () => jsonResponse([]) },
    { method: 'GET', pattern: /\/styles$/, respond: () => jsonResponse([]) },
    { method: 'GET', pattern: /\/deliveries$/, respond: () => jsonResponse([]) },
    {
      method: 'GET', pattern: /\/projects\/[^/]+\/journey$/,
      respond: () => jsonResponse({ project_id: IDLE, next_stage: 'script', scope: {}, stages: [] }),
    },
  ];
}

function projects() {
  return [baseProject({ id: IDLE, title: '雾港夜账' }), baseProject({ id: BUSY, title: '正在出片的那部' })];
}

function previewReply(items: ProjectDeletionPreviewItem[]): ProjectDeletionPreview {
  const deletable = items.filter((item) => item.deletable);
  return {
    items,
    deletable_count: deletable.length,
    refused_count: items.length - deletable.length,
    totals: {
      file_count: deletable.reduce((sum, item) => sum + (item.file_count ?? 0), 0),
      byte_size: deletable.reduce((sum, item) => sum + (item.byte_size ?? 0), 0),
      shared_file_count: deletable.reduce((sum, item) => sum + (item.shared_file_count ?? 0), 0),
      stacks_to_close: deletable.reduce((sum, item) => sum + (item.stacks_to_close?.length ?? 0), 0),
      locks_to_release: deletable.reduce((sum, item) => sum + (item.locks_to_release?.length ?? 0), 0),
    },
  };
}

const IDLE_DELETABLE: ProjectDeletionPreviewItem = {
  project_id: IDLE, title: '雾港夜账', workflow_kind: 'director7', deletable: true, blockers: [],
  locks_to_release: [{ code: 'TEXT_TASK_OUTCOME_UNKNOWN', message: '有 1 项剧本或分镜任务的请求结果尚未核实或待核对。', where: 'AI 导演' }],
  stacks_to_close: [{ target_id: 'renderer:svc-1', label: 'H3 生成服务' }],
  file_count: 4, byte_size: 5 * 1024 * 1024, shared_file_count: 1, shared_byte_size: 3,
  library_versions_sourced: 0,
};
const BUSY_REFUSED: ProjectDeletionPreviewItem = {
  project_id: BUSY, title: '正在出片的那部', workflow_kind: 'director7', deletable: false,
  blockers: [{ code: 'STACK_UNVERIFIED', message: '有 1 个后台进程无法确认属于本工作台，不能关闭，也不能越过。', where: '左侧「后台」控制窗' }],
};

const REMOVED: ProjectDeletionResultItem = {
  project_id: IDLE, title: '雾港夜账', deleted: true, deletable: true, blockers: [],
  stacks_closed: ['renderer:svc-1'], files_deleted: 3, bytes_freed: 4 * 1024 * 1024, files_kept_shared: 1,
  leftover: [], mirror_leftover: false,
};
const STILL_BUSY: ProjectDeletionResultItem = {
  project_id: BUSY, title: '正在出片的那部', deleted: false, deletable: false, blockers: BUSY_REFUSED.blockers,
};

let stub: StudioStub | null = null;
afterEach(() => {
  cleanup();
  stub?.restore();
  stub = null;
  vi.restoreAllMocks();
});

type Callbacks = {
  onPreviewDeletion: ReturnType<typeof vi.fn<(ids: string[]) => Promise<ProjectDeletionPreview>>>;
  onDelete: ReturnType<typeof vi.fn<(ids: string[]) => Promise<ProjectDeletionResult>>>;
  onReleaseLocks: ReturnType<typeof vi.fn<(ids: string[]) => Promise<ProjectLockReleaseResult>>>;
};

/** Mount the portfolio with the two works and spied batch callbacks. */
function mount(options: { withoutDelete?: boolean; withoutRelease?: boolean; previewFails?: boolean } = {}): Callbacks {
  stub = new StudioStub(reads());
  const callbacks = {
    // The server answers about exactly the works it was asked about, one item each.
    onPreviewDeletion: vi.fn(async (ids: string[]): Promise<ProjectDeletionPreview> => {
      if (options.previewFails) throw new Error('The Shine API only answers clients on this machine.');
      return previewReply(ids.map((id) => (id === BUSY ? BUSY_REFUSED : IDLE_DELETABLE)));
    }),
    onDelete: vi.fn(async (): Promise<ProjectDeletionResult> => ({ deleted: [REMOVED], refused: [STILL_BUSY] })),
    onReleaseLocks: vi.fn(async (ids: string[]): Promise<ProjectLockReleaseResult> => ({
      released: ids.filter((id) => id !== BUSY).map((id) => ({
        project_id: id, title: '雾港夜账', released: true, already_idle: false,
        released_count: 3, counts: { text_tasks: 2, leases: 1 }, stacks_closed: ['renderer:svc-1'], blockers: [],
      })),
      refused: ids.includes(BUSY) ? [{
        project_id: BUSY, title: '正在出片的那部', released: false, already_idle: false,
        released_count: 1, counts: { text_tasks: 1 }, stacks_closed: [], blockers: BUSY_REFUSED.blockers,
      }] : [],
    })),
  };
  render(
    <ProjectPortfolio
      projects={projects()}
      workflowKinds={{ [IDLE]: 'director7', [BUSY]: 'director7' } as Record<string, WorkflowKind>}
      currentProjectId={IDLE}
      productionLabel="本机真实 H3"
      projectTitle=""
      setProjectTitle={() => undefined}
      busy={false}
      refreshEpoch={0}
      onOpen={() => undefined}
      onCreate={() => undefined}
      onPreviewDeletion={options.withoutDelete ? undefined : callbacks.onPreviewDeletion}
      onDelete={options.withoutDelete ? undefined : callbacks.onDelete}
      onReleaseLocks={options.withoutRelease ? undefined : callbacks.onReleaseLocks}
    />,
  );
  return callbacks;
}

async function loaded() {
  await screen.findByText('雾港夜账');
  await waitFor(() => expect(screen.queryAllByText('读取中…')).toHaveLength(0));
}

const checkbox = (title: string) => screen.getByRole('checkbox', { name: `选择 ${title}` });
const toolbar = () => screen.getByRole('region', { name: '批量操作所选作品' });

describe('ProjectPortfolio 批量删除', () => {
  it('勾选后才出现「删除所选」，全选能一次勾满，清空即收起', async () => {
    const user = userEvent.setup();
    mount();
    await loaded();

    expect(screen.queryByRole('button', { name: /删除所选/ })).not.toBeInTheDocument();

    await user.click(checkbox('雾港夜账'));
    expect(screen.getByRole('button', { name: '删除所选（1）' })).toBeInTheDocument();
    expect(toolbar().textContent).toContain('已勾选 1 部作品');

    await user.click(screen.getByRole('checkbox', { name: '全选作品' }));
    expect(screen.getByRole('button', { name: '删除所选（2）' })).toBeInTheDocument();
    expect(checkbox('正在出片的那部')).toBeChecked();

    await user.click(screen.getByRole('button', { name: '清空勾选' }));
    expect(screen.queryByRole('button', { name: /删除所选/ })).not.toBeInTheDocument();
    expect(checkbox('雾港夜账')).not.toBeChecked();
  });

  it('点「删除所选」先把勾选的作品交给服务端核对；确认之前不删除任何作品', async () => {
    const user = userEvent.setup();
    const { onPreviewDeletion, onDelete } = mount();
    await loaded();
    await user.click(screen.getByRole('checkbox', { name: '全选作品' }));

    await user.click(screen.getByRole('button', { name: '删除所选（2）' }));

    const dialog = await screen.findByRole('dialog', { name: '确认删除作品' });
    expect(onPreviewDeletion).toHaveBeenCalledTimes(1);
    expect(onPreviewDeletion).toHaveBeenCalledWith([IDLE, BUSY]);
    expect(onDelete).not.toHaveBeenCalled();
    // What may be deleted, how much goes, and what is refused come from the server's answer.
    expect(dialog.textContent).toContain('将删除 1 部作品，连同它们在本机的 4 个文件（约 5.0 MB）');
    expect(dialog.textContent).toContain('另有 1 部现在不能删，不会处理');
    expect(dialog.textContent).toContain('另有 1 个文件被其他作品或素材中心共用，会留在原处');
    expect(dialog.textContent).toContain('H3 生成服务 ×1');
    expect(dialog.textContent).toContain('删除前会自动释放这些作品的 1 类进行中或待核对锁定');
    expect(dialog.textContent).toContain('有 1 个后台进程无法确认属于本工作台，不能关闭，也不能越过。');
    expect(dialog.textContent).toContain('（去「左侧「后台」控制窗」处理）');
    expect(dialog.textContent).toContain('其中包含当前打开的作品，删除后会切到列表里的下一部');
    expect(dialog.textContent).toContain('无法恢复，没有回收站');
  });

  it('确认后只提交能删的作品；被拦下的保持勾选并说明原因', async () => {
    const user = userEvent.setup();
    const { onDelete } = mount();
    await loaded();
    await user.click(screen.getByRole('checkbox', { name: '全选作品' }));
    await user.click(screen.getByRole('button', { name: '删除所选（2）' }));
    await screen.findByRole('dialog', { name: '确认删除作品' });

    await user.click(screen.getByRole('button', { name: '确认删除 1 部' }));

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(onDelete).toHaveBeenCalledTimes(1);
    expect(onDelete).toHaveBeenCalledWith([IDLE]);
    const result = screen.getByRole('status', { name: '上次删除结果' });
    expect(result.textContent).toContain('已删除 1 部作品，清理 3 个本机文件（约 4.0 MB）');
    expect(result.textContent).toContain('另有 1 个文件被其他作品或素材中心共用，已保留');
    expect(result.textContent).toContain('正在出片的那部：有 1 个后台进程无法确认属于本工作台，不能关闭，也不能越过。');
    expect(checkbox('正在出片的那部')).toBeChecked();
    expect(checkbox('雾港夜账')).not.toBeChecked();
  });

  it('一部都不能删时把原因摆出来，确认按钮不可用', async () => {
    const user = userEvent.setup();
    const { onDelete } = mount();
    await loaded();
    await user.click(checkbox('正在出片的那部'));
    await user.click(screen.getByRole('button', { name: '删除所选（1）' }));

    const dialog = await screen.findByRole('dialog', { name: '确认删除作品' });
    expect(dialog.textContent).toContain('没有可删除的作品');
    expect(dialog.textContent).toContain('现在没有任何一部能删，确认按钮不可用');
    expect(screen.getByRole('button', { name: '确认删除 0 部' })).toBeDisabled();
    expect(onDelete).not.toHaveBeenCalled();
  });

  it('取消不删除任何作品，勾选原样保留', async () => {
    const user = userEvent.setup();
    const { onDelete } = mount();
    await loaded();
    await user.click(checkbox('雾港夜账'));
    await user.click(screen.getByRole('button', { name: '删除所选（1）' }));
    await screen.findByRole('dialog', { name: '确认删除作品' });

    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: '取消' }));

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(onDelete).not.toHaveBeenCalled();
    expect(checkbox('雾港夜账')).toBeChecked();
  });

  it('核对失败时说出原因，不弹确认框', async () => {
    const user = userEvent.setup();
    const { onDelete } = mount({ previewFails: true });
    await loaded();
    await user.click(checkbox('雾港夜账'));
    await user.click(screen.getByRole('button', { name: '删除所选（1）' }));

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('没能核对能否删除：The Shine API only answers clients on this machine.');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(onDelete).not.toHaveBeenCalled();
    // The selection survives the failure, so the person can simply try again.
    expect(checkbox('雾港夜账')).toBeChecked();
  });

  it('文件被占用没删掉时如实列出，不报成全部清理', async () => {
    const user = userEvent.setup();
    stub = new StudioStub(reads());
    render(
      <ProjectPortfolio
        projects={projects()} workflowKinds={{ [IDLE]: 'director7' }} currentProjectId={IDLE}
        productionLabel="本机真实 H3" projectTitle="" setProjectTitle={() => undefined}
        busy={false} refreshEpoch={0} onOpen={() => undefined} onCreate={() => undefined}
        onPreviewDeletion={async () => previewReply([IDLE_DELETABLE])}
        onDelete={async (): Promise<ProjectDeletionResult> => ({
          deleted: [{ ...REMOVED, files_deleted: 2, leftover: ['雾港夜账/视频/被占用的成片.mp4'] }],
          refused: [],
        })}
      />,
    );
    await loaded();
    await user.click(checkbox('雾港夜账'));
    await user.click(screen.getByRole('button', { name: '删除所选（1）' }));
    await screen.findByRole('dialog', { name: '确认删除作品' });
    await user.click(screen.getByRole('button', { name: '确认删除 1 部' }));

    const result = await screen.findByRole('status', { name: '上次删除结果' });
    expect(result.textContent).toContain('已删除 1 部作品，清理 2 个本机文件');
    expect(result.textContent).toContain('有 1 个文件正被占用，没能删除');
    expect(result.textContent).toContain('雾港夜账/视频/被占用的成片.mp4');
  });

  it('没有接上批量操作入口时不出现勾选列', async () => {
    mount({ withoutDelete: true, withoutRelease: true });
    await loaded();

    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /删除所选/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /释放项目进程锁定/ })).not.toBeInTheDocument();
  });

  it('勾选后可批量操作「释放项目进程锁定」，确认后汇报释放结果并保留未核验项的勾选', async () => {
    const user = userEvent.setup();
    const { onReleaseLocks, onDelete } = mount();
    await loaded();
    await user.click(screen.getByRole('checkbox', { name: '全选作品' }));

    await user.click(screen.getByRole('button', { name: '释放项目进程锁定（2）' }));
    const dialog = await screen.findByRole('dialog', { name: '确认释放项目进程锁定' });
    expect(dialog.textContent).toContain('作品记录、已批准的素材与已生成的成片都会保留');
    expect(dialog.textContent).toContain('释放后即可重新配置 LLM 模型与路由');
    expect(onReleaseLocks).not.toHaveBeenCalled();

    await user.click(within(dialog).getByRole('button', { name: '确认释放锁定（2 部）' }));

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(onReleaseLocks).toHaveBeenCalledTimes(1);
    expect(onReleaseLocks).toHaveBeenCalledWith([IDLE, BUSY]);
    expect(onDelete).not.toHaveBeenCalled();
    const result = screen.getByRole('status', { name: '上次释放锁定结果' });
    expect(result.textContent).toContain('雾港夜账：已解除 3 项锁定（剧本/模型任务 2、显卡租约 1）；关闭后台 1 个');
    expect(result.textContent).toContain('正在出片的那部：有 1 个后台进程无法确认属于本工作台');
    expect(checkbox('正在出片的那部')).toBeChecked();
    expect(checkbox('雾港夜账')).not.toBeChecked();
  });
});
