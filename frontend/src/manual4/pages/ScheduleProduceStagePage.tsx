import { RenderEnginePicker } from '../../shared/RenderEnginePicker';
import { samplingOptionApplies } from '../../shared/samplingScope';
import { useCallback, useEffect, useRef, useState } from 'react';
import { FolderOpen } from 'lucide-react';
import {
  adoptM4JobOutputAsReference,
  adoptM4LibraryVersion,
  applyM4Boundaries,
  applyM4BulkPrompts,
  batchFreezeM4Prompts,
  controlM4Run,
  createM4Run,
  fetchM4LlmOptions,
  fetchM4ProductionState,
  freezeM4Prompt,
  openM4JobFolder,
  parseM4BulkPrompts,
  previewM4Boundaries,
  previewM4PromptDraft,
  previewM4Snapshot,
  promoteM4Asset,
  putM4ShotBindings,
  reconcileM4Job,
  retakeM4Shot,
  saveM4PromptDraft,
  searchM4Library,
  suggestM4Boundaries,
  updateM4ShotOptions,
  uploadM4Asset,
  type M4AssetVersion,
  type M4BoundaryChangeItem,
  type M4BoundaryResult,
  type M4ContinuityGroup,
  type M4BulkPromptParseResult,
  type M4BulkPromptSegment,
  type M4Job,
  type M4LibraryItem,
  type M4LlmOption,
  type M4Overview,
  type M4PromptPreview,
  type M4PromptReferenceAlignment,
  type M4ProductionShot,
  type M4ProductionState,
  type M4RunConfigInput,
  type M4StageSummary,
} from '../api/client';
import { AssetCenterPicker } from '../../shared/AssetCenterPicker';
import { formatElapsedSeconds } from '../../shared/formatElapsed';
import { ImagePreview } from '../../shared/ImagePreview';
import { OpeningWorkshopLink } from '../../shared/OpeningWorkshopLink';
import { buildSecondPass, lmsDefaultStrength, readSecondPassMode, secondPassLabel, SecondPassSelector, type SecondPassMode } from '../../shared/SecondPassSelector';
import { StyleLoraAssemblyPanel, type StyleLoraConfig } from '../../shared/StyleLoraAssemblyPanel';
import { MotionLoraBadge, MotionLoraPresetPanel } from '../../shared/MotionLoraPresetPanel';
import { VideoClipDialog, type M4VideoClipResult } from './VideoClipDialog';

type Props = {
  overview: M4Overview;
  stage?: M4StageSummary;
  refreshTrigger?: number;
  onRefresh: () => Promise<void>;
  onNextStage: () => void;
  onGoToStoryboard?: () => void;
  onGoSetup?: () => void;
  onMessage?: (msg: string, kind?: 'success' | 'error') => void;
};

type BulkPreviewRow = M4BulkPromptSegment & {
  selected: boolean;
  textEdited: boolean;
};

function normalizePromptWhitespace(text: string): string {
  return text.trim().replace(/\s+/g, ' ');
}

const CONTINUITY_LABELS: Record<string, string> = {
  cut: '独立起拍',
  last_frame: '钉住续写',
  same_scene_cut: '保留同场参考',
};

/** 分组事实由服务端从边界派生；这里只把它读成一句话，字段缺失时不渲染。 */
function describeGroup(group: M4ContinuityGroup | null | undefined): string | null {
  if (!group || typeof group.group_no !== 'number') return null;
  const head = group.is_group_start
    ? `第 ${group.group_no} 组 · 组首（${group.clean_independent ? '独立起拍' : group.source_summary || '保留前序参考'}）`
    : `第 ${group.group_no} 组 · 第 ${typeof group.group_index === 'number' ? group.group_index : '?'} 镜`;
  return [
    head,
    group.reads_tail ? '读前镜尾段' : '',
    group.saves_tail ? '存本镜尾段给后镜' : '',
  ].filter(Boolean).join(' · ');
}

type M4ScheduleConfigSnapshot = {
  scopeKind: 'project' | 'episode' | 'shot';
  selectedEpId: string;
  selectedShotIds: string[];
  variantId: string;
  acceleratorId: string;
  provider?: 'comfyui' | 'tela';
  resolutionScale: number;
  seed: number;
  secondPassMode: SecondPassMode;
  secondPassScale: number;
  /** 只存人选过的 LMS 强度；没人动过滑杆时不出现在快照里，取服务端的默认值。 */
  lmsStrengthChoice?: number;
  upscaleEnabled: boolean;
  styleLoras: StyleLoraConfig[];
};

function sanitizeM4Loras(raw: unknown): StyleLoraConfig[] {
  if (!Array.isArray(raw)) return [];
  return raw
    .filter((row): row is StyleLoraConfig => (
      Boolean(row) && typeof row === 'object'
      && typeof (row as Record<string, unknown>).lora_id === 'string'
      && typeof (row as Record<string, unknown>).lora_name === 'string'
      && typeof (row as Record<string, unknown>).sha256 === 'string'
    ))
    .slice(0, 3)
    .map((row) => ({
      lora_id: row.lora_id,
      lora_name: row.lora_name,
      sha256: row.sha256,
      strength_model: typeof row.strength_model === 'number' && Number.isFinite(row.strength_model) ? row.strength_model : 0.65,
      trigger_word: typeof row.trigger_word === 'string' ? row.trigger_word : '',
    }));
}

function latestJobPromptId(job?: M4Job | null): string | null {
  const attempts = job?.attempts;
  if (!attempts || attempts.length === 0) return null;
  for (let idx = attempts.length - 1; idx >= 0; idx -= 1) {
    const pid = attempts[idx]?.prompt_id;
    if (pid) return pid;
  }
  return null;
}

function scheduleSnapshotKey(projectId: string): string {
  return `shine.m4.scheduleConfig.${projectId}`;
}

function readScheduleSnapshot(projectId: string): M4ScheduleConfigSnapshot | null {
  try {
    const raw = window.localStorage.getItem(scheduleSnapshotKey(projectId));
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<M4ScheduleConfigSnapshot> & { secondPassEnabled?: boolean };
    if (!parsed || typeof parsed !== 'object') return null;
    return {
      scopeKind: parsed.scopeKind === 'episode' || parsed.scopeKind === 'shot' ? parsed.scopeKind : 'project',
      selectedEpId: typeof parsed.selectedEpId === 'string' ? parsed.selectedEpId : '',
      selectedShotIds: Array.isArray(parsed.selectedShotIds)
        ? parsed.selectedShotIds.filter((x): x is string => typeof x === 'string' && x.length > 0)
        : [],
      variantId: typeof parsed.variantId === 'string' && parsed.variantId ? parsed.variantId : 'h3-ref2va-int8-convrot',
      acceleratorId: typeof parsed.acceleratorId === 'string' && parsed.acceleratorId ? parsed.acceleratorId : 'native20',
      provider: parsed.provider === 'tela' ? 'tela' : 'comfyui',
      resolutionScale: typeof parsed.resolutionScale === 'number' && parsed.resolutionScale > 0 ? parsed.resolutionScale : 0.5,
      seed: typeof parsed.seed === 'number' && Number.isFinite(parsed.seed) ? parsed.seed : 77,
      secondPassMode: readSecondPassMode(parsed.secondPassMode, parsed.secondPassEnabled === true),
      secondPassScale: typeof parsed.secondPassScale === 'number' && parsed.secondPassScale >= 1 && parsed.secondPassScale <= 2
        ? parsed.secondPassScale : 1,
      lmsStrengthChoice: typeof parsed.lmsStrengthChoice === 'number' && parsed.lmsStrengthChoice > 0
        && parsed.lmsStrengthChoice <= 1 ? parsed.lmsStrengthChoice : undefined,
      upscaleEnabled: Boolean(parsed.upscaleEnabled),
      styleLoras: sanitizeM4Loras(parsed.styleLoras),
    };
  } catch {
    return null;
  }
}

function writeScheduleSnapshot(projectId: string, snap: M4ScheduleConfigSnapshot): void {
  try {
    window.localStorage.setItem(scheduleSnapshotKey(projectId), JSON.stringify(snap));
  } catch {
    // Ignore storage quota or SSR/test restrictions
  }
}

const SHOT_ASSET_FAMILY_LABELS: Record<string, string> = {
  character: '人物',
  scene: '场景',
  prop: '道具',
  voice: '音色',
  reference_video: '视频参考',
};

function inferUploadFamily(file: File): string {
  const ct = (file.type || '').toLowerCase();
  const name = (file.name || '').toLowerCase();
  if (ct.startsWith('audio/') || /\.(wav|mp3|flac|m4a|ogg)$/.test(name)) return 'voice';
  if (ct.startsWith('video/') || /\.(mp4|mov|webm|mkv)$/.test(name)) return 'reference_video';
  return 'character';
}

function quickBindCandidatesForUnresolved(
  unresolvedLabels: string[],
  promotedAssets: M4AssetVersion[],
  boundAssetIds: Set<string>,
): M4AssetVersion[] {
  const families = new Set<string>();
  for (const lbl of unresolvedLabels) {
    if (lbl.startsWith('<Subject ')) families.add('character');
    else if (lbl.startsWith('<Picture ')) {
      families.add('scene');
      families.add('prop');
      families.add('character');
    } else if (lbl.startsWith('<Audio ')) families.add('voice');
    else if (lbl.startsWith('<Video ')) families.add('reference_video');
  }
  if (families.size === 0) return [];
  return promotedAssets.filter((a) => !boundAssetIds.has(a.id) && families.has(a.family));
}

