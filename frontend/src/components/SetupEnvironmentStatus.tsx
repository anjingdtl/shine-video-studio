import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import {
  AlertTriangle, Check, ChevronDown, ChevronRight, Copy, Download, FolderOpen, Loader2, RefreshCw, X,
} from 'lucide-react';
import { api, json, setupCapabilityBadge } from '../api';
import type { SetupCapabilityState, SetupVerdict } from '../api';
import { describeBlocker } from '../errorActions';

/**
 * 「制作环境」的唯一事实视图。
 *
 * 所有状态均来自服务端 `/setup/summary`：按「视频生成」「图片生成」「可选增强」
 * 三类分组展示，使用统一卡片样式与易懂中文文案，不暴露底层工程码。
 */

export type CapabilityKey =
  | 'h3'
  | 'h3_fl2va'
  | 'h3_motion_loras'
  | 'h3_lms'
  | 'h3_pika'
  | 'image'
  | 'moss_krea2'
  | 'moss_fast_lora'
  | 'moss_base'
  | 'image_loras'
  | 'character_sheet'
  | 'relayvsr'
  | 'vlm'
  | 'asr'
  | 'mv_audio_analysis';

export type CapabilityFacts = {
  FILES_FOUND?: boolean;
  FILES_VERIFIED?: boolean;
  RESOURCE_REGISTERED?: boolean;
  INSTANCE_BOUND?: boolean;
  WORKFLOW_VALIDATED?: boolean;
  RENDER_VERIFIED?: boolean;
  PRODUCTION_READY?: boolean;
  RECIPE_READY?: boolean;
  BINDING_STATE?: string;
};

export type SetupNextStep = {
  code: string; label: string; reason: string; action: string;
  capability?: CapabilityKey;
};

export type SetupCapability = {
  key: CapabilityKey;
  label: string;
  catalog?: string;
  state: SetupCapabilityState;
  optional?: boolean;
  facts: CapabilityFacts;
  summary: string;
  next_step: SetupNextStep | null;
  missing_files: MissingFile[];
  missing_bytes?: number;
  required_files?: number;
  advisories?: Array<{ code?: string; message?: string }>;
  two_step?: {
    files: { state: string; label: string; missing_count?: number; missing_bytes?: number };
    run: { state: string; label: string; reason?: string };
  };
};

export type MissingFile = {
  component_id: string;
  relative_path: string;
  filename?: string;
  size: number;
  sha256?: string;
  url?: string;
  mirrors?: string[];
  save_to?: string;
};

export type InstallationCandidate = {
  root: string;
  instance_id?: string | null;
  port?: number | null;
  managed?: boolean;
  adopted?: boolean;
  source: string;
  reason: string;
  exists?: boolean;
};

export type PreparationStep = {
  id: string; label: string; status: string; detail?: string | null; code?: string | null;
};

export type OptionalCapabilityStatus = {
  key: string;
  label: string;
  optional: boolean;
  available: boolean;
  status: 'READY' | 'OPTIONAL_UNCONFIGURED' | 'UNVERIFIED' | string;
  blockers?: Array<{ code?: string; detail?: string; message?: string }>;
  impact?: string;
};

import type { TelaReadiness } from './SetupTelaCard';

export type SetupSummary = {
  snapshot_version: number;
  computed_at: string;
  project_id: string | null;
  variant_id?: string | null;
  installation: {
    selected: InstallationCandidate | null;
    candidates: InstallationCandidate[];
    choice_required: boolean;
  };
  capabilities: Record<CapabilityKey, SetupCapability>;
  optional_capabilities?: Record<string, OptionalCapabilityStatus>;
  optional_advisories?: string[];
  tela?: TelaReadiness | null;
  progress: Array<{ id: string; label: string; state: 'DONE' | 'ACTIVE' | 'PENDING' }>;
  primary_capability: CapabilityKey;
  action_required: (SetupNextStep & { options?: InstallationCandidate[] }) | null;
  blockers: string[];
  preparation: {
    status: string; task_id: string | null; current: string | null;
    steps: PreparationStep[]; done?: number; total?: number;
    message?: string | null; error?: string | null;
    capabilities?: CapabilityKey[];
  };
  verdict?: SetupVerdict;
  machine_progress?: MachineProgress;
  manual_download_root: string;
};

export type MachineProgress = {
  active: boolean; percent: number; label: string; detail: string; source: string;
};

