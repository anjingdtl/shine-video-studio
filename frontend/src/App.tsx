import DirectorSetupPanel from './components/DirectorSetupPanel';
import { PreproductionPanel } from './components/PreproductionPanel';
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import {
  AlertTriangle, ArrowDownToLine, Check, ChevronDown, CircleHelp, Clapperboard,
  Film, FolderKanban, Images, ListChecks, LockKeyhole, PenLine, RefreshCw, Settings2,
  ShieldCheck, SlidersHorizontal, Sparkles, Video, X,
} from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import { useStudio } from './useStudio';
import { DemoRibbon, ModeStatusEntry } from './components/ModeStatusEntry';
import { EngineStatusEntry } from './components/EngineStatusEntry';
import { DirectorStoryboardStage } from './components/StoryboardDraftSection';
import { ScriptEntryPanel } from './components/ScriptEntryPanel';
import { SchemaNotice } from './components/SchemaNotice';
import ShotPanel from './components/ShotPanel';
import ProductionPanel from './components/ProductionPanel';
import AuditPanel from './components/AuditPanel';
import FilmCrewPanel from './components/FilmCrewPanel';
import VideoLibraryPanel from './components/VideoLibraryPanel';
import TerminologyPanel from './components/TerminologyPanel';
import PreferencesPanel from './components/PreferencesPanel';
import { DirectorProductionRunPanel } from './components/DirectorProductionRunPanel';
import { DirectorShootPanel } from './components/DirectorShootPanel';
import { EpisodeStoryboardPanel, ShotMaterialsPanel, StoryboardBookPanel } from './components/StreamlinePanels';
import { JourneyBridge, JourneyRail } from './components/JourneyRail';
import { StageRailProvider } from './components/StageRail';
import { ModuleGuide } from './components/RequiredAction';
import { Meter } from './components/Meter';
import { HardwareMonitor } from './components/HardwareMonitor';
import { WorkStackMonitor } from './components/WorkStackMonitor';
import { GuideTip } from './components/GuideTip';
import type { RailBlocker } from './components/ActionRail';
import { describeBlocker, type ErrorActionTarget } from './errorActions';
import { ABANDONED_RENDER_FAILURE_CODE, UNCERTAIN_RENDER_FAILURE_CODES } from './constants';
import { ProjectPortfolio } from './components/ProjectPortfolio';
import { ProjectCreate } from './components/ProjectCreate';
import { getDirectorOverview, getJourney, presencePing, previewProjectDeletion, restartStack, restartStatus, supervisorPort, type DirectorOverview, type Journey, type JourneyStage } from './api';
import { AssetsWorkspace, type AssetCenterPage } from './asset-center/AssetsWorkspace';
import { ShineCopilot } from './components/ShineCopilot';
import { CopilotSettingsPage } from './components/CopilotSettingsPage';
import type { Asset, Project, WorkflowKind } from './api';
import { Manual4App } from './manual4/Manual4App';
import type { M4StageKey } from './manual4/api/client';
import { MVStudioApp } from './mv/MVStudioApp';
import type { MVStageKey } from './mv/api';
import { CloudDivider, PlaqueHeader, ThemeWatermark } from './components/ornaments/GuofengOrnaments';
import { ThemeSwitcher } from './components/ornaments/ThemeSwitcher';

/** 导演工作台是唯一入口。旧专业模式深链按用途映射到对应阶段或高级设置，
 *  不再保留第二套界面;安装器落地的 #setup 与旧 #v/… 书签都落到这里。 */
type DirectorPage = 'projects' | 'creative' | 'assets' | 'produce' | 'materials' | 'package' | 'run' | 'deliver' | 'library' | 'setup' | 'advanced' | 'copilot';
const DIRECTOR_PAGE_LABELS: Record<DirectorPage, string> = {
  projects: '项目管理', creative: '创意与剧本', assets: '剧本统筹', produce: '镜头拆解', materials: '拍摄素材准备', package: '导演包',
  run: '全片生产', deliver: '成片中心', library: '成片库', setup: '基础配置', advanced: '高级设置', copilot: 'AI 管家配置',
};
/** 旧专业模式锚点 → 导演页面。环境整备一律回基础配置;细调与诊断进高级设置。 */
const LEGACY_ANCHOR_PAGES: Record<string, DirectorPage> = {
  setup: 'setup', settings: 'advanced', preferences: 'advanced',
  overview: 'projects', assets: 'materials', preproduction: 'package',
  storyboard: 'produce', terminology: 'assets', production: 'run',
  'production-series': 'run', delivery: 'deliver', audit: 'advanced',
  'film-crew': 'advanced', 'h3-rulebook': 'advanced',
};
/** 主线阶段。完成态一律来自服务端 /journey，不在前端另算一套。
 *  顺序遵守一条原则：素材是为剧本和分镜服务的，所以「拍摄素材准备」排在
 *  「镜头拆解」之后 —— 分镜先定稿，素材库再按分镜的要求准备。 */
const DIRECTOR_STAGES: Array<{ id: string; text: string; short?: string; icon: LucideIcon; page: DirectorPage; hint: string }> = [
  { id: 'script', text: '创意与剧本', icon: PenLine, page: 'creative', hint: '写想法或导入剧本，确认大纲' },
  { id: 'plan', text: '剧本统筹', icon: Film, page: 'assets', hint: '分集 · 冻结风格' },
  { id: 'storyboard', text: '镜头拆解', icon: ListChecks, page: 'produce', hint: '逐场分镜、对白与声音安排' },
  { id: 'assets', text: '拍摄素材准备', short: '素材准备', icon: Images, page: 'materials', hint: '按分镜定稿的清单准备素材并确认为主素材' },
  { id: 'package', text: '导演包', icon: LockKeyhole, page: 'package', hint: '冻结这次要拍的全部内容与执行政策' },
  { id: 'production', text: '视频生产', icon: Video, page: 'run', hint: '一次启动，后台跑完全部分集' },
  { id: 'post', text: '后期成片', icon: ArrowDownToLine, page: 'deliver', hint: '逐集剪辑、字幕、声音与交付' },
];

/** 导演模式每一阶段「为什么必须做」：页头引导块的一部分。 */
const DIRECTOR_STAGE_WHY: Record<string, string> = {
  '第 1 阶段': '大纲是后面分集、分镜和导演包的共同依据；没确认就没有可拍的依据。',
  '第 2 阶段': '分集方案与冻结风格是导演包冻结的前提；没定稿就不能派发。',
  '第 3 阶段': '镜头要引用已确认的分集与冻结的风格，否则拍出来接不成一部片。',
  '第 4 阶段': '拍摄需要已确认的参考素材。候选素材由你选定并采用后，才会绑定到镜头。',
  '第 5 阶段': '导演包冻结本次要拍的集与绑定，派发时还会重新核对一次。',
  '第 6 阶段': '整部作品只由一个运行推进，避免两批任务抢同一张显卡。',
  '第 7 阶段': '技术完成不等于认可，交付前需要你自己看过。',
};

type ProduceStageFocus = 'storyboard' | 'assets' | 'produce' | 'monitor';
const PRODUCE_FOCUS_LABELS: Record<ProduceStageFocus, string> = {
  storyboard: '剧本分镜', assets: '素材准备', produce: '排产制作', monitor: '进度与结果',
};

