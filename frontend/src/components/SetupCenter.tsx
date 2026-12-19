import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle, Download, FolderSearch, Loader2 } from 'lucide-react';
import { api, json } from '../api';
import type { VariantAvailability } from '../api';
import { ResourceScanCard } from './ResourceScanCard';
import { CAPABILITY_ORDER, SetupEnvironmentStatus, formatSetupError } from './SetupEnvironmentStatus';
import type { CapabilityKey, SetupSummary } from './SetupEnvironmentStatus';
import { SetupTelaCard } from './SetupTelaCard';

/**
 * 「制作环境」的唯一入口：一次检测，统一卡片整备，一条后台自动链。
 *
 * 能力卡（按「视频生成」「图片生成」「可选增强」分组）同时承担状态查看、
 * 单项一键整备与多选批量整备，不再在下方重复渲染第二套复选清单或工程明细。
 */

type EnvFinding = {
  code: string;
  repairability: 'AUTO_REPAIRABLE' | 'USER_ACTION_REQUIRED' | 'HARDWARE_INCOMPATIBLE'
    | 'DETECTION_UNKNOWN' | 'ALREADY_AVAILABLE';
  scopes?: string[]; scope?: string[];
  message?: string; package_id?: string; tools?: string[];
};

type ToolRepairPlan = {
  plan_id: string; status: string; download_bytes: number;
  packages: Array<{ package_id: string; label: string }>;
};

type EnvReport = {
  platform: Record<string, string>;
  tools: Record<string, { present: boolean; version: string; at_floor: boolean }>;
  gpu: Record<string, unknown>;
  ram: { status: string; ram_mb?: number; installed_mb?: number | null; note?: string };
  disk: { status: string; free_gb: number };
  port: { status: string; port: number; selected?: number; identity?: string };
  data_dir: { path: string; writable: boolean };
  deployment_dir?: { path: string; writable: boolean };
  blockers: Array<{ code: string; tool?: string }>;
  findings?: EnvFinding[];
  repair_plan?: ToolRepairPlan;
};

type Storage = { root: string; free_bytes: number; free_gb: number; requires_selection: boolean };

type VariantOption = {
  variant_id: string; title: string; summary?: string; quantization?: string;
  acceptance_status: 'SUPPORTED' | 'EXPERIMENTAL' | 'CANDIDATE' | 'BLOCKED';
  status: 'SUPPORTED' | 'BLOCKED' | 'UNKNOWN';
  usable_in_production: boolean;
  auto_download_allowed: boolean;
  catalog_id?: string;
  total_bytes?: number;
  required_component_ids?: string[];
  install_component_ids?: string[];
  workflow_profile_ids?: string[];
  blockers?: Array<{ code: string; message: string }>;
  unknowns?: Array<{ code: string; message: string }>;
};

type VariantRecommendation = {
  tier: string;
  preferred_variant_id?: string | null;
  host: { gpu?: string | null; vram_mb?: number | null; ram_mb?: number | null; free_gb?: number | null };
  recommended: VariantOption[];
  candidates: VariantOption[];
  blocked: VariantOption[];
};

type ImageReadiness = {
  configured: boolean;
  layer: string;
  renderer: { state: string };
  blockers: Array<{ code: string }>;
  upstream: { required_bytes: number };
  families: Record<string, { can_generate: boolean; layer: string }>;
};

const IMAGE_BYTES = 17.3 * 1024 ** 3;
const MOSS_KREA2_BYTES = 31995772096;
const MOSS_FAST_LORA_BYTES = 1189176752;
const MOSS_BASE_BYTES = 5413698958;
const REVIEW_BYTES = { vlm: 10.6 * 1024 ** 3, asr: 1.9 * 1024 ** 3 };
const RELAYVSR_BYTES = 5291054712;

const CAP_LABELS: Record<CapabilityKey, string> = {
  h3: 'H3 视频生成',
  h3_fl2va: 'H3 首帧 / 首尾帧',
  h3_motion_loras: 'H3 运镜预设',
  h3_lms: 'H3 细节精修',
  h3_pika: 'Pika 6步（可选）',
  image: '素材出图（Qwen）',
  moss_krea2: 'MOSS + Krea 2 电影质感',
  moss_fast_lora: 'MOSS 4 步加速',
  moss_base: 'MOSS Base 底座',
  image_loras: '生图风格包',
  character_sheet: '角色二视图定妆照',
  relayvsr: 'RelayVSR 2X 超分',
  vlm: '画面审片',
  asr: '语音核对',
  mv_audio_analysis: '歌词对时与演唱者建议',
};