export type CapabilityGroup = {
  id: 'video' | 'image' | 'optional';
  title: string;
  subtitle: string;
  keys: CapabilityKey[];
};

export const CAPABILITY_GROUPS: CapabilityGroup[] = [
  {
    id: 'video',
    title: '视频生成',
    subtitle: '用于生成镜头视频，H3 视频生成为核心能力，其余按需启用',
    keys: ['h3', 'h3_fl2va', 'h3_motion_loras', 'h3_lms', 'h3_pika'],
  },
  {
    id: 'image',
    title: '图片生成',
    subtitle: '用于生成人物二视图定妆照、场景与道具参考图',
    keys: ['image', 'moss_krea2', 'moss_fast_lora', 'moss_base', 'image_loras'],
  },
  {
    id: 'optional',
    title: '可选增强',
    subtitle: '画质超分、智能质检与 MV 歌词对时，按需整备',
    keys: ['relayvsr', 'vlm', 'asr', 'mv_audio_analysis'],
  },
];

export const CAPABILITY_ORDER: CapabilityKey[] = CAPABILITY_GROUPS.flatMap((group) => group.keys);

const CLEAN_TITLES: Partial<Record<CapabilityKey, { raw: string; display: string }>> = {
  h3: { raw: 'H3 视频生成', display: 'H3 视频生成' },
  h3_fl2va: { raw: 'H3 FL2VA（首帧 / 首尾帧）', display: 'H3 首帧 / 首尾帧' },
  h3_motion_loras: { raw: 'H3 专用 Motion LoRA', display: 'H3 运镜预设' },
  h3_lms: { raw: 'H3 LMS 细节精修（实验性）', display: 'H3 细节精修' },
  image: { raw: '素材出图（Qwen-Image 2.1）', display: '素材出图（Qwen）' },
  moss_krea2: { raw: 'MOSS + Krea 2 电影质感出图', display: 'MOSS + Krea 2 电影质感' },
  moss_fast_lora: { raw: 'MOSS 4步加速 LoRA', display: 'MOSS 4 步加速' },
  moss_base: { raw: 'MOSS Base 底座模式', display: 'MOSS Base 底座' },
  image_loras: { raw: '生图风格 LoRA 包', display: '生图风格包' },
  relayvsr: { raw: 'RelayVSR 2X 精修', display: 'RelayVSR 2X 超分' },
  vlm: { raw: '画面审片', display: '画面审片' },
  asr: { raw: '语音核对', display: '语音核对' },
};

const CAPABILITY_ROLE_HINT: Partial<Record<CapabilityKey, string>> = {
  h3: '核心视频生成引擎，用于拍摄每集镜头。',
  h3_fl2va: '支持纯空镜首帧和首尾帧续拍。',
  h3_motion_loras: '按镜选用运镜或动作连贯修复，无需重复下载共享权重。',
  h3_lms: '同分辨率画面细节增强（按需开启）。',
  h3_pika: '可用于短剧的普通图片参考与钉住续写，也支持 MV 的单窗原生锁音，不会替换默认 PDD8。',
  image: '用于人物二视图定妆照、场景与道具参考图。',
  moss_krea2: '更高电影质感的角色与场景出图引擎。',
  moss_fast_lora: '配合 MOSS 使用，加快出图速度。',
  moss_base: 'MOSS 的另一种基础画风模型。',
  image_loras: '提供写实、奇幻等生图风格扩展。',
  relayvsr: '后期成片时将视频清晰度放大 2 倍。',
  vlm: '出片时自动检查画面一致性并给出建议。',
  asr: '核对生成对白是否念错、漏念并给出建议。',
};

function gib(bytes?: number | null): string {
  if (!bytes) return '0 GiB';
  return `${(bytes / 1024 ** 3).toFixed(1)} GiB`;
}

function displayTitle(key: CapabilityKey, rawLabel: string): string {
  const entry = CLEAN_TITLES[key];
  if (entry && rawLabel === entry.raw) return entry.display;
  return rawLabel;
}

