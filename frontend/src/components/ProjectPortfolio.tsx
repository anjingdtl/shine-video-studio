import { useEffect, useState } from 'react';
import { AlertTriangle, Check, Clapperboard, Plus, Trash2, Unlock } from 'lucide-react';
import {
  api, type Asset, type Journey, type Project, type ProjectDeletionPreview, type ProjectDeletionResult,
  type ProjectLockReleaseCounts, type ProjectLockReleaseResult, type StyleVersion, type WorkflowKind,
} from '../api';
import type { M4Overview } from '../manual4/api/client';
import type { MVOverview } from '../mv/api';
import { RequiredAction } from './RequiredAction';

type ProjectRow = {
  id: string;
  title: string;
  workflowKind: WorkflowKind;
  approvedAssets: number;
  totalAssets: number;
  styleVersion: number | null;
  shots: number;
  outputs: number;
  nextStage: string | null;
  state: 'loading' | 'ready' | 'error';
};

const STAGE_LABELS: Record<string, string> = {
  script: '创意与剧本',
  plan: '剧本统筹',
  storyboard: '镜头拆解',
  assets: '拍摄素材准备',
  package: '导演包',
  production: '视频生产',
  post: '后期成片',
};

const M4_STAGE_LABELS: Record<string, string> = {
  storyboard: '① 人工分镜书',
  materials: '② 素材生成',
  production: '③ 排片生产',
  delivery: '④ 产出成片',
};

const MV_STAGE_LABELS: Record<string, string> = {
  creative: '① 音乐与创意',
  timeline: '② 音乐导演与排片',
  produce: '③ MV 独立制片',
  deliver: '④ 成片与交付',
};

function valueOf<T>(result: PromiseSettledResult<T>, fallback: T): T {
  return result.status === 'fulfilled' ? result.value : fallback;
}

function emptyRow(project: Project, workflowKind: WorkflowKind): ProjectRow {
  return {
    id: project.id, title: project.title, workflowKind,
    approvedAssets: 0, totalAssets: 0, styleVersion: null, shots: 0, outputs: 0,
    nextStage: null, state: 'loading',
  };
}

type Props = {
  projects: Project[];
  workflowKinds?: Record<string, WorkflowKind>;
  currentProjectId: string;
  productionLabel: string;
  productionDetail?: string;
  projectTitle: string;
  setProjectTitle: (value: string) => void;
  newWorkflowKind?: WorkflowKind;
  onChangeNewWorkflowKind?: (kind: WorkflowKind) => void;
  busy: boolean;
  refreshEpoch: number;
  onOpen: (projectId: string) => void;
  onCreate: () => void;
  /** 两个都在时才出现「删除所选」。能否删除、会释放哪些锁定、会关哪些后台、会删哪些文件，全部由服务端的预览回答。 */
  onPreviewDeletion?: (projectIds: string[]) => Promise<ProjectDeletionPreview>;
  onDelete?: (projectIds: string[]) => Promise<ProjectDeletionResult>;
  /** 接入时支持批量勾选后「释放项目进程锁定」，解除待核对/死锁对 LLM 配置与显存租约的占用。 */
  onReleaseLocks?: (projectIds: string[]) => Promise<ProjectLockReleaseResult>;
};