export function ScheduleProduceStagePage({ overview, stage, refreshTrigger, onRefresh, onNextStage, onGoToStoryboard, onGoSetup, onMessage }: Props) {
  const projectId = overview.project.id;
  const initialSnapshotRef = useRef<M4ScheduleConfigSnapshot | null>(readScheduleSnapshot(projectId));
  const hasPersistedOrEditedRef = useRef<boolean>(initialSnapshotRef.current !== null);
  const seededFromRunRef = useRef<boolean>(false);

  const [state, setState] = useState<M4ProductionState | null>(null);
  const [loading, setLoading] = useState(true);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [draftTexts, setDraftTexts] = useState<Record<string, string>>({});
  const [promptPreview, setPromptPreview] = useState<{
    shotId: string; source: string; result: M4PromptPreview;
  } | null>(null);
  const [retakeConfirmShotId, setRetakeConfirmShotId] = useState<string | null>(null);
  /** 分组建议的预览：应用前逐镜对照；冲突未清空前不能应用。 */
  const [boundaryDraft, setBoundaryDraft] = useState<{
    title: string;
    changes: M4BoundaryChangeItem[];
    preview: M4BoundaryResult | null;
    error: string;
  } | null>(null);
  const [groupSize, setGroupSize] = useState(2);
  const [centerPickerShot, setCenterPickerShot] = useState<M4ProductionShot | null>(null);
  const [videoCenterPickerShot, setVideoCenterPickerShot] = useState<M4ProductionShot | null>(null);
  const [clipTarget, setClipTarget] = useState<{ shotId: string; asset: M4AssetVersion } | null>(null);
  const promptTextareaRefs = useRef<Record<string, HTMLTextAreaElement | null>>({});
  const bulkPanelRef = useRef<HTMLDivElement | null>(null);
  const [batchNotice, setBatchNotice] = useState<{ kind: 'success' | 'error'; text: string } | null>(null);

  // Bulk prompt import modal state
  const [bulkOpen, setBulkOpen] = useState(false);
  const [bulkStep, setBulkStep] = useState<1 | 2>(1);
  const [bulkEpisodeId, setBulkEpisodeId] = useState('');
  const [bulkText, setBulkText] = useState('');
  const [bulkFile, setBulkFile] = useState<File | null>(null);
  const [bulkUseLlm, setBulkUseLlm] = useState(false);
  const [bulkForceLlm, setBulkForceLlm] = useState(false);
  const [bulkLlmOptions, setBulkLlmOptions] = useState<M4LlmOption[]>([]);
  const [bulkLlmProfileId, setBulkLlmProfileId] = useState('');
  const [bulkRemoteConsent, setBulkRemoteConsent] = useState(false);
  const [bulkBusy, setBulkBusy] = useState(false);
  const [bulkError, setBulkError] = useState('');
  const [bulkParseResult, setBulkParseResult] = useState<M4BulkPromptParseResult | null>(null);
  const [bulkRows, setBulkRows] = useState<BulkPreviewRow[]>([]);

  // Batch schedule configuration (hydrated from project snapshot or latest execution snapshot)
  const [scopeKind, setScopeKind] = useState<'project' | 'episode' | 'shot'>(initialSnapshotRef.current?.scopeKind ?? 'project');
  const [selectedEpId, setSelectedEpId] = useState(initialSnapshotRef.current?.selectedEpId ?? '');
  const [selectedShotIds, setSelectedShotIds] = useState<string[]>(initialSnapshotRef.current?.selectedShotIds ?? []);
  const [variantId, setVariantId] = useState(initialSnapshotRef.current?.variantId ?? 'h3-ref2va-int8-convrot');
  const [acceleratorId, setAcceleratorId] = useState(initialSnapshotRef.current?.acceleratorId ?? 'native20');
  const [renderProvider, setRenderProvider] = useState<'comfyui' | 'tela'>(initialSnapshotRef.current?.provider ?? 'comfyui');
  const [resolutionScale, setResolutionScale] = useState(initialSnapshotRef.current?.resolutionScale ?? 0.5);
  const [seed, setSeed] = useState(initialSnapshotRef.current?.seed ?? 77);
  const [secondPassMode, setSecondPassMode] = useState<SecondPassMode>(initialSnapshotRef.current?.secondPassMode ?? 'off');
  const [secondPassScale, setSecondPassScale] = useState(initialSnapshotRef.current?.secondPassScale ?? 1);
  const [lmsStrengthChoice, setLmsStrengthChoice] = useState<number | null>(initialSnapshotRef.current?.lmsStrengthChoice ?? null);
  // 没人选过强度时取服务端选项矩阵里的默认值（唯一定义在后端合同），前端不另写一个数。
  const lmsStrength = lmsStrengthChoice ?? lmsDefaultStrength(state?.options.second_pass);
  const [upscaleEnabled, setUpscaleEnabled] = useState(initialSnapshotRef.current?.upscaleEnabled ?? false);
  const [styleLoras, setStyleLoras] = useState<StyleLoraConfig[]>(initialSnapshotRef.current?.styleLoras ?? []);
  const [snapshotPreview, setSnapshotPreview] = useState<{
    snapshot_sha256: string;
    items: Array<Record<string, unknown>>;
  } | null>(null);

  const samplingRows: M4ProductionState['options']['accelerators'] = state?.options.accelerators?.length
    ? state.options.accelerators
    : [
        { id: 'pdd8', steps: 8, requires_pdd: true, label: 'PDD' },
        { id: 'native20', steps: 20, requires_pdd: false, label: '原生' },
      ];
  const selectedVariantObj = state?.options.variants.find((v) => v.variant_id === variantId);
  const selectedVariantLoraSupported =
    typeof selectedVariantObj?.lora_supported === 'boolean'
      ? selectedVariantObj.lora_supported
      : variantId === 'h3-ref2va-int8-convrot';

  useEffect(() => {
    if (!hasPersistedOrEditedRef.current) return;
    writeScheduleSnapshot(projectId, {
      scopeKind,
      selectedEpId,
      selectedShotIds,
      variantId,
      acceleratorId,
      provider: renderProvider,
      resolutionScale,
      seed,
      secondPassMode,
      secondPassScale,
      lmsStrengthChoice: lmsStrengthChoice ?? undefined,
      upscaleEnabled,
      styleLoras,
    });
  }, [projectId, scopeKind, selectedEpId, selectedShotIds, variantId, acceleratorId, renderProvider, resolutionScale, seed, secondPassMode, secondPassScale, lmsStrengthChoice, upscaleEnabled, styleLoras]);

  const markEdited = () => {
    hasPersistedOrEditedRef.current = true;
  };

  const load = useCallback(async (opts?: { silent?: boolean }) => {
    if (!opts?.silent) setLoading(true);
    try {
      const data = await fetchM4ProductionState(projectId);
      setState(data);

      // Seed once from latest backend execution snapshot if no local draft snapshot exists yet
      if (!hasPersistedOrEditedRef.current && !seededFromRunRef.current && data.runs.length > 0) {
        seededFromRunRef.current = true;
        const latestRun = data.runs.find((r) => r.scope_kind === 'project' || r.scope_kind === 'episode' || r.scope_kind === 'shot') ?? data.runs[0];
        const cfg = latestRun.config;
        if (latestRun.scope_kind === 'episode' || latestRun.scope_kind === 'project' || latestRun.scope_kind === 'shot') {
          setScopeKind(latestRun.scope_kind);
          if (latestRun.scope_kind === 'episode' && latestRun.scope_target_ids?.[0]) {
            setSelectedEpId(latestRun.scope_target_ids[0]);
          }
          if (latestRun.scope_kind === 'shot' && Array.isArray(latestRun.scope_target_ids)) {
            setSelectedShotIds(latestRun.scope_target_ids);
          }
        }
        if (cfg) {
          if (cfg.variant_id) setVariantId(cfg.variant_id);
          if (cfg.accelerator_id) setAcceleratorId(cfg.accelerator_id);
          if (typeof cfg.resolution_scale === 'number') setResolutionScale(cfg.resolution_scale);
          if (typeof cfg.seed === 'number') setSeed(cfg.seed);
          setSecondPassMode(readSecondPassMode(cfg.second_pass?.enabled ? cfg.second_pass.recipe_id : 'off',
            cfg.second_pass?.enabled));
          if (cfg.second_pass?.enabled) {
            setSecondPassScale(cfg.second_pass.latent_scale ?? 1);
            setLmsStrengthChoice(typeof cfg.second_pass.lms_strength === 'number' && cfg.second_pass.lms_strength > 0
              && cfg.second_pass.lms_strength <= 1 ? cfg.second_pass.lms_strength : null);
          }
          setUpscaleEnabled(Boolean(cfg.upscale && cfg.upscale.enabled));
          setStyleLoras(sanitizeM4Loras(cfg.style_loras));
        }
      }

      const currentList = data.options.accelerators ?? [];
      setAcceleratorId((prev) => {
        const cur = currentList.find((a) => a.id === prev);
        if (cur && cur.verified === false) {
          const fallbackAcc = currentList.find((a) => a.verified !== false && a.requires_pdd !== null);
          return fallbackAcc ? fallbackAcc.id : prev;
        }
        return prev;
      });
      if (data.episodes.length > 0) {
        setSelectedEpId((prev) => (prev && data.episodes.some((e) => e.id === prev) ? prev : data.episodes[0].id));
      }
    } catch (err) {
      if (!opts?.silent) {
        onMessage?.(`读取排片状态失败：${err instanceof Error ? err.message : String(err)}`);
      }
    } finally {
      if (!opts?.silent) setLoading(false);
    }
  }, [projectId, onMessage]);

  useEffect(() => {
    void load();
  }, [load]);

  const activeRun = state?.runs.find((r) =>
    ['PENDING', 'CLAIMED', 'RUNNING', 'PAUSE_REQUESTED', 'CANCEL_REQUESTED'].includes(r.status));
  const hasActiveRun = Boolean(activeRun);
  const frozenSecondPass = activeRun?.config?.second_pass;
  const prevHasActiveRunRef = useRef<boolean>(false);

  useEffect(() => {
    if (refreshTrigger && refreshTrigger > 0) {
      void load({ silent: true });
    }
  }, [refreshTrigger, load]);

  useEffect(() => {
    if (prevHasActiveRunRef.current && !hasActiveRun) {
      void onRefresh();
    }
    prevHasActiveRunRef.current = hasActiveRun;
    if (!hasActiveRun) return;
    const timer = window.setInterval(() => {
      void load({ silent: true });
    }, 3000);
    return () => window.clearInterval(timer);
  }, [hasActiveRun, load, onRefresh]);

  const allStateShots = (state?.episodes ?? []).flatMap((ep) => ep.shots);
  const allShotIdSet = new Set(allStateShots.map((sh) => sh.id));
  const validSelectedShotIds = allStateShots
    .filter((sh) => selectedShotIds.includes(sh.id))
    .map((sh) => sh.id);
  const validSelectedShotIdSet = new Set(validSelectedShotIds);

  const toggleShotSelection = (shotId: string, checked: boolean) => {
    markEdited();
    setScopeKind('shot');
    setSelectedShotIds((prev) => {
      const next = new Set(prev.filter((id) => allShotIdSet.has(id)));
      if (checked) next.add(shotId);
      else next.delete(shotId);
      return Array.from(next);
    });
  };

  const selectShotIdsForSchedule = (ids: string[]) => {
    markEdited();
    setScopeKind('shot');
    setSelectedShotIds(Array.from(new Set(ids.filter((id) => allShotIdSet.has(id)))));
  };

  const upscaleReady = (state?.options.upscale ?? []).some((row) => row.enabled);
  const upscaleOption = (state?.options.upscale ?? [])[0];
  const buildConfig = useCallback(
    (overrideScopeKind?: string, overrideTargets?: string[]): M4RunConfigInput => ({
      scope_kind: overrideScopeKind ?? scopeKind,
      scope_target_ids:
        overrideTargets ??
        (scopeKind === 'episode' && selectedEpId
          ? [selectedEpId]
          : scopeKind === 'shot'
            ? validSelectedShotIds
            : []),
      variant_id: variantId,
      accelerator_id: acceleratorId,
      resolution_scale: resolutionScale,
      second_pass: secondPassMode === 'off' ? null : buildSecondPass(secondPassMode, lmsStrength, secondPassScale),
      upscale: upscaleEnabled
        ? { enabled: true, engine: 'relayvsr', variant: 'x2', quality_preset: 'balanced' }
        : null,
      seed,
      provider: renderProvider,
      style_loras: styleLoras,
    }),
    [scopeKind, selectedEpId, validSelectedShotIds, variantId, acceleratorId, renderProvider, resolutionScale, secondPassMode, secondPassScale, lmsStrength, upscaleEnabled, seed, styleLoras],
  );

  const applyState = async (next: M4ProductionState) => {
    setState(next);
    await onRefresh();
  };

  const promptTextForShot = (shot: M4ProductionShot) =>
    draftTexts[shot.id]
    ?? (shot.draft_prompt ?? shot.active_prompt)?.prompt_text
    ?? shot.stage1_source_prompt
    ?? '';

  const clearDraftEdits = (shotIds: string[]) => {
    setPromptPreview((prev) => prev && shotIds.includes(prev.shotId) ? null : prev);
    setDraftTexts((prev) => {
      const next = { ...prev };
      for (const id of shotIds) delete next[id];
      return next;
    });
  };

  const handleSaveDraft = async (shot: M4ProductionShot) => {
    setBusyKey(`draft:${shot.id}`);
    try {
      const source = promptTextForShot(shot);
      const preview = promptPreview?.shotId === shot.id && promptPreview.source === source
        ? promptPreview.result : null;
      const res = await saveM4PromptDraft(projectId, shot.id, preview?.prompt_text ?? source, Boolean(preview));
      clearDraftEdits([shot.id]);
      await applyState(res.state);
      onMessage?.(`已保存 H3 提示词草稿（版本 ${res.prompt.revision}）。`);
    } catch (err) {
      onMessage?.(`保存草稿失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handlePromptPreview = async (shot: M4ProductionShot) => {
    const source = promptTextForShot(shot);
    setBusyKey(`preview:${shot.id}`);
    try {
      const { preview } = await previewM4PromptDraft(projectId, shot.id, source);
      setPromptPreview({ shotId: shot.id, source, result: preview });
    } catch (err) {
      onMessage?.(`生成预览失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleFreezePrompt = async (shot: M4ProductionShot) => {
    const submittedText = promptTextForShot(shot);
    setBusyKey(`freeze:${shot.id}`);
    try {
      const res = await freezeM4Prompt(projectId, shot.id, submittedText);
      clearDraftEdits([shot.id]);
      await applyState(res.state);
      const narratorAppended = res.prompt.prompt_text !== submittedText;
      onMessage?.(
        narratorAppended
          ? `已冻结 H3 提示词（版本 ${res.prompt.revision}；已按旁白台词补入画外音合同句并写入冻结文本）。`
          : `已冻结 H3 原文提示词（版本 ${res.prompt.revision}）。`,
      );
    } catch (err) {
      onMessage?.(`冻结失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const batchFreezeTargets = (state?.episodes ?? []).flatMap((ep) =>
    ep.shots.flatMap((sh) => {
      const text = promptTextForShot(sh);
      if (!text.trim()) return [];
      const frozenText = sh.frozen_prompt?.prompt_text ?? '';
      if (sh.prompt_valid_for_run && text === frozenText) return [];
      return [{ shot_id: sh.id, prompt_text: text }];
    }),
  );

  const handleBatchFreeze = async () => {
    if (batchFreezeTargets.length === 0) return;
    setBusyKey('batch-freeze');
    setBatchNotice(null);
    try {
      const res = await batchFreezeM4Prompts(projectId, batchFreezeTargets);
      clearDraftEdits(res.frozen_shot_ids);
      await applyState(res.state);
      const parts: string[] = [];
      if (res.frozen_shot_ids.length > 0) parts.push(`已冻结 ${res.frozen_shot_ids.length} 镜`);
      if (res.skipped.length > 0) parts.push(`跳过 ${res.skipped.length} 镜`);
      if (res.errors.length > 0) parts.push(`失败 ${res.errors.length} 镜（${res.errors[0]?.message ?? ''}）`);
      if (res.errors.length > 0 && res.frozen_shot_ids.length === 0) {
        const msg = `批量冻结未完成：${parts.join('；')}`;
        setBatchNotice({ kind: 'error', text: msg });
        onMessage?.(msg, 'error');
      } else {
        const msg = `批量冻结完成：${parts.join('，') || '已完成'}。`;
        setBatchNotice({ kind: res.errors.length > 0 ? 'error' : 'success', text: msg });
        onMessage?.(msg, 'success');
      }
    } catch (err) {
      const msg = `批量冻结失败：${err instanceof Error ? err.message : String(err)}`;
      setBatchNotice({ kind: 'error', text: msg });
      onMessage?.(msg, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const selectedBulkLlm = bulkLlmOptions.find((o) => o.id === bulkLlmProfileId) ?? null;
  const bulkNeedsRemoteConsent = Boolean(bulkUseLlm && selectedBulkLlm && selectedBulkLlm.is_local !== true);
  const bulkMissingRemoteConsent = bulkNeedsRemoteConsent && !bulkRemoteConsent;

  const bulkScopeShots: M4ProductionShot[] = (state?.episodes ?? [])
    .filter((ep) => !bulkEpisodeId || ep.id === bulkEpisodeId)
    .flatMap((ep) => ep.shots);
  const bulkShotById = new Map(bulkScopeShots.map((s) => [s.id, s]));

  const toggleBulkImportPanel = () => {
    if (bulkOpen) {
      setBulkOpen(false);
      return;
    }
    setBulkStep(1);
    setBulkError('');
    setBulkParseResult(null);
    setBulkRows([]);
    setBulkRemoteConsent(false);
    setBulkOpen(true);
    void fetchM4LlmOptions(projectId)
      .then((opts) => {
        setBulkLlmOptions(opts);
        if (opts.length > 0) {
          setBulkLlmProfileId((prev) => prev || opts[0].id);
        }
      })
      .catch(() => setBulkLlmOptions([]));
    window.setTimeout(() => {
      bulkPanelRef.current?.scrollIntoView?.({ behavior: 'smooth', block: 'nearest' });
    }, 0);
  };

  const handleBulkParse = async () => {
    if (!bulkText.trim() && !bulkFile) {
      setBulkError('请粘贴整份提示词文本或选择一个提示词文件。');
      return;
    }
    if (bulkMissingRemoteConsent) {
      setBulkError('已选择远端模型，请先勾选「我同意将提示词文本发送至该远端模型进行切段识别」。');
      return;
    }
    setBulkBusy(true);
    setBulkError('');
    try {
      const result = await parseM4BulkPrompts(projectId, {
        file: bulkFile ?? undefined,
        text: bulkFile ? undefined : bulkText,
        filename: bulkFile ? bulkFile.name : 'pasted_prompts.txt',
        episodeId: bulkEpisodeId || undefined,
        useLlm: bulkUseLlm,
        forceLlm: bulkUseLlm ? bulkForceLlm : false,
        llmProfileId: bulkUseLlm ? bulkLlmProfileId || undefined : undefined,
        remoteConsent: bulkUseLlm ? bulkRemoteConsent : false,
      });
      setBulkParseResult(result);
      setBulkRows(
        result.segments.map((seg) => ({
          ...seg,
          selected: Boolean(seg.matched_shot_id) && seg.verbatim_verified && !seg.duration_check?.blocking,
          textEdited: false,
        })),
      );
      setBulkStep(2);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setBulkError(`解析失败：${msg}`);
      onMessage?.(`整份提示词解析失败：${msg}`, 'error');
    } finally {
      setBulkBusy(false);
    }
  };

  const handleBulkRowTargetChange = (segIndex: number, nextShotId: string) => {
    const target = nextShotId ? bulkShotById.get(nextShotId) ?? null : null;
    setBulkRows((prev) =>
      prev.map((row) => {
        if (row.segment_index !== segIndex) return row;
        if (!target) {
          return {
            ...row,
            matched_shot_id: null,
            matched_shot_code: null,
            match_mode: 'unmatched',
            planned_seconds: null,
            duration_check: null,
            selected: false,
          };
        }
        const original = bulkParseResult?.segments.find((segment) => segment.segment_index === segIndex);
        const nextCheck = original?.matched_shot_id === target.id &&
          original.parsed_seconds === row.parsed_seconds && original.planned_seconds === target.target_seconds
          ? original.duration_check
          : null;
        const existing = target.draft_prompt ?? target.active_prompt;
        return {
          ...row,
          matched_shot_id: target.id,
          matched_shot_code: target.shot_code,
          match_mode: 'shot_code',
          planned_seconds: target.target_seconds,
          duration_check: nextCheck,
          h3_warnings: original?.matched_shot_id === target.id ? original.h3_warnings : [],
          existing_prompt_status: existing?.status ?? null,
          will_overwrite_existing: existing?.status === 'DRAFT',
          selected: row.verbatim_verified && !nextCheck?.blocking,
        };
      }),
    );
  };

  const handleBulkRowTextChange = (segIndex: number, promptText: string) => {
    const original = bulkParseResult?.segments.find((segment) => segment.segment_index === segIndex);
    if (!original) return;
    const normalizedText = normalizePromptWhitespace(promptText);
    const textEdited = Boolean(normalizedText) && normalizedText !== normalizePromptWhitespace(original.prompt_text);
    setBulkRows((prev) =>
      prev.map((row) => {
        if (row.segment_index !== segIndex) return row;
        if (!textEdited && row.parsed_seconds !== original.parsed_seconds) {
          const durationCheck = original.matched_shot_id === row.matched_shot_id &&
            original.planned_seconds === row.planned_seconds
            ? original.duration_check
            : null;
          return {
            ...row,
            prompt_text: promptText,
            textEdited,
            parsed_seconds: original.parsed_seconds,
            duration_check: durationCheck,
            selected: row.selected && !durationCheck?.blocking,
          };
        }
        return { ...row, prompt_text: promptText, textEdited };
      }),
    );
  };

  const handleBulkMarkManualEdited = (segIndex: number) => {
    setBulkRows((prev) =>
      prev.map((row) => {
        if (row.segment_index !== segIndex || !row.textEdited) return row;
        return {
          ...row,
          parsed_seconds: null,
          duration_check: null,
          selected: Boolean(row.matched_shot_id),
        };
      }),
    );
  };

  const selectedBulkRows = bulkRows.filter(
    (row): row is BulkPreviewRow & { matched_shot_id: string } =>
      row.selected && Boolean(row.matched_shot_id && !row.duration_check?.blocking && row.prompt_text.trim()),
  );
  const firstBulkPromptByShot = new Map<string, string>();
  const duplicateBulkRowIndexes = new Set<number>();
  for (const row of selectedBulkRows) {
    if (firstBulkPromptByShot.has(row.matched_shot_id)) {
      duplicateBulkRowIndexes.add(row.segment_index);
    } else {
      firstBulkPromptByShot.set(row.matched_shot_id, row.prompt_text);
    }
  }

  const handleBulkApply = async () => {
    if (selectedBulkRows.length === 0) return;
    setBulkBusy(true);
    setBulkError('');
    try {
      const items = selectedBulkRows.map((row) => ({
        shot_id: row.matched_shot_id,
        prompt_text: row.prompt_text,
        parsed_seconds: row.parsed_seconds,
      }));
      const res = await applyM4BulkPrompts(projectId, items, bulkParseResult?.summary.extractor);
      clearDraftEdits(res.applied_shot_ids);
      await applyState(res.state);
      const parts = [`已填入 ${res.applied_shot_ids.length} 镜草稿`];
      if (res.blocked.length > 0) parts.push(`阻断 ${res.blocked.length} 镜（${res.blocked[0]?.message ?? ''}）`);
      if (res.skipped.length > 0) parts.push(`跳过 ${res.skipped.length} 项`);
      if (res.errors.length > 0) parts.push(`失败 ${res.errors.length} 镜（${res.errors[0].message}）`);
      const partial = res.blocked.length > 0 || res.errors.length > 0;
      const summaryMsg = `${parts.join('，')}。`;
      setBatchNotice({ kind: partial ? 'error' : 'success', text: summaryMsg });
      onMessage?.(summaryMsg, partial ? 'error' : 'success');
      if (partial) {
        setBulkError(summaryMsg);
        const applied = new Set(res.applied_shot_ids);
        const blocked = new Map(res.blocked.map((item) => [item.shot_id, item]));
        setBulkRows((rows) => rows.filter((row) => !applied.has(row.matched_shot_id ?? '')).map((row) => {
          const failure = blocked.get(row.matched_shot_id ?? '');
          if (!failure) return row;
          return { ...row, planned_seconds: failure.planned_seconds, duration_check: failure.duration_check, selected: false };
        }));
      } else {
        setBulkOpen(false);
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setBulkError(`填入草稿失败：${msg}`);
      onMessage?.(`批量导入草稿失败：${msg}`, 'error');
    } finally {
      setBulkBusy(false);
    }
  };

  const handleOptionChange = async (
    shotId: string,
    opts: {
      aspect_ratio?: string;
      continuity_mode?: string;
      tail_continuity_mode?: 'auto' | 'next_first_frame' | 'off';
      generation_mode_override?: 'auto' | 'Ref2VA' | 'I2VA' | 'L2VA' | 'FL2VA';
      motion_lora_preset?: string;
      frame_roles?: Record<string, 'first_frame' | 'last_frame' | null>;
      anchor_shot_id?: string | null;
      carry_prev_tail?: boolean;
    },
  ) => {
    setBusyKey(`opt:${shotId}`);
    try {
      const res = await updateM4ShotOptions(projectId, shotId, opts);
      await applyState(res.state);
    } catch (err) {
      onMessage?.(`修改镜头配置失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const boundaryErrorMessage = (err: unknown): string =>
    err instanceof Error ? err.message : String(err);

  /** 批量边界的唯一提交口：先经同一套转换预览（拿到逐镜冲突与过期令牌），没有冲突才原子应用。 */
  const commitBoundaries = async (
    changes: M4BoundaryChangeItem[],
    baseRevision: string | null | undefined,
    keyPrefix: string,
  ): Promise<M4BoundaryResult> => {
    const preview = await previewM4Boundaries(projectId, { base_revision: baseRevision ?? null, changes });
    if (preview.conflicts.length > 0) {
      throw new Error(preview.conflicts.map((c) => `${c.shot_code ?? ''}：${c.message}`).join('；'));
    }
    if (preview.base_revision_stale) {
      throw new Error('镜头边界在编辑期间已被修改，请查看最新状态后重试。');
    }
    return applyM4Boundaries(projectId, {
      base_revision: baseRevision ?? null,
      changes,
      idempotency_key: `${keyPrefix}-${Date.now()}`,
    });
  };

  /** 整集统一衔接：一次批量原子写入，首镜保持独立起拍。 */
  const handleBatchContinuity = async (epShots: M4ProductionShot[], mode: 'last_frame' | 'cut') => {
    const changes: M4BoundaryChangeItem[] = epShots.map((sh, index) => ({
      shot_id: sh.id,
      boundary: index === 0 || mode === 'cut' ? 'independent' : 'continue',
    }));
    setBusyKey(`batch-continuity:${mode}`);
    try {
      const result = await commitBoundaries(changes, state?.boundary_revision, 'm4-boundary');
      await applyState(result.state ?? await fetchM4ProductionState(projectId));
      const refreeze = result.needs_refreeze?.length ?? 0;
      onMessage?.(
        `已将该集 ${result.applied_count} 镜设为「${mode === 'last_frame' ? '钉住续写' : '独立起拍'}」`
          + `${refreeze > 0 ? `，${refreeze} 镜需重新冻结提示词` : ''}。`,
        'success',
      );
    } catch (err) {
      onMessage?.(`批量更新衔接配置失败：${boundaryErrorMessage(err)}`, 'error');
      void onRefresh();
    } finally {
      setBusyKey(null);
    }
  };

  /** 按连续表演分组：建议只是意向，先经同一套转换预览，确认后才原子应用。 */
  const handleSuggestGrouping = async (epId: string, title: string) => {
    setBusyKey(`group-suggest:${epId}`);
    try {
      const suggestion = await suggestM4Boundaries(projectId, { episode_id: epId, group_size: groupSize });
      const changes: M4BoundaryChangeItem[] = suggestion.proposals.map((p) => ({
        shot_id: p.shot_id,
        boundary: p.boundary,
        reason: p.reason,
      }));
      const preview = await previewM4Boundaries(projectId, {
        base_revision: suggestion.base_revision,
        changes,
      });
      setBoundaryDraft({ title, changes, preview, error: '' });
    } catch (err) {
      onMessage?.(`分组建议失败：${boundaryErrorMessage(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleDraftKeepCurrent = async (index: number) => {
    if (!boundaryDraft) return;
    const changes = boundaryDraft.changes.map((c, i) => (
      i === index ? { ...c, boundary: 'unchanged' as const } : c
    ));
    setBusyKey('group-preview');
    try {
      const preview = await previewM4Boundaries(projectId, {
        base_revision: boundaryDraft.preview?.base_revision ?? state?.boundary_revision ?? null,
        changes,
      });
      setBoundaryDraft({ ...boundaryDraft, changes, preview, error: '' });
    } catch (err) {
      setBoundaryDraft({ ...boundaryDraft, changes, error: boundaryErrorMessage(err) });
    } finally {
      setBusyKey(null);
    }
  };

  const handleApplyGrouping = async () => {
    if (!boundaryDraft?.preview) return;
    const draft = boundaryDraft;
    setBusyKey('group-apply');
    try {
      const result = await commitBoundaries(draft.changes, draft.preview?.base_revision, 'm4-grouping');
      await applyState(result.state ?? await fetchM4ProductionState(projectId));
      const refreeze = result.needs_refreeze?.length ?? 0;
      setBoundaryDraft(null);
      onMessage?.(
        `分组已应用：修改 ${result.applied_count} 镜边界${refreeze > 0 ? `，${refreeze} 镜需重新冻结提示词` : ''}。`,
        'success',
      );
    } catch (err) {
      setBoundaryDraft({ ...draft, error: boundaryErrorMessage(err) });
      void onRefresh();
    } finally {
      setBusyKey(null);
    }
  };

  /** 续接镜里被钉住尾段压住的首帧图：由用户选一边，要么独立起拍后用它引导第 0 帧，要么改回普通参考。 */
  const handleGuideResolve = async (shot: M4ProductionShot, action: 'independent' | 'reference') => {
    const roles = shot.frame_roles ?? {};
    const guideVersionId = shot.opening_guide?.first_frame_candidates?.[0]?.asset_version_id
      ?? Object.keys(roles).find((id) => roles[id] === 'first_frame') ?? null;
    if (!guideVersionId) return;
    setBusyKey(`guide-resolve:${shot.id}`);
    try {
      if (action === 'independent') {
        const result = await commitBoundaries(
          [{
            shot_id: shot.id,
            boundary: 'independent',
            opening: { asset_version_id: guideVersionId, placement: 'guide_frame_0' },
          }],
          state?.boundary_revision,
          'm4-guide',
        );
        await applyState(result.state ?? await fetchM4ProductionState(projectId));
        onMessage?.(`${shot.shot_code} 已改为独立起拍，标记的首帧图将引导第 0 帧。`, 'success');
      } else {
        const nextRoles: Record<string, 'first_frame' | 'last_frame' | null> = { ...roles };
        for (const id of Object.keys(nextRoles)) {
          if (nextRoles[id] === 'first_frame') delete nextRoles[id];
        }
        const res = await updateM4ShotOptions(projectId, shot.id, { frame_roles: nextRoles });
        await applyState(res.state);
        onMessage?.(`${shot.shot_code} 的首帧标记已撤掉，这张图只作为普通参考。`, 'success');
      }
    } catch (err) {
      onMessage?.(`调整首帧引导失败：${boundaryErrorMessage(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handlePreviewSnapshot = async () => {
    setBusyKey('preview');
    try {
      const snap = await previewM4Snapshot(projectId, buildConfig());
      setSnapshotPreview(snap);
      onMessage?.(`快照校验通过（共 ${snap.items.length} 镜，SHA ${snap.snapshot_sha256.slice(0, 10)}）。`);
    } catch (err) {
      setSnapshotPreview(null);
      onMessage?.(`快照校验阻滞：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleConfirmAndStart = async () => {
    setBusyKey('start');
    try {
      const res = await createM4Run(projectId, buildConfig());
      await applyState(res.state);
      setSnapshotPreview(null);
      onMessage?.(res.run.status === 'PAUSED'
        ? '这份排片已有暂停的批次，请点击「恢复继续」。'
        : `四阶排片批次 ${res.run.id.slice(0, 8)} 已排队或正在拍摄。`);
    } catch (err) {
      onMessage?.(`开拍提交失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleControlRun = async (runId: string, action: 'pause' | 'resume' | 'cancel') => {
    setBusyKey(`ctrl:${runId}`);
    try {
      const res = await controlM4Run(projectId, runId, action);
      await applyState(res.state);
      if (action === 'pause') {
        onMessage?.(
          res.run.status === 'PAUSE_REQUESTED'
            ? '已请求暂停：等待当前镜头安全落盘后暂停，已产出镜头全部保留。'
            : '已暂停排片，已产出镜头全部保留。',
        );
      } else if (action === 'resume') {
        onMessage?.('已恢复排片，后台 Worker 将继续执行未完成镜头。');
      } else {
        onMessage?.(
          res.run.status === 'NEEDS_REVIEW'
            ? '已取消排队镜头，当前镜头仍需人工核对。'
            : res.run.status === 'CANCEL_REQUESTED'
            ? '已请求取消：等待当前镜头收尾，已产出镜头全部保留。'
            : '已取消本批次，已产出镜头全部保留。',
        );
      }
    } catch (err) {
      onMessage?.(`操作失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleRetakeShot = async (shot: M4ProductionShot, opts?: { freezeFirst?: boolean }) => {
    setBusyKey(`retake:${shot.id}`);
    try {
      if (opts?.freezeFirst) {
        const res = await freezeM4Prompt(projectId, shot.id, promptTextForShot(shot));
        setState(res.state);
        clearDraftEdits([shot.id]);
      }
      const res = await retakeM4Shot(projectId, shot.id, buildConfig('shot', [shot.id]));
      setRetakeConfirmShotId(null);
      await applyState(res.state);
      onMessage?.('已建立单镜重拍任务，历史成片产物均完整保留。');
    } catch (err) {
      onMessage?.(`单镜重拍失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleReconcileJob = async (jobId: string, decision: 'requeue' | 'mark_failed') => {
    setBusyKey(`reconcile:${jobId}`);
    try {
      const res = await reconcileM4Job(projectId, jobId, decision);
      await applyState(res.state);
      onMessage?.(`任务已完成人工对账（${decision}）。`);
    } catch (err) {
      onMessage?.(`对账失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleOpenJobFolder = async (jobId: string) => {
    setBusyKey(`open-folder:${jobId}`);
    try {
      await openM4JobFolder(projectId, jobId);
    } catch (err) {
      onMessage?.(`打开文件夹失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const refreshAfterShotBinding = async () => {
    await load({ silent: true });
    await onRefresh();
  };

  const isVirtualContinuityRef = (m: M4ProductionShot['reference_manifest'][number]) =>
    Boolean(m.is_continuity_slot || m.family === 'continuity' || m.asset_version_id.startsWith('continuity:'));

  const realBoundRefs = (shot: M4ProductionShot) =>
    shot.reference_manifest.filter((m) => !isVirtualContinuityRef(m));

  const handleBindPromotedAssetToShot = async (shot: M4ProductionShot, assetId: string) => {
    if (!assetId) return;
    setBusyKey(`bind:${shot.id}`);
    try {
      const next = [
        ...realBoundRefs(shot).map((m) => ({
          asset_version_id: m.asset_version_id,
          use_as: m.use_as,
          role_label: m.role_label,
        })),
        { asset_version_id: assetId },
      ];
      await putM4ShotBindings(projectId, shot.id, next, shot.reference_manifest_sha256);
      await refreshAfterShotBinding();
      onMessage?.(`已为镜头 ${shot.shot_code} 绑定参考素材。`, 'success');
    } catch (err) {
      onMessage?.(`绑定参考素材失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleRemoveRefFromShot = async (shot: M4ProductionShot, assetVersionId: string) => {
    const target = shot.reference_manifest.find((m) => m.asset_version_id === assetVersionId);
    if (!target || isVirtualContinuityRef(target)) return;
    setBusyKey(`unbind:${shot.id}:${assetVersionId}`);
    try {
      const next = realBoundRefs(shot)
        .filter((m) => m.asset_version_id !== assetVersionId)
        .map((m) => ({
          asset_version_id: m.asset_version_id,
          use_as: m.use_as,
          role_label: m.role_label,
        }));
      await putM4ShotBindings(projectId, shot.id, next, shot.reference_manifest_sha256);
      await refreshAfterShotBinding();
      onMessage?.(`已从镜头 ${shot.shot_code} 移除参考素材。`, 'success');
    } catch (err) {
      onMessage?.(`移除参考素材失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleVideoPurpose = async (shot: M4ProductionShot, assetVersionId: string, purpose: string) => {
    const target = shot.reference_manifest.find((m) => m.asset_version_id === assetVersionId);
    if (!target || isVirtualContinuityRef(target)) return;
    setBusyKey(`purpose:${shot.id}`);
    try {
      await putM4ShotBindings(projectId, shot.id, realBoundRefs(shot).map((m) => ({
        asset_version_id: m.asset_version_id, use_as: m.use_as,
        role_label: m.asset_version_id === assetVersionId ? purpose || m.entity_name || m.role_label : m.role_label,
      })), shot.reference_manifest_sha256);
      await refreshAfterShotBinding();
      onMessage?.('视频用途标注已保存（仅作整理标注，H3 仍会整体参考原视频画面与运动）；人工提示词原文保留。', 'success');
    } catch (err) {
      onMessage?.(`保存参考用途失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally { setBusyKey(null); }
  };

  const handleReplaceRefOnShot = async (
    shot: M4ProductionShot,
    oldAssetVersionId: string,
    newAssetVersionId: string,
  ) => {
    if (!newAssetVersionId || newAssetVersionId === oldAssetVersionId) return;
    const oldTarget = shot.reference_manifest.find((m) => m.asset_version_id === oldAssetVersionId);
    if (!oldTarget || isVirtualContinuityRef(oldTarget)) return;
    setBusyKey(`replace:${shot.id}:${oldAssetVersionId}`);
    try {
      const replacement = state?.promoted_assets?.find((asset) => asset.id === newAssetVersionId);
      const next = realBoundRefs(shot).map((m) =>
        m.asset_version_id === oldAssetVersionId
          ? {
              asset_version_id: newAssetVersionId,
              ...(m.family && replacement?.family === m.family
                ? { use_as: m.use_as, role_label: m.role_label }
                : {}),
            }
          : { asset_version_id: m.asset_version_id, use_as: m.use_as, role_label: m.role_label },
      );
      await putM4ShotBindings(projectId, shot.id, next, shot.reference_manifest_sha256);
      await refreshAfterShotBinding();
      onMessage?.(`已替换镜头 ${shot.shot_code} 的参考素材。`, 'success');
    } catch (err) {
      onMessage?.(`替换参考素材失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleUploadAndBindForShot = async (
    shot: M4ProductionShot,
    file: File | null,
    replaceAssetVersionId?: string,
  ) => {
    if (!file) return;
    const realRefs = realBoundRefs(shot);
    const effectiveReplaceId =
      replaceAssetVersionId && realRefs.some((ref) => ref.asset_version_id === replaceAssetVersionId)
        ? replaceAssetVersionId
        : undefined;
    setBusyKey(`upload-shot:${shot.id}`);
    try {
      const replacedRef = realRefs.find((ref) => ref.asset_version_id === effectiveReplaceId);
      const replacedAsset = state?.promoted_assets?.find((asset) => asset.id === effectiveReplaceId);
      const inferredFamily = inferUploadFamily(file);
      const mediaKind = inferredFamily === 'voice' ? 'audio' : inferredFamily === 'reference_video' ? 'video' : 'image';
      const sameSlot = replacedRef?.use_as === mediaKind ? replacedRef : undefined;
      const baseName = file.name.replace(/\.[^.]+$/, '').trim() || `${shot.shot_code}-参考`;
      const uploaded = await uploadM4Asset(projectId, {
        family: sameSlot?.family ?? inferredFamily,
        entity_name: sameSlot ? replacedAsset?.entity_name ?? sameSlot.role_label : baseName,
        variant_name: sameSlot ? replacedAsset?.variant_name : undefined,
        file,
      });
      const promoted = await promoteM4Asset(projectId, uploaded.asset.id);
      const next = effectiveReplaceId
        ? realRefs.map((m) =>
            m.asset_version_id === effectiveReplaceId
              ? {
                  asset_version_id: promoted.asset.id,
                  ...(sameSlot ? { use_as: sameSlot.use_as, role_label: sameSlot.role_label } : {}),
                }
              : { asset_version_id: m.asset_version_id, use_as: m.use_as, role_label: m.role_label },
          )
        : [
            ...realRefs.map((m) => ({
              asset_version_id: m.asset_version_id,
              use_as: m.use_as,
              role_label: m.role_label,
            })),
            { asset_version_id: promoted.asset.id },
          ];
      await putM4ShotBindings(projectId, shot.id, next, shot.reference_manifest_sha256);
      await refreshAfterShotBinding();
      onMessage?.(
        effectiveReplaceId
          ? `已上传并替换镜头 ${shot.shot_code} 的参考素材「${file.name}」。`
          : `已上传并绑定参考素材「${file.name}」至镜头 ${shot.shot_code}。`,
        'success',
      );
    } catch (err) {
      onMessage?.(`上传参考素材失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handlePickCenterVideoForShot = async (item: M4LibraryItem) => {
    const shot = videoCenterPickerShot;
    setVideoCenterPickerShot(null);
    if (!shot) return;
    setBusyKey(`adopt-video:${shot.id}`);
    try {
      await adoptM4LibraryVersion(projectId, {
        version_id: item.library_version_id,
        shot_ids: [shot.id],
        family: 'reference_video',
      });
      await refreshAfterShotBinding();
      onMessage?.(`已从素材中心导入视频参考「${item.title}」并绑定至镜头 ${shot.shot_code}。`, 'success');
    } catch (err) {
      onMessage?.(`导入视频参考失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleAdoptGeneratedShotAsReference = async (shot: M4ProductionShot, jobId: string) => {
    if (!jobId) return;
    setBusyKey(`adopt-job:${shot.id}`);
    try {
      const adopted = await adoptM4JobOutputAsReference(projectId, jobId);
      const next = [
        ...realBoundRefs(shot).map((m) => ({
          asset_version_id: m.asset_version_id,
          use_as: m.use_as,
          role_label: m.role_label,
        })),
        { asset_version_id: adopted.asset.id },
      ];
      await putM4ShotBindings(projectId, shot.id, next, shot.reference_manifest_sha256);
      await refreshAfterShotBinding();
      onMessage?.(
        adopted.reused_existing
          ? `已复用已有的成片参考版本并绑定至镜头 ${shot.shot_code}。`
          : `已把已生成镜头采纳为视频参考并绑定至镜头 ${shot.shot_code}。`,
        'success',
      );
    } catch (err) {
      onMessage?.(`复用已生成镜头失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleMoveVideoRef = async (shot: M4ProductionShot, assetVersionId: string, delta: -1 | 1) => {
    const refs = realBoundRefs(shot);
    const videoIndices = refs
      .map((m, idx) => (m.use_as === 'video' ? idx : -1))
      .filter((idx) => idx >= 0);
    const pos = videoIndices.findIndex((idx) => refs[idx].asset_version_id === assetVersionId);
    const swapPos = pos + delta;
    if (pos < 0 || swapPos < 0 || swapPos >= videoIndices.length) return;
    const reordered = [...refs];
    const a = videoIndices[pos];
    const b = videoIndices[swapPos];
    [reordered[a], reordered[b]] = [reordered[b], reordered[a]];
    setBusyKey(`reorder-ref:${shot.id}:${assetVersionId}`);
    try {
      await putM4ShotBindings(
        projectId,
        shot.id,
        reordered.map((m) => ({
          asset_version_id: m.asset_version_id,
          use_as: m.use_as,
          role_label: m.role_label,
        })),
        shot.reference_manifest_sha256,
      );
      await refreshAfterShotBinding();
      onMessage?.(`已调整镜头 ${shot.shot_code} 的视频参考顺序并刷新标签；若已冻结请重新冻结。`, 'success');
    } catch (err) {
      onMessage?.(`调整视频参考顺序失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleVideoClipDone = async (result: M4VideoClipResult) => {
    const currentTarget = clipTarget;
    setClipTarget(null);
    if (!currentTarget || result.reused_source) {
      await refreshAfterShotBinding();
      onMessage?.(
        result.reused_source
          ? '该视频没有音轨且使用整段，无需派生新版本，保持当前绑定。'
          : `已生成新的视频参考版本「${result.asset.variant_name || result.asset.filename}」。`,
        'success',
      );
      return;
    }
    const targetShot = allStateShots.find((s) => s.id === currentTarget.shotId);
    if (!targetShot) {
      await refreshAfterShotBinding();
      return;
    }
    setBusyKey(`apply-clip:${targetShot.id}:${result.asset.id}`);
    try {
      const readyAsset = result.asset.status === 'promoted'
        ? result.asset
        : (await promoteM4Asset(projectId, result.asset.id)).asset;
      const next = realBoundRefs(targetShot).map((m) =>
        m.asset_version_id === currentTarget.asset.id
          ? {
              asset_version_id: readyAsset.id,
              use_as: 'video',
              role_label: m.reference_purpose || readyAsset.entity_name || m.role_label,
            }
          : { asset_version_id: m.asset_version_id, use_as: m.use_as, role_label: m.role_label },
      );
      await putM4ShotBindings(projectId, targetShot.id, next, targetShot.reference_manifest_sha256);
      await refreshAfterShotBinding();
      onMessage?.(
        `已为镜头 ${targetShot.shot_code} 应用新视频片段「${readyAsset.variant_name || readyAsset.filename}」（源视频未改动）。`,
        'success',
      );
    } catch (err) {
      await refreshAfterShotBinding();
      onMessage?.(`应用裁剪片段失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handlePickCenterAssetForShot = async (item: M4LibraryItem) => {
    const shot = centerPickerShot;
    setCenterPickerShot(null);
    if (!shot) return;
    setBusyKey(`adopt-shot:${shot.id}`);
    try {
      await adoptM4LibraryVersion(projectId, {
        version_id: item.library_version_id,
        shot_ids: [shot.id],
      });
      await refreshAfterShotBinding();
      onMessage?.(`已从素材中心导入「${item.title}」并绑定至镜头 ${shot.shot_code}。`, 'success');
    } catch (err) {
      onMessage?.(`导入素材失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const promotedAssets: M4AssetVersion[] = state?.promoted_assets ?? [];
  const videoSlotLimit = state?.slot_limits?.video ?? 3;
  const passedJobsForReuse: M4Job[] = (state?.runs ?? [])
    .filter((run) => String(run.provider || '').toLowerCase() !== 'mock')
    .flatMap((run) => run.jobs ?? [])
    .filter((job) => job.status === 'PASSED' && Boolean(job.media_url));

  const facts = stage?.facts ?? {};
  const selectedEp = scopeKind === 'episode'
    ? (state?.episodes ?? []).find((ep) => ep.id === selectedEpId) ?? null
    : null;
  const selectedEpShotIds = new Set((selectedEp?.shots ?? []).map((s) => s.id));
  const selectedEpFrozenCount = (selectedEp?.shots ?? []).filter((s) => s.prompt_valid_for_run).length;
  const selectedEpTotalCount = selectedEp?.shots.length ?? 0;
  const selectedEpReady = selectedEpTotalCount > 0 && selectedEpFrozenCount === selectedEpTotalCount;

  const selectedShotsList = scopeKind === 'shot'
    ? allStateShots.filter((sh) => validSelectedShotIdSet.has(sh.id))
    : [];
  const selectedShotsFrozenCount = selectedShotsList.filter((s) => s.prompt_valid_for_run).length;
  const selectedShotsReady = selectedShotsList.length > 0 && selectedShotsFrozenCount === selectedShotsList.length;

  const scopeShotsForSummary =
    scopeKind === 'episode' && selectedEp
      ? selectedEp.shots
      : scopeKind === 'shot'
        ? selectedShotsList
        : allStateShots;
  const scopeFrozenCount = scopeShotsForSummary.filter((s) => s.prompt_valid_for_run).length;
  const scopeReadyToRun = scopeKind === 'episode'
    ? selectedEpReady
    : scopeKind === 'shot'
      ? selectedShotsReady
      : allStateShots.length > 0 && scopeFrozenCount === allStateShots.length;
  const missingShotSelection = scopeKind === 'shot' && validSelectedShotIds.length === 0;

  const misalignedShotsCount = scopeShotsForSummary.filter(
    (sh) => sh.prompt_reference_alignment?.status === 'mismatch',
  ).length;
  const visibleBlockers = (stage?.blockers ?? []).filter((b) => {
    if (scopeKind === 'episode' && selectedEp) {
      if (b.code === 'M4_SHOT_PROMPT_NOT_FROZEN') {
        if (b.episode_id) return b.episode_id === selectedEp.id;
        if (b.shot_id) return selectedEpShotIds.has(b.shot_id);
      }
      if (b.code === 'M4_NO_PRODUCTION_RUN' && !selectedEpReady) return false;
      return true;
    }
    if (scopeKind === 'shot') {
      if (b.code === 'M4_SHOT_PROMPT_NOT_FROZEN') {
        return Boolean(b.shot_id && validSelectedShotIdSet.has(b.shot_id));
      }
      if (b.code === 'M4_NO_PRODUCTION_RUN' && !selectedShotsReady) return false;
      return true;
    }
    return true;
  });
  const canAssembleDelivery = state?.readiness.can_assemble_delivery ?? Boolean(stage?.done);
  const shotCodeById = new Map<string, string>();
  for (const ep of state?.episodes ?? []) {
    for (const sh of ep.shots) shotCodeById.set(sh.id, sh.shot_code);
  }

  return (
    <section className="m4-panel" aria-label="排片生产">
      <div className="m4-panel-head">
        <div>
          <h2>③ 排片生产</h2>
          <p className="m4-panel-desc">
            已自动透传①阶段提示词/分镜正文为草稿，下方手写框仅作补充或修改；可勾选拍摄指定镜次，冻结后由四阶独立 Worker 连续出片。
          </p>
        </div>
        <span className={`m4-badge ${stage?.done || scopeReadyToRun ? 'ok' : overview.gpu.busy ? 'busy' : 'warn'}`}>
          {stage?.done
            ? '全部镜头已通过'
            : overview.gpu.busy
              ? 'GPU 执行/占用中'
              : scopeKind === 'episode' && selectedEpReady
                ? `${selectedEp?.episode_code} 已就绪可开拍`
                : scopeKind === 'shot' && selectedShotsReady
                  ? `已选 ${selectedShotsList.length} 镜已就绪可开拍`
                  : '待冻结与开拍'}
        </span>
      </div>

      {visibleBlockers.length > 0 && (
        <div className="m4-blocker-box" role="status">
          {visibleBlockers.map((b, idx) => (
            <div key={`${b.code}-${idx}`}>• {b.message}</div>
          ))}
        </div>
      )}

      <div className="m4-ep-card">
        <div className="m4-ep-head">
          <strong>批量排片与全局 H3 参数</strong>
          <span className="m4-footer-note">
            {selectedEp
              ? `当前所选 ${selectedEp.episode_code} 已冻结：${selectedEpFrozenCount} / ${selectedEpTotalCount}（全片 ${String(facts.prompts_frozen ?? 0)} / ${String(facts.shots_total ?? 0)}）`
              : scopeKind === 'shot'
                ? `已勾选 ${selectedShotsList.length} 镜 · 已冻结：${selectedShotsFrozenCount} / ${selectedShotsList.length}（全片 ${String(facts.prompts_frozen ?? 0)} / ${String(facts.shots_total ?? 0)}）`
                : `已冻结：${String(facts.prompts_frozen ?? 0)} / ${String(facts.shots_total ?? 0)}`}
            {misalignedShotsCount > 0 ? ` · 标签未对齐：${misalignedShotsCount} 镜` : ''}
            {' · '}四阶 Worker：{overview.worker_online ? '在线' : '离线（请启动 worker-m4）'} · GPU：
            {overview.gpu.busy ? '占用中' : '空闲'}
          </span>
        </div>

        <div className="m4-toolbar">
          <label>
            排片范围：
            <select
              className="m4-input"
              value={scopeKind}
              onChange={(e) => {
                markEdited();
                setScopeKind(e.target.value as 'project' | 'episode' | 'shot');
              }}
            >
              <option value="project">全片全部镜头</option>
              <option value="episode">按集排片</option>
              <option value="shot">按勾选镜次排片</option>
            </select>
          </label>
          {scopeKind === 'episode' && (
            <label>
              选择分集：
              <select
                className="m4-input"
                value={selectedEpId}
                onChange={(e) => { markEdited(); setSelectedEpId(e.target.value); }}
              >
                {(state?.episodes ?? []).map((ep) => (
                  <option key={ep.id} value={ep.id}>
                    {ep.episode_code} · {ep.title}
                  </option>
                ))}
              </select>
            </label>
          )}
          <RenderEnginePicker
            options={state?.options.render_backends}
            value={activeRun?.provider === 'tela' ? 'tela' : (hasActiveRun ? 'comfyui' : renderProvider)}
            locked={hasActiveRun} disabled={hasActiveRun}
            onChange={(engine) => { markEdited(); setRenderProvider(engine); }}
            preset={(variantId !== 'h3-ref2va-int8-convrot' || acceleratorId !== 'native20' ||
              secondPassMode !== 'off' || upscaleEnabled || styleLoras.length > 0) && (
              <button type="button" onClick={() => {
                markEdited();
                setVariantId('h3-ref2va-int8-convrot');
                setAcceleratorId('native20');
                setSecondPassMode('off');
                setUpscaleEnabled(false);
                setStyleLoras([]);
              }}>使用 Tela 基础配方</button>
            )}
          />
          <label>
            Ref2VA 权重：
            <select className="m4-input" aria-label="Ref2VA 权重" value={activeRun?.config?.variant_id ?? variantId}
              disabled={hasActiveRun} onChange={(e) => { markEdited(); setVariantId(e.target.value); }}>
              {(state?.options.variants?.length
                ? state.options.variants
                : [{ variant_id: 'h3-ref2va-int8-convrot', label: 'H3 Ref2VA INT8 ConvRot（本机基线）', verified: true, accelerators: ['pdd8', 'native20'] }]
              ).map((v) => (
                <option key={v.variant_id} value={v.variant_id}>
                  {v.label}{v.verified ? '' : '（未验收）'}
                </option>
              ))}
            </select>
          </label>
          <label>
            Ref2VA 采样：
            <select className="m4-input" value={activeRun?.config?.accelerator_id ?? acceleratorId} disabled={hasActiveRun}
              onChange={(e) => { markEdited(); setAcceleratorId(e.target.value); }}>
              {samplingRows
                .filter((a) => a.requires_pdd !== null && (
                  a.id === (activeRun?.config?.accelerator_id ?? acceleratorId)
                  || samplingOptionApplies(a, renderProvider, variantId)))
                .map((a) => (
                  <option key={a.id} value={a.id}
                    disabled={a.verified === false || !samplingOptionApplies(a, renderProvider, variantId)}>
                    {'note' in a && a.note && a.label ? a.label
                      : `${a.label?.trim() || (a.id === 'pdd8' ? 'PDD' : a.id === 'native20' ? '原生' : a.id)} (${a.steps} 步)`}
                    {a.verified === false ? '（可选未就绪）' : ''}
                  </option>
                ))}
            </select>
          </label>
          {state?.options.accelerators.find((a) => a.id === (activeRun?.config?.accelerator_id ?? acceleratorId))?.note
            && <small>{state.options.accelerators.find((a) => a.id === (activeRun?.config?.accelerator_id ?? acceleratorId))?.note}</small>}
          <label>
            分辨率档位：
            <select
              className="m4-input"
              value={resolutionScale}
              onChange={(e) => { markEdited(); setResolutionScale(Number(e.target.value)); }}
            >
              {(state?.options.frames?.length
                ? Array.from(
                    new Map(
                      state.options.frames
                        .filter((f) => f.aspect_ratio === '16:9')
                        .map((f) => [f.scale, f]),
                    ).values(),
                  )
                : [
                    { scale: 0.3, width: 416, height: 240 },
                    { scale: 0.5, width: 672, height: 384 },
                    { scale: 0.7, width: 960, height: 544 },
                    { scale: 1.0, width: 1344, height: 768 },
                  ]
              ).map((f) => (
                <option key={f.scale} value={f.scale}>
                  {f.scale}× ({f.width}×{f.height})
                </option>
              ))}
            </select>
          </label>
          <label>
            随机种子：
            <input
              type="number"
              className="m4-input"
              style={{ width: 90 }}
              value={seed}
              onChange={(e) => { markEdited(); setSeed(Number(e.target.value) || 0); }}
            />
          </label>
          <div className="m4-toolbar" role="group" aria-label="画质增强（与七阶统一）">
            <span className="m4-footer-note">画质增强：</span>
            <SecondPassSelector
              mode={activeRun?.config
                ? readSecondPassMode(frozenSecondPass?.enabled ? frozenSecondPass.recipe_id : 'off', frozenSecondPass?.enabled)
                : secondPassMode}
              strength={activeRun?.config
                ? frozenSecondPass?.lms_strength ?? lmsDefaultStrength(state?.options.second_pass) : lmsStrength}
              standardScale={activeRun?.config ? frozenSecondPass?.latent_scale ?? 1 : secondPassScale}
              variantId={activeRun?.config?.variant_id ?? variantId} options={state?.options.second_pass}
              disabled={hasActiveRun || Boolean(busyKey)}
              onMode={(mode) => { markEdited(); setSecondPassMode(mode); }}
              onStrength={(strength) => { markEdited(); setLmsStrengthChoice(strength); }}
              onGoSetup={onGoSetup}
            />
            <label className="m4-toolbar">
              <input
                type="checkbox"
                checked={upscaleEnabled}
                disabled={!upscaleReady && !upscaleEnabled}
                title={
                  !upscaleReady
                    ? (upscaleOption?.blockers?.[0]?.detail || upscaleOption?.blockers?.[0]?.code || 'RelayVSR 2X 本机还没就绪，请先到基础配置一键整备')
                    : undefined
                }
                onChange={(e) => { markEdited(); setUpscaleEnabled(e.target.checked); }}
              />
              RelayVSR 2 倍超分
              {!upscaleReady ? '（本机还没就绪）' : ''}
            </label>
          </div>
        </div>

        <div className="m4-footer-note" role="note" aria-label="H3 模式与权重对应关系">
          每镜的生成模式决定执行权重：Ref2VA 使用上方权重与采样；I2VA / FL2VA 共用
          {' '}{state?.options.fl2va?.variant_id ?? '基础配置中的 FL2VA 权重'}
          {state?.options.fl2va?.default_accelerator_id ? ` · ${state.options.fl2va.default_accelerator_id}` : ''}。
          下方每镜显示对应方案，开拍后以该批次冻结的执行快照为准。
        </div>

        {scopeKind === 'shot' && (
          <div className="m4-shot-picker" role="region" aria-label="勾选拍摄镜次">
            <div className="m4-ep-head">
              <span className="m4-footer-note">
                <strong>已勾选拍摄镜次：</strong>
                {validSelectedShotIds.length} / {allStateShots.length} 镜
                {validSelectedShotIds.length === 0 ? '（请在下方勾选要拍的镜头，或直接点快捷选择）' : ''}
              </span>
              <div className="m4-toolbar">
                <button
                  type="button"
                  className="btn-secondary m4-btn-sm"
                  disabled={busyKey !== null || allStateShots.length === 0}
                  onClick={() => selectShotIdsForSchedule(allStateShots.map((s) => s.id))}
                >
                  全选全部镜头
                </button>
                <button
                  type="button"
                  className="btn-secondary m4-btn-sm"
                  disabled={busyKey !== null || allStateShots.every((s) => !s.prompt_valid_for_run)}
                  onClick={() => selectShotIdsForSchedule(allStateShots.filter((s) => s.prompt_valid_for_run).map((s) => s.id))}
                >
                  仅选已冻结（{allStateShots.filter((s) => s.prompt_valid_for_run).length}）
                </button>
                <button
                  type="button"
                  className="btn-secondary m4-btn-sm"
                  disabled={busyKey !== null || allStateShots.every((s) => s.latest_job?.status === 'PASSED')}
                  onClick={() =>
                    selectShotIdsForSchedule(
                      allStateShots.filter((s) => s.latest_job?.status !== 'PASSED').map((s) => s.id),
                    )
                  }
                >
                  仅选未通过（{allStateShots.filter((s) => s.latest_job?.status !== 'PASSED').length}）
                </button>
                <button
                  type="button"
                  className="m4-link-btn m4-link-muted"
                  disabled={busyKey !== null || validSelectedShotIds.length === 0}
                  onClick={() => selectShotIdsForSchedule([])}
                >
                  清空选择
                </button>
              </div>
            </div>
            {allStateShots.length > 0 && (
              <div className="m4-toolbar">
                {allStateShots.map((sh) => {
                  const checked = validSelectedShotIdSet.has(sh.id);
                  return (
                    <label key={sh.id} className={`m4-shot-check ${checked ? 'active' : ''}`}>
                      <input
                        type="checkbox"
                        checked={checked}
                        disabled={busyKey !== null}
                        aria-label={`选择排片镜次 ${sh.shot_code}`}
                        onChange={(e) => toggleShotSelection(sh.id, e.target.checked)}
                      />
                      {sh.shot_code}
                      {sh.latest_job?.status === 'PASSED' ? ' ✓' : ''}
                    </label>
                  );
                })}
              </div>
            )}
          </div>
        )}

        <StyleLoraAssemblyPanel
          value={styleLoras}
          onChange={(next) => {
            markEdited();
            setStyleLoras(next);
          }}
          loraSupported={selectedVariantLoraSupported}
          disabled={busyKey !== null}
          onMessage={(msg) => onMessage?.(msg, 'success')}
        />
        <MotionLoraPresetPanel />

        <div className="m4-toolbar">
          <button
            type="button"
            className={`btn-secondary ${bulkOpen ? 'm4-btn-active' : ''}`}
            aria-expanded={bulkOpen}
            disabled={busyKey !== null || (state?.episodes ?? []).length === 0}
            onClick={toggleBulkImportPanel}
          >
            {bulkOpen ? '收起整份提示词导入' : '整份提示词导入'}
          </button>
          <button
            type="button"
            className="btn-secondary"
            disabled={busyKey !== null || batchFreezeTargets.length === 0}
            onClick={() => void handleBatchFreeze()}
          >
            {busyKey === 'batch-freeze'
              ? '批量冻结中...'
              : `批量冻结已输入提示词（${batchFreezeTargets.length} 镜）`}
          </button>
          <button
            type="button"
            className="btn-secondary"
            disabled={busyKey !== null || missingShotSelection}
            title={missingShotSelection ? '请先勾选至少 1 个要拍摄的镜次' : undefined}
            onClick={() => void handlePreviewSnapshot()}
          >
            {scopeKind === 'shot' ? `预览提交快照（${validSelectedShotIds.length} 镜）` : '预览提交快照'}
          </button>
          <button
            type="button"
            className="btn-primary"
            disabled={busyKey !== null || missingShotSelection || hasActiveRun}
            title={
              hasActiveRun
                ? '当前已有排片批次正在执行，请先在顶部进度条暂停或等待完成'
                : missingShotSelection
                  ? '请先勾选至少 1 个要拍摄的镜次'
                  : undefined
            }
            onClick={() => void handleConfirmAndStart()}
          >
            {scopeKind === 'shot'
              ? `确认排片并开拍（已选 ${validSelectedShotIds.length} 镜）`
              : '确认排片并开拍'}
          </button>
        </div>

        {batchNotice && (
          <div className={batchNotice.kind === 'error' ? 'm4-blocker-box' : 'm4-footer-note'} role="status">
            {batchNotice.text}
          </div>
        )}

        {snapshotPreview && (
          <div className="m4-cand-list">
            <strong>不可变执行快照预览（SHA {snapshotPreview.snapshot_sha256.slice(0, 12)}）</strong>
            {snapshotPreview.items.map((item) => {
              const snapAlign = item.prompt_reference_alignment as M4PromptReferenceAlignment | undefined;
              const excluded = Array.isArray(item.excluded_features)
                ? (item.excluded_features as Array<{ reason?: string }>)
                : [];
              return (
                <div key={String(item.shot_id)} className="m4-footer-note">
                  {String(item.shot_code)} · {String(item.generation_mode || 'Ref2VA')}（{String(item.variant_id || '—')} · {String(item.accelerator_id || '—')}）· {String(item.target_seconds)}s · {String(item.width)}×{String(item.height)} ·{' '}
                  {String(item.continuity_mode)}
                  <MotionLoraBadge resolution={item.motion_lora_resolution as import('../../api').MotionLoraResolution | undefined} />
                  {excluded.length > 0
                    ? ` · 未应用：${excluded.map((e) => e.reason || '').filter(Boolean).join('；')}`
                    : ''}
                  {snapAlign?.status === 'mismatch'
                    ? ` · ⚠ 缺少绑定：${snapAlign.unresolved_labels.join('、') || '槽位不匹配'}`
                    : snapAlign?.status === 'partial'
                      ? ` · 提示：含未引用素材 ${snapAlign.unreferenced_bindings.map((u) => u.h3_label).join('、')}`
                      : snapAlign?.status === 'aligned'
                        ? ' · 素材标签已对齐'
                        : ''}
                  {' · '}
                  {String(item.prompt_excerpt)}
                </div>
              );
            })}
          </div>
        )}
      </div>

      {bulkOpen && (
        <div
          ref={bulkPanelRef}
          className="m4-ep-card m4-bulk-inline-panel"
          role="dialog"
          aria-label="整份提示词批量导入"
        >
          <div className="m4-panel-head">
            <div>
              <h3>整份提示词批量导入 · {bulkStep === 1 ? '步骤 1：粘贴或上传提示词' : '步骤 2：逐镜核对与导入草稿'}</h3>
              <p className="m4-panel-desc">
                以 ① 人工分镜冻结时长为唯一准绳；提示词标注时长偏差超过 ±2s 将阻断导入，需回 ① 阶段改时长或手动改词。
              </p>
            </div>
            <button
              type="button"
              className="btn-secondary"
              disabled={bulkBusy}
              onClick={() => setBulkOpen(false)}
            >
              收起
            </button>
          </div>

          {bulkError && (
            <div className="m4-error-box" role="alert">
              {bulkError}
            </div>
          )}

          {bulkStep === 1 ? (
            <>
              <div className="m4-toolbar">
                <label>
                  目标范围：
                  <select
                    className="m4-input"
                    aria-label="批量导入目标范围"
                    value={bulkEpisodeId}
                    disabled={bulkBusy}
                    onChange={(e) => setBulkEpisodeId(e.target.value)}
                  >
                    <option value="">整部全部镜头</option>
                    {(state?.episodes ?? []).map((ep) => (
                      <option key={ep.id} value={ep.id}>
                        {ep.episode_code} · {ep.title}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="btn-secondary m4-file-btn">
                  上传提示词文件 (.txt/.md/.docx/.pdf/.json)
                  <input
                    type="file"
                    accept=".txt,.md,.markdown,.json,.docx,.pdf"
                    disabled={bulkBusy}
                    style={{ display: 'none' }}
                    onChange={(e) => {
                      const f = e.target.files?.[0] ?? null;
                      setBulkFile(f);
                    }}
                  />
                </label>
                {bulkFile && (
                  <span className="m4-badge busy">
                    已选文件：{bulkFile.name}
                    <button
                      type="button"
                      className="m4-chip-x"
                      aria-label="清除已选文件"
                      onClick={() => setBulkFile(null)}
                    >
                      ×
                    </button>
                  </span>
                )}
              </div>

              <textarea
                className="m4-textarea"
                style={{ minHeight: 190 }}
                aria-label="粘贴整份提示词文本"
                placeholder={'示例：\nep01-s01 (6s)\nsubject_definitions:\n<Subject 1>: 林晚\ndetailed_description:\n...\n\nep01-s02 (8s)\n...'}
                value={bulkText}
                disabled={bulkBusy || bulkFile !== null}
                onChange={(e) => setBulkText(e.target.value)}
              />

              <div className="m4-ep-card">
                <label className="m4-toolbar" style={{ cursor: 'pointer' }}>
                  <input
                    type="checkbox"
                    checked={bulkUseLlm}
                    disabled={bulkBusy}
                    onChange={(e) => setBulkUseLlm(e.target.checked)}
                  />
                  启用 LLM 辅助切段（用于无明确镜号头的自然段，原文严禁改写）
                </label>
                {bulkUseLlm && (
                  <div className="m4-toolbar">
                    <label>
                      辅助模型配置：
                      <select
                        className="m4-input"
                        aria-label="批量导入辅助模型配置"
                        value={bulkLlmProfileId}
                        disabled={bulkBusy || bulkLlmOptions.length === 0}
                        onChange={(e) => {
                          setBulkLlmProfileId(e.target.value);
                          setBulkRemoteConsent(false);
                        }}
                      >
                        {bulkLlmOptions.length === 0 ? (
                          <option value="">暂无可用 LLM 配置</option>
                        ) : (
                          bulkLlmOptions.map((opt) => (
                            <option key={opt.id} value={opt.id}>
                              {opt.name} ({opt.model})
                            </option>
                          ))
                        )}
                      </select>
                    </label>
                    <label className="m4-footer-note" style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                      <input
                        type="checkbox"
                        checked={bulkForceLlm}
                        disabled={bulkBusy}
                        onChange={(e) => setBulkForceLlm(e.target.checked)}
                      />
                      强制使用 LLM 切段
                    </label>
                  </div>
                )}
                {bulkNeedsRemoteConsent && (
                  <label className="m4-footer-note" style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                    <input
                      type="checkbox"
                      checked={bulkRemoteConsent}
                      disabled={bulkBusy}
                      onChange={(e) => setBulkRemoteConsent(e.target.checked)}
                    />
                    我同意将提示词文本发送至该远端模型进行切段识别
                  </label>
                )}
              </div>

              <div className="m4-footer-bar">
                <span className="m4-footer-note">仅做无状态切段预览，不会修改 ① 阶段预订时长或主台账。</span>
                <div className="m4-toolbar">
                  <button
                    type="button"
                    className="btn-secondary"
                    disabled={bulkBusy}
                    onClick={() => setBulkOpen(false)}
                  >
                    取消
                  </button>
                  <button
                    type="button"
                    className="btn-primary"
                    disabled={bulkBusy || (!bulkText.trim() && !bulkFile) || bulkMissingRemoteConsent}
                    onClick={() => void handleBulkParse()}
                  >
                    {bulkBusy ? '解析中...' : '开始解析并预览'}
                  </button>
                </div>
              </div>
            </>
          ) : (
            <>
              {(() => {
                const matchedCount = bulkRows.filter((r) => r.matched_shot_id).length;
                const mismatchCount = bulkRows.filter((r) => r.duration_check?.blocking).length;
                const unmatchedCount = bulkRows.length - matchedCount;
                const matchedIds = new Set(bulkRows.map((r) => r.matched_shot_id).filter(Boolean));
                const missingCodes = bulkScopeShots
                  .filter((s) => !matchedIds.has(s.id))
                  .map((s) => s.shot_code);
                return (
                  <div className="m4-batch-bar">
                    <span className="m4-badge busy">
                      {bulkParseResult?.summary.extractor === 'llm_assisted'
                        ? 'LLM 辅助切段'
                        : bulkParseResult?.summary.extractor === 'structured_json' ? 'JSON 导入' : '规则切段'}
                    </span>
                    <span>
                      共 {bulkRows.length} 段 · 已匹配 {matchedCount} 镜 · 未匹配 {unmatchedCount} 段
                    </span>
                    {mismatchCount > 0 && (
                      <span className="m4-badge error">超 ±2s 冲突 {mismatchCount} 镜</span>
                    )}
                    {missingCodes.length > 0 && (
                      <span className="m4-footer-note">未覆盖镜号：{missingCodes.join('、')}</span>
                    )}
                  </div>
                );
              })()}

              {bulkRows.length === 0 ? (
                <div className="m4-empty-box">
                  未能切出有效镜头段落。请返回检查镜号格式（如 ep01-s01 / 第1镜 / Shot 1），或勾选「启用 LLM 辅助切段」。
                </div>
              ) : (
                <div className="m4-bulk-list">
                  {bulkRows.map((row) => {
                    const dc = row.duration_check;
                    const isBlocking = Boolean(dc?.blocking);
                    const isDuplicate = duplicateBulkRowIndexes.has(row.segment_index);
                    const rowStatus = isBlocking ? 'is-mismatch' : isDuplicate ? 'is-duplicate' : '';
                    const durBadgeClass =
                      dc?.status === 'mismatch'
                        ? 'error'
                        : dc?.status === 'within_tolerance'
                          ? 'warn'
                          : dc?.status === 'exact'
                            ? 'ok'
                            : '';
                    return (
                      <div
                        key={row.segment_index}
                        className={`m4-bulk-row ${rowStatus}`}
                      >
                        <div className="m4-ep-head">
                          <div className="m4-toolbar">
                            <label className="m4-req-check">
                              <input
                                type="checkbox"
                                aria-label={`选择导入第 ${row.segment_index + 1} 段`}
                                checked={row.selected}
                                disabled={bulkBusy || !row.matched_shot_id || isBlocking}
                                onChange={(e) => {
                                  const checked = e.target.checked;
                                  setBulkRows((prev) =>
                                    prev.map((item) =>
                                      item.segment_index === row.segment_index
                                        ? { ...item, selected: checked }
                                        : item,
                                    ),
                                  );
                                }}
                              />
                              <strong>第 {row.segment_index + 1} 段</strong>
                            </label>
                            <select
                              className="m4-input"
                              style={{ width: 'auto' }}
                              aria-label={`第 ${row.segment_index + 1} 段目标镜头`}
                              value={row.matched_shot_id ?? ''}
                              disabled={bulkBusy}
                              onChange={(e) => handleBulkRowTargetChange(row.segment_index, e.target.value)}
                            >
                              <option value="">未匹配（不导入）</option>
                              {bulkScopeShots.map((sh) => (
                                <option key={sh.id} value={sh.id}>
                                  {sh.shot_code}（预订 {sh.target_seconds}s）
                                </option>
                              ))}
                            </select>
                            {isDuplicate && (
                              <span className="m4-badge warn">目标镜头重复，提交时仅保留首条</span>
                            )}
                            {row.match_mode === 'positional' && (
                              <span className="m4-badge warn">按顺序位置匹配，请核对</span>
                            )}
                            {row.will_overwrite_existing && <span className="m4-badge warn">将覆盖现有草稿</span>}
                            {row.existing_prompt_status === 'FROZEN' && (
                              <span className="m4-badge warn">已有冻结版，本次填入草稿</span>
                            )}
                            {!row.verbatim_verified && (
                              <span className="m4-badge warn">原文保真待核对</span>
                            )}
                          </div>

                          <div className="m4-toolbar">
                            {dc ? (
                              <span className={`m4-badge ${durBadgeClass}`}>
                                {dc.status === 'unlabeled'
                                  ? `沿用预订 ${row.planned_seconds}s`
                                  : dc.status === 'exact'
                                    ? `预订 ${row.planned_seconds}s · 提示词 ${row.parsed_seconds}s`
                                    : dc.status === 'within_tolerance'
                                      ? `提示词 ${row.parsed_seconds}s / 预订 ${row.planned_seconds}s（±2s内）`
                                      : `设置与提示词不符（${(dc.delta_seconds ?? 0) >= 0 ? '+' : ''}${dc.delta_seconds}s）`}
                              </span>
                            ) : (
                              <span className="m4-badge warn">
                                {row.planned_seconds !== null
                                  ? row.parsed_seconds !== null
                                    ? `提示词 ${row.parsed_seconds}s / 预订 ${row.planned_seconds}s（提交时核对）`
                                    : `沿用预订 ${row.planned_seconds}s`
                                  : '未绑定镜头'}
                              </span>
                            )}
                          </div>
                        </div>

                        {isBlocking && dc && (
                          <div className="m4-error-box" role="alert">
                            <div>{dc.message}</div>
                            <div className="m4-toolbar">
                              <button
                                type="button"
                                className="btn-secondary"
                                disabled={bulkBusy || !row.textEdited}
                                onClick={() => handleBulkMarkManualEdited(row.segment_index)}
                              >
                                标记已手动修改提示词
                              </button>
                              {onGoToStoryboard && (
                                <button
                                  type="button"
                                  className="btn-secondary"
                                  disabled={bulkBusy}
                                  onClick={() => {
                                    setBulkOpen(false);
                                    onGoToStoryboard();
                                  }}
                                >
                                  回 ① 人工分镜调整时长
                                </button>
                              )}
                            </div>
                            {!row.textEdited && <div>请先修改下方提示词后再解除冲突</div>}
                          </div>
                        )}

                        <textarea
                          className="m4-textarea"
                          aria-label={`第 ${row.segment_index + 1} 段提示词内容`}
                          value={row.prompt_text}
                          disabled={bulkBusy}
                          onChange={(e) => handleBulkRowTextChange(row.segment_index, e.target.value)}
                        />

                        {!row.textEdited && row.reference_alignment && row.reference_alignment.status !== 'empty' && (
                          <div className="m4-toolbar">
                            {row.reference_alignment.status === 'mismatch' ? (
                              <span className="m4-badge error">
                                素材未对齐：
                                {row.reference_alignment.unresolved_labels.length > 0
                                  ? `缺少绑定 ${row.reference_alignment.unresolved_labels.join('、')}`
                                  : row.reference_alignment.slot_mismatches.map((m) => m.message).join('；')}
                              </span>
                            ) : row.reference_alignment.status === 'partial' ? (
                              <span className="m4-badge warn">
                                含未引用绑定：
                                {row.reference_alignment.unreferenced_bindings
                                  .map((u) => `${u.h3_label}=${u.role_label ?? u.entity_name ?? ''}`)
                                  .join('、')}
                              </span>
                            ) : (
                              <span className="m4-badge ok">提示词与素材标签已对齐</span>
                            )}
                          </div>
                        )}

                        {!row.textEdited && row.h3_warnings.length > 0 && (
                          <div className="m4-footer-note">
                            格式预检建议：{row.h3_warnings.map((w) => w.message).join('；')}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}

              {duplicateBulkRowIndexes.size > 0 && (
                <div className="m4-batch-bar" role="status">
                  <span className="m4-badge warn">
                    已选项中有 {duplicateBulkRowIndexes.size} 段重复绑定，提交时每个镜头仅保留首条。
                  </span>
                </div>
              )}

              <div className="m4-footer-bar">
                <button
                  type="button"
                  className="btn-secondary"
                  disabled={bulkBusy}
                  onClick={() => {
                    setBulkError('');
                    setBulkStep(1);
                  }}
                >
                  返回修改输入
                </button>
                <div className="m4-toolbar">
                  <button
                    type="button"
                    className="btn-secondary"
                    disabled={bulkBusy}
                    onClick={() => setBulkOpen(false)}
                  >
                    取消
                  </button>
                  <button
                    type="button"
                    className="btn-primary"
                    disabled={bulkBusy || selectedBulkRows.length === 0}
                    onClick={() => void handleBulkApply()}
                  >
                    {bulkBusy ? '写入草稿中...' : `确认填入已选镜头草稿（${firstBulkPromptByShot.size} 镜）`}
                  </button>
                </div>
              </div>
            </>
          )}
        </div>
      )}

      {boundaryDraft && (
        <div className="m4-ep-card m4-bulk-inline-panel" role="dialog" aria-label="分组边界预览">
          <div className="m4-panel-head">
            <div>
              <h3>{boundaryDraft.title}</h3>
              <p className="m4-panel-desc">
                组首从本镜独立起拍、不读前镜尾段；组内镜头续接前镜（钉住续写）。应用前请逐镜核对，
                有冲突的镜头会列出原因且整批不写入。
              </p>
            </div>
            <button
              type="button"
              className="btn-secondary"
              disabled={busyKey !== null}
              onClick={() => setBoundaryDraft(null)}
            >
              取消
            </button>
          </div>

          {boundaryDraft.error && (
            <div className="m4-error-box" role="alert">
              {boundaryDraft.error}
            </div>
          )}

          {boundaryDraft.preview && (() => {
            const preview = boundaryDraft.preview as M4BoundaryResult;
            const changeByShot = new Map(
              boundaryDraft.changes.map((c) => [c.shot_id ?? '', c] as const),
            );
            const stale = Boolean(preview.base_revision_stale);
            const blocked = preview.conflicts.length > 0 || stale;
            return (
              <>
                <div className="m4-toolbar">
                  <span className="m4-badge ok">
                    将修改 {preview.applied_count} 镜边界
                    {preview.needs_refreeze.length > 0 ? ` · ${preview.needs_refreeze.length} 镜需重新冻结提示词` : ''}
                  </span>
                  {stale && (
                    <span className="m4-badge warn">镜头边界在编辑期间已被修改，请关闭后重新发起。</span>
                  )}
                </div>
                {preview.conflicts.length > 0 && (
                  <div className="m4-error-box" role="alert">
                    {preview.conflicts.map((c) => (
                      <div key={`${c.shot_id ?? ''}-${c.code}`}>{c.shot_code ?? ''}：{c.message}</div>
                    ))}
                  </div>
                )}
                <div className="m4-cand-list">
                  {preview.items.map((it) => {
                    const change = changeByShot.get(it.shot_id);
                    const keepsCurrent = change?.boundary === 'unchanged';
                    return (
                      <div
                        key={it.shot_id}
                        className="m4-footer-note"
                        data-testid={`m4-boundary-row-${it.shot_code}`}
                      >
                        <strong>{it.shot_code}</strong>
                        {' · '}
                        {CONTINUITY_LABELS[it.before.continuity_mode] ?? it.before.continuity_mode}
                        {' → '}
                        {keepsCurrent || !it.changed
                          ? '保持现状'
                          : <strong>{CONTINUITY_LABELS[it.after.continuity_mode] ?? it.after.continuity_mode}</strong>}
                        {describeGroup(it.after.group) ? ` · ${describeGroup(it.after.group)}` : ''}
                        {' · '}
                        {it.needs_refreeze
                          ? <span className="m4-badge warn">需重新冻结提示词</span>
                          : it.has_frozen_prompt ? '提示词保持冻结' : '尚未冻结提示词'}
                        {!keepsCurrent && it.changed && change && (
                          <button
                            type="button"
                            className="m4-link-btn"
                            style={{ marginLeft: 8 }}
                            disabled={busyKey !== null}
                            onClick={() => void handleDraftKeepCurrent(boundaryDraft.changes.indexOf(change))}
                          >
                            这镜保持现状
                          </button>
                        )}
                        {change?.reason ? <div>{change.reason}</div> : null}
                      </div>
                    );
                  })}
                </div>
                <div className="m4-footer-bar">
                  <div className="m4-toolbar">
                    <button
                      type="button"
                      className="btn-secondary"
                      disabled={busyKey !== null}
                      onClick={() => setBoundaryDraft(null)}
                    >
                      取消
                    </button>
                    <button
                      type="button"
                      className="btn-primary"
                      disabled={busyKey !== null || blocked || preview.applied_count === 0}
                      onClick={() => void handleApplyGrouping()}
                    >
                      {busyKey === 'group-apply'
                        ? '应用中...'
                        : preview.applied_count === 0
                          ? '已经是这个分组，无需应用'
                          : `应用分组（修改 ${preview.applied_count} 镜）`}
                    </button>
                  </div>
                </div>
              </>
            );
          })()}
        </div>
      )}

      {loading && !state ? (
        <div className="m4-empty-box">正在加载四阶排片与分镜工作台...</div>
      ) : (
        (state?.episodes ?? []).map((ep) => (
          <details key={ep.id} open className="m4-ep-card">
            <summary className="m4-ep-head">
              <strong>
                {ep.episode_code}：{ep.title || '未命名分集'}（{ep.shots.length} 镜 · {ep.planned_total_seconds}s）
              </strong>
              <span className="m4-toolbar">
                <button
                  type="button"
                  className="btn-secondary"
                  disabled={busyKey !== null || ep.shots.length === 0}
                  onClick={(e) => {
                    e.preventDefault();
                    selectShotIdsForSchedule(ep.shots.map((s) => s.id));
                  }}
                >
                  勾选本集镜次
                </button>
                <button
                  type="button"
                  className="btn-secondary"
                  disabled={busyKey !== null || hasActiveRun || ep.shots.length < 2 ||
                    ep.shots.every((s, index) => s.continuity_mode === (index === 0 ? 'cut' : 'last_frame'))}
                  onClick={(e) => {
                    e.preventDefault();
                    void handleBatchContinuity(ep.shots, 'last_frame');
                  }}
                >
                  整集钉住续写
                </button>
                <button
                  type="button"
                  className="btn-secondary"
                  disabled={busyKey !== null || hasActiveRun || ep.shots.every((s) => s.continuity_mode === 'cut')}
                  onClick={(e) => {
                    e.preventDefault();
                    void handleBatchContinuity(ep.shots, 'cut');
                  }}
                >
                  整集独立起拍
                </button>
                <label
                  className="m4-footer-note"
                  title="每隔多少镜从本镜独立起拍一次；组内镜头续接前镜（钉住续写）。集首天然是组首。"
                  onClick={(e) => e.preventDefault()}
                >
                  每组
                  <select
                    className="m4-input"
                    style={{ width: 76 }}
                    aria-label="每组镜头数"
                    disabled={busyKey !== null}
                    value={groupSize}
                    onChange={(e) => setGroupSize(Number(e.target.value))}
                  >
                    {[2, 3, 4, 5, 6].map((n) => (
                      <option key={n} value={n}>{n} 镜</option>
                    ))}
                  </select>
                </label>
                <button
                  type="button"
                  className="btn-secondary"
                  disabled={busyKey !== null || hasActiveRun || ep.shots.length < 3}
                  onClick={(e) => {
                    e.preventDefault();
                    void handleSuggestGrouping(ep.id, `${ep.episode_code} 按连续表演分组`);
                  }}
                >
                  按连续表演分组
                </button>
              </span>
            </summary>

            {ep.shots.map((sh, shotIndex) => {
              const lj = sh.latest_job;
              const frozenExecution = (activeRun?.jobs.find((job) => job.shot_id === sh.id) ?? lj)?.execution;
              const displayedMode = hasActiveRun ? frozenExecution?.generation_mode : sh.resolved_generation_mode;
              const currentText = promptTextForShot(sh);
              const editingPrompt = sh.draft_prompt ?? sh.active_prompt;
              const preview = promptPreview?.shotId === sh.id && promptPreview.source === currentText
                ? promptPreview.result : null;
              const savedText = editingPrompt?.prompt_text ?? '';
              const hasUnsavedText = draftTexts[sh.id] !== undefined && currentText !== savedText;
              const alignment = preview?.reference_alignment ?? sh.prompt_reference_alignment;
              const unreferencedAssetIds = new Set(
                (alignment?.unreferenced_bindings ?? [])
                  .map((u) => u.asset_version_id)
                  .filter((id): id is string => Boolean(id)),
              );
              const boundAssetIds = new Set(sh.reference_manifest.map((m) => m.asset_version_id));
              const quickBindAssets =
                alignment?.status === 'mismatch' && alignment.unresolved_labels.length > 0
                  ? quickBindCandidatesForUnresolved(alignment.unresolved_labels, promotedAssets, boundAssetIds)
                  : [];
              const frozenText = sh.frozen_prompt?.prompt_text ?? '';
              const hasUnfrozenEdits = currentText !== frozenText;
              const isRetake = lj !== null;
              const isShotSelected = scopeKind === 'shot' && validSelectedShotIdSet.has(sh.id);
              const stage1Prompt = sh.stage1_source_prompt ?? '';
              const canRestoreStage1 = Boolean(stage1Prompt && currentText.trim() !== stage1Prompt.trim());
              return (
                <div key={sh.id} className={`m4-mat-card ${isShotSelected ? 'selected' : ''}`}>
                  <div className="m4-ep-head">
                    <div className="m4-req-title-row">
                      <input
                        type="checkbox"
                        checked={isShotSelected}
                        disabled={busyKey !== null}
                        aria-label={`勾选拍摄镜头 ${sh.shot_code}`}
                        onChange={(e) => toggleShotSelection(sh.id, e.target.checked)}
                      />
                      <div>
                        <strong>
                          {sh.shot_code} · 时长 {sh.target_seconds}s（只读锁定） · 版本 v{sh.revision}
                        </strong>
                        <div className="m4-footer-note">{sh.summary}</div>
                        {(() => {
                          const groupLine = describeGroup(sh.continuity_group);
                          return groupLine ? (
                            <div className="m4-footer-note" data-testid={`m4-group-${sh.shot_code}`}>
                              {groupLine}
                              {sh.continuity_group?.reads_tail
                                ? '。建议描述接下来的动作。钉住只保留上镜尾段，新画面仍可能突然换景别，请回看接缝。'
                                : ''}
                            </div>
                          ) : null;
                        })()}
                      </div>
                    </div>
                    <div className="m4-toolbar">
                      <span className={`m4-badge ${sh.prompt_valid_for_run ? 'ok' : 'warn'}`}>
                        {sh.prompt_valid_for_run
                          ? `H3 已冻结${hasUnfrozenEdits ? ' · 有未冻结的改动' : ''}`
                          : sh.prompt_invalid_reason === 'M4_NARRATOR_CONTRACT_REQUIRED'
                            ? '待重新冻结（旁白缺少画外音合同句）'
                            : `待冻结（${sh.prompt_invalid_reason ?? '未冻结'}）`}
                      </span>
                      {lj && (
                        <span className={`m4-badge ${lj.status === 'PASSED' ? 'ok' : lj.status === 'FAILED' ? 'warn' : 'busy'}`}>
                          最近任务：{lj.status}
                          {typeof lj.elapsed_seconds === 'number'
                            ? ` · 耗时 ${formatElapsedSeconds(lj.elapsed_seconds)}`
                            : ''}
                        </span>
                      )}
                    </div>
                  </div>

                  <div className="m4-toolbar">
                    <span className="m4-footer-note">
                      Ref2VA 标签：
                      {sh.reference_manifest.map((m) => `${m.h3_label}=${m.role_label}`).join(' · ') || '无'}
                    </span>
                    <label>
                      画幅：
                      <select
                        className="m4-input"
                        style={{ width: 110 }}
                        disabled={busyKey !== null}
                        value={sh.aspect_ratio}
                        onChange={(e) => void handleOptionChange(sh.id, { aspect_ratio: e.target.value })}
                      >
                        <option value="16:9">16:9 横屏</option>
                        <option value="9:16">9:16 竖屏</option>
                      </select>
                    </label>
                    <label>
                      衔接：
                      <select
                        className="m4-input"
                        style={{ width: 156 }}
                        aria-label={`${sh.shot_code} 镜间衔接`}
                        disabled={busyKey !== null || hasActiveRun || shotIndex === 0}
                        value={shotIndex === 0 ? 'cut' : sh.continuity_mode}
                        onChange={(e) => void handleOptionChange(sh.id, { continuity_mode: e.target.value })}
                      >
                        <option value="cut">{shotIndex === 0 ? '首镜 · 独立起拍' : '独立起拍（CUT）'}</option>
                        <option value="last_frame">钉住续写</option>
                        <option value="same_scene_cut">保留同场参考</option>
                      </select>
                    </label>
                    {shotIndex > 0 && sh.continuity_mode === 'same_scene_cut' && (
                      <>
                        <label title="保留哪一镜的定场图作为场景参考；默认是相邻的前一镜。">
                          定场镜：
                          <select
                            className="m4-input"
                            style={{ width: 120 }}
                            aria-label={`${sh.shot_code} 同场定场镜`}
                            disabled={busyKey !== null || hasActiveRun}
                            value={sh.anchor_shot_id ?? ''}
                            onChange={(e) => void handleOptionChange(sh.id, {
                              continuity_mode: 'same_scene_cut',
                              anchor_shot_id: e.target.value,
                            })}
                          >
                            <option value="">相邻前镜</option>
                            {ep.shots.slice(0, shotIndex).map((prev) => (
                              <option key={prev.id} value={prev.id}>{prev.shot_code}</option>
                            ))}
                          </select>
                        </label>
                        <label title="同时把前一镜的尾段视频作为参考送入 H3。">
                          <input
                            type="checkbox"
                            aria-label={`${sh.shot_code} 并引用前镜尾段视频`}
                            disabled={busyKey !== null || hasActiveRun}
                            checked={Boolean(sh.carry_prev_tail)}
                            onChange={(e) => void handleOptionChange(sh.id, {
                              continuity_mode: 'same_scene_cut',
                              carry_prev_tail: e.target.checked,
                            })}
                          />
                          并引用前镜尾段视频
                        </label>
                      </>
                    )}
                    {sh.next_first_frame_source?.has_next_shot && (
                      <label>
                        尾帧：
                        <select
                          className="m4-input"
                          aria-label={`${sh.shot_code} 尾帧衔接`}
                          style={{ width: 180 }}
                          disabled={busyKey !== null || hasActiveRun}
                          value={sh.tail_continuity_mode || 'auto'}
                          onChange={(e) =>
                            void handleOptionChange(sh.id, {
                              tail_continuity_mode: e.target.value as 'auto' | 'next_first_frame' | 'off',
                            })
                          }
                        >
                          <option value="auto">
                            {sh.next_first_frame_source.available
                              ? `自动（FL2VA 接 ${sh.next_first_frame_source.shot_code} 首帧）`
                              : '自动（后镜未出片）'}
                          </option>
                          <option value="next_first_frame">
                            接续 {sh.next_first_frame_source.shot_code} 首帧
                            {sh.next_first_frame_source.available ? '' : '（待出片）'}
                          </option>
                          <option value="off">仅用手动尾帧图</option>
                        </select>
                      </label>
                    )}
                    <label>
                      模式：
                      <select
                        className="m4-input"
                        aria-label={`${sh.shot_code} 生成模式`}
                        style={{ width: 145 }}
                        disabled={busyKey !== null || hasActiveRun}
                        value={hasActiveRun ? displayedMode ?? 'auto' : sh.generation_mode_override || 'auto'}
                        onChange={(e) =>
                          void handleOptionChange(sh.id, {
                            generation_mode_override: e.target.value as 'auto' | 'Ref2VA' | 'I2VA' | 'L2VA' | 'FL2VA',
                          })
                        }
                      >
                        <option value="auto">
                          自动（{sh.resolved_generation_mode === 'I2VA' ? 'I2VA 首帧' : sh.resolved_generation_mode === 'L2VA' ? 'L2VA 尾帧' : sh.resolved_generation_mode === 'FL2VA' ? 'FL2VA 首尾帧' : 'Ref2VA'}）
                        </option>
                        <option value="Ref2VA">Ref2VA 多参考</option>
                        <option value="I2VA">I2VA 单首帧</option>
                        <option value="L2VA">L2VA 尾帧</option>
                        <option value="FL2VA">FL2VA 首尾帧</option>
                      </select>
                    </label>
                    <MotionLoraPresetPanel label={`${sh.shot_code} Motion LoRA`}
                      disabled={busyKey !== null || hasActiveRun}
                      value={hasActiveRun ? frozenExecution?.motion_lora_preset ?? 'auto' : sh.motion_lora_preset ?? 'auto'}
                      onChange={(preset) => void handleOptionChange(sh.id, { motion_lora_preset: preset })}
                      resolution={hasActiveRun ? frozenExecution?.motion_lora_resolution : sh.motion_lora_resolution} />
                    <span
                      className={`m4-badge ${sh.mode_resolution?.blocked_code ? 'warn' : 'ok'}`}
                      title={sh.mode_resolution?.reason || ''}
                    >
                      {displayedMode === 'I2VA'
                        ? 'I2VA 首帧'
                        : displayedMode === 'L2VA'
                          ? 'L2VA 尾帧'
                          : displayedMode === 'FL2VA'
                            ? 'FL2VA 首尾帧'
                            : 'Ref2VA'}
                    </span>
                    {hasActiveRun ? (
                      <span className="m4-badge" title="读取本批次不可变执行快照">
                        本次执行：{frozenExecution?.generation_mode ?? '待回读'} · {frozenExecution?.variant_id ?? '待回读'} · {frozenExecution?.accelerator_id ?? '待回读'}
                      </span>
                    ) : (
                      <span className="m4-badge" title="本镜待提交权重与采样">
                        待提交：{sh.effective_variant_id ?? variantId} · {sh.effective_accelerator_id ?? acceleratorId}
                      </span>
                    )}
                  </div>
                  {!hasActiveRun && sh.mode_resolution?.reason && (
                    <div className="m4-footer-note" style={{ marginTop: 4 }}>
                      {sh.mode_resolution.source === 'explicit' ? '手动指定：' : '自动判定：'}
                      {sh.mode_resolution.reason}
                    </div>
                  )}
                  {!hasActiveRun && displayedMode === 'Ref2VA' && sh.opening_guide && (() => {
                    // 开场图用途由服务端按实际图序解析：生效、被压住、多张冲突各给一句话，不在这里另判。
                    const guide = sh.opening_guide;
                    const guideLabel = guide.h3_label ?? guide.first_frame_candidates?.[0]?.h3_label ?? '已标记的首帧图';
                    if (guide.slot != null && !guide.conflict) {
                      return (
                        <span
                          className="m4-badge ok"
                          style={{ marginTop: 4, display: 'inline-block' }}
                          title="这张图作为第 0 帧引导：成片从它起画，同时仍留在原图片位作为参考。"
                        >
                          第 0 帧引导：{guideLabel} · 不读上一镜尾段
                        </span>
                      );
                    }
                    if (guide.suppressed_reason === 'latent_hold') {
                      return (
                        <div
                          className="m4-blocker-box"
                          role="alertdialog"
                          style={{ marginTop: 4 }}
                          data-testid={`m4-guide-conflict-${sh.shot_code}`}
                        >
                          <div>
                            {guideLabel} 被标记为首帧，但本镜以钉住续写接拍：第 0 帧引导与钉住尾段互斥，这张图现在只作为普通参考。
                          </div>
                          <div className="m4-toolbar">
                            <button
                              type="button"
                              className="btn-primary"
                              disabled={busyKey !== null}
                              onClick={() => void handleGuideResolve(sh, 'independent')}
                            >
                              改为独立起拍，用这张图引导第 0 帧
                            </button>
                            <button
                              type="button"
                              className="btn-secondary"
                              disabled={busyKey !== null}
                              onClick={() => void handleGuideResolve(sh, 'reference')}
                            >
                              改回普通参考
                            </button>
                          </div>
                        </div>
                      );
                    }
                    if (guide.conflict) {
                      return (
                        <div
                          className="m4-badge warn"
                          style={{ marginTop: 4, display: 'inline-block' }}
                          role="alert"
                        >
                          {guide.conflict.message}
                        </div>
                      );
                    }
                    return null;
                  })()}
                  {!hasActiveRun && displayedMode === 'FL2VA' && !sh.mode_resolution?.blocked_code && (
                    <div className="m4-footer-note" style={{ marginTop: 4 }}>
                      FL2VA 帧源：首帧 = {sh.mode_resolution?.uses_continuity_first_frame ? '上一镜尾帧' : '绑定首帧图'}
                      {' · '}
                      尾帧 ={' '}
                      {sh.mode_resolution?.uses_continuity_last_frame
                        ? `后一镜 ${sh.next_first_frame_source?.shot_code ?? ''} 首帧`
                        : '手动绑定尾帧图'}
                    </div>
                  )}
                  {!hasActiveRun &&
                    sh.tail_continuity_mode === 'next_first_frame' &&
                    sh.next_first_frame_source &&
                    !sh.next_first_frame_source.available &&
                    !sh.mode_resolution?.blocked_message &&
                    sh.next_first_frame_source.message && (
                      <div className="m4-badge warn" style={{ marginTop: 4, display: 'inline-block' }}>
                        {sh.next_first_frame_source.message}
                      </div>
                    )}
                  {secondPassMode !== 'off' && sh.second_pass_supported === false && (
                    <div className="m4-footer-note" style={{ marginTop: 4 }}>
                      二次精修仅支持 Ref2VA 模式，本镜（{sh.resolved_generation_mode}）未应用二次精修（不影响其他镜头）。
                    </div>
                  )}
                  {(sh.mode_resolution?.warning || sh.mode_resolution?.blocked_message) && (
                    <div className="m4-badge warn" style={{ marginTop: 4, display: 'inline-block' }}>
                      {sh.mode_resolution.blocked_message || sh.mode_resolution.warning}
                    </div>
                  )}

                  <div className="m4-shot-ref-panel" aria-label={`${sh.shot_code} 参考素材管理`}>
                    {(() => {
                      const userVideoRefs = realBoundRefs(sh).filter((m) => m.use_as === 'video');
                      const continuityVideoCount = sh.reference_manifest.filter(
                        (m) => m.use_as === 'video' && isVirtualContinuityRef(m),
                      ).length;
                      const totalVideoRefs = userVideoRefs.length + continuityVideoCount;
                      return (
                        <div className="m4-toolbar">
                          <strong>
                            视频参考 {totalVideoRefs}/{videoSlotLimit}
                            {continuityVideoCount > 0 ? `（含连续性尾段 ${continuityVideoCount}）` : ''}
                          </strong>
                          <span className="m4-footer-note">
                            单条 2–15 秒；默认静音，只有「保留原声」的片段才把原声送入 H3。
                          </span>
                        </div>
                      );
                    })()}
                    <div className="m4-bound-preview" aria-label={`${sh.shot_code} 参考素材核对`}>
                      {sh.reference_manifest.length === 0 ? (
                        <span className="m4-badge warn">缺少参考素材（Ref2VA 必填，请在此绑定或上传）</span>
                      ) : (
                        sh.reference_manifest.map((m) => {
                          const isVirtualContinuity = isVirtualContinuityRef(m);
                          const replaceCandidates = promotedAssets.filter(
                            (a) =>
                              a.id !== m.asset_version_id
                              && !sh.reference_manifest.some((other) => other.asset_version_id === a.id),
                          );
                          const isUnusedRef = unreferencedAssetIds.has(m.asset_version_id);
                          const openingFrame = displayedMode === 'Ref2VA'
                            && sh.opening_guide?.asset_version_id === m.asset_version_id
                            && sh.opening_guide?.slot != null
                            ? state?.options.frames?.find((frame) =>
                              frame.aspect_ratio === sh.aspect_ratio && frame.scale === resolutionScale)
                            : undefined;
                          const clipAsset = m.use_as === 'video' && !isVirtualContinuity
                            ? promotedAssets.find((a) => a.id === m.asset_version_id) ?? null
                            : null;
                          return (
                            <span
                              key={`${sh.id}-${m.asset_version_id}`}
                              className={`m4-badge ${isUnusedRef ? 'warn' : 'ok'} m4-ref-chip`}
                            >
                              {m.use_as === 'image' && m.media_url && (
                                <ImagePreview
                                  thumbnail={m.media_url}
                                  original={m.media_url}
                                  label={`${sh.shot_code} ${m.h3_label} ${m.role_label}`}
                                  buttonClassName={openingFrame ? 'shot-opening-preview' : 'm4-thumb-btn'}
                                  openingFrame={openingFrame}
                                  imgClassName="m4-thumb-sm"
                                />
                              )}
                              <span>
                                {m.h3_label} = {m.role_label}
                                {openingFrame && <small> · 首帧中心裁切 {openingFrame.width}×{openingFrame.height} · 点击看原图</small>}
                                {isUnusedRef ? '（提示词未引用）' : ''}
                                {m.use_as === 'video' && !isVirtualContinuity && (
                                  <>
                                    {' · '}
                                    {m.soundtrack
                                      ? `原声已送入 H3（${m.audio_label ?? '音频参考'}）`
                                      : m.has_audio === false
                                        ? '静音（仅参考画面）'
                                        : '仅参考画面（原声未送入 H3）'}
                                    {typeof m.duration_s === 'number' ? ` · ${m.duration_s.toFixed(2)} 秒` : ''}
                                  </>
                                )}
                              </span>
                              {m.use_as === 'video' && m.media_url && <video controls preload="metadata" src={m.media_url}
                                style={{ width: 160, maxWidth: '100%' }} aria-label={`${sh.shot_code} ${m.h3_label} 视频预览`} />}
                              {m.use_as === 'audio' && m.media_url && <audio controls preload="none" src={m.media_url}
                                aria-label={`${sh.shot_code} ${m.h3_label} 音频预览`} />}
                              {m.use_as === 'video' && !isVirtualContinuity && <select
                                className="m4-input m4-ref-replace-select" aria-label={`${sh.shot_code} ${m.h3_label} 视频用途`}
                                title="仅作素材用途标注；H3 会整体参考原视频画面与运动，无法硬隔离动作、运镜或主体外观。"
                                disabled={busyKey !== null} value={m.reference_purpose || ''}
                                onChange={(event) => void handleVideoPurpose(sh, m.asset_version_id, event.target.value)}>
                                <option value="">用途标注：通用整帧参考</option>
                                <option value="motion_reference">标注：动作与步态（整帧参考）</option>
                                <option value="camera_reference">标注：运镜与节奏（整帧参考）</option>
                                <option value="group_motion_reference">标注：群体运动（整帧参考）</option>
                              </select>}
                              {m.use_as === 'image' && !isVirtualContinuity && (
                                <select
                                  className="m4-input m4-ref-replace-select"
                                  aria-label={`${sh.shot_code} ${m.role_label} 关键帧角色`}
                                  style={{ width: 92 }}
                                  disabled={busyKey !== null}
                                  value={(sh.frame_roles || {})[m.asset_version_id] || ''}
                                  onChange={(e) => {
                                    const nextRoles: Record<string, 'first_frame' | 'last_frame' | null> = {
                                      ...(sh.frame_roles || {}),
                                    };
                                    const val = e.target.value;
                                    if (val === 'first_frame' || val === 'last_frame') {
                                      for (const other of Object.keys(nextRoles)) {
                                        if (nextRoles[other] === val) delete nextRoles[other];
                                      }
                                      nextRoles[m.asset_version_id] = val;
                                    } else {
                                      delete nextRoles[m.asset_version_id];
                                    }
                                    void handleOptionChange(sh.id, { frame_roles: nextRoles });
                                  }}
                                >
                                  <option value="">普通参考</option>
                                  <option value="first_frame">首帧</option>
                                  <option value="last_frame">尾帧</option>
                                </select>
                              )}
                              {!isVirtualContinuity && replaceCandidates.length > 0 && (
                                <select
                                  className="m4-input m4-ref-replace-select"
                                  aria-label={`替换 ${sh.shot_code} 参考 ${m.role_label}`}
                                  value=""
                                  disabled={busyKey !== null}
                                  onChange={(e) => {
                                    if (e.target.value) {
                                      void handleReplaceRefOnShot(sh, m.asset_version_id, e.target.value);
                                    }
                                  }}
                                >
                                  <option value="">替换…</option>
                                  {replaceCandidates.map((a) => (
                                    <option key={a.id} value={a.id}>
                                      [{SHOT_ASSET_FAMILY_LABELS[a.family] ?? a.family}] {a.entity_name} ({a.filename})
                                    </option>
                                  ))}
                                </select>
                              )}
                              {!isVirtualContinuity && (
                                <label
                                  className="m4-link-btn m4-file-btn"
                                  title="上传本地文件替换该参考素材"
                                >
                                  {m.use_as === 'video' ? '替换视频' : m.use_as === 'audio' ? '替换音频' : '换图'}
                                  <input
                                    type="file"
                                    accept="image/*,audio/*,video/*"
                                    aria-label={`上传替换 ${sh.shot_code} 参考 ${m.role_label}`}
                                    hidden
                                    disabled={busyKey !== null}
                                    onChange={(e) => {
                                      void handleUploadAndBindForShot(sh, e.target.files?.[0] ?? null, m.asset_version_id);
                                      e.target.value = '';
                                    }}
                                  />
                                </label>
                              )}
                              {clipAsset && (
                                <button
                                  type="button"
                                  className="m4-link-btn"
                                  disabled={busyKey !== null}
                                  aria-label={`裁剪或静音 ${sh.shot_code} ${m.h3_label}`}
                                  onClick={() => setClipTarget({ shotId: sh.id, asset: clipAsset })}
                                >
                                  裁剪/静音
                                </button>
                              )}
                              {m.use_as === 'video' && !isVirtualContinuity && (() => {
                                const userVideos = realBoundRefs(sh).filter((v) => v.use_as === 'video');
                                if (userVideos.length < 2) return null;
                                const vIdx = userVideos.findIndex((v) => v.asset_version_id === m.asset_version_id);
                                return (
                                  <>
                                    <button
                                      type="button"
                                      className="m4-link-btn"
                                      disabled={busyKey !== null || vIdx <= 0}
                                      aria-label={`上移 ${sh.shot_code} ${m.h3_label}`}
                                      onClick={() => void handleMoveVideoRef(sh, m.asset_version_id, -1)}
                                    >
                                      上移
                                    </button>
                                    <button
                                      type="button"
                                      className="m4-link-btn"
                                      disabled={busyKey !== null || vIdx < 0 || vIdx >= userVideos.length - 1}
                                      aria-label={`下移 ${sh.shot_code} ${m.h3_label}`}
                                      onClick={() => void handleMoveVideoRef(sh, m.asset_version_id, 1)}
                                    >
                                      下移
                                    </button>
                                  </>
                                );
                              })()}
                              {!isVirtualContinuity && (
                                <button
                                  type="button"
                                  className="m4-chip-x"
                                  disabled={busyKey !== null}
                                  aria-label={`移除 ${sh.shot_code} 参考 ${m.role_label}`}
                                  onClick={() => void handleRemoveRefFromShot(sh, m.asset_version_id)}
                                >
                                  ×
                                </button>
                              )}
                            </span>
                          );
                        })
                      )}
                    </div>
                    <div className="m4-toolbar">
                      <select
                        className="m4-input"
                        style={{ maxWidth: 240 }}
                        aria-label={`为 ${sh.shot_code} 绑定已有主素材`}
                        value=""
                        disabled={busyKey !== null || promotedAssets.length === 0}
                        onChange={(e) => {
                          if (e.target.value) void handleBindPromotedAssetToShot(sh, e.target.value);
                        }}
                      >
                        <option value="">
                          {promotedAssets.length === 0 ? '暂无已晋升主素材可绑定' : '＋ 绑定已有主素材…'}
                        </option>
                        {promotedAssets
                          .filter((a) => !sh.reference_manifest.some((m) => m.asset_version_id === a.id))
                          .map((a) => (
                            <option key={a.id} value={a.id}>
                              [{SHOT_ASSET_FAMILY_LABELS[a.family] ?? a.family}] {a.entity_name} ({a.filename})
                            </option>
                          ))}
                      </select>
                      <label className="btn-secondary m4-file-btn">
                        上传参考素材
                        <input
                          type="file"
                          accept="image/*,audio/*,video/*"
                          aria-label={`为 ${sh.shot_code} 上传参考素材`}
                          hidden
                          disabled={busyKey !== null}
                          onChange={(e) => {
                            void handleUploadAndBindForShot(sh, e.target.files?.[0] ?? null);
                            e.target.value = '';
                          }}
                        />
                      </label>
                      <button
                        type="button"
                        className="btn-secondary"
                        disabled={busyKey !== null}
                        onClick={() => setCenterPickerShot(sh)}
                      >
                        从素材中心导入
                      </button>
                      {sh.continuity_group?.is_group_start !== false && (
                        <OpeningWorkshopLink
                          className="btn-secondary"
                          context={{ shot: '四阶 · ' + sh.shot_code, action: sh.summary, blocking: sh.blocking_anchor,
                            ...state?.options.frames?.find(f => f.aspect_ratio === sh.aspect_ratio && f.scale === resolutionScale),
                            references: sh.reference_manifest.filter(m => m.use_as === 'image' && !isVirtualContinuityRef(m))
                              .map(m => {
                                const a = promotedAssets.find(a => a.id === m.asset_version_id);
                                return { label: m.entity_name || a?.entity_name || m.h3_label,
                                  filename: a?.filename || m.h3_label, role: sh.opening_guide?.asset_version_id === m.asset_version_id ? 'composition' : a?.family || m.family || m.role_label,
                                  media_url: m.media_url || a?.media_url || '', sha256: m.sha256,
                                  version_id: a?.sha256 === m.sha256 ? a.library_version_id : null,
                                  width: a?.width, height: a?.height };
                              }) }}
                          data-testid={`m4-make-opening-${sh.shot_code}`}
                          title="组首需要目标机位的开场画面时：到素材中心的图片工坊制作并晋升，再回到这里「从素材中心导入」，把它的开场用途设为「首帧」。固定机位优先直接用已有的定妆图或场景图，不必再生图；续接前镜的镜头不能同时用第 0 帧引导。多图参考生图时，把空的场景机位图放第 1 位定构图、定妆照放第 2 位只提供脸；拿定妆照当主体参考会出特写，锚不住站位与持物。"
                        >
                          去素材中心制作开场图
                        </OpeningWorkshopLink>
                      )}
                    </div>
                    <div className="m4-toolbar">
                      <label className="btn-secondary m4-file-btn">
                        上传视频参考
                        <input
                          type="file"
                          accept="video/*"
                          aria-label={`为 ${sh.shot_code} 上传视频参考`}
                          hidden
                          disabled={busyKey !== null}
                          onChange={(e) => {
                            void handleUploadAndBindForShot(sh, e.target.files?.[0] ?? null);
                            e.target.value = '';
                          }}
                        />
                      </label>
                      <button
                        type="button"
                        className="btn-secondary"
                        disabled={busyKey !== null}
                        onClick={() => setVideoCenterPickerShot(sh)}
                      >
                        从素材中心选视频
                      </button>
                      <select
                        className="m4-input"
                        style={{ maxWidth: 260 }}
                        aria-label={`复用已生成镜头作为 ${sh.shot_code} 的视频参考`}
                        value=""
                        disabled={busyKey !== null || passedJobsForReuse.length === 0}
                        onChange={(e) => {
                          if (e.target.value) void handleAdoptGeneratedShotAsReference(sh, e.target.value);
                        }}
                      >
                        <option value="">
                          {passedJobsForReuse.length === 0 ? '暂无已通过成片可复用' : '复用已生成镜头…'}
                        </option>
                        {passedJobsForReuse.map((job) => (
                          <option key={job.id} value={job.id}>
                            {shotCodeById.get(job.shot_id) ?? job.shot_id.slice(0, 8)} ·{' '}
                            {job.measured_duration_s !== null ? `${Number(job.measured_duration_s).toFixed(1)} 秒` : '成片'}
                          </option>
                        ))}
                      </select>
                    </div>
                  </div>

                  {alignment && alignment.status !== 'empty' && (
                    <div
                      className={
                        alignment.status === 'mismatch'
                          ? 'm4-error-box'
                          : alignment.status === 'partial'
                            ? 'm4-blocker-box'
                            : 'm4-footer-note'
                      }
                      role="status"
                      aria-label={`${sh.shot_code} 提示词与素材关联核对`}
                    >
                      {alignment.status === 'mismatch' && (
                        <>
                          <div>
                            <strong>提示词与素材未匹配：</strong>
                            {alignment.unresolved_labels.length > 0
                              ? `提示词引用了未绑定标签 ${alignment.unresolved_labels.join('、')}`
                              : ''}
                            {alignment.unresolved_labels.length > 0 && alignment.slot_mismatches.length > 0 ? '；' : ''}
                            {alignment.slot_mismatches.map((m) => m.message).join('；')}
                          </div>
                          {quickBindAssets.length > 0 && (
                            <div className="m4-toolbar">
                              <span>快捷补绑已有主素材：</span>
                              {quickBindAssets.slice(0, 4).map((asset) => (
                                <button
                                  key={asset.id}
                                  type="button"
                                  className="btn-secondary"
                                  disabled={busyKey !== null}
                                  onClick={() => void handleBindPromotedAssetToShot(sh, asset.id)}
                                >
                                  绑定[{SHOT_ASSET_FAMILY_LABELS[asset.family] ?? asset.family}] {asset.entity_name}
                                </button>
                              ))}
                            </div>
                          )}
                        </>
                      )}
                      {alignment.status === 'partial' && (
                        <div>
                          <strong>素材关联提示：</strong>
                          {alignment.matched.length > 0
                            ? `已匹配 ${alignment.matched.map((m) => `${m.label}→${m.role_label || m.entity_name || m.h3_label}`).join('、')}；`
                            : '提示词暂未显式写参考标签；'}
                          本镜另绑定了未在提示词中引用的素材：
                          {alignment.unreferenced_bindings
                            .map((u) => `${u.h3_label}=${u.role_label || u.entity_name || ''}`)
                            .join('、')}
                          （若不需要可点击上方对应素材的 × 移除）。
                        </div>
                      )}
                      {alignment.status === 'aligned' && alignment.matched.length > 0 && (
                        <div>
                          提示词与素材已对齐：
                          {alignment.matched
                            .map((m) => `${m.label} → ${m.role_label || m.entity_name || m.h3_label}${m.image_slot ? `（图${m.image_slot}）` : ''}`)
                            .join(' · ')}
                        </div>
                      )}
                      {hasUnsavedText && (
                        <div className="m4-footer-note">提示词有未保存修改，保存草稿或冻结后将按最新文本更新核对结果。</div>
                      )}
                    </div>
                  )}

                  <div className="m4-ep-head">
                    <span className="m4-footer-note">
                      {stage1Prompt
                        ? sh.stage1_prompt_origin === 'source_prompt'
                          ? 'H3 提示词（已透传①阶段原文，可直接在此补充或修改）'
                          : 'H3 提示词（已透传①阶段分镜正文，可在此补充为完整 H3 提示词或修改）'
                        : 'H3 提示词（手工填写提交给 MiniMax-H3 的原文提示词）'}
                    </span>
                    {canRestoreStage1 && (
                      <button
                        type="button"
                        className="m4-link-btn"
                        disabled={busyKey !== null || bulkBusy}
                        onClick={() => {
                          if (promptPreview?.shotId === sh.id) setPromptPreview(null);
                          setDraftTexts((prev) => ({ ...prev, [sh.id]: stage1Prompt }));
                        }}
                      >
                        还原①阶段原文
                      </button>
                    )}
                  </div>

                  <textarea
                    ref={(el) => {
                      promptTextareaRefs.current[sh.id] = el;
                    }}
                    className="m4-textarea"
                    placeholder={
                      stage1Prompt
                        ? '已自动透传①阶段内容，可在此补充或修改；空白时请填写这一镜提交给 MiniMax-H3 的原文提示词'
                        : '填写这一镜提交给 MiniMax-H3 的原文提示词'
                    }
                    value={currentText}
                    disabled={busyKey !== null || bulkBusy}
                    onChange={(e) => {
                      if (promptPreview?.shotId === sh.id) setPromptPreview(null);
                      setDraftTexts((prev) => ({ ...prev, [sh.id]: e.target.value }));
                    }}
                  />

                  {preview && (
                    <label>
                      {preview.tier === 'A' ? '格式微修草稿' : '补缺建议草稿'}
                      <textarea className="m4-textarea" value={preview.prompt_text} readOnly />
                    </label>
                  )}
                  {(preview?.warnings ?? editingPrompt?.warnings ?? []).length > 0 && (
                    <div className="m4-footer-note">
                      格式参考建议（不阻塞提交）：
                      {(preview?.warnings ?? editingPrompt?.warnings ?? []).map((w) => w.message).join('；')}
                    </div>
                  )}

                  <div className="m4-toolbar">
                    <button
                      type="button"
                      className="btn-secondary"
                      disabled={busyKey !== null}
                      onClick={() => void handleSaveDraft(sh)}
                    >
                      {preview ? '确认并保存草稿' : '保存草稿'}
                    </button>
                    <button
                      type="button"
                      className="btn-secondary"
                      disabled={busyKey !== null || bulkBusy || !currentText.trim()}
                      onClick={() => preview ? setPromptPreview(null) : void handlePromptPreview(sh)}
                    >
                      {preview ? '取消预览' : '格式微修'}
                    </button>
                    <button
                      type="button"
                      className="btn-primary"
                      disabled={busyKey !== null || preview !== null}
                      onClick={() => void handleFreezePrompt(sh)}
                    >
                      冻结当前提示词
                    </button>
                    {sh.prompt_valid_for_run && (
                      <button
                        type="button"
                        className="btn-secondary"
                        disabled={busyKey !== null || hasActiveRun}
                        title={hasActiveRun ? '已有进行中的排片，待本批结束后可单独重拍' : undefined}
                        onClick={() => {
                          if (isRetake || hasUnfrozenEdits) {
                            setRetakeConfirmShotId(sh.id);
                          } else {
                            void handleRetakeShot(sh);
                          }
                        }}
                      >
                        单镜开拍 / 重拍
                      </button>
                    )}
                    {lj?.status === 'NEEDS_REVIEW' && (
                      <>
                        <button
                          type="button"
                          className="btn-secondary"
                          disabled={busyKey !== null}
                          onClick={() => void handleReconcileJob(lj.id, 'requeue')}
                        >
                          人工对账重排
                        </button>
                        <button
                          type="button"
                          className="btn-secondary"
                          disabled={busyKey !== null}
                          onClick={() => void handleReconcileJob(lj.id, 'mark_failed')}
                        >
                          确认失败
                        </button>
                      </>
                    )}
                  </div>

                  {!hasActiveRun && retakeConfirmShotId === sh.id && (
                    <div className="m4-blocker-box" role="alertdialog" aria-label={`重拍 ${sh.shot_code} 提示词确认`}>
                      <div>
                        {hasUnfrozenEdits
                          ? `重拍 ${sh.shot_code} 前提示：提示词文本框有尚未冻结的修改，是否先冻结当前提示词后再重拍，或继续调整？`
                          : `重拍 ${sh.shot_code} 前提示：将沿用已冻结的 H3 提示词（版本 v${sh.frozen_prompt?.revision ?? '?'}），重拍前是否需要调整提示词？`}
                      </div>
                      <div className="m4-toolbar">
                        <button
                          type="button"
                          className="btn-secondary"
                          disabled={busyKey !== null}
                          onClick={() => {
                            setRetakeConfirmShotId(null);
                            promptTextareaRefs.current[sh.id]?.focus();
                          }}
                        >
                          去调整提示词
                        </button>
                        {hasUnfrozenEdits && (
                          <button
                            type="button"
                            className="btn-primary"
                            disabled={busyKey !== null || !currentText.trim()}
                            onClick={() => void handleRetakeShot(sh, { freezeFirst: true })}
                          >
                            冻结修改并重拍
                          </button>
                        )}
                        <button
                          type="button"
                          className={hasUnfrozenEdits ? 'btn-secondary' : 'btn-primary'}
                          disabled={busyKey !== null}
                          onClick={() => void handleRetakeShot(sh)}
                        >
                          {hasUnfrozenEdits ? '按原冻结版本重拍' : '无需调整，继续重拍'}
                        </button>
                        <button
                          type="button"
                          className="btn-secondary"
                          disabled={busyKey !== null}
                          onClick={() => setRetakeConfirmShotId(null)}
                        >
                          取消
                        </button>
                      </div>
                    </div>
                  )}

                  {lj?.failure_detail && (
                    <div className="m4-footer-note">
                      失败/阻滞详情（{lj.failure_code}）：{lj.failure_detail}
                      {latestJobPromptId(lj) ? ` · prompt_id=${latestJobPromptId(lj)}` : ''}
                    </div>
                  )}

                  {lj?.media_url && (
                    <div className="m4-cand-list">
                      <video src={lj.media_url} controls width={360} preload="metadata" />
                      <div className="m4-toolbar">
                        <span className="m4-footer-note">
                          实测 {lj.measured_duration_s ?? '?'}s · {lj.measured_width ?? '?'}×{lj.measured_height ?? '?'} · SHA{' '}
                          {lj.output_sha256.slice(0, 12)}
                          {typeof lj.elapsed_seconds === 'number'
                            ? ` · 拍摄耗时 ${formatElapsedSeconds(lj.elapsed_seconds)}`
                            : ''}
                        </span>
                        <button
                          type="button"
                          className="btn-secondary"
                          disabled={busyKey !== null}
                          onClick={() => void handleOpenJobFolder(lj.id)}
                        >
                          <FolderOpen size={14} aria-hidden="true" /> 打开所在文件夹
                        </button>
                      </div>
                    </div>
                  )}
                </div>
              );
            })}
          </details>
        ))
      )}

      {(state?.runs ?? []).length > 0 && (
        <div className="m4-ep-card">
          <strong>排片批次历史与运行控制</strong>
          {(state?.runs ?? []).map((r) => {
            const reviewJobs = r.jobs.filter((j) => j.status === 'NEEDS_REVIEW');
            return (
              <div key={r.id} className="m4-mat-card">
                <div className="m4-toolbar">
                  <span>
                    批次 {r.id.slice(0, 8)} · 范围 {r.scope_kind} · 状态 <strong>{r.status}</strong> · 镜头数 {r.jobs.length}
                    {r.config?.second_pass?.enabled ? ` · ${secondPassLabel(r.config.second_pass)}` : ''}
                    {r.config?.upscale?.enabled ? ' · RelayVSR 2X' : ''}
                    {r.config?.style_loras?.length
                      ? ` · LoRA(${r.config.style_loras.map((l) => `${l.lora_name}@${l.strength_model}`).join('+')})`
                      : ''}
                  </span>
                  {['PENDING', 'CLAIMED', 'RUNNING'].includes(r.status) && (
                    <button
                      type="button"
                      className="btn-secondary"
                      disabled={busyKey !== null}
                      onClick={() => void handleControlRun(r.id, 'pause')}
                    >
                      暂停
                    </button>
                  )}
                  {(r.status === 'PAUSED' || r.status === 'PAUSE_REQUESTED') && (
                    <button
                      type="button"
                      className="btn-secondary"
                      disabled={busyKey !== null}
                      onClick={() => void handleControlRun(r.id, 'resume')}
                    >
                      恢复继续
                    </button>
                  )}
                  {!['COMPLETED', 'CANCELLED', 'FAILED', 'CANCEL_REQUESTED'].includes(r.status) && (
                    <button
                      type="button"
                      className="btn-secondary"
                      disabled={busyKey !== null}
                      onClick={() => void handleControlRun(r.id, 'cancel')}
                    >
                      取消
                    </button>
                  )}
                  {r.status === 'CANCEL_REQUESTED' && (
                    <span className="m4-badge busy">正在安全取消…</span>
                  )}
                </div>
                {reviewJobs.map((rj) => {
                  const pid = latestJobPromptId(rj);
                  return (
                    <div key={rj.id} className="m4-blocker-box" role="status">
                      <div>
                        • <strong>{shotCodeById.get(rj.shot_id) ?? rj.shot_id.slice(0, 8)}</strong> 待人工对账（
                        {rj.failure_code ?? 'NEEDS_REVIEW'}）：{rj.failure_detail || '提交结果未知，请确认后处置。'}
                        {pid ? ` · H3 prompt_id=${pid}` : ''}
                      </div>
                      <div className="m4-toolbar">
                        <button
                          type="button"
                          className="btn-secondary"
                          disabled={busyKey !== null}
                          onClick={() => void handleReconcileJob(rj.id, 'requeue')}
                        >
                          人工对账重排
                        </button>
                        <button
                          type="button"
                          className="btn-secondary"
                          disabled={busyKey !== null}
                          onClick={() => void handleReconcileJob(rj.id, 'mark_failed')}
                        >
                          确认失败
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            );
          })}
        </div>
      )}

      <div className="m4-footer-bar">
        <span className="m4-footer-note">系统级 GPU 互斥租约保护本机显卡，不会中断七阶或跨线覆盖。</span>
        <button type="button" className="btn-primary" disabled={!canAssembleDelivery} onClick={onNextStage}>
          下一步：产出成片
        </button>
      </div>

      {centerPickerShot && (
        <AssetCenterPicker
          title={`从素材中心导入至 ${centerPickerShot.shot_code}`}
          kicker="逐镜参考素材"
          emptyHint="素材中心还没有可分配的已晋升素材。先在素材中心或②素材生成中晋升主素材，再回来导入。"
          fetchItems={async (q) => (await searchM4Library(projectId, { query: q })).items}
          display={(item) => ({
            key: item.library_version_id,
            title: item.title,
            subtitle: `${item.content_sha256.slice(0, 8)} · ${item.category}`,
            mediaUrl: item.media_url,
          })}
          onPick={(item) => void handlePickCenterAssetForShot(item)}
          onClose={() => setCenterPickerShot(null)}
        />
      )}
      {videoCenterPickerShot && (
        <AssetCenterPicker
          title={`从素材中心选视频参考 · ${videoCenterPickerShot.shot_code}`}
          kicker="逐镜视频参考"
          emptyHint="素材中心还没有可用的视频素材。"
          fetchItems={async (q) => (await searchM4Library(projectId, { kind: 'video', query: q })).items}
          display={(item) => ({
            key: item.library_version_id,
            title: item.title,
            subtitle: `${item.content_sha256.slice(0, 8)} · ${item.category}`,
            mediaUrl: item.media_url,
            mediaKind: 'video',
          })}
          onPick={(item) => void handlePickCenterVideoForShot(item)}
          onClose={() => setVideoCenterPickerShot(null)}
        />
      )}
      {clipTarget && (
        <VideoClipDialog
          projectId={projectId}
          asset={clipTarget.asset}
          submitLabel="生成并应用到本镜"
          onClose={() => setClipTarget(null)}
          onDone={(result) => void handleVideoClipDone(result)}
          onMessage={(text, kind) => onMessage?.(text, kind === 'info' ? 'success' : kind)}
        />
      )}
    </section>
  );
}
