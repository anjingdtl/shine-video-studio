import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  FolderSearch,
  Plus,
  RotateCcw,
  SlidersHorizontal,
  Sparkles,
  Upload,
} from 'lucide-react';
import { AssetCenterPicker } from '../../shared/AssetCenterPicker';
import { CharacterSheetToggle } from '../../shared/CharacterSheetToggle';
import {
  DEFAULT_MOSS_ENGINE_PARAMS,
  ImageEngineSelector,
  normalizeClientMossParams,
  type ImageEngine,
  type MossEngineParams,
} from '../../shared/ImageEngineSelector';
import { formatElapsedSeconds } from '../../shared/formatElapsed';
import { ImagePreview } from '../../shared/ImagePreview';
import { MaterialPromptLocks, summarizePromptCompilation } from '../../shared/MaterialPromptLocks';
import { VideoClipDialog, type M4VideoClipResult } from './VideoClipDialog';
import {
  adoptM4LibraryVersion,
  batchM4Requirements,
  compileM4MaterialPrompts,
  createM4MaterialRequirement,
  declineM4Material,
  fetchM4LlmOptions,
  fetchM4Materials,
  fetchM4MaterialTask,
  promoteM4Asset,
  putM4ShotBindings,
  saveM4CompiledMaterialPrompt,
  searchM4Library,
  selectOrGenerateM4Material,
  setM4DirectorStyle,
  updateM4ProjectImageEngine,
  uploadM4Asset,
  type M4AssetVersion,
  type M4CompiledMaterialPrompt,
  type M4LibraryItem,
  type M4LlmOption,
  type M4MaterialBatchAction,
  type M4MaterialRequirement,
  type M4MaterialShot,
  type M4MaterialsState,
  type M4Overview,
  type M4StageSummary,
} from '../api/client';

type Props = {
  overview: M4Overview;
  stage?: M4StageSummary;
  onRefresh: () => Promise<void>;
  onNextStage: () => void;
  onMessage?: (msg: string, kind?: 'success' | 'error') => void;
};

type CardPhase = 'declined' | 'generating' | 'bound' | 'candidate' | 'pending';
type FamilyFilter = 'all' | 'character' | 'scene' | 'prop' | 'voice' | 'reference_video';
type PhaseFilter = 'all' | 'pending' | 'generating' | 'candidate' | 'bound';

function isImageRequirement(req: M4MaterialRequirement) {
  return req.family === 'character' || req.family === 'scene' || req.family === 'prop';
}

const FAMILY_LABELS: Record<string, string> = {
  character: '人物',
  scene: '场景',
  prop: '道具',
  voice: '音色',
  reference_video: '视频参考',
};

const FAMILY_ORDER: Record<string, number> = {
  character: 0,
  scene: 1,
  prop: 2,
  voice: 3,
  reference_video: 4,
};

const FILM_TYPE_LABELS: Record<string, string> = {
  live_action: '真人实拍',
  animation: '动画',
};

const STRENGTH_LABELS: Record<string, string> = {
  subtle: '轻度',
  balanced: '均衡',
  strong: '强烈',
};

const SHEET_MODE_LABELS: Record<string, string> = {
  character_sheet: '人物两视图',
  scene_sheet: '场景四视图',
};

function CompiledPromptEditor({ compiled, disabled, onSave }: {
  compiled: M4CompiledMaterialPrompt;
  disabled: boolean;
  onSave: (prompt: string, negative: string) => void;
}) {
  const [prompt, setPrompt] = useState(compiled.prompt);
  const [negative, setNegative] = useState(compiled.negative_prompt);
  return <details className="m4-compiled-prompt">
    <summary>查看与微调出图提示词</summary>
    <MaterialPromptLocks meta={compiled.reparser_meta} showEvidence />
    <label>正向工作流提示词
      <textarea className="m4-input" rows={7} value={prompt} onChange={(event) => setPrompt(event.target.value)} />
    </label>
    <label>负向工作流提示词
      <textarea className="m4-input" rows={3} value={negative} onChange={(event) => setNegative(event.target.value)} />
    </label>
    <button type="button" className="btn-secondary m4-btn-sm"
      disabled={disabled || !prompt.trim() || (prompt === compiled.prompt && negative === compiled.negative_prompt)}
      onClick={() => onSave(prompt, negative)}>保存并锁定提示词</button>
  </details>;
}

const TERMINAL_TASK_FAILURE_STATUSES = new Set([
  'FAILED',
  'QC_FAILED',
  'BLOCKED_CAPABILITY',
  'CANCELLED',
  'EXPIRED',
]);

function generationTaskStatus(task: M4MaterialRequirement['pending_task']): string {
  const status = task?.status?.toUpperCase() ?? '';
  if (task?.external_outcome === 'UNKNOWN' && status !== 'RECONCILING') return 'UNKNOWN';
  return status;
}

/** Single derived card lifecycle phase from authoritative backend requirement fields. */
function deriveCardPhase(req: M4MaterialRequirement, isSubmitting: boolean): CardPhase {
  if (req.user_declined || req.status === 'declined') return 'declined';
  if (isSubmitting || Boolean(req.pending_task_id)) return 'generating';
  if (req.bound_asset) return 'bound';
  if (req.candidates.length > 0) return 'candidate';
  return 'pending';
}

/** Single predicate for one-click AI generation: active, image-family, ungenerated, unbound, no candidates yet. */
function isAutoAiGenerateCandidate(req: M4MaterialRequirement): boolean {
  return (
    !req.user_declined &&
    req.status !== 'declined' &&
    req.family !== 'voice' &&
    req.family !== 'reference_video' &&
    !req.pending_task_id &&
    !req.bound_asset &&
    req.candidates.length === 0
  );
}

type ShotNeedStatus = 'bound' | 'ready_to_bind' | 'generating' | 'candidate' | 'declined' | 'pending';

type ShotNeedEntry = {
  key: string;
  family: string;
  name: string;
  status: ShotNeedStatus;
  readyAssetId?: string;
};

function canonicalNameKey(name: string): string {
  return name.trim().replace(/\s+/g, ' ').toLowerCase();
}

/** Single derived projection of what character/scene/prop each shot needs and what is still missing. */
function deriveShotNeeds(
  shot: M4MaterialShot,
  requirements: M4MaterialRequirement[],
  submittingSet: Set<string>,
): ShotNeedEntry[] {
  const entries = new Map<string, { family: string; name: string; req?: M4MaterialRequirement }>();

  for (const raw of shot.requested_assets ?? []) {
    const fam = (raw.family || '').trim().toLowerCase();
    const name = (raw.name || '').trim();
    if (!fam || !name) continue;
    const key = `${fam}::${canonicalNameKey(name)}`;
    if (!entries.has(key)) entries.set(key, { family: fam, name });
  }

  for (const req of requirements) {
    if (!req.shot_ids.includes(shot.id)) continue;
    const key = `${req.family}::${canonicalNameKey(req.entity_name)}`;
    const prev = entries.get(key);
    entries.set(key, { family: req.family, name: prev?.name || req.entity_name, req });
  }

  // Also link requested_assets without shot_ids match to same-family/same-name requirement if present
  for (const [key, item] of entries) {
    if (!item.req) {
      const matchedReq = requirements.find(
        (r) => r.family === item.family && canonicalNameKey(r.entity_name) === canonicalNameKey(item.name),
      );
      if (matchedReq) item.req = matchedReq;
      entries.set(key, item);
    }
  }

  const boundAssetIds = new Set(shot.bindings.map((b) => b.asset_version_id));
  const boundNameKeys = new Set(
    shot.bindings.flatMap((b) => {
      const keys: string[] = [];
      const fam = b.asset?.family;
      if (fam && b.asset?.entity_name) keys.push(`${fam}::${canonicalNameKey(b.asset.entity_name)}`);
      if (fam && b.role_label) keys.push(`${fam}::${canonicalNameKey(b.role_label)}`);
      return keys;
    }),
  );

  const out: ShotNeedEntry[] = [];
  for (const [key, item] of entries) {
    const req = item.req;
    const isBoundToShot =
      boundNameKeys.has(key)
      || Boolean(req?.bound_asset && boundAssetIds.has(req.bound_asset.id));
    if (isBoundToShot) {
      out.push({ key, family: item.family, name: item.name, status: 'bound' });
      continue;
    }
    if (req?.bound_asset) {
      out.push({
        key,
        family: item.family,
        name: item.name,
        status: 'ready_to_bind',
        readyAssetId: req.bound_asset.id,
      });
      continue;
    }
    const phase = req ? deriveCardPhase(req, submittingSet.has(req.id)) : 'pending';
    const status: ShotNeedStatus =
      phase === 'generating'
        ? 'generating'
        : phase === 'candidate'
          ? 'candidate'
          : phase === 'declined'
            ? 'declined'
            : 'pending';
    out.push({ key, family: item.family, name: item.name, status });
  }

  return out.sort((a, b) => (FAMILY_ORDER[a.family] ?? 9) - (FAMILY_ORDER[b.family] ?? 9));
}

const SHOT_NEED_STATUS_LABEL: Record<ShotNeedStatus, string> = {
  bound: '已绑定',
  ready_to_bind: '已定稿待绑定',
  generating: '生成中',
  candidate: '待步骤2确认采用',
  declined: '已跳过',
  pending: '待步骤2准备',
};

function describeGenProgress(
  req: M4MaterialRequirement,
  isSubmitting: boolean,
): { working: boolean; tone: 'busy' | 'warn'; label: string } | null {
  if (isSubmitting) {
    return { working: true, tone: 'busy', label: '正在提交生图任务…' };
  }
  if (!req.pending_task_id) return null;
  const st = generationTaskStatus(req.pending_task);
  if (st === 'UNKNOWN') {
    return { working: false, tone: 'warn', label: '生图结果待核对' };
  }
  if (st === 'RECONCILING') {
    return { working: true, tone: 'busy', label: '正在核对出图结果…' };
  }
  if (st === 'RUNNING') {
    const cs = req.pending_task?.character_sheet_progress;
    const ss = req.pending_task?.scene_sheet_progress;
    const ep = req.pending_task?.image_engine_progress;
    if (req.pending_task?.character_sheet_mode && cs?.current_step_label) {
      const done = cs.completed_steps?.length ?? 0;
      const total = cs.total_steps ?? 3;
      return {
        working: true,
        tone: 'busy',
        label: `人物两视图 ${Math.min(done + 1, total)}/${total} · ${cs.current_step_label}`,
      };
    }
    if (req.pending_task?.scene_sheet_mode && ss?.current_step_label) {
      const done = ss.completed_steps?.length ?? 0;
      const total = ss.total_steps ?? 4;
      return {
        working: true,
        tone: 'busy',
        label: `场景四视图 ${Math.min(done + 1, total)}/${total} · ${ss.current_step_label}`,
      };
    }
    if (ep?.current_step_label) {
      return {
        working: true,
        tone: 'busy',
        label: ep.current_step_label,
      };
    }
    const engineLabel = req.pending_task?.image_engine === 'moss_krea2' ? 'MOSS + Krea 2' : 'Qwen';
    const label = req.pending_task?.external_prompt_id ? `${engineLabel} 正在出图…` : `正在准备 ${engineLabel} 出图…`;
    return { working: true, tone: 'busy', label };
  }
  return {
    working: true,
    tone: 'busy',
    label: st === 'QUEUED' ? '排队等待出图…' : '正在读取生图任务状态…',
  };
}