function byteLabel(bytes: number): string {
  if (!bytes || bytes <= 0) return '0 KB';
  if (bytes >= 1024 * 1024 * 1024) return `${(bytes / 1024 / 1024 / 1024).toFixed(2)} GB`;
  if (bytes >= 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  return `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

const LOCK_COUNT_LABELS: Array<[keyof ProjectLockReleaseCounts, string]> = [
  ['text_tasks', '剧本/模型任务'],
  ['llm_calls', '模型请求'],
  ['jobs', '镜头任务'],
  ['job_attempts', '渲染尝试'],
  ['series', '拍摄序列'],
  ['runs', '整片生产'],
  ['materials', '素材任务'],
  ['deliveries', '成片装配'],
  ['relays', '放大任务'],
  ['delegations', 'AI 管家授权'],
  ['m4_items', '四阶制片'],
  ['leases', '显卡租约'],
];

function summarizeLockCounts(counts: ProjectLockReleaseCounts | undefined): string {
  if (!counts) return '';
  return LOCK_COUNT_LABELS
    .map(([key, label]) => {
      const value = counts[key] ?? 0;
      return value > 0 ? `${label} ${value}` : '';
    })
    .filter(Boolean)
    .join('、');
}

/**
 * 项目管理：每个作品一行，素材、风格、分镜、制作方式、产出物和下一步都在同一行。
 * 按作品所属生产线分别读取对应只读接口：七阶读七阶接口，四阶只读 `/manual4/projects/{id}/overview`。
 *
 * 批量删除沿用成片库的做法：勾选 → 服务端预览 → 清单式确认 → 逐部执行。哪一部能删、
 * 会先关哪些后台、会删多少文件，界面只展示服务端的答案，不自己判断。
 */
export function ProjectPortfolio({
  projects, workflowKinds, currentProjectId, productionLabel, productionDetail,
  projectTitle, setProjectTitle, newWorkflowKind = 'director7', onChangeNewWorkflowKind,
  busy, refreshEpoch, onOpen, onCreate, onPreviewDeletion, onDelete, onReleaseLocks,
}: Props) {
  const [rows, setRows] = useState<ProjectRow[]>(() =>
    projects.map((project) => emptyRow(project, workflowKinds?.[project.id] ?? 'director7')),
  );
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [phase, setPhase] = useState<'idle' | 'checking' | 'confirming' | 'deleting' | 'confirming_release' | 'releasing'>('idle');
  const [preview, setPreview] = useState<ProjectDeletionPreview | null>(null);
  const [result, setResult] = useState<ProjectDeletionResult | null>(null);
  const [deleteError, setDeleteError] = useState('');
  const [releaseResult, setReleaseResult] = useState<ProjectLockReleaseResult | null>(null);
  const [releaseError, setReleaseError] = useState('');
  const canDelete = Boolean(onPreviewDeletion && onDelete);
  const canReleaseLocks = Boolean(onReleaseLocks);
  const canBatch = canDelete || canReleaseLocks;

  useEffect(() => {
    let alive = true;
    // 刷新时保留上一次读到的值，只给新出现的作品显示“读取中”，避免整表闪烁。
    setRows((current) => projects.map((project) => {
      const kind = workflowKinds?.[project.id] ?? 'director7';
      const existing = current.find((row) => row.id === project.id);
      return existing && existing.workflowKind === kind ? existing : emptyRow(project, kind);
    }));
    // 勾选只保留仍在列表里的作品：删掉的自然出列，被拒绝的留着想删时再试。
    setSelected((current) => {
      const present = new Set(projects.map((project) => project.id));
      const next = new Set([...current].filter((id) => present.has(id)));
      return next.size === current.size ? current : next;
    });
    void Promise.all(projects.map(async (project): Promise<ProjectRow> => {
      const kind = workflowKinds?.[project.id] ?? 'director7';
      if (kind === 'mv') {
        try {
          const ov = await api<MVOverview>(`/mv/projects/${project.id}/overview`);
          return {
            id: project.id,
            title: project.title,
            workflowKind: 'mv',
            approvedAssets: Number(ov.summary.references_count ?? 0) + (ov.summary.has_master ? 1 : 0),
            totalAssets: Number(ov.summary.references_count ?? 0) + (ov.summary.has_master ? 1 : 0),
            styleVersion: null,
            shots: Number(ov.summary.segments_count ?? 0),
            outputs: Number(ov.summary.deliveries_count ?? 0),
            nextStage: ov.summary.all_done ? null : ov.summary.next_stage,
            state: 'ready',
          };
        } catch {
          return { ...emptyRow(project, 'mv'), state: 'error' };
        }
      }
      if (kind === 'manual4') {
        try {
          const ov = await api<M4Overview>(`/manual4/projects/${project.id}/overview`);
          const summary = ov.readiness.summary ?? {};
          return {
            id: project.id,
            title: project.title,
            workflowKind: 'manual4',
            approvedAssets: Number(summary.promoted_assets ?? 0),
            totalAssets: Number(summary.total_assets ?? 0),
            styleVersion: null,
            shots: Number(summary.shots ?? 0),
            outputs: Number(summary.deliveries ?? 0),
            nextStage: ov.readiness.all_done ? null : ov.readiness.next_stage,
            state: 'ready',
          };
        } catch {
          return { ...emptyRow(project, 'manual4'), state: 'error' };
        }
      }
      const [assetResult, styleResult, journeyResult, deliveryResult] = await Promise.allSettled([
        api<Asset[]>(`/projects/${project.id}/assets`),
        api<StyleVersion[]>(`/projects/${project.id}/styles`),
        api<Journey>(`/projects/${project.id}/journey`),
        api<unknown[]>(`/projects/${project.id}/deliveries`),
      ]);
      const assets = valueOf(assetResult, [] as Asset[]);
      const styles = valueOf(styleResult, [] as StyleVersion[]);
      const journey = valueOf(journeyResult, null as Journey | null);
      const deliveries = valueOf(deliveryResult, [] as unknown[]);
      const currentStyle = styles.find((style) => style.id === project.frozen_style_version_id)
        ?? styles.at(-1) ?? null;
      const failed = [assetResult, styleResult, journeyResult]
        .some((result) => result.status === 'rejected');
      const scopeObj = (journey?.scope ?? {}) as { confirmed_shot_count?: number; shot_count?: number };
      const storyboardFacts = journey?.stages.find((stage) => stage.id === 'storyboard')?.facts as
        | { confirmed_shot_count?: number; planned_shot_count?: number; shot_count?: number }
        | undefined;
      const confirmedShots = scopeObj.confirmed_shot_count
        ?? storyboardFacts?.confirmed_shot_count
        ?? scopeObj.shot_count
        ?? storyboardFacts?.planned_shot_count
        ?? 0;
      return {
        id: project.id,
        title: project.title,
        workflowKind: 'director7',
        approvedAssets: assets.filter((asset) => asset.approved && asset.locked).length,
        totalAssets: assets.length,
        styleVersion: currentStyle?.version ?? null,
        shots: confirmedShots,
        outputs: deliveries.length,
        nextStage: journey?.next_stage ?? null,
        state: failed ? 'error' : 'ready',
      };
    })).then((loaded) => {
      if (alive) setRows(loaded);
    }).catch(() => {
      if (alive) setRows((current) => current.map((row) => ({ ...row, state: 'error' })));
    });
    return () => { alive = false; };
  }, [projects, workflowKinds, refreshEpoch]);

  const deletable = preview?.items.filter((item) => item.deletable) ?? [];
  const refusedPreview = preview?.items.filter((item) => !item.deletable) ?? [];
  const totals = preview?.totals;
  const stackLabels: Record<string, number> = {};
  for (const stack of deletable.flatMap((item) => item.stacks_to_close ?? [])) {
    stackLabels[stack.label] = (stackLabels[stack.label] ?? 0) + 1;
  }
  const librarySourced = deletable.reduce((sum, item) => sum + (item.library_versions_sourced ?? 0), 0);
  const locksToReleaseCount = deletable.reduce((sum, item) => sum + (item.locks_to_release?.length ?? 0), 0);
  const selectedProjects = projects.filter((project) => selected.has(project.id));
  const allSelected = projects.length > 0 && selected.size === projects.length;
  const resultFiles = {
    deleted: result?.deleted.reduce((sum, item) => sum + (item.files_deleted ?? 0), 0) ?? 0,
    bytes: result?.deleted.reduce((sum, item) => sum + (item.bytes_freed ?? 0), 0) ?? 0,
    kept: result?.deleted.reduce((sum, item) => sum + (item.files_kept_shared ?? 0), 0) ?? 0,
    leftover: result?.deleted.flatMap((item) => item.leftover ?? []) ?? [],
  };

  function toggle(id: string) {
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  function toggleAll() {
    setSelected(allSelected ? new Set() : new Set(projects.map((project) => project.id)));
  }

  function closeConfirm() {
    setPhase('idle');
    setPreview(null);
    setDeleteError('');
    setReleaseError('');
  }

  function askToReleaseLocks() {
    if (!onReleaseLocks || selected.size === 0 || phase !== 'idle') return;
    setReleaseError('');
    setDeleteError('');
    setReleaseResult(null);
    setPhase('confirming_release');
  }

  async function confirmReleaseLocks() {
    if (!onReleaseLocks || selected.size === 0 || phase !== 'confirming_release') return;
    setPhase('releasing');
    setReleaseError('');
    try {
      const outcome = await onReleaseLocks([...selected]);
      setReleaseResult(outcome);
      // 未能完全释放的（如归属不明后台）保持勾选，其余释放完自然取消勾选。
      setSelected(new Set(outcome.refused.map((item) => item.project_id)));
      setPhase('idle');
    } catch (error) {
      setReleaseError(`释放锁定时出错：${errorText(error)}`);
      setPhase('confirming_release');
    }
  }

  async function askToDelete() {
    if (!onPreviewDeletion || selected.size === 0 || phase !== 'idle') return;
    setPhase('checking');
    setDeleteError('');
    setReleaseError('');
    setPreview(null);
    setResult(null);
    try {
      setPreview(await onPreviewDeletion([...selected]));
      setPhase('confirming');
    } catch (error) {
      setDeleteError(`没能核对能否删除：${errorText(error)}`);
      setPhase('idle');
    }
  }

  async function confirmDelete() {
    if (!onDelete || deletable.length === 0 || phase !== 'confirming') return;
    setPhase('deleting');
    setDeleteError('');
    try {
      const outcome = await onDelete(deletable.map((item) => item.project_id));
      setResult(outcome);
      // 现在不能删的保持勾选：处理完它挡路的原因后，再点一次「删除所选」。
      setSelected(new Set(outcome.refused.map((item) => item.project_id)));
      setPreview(null);
      setPhase('idle');
    } catch (error) {
      setDeleteError(`删除时出错：${errorText(error)}`);
      setPhase('confirming');
    }
  }

  return <section className="card portfolio" aria-label="项目管理">
    <header className="portfolio-head">
      <div>
        <h2>全部作品</h2>
        <p>每个作品一行；换作品不用先切换。</p>
      </div>
      <span className="portfolio-count">{projects.length} 个作品</span>
    </header>

    <div className="portfolio-create">
      <div className="portfolio-create-copy">
        <b>新建作品</b>
        <span>起个名字就能开始，所有内容留在本机。</span>
      </div>
      <div className="portfolio-create-actions">
        {onChangeNewWorkflowKind && (
          <select
            className="new-project-inline"
            aria-label="选择生产线"
            value={newWorkflowKind}
            onChange={(event) => onChangeNewWorkflowKind(event.target.value as WorkflowKind)}
          >
            <option value="director7">AI 导演 · 七阶段</option>
            <option value="manual4">H3 自主制片 · 四阶段</option>
            <option value="mv">Shine MV · 音乐驱动四阶段</option>
          </select>
        )}
        <input className="new-project-inline" value={projectTitle}
          onChange={(event) => setProjectTitle(event.target.value)}
          placeholder="新作品名称"
          onKeyDown={(event) => event.key === 'Enter' && onCreate()}
          aria-label="新作品名称" />
        <button className="btn-primary" disabled={busy || !projectTitle.trim()} onClick={onCreate}>
          <Plus size={15} aria-hidden="true" />新建作品
        </button>
      </div>
    </div>

    {canBatch && selected.size > 0 && <div className="library-toolbar portfolio-toolbar" role="region" aria-label="批量操作所选作品">
      <span className="library-selection-note" role="status">
        已勾选 <b>{selected.size}</b> 部作品；可批量释放卡住的进程锁定，或直接删除（删除前会自动释放锁定与后台进程）。
      </span>
      <button type="button" className="btn-text" disabled={phase !== 'idle'} onClick={() => setSelected(new Set())}>
        清空勾选
      </button>
      {canReleaseLocks && <button type="button" className="btn-secondary" disabled={phase !== 'idle'} onClick={askToReleaseLocks}>
        <Unlock size={14} aria-hidden="true" />
        {phase === 'releasing' ? '正在释放…' : `释放项目进程锁定（${selected.size}）`}
      </button>}
      {canDelete && <button type="button" className="btn-danger" disabled={phase !== 'idle'} onClick={() => void askToDelete()}>
        <Trash2 size={14} aria-hidden="true" />
        {phase === 'checking' ? '正在核对…' : `删除所选（${selected.size}）`}
      </button>}
    </div>}
    {deleteError && phase === 'idle' && <p className="failure" role="alert">{deleteError}</p>}
    {releaseError && phase === 'idle' && <p className="failure" role="alert">{releaseError}</p>}

    <div className="portfolio-table-wrap">
      <table className="portfolio-table">
        <thead>
          <tr>
            <th scope="col">
              {canBatch && <input type="checkbox" className="portfolio-check" checked={allSelected}
                aria-label="全选作品" onChange={toggleAll} />}
              作品
            </th>
            <th scope="col">素材</th>
            <th scope="col">风格</th>
            <th scope="col">分镜</th>
            <th scope="col">制作方式</th>
            <th scope="col">产出物</th>
            <th scope="col">下一步</th>
            <th scope="col"><span className="visually-hidden">操作</span></th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            const current = row.id === currentProjectId;
            return <tr key={row.id} className={`${current ? 'current' : ''}${selected.has(row.id) ? ' selected' : ''}`}>
              <th scope="row" className="portfolio-work">
                {canBatch && <input type="checkbox" className="portfolio-check" checked={selected.has(row.id)}
                  aria-label={`选择 ${row.title}`} onChange={() => toggle(row.id)} />}
                <span className="portfolio-icon"><Clapperboard size={14} /></span>
                <span className="portfolio-work-copy">
                  <b>{row.title}</b>
                  {row.workflowKind === 'manual4' && <em>H3 自主四阶</em>}
                  {row.workflowKind === 'mv' && <em>MV 音乐驱动</em>}
                  {current && <em>当前作品</em>}
                </span>
              </th>
              <td>
                <span className={`portfolio-metric ${row.totalAssets ? '' : 'muted'}`}>
                  {row.state === 'loading' ? '读取中…'
                    : <>{row.approvedAssets}<small> / {row.totalAssets} 项</small></>}
                </span>
              </td>
              <td>
                {row.workflowKind === 'manual4'
                  ? <span className="portfolio-metric muted">人工直拍</span>
                  : row.workflowKind === 'mv'
                    ? <span className="portfolio-metric muted">音乐驱动</span>
                    : row.state === 'loading' ? <span className="portfolio-metric muted">读取中…</span>
                    : row.styleVersion
                      ? <span className="portfolio-badge ok"><Check size={10} />第 {row.styleVersion} 版</span>
                      : <span className="portfolio-badge pending">待冻结</span>}
              </td>
              <td>
                <span className={`portfolio-metric ${row.shots ? '' : 'muted'}`}>
                  {row.state === 'loading' ? '读取中…' : <>{row.shots}<small> 镜</small></>}
                </span>
              </td>
              <td>
                <span className="portfolio-metric" title={productionDetail}>{productionLabel}</span>
              </td>
              <td>
                <span className={`portfolio-metric ${row.outputs ? '' : 'muted'}`}>
                  {row.state === 'loading' ? '读取中…'
                    : <>{row.outputs}<small> 个成片</small></>}
                </span>
              </td>
              <td>
                {row.state === 'loading' ? <span className="portfolio-metric muted">读取中…</span>
                  : row.state === 'error' ? <span className="portfolio-badge error">读取失败</span>
                    : row.nextStage
                      ? <span className="portfolio-next">
                        {(row.workflowKind === 'manual4' ? M4_STAGE_LABELS : row.workflowKind === 'mv' ? MV_STAGE_LABELS : STAGE_LABELS)[row.nextStage] ?? row.nextStage}
                      </span>
                      : <span className="portfolio-badge ok"><Check size={10} />全部完成</span>}
              </td>
              <td className="portfolio-action">
                <button type="button" className={`portfolio-open ${current ? 'current' : ''}`}
                  onClick={() => onOpen(row.id)}
                  title={current ? `继续处理「${row.title}」` : `切换到「${row.title}」并继续`}>
                  {current ? '继续处理' : '打开作品'}
                </button>
              </td>
            </tr>;
          })}
        </tbody>
      </table>
    </div>

    {phase !== 'idle' && preview && <dialog className="library-confirm" open aria-label="确认删除作品">
      <h3>确认删除作品</h3>
      <p>将删除 <b>{deletable.length}</b> 部作品，连同它们在本机的 <b>{totals?.file_count ?? 0}</b> 个文件（约 {byteLabel(totals?.byte_size ?? 0)}）。
        {refusedPreview.length > 0 && `另有 ${refusedPreview.length} 部现在不能删，不会处理。`}</p>
      {(totals?.shared_file_count ?? 0) > 0 && (
        <p>另有 {totals?.shared_file_count} 个文件被其他作品或素材中心共用，会留在原处，不计入上面的数字。</p>
      )}
      {(totals?.stacks_to_close ?? 0) > 0 && (
        <p>删除前会先关闭这些作品留下的后台进程（{Object.entries(stackLabels).map(([label, count]) => `${label} ×${count}`).join('、')}），释放显存。</p>
      )}
      {locksToReleaseCount > 0 && (
        <p>删除前会自动释放这些作品的 <b>{locksToReleaseCount}</b> 类进行中或待核对锁定，无需逐部点进去处理。</p>
      )}
      {librarySourced > 0 && (
        <p>素材中心里有 {librarySourced} 项素材来自这些作品：素材本身会保留，但它们的来源授权记录会一并删除。</p>
      )}
      {deletable.some((item) => item.project_id === currentProjectId) && (
        <p>其中包含当前打开的作品，删除后会切到列表里的下一部。</p>
      )}
      <div className="library-confirm-files">
        <b>将删除的作品：</b>
        {deletable.length === 0 && <p>没有可删除的作品。</p>}
        {deletable.map((item) => <p key={item.project_id}>
          {item.title ?? item.project_id}
          {item.workflow_kind === 'manual4' && '（H3 自主四阶）'}
          {item.file_count ? ` · ${item.file_count} 个文件` : ' · 没有本机文件'}
          {(item.locks_to_release?.length ?? 0) > 0 && (
            <> · 自动释放：{item.locks_to_release!.map((lock) => lock.message).join(' ')}</>
          )}
        </p>)}
      </div>
      {refusedPreview.length > 0 && <div className="library-confirm-files">
        <b>现在不能删除：</b>
        {refusedPreview.map((item) => {
          const places = [...new Set(item.blockers.map((blocker) => blocker.where).filter(Boolean))];
          return <p className="portfolio-refused" key={item.project_id}>
            <span>
              <AlertTriangle size={12} aria-hidden="true" />
              {item.title ?? item.project_id}：{item.blockers.map((blocker) => blocker.message).join('；')}
              {places.length > 0 && `（去「${places.join('、')}」处理）`}
            </span>
            {places.length > 0 && <button type="button" className="btn-text"
              onClick={() => { closeConfirm(); onOpen(item.project_id); }}>
              打开作品去处理
            </button>}
          </p>;
        })}
      </div>}
      {refusedPreview.length > 0 && <RequiredAction
        what="先处理上面这些作品挡路的原因，再点一次「删除所选」。它们的勾选会保留。"
        why={deletable.length === 0 ? '现在没有任何一部能删，确认按钮不可用。' : '它们不会被这次删除波及。'} />}
      <p className="library-confirm-note">
        作品记录、素材、镜头视频与成片都会删除，无法恢复，没有回收站。审计记录会保留。
      </p>
      {deleteError && <p className="failure" role="alert">{deleteError}</p>}
      <div className="library-actions">
        <button type="button" className="btn-secondary" disabled={phase === 'deleting'} onClick={closeConfirm}>取消</button>
        <button type="button" className="btn-danger" disabled={phase === 'deleting' || deletable.length === 0}
          onClick={() => void confirmDelete()}>
          {phase === 'deleting' ? '正在删除…' : `确认删除 ${deletable.length} 部`}
        </button>
      </div>
    </dialog>}

    {(phase === 'confirming_release' || phase === 'releasing') && <dialog className="library-confirm" open aria-label="确认释放项目进程锁定">
      <h3>确认释放项目进程锁定</h3>
      <p>将释放所选 <b>{selectedProjects.length}</b> 部作品的进程与任务锁定：终止或放弃处于排队、执行中、待核对的剧本/分镜/素材/镜头任务，撤销 AI 管家授权，关闭这些作品留下的受管后台进程并释放显卡租约。</p>
      <p>作品记录、已批准的素材与已生成的成片都会保留；释放后即可重新配置 LLM 模型与路由。</p>
      <div className="library-confirm-files">
        <b>将释放锁定的作品：</b>
        {selectedProjects.map((project) => <p key={project.id}>
          {project.title}
          {(workflowKinds?.[project.id] ?? 'director7') === 'manual4' && '（H3 自主四阶）'}
        </p>)}
      </div>
      {releaseError && <p className="failure" role="alert">{releaseError}</p>}
      <div className="library-actions">
        <button type="button" className="btn-secondary" disabled={phase === 'releasing'} onClick={closeConfirm}>取消</button>
        <button type="button" className="btn-primary" disabled={phase === 'releasing' || selectedProjects.length === 0}
          onClick={() => void confirmReleaseLocks()}>
          {phase === 'releasing' ? '正在释放…' : `确认释放锁定（${selectedProjects.length} 部）`}
        </button>
      </div>
    </dialog>}

    {releaseResult && <section className="card" role="status" aria-label="上次释放锁定结果">
      <div className="panel-header"><h2>上次释放锁定结果</h2></div>
      <p>已处理 <b>{releaseResult.released.length}</b> 部作品
        {releaseResult.refused.length > 0 && `，另有 ${releaseResult.refused.length} 部仍有未核验后台进程（已保留勾选）`}。</p>
      {releaseResult.released.length > 0 && <div className="library-result-list">
        <b>已释放锁定：</b>
        {releaseResult.released.map((item) => {
          const detail = summarizeLockCounts(item.counts);
          const stacksPart = item.stacks_closed.length > 0 ? `；关闭后台 ${item.stacks_closed.length} 个` : '';
          return <p key={item.project_id}>
            {item.title ?? item.project_id}：
            {item.already_idle ? '已处于空闲，无待释放锁定' : `已解除 ${item.released_count} 项锁定${detail ? `（${detail}）` : ''}${stacksPart}`}
          </p>;
        })}
      </div>}
      {releaseResult.refused.length > 0 && <div className="library-result-list">
        <b>存在未关闭后台进程（已保留勾选）：</b>
        {releaseResult.refused.map((item) => <p key={item.project_id}>
          {item.title ?? item.project_id}：{item.blockers.map((blocker) => blocker.message).join('；')}
        </p>)}
      </div>}
    </section>}

    {result && <section className="card" role="status" aria-label="上次删除结果">
      <div className="panel-header"><h2>上次删除结果</h2></div>
      <p>已删除 <b>{result.deleted.length}</b> 部作品，清理 {resultFiles.deleted} 个本机文件（约 {byteLabel(resultFiles.bytes)}）
        {resultFiles.kept > 0 && `，另有 ${resultFiles.kept} 个文件被其他作品或素材中心共用，已保留`}。</p>
        <div className="library-result-list">
          <b>已删除：</b>
          {result.deleted.map((item) => <p key={item.project_id}>
            {item.title ?? item.project_id}{item.files_deleted ? ` · ${item.files_deleted} 个文件` : ''}
          </p>)}
        </div>
        {result.refused.length > 0 && <div className="library-result-list">
          <b>未能删除（已保留勾选）：</b>
          {result.refused.map((item) => <p key={item.project_id}>
            {item.title ?? item.project_id}：{item.blockers.map((blocker) => blocker.message).join('；')}
          </p>)}
        </div>}
        {resultFiles.leftover.length > 0 && <div className="library-result-list">
          <b>有 {resultFiles.leftover.length} 个文件正被占用，没能删除：</b>
          {resultFiles.leftover.map((path) => <p key={path}>{path}</p>)}
          <p>这些文件已经不属于任何作品，关掉占用它们的程序后可以在本机手动删除。</p>
        </div>}
        {result.deleted.some((item) => item.mirror_leftover) && (
          <p className="failure">有四阶作品的镜像数据没能一并清除；作品本身已删除。</p>
        )}
    </section>}
  </section>;
}

export default ProjectPortfolio;