function cleanCopy(text?: string | null): string {
  if (!text) return '';
  return text
    .replace(/还没有核对：Ref2VA。核对会启动受管渲染器并读它的真实节点表。?/g, '模型文件已齐，点击下方按钮即可完成核对并启用。')
    .replace(/资源与实例都已就位，还没核对运行合同。?/g, '模型文件已就位，点击下方按钮即可完成启用。')
    .replace(/还没有在本机真实服务上核对节点与输入。?/g, '点击按钮即可自动核对本机环境并启用。')
    .replace(/已经在本机真实生成并留证。?/g, '已就绪，可直接使用。')
    .replace(/权重与本机 ComfyUI 节点已就绪，可直接在素材中心与作品中使用。?/g, '已就绪，可直接在素材与作品中使用。')
    .replace(/已核验可下载权重；未公开 pin 的两项可通过 LoRA 导入。本能力缺席时使用原生 H3。?/g, '运镜预设已就绪，拍摄时可按需选用。')
    .replace(/本机已检测到 FL2VA 主权重与默认 8 步加速 LoRA（0 下载），支持纯空镜 I2VA 与首尾帧 FL2VA。?/g, '已就绪，支持空镜首帧与首尾帧续拍。')
    .replace(/可选增强未就绪：缺少 FL2VA 权重，不影响默认 Ref2VA 拍摄。?/g, '未检测到首尾帧模型，不影响正常视频生成。')
    .replace(/审片资源已就绪，将在出片质检时自动提供建议。?/g, '已就绪，出片质检时自动提供建议。')
    .replace(/本机还没有这套资源。?/g, '尚未安装，点击下方按钮可自动下载。')
    .replace(/待核对运行合同/g, '待启用')
    .replace(/核对运行合同/g, '核对环境')
    .replace(/受管渲染器/g, '本机渲染环境')
    .replace(/受管目录/g, '模型目录')
    .replace(/（0 下载）/g, '')
    .trim();
}