export function MaterialsStagePage({ overview, stage, onRefresh, onNextStage, onMessage }: Props) {
  const projectId = overview.project.id;
  const onMessageRef = useRef(onMessage);
  onMessageRef.current = onMessage;
  const styleEditedRef = useRef(false);
  const [state, setState] = useState<M4MaterialsState | null>(null);
  const [loading, setLoading] = useState(true);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [submittingGenIds, setSubmittingGenIds] = useState<string[]>([]);

  // Step 1: visual tone & sheet specs
  const [styleProfileId, setStyleProfileId] = useState('');
  const [styleStrength, setStyleStrength] = useState<'subtle' | 'balanced' | 'strong'>('balanced');
  const [filmType, setFilmType] = useState<'' | 'live_action' | 'animation'>('');
  const [characterSheetMode, setCharacterSheetMode] = useState(false);
  const [sceneSheetMode, setSceneSheetMode] = useState(false);
  const [imageEngine, setImageEngine] = useState<ImageEngine>('qwen_image_2_1');
  const [mossParams, setMossParams] = useState<MossEngineParams>(DEFAULT_MOSS_ENGINE_PARAMS);
  const [llmOptions, setLlmOptions] = useState<M4LlmOption[]>([]);
  const [useLlmPrompt, setUseLlmPrompt] = useState(true);
  const [llmProfileId, setLlmProfileId] = useState('');
  const [specExpandedOverride, setSpecExpandedOverride] = useState<boolean | null>(null);

  // Step 2: filters, selection, card progressive disclosure & modals
  const [familyFilter, setFamilyFilter] = useState<FamilyFilter>('all');
  const [phaseFilter, setPhaseFilter] = useState<PhaseFilter>('all');
  const [selectedReqIds, setSelectedReqIds] = useState<string[]>([]);
  const [promptsByReq, setPromptsByReq] = useState<Record<string, string>>({});
  const [promptCompileReport, setPromptCompileReport] = useState('');
  const [promptOpenByReq, setPromptOpenByReq] = useState<Record<string, boolean>>({});
  const [reuseOpenByReq, setReuseOpenByReq] = useState<Record<string, boolean>>({});
  const [reuseByReq, setReuseByReq] = useState<Record<string, string>>({});
  const [declinedExpanded, setDeclinedExpanded] = useState(false);

  // Add new requirement modal (Step 2)
  const [addModalOpen, setAddModalOpen] = useState(false);
  const [newReqFamily, setNewReqFamily] = useState<'character' | 'scene' | 'prop' | 'voice' | 'reference_video'>('scene');
  const [newReqName, setNewReqName] = useState('');
  const [newReqVariant, setNewReqVariant] = useState('');
  const [newReqDesc, setNewReqDesc] = useState('');
  const [newReqShotIds, setNewReqShotIds] = useState<string[]>([]);

  // Step 3: per-shot Ref2VA binding check
  const [shotsTableExpandedOverride, setShotsTableExpandedOverride] = useState<boolean | null>(null);
  const [showAllShotsInStep3, setShowAllShotsInStep3] = useState(false);

  // Single public Asset Center picker modal
  const [centerPickerReq, setCenterPickerReq] = useState<M4MaterialRequirement | null>(null);
  const uploadInputRefs = useRef<Record<string, HTMLInputElement | null>>({});

  // Video references (always available, independent of requirement cards)
  const [clipAsset, setClipAsset] = useState<M4AssetVersion | null>(null);
  const [videoCenterPickerOpen, setVideoCenterPickerOpen] = useState(false);

  const syncStyleControlsFromState = useCallback((data: M4MaterialsState) => {
    setStyleProfileId(data.director_style?.profile_id ?? '');
    setStyleStrength(
      (data.director_style?.strength as 'subtle' | 'balanced' | 'strong' | undefined) ?? 'balanced',
    );
    setFilmType(
      data.director_style?.film_type === 'live_action' || data.director_style?.film_type === 'animation'
        ? data.director_style.film_type
        : '',
    );
    if (data.image_engine === 'moss_krea2' || data.image_engine === 'qwen_image_2_1') {
      setImageEngine(data.image_engine);
    }
    if (data.engine_params) {
      setMossParams(normalizeClientMossParams(data.engine_params));
    }
  }, []);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [data, llms] = await Promise.all([
        fetchM4Materials(projectId),
        fetchM4LlmOptions(projectId).catch(() => [] as M4LlmOption[]),
      ]);
      setState(data);
      if (!styleEditedRef.current) syncStyleControlsFromState(data);
      setLlmOptions(llms);
      if (llms.length > 0) {
        setLlmProfileId((prev) => prev && llms.some((item) => item.id === prev) ? prev : llms[0].id);
      }
    } catch (err) {
      onMessageRef.current?.(`读取四阶素材状态失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setLoading(false);
    }
  }, [projectId, syncStyleControlsFromState]);

  useEffect(() => {
    void load();
  }, [load]);

  const applyNewState = useCallback(
    async (nextState: M4MaterialsState) => {
      setState(nextState);
      await onRefresh();
    },
    [onRefresh],
  );

  const handleEngineChange = useCallback((nextEngine: ImageEngine) => {
    setImageEngine(nextEngine);
    void updateM4ProjectImageEngine(projectId, {
      image_engine: nextEngine,
      engine_params: nextEngine === 'moss_krea2' ? mossParams : {},
    })
      .then((res) => {
        setState(res.state);
      })
      .catch((err) => {
        onMessage?.(`保存生图工作流偏好失败：${err instanceof Error ? err.message : String(err)}`, 'error');
      });
  }, [projectId, mossParams, onMessage]);

  const handleMossParamsChange = useCallback((nextParams: MossEngineParams) => {
    setMossParams(nextParams);
    if (imageEngine === 'moss_krea2') {
      void updateM4ProjectImageEngine(projectId, {
        image_engine: 'moss_krea2',
        engine_params: nextParams,
      })
        .then((res) => {
          setState(res.state);
        })
        .catch(() => {
          /* next explicit submit also carries engine_params */
        });
    }
  }, [projectId, imageEngine]);

  const engineDisplay = imageEngine === 'moss_krea2' ? 'MOSS + Krea 2' : 'Qwen-Image 2.1';
  const engineShort = imageEngine === 'moss_krea2' ? 'MOSS + Krea 2' : 'Qwen';

  const llmRequestFields = useMemo(
    () => ({
      use_llm_prompt: useLlmPrompt,
      ...(useLlmPrompt ? { remote_consent: true, ...(llmProfileId ? { llm_profile_id: llmProfileId } : {}) } : {}),
    }),
    [useLlmPrompt, llmProfileId],
  );

  const pendingTaskIds = (state?.requirements ?? [])
    .map((r) => r.pending_task_id)
    .filter((id): id is string => Boolean(id));

  useEffect(() => {
    if (pendingTaskIds.length === 0) return;
    const timer = window.setInterval(() => {
      void (async () => {
        try {
          let settled = false;
          let failedCode: string | null = null;
          for (const taskId of pendingTaskIds) {
            const res = await fetchM4MaterialTask(projectId, taskId);
            const st = generationTaskStatus(res);
            if (st === 'CANDIDATE_READY') {
              settled = true;
            } else if (TERMINAL_TASK_FAILURE_STATUSES.has(st)) {
              settled = true;
              failedCode = res.error_code || st;
            }
          }
          const latest = await fetchM4Materials(projectId);
          setState(latest);
          if (settled) {
            if (failedCode) {
              const readable =
                failedCode === 'BLOCKED_CAPABILITY'
                  ? '本机尚未在基础配置中完成出图环境绑定，请先前往「基础配置」完成整备'
                  : failedCode;
              onMessage?.(`部分素材生成未通过（${readable}），请检查并重试。`, 'error');
            } else if (!(latest.requirements ?? []).some((r) => r.pending_task_id)) {
              onMessage?.('候选图已生成完毕，请审图后点击「确认采用」。', 'success');
            }
            await onRefresh();
          }
        } catch {
          // Next poll tick retries quietly
        }
      })();
    }, 2500);
    return () => window.clearInterval(timer);
  }, [projectId, pendingTaskIds.join(','), onRefresh, onMessage]);

  const handleSaveDirectorStyle = async () => {
    setBusyKey('director-style');
    try {
      const res = await setM4DirectorStyle(projectId, {
        profile_id: styleProfileId || null,
        strength: styleStrength,
        film_type: filmType || null,
      });
      styleEditedRef.current = false;
      syncStyleControlsFromState(res.state);
      await applyNewState(res.state);
      const savedFilmLabel = res.director_style?.film_type
        ? FILM_TYPE_LABELS[res.director_style.film_type] ?? res.director_style.film_type
        : '';
      if (res.director_style?.profile_id) {
        onMessage?.(
          `已应用导演风格「${res.director_style.name_zh ?? res.director_style.profile_id}」`
          + `${savedFilmLabel ? `（${savedFilmLabel}）` : ''}，后续素材生图将自动注入画风约束。`,
          'success',
        );
      } else if (savedFilmLabel) {
        onMessage?.(`已应用影片类型「${savedFilmLabel}」（中性基线），后续素材生图将按该影片类型生成。`, 'success');
      } else {
        onMessage?.('已清除项目导演风格与影片类型，后续素材生图将使用中性基线。', 'success');
      }
    } catch (err) {
      onMessage?.(`保存导演风格失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleCompilePrompts = async (ids: string[], force = false) => {
    if (!ids.length) return;
    if (!useLlmPrompt) {
      onMessage?.('请先启用素材提示词编译模型。', 'error');
      return;
    }
    if (force && activeRequirements.some((req) => ids.includes(req.id) && req.compiled_prompt?.user_edited)
      && !window.confirm('重新解析会替换这项已手动锁定的提示词。确认继续？')) return;
    setBusyKey('compile-prompts');
    setPromptCompileReport(`正在解析 ${ids.length} 项…`);
    try {
      const res = await compileM4MaterialPrompts(projectId, {
        requirement_ids: ids, force, llm_profile_id: llmProfileId || undefined,
        remote_consent: true,
      });
      await applyNewState(res.state);
      setPromptCompileReport(summarizePromptCompilation(res));
    } catch (err) {
      setPromptCompileReport(err instanceof Error ? err.message : String(err));
    } finally { setBusyKey(null); }
  };

  const handleSaveCompiledPrompt = async (req: M4MaterialRequirement, prompt: string, negative: string) => {
    if (!req.compiled_prompt) return;
    setBusyKey(`prompt:${req.id}`);
    try {
      await saveM4CompiledMaterialPrompt(projectId, req.id, {
        prompt, negative_prompt: negative, expected_sha256: req.compiled_prompt.prompt_sha256,
      });
      await applyNewState(await fetchM4Materials(projectId));
      onMessage?.('已保存并锁定出图提示词。', 'success');
    } catch (err) {
      onMessage?.(err instanceof Error ? err.message : String(err), 'error');
    } finally { setBusyKey(null); }
  };

  const handleGenerate = async (req: M4MaterialRequirement) => {
    const reqId = req.id;
    setBusyKey(`gen:${reqId}`);
    setSubmittingGenIds([reqId]);
    try {
      const res = await selectOrGenerateM4Material(projectId, reqId, {
        mode: 'generate',
        prompt: promptsByReq[reqId] ?? '',
        character_sheet_mode: req.family === 'character' && characterSheetMode,
        scene_sheet_mode: req.family === 'scene' && sceneSheetMode,
        image_engine: imageEngine,
        ...(imageEngine === 'moss_krea2' ? { engine_params: mossParams } : {}),
        ...llmRequestFields,
      });
      await applyNewState(res.state);
      const warnSuffix = res.prompt_compiler_warning ? `（注意：${res.prompt_compiler_warning}）` : '';
      if (res.asset) {
        const elapsedText = typeof res.asset.elapsed_seconds === 'number'
          ? `（耗时 ${formatElapsedSeconds(res.asset.elapsed_seconds)}）`
          : '';
        onMessage?.(`已通过 ${engineDisplay} 生成候选参考图${elapsedText}，请核对后点击「确认采用」。${warnSuffix}`, 'success');
      } else if (res.task_id) {
        onMessage?.(`已提交「${req.entity_name}」${engineShort} 生图任务，完成后自动刷新候选图。${warnSuffix}`, 'success');
      }
    } catch (err) {
      onMessage?.(`生成失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setSubmittingGenIds([]);
      setBusyKey(null);
    }
  };

  const handleReuse = async (reqId: string) => {
    const assetId = reuseByReq[reqId];
    if (!assetId) return;
    setBusyKey(`reuse:${reqId}`);
    try {
      const res = await selectOrGenerateM4Material(projectId, reqId, {
        mode: 'reuse',
        asset_version_id: assetId,
      });
      await applyNewState(res.state);
      setReuseOpenByReq((prev) => ({ ...prev, [reqId]: false }));
      onMessage?.('已复用并绑定本片已有主素材。', 'success');
    } catch (err) {
      onMessage?.(`复用失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleDecline = async (reqId: string) => {
    setBusyKey(`decline:${reqId}`);
    try {
      const res = await declineM4Material(projectId, reqId, '用户明确跳过该素材需求');
      await applyNewState(res.state);
      setSelectedReqIds((prev) => prev.filter((id) => id !== reqId));
      onMessage?.('已跳过该素材需求并收纳到底部「已跳过」区；可随时展开恢复。', 'success');
    } catch (err) {
      onMessage?.(`跳过失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleRestore = async (req: M4MaterialRequirement) => {
    setBusyKey(`restore:${req.id}`);
    try {
      const res = await selectOrGenerateM4Material(projectId, req.id, {
        mode: 'set_source',
        source_choice: '',
      });
      await applyNewState(res.state);
      onMessage?.(`已恢复素材「${req.entity_name}」到备料列表。`, 'success');
    } catch (err) {
      onMessage?.(`恢复失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleUploadForReq = async (
    req: { id: string; family: string; entity_name: string; variant_name: string },
    file: File | null,
  ) => {
    if (!file) return;
    setBusyKey(`upload:${req.id}`);
    try {
      const res = await uploadM4Asset(projectId, {
        family: req.family,
        entity_name: req.entity_name,
        variant_name: req.variant_name,
        requirement_id: req.id,
        file,
      });
      await applyNewState(res.state);
      onMessage?.(`已上传候选素材「${res.asset.filename}」，请点击「确认采用」定稿。`, 'success');
    } catch (err) {
      onMessage?.(`上传失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handlePromote = async (assetId: string, requirementId?: string) => {
    setBusyKey(`promote:${assetId}`);
    try {
      const res = await promoteM4Asset(projectId, assetId, requirementId);
      await applyNewState(res.state);
      onMessage?.('已确认采用为主素材，并自动更新关联镜头绑定。', 'success');
    } catch (err) {
      onMessage?.(`确认采用失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handlePickFromCenter = async (item: M4LibraryItem) => {
    const req = centerPickerReq;
    setCenterPickerReq(null);
    if (!req) return;
    setBusyKey(`adopt:${item.library_version_id}`);
    try {
      const res = await adoptM4LibraryVersion(projectId, {
        version_id: item.library_version_id,
        requirement_id: req.id,
        family: req.family,
      });
      await applyNewState(res.state);
      onMessage?.(`已从素材中心选用「${item.title}」并绑定到该素材需求。`, 'success');
    } catch (err) {
      onMessage?.(`选用失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleOpenAddModal = (preset?: {
    shotIds?: string[];
    family?: 'character' | 'scene' | 'prop' | 'voice' | 'reference_video';
    description?: string;
  }) => {
    const defaultFam: 'character' | 'scene' | 'prop' | 'voice' | 'reference_video' =
      preset?.family
      ?? (familyFilter === 'character' || familyFilter === 'scene' || familyFilter === 'prop'
        ? familyFilter
        : 'scene');
    setNewReqFamily(defaultFam);
    setNewReqName('');
    setNewReqVariant('');
    setNewReqDesc(preset?.description ?? '');
    setNewReqShotIds(preset?.shotIds ?? (state?.shots ?? []).map((s) => s.id));
    setAddModalOpen(true);
  };

  const handleCreateRequirement = async () => {
    const cleanName = newReqName.trim();
    if (!cleanName) {
      onMessage?.('请输入素材名称。', 'error');
      return;
    }
    setBusyKey('create-req');
    try {
      const res = await createM4MaterialRequirement(projectId, {
        family: newReqFamily,
        entity_name: cleanName,
        variant_name: newReqVariant.trim(),
        description: newReqDesc.trim(),
        shot_ids: newReqShotIds,
      });
      await applyNewState(res.state);
      setAddModalOpen(false);
      if (familyFilter !== 'all' && familyFilter !== newReqFamily) {
        setFamilyFilter('all');
      }
      if (phaseFilter !== 'all' && phaseFilter !== 'pending') {
        setPhaseFilter('all');
      }
      onMessage?.(
        res.restored
          ? `已恢复素材需求「${cleanName}」，可直接 AI 生成或上传。`
          : `已新增${FAMILY_LABELS[newReqFamily] ?? newReqFamily}「${cleanName}」，可直接 AI 生成或上传。`,
        'success',
      );
    } catch (err) {
      onMessage?.(`新增素材失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleAddShotBinding = async (
    shotId: string,
    existing: Array<{ asset_version_id: string; use_as: string; role_label: string }>,
    assetId: string,
    expectedManifestSha256?: string,
  ) => {
    if (!assetId) return;
    setBusyKey(`bind:${shotId}`);
    try {
      const next = [
        ...existing.map((b) => ({ asset_version_id: b.asset_version_id, use_as: b.use_as, role_label: b.role_label })),
        { asset_version_id: assetId },
      ];
      const res = await putM4ShotBindings(projectId, shotId, next, expectedManifestSha256);
      await applyNewState(res.state);
      onMessage?.('已绑定参考素材到镜头。', 'success');
    } catch (err) {
      onMessage?.(`绑定失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleRemoveShotBinding = async (
    shotId: string,
    existing: Array<{ asset_version_id: string; use_as: string; role_label: string }>,
    removeAssetId: string,
    expectedManifestSha256?: string,
  ) => {
    setBusyKey(`unbind:${shotId}:${removeAssetId}`);
    try {
      const next = existing
        .filter((b) => b.asset_version_id !== removeAssetId)
        .map((b) => ({ asset_version_id: b.asset_version_id, use_as: b.use_as, role_label: b.role_label }));
      const res = await putM4ShotBindings(projectId, shotId, next, expectedManifestSha256);
      await applyNewState(res.state);
      onMessage?.('已解除镜头素材绑定。', 'success');
    } catch (err) {
      onMessage?.(`解绑失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleUploadVideoReference = async (file: File | null) => {
    if (!file) return;
    const baseName = file.name.replace(/\.[^.]+$/, '').trim() || '视频参考';
    setBusyKey('upload-video-ref');
    try {
      const res = await uploadM4Asset(projectId, {
        family: 'reference_video',
        entity_name: baseName,
        file,
      });
      await applyNewState(res.state);
      onMessage?.(
        `已上传视频参考「${res.asset.filename}」，可先裁剪片段或直接「确认采用」后绑定到镜头。`,
        'success',
      );
    } catch (err) {
      onMessage?.(`上传视频参考失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handlePickVideoFromCenter = async (item: M4LibraryItem) => {
    setVideoCenterPickerOpen(false);
    setBusyKey(`adopt-video:${item.library_version_id}`);
    try {
      const res = await adoptM4LibraryVersion(projectId, {
        version_id: item.library_version_id,
        family: 'reference_video',
      });
      await applyNewState(res.state);
      onMessage?.(`已从素材中心选用视频参考「${item.title}」。`, 'success');
    } catch (err) {
      onMessage?.(`选用视频参考失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleVideoClipDone = async (result: M4VideoClipResult) => {
    setClipAsset(null);
    await applyNewState(result.state);
    if (result.reused_source) {
      onMessage?.('该视频没有音轨且使用整段，无需派生新版本，已直接沿用原视频。', 'success');
    } else if (result.reused_existing) {
      onMessage?.('已存在完全相同的片段版本，直接复用，未重复生成。', 'success');
    } else {
      onMessage?.(`已生成新的视频参考版本「${result.asset.variant_name || result.asset.filename}」。`, 'success');
    }
  };

  const runBatchRequirements = async (
    action: M4MaterialBatchAction,
    targetIds: string[],
    opts?: { clearSelection?: boolean; label?: string },
  ) => {
    if (targetIds.length === 0) return;
    setBusyKey(`batch:${action}`);
    if (action === 'generate') {
      setSubmittingGenIds(targetIds);
    }
    try {
      const res = await batchM4Requirements(projectId, {
        action,
        requirement_ids: targetIds,
        prompts_by_req: action === 'generate' ? promptsByReq : undefined,
        character_sheet_mode: action === 'generate' ? characterSheetMode : undefined,
        scene_sheet_mode: action === 'generate' ? sceneSheetMode : undefined,
        ...(action === 'generate'
          ? {
            image_engine: imageEngine,
            ...(imageEngine === 'moss_krea2' ? { engine_params: mossParams } : {}),
            ...llmRequestFields,
          }
          : {}),
      });
      await applyNewState(res.state);
      const parts: string[] = [];
      if (res.applied_ids.length > 0) parts.push(`已处理 ${res.applied_ids.length} 项`);
      if (res.skipped.length > 0) parts.push(`跳过 ${res.skipped.length} 项（${res.skipped[0]?.reason ?? ''}）`);
      if (res.errors.length > 0) parts.push(`失败 ${res.errors.length} 项（${res.errors[0]?.message ?? ''}）`);
      const prefix = opts?.label ?? '批量操作';
      if (res.errors.length > 0 && res.applied_ids.length === 0) {
        onMessage?.(`${prefix}未完成：${parts.join('；')}`, 'error');
      } else {
        if (opts?.clearSelection) setSelectedReqIds([]);
        onMessage?.(`${prefix}完成：${parts.join('，') || '已完成'}。`, 'success');
      }
    } catch (err) {
      onMessage?.(`${opts?.label ?? '批量操作'}失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      if (action === 'generate') {
        setSubmittingGenIds([]);
      }
      setBusyKey(null);
    }
  };

  // Derived authoritative projections (single source of truth: backend state)
  const facts = stage?.facts ?? {};
  const requirements = useMemo(
    () =>
      [...(state?.requirements ?? [])].sort(
        (a, b) =>
          (FAMILY_ORDER[a.family] ?? 9) - (FAMILY_ORDER[b.family] ?? 9)
          || a.entity_name.localeCompare(b.entity_name, 'zh-CN'),
      ),
    [state?.requirements],
  );
  const submittingSet = useMemo(() => new Set(submittingGenIds), [submittingGenIds]);
  const activeRequirements = useMemo(
    () => requirements.filter((r) => !r.user_declined && r.status !== 'declined'),
    [requirements],
  );
  const declinedRequirements = useMemo(
    () => requirements.filter((r) => r.user_declined || r.status === 'declined'),
    [requirements],
  );

  const phaseCounts = useMemo(() => {
    const counts = { pending: 0, generating: 0, candidate: 0, bound: 0 };
    for (const req of activeRequirements) {
      const p = deriveCardPhase(req, submittingSet.has(req.id));
      if (p !== 'declined') counts[p] += 1;
    }
    return counts;
  }, [activeRequirements, submittingSet]);

  const familyCounts = useMemo(() => {
    const counts: Record<string, number> = { character: 0, scene: 0, prop: 0, voice: 0, reference_video: 0 };
    for (const req of activeRequirements) {
      counts[req.family] = (counts[req.family] ?? 0) + 1;
    }
    return counts;
  }, [activeRequirements]);

  const visibleRequirements = useMemo(
    () =>
      activeRequirements.filter((req) => {
        if (familyFilter !== 'all' && req.family !== familyFilter) return false;
        if (phaseFilter !== 'all' && deriveCardPhase(req, submittingSet.has(req.id)) !== phaseFilter) return false;
        return true;
      }),
    [activeRequirements, familyFilter, phaseFilter, submittingSet],
  );

  const validSelectedIds = selectedReqIds.filter((id) => activeRequirements.some((r) => r.id === id));
  const allVisibleSelected =
    visibleRequirements.length > 0 && visibleRequirements.every((r) => validSelectedIds.includes(r.id));

  const autoAiGenerateIds = activeRequirements.filter(isAutoAiGenerateCandidate).map((r) => r.id);
  const promoteReadyIds = activeRequirements
    .filter((r) => !r.bound_asset && r.candidates.some((c) => c.status !== 'promoted'))
    .map((r) => r.id);

  const pendingStatuses = requirements
    .filter((r) => r.pending_task_id)
    .map((r) => generationTaskStatus(r.pending_task));
  const hasActiveGeneration = submittingGenIds.length > 0 || pendingStatuses.some((status) => status !== 'UNKNOWN');
  const generationSummary = [
    ['RUNNING', '执行中'],
    ['QUEUED', '排队中'],
    ['RECONCILING', '核对中'],
    ['UNKNOWN', '待核对'],
  ]
    .flatMap(([status, label]) => {
      const count = pendingStatuses.filter((value) => value === status).length;
      return count > 0 ? [`${label} ${count} 项`] : [];
    })
    .join(' · ');

  const promotedAssets: M4AssetVersion[] = (state?.assets ?? []).filter((a) => a.status === 'promoted');
  const orphanUnpromotedAssets = (state?.assets ?? []).filter(
    (a) => !a.requirement_id && a.status !== 'promoted' && a.family !== 'reference_video',
  );
  const shots = state?.shots ?? [];
  const shotCodeMap = new Map(shots.map((s) => [s.id, s.shot_code]));
  const shotsTotal = Number(facts.shots_total ?? shots.length ?? 0);
  const shotsReady = Number(facts.shots_ready ?? shots.filter((s) => s.ref2va_ready).length);
  const unreadyShots = shots.filter((s) => !s.ref2va_ready);
  const allShotsReady = shotsTotal > 0 && unreadyShots.length === 0 && shotsReady >= shotsTotal;

  // Step 1 auto-collapse once director style is applied AND some material is already settled
  const styleDirty =
    (styleProfileId || '') !== (state?.director_style?.profile_id ?? '')
    || (filmType || '') !== (state?.director_style?.film_type ?? '')
    || (Boolean(styleProfileId) && styleStrength !== ((state?.director_style?.strength as string) ?? 'balanced'));
  const hasSavedTone = Boolean(state?.director_style?.profile_id || state?.director_style?.film_type);
  const specExpanded =
    specExpandedOverride !== null ? specExpandedOverride : !(hasSavedTone && phaseCounts.bound > 0 && !styleDirty);

  const step3Expanded = shotsTableExpandedOverride !== null ? shotsTableExpandedOverride : !allShotsReady;
  const displayedStep3Shots = showAllShotsInStep3 || unreadyShots.length === 0 ? shots : unreadyShots;

  const videoAssets = (state?.assets ?? []).filter((a) => a.family === 'reference_video');
  const videoSlotLimit = state?.slot_limits?.video ?? 3;
  const videoSourceLabels: Record<string, string> = {
    upload: '本地上传',
    video_clip: '裁剪片段',
    job_output_reuse: '复用已生成镜头',
    library_adopt: '素材中心',
  };

  const toneSummaryText = (() => {
    const parts: string[] = [];
    if (state?.director_style?.film_type) {
      parts.push(FILM_TYPE_LABELS[state.director_style.film_type] ?? state.director_style.film_type);
    }
    if (state?.director_style?.profile_id) {
      const sName = state.director_style.name_zh ?? state.director_style.profile_id;
      const stLabel = STRENGTH_LABELS[state.director_style.strength] ?? state.director_style.strength;
      parts.push(`${sName}（${stLabel}）`);
    } else {
      parts.push('中性基线');
    }
    if (characterSheetMode) parts.push('人物两视图');
    if (sceneSheetMode) parts.push('场景四视图');
    return parts.join(' · ');
  })();

  const toggleSelectReq = (reqId: string, checked: boolean) => {
    setSelectedReqIds((prev) => {
      const next = new Set(prev);
      if (checked) next.add(reqId);
      else next.delete(reqId);
      return Array.from(next);
    });
  };

  const toggleSelectVisible = (checked: boolean) => {
    if (!checked) {
      const visibleSet = new Set(visibleRequirements.map((r) => r.id));
      setSelectedReqIds((prev) => prev.filter((id) => !visibleSet.has(id)));
      return;
    }
    setSelectedReqIds((prev) => Array.from(new Set([...prev, ...visibleRequirements.map((r) => r.id)])));
  };

  const renderRequirementCard = (req: M4MaterialRequirement) => {
    const phase = deriveCardPhase(req, submittingSet.has(req.id));
    const isChecked = validSelectedIds.includes(req.id);
    const isImageFamily = isImageRequirement(req);
    const progress = describeGenProgress(req, submittingSet.has(req.id));
    const promptVal = promptsByReq[req.id] ?? '';
    const promptOpen = Boolean(promptOpenByReq[req.id] || promptVal.trim());
    const reuseOpen = Boolean(reuseOpenByReq[req.id]);
    const unpromotedCandidates = req.candidates.filter((c) => c.id !== req.bound_asset?.id);

    const phaseMeta: Record<CardPhase, { label: string; tone: string }> = {
      pending: { label: '待准备', tone: 'warn' },
      generating: { label: '生成中', tone: 'busy' },
      candidate: { label: '待确认选用', tone: 'warn' },
      bound: { label: '已定稿', tone: 'ok' },
      declined: { label: '已跳过', tone: '' },
    };
    const badge = phaseMeta[phase];
    const sheetSuffix =
      req.family === 'character' && characterSheetMode
        ? '（两视图）'
        : req.family === 'scene' && sceneSheetMode
          ? '（四视图）'
          : '';
    const generateBtnText =
      busyKey === `gen:${req.id}`
        ? '提交中…'
        : phase === 'generating'
          ? '生成中…'
          : phase === 'pending'
            ? `${engineShort} 生成${sheetSuffix}`
            : `${engineShort} 重新生成${sheetSuffix}`;

    const shotLabels = req.shot_ids.map((id) => shotCodeMap.get(id) ?? id.slice(0, 6));
    const shownShots = shotLabels.slice(0, 4);
    const extraShotCount = Math.max(0, shotLabels.length - shownShots.length);

    return (
      <article
        key={req.id}
        className={`m4-mat-card m4-card-phase-${phase} ${isChecked ? 'selected' : ''} ${phase === 'declined' ? 'is-declined' : ''}`}
      >
        <div className="m4-ep-head">
          <div className="m4-req-title-row">
            {phase !== 'declined' && (
              <input
                type="checkbox"
                checked={isChecked}
                disabled={busyKey !== null}
                aria-label={`选择需求 ${req.entity_name}`}
                onChange={(e) => toggleSelectReq(req.id, e.target.checked)}
              />
            )}
            <span className="m4-family-pill">{FAMILY_LABELS[req.family] ?? req.family}</span>
            <div>
              <strong>{req.entity_name}</strong>
              {req.variant_name && <span className="m4-footer-note"> · {req.variant_name}</span>}
            </div>
          </div>
          <span className={`m4-badge ${badge.tone}`}>{badge.label}</span>
        </div>

        {isImageFamily && phase !== 'declined' && <div className="m4-prompt-card">
          <div className="m4-toolbar">
            <span className={`m4-badge ${req.compiled_prompt ? 'ok' : ''}`}>
              {req.compiled_prompt?.user_edited ? '已手动锁定' : req.compiled_prompt ? '已深度解析' : '待解析'}
            </span>
            <button type="button" className="btn-text" disabled={busyKey !== null}
              onClick={() => void handleCompilePrompts([req.id], Boolean(req.compiled_prompt))}>
              {req.compiled_prompt ? '重新解析' : '解析此项'}
            </button>
          </div>
          {req.compiled_prompt && <CompiledPromptEditor key={req.compiled_prompt.prompt_sha256}
            compiled={req.compiled_prompt} disabled={busyKey !== null}
            onSave={(positive, negative) => void handleSaveCompiledPrompt(req, positive, negative)} />}
        </div>}

        <div className="m4-shot-pill-row">
          <span className="m4-footer-note">关联镜头：</span>
          {shownShots.length === 0 ? (
            <span className="m4-footer-note">暂未指定（定稿后可在步骤 3 绑定）</span>
          ) : (
            <>
              {shownShots.map((code) => (
                <span key={code} className="m4-shot-chip">
                  {code}
                </span>
              ))}
              {extraShotCount > 0 && <span className="m4-footer-note">等共 {shotLabels.length} 镜</span>}
            </>
          )}
        </div>

        {req.description && (
          <p className="m4-req-desc" title={req.description}>
            {req.description}
          </p>
        )}

        {/* Phase: Generating progress */}
        {progress && (
          <div className="m4-mat-progress" role="status" aria-live="polite">
            <div className="m4-mat-progress-head">
              <span className={`m4-badge ${progress.tone}`}>{progress.label}</span>
              {req.pending_task_id && (
                <span className="m4-footer-note">任务 {req.pending_task_id.slice(0, 8)}…</span>
              )}
            </div>
            {progress.working && (
              <div
                className="m4-run-progress-bar m4-material-progress-bar"
                role="progressbar"
                aria-label={`${req.entity_name} 素材生成进度`}
              >
                <i />
              </div>
            )}
          </div>
        )}

        {/* Phase: Bound master preview */}
        {req.bound_asset && (
          <div className="m4-bound-box">
            {req.bound_asset.content_type.startsWith('image/') && (
              <ImagePreview
                thumbnail={req.bound_asset.media_url}
                original={req.bound_asset.media_url}
                label={req.entity_name}
                buttonClassName="m4-thumb-btn"
                imgClassName="m4-thumb-lg"
              />
            )}
            {req.bound_asset.content_type.startsWith('video/') && req.bound_asset.media_url && (
              <video
                controls
                preload="metadata"
                src={req.bound_asset.media_url}
                style={{ width: 160, maxWidth: '100%' }}
                aria-label={`${req.entity_name} 视频预览`}
              />
            )}
            <div className="m4-bound-meta">
              <div className="m4-bound-title">
                <CheckCircle2 size={14} aria-hidden="true" /> 已定稿 · 已自动绑定至 {req.shot_ids.length} 镜
              </div>
              <div className="m4-footer-note">
                {req.bound_asset.filename}
                {req.bound_asset.sheet_mode && SHEET_MODE_LABELS[req.bound_asset.sheet_mode]
                  ? ` · ${SHEET_MODE_LABELS[req.bound_asset.sheet_mode]}`
                  : ''}
                {typeof req.bound_asset.elapsed_seconds === 'number'
                  ? ` · 生成耗时 ${formatElapsedSeconds(req.bound_asset.elapsed_seconds)}`
                  : ''}
                {req.bound_asset.is_mock ? '（Mock）' : ''}
              </div>
            </div>
          </div>
        )}

        {/* Phase: Candidate gallery (primary focus when candidate, comparison strip when bound) */}
        {unpromotedCandidates.length > 0 && (
          <div className="m4-cand-gallery" aria-label={`${req.entity_name} 候选素材`}>
            <div className="m4-footer-note">
              {req.bound_asset ? `另有 ${unpromotedCandidates.length} 张候选可切换采用：` : `已生成 ${unpromotedCandidates.length} 张候选图，点击放大核对后确认采用：`}
            </div>
            <div className="m4-cand-grid">
              {unpromotedCandidates.map((cand) => (
                <div key={cand.id} className="m4-cand-tile">
                  {cand.content_type.startsWith('image/') && (
                    <ImagePreview
                      thumbnail={cand.media_url}
                      original={cand.media_url}
                      label={`${req.entity_name} · ${cand.filename}`}
                      buttonClassName="m4-thumb-btn"
                      imgClassName="m4-thumb-lg"
                    />
                  )}
                  {cand.content_type.startsWith('video/') && cand.media_url && (
                    <video
                      controls
                      preload="metadata"
                      src={cand.media_url}
                      style={{ width: 160, maxWidth: '100%' }}
                      aria-label={`${req.entity_name} 候选视频预览`}
                    />
                  )}
                  <div className="m4-cand-tile-meta">
                    <span
                      className="m4-footer-note"
                      title={typeof cand.provenance?.compiled_appearance === 'string'
                        ? `英文生图描述：${cand.provenance.compiled_appearance}`
                        : undefined}
                    >
                      {cand.source_kind === 'moss_krea2_t2i' || cand.provenance?.image_engine === 'moss_krea2'
                        ? 'MOSS + Krea 2 · '
                        : cand.source_kind === 'qwen_t2i'
                          ? 'Qwen · '
                          : ''}
                      {cand.provenance?.prompt_compiler === 'llm'
                        ? 'LLM 英文编译 · '
                        : cand.provenance?.prompt_compiler === 'source_anchor'
                          ? '源文档锚点 · '
                          : ''}
                      {cand.sheet_mode && SHEET_MODE_LABELS[cand.sheet_mode]
                        ? `${SHEET_MODE_LABELS[cand.sheet_mode]} · `
                        : ''}
                      {typeof cand.elapsed_seconds === 'number'
                        ? `生成耗时 ${formatElapsedSeconds(cand.elapsed_seconds)}`
                        : cand.filename}
                      {cand.is_mock ? ' · Mock' : ''}
                    </span>
                    <button
                      type="button"
                      className="btn-primary m4-btn-sm"
                      disabled={busyKey !== null}
                      onClick={() => void handlePromote(cand.id, req.id)}
                    >
                      {busyKey === `promote:${cand.id}` ? '采用中…' : '确认采用'}
                    </button>
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}

        {/* Hidden file input per card */}
        <input
          type="file"
          hidden
          accept="image/*,audio/*,video/*"
          ref={(el) => {
            uploadInputRefs.current[req.id] = el;
          }}
          onChange={(e) => {
            void handleUploadForReq(req, e.target.files?.[0] ?? null);
            e.target.value = '';
          }}
        />

        {/* Optional custom prompt (collapsed by default) */}
        {isImageFamily && phase !== 'declined' && promptOpen && (
          <div className="m4-toolbar">
            <input
              className="m4-input"
              aria-label={`${req.entity_name} 自定义生图提示词`}
              placeholder={`可选：补充或覆盖 ${engineDisplay} 生图描述（将沿用当前选定的 ${engineDisplay} 工作流生产）`}
              value={promptVal}
              onChange={(e) => setPromptsByReq((prev) => ({ ...prev, [req.id]: e.target.value }))}
            />
          </div>
        )}

        {/* Action row: single non-redundant set per card phase */}
        {phase === 'declined' ? (
          <div className="m4-toolbar">
            <button
              type="button"
              className="btn-secondary m4-btn-sm"
              disabled={busyKey !== null}
              onClick={() => void handleRestore(req)}
            >
              <RotateCcw size={13} aria-hidden="true" /> 恢复到待准备
            </button>
          </div>
        ) : (
          <div className="m4-card-actions">
            {isImageFamily ? (
              <button
                type="button"
                className={phase === 'pending' ? 'btn-primary m4-btn-sm' : 'btn-secondary m4-btn-sm'}
                disabled={busyKey !== null || Boolean(req.pending_task_id)}
                onClick={() => void handleGenerate(req)}
              >
                <Sparkles size={13} aria-hidden="true" /> {generateBtnText}
              </button>
            ) : (
              <button
                type="button"
                className={phase === 'pending' ? 'btn-primary m4-btn-sm' : 'btn-secondary m4-btn-sm'}
                disabled={busyKey !== null}
                onClick={() => uploadInputRefs.current[req.id]?.click()}
              >
                <Upload size={13} aria-hidden="true" /> 本地上传
              </button>
            )}

            {isImageFamily && (
              <button
                type="button"
                className="btn-secondary m4-btn-sm"
                disabled={busyKey !== null}
                onClick={() => uploadInputRefs.current[req.id]?.click()}
              >
                <Upload size={13} aria-hidden="true" /> {phase === 'bound' ? '本地替换' : '本地上传'}
              </button>
            )}

            <button
              type="button"
              className="btn-secondary m4-btn-sm"
              disabled={busyKey !== null}
              onClick={() => setCenterPickerReq(req)}
            >
              <FolderSearch size={13} aria-hidden="true" /> {phase === 'bound' ? '素材库替换' : '素材库选用'}
            </button>

            {req.reusable_assets.length > 0 && (
              <button
                type="button"
                className="btn-secondary m4-btn-sm"
                disabled={busyKey !== null}
                onClick={() => setReuseOpenByReq((prev) => ({ ...prev, [req.id]: !prev[req.id] }))}
              >
                复用已有
              </button>
            )}

            {isImageFamily && (
              <button
                type="button"
                className="m4-link-btn"
                onClick={() => setPromptOpenByReq((prev) => ({ ...prev, [req.id]: !prev[req.id] }))}
              >
                {promptOpen ? '收起提示词' : '自定义提示词'}
              </button>
            )}

            <button
              type="button"
              className="m4-link-btn m4-link-muted"
              disabled={busyKey !== null}
              onClick={() => void handleDecline(req.id)}
            >
              跳过
            </button>
          </div>
        )}

        {/* Inline reuse selector (only when user clicks 复用已有) */}
        {reuseOpen && req.reusable_assets.length > 0 && phase !== 'declined' && (
          <div className="m4-toolbar m4-reuse-row">
            <select
              className="m4-input"
              aria-label={`选择 ${req.entity_name} 可复用主素材`}
              style={{ maxWidth: 220 }}
              value={reuseByReq[req.id] ?? ''}
              onChange={(e) => setReuseByReq((prev) => ({ ...prev, [req.id]: e.target.value }))}
            >
              <option value="">选择本片已有同类主素材…</option>
              {req.reusable_assets.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.entity_name} ({a.filename})
                </option>
              ))}
            </select>
            <button
              type="button"
              className="btn-secondary m4-btn-sm"
              disabled={busyKey !== null || !reuseByReq[req.id]}
              onClick={() => void handleReuse(req.id)}
            >
              确认复用
            </button>
          </div>
        )}
      </article>
    );
  };

  return (
    <section className="m4-panel" aria-label="素材生成">
      {/* Header + Command Bar */}
      <div className="m4-panel-head">
        <div>
          <h2>② 素材生成</h2>
          <p className="m4-panel-desc">
            按「定基调 → 备素材 → 核对镜头绑定」三步完成人物 / 场景 / 道具定稿；每镜具备至少 1 张已定稿图片参考即可进入排片。
          </p>
        </div>
        <span className={`m4-badge ${stage?.done ? 'ok' : 'warn'}`}>
          {shotsTotal > 0
            ? `镜头就绪 ${shotsReady} / ${shotsTotal} · 素材定稿 ${phaseCounts.bound} / ${activeRequirements.length}`
            : `素材定稿 ${phaseCounts.bound} / ${activeRequirements.length} 项`}
        </span>
      </div>

      <div className="m4-toolbar m4-prompt-toolbar">
        <button type="button" className="btn-secondary" disabled={busyKey !== null || !activeRequirements.some(isImageRequirement)}
          onClick={() => void handleCompilePrompts(activeRequirements.filter(isImageRequirement).map((req) => req.id))}>
          一键深度解析并写入生图提示词
        </button>
        {promptCompileReport && <span role="status">{promptCompileReport}</span>}
      </div>

      <div className="m4-command-strip" role="status" aria-label="素材准备总览">
        <div className="m4-command-metrics">
          <span>
            <strong>素材定稿</strong> {phaseCounts.bound} / {activeRequirements.length}（人物 {familyCounts.character} · 场景{' '}
            {familyCounts.scene} · 道具 {familyCounts.prop}）
          </span>
          <span>
            <strong>待确认候选</strong> {phaseCounts.candidate} 项
          </span>
          <span>
            <strong>镜头就绪</strong> {shotsReady} / {shotsTotal} 镜
          </span>
        </div>
        <div className="m4-toolbar">
          {stage?.done && (
            <button type="button" className="btn-primary m4-btn-sm" onClick={onNextStage}>
              所有镜头就绪 · 下一步：排片生产
            </button>
          )}
        </div>
      </div>

      {stage && stage.blockers.length > 0 && (
        <div className="m4-blocker-box" role="status">
          {stage.blockers.slice(0, 5).map((b, idx) => (
            <div key={`${b.code}-${idx}`}>• {b.message}</div>
          ))}
          {stage.blockers.length > 5 && (
            <div className="m4-footer-note">另有 {stage.blockers.length - 5} 项待处理，详见下方步骤 3。</div>
          )}
        </div>
      )}

      {loading && !state ? (
        <div className="m4-empty-box">正在加载四阶素材工作台…</div>
      ) : (
        <>
          {/* Global live generation banner */}
          {(hasActiveGeneration || pendingStatuses.length > 0) && (
            <div className="m4-run-progress" role="status" aria-live="polite" aria-label="素材生成进度">
              <strong>
                {submittingGenIds.length > 0
                  ? `正在提交素材生成任务（${submittingGenIds.length} 项）…`
                  : hasActiveGeneration
                    ? '素材生成进行中'
                    : '素材生图结果待核对'}
              </strong>
              {generationSummary && <div className="m4-footer-note">{generationSummary}</div>}
              {hasActiveGeneration && (
                <div
                  className="m4-run-progress-bar m4-material-progress-bar"
                  role="progressbar"
                  aria-label="素材生成总进度"
                >
                  <i />
                </div>
              )}
            </div>
          )}

          {/* STEP 1: Visual tone & multi-view specs (collapsible into 1-line summary once applied) */}
          <div className="m4-ep-card m4-step-card">
            <div className="m4-ep-head">
              <div className="m4-toolbar">
                <span className="m4-step-num">步骤 1</span>
                <strong>设定画风与出图规格</strong>
                <span className="m4-footer-note">当前生效：{toneSummaryText}</span>
                {styleDirty && <span className="m4-badge warn">有未保存更改</span>}
              </div>
              <button
                type="button"
                className="btn-secondary m4-btn-sm"
                onClick={() => setSpecExpandedOverride(!specExpanded)}
              >
                <SlidersHorizontal size={13} aria-hidden="true" /> {specExpanded ? '收起规格' : '调整画风与规格'}
              </button>
            </div>

            {specExpanded && (
              <div className="m4-step1-body">
                <div role="region" aria-label="导演风格设置" className="m4-step1-row">
                  <div className="m4-toolbar">
                    <label className="m4-source-field">
                      影片类型
                      <select
                        className="m4-input"
                        aria-label="选择影片类型"
                        value={filmType}
                        disabled={busyKey !== null}
                        onChange={(e) => { styleEditedRef.current = true; setFilmType(e.target.value as '' | 'live_action' | 'animation'); }}
                      >
                        <option value="">跟随默认（未指定）</option>
                        <option value="live_action">真人实拍（live_action）</option>
                        <option value="animation">动画（animation）</option>
                      </select>
                    </label>
                    <label className="m4-source-field">
                      导演风格
                      <select
                        className="m4-input"
                        aria-label="选择导演风格"
                        value={styleProfileId}
                        disabled={busyKey !== null}
                        onChange={(e) => { styleEditedRef.current = true; setStyleProfileId(e.target.value); }}
                      >
                        <option value="">不使用导演风格（中性基线）</option>
                        {(state?.available_director_styles ?? []).map((opt) => (
                          <option key={opt.id} value={opt.id}>
                            {opt.name_zh}（{opt.id}）
                          </option>
                        ))}
                      </select>
                    </label>
                    <label className="m4-source-field">
                      风格强度
                      <select
                        className="m4-input"
                        aria-label="导演风格强度"
                        value={styleStrength}
                        disabled={busyKey !== null || !styleProfileId}
                        onChange={(e) => { styleEditedRef.current = true; setStyleStrength(e.target.value as 'subtle' | 'balanced' | 'strong'); }}
                      >
                        <option value="subtle">轻度（subtle）</option>
                        <option value="balanced">均衡（balanced）</option>
                        <option value="strong">强烈（strong）</option>
                      </select>
                    </label>
                    <button
                      type="button"
                      className={styleDirty ? 'btn-primary' : 'btn-secondary'}
                      disabled={busyKey !== null}
                      onClick={() => void handleSaveDirectorStyle()}
                    >
                      {busyKey === 'director-style' ? '保存中…' : '应用导演风格'}
                    </button>
                  </div>
                  {state?.director_style?.summary_zh && (
                    <div className="m4-footer-note">{state.director_style.summary_zh}</div>
                  )}
                </div>

                <div role="region" aria-label="素材生图工作流选择" className="m4-step1-row">
                  <ImageEngineSelector
                    engine={imageEngine}
                    onEngineChange={handleEngineChange}
                    params={mossParams}
                    onParamsChange={handleMossParamsChange}
                    disabled={busyKey !== null}
                  />
                  {llmOptions.length > 0 && (
                    <div className="m4-toolbar" style={{ marginTop: 8, flexWrap: 'wrap', gap: 10 }}>
                      <label className="m4-req-check">
                        <input
                          type="checkbox"
                          checked={useLlmPrompt}
                          disabled={busyKey !== null}
                          onChange={(e) => setUseLlmPrompt(e.target.checked)}
                        />
                        <span>LLM 视觉提示词编译（自动理解描述/自定义提示词并区分单人/群像）</span>
                      </label>
                      {useLlmPrompt && (
                        <select
                          className="m4-input"
                          aria-label="选择素材提示词编译模型"
                          style={{ maxWidth: 260 }}
                          value={llmProfileId}
                          disabled={busyKey !== null}
                          onChange={(e) => setLlmProfileId(e.target.value)}
                        >
                          {llmOptions.map((opt) => (
                            <option key={opt.id} value={opt.id}>
                              {opt.name} · {opt.model}{opt.is_local ? '（本机）' : '（远端）'}
                            </option>
                          ))}
                        </select>
                      )}
                    </div>
                  )}
                </div>

                <div role="region" aria-label="多视图定妆照与场景四视图选项" className="m4-step1-row">
                  <CharacterSheetToggle
                    checked={characterSheetMode}
                    onChange={setCharacterSheetMode}
                    sceneChecked={sceneSheetMode}
                    onSceneChange={setSceneSheetMode}
                    disabled={busyKey !== null}
                  />
                </div>
              </div>
            )}
          </div>

          {/* STEP 2: Main material studio */}
          <div className="m4-ep-card m4-step-card">
            <div className="m4-ep-head">
              <div className="m4-toolbar">
                <span className="m4-step-num">步骤 2</span>
                <strong>准备本片素材（活跃 {activeRequirements.length} 项）</strong>
              </div>
              <button
                type="button"
                className="btn-secondary m4-btn-sm"
                disabled={busyKey !== null || !state?.confirmed_revision}
                onClick={() => handleOpenAddModal()}
              >
                <Plus size={14} aria-hidden="true" /> 新增素材
              </button>
            </div>

            {/* Category Tabs + Phase Filters */}
            <div className="m4-filter-bar">
              <div className="m4-mode-tabs" role="tablist" aria-label="按分类筛选素材">
                {(
                  [
                    ['all', `全部 (${activeRequirements.length})`],
                    ['character', `人物 (${familyCounts.character})`],
                    ['scene', `场景 (${familyCounts.scene})`],
                    ['prop', `道具 (${familyCounts.prop})`],
                    ...(familyCounts.voice > 0 ? [['voice', `音色 (${familyCounts.voice})`]] : []),
                    ['reference_video', `视频 (${familyCounts.reference_video})`],
                  ] as Array<[FamilyFilter, string]>
                ).map(([key, label]) => (
                  <button
                    key={key}
                    type="button"
                    role="tab"
                    aria-selected={familyFilter === key}
                    className={`m4-mode-tab ${familyFilter === key ? 'active' : ''}`}
                    onClick={() => setFamilyFilter(key)}
                  >
                    {label}
                  </button>
                ))}
              </div>

              <div className="m4-phase-pills" role="group" aria-label="按进度筛选素材">
                {(
                  [
                    ['all', '全部进度'],
                    ['pending', `待准备 (${phaseCounts.pending})`],
                    ['generating', `生成中 (${phaseCounts.generating})`],
                    ['candidate', `待确认 (${phaseCounts.candidate})`],
                    ['bound', `已定稿 (${phaseCounts.bound})`],
                  ] as Array<[PhaseFilter, string]>
                ).map(([key, label]) => (
                  <button
                    key={key}
                    type="button"
                    className={`m4-pill-btn ${phaseFilter === key ? 'active' : ''}`}
                    onClick={() => setPhaseFilter(key)}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>

            {/* Smart Action Bar: either contextual selection actions OR direct one-click primary actions */}
            {activeRequirements.length > 0 && (
              <div className="m4-batch-bar" role="region" aria-label="归并素材批量操作">
                <label className="m4-req-check">
                  <input
                    type="checkbox"
                    checked={allVisibleSelected}
                    disabled={busyKey !== null || visibleRequirements.length === 0}
                    aria-label="全选归并素材需求"
                    onChange={(e) => toggleSelectVisible(e.target.checked)}
                  />
                  全选当前（{visibleRequirements.length}）
                </label>

                {validSelectedIds.length > 0 ? (
                  <>
                    <span className="m4-badge busy">已选 {validSelectedIds.length} 项</span>
                    <button
                      type="button"
                      className="btn-primary m4-btn-sm"
                      disabled={busyKey !== null}
                      onClick={() =>
                        void runBatchRequirements('generate', validSelectedIds, {
                          clearSelection: true,
                          label: 'AI 生成所选',
                        })
                      }
                    >
                      AI 生成所选
                    </button>
                    <button
                      type="button"
                      className="btn-secondary m4-btn-sm"
                      disabled={busyKey !== null}
                      onClick={() =>
                        void runBatchRequirements('promote_latest', validSelectedIds, {
                          clearSelection: true,
                          label: '采用所选最新候选',
                        })
                      }
                    >
                      采用最新候选
                    </button>
                    <button
                      type="button"
                      className="btn-secondary m4-btn-sm"
                      disabled={busyKey !== null}
                      onClick={() =>
                        void runBatchRequirements('decline', validSelectedIds, {
                          clearSelection: true,
                          label: '跳过所选素材',
                        })
                      }
                    >
                      跳过所选
                    </button>
                    <button
                      type="button"
                      className="m4-link-btn m4-link-muted"
                      disabled={busyKey !== null}
                      onClick={() => setSelectedReqIds([])}
                    >
                      取消选择
                    </button>
                  </>
                ) : (
                  <div className="m4-toolbar" style={{ marginLeft: 'auto' }}>
                    <button
                      type="button"
                      className="btn-primary"
                      disabled={busyKey !== null || autoAiGenerateIds.length === 0}
                      onClick={() =>
                        void runBatchRequirements('generate', autoAiGenerateIds, {
                          label: '一键 AI 生成待准备',
                        })
                      }
                    >
                      <Sparkles size={14} aria-hidden="true" />{' '}
                      {busyKey === 'batch:generate' && submittingGenIds.length > 0
                        ? '正在启动 AI 生成…'
                        : `一键 AI 生成待准备（${autoAiGenerateIds.length} 项）`}
                    </button>
                    {promoteReadyIds.length > 0 && (
                      <button
                        type="button"
                        className="btn-secondary"
                        disabled={busyKey !== null}
                        onClick={() =>
                          void runBatchRequirements('promote_latest', promoteReadyIds, {
                            label: '一键采用全部候选',
                          })
                        }
                      >
                        一键采用全部候选（{promoteReadyIds.length} 项）
                      </button>
                    )}
                  </div>
                )}
              </div>
            )}

            {/* Cards Grid */}
            {activeRequirements.length === 0 ? (
              <div className="m4-empty-box">
                当前活跃素材需求为 0 项；可点击右上角「+ 新增素材」补充人物、场景、道具、音色或视频参考，或展开下方已跳过项恢复。
              </div>
            ) : visibleRequirements.length === 0 ? (
              <div className="m4-empty-box">
                当前筛选条件下暂无素材。
                <button
                  type="button"
                  className="m4-link-btn"
                  style={{ marginLeft: 8 }}
                  onClick={() => {
                    setFamilyFilter('all');
                    setPhaseFilter('all');
                  }}
                >
                  重置筛选
                </button>
              </div>
            ) : (
              <div className="m4-mat-grid">{visibleRequirements.map((req) => renderRequirementCard(req))}</div>
            )}

            {/* Video references: always available, independent of requirement cards */}
            <div className="m4-shot-ref-panel" role="region" aria-label="视频参考">
              <div className="m4-toolbar">
                <strong>视频参考（{videoAssets.length} 条）</strong>
                <span className="m4-footer-note">
                  单镜最多 {videoSlotLimit} 条，单条 2–15 秒；默认整段、默认静音，只有勾选「保留原声」的片段才把原声送入 H3。
                </span>
              </div>
              <div className="m4-toolbar">
                <label className="btn-secondary m4-btn-sm m4-file-btn">
                  <Upload size={12} aria-hidden="true" /> 上传视频参考
                  <input
                    type="file"
                    accept="video/*"
                    aria-label="上传视频参考"
                    hidden
                    disabled={busyKey !== null || !state?.confirmed_revision}
                    onChange={(e) => {
                      void handleUploadVideoReference(e.target.files?.[0] ?? null);
                      e.target.value = '';
                    }}
                  />
                </label>
                <button
                  type="button"
                  className="btn-secondary m4-btn-sm"
                  disabled={busyKey !== null || !state?.confirmed_revision}
                  onClick={() => setVideoCenterPickerOpen(true)}
                >
                  <FolderSearch size={12} aria-hidden="true" /> 从素材中心选用视频
                </button>
              </div>
              {videoAssets.length === 0 ? (
                <div className="m4-footer-note">
                  还没有视频参考。上传或从素材中心选用后，可在此预览、裁剪片段、确认采用并绑定到镜头。
                </div>
              ) : (
                <div className="m4-cand-list">
                  {videoAssets.map((asset) => {
                    const hasAudio = asset.provenance?.has_audio === true;
                    const clipInfo = (asset.provenance?.video_clip ?? null) as
                      | { start_s?: number; end_s?: number; keep_audio?: boolean; trimmed?: boolean }
                      | null;
                    return (
                      <div key={asset.id} className="m4-cand-row">
                        {asset.media_url && (
                          <video
                            controls
                            preload="metadata"
                            src={asset.media_url}
                            style={{ width: 180, maxWidth: '100%' }}
                            aria-label={`${asset.entity_name} 视频预览`}
                          />
                        )}
                        <span className="m4-footer-note">
                          {asset.entity_name}
                          {asset.variant_name ? ` · ${asset.variant_name}` : ''}
                          {asset.filename ? ` · ${asset.filename}` : ''}
                          {' · '}
                          {asset.duration_s !== null ? `${Number(asset.duration_s).toFixed(2)} 秒` : '时长未探测'}
                          {asset.width && asset.height ? ` · ${asset.width}×${asset.height}` : ''}
                          {' · '}
                          原声：{hasAudio ? '有' : '无'}
                          {' · '}
                          来源：{videoSourceLabels[asset.source_kind] ?? asset.source_kind}
                          {clipInfo?.keep_audio ? ' · 已保留原声（会送入 H3）' : ''}
                          {' · '}
                          {asset.status === 'promoted' ? '已定稿' : '待确认'}
                        </span>
                        <div className="m4-toolbar">
                          <button
                            type="button"
                            className="btn-secondary m4-btn-sm"
                            disabled={busyKey !== null}
                            onClick={() => setClipAsset(asset)}
                          >
                            裁剪片段
                          </button>
                          {asset.status !== 'promoted' && (
                            <button
                              type="button"
                              className="btn-primary m4-btn-sm"
                              disabled={busyKey !== null}
                              onClick={() => void handlePromote(asset.id)}
                            >
                              确认采用
                            </button>
                          )}
                          {asset.status === 'promoted' && (
                            <select
                              className="m4-input"
                              style={{ maxWidth: 220 }}
                              aria-label={`把视频参考 ${asset.entity_name} 绑定到镜头`}
                              value=""
                              disabled={busyKey !== null || shots.length === 0}
                              onChange={(e) => {
                                const shotId = e.target.value;
                                if (!shotId) return;
                                const shot = shots.find((s) => s.id === shotId);
                                if (!shot) return;
                                void handleAddShotBinding(
                                  shot.id,
                                  shot.bindings,
                                  asset.id,
                                  shot.reference_manifest_sha256,
                                );
                              }}
                            >
                              <option value="">绑定到镜头…</option>
                              {shots.map((s) => (
                                <option key={s.id} value={s.id}>
                                  {s.shot_code}（已绑 {s.bindings.length} 项）
                                </option>
                              ))}
                            </select>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>

            {/* Legacy orphan unpromoted uploads (shown only if present) */}
            {orphanUnpromotedAssets.length > 0 && (
              <div className="m4-cand-list">
                <div className="m4-footer-note">其他已上传待确认素材（{orphanUnpromotedAssets.length} 项）：</div>
                {orphanUnpromotedAssets.map((a) => (
                  <div key={a.id} className="m4-cand-row">
                    <span className="m4-footer-note">
                      [{FAMILY_LABELS[a.family] ?? a.family}] {a.entity_name} · {a.filename}
                    </span>
                    <button
                      type="button"
                      className="btn-primary m4-btn-sm"
                      disabled={busyKey !== null}
                      onClick={() => void handlePromote(a.id)}
                    >
                      确认采用
                    </button>
                  </div>
                ))}
              </div>
            )}

            {/* Collapsed Declined Drawer */}
            {declinedRequirements.length > 0 && (
              <div className="m4-declined-drawer" role="region" aria-label="已跳过">
                <button
                  type="button"
                  className="m4-drawer-toggle"
                  aria-expanded={declinedExpanded}
                  onClick={() => setDeclinedExpanded((prev) => !prev)}
                >
                  {declinedExpanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                  <span>已跳过的素材（{declinedRequirements.length} 项）</span>
                  <span className="m4-footer-note">{declinedExpanded ? '收起' : '展开查看或恢复'}</span>
                </button>
                {declinedExpanded && (
                  <div className="m4-mat-grid" style={{ marginTop: 10 }}>
                    {declinedRequirements.map((req) => renderRequirementCard(req))}
                  </div>
                )}
              </div>
            )}
          </div>

          {/* STEP 3: Per-shot Ref2VA verification (collapsed green strip when all shots ready) */}
          <div className="m4-ep-card m4-step-card">
            <div className="m4-ep-head">
              <div className="m4-toolbar">
                <span className="m4-step-num">步骤 3</span>
                <strong>逐镜 Ref2VA 参考绑定核对</strong>
                <span className={`m4-badge ${allShotsReady ? 'ok' : 'warn'}`}>
                  {allShotsReady ? `全部 ${shotsTotal} 镜已就绪` : `待补绑定 ${unreadyShots.length} / ${shotsTotal} 镜`}
                </span>
              </div>
              <div className="m4-toolbar">
                {step3Expanded && unreadyShots.length > 0 && (
                  <button
                    type="button"
                    className="m4-link-btn"
                    onClick={() => setShowAllShotsInStep3((prev) => !prev)}
                  >
                    {showAllShotsInStep3 ? `仅看待补绑定（${unreadyShots.length} 镜）` : `查看全部 ${shots.length} 镜`}
                  </button>
                )}
                <button
                  type="button"
                  className="btn-secondary m4-btn-sm"
                  onClick={() => setShotsTableExpandedOverride(!step3Expanded)}
                >
                  {step3Expanded ? '收起明细' : '展开逐镜微调'}
                </button>
              </div>
            </div>

            {!step3Expanded ? (
              <div className="m4-ready-strip">
                <CheckCircle2 size={15} aria-hidden="true" />
                <span>
                  全部 {shotsTotal} 个镜头均已绑定必需图片参考（单镜上限：最多 {state?.slot_limits?.image ?? 9} 图 +{' '}
                  {state?.slot_limits?.audio ?? 3} 音频 + {state?.slot_limits?.video ?? 3} 视频
                  {state?.slot_limits?.total ? `，总计 ≤ ${state.slot_limits.total}` : ''}），可直接进入 ③ 排片生产。
                </span>
              </div>
            ) : (
              <div className="m4-table-wrap">
                <table className="m4-table">
                  <thead>
                    <tr>
                      <th style={{ width: '24%' }}>镜头与画面摘要</th>
                      <th style={{ width: '28%' }}>本镜素材缺口（人物 / 场景 / 道具）</th>
                      <th style={{ width: '32%' }}>
                        已绑定参考与补绑（最多 {state?.slot_limits?.image ?? 9} 图 + {state?.slot_limits?.audio ?? 3} 音频 +{' '}
                        {state?.slot_limits?.video ?? 3} 视频
                        {state?.slot_limits?.total ? `，总计 ≤ ${state.slot_limits.total}` : ''}）
                      </th>
                      <th style={{ width: '16%' }}>Ref2VA 状态</th>
                    </tr>
                  </thead>
                  <tbody>
                    {displayedStep3Shots.length === 0 ? (
                      <tr>
                        <td colSpan={4} className="m4-footer-note">
                          暂无镜头记录。
                        </td>
                      </tr>
                    ) : (
                      displayedStep3Shots.map((sh) => {
                        const needs = deriveShotNeeds(sh, requirements, submittingSet);
                        const missingNeeds = needs.filter((n) => n.status !== 'bound');
                        const activeMissingNeeds = missingNeeds.filter((n) => n.status !== 'declined');
                        const missingNamesSummary = activeMissingNeeds
                          .map((n) => `[${FAMILY_LABELS[n.family] ?? n.family}]${n.name}`)
                          .slice(0, 3)
                          .join('、');
                        return (
                          <tr key={sh.id}>
                            <td>
                              <div className="m4-shot-cell-code">
                                <strong>{sh.shot_code}</strong>
                                <span className="m4-footer-note">{sh.target_seconds}s</span>
                              </div>
                              {sh.summary ? (
                                <div className="m4-shot-cell-summary" title={sh.summary}>
                                  {sh.summary}
                                </div>
                              ) : (
                                <div className="m4-footer-note">（无画面摘要）</div>
                              )}
                            </td>
                            <td>
                              {needs.length === 0 ? (
                                <div className="m4-shot-gap-empty">
                                  <span className="m4-badge warn">分镜未标明人物 / 场景 / 道具</span>
                                  <span className="m4-footer-note">
                                    请对照左侧画面，从右侧绑定一张人物/场景/道具图，或点击下方「为本镜新增素材」。
                                  </span>
                                </div>
                              ) : (
                                <div className="m4-shot-gap-list">
                                  {needs.map((need) => (
                                    <div key={need.key} className="m4-shot-gap-item">
                                      <span
                                        className={`m4-badge ${
                                          need.status === 'bound'
                                            ? 'ok'
                                            : need.status === 'generating'
                                              ? 'busy'
                                              : 'warn'
                                        }`}
                                      >
                                        [{FAMILY_LABELS[need.family] ?? need.family}] {need.name} ·{' '}
                                        {SHOT_NEED_STATUS_LABEL[need.status]}
                                      </span>
                                      {need.status === 'ready_to_bind' && need.readyAssetId && (
                                        <button
                                          type="button"
                                          className="btn-secondary m4-btn-sm"
                                          disabled={busyKey !== null}
                                          onClick={() =>
                                            void handleAddShotBinding(
                                              sh.id,
                                              sh.bindings,
                                              need.readyAssetId!,
                                              sh.reference_manifest_sha256,
                                            )
                                          }
                                        >
                                          一键绑定
                                        </button>
                                      )}
                                      {(need.status === 'pending' || need.status === 'candidate') && (
                                        <button
                                          type="button"
                                          className="m4-link-btn"
                                          onClick={() => {
                                            setFamilyFilter(
                                              need.family === 'character' || need.family === 'scene' || need.family === 'prop'
                                                ? need.family
                                                : 'all',
                                            );
                                            setPhaseFilter(need.status === 'candidate' ? 'candidate' : 'pending');
                                          }}
                                        >
                                          去步骤 2 处理
                                        </button>
                                      )}
                                    </div>
                                  ))}
                                </div>
                              )}
                            </td>
                            <td>
                              <div className="m4-shot-bind-col">
                                <div className="m4-toolbar">
                                  {sh.bindings.length === 0 ? (
                                    <span className="m4-footer-note">当前尚未绑定参考图</span>
                                  ) : (
                                    sh.bindings.map((b) => (
                                      <span key={b.id} className="m4-badge ok">
                                        {b.h3_label ? `${b.h3_label} ` : ''}
                                        [{FAMILY_LABELS[b.asset?.family ?? ''] ?? b.use_as}]{' '}
                                        {b.role_label || b.asset?.entity_name}
                                        <button
                                          type="button"
                                          className="m4-chip-x"
                                          aria-label={`移除 ${b.role_label}`}
                                          onClick={() =>
                                            void handleRemoveShotBinding(
                                              sh.id,
                                              sh.bindings,
                                              b.asset_version_id,
                                              sh.reference_manifest_sha256,
                                            )
                                          }
                                        >
                                          ×
                                        </button>
                                      </span>
                                    ))
                                  )}
                                </div>
                                <div className="m4-toolbar">
                                  <select
                                    className="m4-input"
                                    style={{ flex: '1 1 170px' }}
                                    aria-label={`为镜头 ${sh.shot_code} 绑定主素材`}
                                    value=""
                                    disabled={busyKey !== null || promotedAssets.length === 0}
                                    onChange={(e) => {
                                      if (e.target.value) {
                                        void handleAddShotBinding(
                                          sh.id,
                                          sh.bindings,
                                          e.target.value,
                                          sh.reference_manifest_sha256,
                                        );
                                      }
                                    }}
                                  >
                                    <option value="">＋ 绑定已定稿主素材…</option>
                                    {promotedAssets
                                      .filter((a) => !sh.bindings.some((b) => b.asset_version_id === a.id))
                                      .map((a) => (
                                        <option key={a.id} value={a.id}>
                                          [{FAMILY_LABELS[a.family] ?? a.family}] {a.entity_name} ({a.filename})
                                        </option>
                                      ))}
                                  </select>
                                  <button
                                    type="button"
                                    className="btn-secondary m4-btn-sm"
                                    disabled={busyKey !== null || !state?.confirmed_revision}
                                    onClick={() =>
                                      handleOpenAddModal({
                                        shotIds: [sh.id],
                                        family: missingNeeds[0]?.family === 'character'
                                          ? 'character'
                                          : missingNeeds[0]?.family === 'prop'
                                            ? 'prop'
                                            : 'scene',
                                        description: sh.summary || '',
                                      })
                                    }
                                  >
                                    <Plus size={12} aria-hidden="true" /> 为本镜新增
                                  </button>
                                </div>
                              </div>
                            </td>
                            <td>
                              {sh.ref2va_ready ? (
                                <span className="m4-badge ok">Ref2VA 就绪</span>
                              ) : (
                                <div className="m4-shot-gap-empty">
                                  <span className="m4-badge warn">
                                    {missingNamesSummary
                                      ? `缺参考图（待补：${missingNamesSummary}）`
                                      : needs.length === 0
                                        ? '缺参考图（分镜未标明类别）'
                                        : missingNeeds.length > 0 && activeMissingNeeds.length === 0
                                          ? '缺参考图（原需求已跳过，请补绑至少 1 张图）'
                                          : sh.ref2va_blocker?.message ?? '缺参考图'}
                                  </span>
                                </div>
                              )}
                            </td>
                          </tr>
                        );
                      })
                    )}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </>
      )}

      {/* Footer Action Bar */}
      <div className="m4-footer-bar">
        <span className="m4-footer-note">
          {stage?.done
            ? `全部 ${shotsTotal} 个镜头已具备 Ref2VA 参考素材，可进入 ③ 排片生产核对提示词并开拍。`
            : '所有素材版本、采用授权与镜头绑定独立存于四阶库；补齐缺参考镜头后即可进入排片生产。'}
        </span>
        <button type="button" className="btn-primary" disabled={!stage?.done} onClick={onNextStage}>
          下一步：排片生产
        </button>
      </div>

      {/* Single Public Asset Center Picker Modal */}
      {centerPickerReq && (
        <AssetCenterPicker
          title={`从素材中心导入 · ${centerPickerReq.entity_name}`}
          kicker="素材来源"
          emptyHint="素材中心还没有可分配的已晋升素材。先在素材中心生成、审核并晋升，再回来导入。"
          fetchItems={async (q) => (await searchM4Library(projectId, { query: q })).items}
          display={(item) => ({
            key: item.library_version_id,
            title: item.title,
            subtitle: `${item.content_sha256.slice(0, 8)} · ${item.category}`,
            mediaUrl: item.media_url,
          })}
          onPick={(item) => void handlePickFromCenter(item)}
          onClose={() => setCenterPickerReq(null)}
        />
      )}

      {/* Video reference: pick an existing video from the public Asset Center */}
      {videoCenterPickerOpen && (
        <AssetCenterPicker
          title="从素材中心选用视频参考"
          kicker="视频参考"
          emptyHint="素材中心还没有可用的视频素材。"
          fetchItems={async (q) => (await searchM4Library(projectId, { kind: 'video', query: q })).items}
          display={(item) => ({
            key: item.library_version_id,
            title: item.title,
            subtitle: `${item.content_sha256.slice(0, 8)} · ${item.category}`,
            mediaUrl: item.media_url,
            mediaKind: 'video',
          })}
          onPick={(item) => void handlePickVideoFromCenter(item)}
          onClose={() => setVideoCenterPickerOpen(false)}
        />
      )}

      {/* Immutable video clip derivation */}
      {clipAsset && (
        <VideoClipDialog
          projectId={projectId}
          asset={clipAsset}
          onClose={() => setClipAsset(null)}
          onDone={(result) => void handleVideoClipDone(result)}
          onMessage={(text, kind) => onMessage?.(text, kind === 'info' ? 'success' : kind)}
        />
      )}

      {/* Add Material Requirement Modal */}
      {addModalOpen && (
        <div
          className="m4-modal-backdrop"
          role="presentation"
          onClick={(e) => {
            if (e.target === e.currentTarget && busyKey === null) setAddModalOpen(false);
          }}
        >
          <div className="m4-modal-dialog m4-modal-compact" role="dialog" aria-modal="true" aria-label="新增素材需求">
            <div className="m4-ep-head">
              <strong>+ 新增素材需求</strong>
              <button
                type="button"
                className="btn-secondary m4-btn-sm"
                disabled={busyKey !== null}
                onClick={() => setAddModalOpen(false)}
              >
                关闭
              </button>
            </div>
            <p className="m4-panel-desc">
              新增的素材直接进入本片素材清单，可立即使用 AI 生成、本地上传或从素材中心选用，无需退回①重新冻结分镜。
            </p>
            <div className="m4-form-grid">
              <label className="m4-source-field">
                素材分类
                <select
                  className="m4-input"
                  aria-label="新增素材分类"
                  value={newReqFamily}
                  disabled={busyKey !== null}
                  onChange={(e) =>
                    setNewReqFamily(e.target.value as 'character' | 'scene' | 'prop' | 'voice' | 'reference_video')
                  }
                >
                  <option value="scene">场景（可 AI 生成 / 上传）</option>
                  <option value="prop">道具（可 AI 生成 / 上传）</option>
                  <option value="character">人物（可 AI 生成 / 上传）</option>
                  <option value="voice">音色（上传音频）</option>
                  <option value="reference_video">视频参考（上传视频）</option>
                </select>
              </label>
              <label className="m4-source-field">
                素材名称（必填）
                <input
                  className="m4-input"
                  aria-label="新增素材名称"
                  placeholder="例如：江南石桥 / 油纸伞 / 旁白音色"
                  value={newReqName}
                  disabled={busyKey !== null}
                  onChange={(e) => setNewReqName(e.target.value)}
                />
              </label>
              <label className="m4-source-field">
                服装或状态变体（可选）
                <input
                  className="m4-input"
                  aria-label="新增素材变体"
                  placeholder="例如：雨夜版（可留空）"
                  value={newReqVariant}
                  disabled={busyKey !== null}
                  onChange={(e) => setNewReqVariant(e.target.value)}
                />
              </label>
              <label className="m4-source-field">
                视觉外观描述（可选，AI 生图将自动引用）
                <textarea
                  className="m4-textarea"
                  style={{ minHeight: 72 }}
                  aria-label="新增素材视觉描述"
                  placeholder="例如：青石拱桥，细雨中的古镇河面，两侧暖黄灯笼倒影…"
                  value={newReqDesc}
                  disabled={busyKey !== null}
                  onChange={(e) => setNewReqDesc(e.target.value)}
                />
              </label>
            </div>

            {shots.length > 0 && (
              <div className="m4-shot-picker">
                <div className="m4-ep-head">
                  <span className="m4-footer-note">
                    定稿后自动绑定到以下镜头（已选 {newReqShotIds.length} / {shots.length} 镜）：
                  </span>
                  <div className="m4-toolbar">
                    <button
                      type="button"
                      className="m4-link-btn"
                      onClick={() => setNewReqShotIds(shots.map((s) => s.id))}
                    >
                      全选镜头
                    </button>
                    <button type="button" className="m4-link-btn m4-link-muted" onClick={() => setNewReqShotIds([])}>
                      先不绑定
                    </button>
                  </div>
                </div>
                <div className="m4-toolbar">
                  {shots.map((sh) => {
                    const checked = newReqShotIds.includes(sh.id);
                    return (
                      <label key={sh.id} className={`m4-shot-check ${checked ? 'active' : ''}`}>
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={(e) =>
                            setNewReqShotIds((prev) =>
                              e.target.checked ? [...prev, sh.id] : prev.filter((id) => id !== sh.id),
                            )
                          }
                        />
                        {sh.shot_code}
                      </label>
                    );
                  })}
                </div>
              </div>
            )}

            <div className="m4-footer-bar">
              <button
                type="button"
                className="btn-secondary"
                disabled={busyKey !== null}
                onClick={() => setAddModalOpen(false)}
              >
                取消
              </button>
              <button
                type="button"
                className="btn-primary"
                disabled={busyKey !== null || !newReqName.trim()}
                onClick={() => void handleCreateRequirement()}
              >
                {busyKey === 'create-req' ? '添加中…' : '添加到素材清单'}
              </button>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
