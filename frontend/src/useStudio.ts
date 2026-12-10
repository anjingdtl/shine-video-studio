import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ApiError, api, createManual4Project as apiCreateManual4Project, createMVProject as apiCreateMVProject, deleteProjects as apiDeleteProjects,
  getPlatformProjects, json, noteSupervisorPort, releaseProjectLocks as apiReleaseProjectLocks, timeoutSignal,
  type AgentRoute, type Asset, type AuditPage, type Job, type Project, type ProjectDeletionResult,
  type ProjectLockReleaseResult, type PromptPreview, type ProviderProfile, type QCReport, type QualityGate,
  type RepairSuggestion, type Shot, type Style, type StyleVersion, type SystemStatus, type WorkflowKind,
  type WorkflowProfile,
} from './api';
import { emptyStyle } from './constants';

/** 数据与操作层：项目/素材/风格/镜头/任务/系统状态的全部加载、轮询和提交。
 *  App.tsx 只负责布局与导航，不再自带业务逻辑。
 *  「演示 / 真实制作」的唯一事实来源是后端 /system/status 的 production_mode：
 *  用户的生成意图单独保存，绝不据此推断环境就绪。 */
export function useStudio() {
  const [projects, setProjects] = useState<Project[]>([]);
  const [workflowKinds, setWorkflowKinds] = useState<Record<string, WorkflowKind>>({});
  const workflowKindsRef = useRef<Record<string, WorkflowKind>>({});
  workflowKindsRef.current = workflowKinds;
  const [projectId, setProjectId] = useState('');
  const [projectsLoaded, setProjectsLoaded] = useState(false);
  const [projectsLoadError, setProjectsLoadError] = useState('');
  const [workflowKindError, setWorkflowKindError] = useState('');
  const activeProjectId = useRef(projectId);
  activeProjectId.current = projectId;
  const projectsRequest = useRef(0);
  const [assets, setAssets] = useState<Asset[]>([]);
  /** The production whose lists are currently loaded; guards cross-project residue. */
  const loadedProject = useRef<string | null>(null);
  const [styles, setStyles] = useState<StyleVersion[]>([]);
  const [shots, setShots] = useState<Shot[]>([]);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [style, setStyle] = useState<Style>(emptyStyle);
  const [projectTitle, setProjectTitle] = useState('');
  const [mockScenario, setMockScenario] = useState('success');
  const [system, setSystem] = useState<SystemStatus | null>(null);
  const [systemChecked, setSystemChecked] = useState(false);
  const [apiOnline, setApiOnline] = useState(false);
  const healthProbe = useRef(0);
  const [profiles, setProfiles] = useState<ProviderProfile[]>([]);
  const [routes, setRoutes] = useState<AgentRoute[]>([]);
  const [workflowProfiles, setWorkflowProfiles] = useState<WorkflowProfile[]>([]);
  const [audit, setAudit] = useState<AuditPage | null>(null);
  const [preview, setPreview] = useState<PromptPreview | null>(null);
  const [notices, setNotices] = useState<Array<{ id: number; kind: 'success' | 'error'; text: string; count: number }>>([]);
  const toastId = useRef(0);
  const toastTimers = useRef<Map<number, number>>(new Map());
  /** 兼容旧读取方：最近一条通知。队列渲染用 notices。 */
  const notice = notices.at(-1) ?? null;
  const [busy, setBusy] = useState(false);
  /** One request key per pending single-shot submission.
   *
   * A retry after a lost response, a timeout or a double click is the same
   * request, not a second take.  The key stays until the server answers with
   * a job, so the server's idempotency receipt can hand the first one back
   * instead of queueing the shot twice (J10). */
  const pendingJobKeys = useRef<Map<string, string>>(new Map());
  /** Bumped by the global refresh button; panels that keep their own data
   *  (delivery) listen to it so the topbar refresh covers their data too. */
  const [dataEpoch, setDataEpoch] = useState(0);

  const project = projects.find((item) => item.id === projectId);
  const currentStyle = styles.find((item) => item.id === project?.frozen_style_version_id);
  const approvedAssets = useMemo(() => assets.filter((asset) => asset.approved && asset.locked), [assets]);
  const production = system?.production_mode ?? null;
  /** 后端环境决定能否提交真实任务。演示只在真实制作未启用（DEMO）时可用，
   *  不再提供手动切演示的平行开关；能力丢失也不会把真实提交变成演示。 */
  const realSubmissionAllowed = production !== null
    && ['READY', 'RUNNING'].includes(production.mode);
  const queueProvider: 'mock' | 'comfyui' = !realSubmissionAllowed && production?.mode === 'DEMO'
    ? 'mock' : 'comfyui';

  /** toast 队列：最多 3 条堆叠；同一动作重复错误合并计数；success 4s 自动消失，
   *  error 常驻直到手动关闭。结果性反馈走这里，上下文性状态走内联 .notice。 */
  function report(text: string, kind: 'success' | 'error' = 'success') {
    setNotices((current) => {
      const existing = current.find((toast) => toast.text === text && toast.kind === kind);
      if (existing) {
        return current.map((toast) => toast.id === existing.id ? { ...toast, count: toast.count + 1 } : toast);
      }
      const next = [...current, { id: ++toastId.current, kind, text, count: 1 }];
      while (next.length > 3) {
        const index = next.findIndex((toast) => toast.kind === 'success');
        next.splice(index >= 0 ? index : 0, 1);
      }
      return next;
    });
  }

  function dismissNotice(id?: number) {
    setNotices((current) => id === undefined ? [] : current.filter((toast) => toast.id !== id));
  }

  useEffect(() => {
    for (const toast of notices) {
      if (toast.kind === 'success' && !toastTimers.current.has(toast.id)) {
        const timer = window.setTimeout(() => {
          toastTimers.current.delete(toast.id);
          setNotices((current) => current.filter((row) => row.id !== toast.id));
        }, 4000);
        toastTimers.current.set(toast.id, timer);
      }
    }
  }, [notices]);

  async function withBusy(action: () => Promise<void>) {
    setBusy(true);
    try { await action(); } catch (error) { report((error as Error).message, 'error'); }
    finally { setBusy(false); }
  }

  async function withBusyReturn<T>(action: () => Promise<T>): Promise<T> {
    setBusy(true);
    try { return await action(); }
    catch (error) { report((error as Error).message, 'error'); throw error; }
    finally { setBusy(false); }
  }

  const checkConnection = useCallback(async () => {
    const probe = ++healthProbe.current;
    let online = false;
    try {
      // 唯一性原则：连接状态与制作模式同源于 /system/status 这一条后台检验链路。
      // 原先 apiOnline 另用 /projects 短超时探测，负载下与 production_mode 分裂，
      // 出现「后端失联」却「制作已就绪」的矛盾。现统一读 api_online。
      const status = await api<SystemStatus>('/system/status', { signal: timeoutSignal(8000), cache: 'no-store' });
      online = Boolean(status.api_online);
      noteSupervisorPort(status.supervisor_port);
      if (probe === healthProbe.current) setSystem(status);
    } catch { /* A failed health probe means the API cannot be reached. */ }
    if (probe === healthProbe.current) {
      setApiOnline(online);
      setSystemChecked(true);
    }
    return online;
  }, []);

  const loadSystem = useCallback(async () => {
    try {
      const status = await api<SystemStatus>('/system/status', { signal: timeoutSignal(8000), cache: 'no-store' });
      noteSupervisorPort(status.supervisor_port);
      setSystem(status);
    } catch { setSystem(null); }
  }, []);

  const loadAudit = useCallback(async (id: string, offset = 0, signal?: AbortSignal) => {
    const page = await api<AuditPage>(`/projects/${id}/events?limit=30&offset=${offset}`, { signal });
    if (activeProjectId.current !== id) return;
    setAudit((current) => offset === 0 || !current
      ? page
      : { ...page, items: [...current.items, ...page.items] });
  }, []);

  const loadSettings = useCallback(async (id: string, signal?: AbortSignal) => {
    const [profileRows, routeRows, workflowRows] = await Promise.all([
      api<ProviderProfile[]>('/provider-profiles', { signal }),
      api<AgentRoute[]>('/agent-routes', { signal }),
      api<WorkflowProfile[]>(`/workflow-profiles?project_id=${id}`, { signal }),
    ]);
    if (activeProjectId.current !== id) return;
    setProfiles(profileRows); setRoutes(routeRows); setWorkflowProfiles(workflowRows);
  }, []);

  const loadProject = useCallback(async (id: string) => {
    if (workflowKindsRef.current[id] === 'manual4' || workflowKindsRef.current[id] === 'mv') {
      loadedProject.current = id;
      setAssets([]); setStyles([]); setShots([]); setJobs([]); setAudit(null); setWorkflowProfiles([]);
      return;
    }
    const signal = timeoutSignal(8000);
    if (loadedProject.current !== id) {
      // Switching productions: the previous list belongs to another film. A
      // material step that keeps showing it - even for the moment the new one
      // takes to load - reads as "these are candidates for this project".
      setAssets([]); setStyles([]); setShots([]); setJobs([]);
      loadedProject.current = id;
    }
    const selected = await api<Project>(`/projects/${id}`, { signal });
    if (activeProjectId.current !== id) return;
    setProjects((rows) => rows.map((row) => row.id === id ? selected : row));
    const [assetRows, styleRows, shotRows, jobRows] = await Promise.all([
      api<Asset[]>(`/projects/${id}/assets`, { signal }),
      api<StyleVersion[]>(`/projects/${id}/styles`, { signal }),
      api<Shot[]>(`/projects/${id}/shots`, { signal }),
      api<Job[]>(`/projects/${id}/jobs`, { signal }),
    ]);
    if (activeProjectId.current !== id) return;
    setAssets(assetRows); setStyles(styleRows); setShots(shotRows); setJobs(jobRows);
    setStyle((previous) => {
      const next = selected.style_draft ?? styleRows.at(-1)?.snapshot ?? emptyStyle;
      // A refresh must not discard an unsaved film-type / dialogue-ratio choice;
      // the server draft only carries them once the user saves.
      return {
        ...next,
        film_type: next.film_type ?? previous.film_type ?? null,
        dialogue_ratio_percent: next.dialogue_ratio_percent ?? previous.dialogue_ratio_percent ?? null,
      };
    });
    await loadSettings(id, signal);
    await loadAudit(id, 0, signal);
  }, [loadAudit, loadSettings]);

  const loadProjects = useCallback(async (attempts = 4) => {
    const requestId = ++projectsRequest.current;
    let lastError: unknown;
    // The Windows launcher starts the web server and API independently. Retry
    // short startup races so a new user does not mistake an unavailable API
    // for an empty workspace. A later manual refresh supersedes this request.
    for (let attempt = 0; attempt < attempts; attempt += 1) {
      try {
        const rowsPromise = api<Project[]>('/projects', { signal: timeoutSignal(3000), cache: 'no-store' });
        let platformRows: Awaited<ReturnType<typeof getPlatformProjects>> | null = null;
        let platformFailed = '';
        const platformPromise = getPlatformProjects().catch((err: unknown) => {
          if (!(err instanceof ApiError && err.status === 404)) {
            platformFailed = err instanceof Error ? err.message : '读取项目产线类型失败';
          }
          return null;
        });
        const [rows, resolvedPlatformRows] = await Promise.all([rowsPromise, platformPromise]);
        platformRows = resolvedPlatformRows;
        if (requestId !== projectsRequest.current) return null;
        if (platformFailed) {
          setWorkflowKindError(platformFailed);
        } else {
          setWorkflowKindError('');
        }
        if (platformRows) {
          const nextKinds: Record<string, WorkflowKind> = {};
          for (const item of platformRows) {
            nextKinds[item.id] = item.workflow_kind;
          }
          workflowKindsRef.current = nextKinds;
          setWorkflowKinds(nextKinds);
        }
        setProjects(rows);
        setProjectsLoaded(true);
        setProjectsLoadError('');
        setNotices((current) => current.filter((toast) => toast.kind !== 'error'));
        const remembered = window.localStorage.getItem('shine-project');
        const currentId = activeProjectId.current;
        const preferred = currentId || remembered;
        const nextId = rows.find((row) => row.id === preferred)?.id ?? (rows[0]?.id ?? '');
        if (nextId !== currentId) setProjectId(nextId);
        return nextId;
      } catch (error) {
        if (requestId !== projectsRequest.current) return null;
        lastError = error;
        if (attempt < attempts - 1) {
          await new Promise((resolve) => window.setTimeout(resolve, 500 * (2 ** attempt)));
        }
      }
    }
    if (requestId === projectsRequest.current) {
      const message = '暂时连接不上本机工作区。请检查本机服务是否已启动，然后点“重新连接”重试。';
      setProjectsLoadError(message);
      report(message, 'error');
    }
    throw lastError instanceof Error ? lastError : new Error('无法读取本机作品列表');
  }, []);

  const refreshWorkspace = useCallback(async (attempts = 4) => {
    try {
      const selectedId = await loadProjects(attempts);
      // If the list restored a remembered project, its normal selection effect
      // loads the detail. Avoid a duplicate request in the common case.
      if (selectedId && selectedId === activeProjectId.current) await loadProject(selectedId);
    } finally {
      setDataEpoch((epoch) => epoch + 1);
    }
  }, [loadProject, loadProjects]);

  const refreshAll = useCallback(async () => {
    await loadSystem();
    await refreshWorkspace();
  }, [loadSystem, refreshWorkspace]);

  useEffect(() => {
    void loadProjects().catch(() => undefined);
    return () => { projectsRequest.current += 1; };
  }, [loadProjects]);

  useEffect(() => {
    if (projectId) window.localStorage.setItem('shine-project', projectId);
  }, [projectId]);

  useEffect(() => {
    setAssets([]); setStyles([]); setShots([]); setJobs([]); setAudit(null);
    setWorkflowProfiles([]); setPreview(null); setStyle(emptyStyle);
    if (projectId) loadProject(projectId).catch((error: Error) => report(error.message, 'error'));
  }, [projectId, loadProject]);

  useEffect(() => {
    void loadSystem();
    const timer = window.setInterval(loadSystem, 10000);
    return () => window.clearInterval(timer);
  }, [loadSystem]);

  useEffect(() => {
    const probe = async () => {
      const online = await checkConnection();
      // 初始作品列表加载赶上的若是后端短暂不可用，重试耗尽后它会停在
      // “未加载”；连接一恢复就自动补拉，不让用户手动点刷新才看到作品。
      if (online && !projectsLoaded) void loadProjects().catch(() => undefined);
    };
    void probe();
    const timer = window.setInterval(probe, 3000);
    return () => window.clearInterval(timer);
  }, [checkConnection, loadProjects, projectsLoaded]);

  useEffect(() => {
    if (!projectId || workflowKinds[projectId] === 'manual4' || workflowKinds[projectId] === 'mv') return;
    const timer = window.setInterval(() => {
      Promise.all([
        api<Job[]>(`/projects/${projectId}/jobs`),
        api<Shot[]>(`/projects/${projectId}/shots`),
      ]).then(([jobRows, shotRows]) => {
        if (activeProjectId.current !== projectId) return;
        setJobs(jobRows); setShots(shotRows);
      }).catch(() => undefined);
    }, 3000);
    return () => window.clearInterval(timer);
  }, [projectId, workflowKinds]);

  async function createProject(): Promise<string | null> {
    if (!projectTitle.trim()) return null;
    let createdId: string | null = null;
    await withBusy(async () => {
      const created = await api<Project>('/projects', json('POST', { title: projectTitle.trim(), description: '' }));
      workflowKindsRef.current = { ...workflowKindsRef.current, [created.id]: 'director7' };
      setWorkflowKinds((prev) => ({ ...prev, [created.id]: 'director7' }));
      setProjectTitle(''); setProjects((rows) => [created, ...rows]); setProjectId(created.id);
      createdId = created.id;
      report('作品已建好。下一步：在「创意与剧本」输入想法或导入剧本。');
    });
    return createdId;
  }

  async function createManual4Project(): Promise<string | null> {
    if (!projectTitle.trim()) return null;
    let createdId: string | null = null;
    await withBusy(async () => {
      const created = await apiCreateManual4Project({ title: projectTitle.trim(), description: '' });
      const asProject: Project = {
        id: created.id,
        title: created.title,
        description: created.description,
        language: created.language,
        created_at: created.created_at,
        frozen_style_version_id: null,
        style_draft: null,
        allow_remote_review: false,
        auto_repair_enabled: false,
      };
      workflowKindsRef.current = { ...workflowKindsRef.current, [created.id]: 'manual4' };
      setWorkflowKinds((prev) => ({ ...prev, [created.id]: 'manual4' }));
      setProjectTitle(''); setProjects((rows) => [asProject, ...rows]); setProjectId(created.id);
      createdId = created.id;
      report('四阶 H3 自主制片作品已建好。下一步：在「① 人工分镜书」导入或编辑分镜计划。');
    });
    return createdId;
  }

  async function createMVProject(): Promise<string | null> {
    if (!projectTitle.trim()) return null;
    let createdId: string | null = null;
    await withBusy(async () => {
      const created = await apiCreateMVProject({ title: projectTitle.trim(), description: '' });
      const asProject: Project = {
        id: created.id,
        title: created.title,
        description: created.description,
        language: created.language,
        created_at: created.created_at,
        frozen_style_version_id: null,
        style_draft: null,
        allow_remote_review: false,
        auto_repair_enabled: false,
      };
      workflowKindsRef.current = { ...workflowKindsRef.current, [created.id]: 'mv' };
      setWorkflowKinds((prev) => ({ ...prev, [created.id]: 'mv' }));
      setProjectTitle(''); setProjects((rows) => [asProject, ...rows]); setProjectId(created.id);
      createdId = created.id;
      report('Shine MV 作品已建好。下一步：在「① 音乐与创意」导入原始歌曲母带与人物参考图。');
    });
    return createdId;
  }

  /** 删除作品：裁决与执行都在服务端。删完只做一件事——重读作品列表；
   *  「当前打开哪一部」仍由 loadProjects 的既有规则决定（当前作品不在列表里就落到第一部）。 */
  async function removeProjects(ids: string[]): Promise<ProjectDeletionResult> {
    const outcome = await apiDeleteProjects(ids);
    // A list that will not reload is shown by the ordinary connection notice;
    // it must not hide the fact that the works were deleted.
    await refreshWorkspace().catch(() => undefined);
    const deleted = outcome.deleted.reduce((sum, row) => sum + (row.files_deleted ?? 0), 0);
    if (outcome.deleted.length && !outcome.refused.length) {
      report(`已删除 ${outcome.deleted.length} 部作品，清理 ${deleted} 个本机文件。`);
    } else if (outcome.deleted.length) {
      report(`已删除 ${outcome.deleted.length} 部作品；${outcome.refused.length} 部未能删除（已保留勾选）。`, 'error');
    } else {
      report(`没有删除任何作品：${outcome.refused.length} 部现在不能删（已保留勾选）。`, 'error');
    }
    return outcome;
  }

  /** 批量释放作品的进程与任务锁定（不删除作品与文件），解除待核对/死锁对 LLM 配置与显存租约的占用。 */
  async function releaseLocksForProjects(ids: string[]): Promise<ProjectLockReleaseResult> {
    const outcome = await apiReleaseProjectLocks(ids);
    await refreshWorkspace().catch(() => undefined);
    const totalReleased = outcome.released.reduce((sum, row) => sum + (row.released_count ?? 0), 0);
    const closedStacks = outcome.released.reduce((sum, row) => sum + (row.stacks_closed?.length ?? 0), 0);
    if (outcome.released.length && !outcome.refused.length) {
      if (totalReleased === 0 && closedStacks === 0) {
        report(`所选 ${outcome.released.length} 部作品均处于空闲，没有待释放的进程锁定。`);
      } else {
        const stackPart = closedStacks ? `、关闭 ${closedStacks} 个后台进程` : '';
        report(`已释放 ${outcome.released.length} 部作品的进程锁定（共解除 ${totalReleased} 项锁定${stackPart}）。`);
      }
    } else if (outcome.released.length) {
      report(`已释放 ${outcome.released.length} 部作品的锁定；${outcome.refused.length} 部仍有未核验后台进程（已保留勾选）。`, 'error');
    } else {
      report(`未能完全释放所选作品的锁定：${outcome.refused.length} 部存在未核验后台进程（已保留勾选）。`, 'error');
    }
    return outcome;
  }

  async function saveStyle(preserveDirectorStyle = false) {
    if (!projectId) return;
    await withBusy(async () => {
      const payload = preserveDirectorStyle ? { ...style, director_style_action: 'preserve' } : style;
      await api(`/projects/${projectId}/style/draft`, json('PUT', payload));
      await loadProject(projectId); report('风格草稿已保存，确认无误后可冻结。');
    });
  }

  async function freezeStyle(preserveDirectorStyle = false) {
    if (!projectId) return;
    await withBusy(async () => {
      // Freeze exactly what the user sees: save the on-screen form first, then
      // request the approval grant against that saved snapshot, then freeze.
      // Carry the actual approved content too: another page may change the
      // saved draft before the grant is issued. The server checks both under
      // the same write lock as freezing.
      const snapshot: Style = { ...style };
      const draftPayload = preserveDirectorStyle ? { ...snapshot, director_style_action: 'preserve' } : snapshot;
      await api(`/projects/${projectId}/style/draft`, json('PUT', draftPayload));
      const grant = await api<{ grant_id: string; snapshot: string }>('/preparation/approval-grants',
        json('POST', { action: 'style_freeze', target_id: projectId }));
      const frozen = await api<StyleVersion>(`/projects/${projectId}/style/freeze`, {
        ...json('POST', { approval_note: '', grant_id: grant.grant_id, snapshot: grant.snapshot, expected_style: snapshot }),
      });
      const confirmedFields = Object.keys({ ...snapshot, ...frozen.snapshot }) as (keyof Style)[];
      if (confirmedFields.some((key) => (frozen.snapshot[key] ?? null) !== (snapshot[key] ?? null))) {
        throw new Error('冻结结果与本次确认的风格内容不一致，请核验版本记录；没有自动重试。');
      }
      if (activeProjectId.current !== projectId) return;
      await loadProject(projectId);
      report(`已冻结第 ${frozen.version} 版（哈希 ${frozen.sha256.slice(0, 12)}…），与屏幕上确认的内容一致；${frozen.impact?.affected_shot_ids.length ?? 0} 个旧镜头仍引用老版本。`);
    });
  }

  /** Apply the already-frozen style to every shot still on an older version. */
  async function applyStyleToAllShots() {
    if (!projectId || !currentStyle) return;
    await withBusy(async () => {
      const result = await api<{ revised_shot_ids: string[] }>(
        `/projects/${projectId}/freeze/shots/style`,
        json('POST', { reason: '用户在风格面板应用当前冻结风格' }),
      );
      await loadProject(projectId);
      report(result.revised_shot_ids.length
        ? `已把当前冻结风格应用到 ${result.revised_shot_ids.length} 个旧镜头；旧成片保留为历史。`
        : '所有镜头都已经使用当前冻结风格。');
    });
  }

  /** Save the screen exactly as shown, freeze it, then apply it to old shots. */
  async function refreshStyleFreeze() {
    if (!projectId || !currentStyle) return;
    await withBusy(async () => {
      const snapshot: Style = { ...style };
      await api(`/projects/${projectId}/style/draft`, json('PUT', snapshot));
      const result = await api<{ style: { id: string; version: number }; revised_shot_ids: string[] }>(
        `/projects/${projectId}/freeze/style/refresh`,
        json('POST', {
          expected_style_version_id: currentStyle.id,
          approval_note: '用户在风格面板手动解锁并应用新冻结',
          reason: '用户手动解锁并应用新冻结',
        }),
      );
      await loadProject(projectId);
      report(`已解锁并冻结第 ${result.style.version} 版，${result.revised_shot_ids.length} 个旧镜头已采用新风格；旧成片保留为历史。`);
    });
  }

  async function unlockAsset(assetId: string) {
    if (!projectId) return;
    await withBusy(async () => {
      await api(`/projects/${projectId}/freeze/assets/${assetId}/unlock`,
        json('POST', { reason: '用户手动解锁素材以修改后重新确认' }));
      await loadProject(projectId);
      report('素材已解锁；修改完成后重新点「确认使用」即可冻结新版本。');
    });
  }

  async function uploadAsset(file: File, meta: { kind: string; role: string; entityId: string; tags: string }) {
    if (!projectId) return;
    await withBusy(async () => {
      const form = new FormData();
      form.append('asset_kind', meta.kind);
      form.append('file', file);
      if (meta.role) form.append('role', meta.role);
      if (meta.entityId) form.append('entity_id', meta.entityId);
      if (meta.tags) form.append('tags', meta.tags);
      const asset = await api<Asset>(`/projects/${projectId}/assets`, { method: 'POST', body: form });
      await loadProject(projectId);
      report(`素材已上传（指纹 ${asset.sha256.slice(0, 8)}…），点击「确认使用」即可用于分镜。`);
    });
  }

  async function confirmAssets(assetIds: string[]) {
    if (!window.confirm(`确认使用这 ${assetIds.length} 项素材？请确认内容无误且你有权使用。确认后将固定素材版本。`)) return;
    await withBusy(async () => {
      let completed = 0;
      try {
        for (const assetId of assetIds) {
          const asset = assets.find(item => item.id === assetId);
          if (!asset || asset.locked) continue;
          for (const action of asset.approved ? ['lock'] : ['approve', 'lock']) {
            const grant = await api<{ grant_id: string; snapshot: string }>('/preparation/approval-grants',
              json('POST', { action: `asset_${action}`, target_id: assetId }));
            await api(`/assets/${assetId}/${action}`, json('POST', {
              grant_id: grant.grant_id, snapshot: grant.snapshot, offline: false,
              evidence: '用户在本机点击确认使用，并确认素材内容及使用权。',
            }));
          }
          completed += 1;
        }
        report(`已确认 ${completed} 项素材，可以用于分镜。`);
      } finally { await loadProject(projectId); }
    });
  }

  async function patchAssetMetadata(assetId: string, patch: Record<string, unknown>) {
    await withBusy(async () => {
      await api(`/assets/${assetId}/metadata`, json('PATCH', patch));
      await loadProject(projectId); report('素材信息已更新。');
    });
  }

  async function createShot(payload: Record<string, unknown>) {
    await withBusyReturn(async () => {
      await api(`/projects/${projectId}/shots`, json('POST', payload));
      // The shot now exists server-side: a failed refresh must not make the
      // user resubmit and create a duplicate. Surface the refresh failure
      // without reporting the create as failed.
      await loadProject(projectId).catch((refreshError: Error) => report(refreshError.message, 'error'));
      report('分镜已保存，记得给它绑定素材。');
    });
  }

  async function saveBindings(shotId: string, bindings: Record<string, unknown>[]) {
    await withBusyReturn(async () => {
      await api(`/shots/${shotId}/bindings`, json('PUT', { bindings }));
      await loadProject(projectId).catch((refreshError: Error) => report(refreshError.message, 'error'));
      setPreview(null); report('镜头绑定的素材已更新。');
    });
  }

  async function adoptShotStyle(shotId: string) {
    await withBusyReturn(async () => {
      const shot = shots.find((row) => row.id === shotId);
      if (!shot || !currentStyle) throw new Error('镜头或当前冻结风格不可用，请刷新后重试。');
      if (shot.spec.style_version_id === currentStyle.id) return;
      await api(`/shots/${shotId}/revise`, json('POST', {
        ...shot.spec, style_version_id: currentStyle.id,
      }));
      await loadProject(projectId).catch((refreshError: Error) => report(refreshError.message, 'error'));
      setPreview(null);
      report('已把该镜头修订到当前冻结风格；旧成片保留为历史，重拍会产生新版本。');
    });
  }

  /** 镜间衔接开关：决定这一镜参考上一镜的末帧构图，还是独立开场。
   *
   * 它只改镜头之间的边界声明，不改镜头内容，所以不产生新版本、也不让已通过的
   * 成片失效；下一次排产时，后续镜头才会拿到上一镜的末帧作为参考。 */
  async function setShotContinuity(shotId: string, mode: 'cut' | 'last_frame') {
    await withBusyReturn(async () => {
      await api(`/shots/${shotId}/continuity`, json('POST', { mode }));
      await loadProject(projectId).catch((refreshError: Error) => report(refreshError.message, 'error'));
      report(mode === 'cut'
        ? '已改为独立切镜，本镜从新画面开场。'
        : '已设置软连续，本镜会参考上一镜末帧构图。');
    });
  }

  async function previewShot(shotId: string) {
    await withBusy(async () => {
      const result = await api<PromptPreview>(`/shots/${shotId}/compile`, { method: 'POST' });
      setPreview(result);
      const count = result.rule_validation && !result.rule_validation.passed
        ? result.rule_validation.violations.length
        : 0;
      report(count > 0
        ? `已生成 H3 提示词预览（方式：${result.mode}），发现 ${count} 项规则提示，开拍前请先修改。`
        : `已生成 H3 提示词预览（方式：${result.mode}），仅供检查，不会提交。`);
    });
  }

  async function queueShot(shot: Shot) {
    // 单一真实模式来源：后端 production_mode 未允许时，真实选项根本不可提交，
    // 而不是提交后再失败。演示任务永远走 Mock。
    if (queueProvider === 'comfyui' && !realSubmissionAllowed) {
      report('真实制作尚未就绪，请先在顶部完成「启用真实制作」。', 'error');
      return;
    }
    // 单镜头开拍自动适配方案，不应该因为「没选模板」而死路。
    // 规则与整片开拍一致——优先带画面宽高的 Ref2VA 方案；档位选择在导演包页。
    const autoProfile = (() => {
      const ref2va = workflowProfiles.filter((item) => item.mode.toLowerCase() === 'ref2va');
      const sized = ref2va.filter((item) => 'width' in (item.parameter_map ?? {}) && 'height' in (item.parameter_map ?? {}));
      return (sized.length ? sized : ref2va)[0];
    })();
    const profile = queueProvider === 'comfyui' ? autoProfile : undefined;
    if (queueProvider === 'comfyui') {
      if (profile) {
        report(`已自动选用「${profile.name}」方案：整片拍摄的档位可在导演包页调整。`);
      } else {
        report('已按内置 Ref2VA 默认策略加入队列：整片拍摄的档位可在导演包页调整。');
      }
      // 真实生成是花钱花时间的动作：确认放在按钮上（点一次展开、再点一次提交），
      // 不用系统对话框打断页面，也不会因为浏览器自动关闭对话框而误提交。
    }
    const requestSignature = JSON.stringify({
      project: projectId, shot: shot.id, shot_revision: shot.revision,
      provider: queueProvider, profile: profile?.id ?? null,
      mode: profile?.mode ?? null, mock: mockScenario,
      scope: 'full', resolution: null,
    });
    let requestKey = pendingJobKeys.current.get(requestSignature);
    if (!requestKey) {
      requestKey = crypto.randomUUID();
      pendingJobKeys.current.set(requestSignature, requestKey);
    }
    await withBusy(async () => {
      try {
        await api(`/projects/${projectId}/jobs`, json('POST', {
          shot_id: shot.id, mock_scenario: mockScenario, provider: queueProvider,
          workflow_profile_id: profile?.id ?? null,
          generation_mode: profile?.mode ?? null,
          self_review_scope: 'full',
          basic_review_resolution: null,
          // A retried click reuses this key; a genuinely new take after a shot
          // revision gets a new signature and therefore a new identity.
          request_key: requestKey,
        }));
        pendingJobKeys.current.delete(requestSignature);
        await loadProject(projectId); report('任务已加入本机队列，后台制作服务会自动领取，稍后可在下方查看进度。');
      } catch (error) {
        // A lost response may still have queued the job.  The key is kept so
        // the next click re-attaches instead of producing a duplicate take.
        throw error;
      }
    });
  }

  async function togglePause(job: Job) {
    await withBusy(async () => {
      await api(`/jobs/${job.id}/${job.paused ? 'resume' : 'pause'}`, { method: 'POST' });
      await loadProject(projectId);
    });
  }

  async function loadJobQC(jobId: string): Promise<QCReport[]> {
    return api<QCReport[]>(`/jobs/${jobId}/qc`);
  }

  async function loadJobGates(jobId: string): Promise<QualityGate[]> {
    return api<QualityGate[]>(`/jobs/${jobId}/quality-gates`);
  }

  async function suggestRepair(jobId: string): Promise<RepairSuggestion> {
    return api<RepairSuggestion>(`/jobs/${jobId}/repair/suggest`, { method: 'POST' });
  }

  async function applyRepair(jobId: string, plan: Record<string, unknown>) {
    await withBusy(async () => {
      await api(`/jobs/${jobId}/repair?mock_scenario=success`, json('POST', plan));
      await loadProject(projectId); report('已按修复建议重新排队。');
    });
  }

  async function recheckReview(job: Job) {
    await withBusy(async () => {
      await api(`/jobs/${job.id}/review/recheck`, json('POST', { state_version: job.state_version, request_id: crypto.randomUUID() }));
      await loadProject(projectId); report('已重新排队机器审片，原视频和历史记录都会保留。');
    });
  }

  async function updateProjectSettings(patch: Record<string, unknown>) {
    await withBusy(async () => {
      await api(`/projects/${projectId}/settings`, json('PATCH', patch));
      await loadProject(projectId);
    });
  }

  async function createProfile(payload: Record<string, unknown>) {
    await withBusy(async () => {
      await api<ProviderProfile>('/provider-profiles', json('POST', payload));
      await loadSettings(projectId); report('模型配置已保存；密钥只存在本机，不会显示出来。');
    });
  }

  async function testProfile(profileId: string) {
    await withBusy(async () => {
      const result = await api<{ ok: boolean; message: string; error_code?: string | null; capabilities: Record<string, unknown> }>(`/provider-profiles/${profileId}/test`, { method: 'POST' });
      report(result.ok ? `连接成功，可用模型：${String(result.capabilities?.models ?? '')}` : `连接失败：${result.error_code ?? result.message}`, result.ok ? 'success' : 'error');
      await loadSettings(projectId);
    });
  }

  async function setProfileKey(profileId: string, key: string) {
    await withBusy(async () => {
      await api(`/provider-profiles/${profileId}/key`, json('PUT', { api_key: key }));
      await loadSettings(projectId); report('密钥已写入本机安全存储。');
    });
  }

  async function deleteProfile(profileId: string) {
    await withBusy(async () => {
      await api(`/provider-profiles/${profileId}`, { method: 'DELETE' });
      await loadSettings(projectId); report('模型配置已删除。');
    });
  }

  async function routeProfile(role: string, profileId: string) {
    await withBusy(async () => {
      await api<AgentRoute>('/agent-routes', json('PUT', { role, provider_profile_id: profileId }));
      await loadSettings(projectId); report('已保存该环节使用的模型。');
    });
  }

  async function registerWorkflow(payload: Record<string, unknown>) {
    await withBusy(async () => {
      await api<WorkflowProfile>('/workflow-profiles', json('POST', payload));
      await loadSettings(projectId); report('生成方案已注册并通过结构校验。');
    });
  }

  async function deleteWorkflow(profileId: string) {
    await withBusy(async () => {
      await api(`/workflow-profiles/${profileId}`, { method: 'DELETE' });
      await loadSettings(projectId);
    });
  }

  async function abandonJob(jobId: string) {
    if (!window.confirm('放弃这次生成？已经生成的产物会保留，但系统不会自动重投。')) return;
    await withBusy(async () => {
      await api(`/operator/jobs/${jobId}/abandon`, json('POST', {
        evidence: 'local user abandoned an unreconciled render',
      }));
      await loadProject(projectId);
      report('已结束这次任务；产物保留，未重新提交。');
    });
  }

  async function validateWorkflow(profileId: string) {
    await withBusy(async () => {
      const result = await api<WorkflowProfile>(`/workflow-profiles/${profileId}/validate-managed`, json('POST', {}));
      await loadSettings(projectId);
      const validation = result.validated_against as { missing_nodes?: unknown[]; missing_inputs?: unknown[] } | null;
      report(validation && !validation.missing_nodes?.length && !validation.missing_inputs?.length
        ? '节点接口检查完成；仍需真实生成验证。' : '节点检查发现缺项，请展开验证详情。');
    });
  }

  /** Map the registered H3 node's own width/height inputs into the profile.
   *  Only ever adds a mapping the graph itself declares; a graph without a
   *  size input is refused by the server instead of being guessed. */
  async function bindStandardParameters(profileId: string) {
    await withBusy(async () => {
      const result = await api<WorkflowProfile>(`/workflow-profiles/${profileId}/standard-parameters`, json('POST', {}));
      await loadSettings(projectId);
      const mapped = 'width' in result.parameter_map && 'height' in result.parameter_map;
      report(mapped
        ? '已把 H3 节点的宽高输入接入画幅设置；下次开始制作即可按你选的分辨率渲染。'
        : '这个方案没有可接入的宽高输入。', mapped ? 'success' : 'error');
    });
  }

  return {
    // data
    projects, workflowKinds, workflowKindError, projectsLoaded, projectsLoadError, projectId, setProjectId, project, assets, styles, shots, jobs, style, setStyle,
    currentStyle, approvedAssets, projectTitle, setProjectTitle, mockScenario, setMockScenario,
    system, systemChecked, checkConnection, refreshWorkspace, production, profiles, routes, workflowProfiles, audit, preview, setPreview,
    notices, notice, report, dismissNotice, busy, dataEpoch, apiOnline,
    // generation settings
    queueProvider, realSubmissionAllowed,
    // loaders
    loadAudit, refreshAll,
    // actions
    createProject, createManual4Project, createMVProject, removeProjects, releaseLocksForProjects, saveStyle, freezeStyle, uploadAsset, confirmAssets, patchAssetMetadata,
    createShot, saveBindings, adoptShotStyle, applyStyleToAllShots, refreshStyleFreeze, unlockAsset,
    setShotContinuity, previewShot, queueShot, togglePause, loadJobQC, loadJobGates,
    suggestRepair, applyRepair, recheckReview, updateProjectSettings, createProfile, testProfile,
    setProfileKey, deleteProfile, routeProfile, registerWorkflow, validateWorkflow, deleteWorkflow,
    bindStandardParameters,
    abandonJob,
  };
}