function resolveHash(hash: string): {
  ui: 'director' | 'assets';
  page: DirectorPage;
  anchor?: string;
  assetPage?: AssetCenterPage;
  packageId?: string;
  produceFocus?: ProduceStageFocus;
  m4Stage?: M4StageKey;
  mvStage?: MVStageKey;
} {
  const raw = hash.replace(/^#/, '');
  if (raw === 'mv' || raw === 'm4') return { ui: 'director', page: 'creative' };
  if (raw.startsWith('mv/')) {
    const stageRaw = raw.slice(3).split('?')[0] as MVStageKey;
    const valid: MVStageKey[] = ['creative', 'timeline', 'produce', 'deliver'];
    return { ui: 'director', page: 'creative', mvStage: valid.includes(stageRaw) ? stageRaw : 'creative' };
  }
  if (raw.startsWith('m4/')) {
    const stageRaw = raw.slice(3).split('?')[0] as M4StageKey;
    const valid: M4StageKey[] = ['storyboard', 'materials', 'production', 'delivery'];
    return { ui: 'director', page: 'creative', m4Stage: valid.includes(stageRaw) ? stageRaw : 'storyboard' };
  }
  if (raw.startsWith('a/')) {
    const page = raw.slice(2).split('?')[0] as AssetCenterPage;
    const pages: AssetCenterPage[] = ['home', 'images', 'voices', 'library', 'assignments'];
    return { ui: 'assets', page: 'projects', assetPage: pages.includes(page) ? page : 'home' };
  }
  if (raw.startsWith('d/')) {
    const [path, query = ''] = raw.slice(2).split('?');
    const params = new URLSearchParams(query);
    const packageId = params.get('package') ?? undefined;
    const stageParam = params.get('stage') as ProduceStageFocus | null;
    const produceFocus = stageParam && Object.prototype.hasOwnProperty.call(PRODUCE_FOCUS_LABELS, stageParam)
      ? stageParam : undefined;
    let page = path as DirectorPage;
    // 旧四步深链（排产/进度）归并进七阶段的「视频生产」页，不再留在制作页。
    if (page === 'produce' && (produceFocus === 'produce' || produceFocus === 'monitor')) {
      page = 'run';
    }
    // 旧深链 #d/produce?stage=assets：素材准备已是独立一页，不再挂在镜头页里。
    if (page === 'produce' && produceFocus === 'assets') {
      page = 'materials';
    }
    if (Object.prototype.hasOwnProperty.call(DIRECTOR_PAGE_LABELS, page)) {
      return { ui: 'director', page, packageId, produceFocus: page === 'produce' ? produceFocus : undefined };
    }
    return { ui: 'director', page: 'projects' };
  }
  // 旧专业深链 #v/<板块>/<锚点> 与裸锚点(#setup 等):按用途落到导演工作台。
  const anchor = raw.startsWith('v/') ? (raw.split('/')[2] || raw.split('/')[1] || '') : raw;
  if (raw.startsWith('v/')) {
    const viewPart = raw.split('/')[1];
    if (!anchor && viewPart === 'setup') return { ui: 'director', page: 'setup' };
    if (!anchor && viewPart === 'delivery') return { ui: 'director', page: 'deliver' };
    if (!anchor && viewPart === 'production') return { ui: 'director', page: 'projects' };
    if (!anchor) return { ui: 'director', page: 'advanced' };
  }
  const page = LEGACY_ANCHOR_PAGES[anchor];
  if (page) return { ui: 'director', page, anchor: LEGACY_ANCHOR_PAGES[anchor] === 'advanced' ? anchor : undefined };
  return { ui: 'director', page: 'projects' };
}

function journeyCount(stage: JourneyStage | undefined, key: string): number | null {
  const value = stage?.facts[key];
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

/** 阶段页内的专业细节折叠区:按用途放回对应阶段,不再需要第二套界面。 */
function StageDock({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return <details className="stage-dock" id={id}>
    <summary className="produce-focus-summary"><span className="focus-summary-label">{title}</span></summary>
    {children}
  </details>;
}

function showDock(id: 'film-crew' | 'audit') {
  const dock = document.getElementById(id);
  if (dock instanceof HTMLDetailsElement) {
    dock.open = true;
    dock.querySelector('summary')?.focus();
    dock.scrollIntoView({ block: 'start' });
  }
}

function App() {
  const studio = useStudio();
  const {
    projects, workflowKinds, workflowKindError, projectsLoaded, projectsLoadError, projectId, setProjectId, project, assets, styles, shots, jobs,
    currentStyle, approvedAssets, projectTitle, setProjectTitle, mockScenario, setMockScenario,
    system, systemChecked, apiOnline, checkConnection, refreshWorkspace, production, profiles, routes, workflowProfiles, audit, preview, setPreview,
    notices, report, dismissNotice, busy, dataEpoch,
    loadAudit, refreshAll,
    createProject, createManual4Project, createMVProject, removeProjects, releaseLocksForProjects,
    createShot, saveBindings, adoptShotStyle, applyStyleToAllShots, refreshStyleFreeze,
    previewShot, queueShot, togglePause, loadJobQC, loadJobGates,
    suggestRepair, applyRepair, recheckReview, updateProjectSettings, createProfile, testProfile,
    setProfileKey, deleteProfile, routeProfile, registerWorkflow, validateWorkflow, deleteWorkflow,
    bindStandardParameters, abandonJob,
  } = studio;

  // 等待人工决定的镜头（结果未知 / 已放弃）：运行卡与任务明细读同一份台账；
  // 同一镜头在新一轮运行已经重拍推进（存在更新的 job）时，旧的已放弃记录不再冒充待决定项。
  const attentionJobs = useMemo(() => {
    const latestCreatedByShot = new Map<string, string>();
    for (const job of jobs) {
      const prev = latestCreatedByShot.get(job.shot_id);
      if (!prev || job.created_at > prev) latestCreatedByShot.set(job.shot_id, job.created_at);
    }
    return jobs.filter((job) => {
      if (job.status === 'NEEDS_REVIEW' && UNCERTAIN_RENDER_FAILURE_CODES.includes(job.failure_code ?? '')) {
        return true;
      }
      if (job.status === 'FAILED' && job.failure_code === ABANDONED_RENDER_FAILURE_CODE) {
        return job.created_at >= (latestCreatedByShot.get(job.shot_id) ?? job.created_at);
      }
      return false;
    });
  }, [jobs]);

  // 旧深链落到导演工作台后,地址栏统一成规范 #d/… 形式:刷新、前进后退
  // 与分享链接都落在同一套入口上,不再保留第二套地址。
  useEffect(() => {
    const raw = window.location.hash;
    if (raw.startsWith('#d/produce?stage=assets')) {
      window.history.replaceState(null, '', '#d/materials');
      return;
    }
    if (raw && !raw.startsWith('#d/') && !raw.startsWith('#a/') && !raw.startsWith('#m4/') && !raw.startsWith('#mv/')) {
      const route = resolveHash(raw);
      if (route.ui === 'director') {
        window.history.replaceState(null, '', `#d/${route.page}`);
      }
    }
  }, []);

  const [ui, setUi] = useState<'director' | 'assets'>(() => resolveHash(window.location.hash).ui);
  const [assetPage, setAssetPage] = useState<AssetCenterPage>(() => resolveHash(window.location.hash).assetPage ?? 'home');
  const [assetReturnHash, setAssetReturnHash] = useState(() => window.location.hash.startsWith('#a/') ? '#d/projects' : (window.location.hash || '#d/projects'));
  const [directorPage, setDirectorPage] = useState<DirectorPage>(() => resolveHash(window.location.hash).page);
  const [retakeFocus, setRetakeFocus] = useState<{ episodeId: string; shotId: string }>();
  const [m4Stage, setM4Stage] = useState<M4StageKey | undefined>(() => resolveHash(window.location.hash).m4Stage);
  const [mvStage, setMvStage] = useState<MVStageKey | undefined>(() => resolveHash(window.location.hash).mvStage);
  const [newWorkflowKind, setNewWorkflowKind] = useState<WorkflowKind>('director7');
  const currentWorkflowKind: WorkflowKind = projectId ? (workflowKinds[projectId] ?? 'director7') : 'director7';
  const isManual4 = currentWorkflowKind === 'manual4';
  const isMV = currentWorkflowKind === 'mv';
  const isStandaloneLine = isManual4 || isMV;
  const director7Projects = (projects as Project[]).filter((row) => {
    const kind = workflowKinds[row.id] ?? 'director7';
    return kind !== 'manual4' && kind !== 'mv';
  });
  // The portfolio already knows the destination work's next step. Never reuse
  // the previous work's journey; standalone apps read their own fresh projection.
  // Quick switch has no portfolio row. Reuse the target's normal /journey
  // response once, without fetching again or overriding a later explicit tab.
  const resumeSeven = useRef<string | null>(null);
  function journeyPage(step: string | null | undefined): DirectorPage {
    return step === null ? 'deliver' : DIRECTOR_STAGES.find((item) => item.id === step)?.page ?? 'creative';
  }
  function openWork(id: string, step?: string | null, productionPage?: 'run' | 'produce') {
    resumeSeven.current = null;
    if (id !== projectId) setProjectId(id);
    const kind = workflowKinds[id] ?? 'director7';
    if (kind === 'director7') {
      const target = step === undefined && journey?.project_id === id && !directorPackageId
        ? journey.next_stage : step;
      goToDirectorPage(productionPage ?? journeyPage(target));
      if (!productionPage && target === undefined) resumeSeven.current = id;
      return;
    }
    const m4 = kind === 'manual4';
    setM4Stage(m4 && productionPage ? 'production' : undefined);
    setMvStage(!m4 && productionPage ? 'produce' : undefined);
    setDirectorPackageId(undefined);
    setRetakeFocus(undefined);
    setUi('director');
    setDirectorPage('creative');
    const line = m4 ? '#m4' : '#mv';
    window.history.pushState(null, '', productionPage ? line + (m4 ? '/production' : '/produce') : line);
    window.scrollTo({ top: 0 });
  }
  const handleSwitchProject = (nextId: string) => {
    if (['projects', 'setup', 'advanced', 'copilot'].includes(directorPage)) {
      setProjectId(nextId);
      return;
    }
    if (directorPage === 'library' && (workflowKinds[nextId] ?? 'director7') === 'director7') {
      setProjectId(nextId);
      goToDirectorPage(directorPage);
      return;
    }
    openWork(nextId);
  };
  /** The exact package a deep link named, so the workbench opens that one. */
  const [directorPackageId, setDirectorPackageId] = useState<string | undefined>(
    () => resolveHash(window.location.hash).packageId);
  const [setupFocusTab, setSetupFocusTab] = useState<'env' | 'models' | 'extra'>('env');
  /** 新建从所选生产线的第 1 步进入；续作才读取服务端下一步。 */
  const createProjectAndEnter = async () => {
    if (newWorkflowKind === 'manual4') {
      const created = await createManual4Project();
      if (created) {
        setM4Stage('storyboard');
        setUi('director');
        setDirectorPage('creative');
        window.history.pushState(null, '', '#m4/storyboard');
        window.scrollTo({ top: 0 });
      }
      return;
    }
    if (newWorkflowKind === 'mv') {
      const created = await createMVProject();
      if (created) {
        setMvStage('creative');
        setUi('director');
        setDirectorPage('creative');
        window.history.pushState(null, '', '#mv/creative');
        window.scrollTo({ top: 0 });
      }
      return;
    }
    const created = await createProject();
    if (created) goToDirectorPage('creative');
  };
  const [helpOpen, setHelpOpen] = useState(false);
  const [reconnectPhase, setReconnectPhase] = useState<'checking' | 'loading' | null>(null);
  const [reconnectError, setReconnectError] = useState('');
  const reconnecting = reconnectPhase !== null;
  const reconnectLabel = reconnectPhase === 'checking' ? '正在检查后端…' : '后端已连接，正在读取作品…';

  async function reconnectWorkbench() {
    if (reconnecting) return;
    setReconnectError('');
    setReconnectPhase('checking');
    try {
      if (!await checkConnection()) {
        setReconnectError('后端未响应。可点「重启后台」由本机监督进程安全重启，或双击项目根目录的「一键启动 Shine 视频工作台」。');
        return;
      }
      setReconnectPhase('loading');
      await refreshWorkspace(1);
    } catch {
      setReconnectError('后端连接检查已通过，但作品数据读取失败。请重新连接。');
    } finally {
      setReconnectPhase(null);
    }
  }

  const [restartPhase, setRestartPhase] = useState<'starting' | null>(null);
  const [restartError, setRestartError] = useState('');
  /** 重连无效时由常驻监督进程重启后台：空闲门禁拒绝活工作，页内显示进度与具名拒绝。 */
  async function restartBackend() {
    if (restartPhase) return;
    setRestartError('');
    setRestartPhase('starting');
    try {
      const begun = await restartStack();
      if (begun.code === 'STACK_BUSY') {
        setRestartError(`后台仍有进行中的制作或租约，已拒绝重启：${begun.detail ?? ''}`);
        return;
      }
      if (begun.code) {
        setRestartError(`监督进程拒绝重启（${begun.code}）。`);
        return;
      }
      for (let i = 0; i < 150; i++) {
        await new Promise((resolve) => window.setTimeout(resolve, 1500));
        const status = await restartStatus();
        if (status.phase === 'ready') {
          await reconnectWorkbench();
          return;
        }
        if (status.phase === 'failed' || status.phase === 'refused') {
          setRestartError(status.detail || '重启失败，请查看 run/logs/supervisor.err.log。');
          return;
        }
      }
      setRestartError('重启超时，请查看 run/logs/supervisor.err.log。');
    } catch {
      setRestartError(`无法连接监督进程（127.0.0.1:${supervisorPort()}）。请先用启动器启动一次以拉起监督进程。`);
    } finally {
      setRestartPhase(null);
    }
  }

  useEffect(() => { void presencePing(); const timer = window.setInterval(() => { void presencePing(); }, 20000); return () => window.clearInterval(timer); }, []);

  /** 进入高级设置(审计追踪所在页)自动读一次最新操作记录,不必先手动点刷新。 */
  useEffect(() => {
    if (directorPage !== 'advanced' || !projectId || isStandaloneLine) return;
    loadAudit(projectId, 0).catch((error: Error) => report(error.message, 'error'));
  }, [directorPage, projectId, isStandaloneLine, loadAudit]);


  /** 七阶段完成态：全部来自服务端 /journey，包含本次范围、版本和真实服务端状态。 */
  const [journey, setJourney] = useState<Journey | null>(null);
  /** 读取状态与结果分开：读不到进度 ≠ 全部完成，失败必须如实显示并可重试。 */
  const [journeyState, setJourneyState] = useState<'idle' | 'loading' | 'ready' | 'error'>('idle');
  const [journeyError, setJourneyError] = useState('');
  const [journeyRetry, setJourneyRetry] = useState(0);
  const journeyScope = projectId && !isStandaloneLine ? `${projectId}::${directorPackageId ?? ''}` : '';
  const journeyScopeRef = useRef('');
  const hasJourneyForScopeRef = useRef(false);
  useEffect(() => {
    if (!projectId || isStandaloneLine) {
      journeyScopeRef.current = '';
      hasJourneyForScopeRef.current = false;
      setJourney(null);
      setJourneyState('idle');
      return;
    }
    let alive = true;
    const scopeChanged = journeyScopeRef.current !== journeyScope;
    journeyScopeRef.current = journeyScope;
    if (scopeChanged || !hasJourneyForScopeRef.current) {
      // Switching works / packages or retrying from empty: never show the previous
      // work's stages while loading. Same-scope background refreshes keep the
      // existing ready state so the JourneyRail banner never flickers.
      hasJourneyForScopeRef.current = false;
      setJourney(null);
      setJourneyState('loading');
    }
    // The journey and the overview must describe the SAME scope: a deep link
    // that names a package projects that package everywhere, never the newest
    // package here and the named one there (C-06a).
    getJourney(projectId, directorPackageId ? { packageId: directorPackageId } : undefined)
      .then((row) => {
        if (!alive) return;
        hasJourneyForScopeRef.current = true;
        if (resumeSeven.current === row.project_id && row.project_id === projectId) {
          resumeSeven.current = null;
          const page = journeyPage(row.next_stage);
          setDirectorPage(page);
          window.history.replaceState(null, '', `#d/${page}`);
        }
        setJourney(row);
        setJourneyState('ready');
        setJourneyError('');
      })
      .catch((error) => {
        if (!alive) return;
        hasJourneyForScopeRef.current = false;
        setJourney(null);
        setJourneyState('error');
        setJourneyError(error instanceof Error ? error.message : String(error));
      });
    return () => { alive = false; };
  }, [projectId, isStandaloneLine, dataEpoch, journeyRetry, directorPackageId, journeyScope]);
  /** V2 统一只读投影：项目与按集状态都来自这一份聚合，前端不自行猜完成度。 */
  const [overview, setOverview] = useState<DirectorOverview | null>(null);
  useEffect(() => {
    if (!projectId || isStandaloneLine) { setOverview(null); return; }
    let alive = true;
    setOverview((current) => (current && current.project_id === projectId ? current : null));
    getDirectorOverview(projectId, { packageId: directorPackageId })
      .then((row) => { if (alive) setOverview(row); })
      .catch(() => { if (alive) setOverview(null); });
    return () => { alive = false; };
  }, [projectId, isStandaloneLine, dataEpoch, journeyRetry, directorPackageId]);
  /** 生产还在推进 = 本次运行仍活跃，或还有排队/生成中的任务。
   *  推进期间按固定间隔跟读同一份权威投影（journey/overview），停止后再收敛读一次：
   *  ⑥ 的集卡、右轨与运行卡不能各自保留不同时刻的旧事实——后台拍完了，页面还写
   *  「拍摄中 / 没有当前有效成片」就是一套事实多处显示的反例。 */
  const productionMoving = useMemo(() => {
    if (overview?.run?.active) return true;
    return jobs.some((job) => ['PLANNED', 'READY', 'QUEUED', 'SUBMITTING', 'RUNNING', 'QC_PENDING']
      .includes(job.status));
  }, [overview, jobs]);
  const [projectionEpoch, setProjectionEpoch] = useState(0);
  const wasMoving = useRef(false);
  useEffect(() => {
    if (!projectId) return;
    if (productionMoving) {
      wasMoving.current = true;
      const timer = window.setInterval(() => setProjectionEpoch((n) => n + 1), 5000);
      return () => window.clearInterval(timer);
    }
    if (wasMoving.current) {
      wasMoving.current = false;
      setProjectionEpoch((n) => n + 1);
    }
  }, [productionMoving, projectId]);
  /** 跟读只更新事实，不重置 loading 态：读失败保留上一次真实投影，手动重试另有入口。 */
  useEffect(() => {
    if (!projectId || isStandaloneLine || projectionEpoch === 0) return;
    let alive = true;
    getJourney(projectId, directorPackageId ? { packageId: directorPackageId } : undefined)
      .then((row) => { if (alive) { setJourney(row); setJourneyState('ready'); setJourneyError(''); } })
      .catch(() => undefined);
    getDirectorOverview(projectId, { packageId: directorPackageId })
      .then((row) => { if (alive) setOverview(row); })
      .catch(() => undefined);
    return () => { alive = false; };
  }, [projectId, projectionEpoch, directorPackageId]);
  const outlineConfirmed = Boolean(
    journey?.stages.find((stage) => stage.id === 'script')?.facts?.['outline_confirmed'],
  );
  const stageDone: Record<string, boolean> = useMemo(() => Object.fromEntries(
    (journey?.stages ?? []).map((stage) => [stage.id, stage.done]),
  ), [journey]);
  const stageBlockers: Record<string, number> = useMemo(() => Object.fromEntries(
    (journey?.stages ?? []).map((stage) => [stage.id, stage.blockers.length]),
  ), [journey]);
  /** 操作栏待办来自服务端 /journey 的 blocker，前端不另造完成态或阻塞。
   *  错误码经 errorActions 映射为「一句原因 + 去处理」，未知码保留原文。 */
  const railBlockers = (stageId: string): RailBlocker[] =>
    (journey?.stages.find((stage) => stage.id === stageId)?.blockers ?? [])
      .map((blocker) => {
        const described = describeBlocker(blocker.code, blocker.message);
        // 已经站在这一页时，不提供指向本页的动作：点了地址栏不变、页面也不变，
        // 用户只会得到一个零进展的按钮。这时改指真正的上游前置（第 1 阶段大纲确认），
        // 而不是把「要做什么」一起藏起来。
        const direct = described.action;
        const directPage = direct ? blockerTargetPage(direct.target) : null;
        const selfLoop = directPage !== null && directPage === directorPage;
        // 只有大纲真的还没确认时，在本页才回指第 1 阶段；大纲已确认时本页就是生成分镜书的起点。
        const allowSelfLoopFallback = !(
          blocker.code === 'EPISODE_PLAN_NOT_CONFIRMED' && outlineConfirmed
        );
        const fallback = selfLoop && allowSelfLoopFallback ? described.selfLoopAction : undefined;
        const fallbackPage = fallback ? blockerTargetPage(fallback.target) : null;
        const effective = selfLoop
          ? (fallback && fallbackPage !== directorPage ? fallback : undefined)
          : direct;
        return {
          code: blocker.code,
          reason: described.reason,
          action: effective
            ? { label: effective.label, go: resolveBlockerTarget(effective.target) }
            : undefined,
        };
      });
  /** 目标语义键 → 导演页面：用于判断一个动作是不是指向当前页。 */
  function blockerTargetPage(target: ErrorActionTarget): DirectorPage | null {
    switch (target) {
      case 'setup-models':
      case 'setup-env': return 'setup';
      case 'assets-stage': return 'materials';
      case 'plan-stage': return 'assets';
      case 'package-stage': return 'package';
      case 'creative-stage': return 'creative';
      case 'produce-stage': return 'produce';
      case 'run-stage': return 'run';
      case 'library': return 'library';
      case 'consent': return 'creative';
      case 'retry-scene': return 'materials';
      case 'split-plan': return 'materials';
    }
  }
  function resolveBlockerTarget(target: ErrorActionTarget): () => void {
    switch (target) {
      case 'setup-models': return () => goToDirectorSetup('models');
      case 'setup-env': return () => goToDirectorSetup('env');
      case 'assets-stage': return () => goToDirectorPage('materials');
      case 'plan-stage': return () => goToDirectorPage('assets');
      case 'package-stage': return () => goToDirectorPage('package');
      case 'creative-stage': return () => goToDirectorPage('creative');
      case 'produce-stage': return () => goToDirectorPage('produce');
      case 'run-stage': return () => goToDirectorPage('run');
      case 'library': return () => goToDirectorPage('library');
      case 'consent': return () => goToDirectorPage('creative');
      case 'retry-scene': return () => goToDirectorPage('materials');
      case 'split-plan': return () => goToDirectorPage('materials');
    }
  }
  /** 生产阶段完成 = 本次范围内每个镜头都有当前有效成片，不是“有一个视频”。 */
  const deliverableReady = stageDone.production ?? false;
  const productionNeedsReview = overview?.run?.status === 'NEEDS_REVIEW';
  /** 素材阶段的“还缺几项”：来自服务端 facts，缺图不堵流程但要让用户看见。 */
  const materialStage = journey?.stages.find((stage) => stage.id === 'assets');
  const materialMissing = journeyCount(materialStage, 'material_missing_count') ?? 0;
  const storyboardStage = journey?.stages.find((stage) => stage.id === 'storyboard');
  const productionStage = journey?.stages.find((stage) => stage.id === 'production');
  const projectShotCount = journeyCount(storyboardStage, 'confirmed_shot_count')
    ?? journeyCount(storyboardStage, 'planned_shot_count')
    ?? journeyCount(storyboardStage, 'shot_count')
    ?? shots.length;
  const plannedShotCount = journeyCount(storyboardStage, 'planned_shot_count') ?? projectShotCount;
  // 分集未物化时「在册」是 0，但逐场落镜已有真实镜头：页头与折叠行读同一份
  // journey 事实，不得一个说 0 一个说 13。
  const landedShotCount = ((storyboardStage?.facts?.episodes ?? []) as Array<{
    landed_shot_count?: number }>).reduce((sum, ep) => sum + (ep.landed_shot_count ?? 0), 0);
  const scopeShotCount = journeyCount(productionStage, 'scope_shot_count');
  const passedScopeCount = journeyCount(productionStage, 'passed_shot_count');
  const hasProductionScope = scopeShotCount !== null && scopeShotCount > 0;
  const productionScopeLabel = hasProductionScope && passedScopeCount !== null
    ? `${passedScopeCount}/${scopeShotCount} 个计划镜头已通过`
    : null;
  /** 第一个未完成的阶段；null 表示七阶段全部完成。 */
  const nextStage = journey?.next_stage
    ? DIRECTOR_STAGES.find((stage) => stage.id === journey.next_stage) ?? null
    : null;
  /** 当前页面对应、最该被高亮的阶段：下一步在本页时高亮它，否则高亮本页第一个未完成项。 */
  const activeDirectorStage = (() => {
    const pageStages = DIRECTOR_STAGES.filter((stage) => stage.page === directorPage);
    if (pageStages.length === 0) return null;
    if (nextStage?.page === directorPage && pageStages.some((stage) => stage.id === nextStage.id)) return nextStage;
    return pageStages.find((stage) => !stageDone[stage.id]) ?? pageStages[0];
  })();
  const heroGuidance = journeyState !== 'ready' || !journey
    ? (journeyState === 'error'
      ? { page: 'projects' as DirectorPage, cta: '重新读取进度', hint: `暂时读不到这部作品的进度（${journeyError || '服务未响应'}）。这不代表已经完成，请重试。` }
      : { page: 'projects' as DirectorPage, cta: '正在读取进度…', hint: '正在从本机服务读取这部作品七个阶段的真实状态。' })
    : nextStage
      ? { page: nextStage.page, cta: `继续：${nextStage.text}`, hint: nextStage.hint }
      : { page: 'deliver' as DirectorPage, cta: '查看成片', hint: '全部选定范围已交付，去成片中心播放、核对并导出；艺术验收仍需你确认。' };
  /** 顶部状态入口只做跳转:环境缺项去基础配置,生产中去看实际进度。
   *  不再打开第二套整备向导——整备只有一个入口。 */
  function handleModeAction(action: 'enable_real' | 'start_making' | 'view_progress' | 'check_fix') {
    // 待核对的是某部作品的拍摄：直达它的视频生产页，而不是把人送进基础配置。
    if (action === 'check_fix' && production?.code === 'LEASE_RECONCILE_REQUIRED'
        && production.focus?.project_id) {
      openWork(production.focus.project_id, undefined, 'run');
      return;
    }
    if (action === 'enable_real' || action === 'check_fix') goToDirectorSetup('env');
    else if (projectId) openWork(projectId, undefined, action === 'view_progress' ? 'run' : 'produce');
    else goToDirectorPage('projects');
  }

  function goToDirectorPage(page: DirectorPage, stageId?: string) {
    resumeSeven.current = null;
    setUi('director');
    setDirectorPage(page);
    setRetakeFocus(undefined);
    setDirectorPackageId(undefined);
    if (page === 'produce' && stageId) {
      // 镜头页只有一个工作区；旧锚点保留为滚动定位，不再切换分区。
      const dockId = stageId === 'storyboard' ? 'episode-storyboard' : null;
      if (dockId) window.setTimeout(() => document.getElementById(dockId)?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 90);
    }
    window.history.pushState(null, '', `#d/${page}`);
    window.scrollTo({ top: 0 });
  }

  function goToAssets(page: AssetCenterPage = 'home') {
    resumeSeven.current = null;
    if (ui !== 'assets') setAssetReturnHash(window.location.hash || `#d/${directorPage}`);
    setAssetPage(page);
    setUi('assets');
    window.history.pushState(null, '', `#a/${page}`);
    window.scrollTo({ top: 0 });
  }

  function leaveAssets() {
    const route = resolveHash(assetReturnHash);
    if (route.ui === 'director') {
      setUi('director');
      setDirectorPage(route.page);
      setDirectorPackageId(route.packageId);
      setM4Stage(route.m4Stage);
      setMvStage(route.mvStage);
      window.history.pushState(null, '', assetReturnHash);
      window.scrollTo({ top: 0 });
    } else {
      goToDirectorPage('projects');
    }
  }

  function goToDirectorSetup(tab: 'env' | 'models' | 'extra' = 'env') {
    resumeSeven.current = null;
    setSetupFocusTab(tab);
    setUi('director');
    setDirectorPage('setup');
    window.history.pushState(null, '', '#d/setup');
    window.scrollTo({ top: 0 });
  }

  useEffect(() => {
    if (!helpOpen) return;
    const onKey = (event: KeyboardEvent) => { if (event.key === 'Escape') setHelpOpen(false); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [helpOpen]);

  /** 浏览器前进/后退：按地址栏恢复页面。旧专业深链同样落到导演工作台。 */
  useEffect(() => {
    const onPop = () => {
      resumeSeven.current = null;
      const target = resolveHash(window.location.hash);
      if (target.ui === 'assets') {
        setUi('assets');
        setAssetPage(target.assetPage ?? 'home');
        return;
      }
      setUi('director');
      setDirectorPage(target.page);
      if (target.m4Stage) setM4Stage(target.m4Stage);
      if (target.mvStage) setMvStage(target.mvStage);
      setDirectorPackageId(target.packageId);
      // 旧深链落到导演页后,地址栏统一成规范 #d/… 形式。
      const raw = window.location.hash;
      if (raw && !raw.startsWith('#d/') && !raw.startsWith('#a/') && !raw.startsWith('#m4/') && !raw.startsWith('#mv/')) {
        window.history.replaceState(null, '', `#d/${target.page}`);
      }
      if (target.anchor) {
        window.setTimeout(() => document.getElementById(target.anchor!)?.scrollIntoView({ behavior: 'auto', block: 'start' }), 90);
      }
    };
    window.addEventListener('popstate', onPop);
    window.addEventListener('hashchange', onPop);
    return () => {
      window.removeEventListener('popstate', onPop);
      window.removeEventListener('hashchange', onPop);
    };
  });

  /** 启动深链（安装器落地 #setup、旧 #v/production/assets 等）:落到映射页并定位区块。 */
  const initialRoute = useMemo(() => resolveHash(window.location.hash), []);
  const deepLinkDone = useRef(false);
  useEffect(() => {
    if (deepLinkDone.current || !initialRoute.anchor) return;
    deepLinkDone.current = true;
    const anchor = initialRoute.anchor;
    const timer = window.setTimeout(() => {
      document.getElementById(anchor)?.scrollIntoView({ behavior: 'auto', block: 'start' });
    }, 350);
    return () => window.clearTimeout(timer);
  }, [initialRoute, project]);

  /** 每一阶段为什么必须做：引导块要说清不做的代价，不只说这一步要做什么。 */
  const directorPageIntro = (kicker: string, title: ReactNode, desc: string, aside?: ReactNode) => (
    <header className="director-page-head">
      <div className="director-page-head-copy">
        <PlaqueHeader as="h1" kicker={kicker} title={title} className="director-stage-plaque" />
        <ModuleGuide what={desc} why={DIRECTOR_STAGE_WHY[kicker]} />
      </div>
      {aside && <div className="director-page-head-aside">{aside}</div>}
    </header>
  );

  const modeLabel = production?.label ?? '状态未知';
  const needsSetup = !!production && !['READY', 'RUNNING'].includes(production.mode);

  if (ui === 'assets') {
    return <>
      <AssetsWorkspace
        page={assetPage}
        onNavigate={(page) => { setAssetPage(page); window.scrollTo({ top: 0 }); }}
        onWorkspace={(space) => {
          if (space === 'director') { leaveAssets(); return; }
          const page: DirectorPage = space === 'copilot' ? 'copilot' : 'advanced';
          setUi('director');
          setDirectorPage(page);
          window.history.pushState(null, '', `#d/${page}`);
          window.scrollTo({ top: 0 });
        }}
        onOpenImageSetup={() => {
          goToDirectorSetup();
          window.setTimeout(() => document.getElementById('image-capability')?.scrollIntoView({ block: 'start' }), 60);
        }}
        projects={director7Projects}
        projectId={isStandaloneLine ? '' : projectId}
        projectAssets={isStandaloneLine ? [] : (assets as Asset[])}
      />
      <ShineCopilot
        pageId={`assets-${assetPage}`}
        pageLabel="素材中心"
        projectId={isStandaloneLine ? undefined : (projectId || undefined)}
        needsSetup={needsSetup}
      />
    </>;
  }

  const workspaceReconnect = <div className="workspace-reconnect" aria-busy={reconnecting || restartPhase !== null}>
    <button type="button" className="btn-secondary" disabled={reconnecting || restartPhase !== null} onClick={reconnectWorkbench}>
      {reconnecting ? reconnectLabel : '重新连接'}
    </button>
    <button type="button" className="btn-secondary" disabled={reconnecting || restartPhase !== null} onClick={restartBackend}>
      {restartPhase ? '正在重启后台…' : '重启后台'}
    </button>
    {(reconnecting || restartPhase) && <div role="status"><Meter label={restartPhase ? '正在重启后台…' : reconnectLabel} value={0} tone="busy" /></div>}
    {reconnectError && <p role="alert">{reconnectError}</p>}
    {restartError && <p role="alert">{restartError}</p>}
  </div>;

  return (
    <div className="app-shell ui-director">
      <aside className="director-sidebar">
        <div className="director-sidebar-brand">
          <div className="brand-mark"><Clapperboard size={18} /></div>
          <div><b>SHINE</b><span>导演工作台</span></div>
        </div>
        <nav className="director-sidebar-nav" aria-label="导演工作台导航">
          <button type="button" className={directorPage === 'projects' ? 'active' : ''}
            onClick={() => goToDirectorPage('projects')}>
            <FolderKanban size={15} /><span>项目管理</span>
          </button>
          <button type="button" onClick={() => goToAssets('home')}>
            <Images size={15} /><span>素材中心</span>
          </button>
          {!isStandaloneLine && <button type="button" className={directorPage === 'library' ? 'active' : ''}
            onClick={() => goToDirectorPage('library')}>
            <Film size={15} /><span>成片库</span>
          </button>}
          <button type="button"
            className={`${directorPage === 'setup' ? 'active' : ''} ${needsSetup ? 'needs-setup' : ''}`}
            onClick={() => goToDirectorSetup('env')}>
            <Settings2 size={15} /><span>基础配置</span>
            {needsSetup && <i className="setup-entry-dot" aria-hidden="true" />}
            {needsSetup && <em className="sidebar-tip">先配这里</em>}
          </button>
          <button type="button" className={directorPage === 'advanced' ? 'active' : ''}
            onClick={() => goToDirectorPage('advanced')}>
            <SlidersHorizontal size={15} /><span>高级设置</span>
          </button>
          <button type="button" className={directorPage === 'copilot' ? 'active' : ''}
            onClick={() => goToDirectorPage('copilot')}>
            <Sparkles size={15} /><span>AI 管家配置</span>
          </button>
        </nav>
        <div className="sidebar-monitors">
          <HardwareMonitor />
          <WorkStackMonitor />
        </div>
        <div className="director-sidebar-foot">
          <i aria-hidden="true" className={`status-led ${apiOnline ? '' : systemChecked ? 'offline' : 'checking'}`} />
          <span>{apiOnline ? '本机服务在线' : systemChecked ? '本机服务失联' : '正在检查服务'}</span>
        </div>
        <ThemeWatermark placement="sidebar" />
      </aside>

      <main className="main-content">
        <header className="topbar director-topbar">
          <span className="gf-topbar-watermark-clip" aria-hidden="true">
            <ThemeWatermark placement="topbar" />
          </span>
          <div className="topbar-context">
            <nav className="breadcrumb" aria-label="当前位置">
              <span>工作区</span><span className="crumb-slash">/</span>
              <b>{isManual4 && directorPage !== 'projects' && directorPage !== 'setup' && directorPage !== 'advanced' && directorPage !== 'copilot'
                ? 'H3 自主制片 · 四阶段'
                : isMV && directorPage !== 'projects' && directorPage !== 'setup' && directorPage !== 'advanced' && directorPage !== 'copilot'
                  ? 'Shine MV · 音乐驱动四阶段'
                  : DIRECTOR_PAGE_LABELS[directorPage]}</b>
            </nav>
            {project && (projects.length > 1
              ? <label className="project-switch">
                <span className="visually-hidden">快速切换作品</span>
                <Clapperboard size={12} aria-hidden="true" />
                <select aria-label="快速切换作品" value={projectId} onChange={(event) => handleSwitchProject(event.target.value)}>
                  {projects.map((row) => <option key={row.id} value={row.id}>{row.title}</option>)}
                </select>
                <ChevronDown size={12} aria-hidden="true" />
              </label>
              : <span className="project-chip"><Clapperboard size={12} aria-hidden="true" />{project.title}</span>)}
          </div>
          <div className="top-actions">
            <div className="topbar-status">
              <span className="service-status" aria-live="polite" title={apiOnline ? '工作台后端在线' : systemChecked ? '工作台后端失联' : '正在检查工作台后端'}>
                <i aria-hidden="true" className={`status-led ${apiOnline ? '' : systemChecked ? 'offline' : 'checking'}`} />
                <span className="service-status-text">{apiOnline ? '工作台后端在线' : systemChecked ? '工作台后端失联' : '正在检查工作台后端'}</span>
              </span>
              {system?.data_dir && <span className="service-status-data"
                title={`当前数据目录：${system.data_dir}`}>{system.data_dir}</span>}
              {system?.source_identity?.display && <span className="service-status-data"
                title={`运行代码身份：${system.source_identity.display}（${system.source_identity.kind || 'unknown'}）`}>
                {system.source_identity.display}</span>}
              {systemChecked && (!apiOnline || reconnecting || !!projectsLoadError) && <button type="button" className="btn-secondary"
                disabled={reconnecting}
                title="后端未启动时，请先启动本机工作台"
                onClick={reconnectWorkbench}>{reconnecting ? reconnectLabel : '重连工作台'}</button>}
              <ModeStatusEntry system={system} onAction={handleModeAction} />
              <EngineStatusEntry apiOnline={apiOnline} />
            </div>
            <div className="topbar-controls">
              <ThemeSwitcher />
              <button className="icon-button" title="刷新全部数据" aria-label="刷新全部数据" onClick={() => refreshAll().catch((error: Error) => report(error.message, 'error'))}><RefreshCw size={15} /></button>
              <button className="help-button" onClick={() => setHelpOpen(true)} title="帮助"><CircleHelp size={15} /> <span>帮助</span></button>
            </div>
            {reconnectError && projectsLoaded && <span role="alert" className="topbar-alert">{reconnectError}</span>}
          </div>
        </header>

        <div className="page-wrap">
          {directorPage === 'setup' && <DirectorSetupPanel
            focusTab={setupFocusTab}
            project={project}
            isManual4={isStandaloneLine}
            projectId={projectId}
            projectTitle={projectTitle}
            setProjectTitle={setProjectTitle}
            createProject={createProjectAndEnter}
            newWorkflowKind={newWorkflowKind}
            onChangeNewWorkflowKind={setNewWorkflowKind}
            system={system}
            profiles={profiles}
            routes={routes}
            workflowProfiles={workflowProfiles}
            busy={busy}
            refreshEpoch={dataEpoch}
            onRefresh={refreshAll}
            onProjectSettings={updateProjectSettings}
            onCreateProfile={createProfile}
            onTestProfile={testProfile}
            onSetKey={setProfileKey}
            onDeleteProfile={deleteProfile}
            onRoute={routeProfile}
            onRegisterWorkflow={registerWorkflow}
            onValidateWorkflow={validateWorkflow}
            onDeleteWorkflow={deleteWorkflow}
            onBindStandardParameters={bindStandardParameters}
          />}

          {directorPage === 'advanced' && <div className="director-page" id="advanced">
            {directorPageIntro(
              '高级设置',
              project && !isStandaloneLine ? <>显示偏好、制片规范与<em>审计追踪。</em></> : <>主题与<em>字号。</em></>,
              project && !isStandaloneLine ? '显示偏好用于本机，制片规范和审计记录来自当前作品。'
                : '主题和字号对全部作品生效。模型和环境请到「基础配置」调整。',
              <button type="button" className="btn-secondary" onClick={() => goToDirectorSetup('env')}>
                <Settings2 size={13} /> 回到基础配置
              </button>,
            )}
            {project && !isStandaloneLine && <nav aria-label="当前作品高级选项" className="inline-actions">
              <button type="button" className="btn-secondary" aria-controls="film-crew" onClick={() => showDock('film-crew')}>制片团队与 H3 规范</button>
              <button type="button" className="btn-secondary" aria-controls="audit" onClick={() => showDock('audit')}>审计记录</button>
            </nav>}
            <PreferencesPanel />
            {project && !isStandaloneLine && <>
              <StageDock id="film-crew" title="影视制片团队与 H3 官方规范(高级)">
                <FilmCrewPanel key={projectId} projectId={projectId} profiles={profiles} shots={shots} onRefresh={refreshAll} />
              </StageDock>
              <StageDock id="audit" title="审计追踪与操作记录">
                <AuditPanel
                  page={audit}
                  busy={busy}
                  onLoad={() => loadAudit(projectId, 0).catch((error: Error) => report(error.message, 'error'))}
                  onMore={() => loadAudit(projectId, audit?.items.length ?? 0).catch((error: Error) => report(error.message, 'error'))}
                />
              </StageDock>
            </>}
            {project && isManual4 && <div className="notice"><span>当前为四阶 H3 自主制片作品；制作审计与进度请查看四阶工作台。</span></div>}
            {project && isMV && <div className="notice"><span>当前为 Shine MV 音乐驱动作品；时间轴、任务进度与导出历史请查看 MV 工作台。</span></div>}
          </div>}

          {directorPage === 'copilot' && <>
            {directorPageIntro(
              'AI 管家配置',
              <>让管家有名字、有记忆，也<em>只记住你允许的事。</em></>,
              '身份、启动预读与长期记忆都保存在本机；记忆只是交流辅助，不改变正式业务裁决。',
              <button type="button" className="btn-secondary" onClick={() => goToDirectorPage('projects')}>
                <FolderKanban size={13} /> 回到项目管理
              </button>,
            )}
            <CopilotSettingsPage projects={projects} projectId={projectId || ''} />
          </>}

          <SchemaNotice />
          {directorPage !== 'setup' && directorPage !== 'advanced' && directorPage !== 'copilot' && !project && <section className="first-run card gf-ornate-card is-hero">
            <ThemeWatermark placement="hero" />
            <PlaqueHeader compact as="span" kicker="SHINE" title={newWorkflowKind === 'mv' ? '音乐影像工作台' : '国风短剧工作台'} />
            <div className="first-run-art"><Clapperboard size={30} /></div>
            {projectsLoaded ? <>
              <h2>{newWorkflowKind === 'mv' ? '为一首歌制作 MV'
                : newWorkflowKind === 'manual4' ? '按分镜书或提示词拍片' : '创建我的第一部AI短剧'}</h2>
              <p>{newWorkflowKind === 'mv' ? '用原曲做时间轴，选好人物后自动排片。'
                : newWorkflowKind === 'manual4' ? '已有分镜或 H3 提示词？直接导入，不必先编剧。'
                  : '从故事或剧本开始，按七个阶段完成一部短剧。'}</p>
              <ProjectCreate projectTitle={projectTitle} setProjectTitle={setProjectTitle} busy={busy}
                newWorkflowKind={newWorkflowKind} onChangeNewWorkflowKind={setNewWorkflowKind}
                onCreate={createProjectAndEnter} />
              <ol className="first-run-journey" aria-label="制作全旅程">
                {newWorkflowKind === 'mv' ? <>
                  <li className="now"><b>① 音乐与创意</b><span>导入原曲和人物图</span></li>
                  <li><b>② 音乐导演与排片</b><span>试听，核对镜头与分工</span></li>
                  <li><b>③ MV 独立制片</b><span>整曲开拍或按段重拍</span></li>
                  <li><b>④ 成片与交付</b><span>按原曲同步预览、导出</span></li>
                </> : newWorkflowKind === 'manual4' ? <>
                  <li className="now"><b>① 人工分镜书</b><span>导入分镜书或提示词</span></li>
                  <li><b>② 素材生成</b><span>上传或生成，确认采用</span></li>
                  <li><b>③ 排片生产</b><span>核对提示词和范围，开拍</span></li>
                  <li><b>④ 产出成片</b><span>预览、剪辑与交付</span></li>
                </> : DIRECTOR_STAGES.map((stage, index) => (
                  <li key={stage.id} className={index === 0 ? 'now' : undefined}>
                    <b>{'①②③④⑤⑥⑦'[index]} {stage.text}</b><span>{stage.hint}</span>
                  </li>
                ))}
              </ol>
              <div className="first-run-setup">
                <b>先建作品，按需配置</b>
                <span>{newWorkflowKind === 'director7' ? '提取大纲、生成分镜前配置文本模型，开拍前准备视频环境。'
                  : newWorkflowKind === 'manual4' ? '手工导入不需要文本模型，开拍前准备视频环境。'
                    : '开拍前准备视频环境。歌词自动匹配是可选能力，未安装也能排片。'}</span>
                <button className="btn-secondary" onClick={() => goToDirectorSetup('env')}>
                  <Settings2 size={13} /> 打开基础配置
                </button>
              </div>
            </> : <>
              <h2>{projectsLoadError ? '本机工作区暂时不可用' : '正在读取本机作品'}</h2>
              <p>{projectsLoadError || '正在连接本机服务。稍等片刻，已有作品会自动显示。'}</p>
              {workspaceReconnect}
            </>}
          </section>}

          {project && <>
            {/* 唯一的一条旅程：四阶挂载 Manual4App，MV 挂载 MVStudioApp，七阶维持原样。 */}
            {isManual4 && directorPage !== 'projects' && directorPage !== 'setup' && directorPage !== 'advanced' && directorPage !== 'copilot' && (
              <Manual4App
                key={`m4-${projectId}`}
                projectId={projectId}
                initialStage={m4Stage}
                onBackToProjects={() => goToDirectorPage('projects')}
                onGoSetup={() => goToDirectorSetup('env')}
                onMessage={report}
              />
            )}
            {isMV && directorPage !== 'projects' && directorPage !== 'setup' && directorPage !== 'advanced' && directorPage !== 'copilot' && (
              <MVStudioApp
                key={`mv-${projectId}`}
                projectId={projectId}
                initialStage={mvStage}
                resume={mvStage === undefined}
                onBackToProjects={() => goToDirectorPage('projects')}
                onGoSetup={() => goToDirectorSetup('env')}
                onMessage={report}
              />
            )}

            {!isStandaloneLine && directorPage !== 'setup' && directorPage !== 'projects' && directorPage !== 'advanced' && directorPage !== 'copilot' && <JourneyRail
              stages={DIRECTOR_STAGES}
              currentPage={directorPage}
              activeStageId={activeDirectorStage?.id ?? null}
              done={stageDone}
              blockers={stageBlockers}
              nextStage={nextStage}
              state={journeyState}
              error={journeyError}
              onNavigate={(stage) => goToDirectorPage(stage.page, stage.id)}
              onRetry={() => setJourneyRetry((n) => n + 1)}
            />}
            {!isStandaloneLine && <div className="demo-ribbon-slot" hidden={directorPage === 'setup' || directorPage === 'advanced' || directorPage === 'copilot'}><DemoRibbon production={production ?? {
              mode: 'BLOCKED', label: '状态未知', detail: '暂无法确认制作环境。', action: null, code: null,
              render_provider: 'mock', runtime_status: 'NOT_ACTIVATED', renderer_online: false,
              worker_online: false, running_jobs: 0, series_active: 0,
            }} onEnable={() => goToDirectorSetup('env')} /></div>}

            {directorPage === 'projects' && <div className="director-page">
              <section className="welcome-row">
                <div>
                  <PlaqueHeader as="h1" kicker="项目管理 · SHINE STUDIO" title={<>每一部作品，<em>都清清楚楚。</em></>} className="director-stage-plaque" />
                  <p>{isManual4
                    ? '当前选中的是四阶 H3 自主制片作品；点右侧按钮进入四阶段工作台。'
                    : isMV
                      ? '当前选中的是 Shine MV 音乐驱动作品；点右侧按钮进入 MV 四阶段工作台。'
                      : journeyState !== 'ready' || !journey
                        ? heroGuidance.hint
                        : '所有作品的进度和产出物都在这里；选中哪部就继续。'}</p>
                </div>
                <button className="btn-primary" disabled={!isStandaloneLine && journeyState === 'loading' && !journey}
                  onClick={() => {
                    if (!isStandaloneLine && journeyState === 'error') setJourneyRetry((n) => n + 1);
                    else openWork(projectId, journey?.next_stage);
                  }}>
                  {!isStandaloneLine && journeyState === 'error' ? '重新读取进度' : '打开当前作品'}
                </button>
                <GuideTip>按当前作品的制作进度继续</GuideTip>
              </section>
              {workflowKindError && (
                <div className="notice" role="alert">
                  <span>未能读取产线归属清单（{workflowKindError}）；请点顶部刷新避免误判产线类型。</span>
                </div>
              )}
              <ProjectPortfolio
                projects={projects as Project[]}
                workflowKinds={workflowKinds}
                currentProjectId={projectId}
                productionLabel={modeLabel}
                productionDetail={production?.detail}
                projectTitle={projectTitle}
                setProjectTitle={setProjectTitle}
                newWorkflowKind={newWorkflowKind}
                onChangeNewWorkflowKind={setNewWorkflowKind}
                busy={busy}
                refreshEpoch={dataEpoch}
                onOpen={openWork}
                onCreate={() => void createProjectAndEnter()}
                onPreviewDeletion={previewProjectDeletion}
                onDelete={removeProjects}
                onReleaseLocks={releaseLocksForProjects}
              />
            </div>}

            {!isStandaloneLine && <>

            <div className="director-page" id="creative" hidden={directorPage !== 'creative'}>
              <StageRailProvider stageId="script" stageLabel="第①步 · 创意与剧本" blockers={railBlockers('script')}>
              {directorPageIntro(
                '第 1 阶段',
                <>先有一个<em>能开拍的故事。</em></>,
                '写想法或导入剧本；确认大纲后进入统筹。',
                <>
                  <span className="head-chip">{project.title}</span>
                  {stageDone.script && <span className="portfolio-badge ok"><Check size={10} />已完成</span>}
                </>,
              )}
              <ScriptEntryPanel
                key={`script-entry-${projectId}`}
                projectId={projectId}
                onMessage={report}
                onDocumentReady={() => { refreshAll().catch(() => undefined); }}
                onGoSetupModels={() => goToDirectorSetup('models')}
              />
              </StageRailProvider>
            </div>

            <div className="director-page director-plan" id="plan-stage" hidden={directorPage !== 'assets'}>
              <StageRailProvider stageId="plan" stageLabel="第②步 · 剧本统筹" blockers={railBlockers('plan')}>
              {directorPageIntro(
                '第 2 阶段',
                <>把剧本切成<em>能拍的集。</em></>,
                '四个决定（风格、类型、集数、每集秒数）生成分镜书；一次确认同时定稿分集与风格。',
                <>
                  <span className="head-chip">{journey?.episode_plan ? `${journey.episode_plan.episodes} 集` : '分集待确认'}</span>
                  <span className={`head-chip ${currentStyle ? 'ok' : ''}`}>{currentStyle ? `风格第 ${currentStyle.version} 版` : '风格待冻结'}</span>
                </>,
              )}
              {/* ② 页保持挂载（同 2026-11-06 裁定）：未确认的表单编辑切页不丢；
                  刷新/重启后由面板从服务端已持久化决定读回。 */}
              <StoryboardBookPanel
                key={`book-${projectId}`}
                projectId={projectId}
                currentStyle={currentStyle}
                styles={styles}
                outlineConfirmed={outlineConfirmed}
                onApplyStyleToAllShots={() => void applyStyleToAllShots()}
                onRefreshFreeze={() => void refreshStyleFreeze()}
                onGoStage={(target) => { resolveBlockerTarget(target)(); }}
                onMessage={report}
                onConfirmed={() => refreshAll().catch(() => undefined)}
              />
              <StageDock id="terminology" title="人物名称与术语统一">
                <TerminologyPanel
                  key={`terminology-${projectId}`}
                  projectId={projectId}
                  busy={busy}
                  onMessage={report}
                />
              </StageDock>
              </StageRailProvider>
            </div>

            <div className="director-page" id="produce" hidden={directorPage !== 'produce'}>
              {directorPageIntro(
                '第 3 阶段',
                <>把故事拆成<em>能拍的镜头。</em></>,
                '后台逐场调用五个分镜工种并自动落镜；每一集独立推进，一集没拆完不影响其他集。',
                <>
                  <span className={`head-chip ${plannedShotCount || landedShotCount ? 'ok' : ''}`}>
                    {plannedShotCount ? `${plannedShotCount} 镜在册`
                      : landedShotCount ? `${landedShotCount} 镜已落 · 待整集确认` : '还没有分镜'}
                  </span>
                  <span className={`head-chip ${currentStyle ? 'ok' : ''}`}>{currentStyle ? `风格第 ${currentStyle.version} 版` : '风格待冻结'}</span>
                </>,
              )}
              <StageRailProvider stageId="storyboard" stageLabel="第③步 · 镜头拆解" blockers={railBlockers('storyboard')}>
                <EpisodeStoryboardPanel key={`ep-storyboard-${projectId}`} projectId={projectId}
                  active={directorPage === 'produce'}
                  onMessage={report} onJourneyRefresh={() => refreshAll().catch(() => undefined)}
                  onGoStage={(target) => { resolveBlockerTarget(target)(); }} />
                {routes.length === 0 && <div className="blocked-callout">
                  <Sparkles size={15} />
                  <span>AI 分镜能力未就绪：还没有配置模型服务。你仍然可以手工新建分镜，或</span>
                  <button type="button" className="btn-text" onClick={() => goToDirectorSetup('models')}>去配置模型服务</button>
                </div>}
                {directorPage === 'produce' && <>
                  <StageDock id="manual-storyboard" title="手工分镜草稿与单镜任务(高级)">
                    <DirectorStoryboardStage projectId={projectId} onMessage={report}
                      onJourneyRefresh={() => refreshAll().catch(() => undefined)} />
                    <ShotPanel
                      assets={assets}
                      shots={shots}
                      currentStyle={currentStyle}
                      busy={busy}
                      preview={preview}
                      onPreview={previewShot}
                      onQueue={queueShot}
                      onCreate={createShot}
                      onSaveBindings={saveBindings}
                      onAdoptStyle={adoptShotStyle}
                      setPreview={setPreview}
                    />
                  </StageDock>
                </>}
              </StageRailProvider>
            </div>

            <div className="director-page" id="materials" hidden={directorPage !== 'materials'}>
              {directorPageIntro(
                '第 4 阶段',
                <>镜头要什么，<em>就准备什么。</em></>,
                '清单只从已确认镜头派生；已有主素材直接复用，缺的必需项只暂停用到它的镜头。',
                <>
                  <span className="head-chip">{assets.length} 项素材</span>
                  <span className={`head-chip ${approvedAssets.length ? 'ok' : ''}`}>{approvedAssets.length} 项已批准锁定</span>
                </>,
              )}
              <StageRailProvider stageId="assets" stageLabel="第④步 · 拍摄素材准备" blockers={railBlockers('assets')}>
                {materialMissing > 0 && <div className="blocked-callout">
                  <AlertTriangle size={15} />
                  <span>分镜要求的必需素材还没有全部确认为主素材；缺失只影响用到它的镜头，其他镜头照常开拍。可选项可以直接跳过。</span>
                </div>}
                <ShotMaterialsPanel key={`shot-materials-${projectId}`} projectId={projectId}
                  onMessage={report}
                  assetsDone={stageDone.assets}
                  advanceLabel={`下一步：${nextStage && nextStage.page !== 'materials' ? nextStage.text : '导演包'}`}
                  onJourneyRefresh={() => refreshAll().catch(() => undefined)}
                  onAdvance={() => nextStage && nextStage.page !== 'materials'
                    ? goToDirectorPage(nextStage.page, nextStage.id) : goToDirectorPage('package', 'package')}
                  onGoStage={(target) => { resolveBlockerTarget(target)(); }} />
              </StageRailProvider>
            </div>

            <div className="director-page" id="package" hidden={directorPage !== 'package'}>
              <StageRailProvider stageId="package" stageLabel="第⑤步 · 导演包" blockers={railBlockers('package')}>
              {directorPageIntro(
                '第 5 阶段',
                <>把这次要拍的<em>固定下来。</em></>,
                '选择一个能真实开拍的方案，确认后冻结本次范围；没准备好的集不会被拖进来。',
                <span className={`head-chip ${stageDone.package ? 'ok' : ''}`}>{journey?.package ? `第 ${journey.package.revision} 版` : '尚未生成'}</span>,
              )}
              {directorPage === 'package' && <DirectorShootPanel
                projectId={projectId}
                mode="package"
                overview={overview}
                refreshEpoch={dataEpoch + projectionEpoch}
                demo={production?.mode === 'DEMO' || production?.render_provider === 'mock'}
                onMessage={report}
                onRefresh={() => refreshAll().catch(() => undefined)}
                onNavigate={(page) => goToDirectorPage(page)}
                onGoSetup={() => goToDirectorSetup('env')}
                onGoStage={(target) => { resolveBlockerTarget(target)(); }}
              />}
              {directorPage === 'package' && <StageDock id="preproduction" title="制片准备与语义审片校准(高级)">
                <PreproductionPanel key={`prep-${projectId}`} projectId={projectId} onRefresh={refreshAll} />
              </StageDock>}
              </StageRailProvider>
            </div>

            <div className="director-page" id="run" hidden={directorPage !== 'run'}>
              <StageRailProvider stageId="production" stageLabel="第⑥步 · 视频生产" blockers={railBlockers('production')}>
              {directorPageIntro(
                '第 6 阶段',
                productionNeedsReview ? <>这次拍摄<em>已停下。</em></> : <>一次启动，<em>后台跑完全片。</em></>,
                productionNeedsReview ? '已通过的镜头会保留。下方显示停拍原因和可执行的操作。'
                  : '拍摄在后台进行。进度按集显示，已经通过的镜头会保留。',
                <span className={`head-chip ${deliverableReady ? 'ok' : ''}`}>{productionScopeLabel ?? '等待导演包'}</span>,
              )}
              {directorPage === 'run' && <DirectorShootPanel
                projectId={projectId}
                mode="run"
                overview={overview}
                refreshEpoch={dataEpoch + projectionEpoch}
                activeJob={jobs.find((job) => ['SUBMITTING', 'RUNNING', 'QC_PENDING']
                  .includes(job.status)) ?? null}
                attentionJobs={attentionJobs}
                demo={production?.mode === 'DEMO' || production?.render_provider === 'mock'}
                onMessage={report}
                onRefresh={() => refreshAll().catch(() => undefined)}
                onNavigate={(page, retake) => {
                  goToDirectorPage(page);
                  setRetakeFocus(retake);
                }}
                onGoSetup={() => goToDirectorSetup('env')}
                onAbandon={abandonJob}
              />}
              <details className="stage-dock" id="production-monitor" open={false}>
                <summary className="produce-focus-summary">
                  <span className="focus-summary-label">
                  {productionScopeLabel
                    ? `⑥ 任务明细（诊断）· ${productionScopeLabel}`
                    : jobs.length === 0 ? '⑥ 任务明细（诊断）· 暂无任务'
                    : '⑥ 任务明细（诊断）· 点击查看'}
                  </span>
                </summary>
                {productionScopeLabel && <div className="empty-inline">
                  本次确认范围：{scopeShotCount} 镜，{productionScopeLabel}。以下服务统计与任务列表包含工作台/项目历史记录及本次范围外镜头；本次成片状态以按集进度和成片页为准。
                </div>}
                <ProductionPanel
                  jobs={jobs}
                  system={system}
                  busy={busy}
                  scenario={mockScenario}
                  setScenario={setMockScenario}
                  onTogglePause={togglePause}
                  onLoadQC={loadJobQC}
                  onLoadGates={loadJobGates}
                  onSuggest={suggestRepair}
                  onRepair={applyRepair}
                  onRecheck={recheckReview}
                  onAbandon={abandonJob}
                />
              </details>
              </StageRailProvider>
            </div>

            <div className="director-page" id="deliver" hidden={directorPage !== 'deliver'}>
              <StageRailProvider stageId="post" stageLabel="第⑦步 · 后期成片" blockers={railBlockers('post')}>
              {directorPageIntro(
                '第 7 阶段',
                <>逐集播放，<em>核对成片。</em></>,
                '镜头通过后会自动合成。播放并核对画面、声音和字幕，再决定是否采用。',
                <span className={`head-chip ${deliverableReady ? 'ok' : ''}`}>{deliverableReady ? '全部选定镜头已出片'
                  : productionNeedsReview ? '拍摄待处理' : '等待镜头完成'}</span>,
              )}
              {directorPage === 'deliver' && <DirectorProductionRunPanel
                key={`post-${projectId}`}
                projectId={projectId}
                mode="post"
                // 成片按集读取：拍第 2 集时第 1 集仍要留在这一页。
                episodes={overview?.episodes ?? null}
                demo={production?.mode === 'DEMO' || production?.render_provider === 'mock'}
                workflowProfiles={workflowProfiles}
                onMessage={report}
                onRefresh={() => refreshAll().catch(() => undefined)}
                retakeFocus={retakeFocus}
                onOpenRun={() => goToDirectorPage('run')}
                onOpenLibrary={() => goToDirectorPage('library')}
              />}
              </StageRailProvider>
            </div>

            <div className="director-page" id="library" hidden={directorPage !== 'library'}>
              {directorPageIntro(
                '本机成片库',
                <>每一段视频，<em>都在你自己的盘上。</em></>,
                '按作品汇总实际落盘的单镜、分集与成片；预览播放的是本机原文件，历史版本可在这里清理。',
                <span className="head-chip">{project.title}</span>,
              )}
              {directorPage === 'library' && <VideoLibraryPanel
                key={`library-${projectId}`}
                projectId={projectId}
                projectTitle={project.title}
                active={directorPage === 'library'}
                refreshEpoch={dataEpoch}
                onMessage={report}
              />}
            </div>

            {directorPage !== 'projects' && directorPage !== 'setup' && directorPage !== 'advanced' && activeDirectorStage && (
              <JourneyBridge
                stages={DIRECTOR_STAGES}
                activeStageId={activeDirectorStage.id}
                advanceInRail={activeDirectorStage.id === 'storyboard' || activeDirectorStage.id === 'assets'}
                onNavigate={(stage) => goToDirectorPage(stage.page, stage.id)}
                onHome={() => goToDirectorPage('projects')}
              />
            )}

            <footer className="page-footer" hidden={directorPage === 'setup' || directorPage === 'advanced'}><span>SHINE VIDEO STUDIO <i>·</i> DIRECTOR WORKBENCH</span><span><ShieldCheck size={12} /> 本地数据库 · 素材由你掌控</span></footer>
          </>}
          </>}
        </div>
      </main>

      <ShineCopilot
        pageId={directorPage}
        pageLabel={DIRECTOR_PAGE_LABELS[directorPage]}
        projectId={isStandaloneLine ? undefined : (projectId || undefined)}
        needsSetup={needsSetup}
      />

      {helpOpen && <div className="modal-overlay" role="dialog" aria-modal="true" aria-label="帮助" onClick={() => setHelpOpen(false)}>
        <div className="help-modal" onClick={(event) => event.stopPropagation()}>
          <button className="modal-close" aria-label="关闭帮助" onClick={() => setHelpOpen(false)}><X size={16} /></button>
          <PlaqueHeader title="三分钟看懂这个工作台" as="h2" />
          <p className="help-lead">这是一台装在你自己电脑上的「迷你制片厂」：你定剧本和分镜，AI 按你的安排一镜一镜生成视频。作品保存在本机。配置远程模型时，相应任务内容会发送给所选服务。</p>
          <CloudDivider />
          <div className="help-section">
            <h3>从哪一步开始？</h3>
            <p>已有分镜书或 H3 提示词，选「H3 自主制片」；为歌曲拍 MV，选「Shine MV」。从故事开始，选「AI 导演」：</p>
            <ol className="help-steps">
              <li><b>创意与剧本</b> — 写想法或导入剧本，确认大纲。</li>
              <li><b>剧本统筹</b> — 定分集方案，选一套风格「冻结」。</li>
              <li><b>镜头拆解</b> — 剧组链把剧本拆成一个个镜头，逐场核对后应用。</li>
              <li><b>素材准备</b> — 按分镜清单上传或生成素材，确认采用并查看镜头绑定。</li>
              <li><b>导演包</b> — 冻结这次要拍的全部内容与执行政策。</li>
              <li><b>视频生产</b> — 一次启动，后台按批次跑完全部分集。</li>
              <li><b>后期成片</b> — 逐集剪辑、字幕、声音与交付。</li>
            </ol>
            <p className="help-note">「项目管理」一眼看全部作品；不知道下一步做什么时，看顶部进度条上高亮的阶段。需要文本模型、视频或图片生成环境时，打开「基础配置」。</p>
          </div>
          <div className="help-section">
            <h3>演示与真实制作</h3>
            <ul className="help-glossary">
              <li><b>演示体验</b> — 模拟整个流程但不出真视频，用来练手和排查问题。</li>
              <li><b>基础配置</b> — 左栏常驻入口。一键准备会检测本机环境，已有 ComfyUI 和模型自动识别复用，不会重复下载。</li>
              <li><b>渲染器空闲</b> — 真实制作就绪后，本机渲染服务平时停着是正常的，开始制作时会自动启动。</li>
              <li><b>需人工复核</b> — 系统拿不准（比如提交结果不明、质检低置信）时必须由人决定，不会自动重试。</li>
            </ul>
          </div>
          <div className="help-section">
            <h3>遇到问题</h3>
            <ul className="help-glossary">
              <li>页面数据不对 → 点右上角「刷新」。</li>
              <li>任务不动了 → 顶部状态入口会显示原因，点它直达基础配置或实际进度。</li>
              <li>需要细调模型、工作流映射或项目策略 → 「基础配置」;查看审计与显示偏好 → 左栏「高级设置」。</li>
            </ul>
          </div>
        </div>
      </div>}

      {notices.length > 0 && <div className="toast-stack" aria-live="polite">
        {notices.map((toast) => (
          <div key={toast.id} className={`toast ${toast.kind}`} role={toast.kind === 'error' ? 'alert' : 'status'}>
            <span>{toast.kind === 'success' ? <Check size={15} /> : <X size={15} />}</span>
            <span className="toast-text">{toast.text}{toast.count > 1 && <em className="toast-count">×{toast.count}</em>}</span>
            <button type="button" aria-label="关闭通知" onClick={() => dismissNotice(toast.id)}><X size={14} /></button>
          </div>
        ))}
      </div>}
      {busy && <div className="busy-indicator"><ArrowDownToLine size={14} />处理中</div>}
    </div>
  );
}

export default App;
