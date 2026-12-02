import { useCallback, useEffect, useRef, useState } from 'react';
import { AssetCenterPicker } from '../../shared/AssetCenterPicker';
import { CharacterSheetToggle } from '../../shared/CharacterSheetToggle';
import { formatElapsedSeconds } from '../../shared/formatElapsed';
import { ImagePreview } from '../../shared/ImagePreview';
import {
  adoptM4LibraryVersion,
  batchM4Requirements,
  declineM4Material,
  fetchM4Materials,
  fetchM4MaterialTask,
  promoteM4Asset,
  putM4ShotBindings,
  searchM4Library,
  selectOrGenerateM4Material,
  setM4DirectorStyle,
  uploadM4Asset,
  type M4AssetVersion,
  type M4LibraryItem,
  type M4MaterialBatchAction,
  type M4MaterialRequirement,
  type M4MaterialSourceChoice,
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

const FAMILY_LABELS: Record<string, string> = {
  character: '人物',
  scene: '场景',
  prop: '道具',
  voice: '音色',
  reference_video: '视频参考',
};

const TERMINAL_TASK_FAILURE_STATUSES = new Set([
  'FAILED',
  'QC_FAILED',
  'BLOCKED_CAPABILITY',
  'CANCELLED',
  'EXPIRED',
]);

function effectiveSourceChoice(req: M4MaterialRequirement): M4MaterialSourceChoice {
  if (req.user_declined || req.status === 'declined') return 'decline';
  if (req.source_choice) return req.source_choice;
  if (req.pending_task_id) return 'generate';
  return '';
}

function isPlannedAiGeneratePending(req: M4MaterialRequirement): boolean {
  return (
    !req.user_declined &&
    effectiveSourceChoice(req) === 'generate' &&
    req.family !== 'voice' &&
    req.family !== 'reference_video' &&
    !req.pending_task_id &&
    !req.bound_asset &&
    req.candidates.length === 0
  );
}

const FILM_TYPE_LABELS: Record<string, string> = {
  live_action: '真人实拍',
  animation: '动画',
};

const SHEET_MODE_LABELS: Record<string, string> = {
  character_sheet: '人物五视图',
  scene_sheet: '场景四视图',
};

function describeGenProgress(
  req: M4MaterialRequirement,
  isSubmitting: boolean,
): { working: boolean; tone: 'busy' | 'warn'; label: string } | null {
  if (isSubmitting) {
    return { working: true, tone: 'busy', label: '正在提交 Qwen 生图任务…' };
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
    if (req.pending_task?.character_sheet_mode && cs?.current_step_label) {
      const done = cs.completed_steps?.length ?? 0;
      const total = cs.total_steps ?? 6;
      return {
        working: true,
        tone: 'busy',
        label: `人物五视图 ${Math.min(done + 1, total)}/${total} · ${cs.current_step_label}`,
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
    const label = req.pending_task?.external_prompt_id ? 'Qwen 已接收出图任务…' : '正在准备 Qwen 出图…';
    return { working: true, tone: 'busy', label };
  }
  return {
    working: true,
    tone: 'busy',
    label: st === 'QUEUED' ? '排队等待出图…' : '正在读取生图任务状态…',
  };
}

function generationTaskStatus(task: M4MaterialRequirement['pending_task']): string {
  const status = task?.status?.toUpperCase() ?? '';
  if (task?.external_outcome === 'UNKNOWN' && status !== 'RECONCILING') return 'UNKNOWN';
  return status;
}

export function MaterialsStagePage({ overview, stage, onRefresh, onNextStage, onMessage }: Props) {
  const projectId = overview.project.id;
  const [state, setState] = useState<M4MaterialsState | null>(null);
  const [loading, setLoading] = useState(true);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [submittingGenIds, setSubmittingGenIds] = useState<string[]>([]);
  const [promptsByReq, setPromptsByReq] = useState<Record<string, string>>({});
  const [reuseByReq, setReuseByReq] = useState<Record<string, string>>({});
  const [selectedReqIds, setSelectedReqIds] = useState<string[]>([]);
  const [batchAction, setBatchAction] = useState<M4MaterialBatchAction>('generate');
  const [styleProfileId, setStyleProfileId] = useState('');
  const [styleStrength, setStyleStrength] = useState<'subtle' | 'balanced' | 'strong'>('balanced');
  const [filmType, setFilmType] = useState<'' | 'live_action' | 'animation'>('');
  const [characterSheetMode, setCharacterSheetMode] = useState(false);
  const [sceneSheetMode, setSceneSheetMode] = useState(false);

  // Standalone asset upload state (e.g. extra voice or shot-level Ref2VA upload)
  const [extraFamily, setExtraFamily] = useState('character');
  const [extraName, setExtraName] = useState('');
  const [extraFile, setExtraFile] = useState<File | null>(null);

  // Public Asset Center cross-pipeline search & adopt state
  const [libQuery, setLibQuery] = useState('');
  const [libItems, setLibItems] = useState<M4LibraryItem[]>([]);
  const [libTargetReq, setLibTargetReq] = useState('');
  const [libBusy, setLibBusy] = useState(false);
  /** 「从素材中心导入」弹窗当前服务的需求；点选后走既有 adoptM4LibraryVersion 执行者。 */
  const [centerPickerReq, setCenterPickerReq] = useState<M4MaterialRequirement | null>(null);
  const uploadInputRefs = useRef<Record<string, HTMLInputElement | null>>({});

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [data, lib] = await Promise.all([
        fetchM4Materials(projectId),
        searchM4Library(projectId).catch(() => ({ items: [] as M4LibraryItem[], total: 0 })),
      ]);
      setState(data);
      setStyleProfileId(data.director_style?.profile_id ?? '');
      setStyleStrength(
        (data.director_style?.strength as 'subtle' | 'balanced' | 'strong' | undefined) ?? 'balanced',
      );
      setFilmType(
        data.director_style?.film_type === 'live_action' || data.director_style?.film_type === 'animation'
          ? data.director_style.film_type
          : '',
      );
      setLibItems(lib.items ?? []);
    } catch (err) {
      onMessage?.(`读取四阶素材状态失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setLoading(false);
    }
  }, [projectId, onMessage]);

  useEffect(() => {
    void load();
  }, [load]);

  const applyNewState = useCallback(
    async (nextState: M4MaterialsState) => {
      setState(nextState);
      setStyleProfileId(nextState.director_style?.profile_id ?? '');
      if (nextState.director_style?.strength) {
        setStyleStrength(nextState.director_style.strength as 'subtle' | 'balanced' | 'strong');
      }
      setFilmType(
        nextState.director_style?.film_type === 'live_action' || nextState.director_style?.film_type === 'animation'
          ? nextState.director_style.film_type
          : '',
      );
      await onRefresh();
    },
    [onRefresh],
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
                failedCode === 'IMAGE_FAMILY_NOT_RENDER_VERIFIED'
                  ? '本机 Qwen 出图尚未完成该分类本地小样验证（IMAGE_FAMILY_NOT_RENDER_VERIFIED），请先完成本地小样验证'
                  : failedCode;
              onMessage?.(`部分素材生成未通过（${readable}），请检查并重试。`, 'error');
            } else if (!(latest.requirements ?? []).some((r) => r.pending_task_id)) {
              onMessage?.('候选图已刷新，请核对后晋升为主素材。', 'success');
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
      await applyNewState(res.state);
      const savedFilmLabel = res.director_style?.film_type
        ? FILM_TYPE_LABELS[res.director_style.film_type] ?? res.director_style.film_type
        : '';
      if (res.director_style?.profile_id) {
        onMessage?.(
          `已应用导演风格「${res.director_style.name_zh ?? res.director_style.profile_id}」`
          + `${savedFilmLabel ? `（${savedFilmLabel}）` : ''}，后续 Qwen 生图将自动注入视觉与画风约束。`,
          'success',
        );
      } else if (savedFilmLabel) {
        onMessage?.(`已应用影片类型「${savedFilmLabel}」（中性基线），后续 Qwen 生图将按该影片类型生成。`, 'success');
      } else {
        onMessage?.('已清除项目导演风格与影片类型，后续 Qwen 生图将使用中性基线。', 'success');
      }
    } catch (err) {
      onMessage?.(`保存导演风格失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleSetSourceChoice = async (reqId: string, choice: M4MaterialSourceChoice) => {
    setBusyKey(`source:${reqId}`);
    try {
      const res = await selectOrGenerateM4Material(projectId, reqId, {
        mode: 'set_source',
        source_choice: choice,
      });
      await applyNewState(res.state);
      if (choice === 'generate') {
        onMessage?.('已将素材来源设为 Qwen 生成；可点击单卡生成，或点击顶部「一键启动 AI 生成」。', 'success');
      }
    } catch (err) {
      onMessage?.(`保存素材来源失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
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
      });
      await applyNewState(res.state);
      if (res.asset) {
        const elapsedText = typeof res.asset.elapsed_seconds === 'number'
          ? `（生成耗时 ${formatElapsedSeconds(res.asset.elapsed_seconds)}）`
          : '';
        onMessage?.(`已生成候选参考图${elapsedText}，请核对后晋升为主素材。`, 'success');
      } else if (res.task_id) {
        onMessage?.('已记录 Qwen 生图任务，完成后自动刷新候选图。', 'success');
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
      onMessage?.('已复用并绑定已有主素材。', 'success');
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
      onMessage?.('已标记明确放弃该素材需求；缺少参考的镜头仍会被 Ref2VA 门禁单独提示。', 'success');
    } catch (err) {
      onMessage?.(`操作失败：${err instanceof Error ? err.message : String(err)}`, 'error');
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
      onMessage?.(`已上传候选素材「${res.asset.filename}」，请点击晋升启用。`, 'success');
    } catch (err) {
      onMessage?.(`上传失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleStandaloneUpload = async () => {
    if (!extraFile || !extraName.trim()) {
      onMessage?.('请填写实体名称并选择素材文件。', 'error');
      return;
    }
    setBusyKey('upload:standalone');
    try {
      const res = await uploadM4Asset(projectId, {
        family: extraFamily,
        entity_name: extraName.trim(),
        file: extraFile,
      });
      setExtraName('');
      setExtraFile(null);
      await applyNewState(res.state);
      onMessage?.(`已上传独立候选素材「${res.asset.filename}」，请晋升后绑定至镜头。`, 'success');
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
      onMessage?.('已晋升为主素材并更新镜头绑定。', 'success');
    } catch (err) {
      onMessage?.(`晋升失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleAddShotBinding = async (shotId: string, existing: Array<{ asset_version_id: string; use_as: string; role_label: string }>, assetId: string) => {
    if (!assetId) return;
    setBusyKey(`bind:${shotId}`);
    try {
      const next = [
        ...existing.map((b) => ({ asset_version_id: b.asset_version_id, use_as: b.use_as, role_label: b.role_label })),
        { asset_version_id: assetId },
      ];
      const res = await putM4ShotBindings(projectId, shotId, next);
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
  ) => {
    setBusyKey(`unbind:${shotId}:${removeAssetId}`);
    try {
      const next = existing
        .filter((b) => b.asset_version_id !== removeAssetId)
        .map((b) => ({ asset_version_id: b.asset_version_id, use_as: b.use_as, role_label: b.role_label }));
      const res = await putM4ShotBindings(projectId, shotId, next);
      await applyNewState(res.state);
      onMessage?.('已解除镜头素材绑定。', 'success');
    } catch (err) {
      onMessage?.(`解绑失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleSearchLibrary = async () => {
    setLibBusy(true);
    try {
      const res = await searchM4Library(projectId, { query: libQuery.trim() || undefined });
      setLibItems(res.items ?? []);
    } catch (err) {
      onMessage?.(`检索公共素材库失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setLibBusy(false);
    }
  };

  const handleAdoptLibrary = async (item: M4LibraryItem) => {
    setBusyKey(`adopt:${item.library_version_id}`);
    try {
      const res = await adoptM4LibraryVersion(projectId, {
        version_id: item.library_version_id,
        requirement_id: libTargetReq || undefined,
      });
      await applyNewState(res.state);
      onMessage?.(`已从公共素材中心采纳「${item.filename}」为四阶主素材。`, 'success');
    } catch (err) {
      onMessage?.(`采纳失败：${err instanceof Error ? err.message : String(err)}`, 'error');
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
      onMessage?.(`已从素材中心导入「${item.title}」并绑定到该素材需求。`, 'success');
    } catch (err) {
      onMessage?.(`导入失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const facts = stage?.facts ?? {};
  const requirements = state?.requirements ?? [];
  const activeRequirements = requirements.filter((r) => !r.user_declined);
  const declinedRequirements = requirements.filter((r) => r.user_declined);
  const validSelectedIds = selectedReqIds.filter((id) => requirements.some((r) => r.id === id));
  const allSelected = requirements.length > 0 && validSelectedIds.length === requirements.length;
  const allActiveSelected =
    activeRequirements.length > 0 &&
    validSelectedIds.length === activeRequirements.length &&
    activeRequirements.every((r) => validSelectedIds.includes(r.id));
  const plannedGenerateIds = activeRequirements.filter(isPlannedAiGeneratePending).map((r) => r.id);
  const pendingStatuses = requirements
    .filter((r) => r.pending_task_id)
    .map((r) => generationTaskStatus(r.pending_task));
  const submittingSet = new Set(submittingGenIds);
  const hasActiveGeneration = submittingGenIds.length > 0 || pendingStatuses.some((status) => status !== 'UNKNOWN');
  const generationSummary = [
    ['RUNNING', '执行中'],
    ['QUEUED', '排队中'],
    ['RECONCILING', '核对中'],
    ['UNKNOWN', '待核对'],
  ].flatMap(([status, label]) => {
    const count = pendingStatuses.filter((value) => value === status).length;
    return count > 0 ? [`${label} ${count} 项`] : [];
  }).join(' · ');
  const promotedAssets: M4AssetVersion[] = (state?.assets ?? []).filter((a) => a.status === 'promoted');
  const shotCodeMap = new Map((state?.shots ?? []).map((s) => [s.id, s.shot_code]));
  const shotsTotal = Number(facts.shots_total ?? state?.shots.length ?? 0);
  const shotsReady = Number(facts.shots_ready ?? (state?.shots ?? []).filter((s) => s.ref2va_ready).length);

  const toggleSelectReq = (reqId: string, checked: boolean) => {
    setSelectedReqIds((prev) => {
      const next = new Set(prev);
      if (checked) next.add(reqId);
      else next.delete(reqId);
      return Array.from(next);
    });
  };

  const toggleSelectAll = (checked: boolean) => {
    setSelectedReqIds(checked ? requirements.map((r) => r.id) : []);
  };

  const toggleSelectNonDeclined = () => {
    if (allActiveSelected) {
      setSelectedReqIds([]);
      return;
    }
    setSelectedReqIds(activeRequirements.map((r) => r.id));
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

  const handleApplyBatch = async () => {
    await runBatchRequirements(batchAction, validSelectedIds, { clearSelection: true, label: '批量操作' });
  };

  const handleStartPlannedAiGenerate = async () => {
    await runBatchRequirements('generate', plannedGenerateIds, { label: '一键启动 AI 生成' });
  };

  const renderRequirementCard = (req: M4MaterialRequirement) => {
    const isChecked = validSelectedIds.includes(req.id);
    const sourceChoice = effectiveSourceChoice(req);
    const isImageFamily = req.family !== 'voice' && req.family !== 'reference_video';
    const progress = describeGenProgress(req, submittingSet.has(req.id));
    const statusLabel = req.user_declined
      ? '已放弃'
      : req.status === 'bound' || req.status === 'promoted'
        ? req.status
        : req.pending_task_id
          ? '生成中'
          : req.status === 'candidate'
            ? '待晋升'
            : sourceChoice === 'generate'
              ? '待 AI 生成'
              : '待备料（不阻滞）';
    return (
      <div
        key={req.id}
        className={`m4-mat-card ${isChecked ? 'selected' : ''} ${req.user_declined ? 'is-declined' : ''}`}
      >
        <div className="m4-ep-head">
          <div className="m4-req-title-row">
            <input
              type="checkbox"
              checked={isChecked}
              disabled={busyKey !== null}
              aria-label={`选择需求 ${req.entity_name}`}
              onChange={(e) => toggleSelectReq(req.id, e.target.checked)}
            />
            <div>
              <strong>
                [{FAMILY_LABELS[req.family] ?? req.family}] {req.entity_name}
              </strong>
              {req.variant_name && <span className="m4-footer-note"> · {req.variant_name}</span>}
            </div>
          </div>
          <span
            className={`m4-badge ${
              req.status === 'bound' || req.status === 'promoted'
                ? 'ok'
                : req.pending_task_id
                  ? 'busy'
                  : req.user_declined
                    ? ''
                    : 'warn'
            }`}
          >
            {statusLabel}
          </span>
        </div>

        <div className="m4-footer-note">
          关联镜头：{req.shot_ids.map((id) => shotCodeMap.get(id) ?? id.slice(0, 6)).join('、') || '无'}
        </div>

        {req.bound_asset && (
          <div className="m4-bound-preview">
            {req.bound_asset.content_type.startsWith('image/') && (
              <ImagePreview
                thumbnail={req.bound_asset.media_url}
                original={req.bound_asset.media_url}
                label={req.entity_name}
                buttonClassName="m4-thumb-btn"
                imgClassName="m4-thumb"
              />
            )}
            <div className="m4-footer-note">
              已绑定主素材：{req.bound_asset.filename}
              {req.bound_asset.sheet_mode && SHEET_MODE_LABELS[req.bound_asset.sheet_mode]
                ? ` · ${SHEET_MODE_LABELS[req.bound_asset.sheet_mode]}`
                : ''}
              {typeof req.bound_asset.elapsed_seconds === 'number'
                ? ` · 生成耗时 ${formatElapsedSeconds(req.bound_asset.elapsed_seconds)}`
                : ''}
              {req.bound_asset.is_mock ? '（Mock）' : ''}
              {req.bound_asset.rights_status ? ` · 权属:${req.bound_asset.rights_status}` : ''}
            </div>
          </div>
        )}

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

        <div className="m4-toolbar">
          <input
            className="m4-input"
            placeholder="可选：Qwen-Image-2.1 提示词"
            value={promptsByReq[req.id] ?? ''}
            onChange={(e) => setPromptsByReq((prev) => ({ ...prev, [req.id]: e.target.value }))}
          />
        </div>

        <div className="m4-toolbar">
          <label className="m4-source-field">
            素材来源
            <select
              className="m4-input"
              value={sourceChoice}
              disabled={busyKey !== null}
              onChange={(e) => {
                const v = e.target.value as M4MaterialSourceChoice;
                if (v === 'import_center') setCenterPickerReq(req);
                else if (v === 'generate') void handleSetSourceChoice(req.id, 'generate');
                else if (v === 'decline') void handleDecline(req.id);
                else if (v === 'upload') uploadInputRefs.current[req.id]?.click();
              }}
            >
              <option value="" disabled>
                选择来源…
              </option>
              <option value="import_center">从素材中心导入…</option>
              <option value="generate" disabled={!isImageFamily}>
                Qwen 生成
              </option>
              <option value="upload">本地上传</option>
              {sourceChoice === 'reuse' && <option value="reuse">复用已有主素材</option>}
              <option value="decline">明确放弃</option>
            </select>
          </label>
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
        </div>

        <div className="m4-toolbar">
          <button
            type="button"
            className="btn-secondary"
            disabled={busyKey !== null || Boolean(req.pending_task_id) || !isImageFamily}
            onClick={() => void handleGenerate(req)}
          >
            {busyKey === `gen:${req.id}`
              ? '提交中...'
              : req.pending_task_id
                ? '排队生成中...'
                : req.family === 'character' && characterSheetMode
                  ? 'Qwen 生成（五视图）'
                  : req.family === 'scene' && sceneSheetMode
                    ? 'Qwen 生成（四视图）'
                    : 'Qwen 生成'}
          </button>
          <label className="btn-secondary m4-file-btn">
            本地上传
            <input
              type="file"
              accept="image/*,audio/*,video/*"
              hidden
              onChange={(e) => void handleUploadForReq(req, e.target.files?.[0] ?? null)}
            />
          </label>
          {req.reusable_assets.length > 0 && (
            <>
              <select
                className="m4-input"
                style={{ maxWidth: 180 }}
                value={reuseByReq[req.id] ?? ''}
                onChange={(e) => setReuseByReq((prev) => ({ ...prev, [req.id]: e.target.value }))}
              >
                <option value="">选择可复用主素材…</option>
                {req.reusable_assets.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.entity_name} ({a.filename})
                  </option>
                ))}
              </select>
              <button
                type="button"
                className="btn-secondary"
                disabled={busyKey !== null || !reuseByReq[req.id]}
                onClick={() => void handleReuse(req.id)}
              >
                复用绑定
              </button>
            </>
          )}
          {!req.user_declined && (
            <button
              type="button"
              className="btn-secondary"
              disabled={busyKey !== null}
              onClick={() => void handleDecline(req.id)}
            >
              明确放弃
            </button>
          )}
        </div>

        {req.candidates.length > 0 && (
          <div className="m4-cand-list">
            {req.candidates.map((cand) => (
              <div key={cand.id} className="m4-cand-row">
                {cand.content_type.startsWith('image/') && (
                  <ImagePreview
                    thumbnail={cand.media_url}
                    original={cand.media_url}
                    label={`${req.entity_name} · ${cand.filename}`}
                    buttonClassName="m4-thumb-btn"
                    imgClassName="m4-thumb-sm"
                  />
                )}
                <span className="m4-footer-note">
                  {cand.filename} ({cand.status}
                  {cand.sheet_mode && SHEET_MODE_LABELS[cand.sheet_mode]
                    ? `, ${SHEET_MODE_LABELS[cand.sheet_mode]}`
                    : ''}
                  {typeof cand.elapsed_seconds === 'number'
                    ? `, 生成耗时 ${formatElapsedSeconds(cand.elapsed_seconds)}`
                    : ''}
                  {cand.is_mock ? ', Mock' : ''})
                </span>
                {cand.status !== 'promoted' && (
                  <button
                    type="button"
                    className="btn-primary"
                    disabled={busyKey !== null}
                    onClick={() => void handlePromote(cand.id, req.id)}
                  >
                    晋升为主素材
                  </button>
                )}
              </div>
            ))}
          </div>
        )}
      </div>
    );
  };

  return (
    <section className="m4-panel" aria-label="素材生成">
      <div className="m4-panel-head">
        <div>
          <h2>② 素材生成</h2>
          <p className="m4-panel-desc">
            按①已冻结分镜归并人物 / 场景 / 道具需求；自主制片模式仅要求每一镜具备必需 Ref2VA 参考素材，未选用的需求项不硬阻滞排片。
          </p>
        </div>
        <span className={`m4-badge ${stage?.done ? 'ok' : 'warn'}`}>
          {shotsTotal > 0
            ? `就绪镜头 ${shotsReady} / ${shotsTotal} · 需求已备 ${String(facts.requirements_ready ?? 0)} / ${String(facts.requirements_total ?? requirements.length)}`
            : `${String(facts.requirements_ready ?? 0)} / ${String(facts.requirements_total ?? requirements.length)} 项已就绪`}
        </span>
      </div>

      {stage && stage.blockers.length > 0 && (
        <div className="m4-blocker-box" role="status">
          {stage.blockers.map((b, idx) => (
            <div key={`${b.code}-${idx}`}>• {b.message}</div>
          ))}
        </div>
      )}

      {loading && !state ? (
        <div className="m4-empty-box">正在加载四阶素材清单...</div>
      ) : (
        <>
          {(hasActiveGeneration || pendingStatuses.length > 0) && (
            <div className="m4-run-progress" role="status" aria-live="polite" aria-label="素材生成进度">
              <strong>
                {submittingGenIds.length > 0
                  ? `正在提交素材生成任务（${submittingGenIds.length} 项）…`
                  : hasActiveGeneration ? '素材生成进行中' : '素材生图结果待核对'}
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

          <div className="m4-ep-card" role="region" aria-label="导演风格设置">
            <div className="m4-ep-head">
              <strong>导演风格与影片类型（双线共用）</strong>
              <span className="m4-footer-note">
                {state?.director_style
                  ? `当前生效：${(state.director_style.name_zh ?? state.director_style.profile_id) || '中性基线'}`
                    + (state.director_style.profile_id ? ` · 强度 ${state.director_style.strength}` : '')
                    + (state.director_style.film_type
                      ? ` · 影片类型 ${FILM_TYPE_LABELS[state.director_style.film_type] ?? state.director_style.film_type}`
                      : '')
                  : '未选择（与七阶流水线共用同一套导演风格库与真人/动画影片类型，人物/道具注入色彩与质感，场景额外注入光影）'}
              </span>
            </div>
            <div className="m4-toolbar">
              <label className="m4-source-field">
                影片类型
                <select
                  className="m4-input"
                  aria-label="选择影片类型"
                  value={filmType}
                  disabled={busyKey !== null}
                  onChange={(e) => setFilmType(e.target.value as '' | 'live_action' | 'animation')}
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
                  onChange={(e) => setStyleProfileId(e.target.value)}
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
                  onChange={(e) => setStyleStrength(e.target.value as 'subtle' | 'balanced' | 'strong')}
                >
                  <option value="subtle">轻度（subtle）</option>
                  <option value="balanced">均衡（balanced）</option>
                  <option value="strong">强烈（strong）</option>
                </select>
              </label>
              <button
                type="button"
                className="btn-secondary"
                disabled={busyKey !== null}
                onClick={() => void handleSaveDirectorStyle()}
              >
                {busyKey === 'director-style' ? '保存中...' : '应用导演风格'}
              </button>
            </div>
            {state?.director_style?.summary_zh && (
              <div className="m4-footer-note">{state.director_style.summary_zh}</div>
            )}
          </div>

          <div className="m4-ep-card" role="region" aria-label="多视图定妆照与场景四视图选项">
            <div className="m4-ep-head">
              <strong>多视图素材生成选项（可选）</strong>
              <span className="m4-footer-note">
                勾选后，人物生成产出 16:9 五视图定妆照，场景生成产出 16:9 四视图母版；单卡生成与批量生成同步生效。
              </span>
            </div>
            <CharacterSheetToggle
              checked={characterSheetMode}
              onChange={setCharacterSheetMode}
              sceneChecked={sceneSheetMode}
              onSceneChange={setSceneSheetMode}
              disabled={busyKey !== null}
            />
          </div>

          <div className="m4-ep-card">
            <div className="m4-ep-head">
              <strong>
                归并素材需求（活跃 {activeRequirements.length} / 共 {requirements.length} 项
                {declinedRequirements.length > 0 ? ` · 已放弃 ${declinedRequirements.length} 项已下沉底部` : ''}）
              </strong>
              <span className="m4-footer-note">
                已晋升主素材：{promotedAssets.length} · 就绪镜头：{shotsReady} / {shotsTotal}
              </span>
            </div>

            {requirements.length === 0 ? (
              <div className="m4-empty-box">
                当前分镜未抽出命名人物/场景/道具需求，可在下方手动上传主素材并绑定至各镜头。
              </div>
            ) : (
              <>
                <div className="m4-batch-bar" role="region" aria-label="归并素材批量操作">
                  <label className="m4-req-check">
                    <input
                      type="checkbox"
                      checked={allSelected}
                      disabled={busyKey !== null}
                      aria-label="全选归并素材需求"
                      onChange={(e) => toggleSelectAll(e.target.checked)}
                    />
                    全选
                  </label>
                  <button
                    type="button"
                    className={`btn-secondary ${allActiveSelected ? 'm4-btn-active' : ''}`}
                    disabled={busyKey !== null || activeRequirements.length === 0}
                    aria-label="批量选择非放弃素材"
                    onClick={toggleSelectNonDeclined}
                  >
                    批量选择非放弃素材（{activeRequirements.length}）
                  </button>
                  <span className="m4-footer-note">已选 {validSelectedIds.length} 项</span>
                  <select
                    className="m4-input"
                    style={{ maxWidth: 220 }}
                    aria-label="批量操作"
                    value={batchAction}
                    disabled={busyKey !== null}
                    onChange={(e) => setBatchAction(e.target.value as M4MaterialBatchAction)}
                  >
                    <option value="generate">Qwen 批量生成（图片类）</option>
                    <option value="promote_latest">批量晋升最新候选为主素材</option>
                    <option value="decline">批量明确放弃</option>
                  </select>
                  <button
                    type="button"
                    className="btn-secondary"
                    disabled={busyKey !== null || validSelectedIds.length === 0}
                    onClick={() => void handleApplyBatch()}
                  >
                    {busyKey?.startsWith('batch:') ? '批量执行中...' : '应用到所选'}
                  </button>
                  <button
                    type="button"
                    className="btn-secondary"
                    disabled={busyKey !== null || validSelectedIds.length === 0}
                    onClick={() => setSelectedReqIds([])}
                  >
                    清空选择
                  </button>
                  <button
                    type="button"
                    className="btn-primary"
                    disabled={busyKey !== null || plannedGenerateIds.length === 0}
                    onClick={() => void handleStartPlannedAiGenerate()}
                  >
                    {busyKey === 'batch:generate' && submittingGenIds.length > 0
                      ? '启动 AI 生成中...'
                      : `一键启动 AI 生成（${plannedGenerateIds.length} 项）`}
                  </button>
                </div>

                {activeRequirements.length === 0 ? (
                  <div className="m4-empty-box">
                    当前活跃素材需求为 0 项，已放弃的 {declinedRequirements.length} 项需求已下沉至页面底部「已放弃」框体。
                  </div>
                ) : (
                  <div className="m4-mat-grid">
                    {activeRequirements.map((req) => renderRequirementCard(req))}
                  </div>
                )}
              </>
            )}
          </div>

          <div className="m4-ep-card">
            <div className="m4-ep-head">
              <strong>独立上传参考素材（补充参考图 / 参考视频 / 音色）</strong>
            </div>
            <div className="m4-toolbar">
              <select
                className="m4-input"
                style={{ maxWidth: 130 }}
                value={extraFamily}
                onChange={(e) => setExtraFamily(e.target.value)}
              >
                <option value="character">人物图</option>
                <option value="scene">场景图</option>
                <option value="prop">道具图</option>
                <option value="voice">音色</option>
                <option value="reference_video">视频参考</option>
              </select>
              <input
                className="m4-input"
                style={{ maxWidth: 220 }}
                placeholder="实体名称（如：林青 / 雨巷音色）"
                value={extraName}
                onChange={(e) => setExtraName(e.target.value)}
              />
              <input
                type="file"
                accept="image/*,audio/*,video/*"
                onChange={(e) => setExtraFile(e.target.files?.[0] ?? null)}
              />
              <button
                type="button"
                className="btn-secondary"
                disabled={busyKey !== null || !extraFile || !extraName.trim()}
                onClick={() => void handleStandaloneUpload()}
              >
                上传候选
              </button>
            </div>

            {(state?.assets ?? []).filter((a) => !a.requirement_id).length > 0 && (
              <div className="m4-cand-list">
                {(state?.assets ?? [])
                  .filter((a) => !a.requirement_id)
                  .map((a) => (
                    <div key={a.id} className="m4-cand-row">
                      <span className="m4-footer-note">
                        [{FAMILY_LABELS[a.family] ?? a.family}] {a.entity_name} · {a.filename} ({a.status})
                      </span>
                      {a.status !== 'promoted' && (
                        <button
                          type="button"
                          className="btn-primary"
                          disabled={busyKey !== null}
                          onClick={() => void handlePromote(a.id)}
                        >
                          晋升为主素材
                        </button>
                      )}
                    </div>
                  ))}
              </div>
            )}
          </div>

          <div className="m4-ep-card">
            <div className="m4-ep-head">
              <strong>公共素材中心检索与跨线复用</strong>
              <span className="m4-footer-note">支持检索全局素材库已登记/授权资产并采纳为四阶主素材</span>
            </div>
            <div className="m4-toolbar">
              <input
                className="m4-input"
                style={{ maxWidth: 220 }}
                placeholder="按实体名/文件名检索公共库…"
                value={libQuery}
                onChange={(e) => setLibQuery(e.target.value)}
              />
              <button
                type="button"
                className="btn-secondary"
                disabled={libBusy}
                onClick={() => void handleSearchLibrary()}
              >
                {libBusy ? '检索中...' : '检索公共库'}
              </button>
              {(state?.requirements ?? []).length > 0 && (
                <select
                  className="m4-input"
                  style={{ maxWidth: 220 }}
                  value={libTargetReq}
                  onChange={(e) => setLibTargetReq(e.target.value)}
                >
                  <option value="">仅采纳至本作品主素材库…</option>
                  {(state?.requirements ?? []).map((req) => (
                    <option key={req.id} value={req.id}>
                      并满足需求：[{FAMILY_LABELS[req.family] ?? req.family}] {req.entity_name}
                    </option>
                  ))}
                </select>
              )}
            </div>
            {libItems.length === 0 ? (
              <div className="m4-footer-note" style={{ marginTop: 8 }}>
                当前检索条件下暂无可复用公共库版本（生成或上传后会自动同步入库）。
              </div>
            ) : (
              <div className="m4-cand-list" style={{ marginTop: 8 }}>
                {libItems.slice(0, 8).map((item) => (
                  <div key={item.library_version_id} className="m4-cand-row">
                    {item.media_kind === 'image' && (
                      <ImagePreview
                        thumbnail={item.media_url}
                        original={item.media_url}
                        label={item.title || item.filename}
                        buttonClassName="m4-thumb-btn"
                        imgClassName="m4-thumb-sm"
                      />
                    )}
                    <span className="m4-footer-note">
                      {item.title || item.filename} ({item.media_kind} · {item.rights_status}
                      {item.project_authorized ? ' · 已授权' : ''})
                    </span>
                    <button
                      type="button"
                      className="btn-secondary"
                      disabled={busyKey !== null}
                      onClick={() => void handleAdoptLibrary(item)}
                    >
                      {busyKey === `adopt:${item.library_version_id}` ? '采纳中...' : '采纳为主素材'}
                    </button>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div className="m4-ep-card">
            <div className="m4-ep-head">
              <strong>逐镜 Ref2VA 参考绑定检查</strong>
            </div>
            <div className="m4-table-wrap">
              <table className="m4-table">
                <thead>
                  <tr>
                    <th>镜号</th>
                    <th>
                      已绑定参考（最多 {state?.slot_limits?.image ?? 9} 图 + {state?.slot_limits?.audio ?? 3} 音频 +{' '}
                      {state?.slot_limits?.video ?? 3} 视频
                      {state?.slot_limits?.total ? `，总计 ≤ ${state.slot_limits.total}` : ''}）
                    </th>
                    <th>添加主素材</th>
                    <th>Ref2VA 状态</th>
                  </tr>
                </thead>
                <tbody>
                  {(state?.shots ?? []).map((sh) => (
                    <tr key={sh.id}>
                      <td>{sh.shot_code}</td>
                      <td>
                        <div className="m4-toolbar">
                          {sh.bindings.length === 0 ? (
                            <span className="m4-badge warn">缺少参考素材</span>
                          ) : (
                            sh.bindings.map((b) => (
                              <span key={b.id} className="m4-badge ok">
                                {b.h3_label ? `${b.h3_label} ` : ''}
                                {b.role_label || b.asset?.entity_name} ({b.use_as})
                                <button
                                  type="button"
                                  className="m4-chip-x"
                                  aria-label={`移除 ${b.role_label}`}
                                  onClick={() => void handleRemoveShotBinding(sh.id, sh.bindings, b.asset_version_id)}
                                >
                                  ×
                                </button>
                              </span>
                            ))
                          )}
                        </div>
                      </td>
                      <td>
                        <select
                          className="m4-input"
                          value=""
                          disabled={busyKey !== null || promotedAssets.length === 0}
                          onChange={(e) => {
                            if (e.target.value) void handleAddShotBinding(sh.id, sh.bindings, e.target.value);
                          }}
                        >
                          <option value="">＋ 绑定已晋升主素材…</option>
                          {promotedAssets
                            .filter((a) => !sh.bindings.some((b) => b.asset_version_id === a.id))
                            .map((a) => (
                              <option key={a.id} value={a.id}>
                                [{FAMILY_LABELS[a.family] ?? a.family}] {a.entity_name} ({a.filename})
                              </option>
                            ))}
                        </select>
                      </td>
                      <td>
                        <span className={`m4-badge ${sh.ref2va_ready ? 'ok' : 'warn'}`}>
                          {sh.ref2va_ready ? 'Ref2VA 就绪' : sh.ref2va_blocker?.message ?? '缺参考阻滞'}
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          {declinedRequirements.length > 0 && (
            <div className="m4-ep-card m4-declined-card" role="region" aria-label="已放弃">
              <div className="m4-ep-head">
                <strong>已放弃（{declinedRequirements.length} 项）</strong>
                <span className="m4-footer-note">
                  已明确放弃的素材需求下沉至此；如需恢复，可直接修改「素材来源」或勾选操作。
                </span>
              </div>
              <div className="m4-mat-grid">
                {declinedRequirements.map((req) => renderRequirementCard(req))}
              </div>
            </div>
          )}
        </>
      )}

      <div className="m4-footer-bar">
        <span className="m4-footer-note">所有素材版本、晋升授权与镜头绑定独立存于四阶库，严禁无参考出片。</span>
        <button type="button" className="btn-primary" disabled={!stage?.done} onClick={onNextStage}>
          下一步：排片生产
        </button>
      </div>
      {centerPickerReq && <AssetCenterPicker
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
      />}
    </section>
  );
}