function looksRawError(text: string): boolean {
  const trimmed = text.trim();
  if (!trimmed) return true;
  if (/^\d{3}:\s*\{/.test(trimmed)) return true;
  if (trimmed.startsWith('{') && trimmed.includes('code')) return true;
  if (/^[A-Z][A-Z0-9_]{3,}$/.test(trimmed)) return true;
  return false;
}

function extractRawErrorCode(raw?: string | null): string | undefined {
  if (!raw) return undefined;
  const blockerMatch = raw.match(/['"]blockers['"]\s*:\s*\[\s*['"]([A-Z0-9_]+)['"]/);
  if (blockerMatch) return blockerMatch[1];
  const codeMatch = raw.match(/['"]code['"]\s*:\s*['"]([A-Z0-9_]+)['"]/);
  if (codeMatch) return codeMatch[1];
  const bare = raw.trim();
  if (/^[A-Z][A-Z0-9_]{3,}$/.test(bare)) return bare;
  return undefined;
}

export function formatSetupError(code?: string | null, rawMessage?: string | null): string {
  const message = (rawMessage ?? '').trim();
  const resolvedCode = extractRawErrorCode(message) || code;
  if (message && !looksRawError(message)) {
    const fault = resolvedCode ? describeBlocker(resolvedCode, message) : null;
    if (fault && fault.reason && fault.reason !== resolvedCode) {
      return `${fault.reason.trim().replace(/[。！？.!?]+$/u, '')}。`;
    }
    return `${cleanCopy(message).replace(/[。！？.!?]+$/u, '')}。`;
  }
  const fault = describeBlocker(resolvedCode ?? undefined, '');
  const reasonText = `${fault.reason.trim().replace(/[。！？.!?]+$/u, '')}。`;
  const whyText = fault.why ? ` ${fault.why.trim().replace(/[。！？.!?]+$/u, '')}。` : '';
  return `${reasonText}${whyText}`;
}

async function copyText(value: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(value);
  } catch {
    /* a browser may refuse; the value is visible next to the button */
  }
}

type Props = {
  projectId: string;
  readOnly?: boolean;
  refreshEpoch?: number;
  variantId?: string | null;
  detectedAt?: string;
  selectedCaps?: Partial<Record<CapabilityKey, boolean>>;
  onToggleCap?: (capability: CapabilityKey, checked: boolean) => void;
  hardwareSlot?: ReactNode;
  videoHeaderSlot?: ReactNode;
  onRefreshAll?: () => void;
  onPrepare?: (capability: CapabilityKey, summary: SetupSummary) => void | Promise<void>;
  onGoSettings?: () => void;
  onSummary?: (summary: SetupSummary | null) => void;
};

export function SetupEnvironmentStatus({
  projectId, readOnly = false, refreshEpoch = 0, variantId = null, detectedAt,
  selectedCaps, onToggleCap, hardwareSlot, videoHeaderSlot, onRefreshAll,
  onPrepare, onGoSettings, onSummary,
}: Props) {
  const [summary, setSummary] = useState<SetupSummary | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState('');
  const [actionError, setActionError] = useState<{ capability: CapabilityKey; message: string } | null>(null);
  const submitting = useRef(false);
  const [openFiles, setOpenFiles] = useState<CapabilityKey | null>(null);
  const [installationSearch, setInstallationSearch] = useState('');
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  const load = useCallback(async () => {
    try {
      const params = new URLSearchParams();
      if (projectId) params.set('project_id', projectId);
      if (variantId) params.set('variant_id', variantId);
      const query = params.toString() ? `?${params.toString()}` : '';
      const next = await api<SetupSummary>(`/setup/summary${query}`);
      if (!mounted.current) return;
      setSummary(next);
      setError('');
      onSummary?.(next);
    } catch (problem) {
      if (!mounted.current) return;
      setError(problem instanceof Error ? problem.message : String(problem));
      onSummary?.(null);
    }
  }, [projectId, variantId, onSummary]);

  useEffect(() => { void load(); }, [load, refreshEpoch]);

  useEffect(() => {
    const status = summary?.preparation?.status;
    if (status !== 'QUEUED' && status !== 'RUNNING') return;
    const timer = window.setInterval(() => { void load(); }, 5000);
    return () => window.clearInterval(timer);
  }, [summary?.preparation?.status, load]);

  const chosen = summary?.installation?.selected ?? null;

  async function prepareCapability(capability: CapabilityKey) {
    if (!onPrepare || !summary || submitting.current) return;
    submitting.current = true;
    setBusy(capability);
    setActionError(null);
    try {
      await onPrepare(capability, summary);
      await load();
    } catch (problem) {
      const raw = problem instanceof Error ? problem.message : String(problem);
      setActionError({ capability, message: formatSetupError(undefined, raw) });
    } finally {
      submitting.current = false;
      if (mounted.current) setBusy('');
    }
  }

  async function handleAction() {
    const action = summary?.action_required;
    if (!action) return;
    if (action.action === 'CHOOSE_INSTALLATION') return;
    if (action.action === 'PREPARE_ENVIRONMENT' || action.action === 'RECONCILE'
        || action.action === 'SCAN'
        || (action.action === 'TRIAL'
            && (action.capability === 'image'
                || action.capability === 'moss_krea2'
                || action.capability === 'moss_fast_lora'
                || action.capability === 'moss_base'))) {
      if (action.capability) await prepareCapability(action.capability);
      return;
    }
    if (action.action === 'SELECT_PROJECT') {
      onGoSettings?.();
    }
  }

  async function chooseInstallation(row: InstallationCandidate) {
    if (submitting.current || readOnly) return;
    submitting.current = true;
    setError('');
    setBusy('正在记住这套安装…');
    try {
      await api('/setup/installation-choice', json('POST', {
        path: row.root, port: row.port ?? null, project_id: projectId || null,
      }));
      await load();
      if (mounted.current) setInstallationSearch('');
    } catch (problem) {
      if (mounted.current) setError(problem instanceof Error ? problem.message : String(problem));
    } finally {
      submitting.current = false;
      if (mounted.current) setBusy('');
    }
  }

  const candidates = summary?.installation.candidates ?? [];
  const query = installationSearch.trim().toLowerCase().replaceAll('/', '\\');
  const choices = candidates.filter((row) => row.root.toLowerCase().replaceAll('/', '\\').includes(query));
  const preparation = summary?.preparation;
  const prepActive = preparation?.status === 'QUEUED' || preparation?.status === 'RUNNING';
  const prepWaitHint = prepActive ? '后台正在整备另一项能力，请等待完成后继续' : undefined;
  const verdict = summary
    ? (summary.installation.choice_required
      ? '请选择平时启动 ComfyUI 的目录。系统会记住这次选择。'
      : summary.action_required
      ? cleanCopy(summary.action_required.reason)
      : '本机制作环境已就绪，可以开始创作。')
    : (error ? `读取本机环境失败：${formatSetupError(undefined, error)}` : '正在检测这台电脑的环境…');

  const showTopAction = !readOnly && summary?.action_required
    && summary.action_required.action !== 'SELECT_PROJECT'
    && !(summary.action_required.action === 'TRIAL' && summary.action_required.capability === 'h3')
    && !summary.installation.choice_required;

  return <div className="setup-env" data-testid="setup-environment">
    <div className="setup-overview-card">
      <div className="setup-env-head">
        <div>
          <h2>制作环境</h2>
          {!summary && error
            ? <p className="form-error" role="alert">{verdict}</p>
            : <p className="setup-verdict">{verdict}</p>}
        </div>
        <div className="setup-head-actions">
          {detectedAt && <span className="setup-stamp">上次检测 {new Date(detectedAt).toLocaleTimeString()}</span>}
          {showTopAction && summary?.action_required && (
            <button type="button" className="btn-primary" disabled={!!busy || prepActive} title={prepWaitHint}
              onClick={() => void handleAction()}>
              {busy ? <Loader2 size={13} className="spin" /> : <Check size={13} />}
              {cleanCopy(summary.action_required.label)}
            </button>
          )}
          <button type="button" className="btn-secondary" disabled={!!busy}
            onClick={() => { void load(); onRefreshAll?.(); }}>
            {busy ? <Loader2 size={13} className="spin" /> : <RefreshCw size={13} />}
            重新检查
          </button>
        </div>
      </div>

      {chosen && <p className="setup-install-line" data-testid="setup-installation">
        当前 ComfyUI：{chosen.root}
        {chosen.port ? ` · 端口 ${chosen.port}` : ''}
        {chosen.adopted ? ' · 复用本机模型与插件' : chosen.managed ? ' · 工作台受管环境' : ' · 已选目录'}
      </p>}

      {hardwareSlot}

      {summary && error && <p className="form-error" role="alert">
        {formatSetupError(undefined, error)} 请重新检查以确认当前状态。
      </p>}
      {summary?.installation.choice_required && !readOnly &&
        <div className="setup-choice" role="group" aria-label="选择本机安装">
          <b>选择 ComfyUI 目录</b>
          <span>扫描结果可能包含测试目录。选中目录不会下载模型，整备时按实际文件核验。</span>
          {(candidates.length > 4 || installationSearch) && <div className="setup-choice-filter">
            <input type="search" aria-label="筛选 ComfyUI 目录" placeholder="输入盘符或文件夹名筛选"
              value={installationSearch} onChange={(event) => setInstallationSearch(event.target.value)} />
            {installationSearch && <button type="button" className="btn-text"
              onClick={() => setInstallationSearch('')}>清除筛选</button>}
          </div>}
          <span role="status">{busy || (choices.length
            ? `显示 ${choices.length} / ${candidates.length} 个候选目录`
            : '没有匹配目录，请换个关键词或清除筛选。')}</span>
          <div className="setup-choice-options">
            {choices.map((row) => <button key={row.root} type="button" disabled={!!busy || prepActive}
              className="btn-secondary setup-choice-row" onClick={() => void chooseInstallation(row)}>
              <span>{row.root}</span>{row.source !== 'discovered' && <em>{row.reason}</em>}
            </button>)}
          </div>
        </div>}

      {preparation && preparation.status !== 'IDLE' && (() => {
        const FILE_STEPS = ['SCAN', 'RECONCILE', 'DOWNLOAD', 'INSTANCE', 'TARGET'];
        const phase = (ids: string[]) => {
          const rows = preparation.steps.filter((s) => ids.includes(s.id));
          if (!rows.length) return 'SKIP';
          if (rows.some((s) => s.status === 'FAILED')) return 'FAILED';
          if (rows.every((s) => s.status === 'DONE' || s.status === 'SKIPPED')) return 'DONE';
          if (rows.some((s) => s.status === 'RUNNING' || s.id === preparation.current)) return 'RUNNING';
          return 'PENDING';
        };
        const filePhase = phase(FILE_STEPS);
        const runPhase = phase(preparation.steps.map((s) => s.id).filter((id) => !FILE_STEPS.includes(id)));
        const phaseRow = (key: string, label: string, st: string) => (
          <div className={`setup-step-row files-${st.toLowerCase()}`}>
            <span className="setup-step-key">{key}</span>
            {st === 'DONE' ? <Check size={11} /> : st === 'FAILED' ? <AlertTriangle size={11} /> : <span className="setup-phase-dot" />}
            <span>{label}{st === 'RUNNING' ? '（进行中）' : st === 'FAILED' ? '（需要处理）' : ''}</span>
          </div>
        );
        const cleanPrepMessage = preparation.status === 'FAILED'
          ? ''
          : (preparation.message && !looksRawError(preparation.message) ? cleanCopy(preparation.message) : '');
        return <div className="setup-preparation" role="status">
          <div className="setup-preparation-head">
            <b>{preparation.status === 'DONE' || preparation.status === 'DONE_WITH_WARNINGS'
              ? '本轮整备已完成'
              : preparation.status === 'FAILED' ? '整备在中途暂停'
                : '正在后台准备（关闭页面也会继续）'}</b>
            {cleanPrepMessage && <span>{cleanPrepMessage}</span>}
          </div>
          <div className="setup-two-step setup-two-step-inline">
            {phaseRow('文件', '查找或下载所需模型', filePhase)}
            {phaseRow('启用', '完成配置并核对可用性', runPhase)}
          </div>
          {preparation.status === 'FAILED' && <p className="form-error">
            {formatSetupError(preparation.error, preparation.message)} 已完成的步骤会保留，点击对应卡片按钮即可继续。
          </p>}
        </div>;
      })()}
    </div>

    {summary && CAPABILITY_GROUPS.map((group) => {
      const items = group.keys
        .map((key) => ({ key, cap: summary.capabilities[key] }))
        .filter((entry): entry is { key: CapabilityKey; cap: SetupCapability } => Boolean(entry.cap));
      if (items.length === 0 && !(group.id === 'video' && videoHeaderSlot)) return null;
      return <section className="setup-category-section" id={`setup-group-${group.id}`} key={group.id} aria-label={group.title}>
        <div className="setup-category-head">
          <h3>{group.title}</h3>
          <span>{group.subtitle}</span>
        </div>

        {group.id === 'video' && videoHeaderSlot}

        <div className="setup-caps-grid">
          {items.map(({ key, cap }) => {
            const preparingCard = cap.two_step?.run.state === 'PREPARING';
            const readyCard = cap.state === 'READY' || cap.state === 'VERIFIED_RENDER';
            const cardStateClass = preparingCard ? 'bound' : readyCard ? 'ready' : cap.state.toLowerCase();
            const stateBadgeLabel = setupCapabilityBadge(key, cap);
            const ownsTask = preparation?.capabilities?.includes(key);
            const ownsUnfinishedTask = ownsTask && !readyCard && !!cap.next_step;
            const submittingCard = busy === key;
            const canSelect = Boolean(onToggleCap) && !readOnly && key !== 'h3_fl2va';
            const checked = Boolean(selectedCaps?.[key]);
            const titleText = displayTitle(key, cap.label);
            const description = cleanCopy(cap.summary) || CAPABILITY_ROLE_HINT[key] || '';
            const advisoryMessages = (cap.advisories ?? [])
              .map((row) => cleanCopy(row.message))
              .filter((msg) => Boolean(msg) && msg !== description && !looksRawError(msg));
            const uniqueAdvisory = advisoryMessages.find((msg) => !cap.two_step?.run.reason || !cleanCopy(cap.two_step.run.reason).includes(msg));

            return <article key={key} aria-label={cap.label} aria-busy={submittingCard || preparingCard}
              className={`setup-cap-card setup-cap-${cardStateClass}${checked ? ' is-selected' : ''}`}>
              <header>
                <div className="setup-cap-title-wrap">
                  {canSelect && <input
                    type="checkbox"
                    aria-label={cap.label}
                    checked={checked}
                    disabled={!!busy || prepActive}
                    onChange={(event) => onToggleCap?.(key, event.target.checked)}
                  />}
                  <b>{titleText}</b>
                </div>
                <span className="setup-cap-state">{stateBadgeLabel}</span>
              </header>

              <p className="setup-cap-desc">{description}</p>

              {submittingCard && <p className="run-hint" role="status">
                <Loader2 size={13} className="spin" /> 正在提交{cap.label}整备请求…
              </p>}
              {ownsUnfinishedTask && prepActive && <p className="run-hint" role="status">
                <Loader2 size={13} className="spin" /> {summary.machine_progress?.detail || preparation?.message || '已排队，等待后台开始整备。'}
              </p>}
              {actionError?.capability === key && <p className="form-error" role="alert">{actionError.message}</p>}
              {ownsUnfinishedTask && preparation?.status === 'FAILED' && <p className="form-error" role="alert">
                {formatSetupError(preparation.error, preparation.message)} 已完成的步骤会保留，点击下方按钮继续。
              </p>}

              {uniqueAdvisory && !readyCard && <p className="setup-cap-hint">
                <AlertTriangle size={12} /> {uniqueAdvisory}
              </p>}

              {cap.two_step && <div className="setup-two-step">
                <div className={`setup-step-row files-${cap.two_step.files.state.toLowerCase()}`}>
                  <span className="setup-step-key">文件</span>
                  {cap.two_step.files.state === 'READY' ? <Check size={11} /> : <X size={11} />}
                  <span>{cleanCopy(cap.two_step.files.label)}</span>
                </div>
                <div className={`setup-step-row run-${cap.two_step.run.state.toLowerCase()}`}>
                  <span className="setup-step-key">状态</span>
                  {cap.two_step.run.state === 'READY' ? <Check size={11} />
                    : cap.two_step.run.state === 'PREPARING' ? <span className="setup-phase-dot" />
                      : <X size={11} />}
                  <span>
                    {cleanCopy(cap.two_step.run.label)}
                    {cap.two_step.run.reason ? ` · ${cleanCopy(cap.two_step.run.reason)}` : ''}
                  </span>
                </div>
              </div>}

              {cap.two_step && !readOnly && (() => {
                const run = cap.two_step.run.state;
                if (run === 'READY' || run === 'PREPARING') return null;
                if (key === 'h3_fl2va') return null;
                const action = cap.next_step;
                if (action?.action === 'TRIAL' && key === 'h3') {
                  return <p className="run-hint">环境已就绪，可返回作品，在当前流程的生产阶段开始制作。</p>;
                }
                let label = '一键整备并启用';
                if (cap.two_step.files.state === 'MISSING') {
                  label = `下载安装缺文件${cap.missing_bytes ? `（约 ${gib(cap.missing_bytes)}）` : ''}`;
                } else if (cap.two_step.files.state === 'UNKNOWN' || action?.action === 'SCAN') {
                  label = '重新检索并整备';
                }
                return <button type="button" className="btn-primary setup-cap-fix"
                  disabled={!!busy || prepActive || !onPrepare} aria-busy={submittingCard}
                  title={prepWaitHint} onClick={() => void prepareCapability(key)}>
                  {submittingCard ? <Loader2 size={12} className="spin" /> : <Download size={12} />}
                  {submittingCard ? '正在提交整备…' : label}
                </button>;
              })()}

              {cap.missing_files.length > 0 && <button type="button" className="btn-text setup-missing-toggle"
                onClick={() => setOpenFiles(openFiles === key ? null : key)}>
                {openFiles === key ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                缺少 {cap.missing_files.length} 个文件（{gib(cap.missing_bytes)}）
              </button>}
              {openFiles === key && <div className="setup-missing">
                <p>也可手动下载并按原文件名放入下面目录，系统会自动识别：</p>
                <div className="setup-missing-row">
                  <code>{summary.manual_download_root}</code>
                  <button type="button" className="btn-text" onClick={() => void copyText(summary.manual_download_root)}>
                    <Copy size={11} />复制目录
                  </button>
                </div>
                <ul>
                  {cap.missing_files.slice(0, 40).map((row) => <li key={`${row.component_id}:${row.relative_path}`}>
                    <span>{row.filename ?? row.relative_path}</span>
                    <em>{gib(row.size)}</em>
                    {row.url && <a href={row.url} target="_blank" rel="noreferrer">下载链接</a>}
                    <button type="button" className="btn-text" onClick={() => void copyText(row.url ?? '')}>
                      <Copy size={10} />复制链接
                    </button>
                    <button type="button" className="btn-text" onClick={() => void copyText(row.save_to ?? '')}>
                      <FolderOpen size={10} />复制保存位置
                    </button>
                  </li>)}
                </ul>
              </div>}
            </article>;
          })}
        </div>
      </section>;
    })}

    {readOnly && summary && <p className="run-hint">
      当前为只读状态，请在「基础配置」完成环境整备。
      {onGoSettings && <button type="button" className="btn-text" onClick={onGoSettings}>前往配置</button>}
    </p>}
  </div>;
}

export default SetupEnvironmentStatus;