function gib(bytes?: number | null): string {
  if (bytes == null) return '—';
  return `${(bytes / 1024 ** 3).toFixed(1)} GiB`;
}

function mbAsGib(mb?: number | null): string {
  if (mb == null) return '未识别';
  return `${(mb / 1024).toFixed(1)} GiB`;
}

const SNAPSHOT_KEY = 'shine-setup-center-snapshot-v1';

type DetectionSnapshot = {
  detectedAt: string;
  env: EnvReport; storage: Storage;
  variants: VariantRecommendation; image: ImageReadiness | null;
  variantId: string; caps: Record<CapabilityKey, boolean>;
  variantChosenByUser?: boolean;
};

const EMPTY_CAPS: Record<CapabilityKey, boolean> = {
  h3: false, h3_fl2va: false, h3_motion_loras: false, h3_lms: false, h3_pika: false,
  image: false, moss_krea2: false, moss_fast_lora: false, moss_base: false,
  image_loras: false, character_sheet: false, relayvsr: false, vlm: false, asr: false, mv_audio_analysis: false,
};

function readSnapshot(): DetectionSnapshot | null {
  try {
    const raw = window.sessionStorage.getItem(SNAPSHOT_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as DetectionSnapshot;
    if (!parsed?.variants) return null;
    return { ...parsed, caps: { ...EMPTY_CAPS } };
  } catch { return null; }
}

function writeSnapshot(patch: Partial<DetectionSnapshot>) {
  try {
    const current = readSnapshot() ?? ({} as DetectionSnapshot);
    window.sessionStorage.setItem(SNAPSHOT_KEY, JSON.stringify({ ...current, ...patch }));
  } catch { /* 快照只是便利，不是门禁 */ }
}

type Props = {
  projectId: string;
  refreshEpoch?: number;
  onPrepSubmitted?: () => void;
};

export function SetupCenter({ projectId, refreshEpoch = 0, onPrepSubmitted }: Props) {
  const [restored] = useState<DetectionSnapshot | null>(() => readSnapshot());
  const [phase, setPhase] = useState<'idle' | 'detecting' | 'ready' | 'error'>('detecting');
  const [problem, setProblem] = useState('');
  const [env, setEnv] = useState<EnvReport | null>(restored?.env ?? null);
  const [storage, setStorage] = useState<Storage | null>(restored?.storage ?? null);
  const [variants, setVariants] = useState<VariantRecommendation | null>(restored?.variants ?? null);
  const [image, setImage] = useState<ImageReadiness | null>(restored?.image ?? null);
  const [availabilityRows, setAvailabilityRows] = useState<VariantAvailability[] | null>(null);
  const [variantId, setVariantId] = useState(restored?.variantChosenByUser ? restored.variantId : '');
  const [caps, setCaps] = useState<Record<CapabilityKey, boolean>>(EMPTY_CAPS);
  const [detectedAt, setDetectedAt] = useState(restored?.detectedAt ?? '');
  const [running, setRunning] = useState<{ label: string; note: string } | null>(null);
  const [prepEpoch, setPrepEpoch] = useState(0);
  const [result, setResult] = useState('');
  const [summary, setSummary] = useState<SetupSummary | null>(null);
  const [scanOpen, setScanOpen] = useState(false);
  const mounted = useRef(true);

  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  useEffect(() => { writeSnapshot({ variantId, caps }); }, [variantId, caps]);

  const loadImage = useCallback(async () => {
    try { setImage(await api<ImageReadiness>('/setup/image-readiness')); } catch { /* 保持上次结果 */ }
  }, []);

  const detect = useCallback(async () => {
    setPhase('detecting');
    setProblem('');
    setResult('');
    try {
      const [environment, disk, imageState, variantRows] = await Promise.all([
        api<EnvReport>('/setup/environment'),
        api<Storage>('/setup/storage'),
        api<ImageReadiness>('/setup/image-readiness').catch(() => null),
        api<VariantRecommendation>('/setup/variant-recommendations'),
      ]);
      const availability = projectId
        ? await api<{ adopted_root?: string | null; variants?: VariantAvailability[] }>(
          `/setup/variant-availability?project_id=${encodeURIComponent(projectId)}`,
        ).catch(() => null)
        : null;
      if (!mounted.current) return;
      setEnv(environment); setStorage(disk);
      setImage(imageState); setVariants(variantRows);
      setAvailabilityRows(availability?.variants ?? null);
      const preferred = variantRows.preferred_variant_id
        ?? [...variantRows.recommended, ...variantRows.candidates, ...variantRows.blocked]
          .find((row) => row.acceptance_status === 'SUPPORTED' && row.auto_download_allowed)?.variant_id;
      setVariantId((current) => current || preferred || '');
      const stamp = new Date().toISOString();
      setDetectedAt(stamp);
      writeSnapshot({
        detectedAt: stamp, env: environment, storage: disk,
        variants: variantRows, image: imageState,
      });
      setPhase('ready');
    } catch (error) {
      if (!mounted.current) return;
      setProblem(error instanceof Error ? error.message : String(error));
      setPhase('error');
    }
  }, [projectId]);

  const detectKey = useRef<string | null>(null);
  useEffect(() => {
    if (detectKey.current === projectId) return;
    detectKey.current = projectId;
    void detect();
  }, [projectId, detect]);

  const epochRef = useRef(refreshEpoch);
  useEffect(() => {
    if (epochRef.current === refreshEpoch) return;
    epochRef.current = refreshEpoch;
    void detect();
  }, [refreshEpoch, detect]);

  const allVariants = useMemo(() => {
    if (!variants) return [];
    const rows = [...variants.recommended, ...variants.candidates, ...variants.blocked];
    const seen = new Set<string>();
    return rows.filter((row) => (seen.has(row.variant_id) ? false : (seen.add(row.variant_id), true)));
  }, [variants]);

  const selectedVariant = allVariants.find((row) => row.variant_id === variantId) ?? null;
  const availabilityOf = (id: string | undefined) =>
    id ? availabilityRows?.find((row) => row.variant_id === id) ?? null : null;

  const capFacts = (key: CapabilityKey) => summary?.capabilities?.[key]?.facts;
  const h3Complete = !!capFacts('h3')?.FILES_FOUND;
  const vlmReady = !!capFacts('vlm')?.FILES_FOUND;
  const asrReady = !!capFacts('asr')?.FILES_FOUND;
  const imagePresent = !!capFacts('image')?.FILES_FOUND;
  const mossPresent = !!capFacts('moss_krea2')?.FILES_FOUND;
  const mossFastPresent = !!capFacts('moss_fast_lora')?.FILES_FOUND;
  const mossBasePresent = !!capFacts('moss_base')?.FILES_FOUND;
  const relayvsrPresent = !!summary?.capabilities?.relayvsr?.facts?.FILES_FOUND;

  const blockingEnv = (env?.findings ?? []).filter((finding) =>
    finding.repairability !== 'AUTO_REPAIRABLE'
    && finding.repairability !== 'ALREADY_AVAILABLE'
    && (finding.scopes ?? finding.scope ?? []).includes('RESOURCE_PREPARATION'));
  const envBlocked = env?.findings ? blockingEnv.length > 0 : (env?.blockers.length ?? 0) > 0;
  const pendingRepair = env?.repair_plan?.status === 'COMPLETE' && (env.repair_plan.packages.length ?? 0) > 0;
  const servicePort = summary?.installation.selected?.port ?? env?.port?.selected ?? env?.port?.port ?? null;
  const portAdjusted = !!env?.port?.identity && env.port.identity !== 'FREE'
    && servicePort !== summary?.installation.selected?.port;
  const imageBytes = image?.upstream?.required_bytes || IMAGE_BYTES;

  const h3Want = caps.h3 && !h3Complete;
  const imageWant = caps.image && !imagePresent;
  const mossWant = caps.moss_krea2 && !mossPresent;
  const mossFastWant = caps.moss_fast_lora && !mossFastPresent;
  const mossBaseWant = caps.moss_base && !mossBasePresent;
  const vlmWant = caps.vlm && !vlmReady;
  const asrWant = caps.asr && !asrReady;
  const mvAudio = summary?.capabilities?.mv_audio_analysis;
  const mvAudioWant = caps.mv_audio_analysis && mvAudio?.state !== 'READY';
  const mvAudioBytes = mvAudio?.missing_bytes ?? null;
  const relayvsrWant = caps.relayvsr && !relayvsrPresent;
  const lms = summary?.capabilities?.h3_lms;
  const lmsWant = caps.h3_lms && lms?.state !== 'READY';
  const lmsBytes = lms?.missing_bytes ?? null;
  const pika = summary?.capabilities?.h3_pika;
  const pikaWant = caps.h3_pika && pika?.state !== 'READY' && pika?.state !== 'VERIFIED_RENDER';
  const pikaBytes = pika?.missing_bytes ?? null;
  const imageLoraPack = summary?.capabilities?.image_loras;
  const imageLorasWant = caps.image_loras && !imageLoraPack?.facts?.RESOURCE_REGISTERED;
  const imageLoraBytes = imageLoraPack?.missing_bytes ?? null;
  const motionPack = summary?.capabilities?.h3_motion_loras;
  const motionWant = caps.h3_motion_loras && !motionPack?.facts?.RESOURCE_REGISTERED;
  const motionBytes = motionPack?.missing_bytes ?? null;
  const h3Bytes = selectedVariant?.total_bytes ?? 0;

  const capDownloadBytes = (key: CapabilityKey, fullBytes: number): number | null => {
    if (!summary) return null;
    return summary.capabilities?.[key]?.missing_bytes ?? fullBytes;
  };
  const downloadBytes = (h3Want ? capDownloadBytes('h3', h3Bytes) ?? 0 : 0)
    + (imageWant ? capDownloadBytes('image', imageBytes) ?? 0 : 0)
    + (mossWant ? capDownloadBytes('moss_krea2', MOSS_KREA2_BYTES) ?? 0 : 0)
    + (mossFastWant ? capDownloadBytes('moss_fast_lora', MOSS_FAST_LORA_BYTES) ?? 0 : 0)
    + (mossBaseWant ? capDownloadBytes('moss_base', MOSS_BASE_BYTES) ?? 0 : 0)
    + (vlmWant ? capDownloadBytes('vlm', REVIEW_BYTES.vlm) ?? 0 : 0)
    + (asrWant ? capDownloadBytes('asr', REVIEW_BYTES.asr) ?? 0 : 0)
    + (mvAudioWant ? mvAudioBytes ?? 0 : 0)
    + (relayvsrWant ? capDownloadBytes('relayvsr', RELAYVSR_BYTES) ?? 0 : 0)
    + (lmsWant ? lmsBytes ?? 0 : 0)
    + (pikaWant ? pikaBytes ?? 0 : 0)
    + (imageLorasWant ? imageLoraBytes ?? 0 : 0)
    + (motionWant ? motionBytes ?? 0 : 0);

  const capabilityRows = useMemo(() => {
    const rows: Array<{ key: CapabilityKey; label: string; bytes: number | null }> = [];
    if (h3Want) rows.push({ key: 'h3', label: selectedVariant && !selectedVariant.auto_download_allowed ? 'H3 候选模型' : 'H3 视频权重', bytes: capDownloadBytes('h3', h3Bytes) });
    if (imageWant) rows.push({ key: 'image', label: '素材出图权重（Qwen）', bytes: capDownloadBytes('image', imageBytes) });
    if (mossWant) rows.push({ key: 'moss_krea2', label: CAP_LABELS.moss_krea2, bytes: capDownloadBytes('moss_krea2', MOSS_KREA2_BYTES) });
    if (mossFastWant) rows.push({ key: 'moss_fast_lora', label: CAP_LABELS.moss_fast_lora, bytes: capDownloadBytes('moss_fast_lora', MOSS_FAST_LORA_BYTES) });
    if (mossBaseWant) rows.push({ key: 'moss_base', label: CAP_LABELS.moss_base, bytes: capDownloadBytes('moss_base', MOSS_BASE_BYTES) });
    if (vlmWant) rows.push({ key: 'vlm', label: '画面审片权重', bytes: capDownloadBytes('vlm', REVIEW_BYTES.vlm) });
    if (asrWant) rows.push({ key: 'asr', label: '语音核对权重', bytes: capDownloadBytes('asr', REVIEW_BYTES.asr) });
    if (mvAudioWant) rows.push({ key: 'mv_audio_analysis', label: CAP_LABELS.mv_audio_analysis, bytes: mvAudioBytes });
    if (relayvsrWant) rows.push({ key: 'relayvsr', label: 'RelayVSR 2X 超分权重', bytes: capDownloadBytes('relayvsr', RELAYVSR_BYTES) });
    if (lmsWant) rows.push({ key: 'h3_lms', label: CAP_LABELS.h3_lms, bytes: lmsBytes });
    if (pikaWant) rows.push({ key: 'h3_pika', label: CAP_LABELS.h3_pika, bytes: pikaBytes });
    if (imageLorasWant) rows.push({ key: 'image_loras', label: CAP_LABELS.image_loras, bytes: imageLoraBytes });
    if (motionWant) rows.push({ key: 'h3_motion_loras', label: CAP_LABELS.h3_motion_loras, bytes: motionBytes });
    return rows;
  }, [h3Want, imageWant, mossWant, mossFastWant, mossBaseWant, vlmWant, asrWant, relayvsrWant, lmsWant, lmsBytes, pikaWant, pikaBytes, imageLorasWant, imageLoraBytes, motionWant, motionBytes, mvAudioWant, mvAudioBytes, h3Bytes, imageBytes, selectedVariant, summary]);

  const selectedCaps = CAPABILITY_ORDER.filter((key) => caps[key]);
  const anyCapSelected = selectedCaps.length > 0;
  const onlyLoraPacks = selectedCaps.length > 0
    && selectedCaps.every((key) => key === 'image_loras' || key === 'h3_motion_loras');

  const actionLabel = useMemo(() => {
    if (!anyCapSelected) {
      return pendingRepair ? '一键补装基础工具' : '勾选上方卡片后批量整备';
    }
    if (!capabilityRows.length) {
      if (caps.relayvsr || caps.h3_lms || caps.h3_pika || caps.image_loras || caps.h3_motion_loras || caps.moss_fast_lora || caps.moss_base) {
        return '确认整备所选能力';
      }
      return pendingRepair ? '一键补装基础工具' : '确认并完成配置（不下载）';
    }
    if (capabilityRows.length > 1) return '确认整备所选能力';
    const row = capabilityRows[0];
    if (row.key === 'image') return `确认下载素材出图权重（约 ${gib(row.bytes)}）`;
    if (row.key === 'moss_krea2') return `确认准备 MOSS + Krea 2（约 ${gib(row.bytes)}）`;
    if (row.key === 'moss_fast_lora') return `确认准备 MOSS 4 步加速（约 ${gib(row.bytes)}）`;
    if (row.key === 'moss_base') return `确认准备 MOSS Base 底座（约 ${gib(row.bytes)}）`;
    if (row.key === 'vlm') return `确认下载画面审片（约 ${gib(row.bytes)}）`;
    if (row.key === 'asr') return `确认下载语音核对（约 ${gib(row.bytes)}）`;
    if (row.key === 'mv_audio_analysis') return '确认整备 MV 歌词对时';
    if (row.key === 'relayvsr') return `确认准备 RelayVSR 超分（约 ${gib(row.bytes)}）`;
    if (row.key === 'image_loras' || row.key === 'h3_motion_loras' || row.key === 'h3_lms' || row.key === 'h3_pika') return '确认整备所选能力';
    if (selectedVariant && !selectedVariant.auto_download_allowed) return '确认准备 H3 候选模型';
    return `确认准备 H3 权重（约 ${gib(row.bytes)}）`;
  }, [anyCapSelected, capabilityRows, selectedCaps.length, caps.relayvsr, caps.h3_lms, caps.h3_pika, caps.image_loras, caps.h3_motion_loras, caps.moss_fast_lora, caps.moss_base, pendingRepair, selectedVariant]);

  const canPrepare = (!envBlocked || onlyLoraPacks) && !running && !!storage && !storage.requires_selection
    && !!summary && (anyCapSelected || pendingRepair)
    && (!caps.h3 || !!selectedVariant) && (onlyLoraPacks || !summary?.installation?.choice_required);

  async function prepare(requested?: CapabilityKey[]) {
    const wants = (key: CapabilityKey) => (requested ? requested.includes(key) : caps[key]);
    const capabilities = CAPABILITY_ORDER.filter(wants);
    if (capabilities.length === 0 && !pendingRepair) {
      setProblem('请先选择要整备的能力。');
      return;
    }
    if (running) return;
    setRunning({ label: '正在提交整备任务…', note: '提交后可离开页面，后台会自动完成' });
    setResult('');
    setProblem('');
    try {
      const installation = summary?.installation?.selected;
      const task = await api<{ status: string; task_id: string; steps: string[]; message?: string }>(
        '/setup/prepare/execute', json('POST', {
          ...(projectId ? { project_id: projectId } : {}),
          capabilities,
          installation_path: installation?.root ?? undefined,
          port: installation?.port ?? env?.port?.selected ?? env?.port?.port ?? undefined,
          variant_id: capabilities.includes('h3') ? selectedVariant?.variant_id : undefined,
          verify_runtime: true,
          deep_scan: !capabilities.every((key) => key === 'image_loras' || key === 'h3_motion_loras')
            && (capabilities.length !== 1 || capabilities[0] !== 'relayvsr' || !relayvsrPresent),
        }));
      setResult(capabilities.length === 1 && capabilities[0] === 'relayvsr'
        ? '已交给后台整备 RelayVSR 超分，完成后即可启用。'
        : `已交给后台准备（${task.steps.length} 步），可以离开这个页面，完成后自动可用。`);
      if (!requested) setCaps(EMPTY_CAPS);
      setPrepEpoch((n) => n + 1);
      onPrepSubmitted?.();
      if (capabilities.includes('image')) await loadImage();
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      setProblem(formatSetupError(undefined, msg));
      if (requested) throw error;
    } finally {
      if (mounted.current) setRunning(null);
    }
  }

  function toggleCap(key: CapabilityKey, checked: boolean) {
    setCaps((current) => ({ ...current, [key]: checked }));
  }

  const needsScanExpanded = !summary?.installation?.selected
    || CAPABILITY_ORDER.some((k) => summary?.capabilities?.[k]?.state === 'UNKNOWN');

  const hardwareSlot = phase === 'ready' ? (
    <div className="setup-hardware-bar">
      <div className="setup-facts">
        <span>显卡 {variants?.host.gpu ?? '未识别'}</span>
        <span>显存 {mbAsGib(variants?.host.vram_mb)}</span>
        <span>内存 {mbAsGib(variants?.host.ram_mb)}
          {env?.ram?.note === 'HARDWARE_RESERVED_MEMORY' ? `（实装 ${mbAsGib(env.ram.installed_mb)}）` : ''}</span>
        <span>服务端口 {servicePort ?? '未识别'}{portAdjusted ? '（原端口被占用，已自动切换）' : ''}</span>
        <span>安装盘 {storage ? `${storage.root}（可用 ${storage.free_gb} GB）` : '读取中'}</span>
      </div>
      {!needsScanExpanded && (
        <button type="button" className="btn-text setup-scan-toggle" onClick={() => setScanOpen((open) => !open)}>
          <FolderSearch size={13} /> {scanOpen ? '收起跨盘查找' : '从其他磁盘查找已有模型'}
        </button>
      )}
    </div>
  ) : phase === 'detecting' ? (
    <p className="run-hint">正在读取显卡、内存与磁盘信息…</p>
  ) : null;

  const videoHeaderSlot = phase === 'ready' && allVariants.length > 0 ? (
    <div className="setup-presets-inline" role="radiogroup" aria-label="选择 H3 视频模型版本">
      <span className="setup-presets-label">H3 版本</span>
      <div className="setup-preset-cards">
        {allVariants.map((row) => {
          const fact = availabilityOf(row.variant_id);
          const local = !!fact?.installed;
          const blocked = row.acceptance_status === 'BLOCKED';
          const selectable = !blocked;
          const reason = fact
            ? (row.status === 'BLOCKED' && fact.installed
              ? '本机已有该模型，但当前硬件暂不支持正式生成'
              : fact.reason)
            : '读取中…';
          const badge = fact?.verified && fact.bound ? '已就绪'
            : fact?.verified ? '文件已核验'
              : local ? '本机已有' : !fact ? '读取中' : row.auto_download_allowed ? '推荐' : blocked ? '暂不可用' : '低显存可选';
          return <label key={row.variant_id} className={`setup-preset-pill${variantId === row.variant_id ? ' active' : ''}${selectable ? '' : ' disabled'}`}>
            <input type="radio" name="h3-preset" checked={variantId === row.variant_id} disabled={!selectable || !!running}
              onChange={() => {
                writeSnapshot({ variantId: row.variant_id, variantChosenByUser: true });
                setVariantId(row.variant_id);
              }} />
            <span className="setup-preset-text">
              <b>{row.title}</b>
              <em>{reason}</em>
            </span>
            <span className={`chip ${local ? 'ok' : row.auto_download_allowed ? '' : 'warn'}`}>{badge}</span>
          </label>;
        })}
      </div>
    </div>
  ) : null;

  const showBatchBar = anyCapSelected || pendingRepair || envBlocked || Boolean(storage?.requires_selection);

  return <section className="setup-center" id="setup">
    {pendingRepair && <div className="setup-repair" role="group" aria-label="基础工具补装">
      <div>
        <b>缺少基础运行工具：{(env?.repair_plan?.packages ?? []).map((pkg) => pkg.label).join('、')}</b>
        <span>约 {gib(env?.repair_plan?.download_bytes ?? 0)}，点击按钮后会自动下载并补齐。</span>
      </div>
      <button type="button" className="btn-primary" disabled={!!running} onClick={() => void prepare()}>
        一键补装基础工具
      </button>
    </div>}

    {running && <p className="run-hint setup-feedback" role="status">{running.label}{running.note ? ` · ${running.note}` : ''}</p>}
    {result && <p className="ok-line setup-feedback" role="status">{result}</p>}
    {problem && phase !== 'error' && <p className="form-error setup-feedback" role="alert">{problem}</p>}
    {phase === 'error' && <p className="form-error setup-feedback" role="alert">检测没有完成：{formatSetupError(undefined, problem)}</p>}

    <SetupEnvironmentStatus
      projectId={projectId}
      refreshEpoch={refreshEpoch + prepEpoch}
      variantId={selectedVariant?.variant_id ?? null}
      detectedAt={detectedAt}
      selectedCaps={caps}
      onToggleCap={toggleCap}
      hardwareSlot={hardwareSlot}
      videoHeaderSlot={videoHeaderSlot}
      onRefreshAll={() => void detect()}
      onSummary={setSummary}
      onGoSettings={() => window.setTimeout(() => document.getElementById('setup')?.scrollIntoView({ block: 'start' }), 40)}
      onPrepare={(capability) => prepare([capability])}
    />

    {showBatchBar && <div className="setup-batch-card">
      <div className="setup-actions">
        <button type="button" className="btn-primary" disabled={!canPrepare}
          onClick={() => void prepare()}>
          {running ? <Loader2 size={14} className="spin" /> : <Download size={14} />}
          {running ? running.label : actionLabel}
        </button>
        {anyCapSelected && (
          <button type="button" className="btn-text" disabled={!!running} onClick={() => setCaps(EMPTY_CAPS)}>
            清空选择
          </button>
        )}
        {envBlocked && <span className="setup-warn"><AlertTriangle size={12} /> 先处理硬件或工具阻断项</span>}
        {storage?.requires_selection && <span className="setup-warn"><AlertTriangle size={12} /> 请先在下方「下载与安装目录」选择非系统盘</span>}
      </div>

      {capabilityRows.length > 0 && <ul className="setup-breakdown" aria-label="分项下载量">
        {capabilityRows.map((row) => <li key={row.key}>
          <b>{row.label}</b><span>{gib(row.bytes)}</span>
        </li>)}
        <li className="setup-breakdown-total"><b>预计总下载量</b><span>{gib(downloadBytes)}</span></li>
      </ul>}
    </div>}

    {(needsScanExpanded || scanOpen) && <ResourceScanCard />}

    <SetupTelaCard tela={summary?.tela} onChanged={() => setPrepEpoch((n) => n + 1)} />
  </section>;
}

export default SetupCenter;
