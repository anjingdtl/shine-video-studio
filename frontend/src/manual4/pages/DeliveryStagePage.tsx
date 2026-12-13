import { PostEnhancementPanel } from '../../shared/PostEnhancementPanel';
import { useCallback, useEffect, useRef, useState } from 'react';
import { FolderOpen, RotateCcw } from 'lucide-react';
import { formatElapsedSeconds } from '../../shared/formatElapsed';
import {
  acceptM4Delivery,
  assembleM4EpisodeDelivery,
  fetchM4DeliveryState,
  openM4DeliveryFolder,
  openM4JobFolder,
  retakeM4Shot,
  type M4DeliveryEpisode,
  type M4DeliveryFormat,
  type M4DeliveryPassedJob,
  type M4DeliveryShot,
  type M4DeliveryState,
  type M4Overview,
  type M4RunConfigInput,
  type M4StageSummary,
} from '../api/client';

type Props = {
  overview: M4Overview;
  stage?: M4StageSummary;
  onRefresh: () => Promise<void>;
  onGoToProduction?: () => void;
  onMessage?: (msg: string, kind?: 'success' | 'error') => void;
};

const DEFAULT_SUBTITLE_FONT_SIZE = 40;
const IN_FLIGHT_JOB_STATUSES = new Set(['QUEUED', 'SUBMITTING', 'RUNNING', 'QC_PENDING']);
const JOB_STATUS_LABELS: Record<string, string> = {
  QUEUED: '排队中',
  SUBMITTING: '提交中',
  RUNNING: '渲染中',
  QC_PENDING: '质检中',
  PASSED: '已通过',
  FAILED: '失败',
  NEEDS_REVIEW: '待人工核对',
  BLOCKED: '已阻断',
  CANCELLED: '已取消',
};

function buildRetakeConfig(
  shotId: string,
  selectedJob: M4DeliveryPassedJob | null,
  seed: number,
): M4RunConfigInput {
  const base = selectedJob?.run_config ?? null;
  return {
    scope_kind: 'shot',
    scope_target_ids: [shotId],
    variant_id: base?.variant_id || 'h3-ref2va-int8-convrot',
    accelerator_id: base?.accelerator_id || 'native20',
    resolution_scale: typeof base?.resolution_scale === 'number' && base.resolution_scale > 0 ? base.resolution_scale : 0.5,
    second_pass: base?.second_pass && base.second_pass.enabled ? base.second_pass : null,
    upscale: base?.upscale && base.upscale.enabled
      ? {
          enabled: true,
          engine: 'relayvsr',
          variant: 'x2',
          quality_preset:
            base.upscale.quality_preset === 'quality' || base.upscale.quality_preset === 'fast'
              ? base.upscale.quality_preset
              : 'balanced',
        }
      : null,
    seed: Number.isFinite(seed) && seed >= 0 ? Math.round(seed) : 78,
    provider: base?.provider || selectedJob?.provider || 'comfyui',
    style_loras: Array.isArray(base?.style_loras) ? base.style_loras : [],
  };
}

function fontSizeStorageKey(projectId: string): string {
  return `shine.m4.deliverySubtitleFontSize.${projectId}`;
}

function readStoredFontSize(projectId: string): number {
  try {
    const raw = window.localStorage.getItem(fontSizeStorageKey(projectId));
    const num = Number(raw);
    if (Number.isFinite(num) && num >= 12 && num <= 96) {
      return Math.round(num);
    }
  } catch {
    // Ignore storage quota or SSR/test restrictions
  }
  return DEFAULT_SUBTITLE_FONT_SIZE;
}

export function DeliveryStagePage({ overview, stage, onRefresh, onGoToProduction, onMessage }: Props) {
  const projectId = overview.project.id;
  const [state, setState] = useState<M4DeliveryState | null>(null);
  const [loading, setLoading] = useState(true);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [jobOverridesByEp, setJobOverridesByEp] = useState<Record<string, Record<string, string>>>({});
  const [selectedShotIdsByEp, setSelectedShotIdsByEp] = useState<Record<string, string[]>>({});
  const [retakeConfirmShotId, setRetakeConfirmShotId] = useState<string | null>(null);
  const [retakeSeedByShot, setRetakeSeedByShot] = useState<Record<string, number>>({});
  const [includeSubtitles, setIncludeSubtitles] = useState(false);
  const subtitleOptionTouchedRef = useRef(false);
  const [burnSubtitles, setBurnSubtitles] = useState(false);
  const [subtitleFontSize, setSubtitleFontSize] = useState<number>(() => readStoredFontSize(projectId));
  const [deliveryFormat, setDeliveryFormat] = useState<M4DeliveryFormat>('lossless_mkv');
  const formatOptionTouchedRef = useRef(false);
  const [unplayableDelivIds, setUnplayableDelivIds] = useState<Record<string, boolean>>({});
  const [watchedByDeliv, setWatchedByDeliv] = useState<Record<string, boolean>>({});
  const [evidenceByDeliv, setEvidenceByDeliv] = useState<Record<string, string>>({});

  useEffect(() => {
    setSubtitleFontSize(readStoredFontSize(projectId));
  }, [projectId]);

  const updateFontSize = (nextSize: number) => {
    const valid = Number.isFinite(nextSize) ? nextSize : DEFAULT_SUBTITLE_FONT_SIZE;
    setSubtitleFontSize(valid);
    const clamped = Math.max(12, Math.min(96, Math.round(valid)));
    try {
      window.localStorage.setItem(fontSizeStorageKey(projectId), String(clamped));
    } catch {
      // Ignore storage restrictions
    }
  };

  const normalizedFontSize = Math.max(12, Math.min(96, Math.round(subtitleFontSize) || DEFAULT_SUBTITLE_FONT_SIZE));

  const load = useCallback(async (opts?: { silent?: boolean }) => {
    if (!opts?.silent) setLoading(true);
    try {
      const data = await fetchM4DeliveryState(projectId);
      setState(data);
      if (!subtitleOptionTouchedRef.current && data.assembly_defaults) {
        setIncludeSubtitles(Boolean(data.assembly_defaults.include_subtitles));
        setBurnSubtitles(Boolean(data.assembly_defaults.burn_subtitles));
      }
      if (!formatOptionTouchedRef.current && data.assembly_defaults?.delivery_format) {
        setDeliveryFormat(data.assembly_defaults.delivery_format);
      }
    } catch (err) {
      if (!opts?.silent) {
        onMessage?.(`读取四阶成片状态失败：${err instanceof Error ? err.message : String(err)}`, 'error');
      }
    } finally {
      if (!opts?.silent) setLoading(false);
    }
  }, [projectId, onMessage]);

  useEffect(() => {
    void load();
  }, [load]);

  const hasActiveRetake = Boolean(
    state?.has_active_run
    || (state?.episodes ?? []).some((ep) =>
      ep.shots.some((sh) => sh.latest_job && IN_FLIGHT_JOB_STATUSES.has(sh.latest_job.status)),
    ),
  );
  const prevActiveRetakeRef = useRef<boolean>(false);

  useEffect(() => {
    if (prevActiveRetakeRef.current && !hasActiveRetake) {
      void onRefresh();
    }
    prevActiveRetakeRef.current = hasActiveRetake;
    if (!hasActiveRetake) return;
    const timer = window.setInterval(() => {
      void load({ silent: true });
    }, 3000);
    return () => window.clearInterval(timer);
  }, [hasActiveRetake, load, onRefresh]);

  const applyState = async (next: M4DeliveryState) => {
    setState(next);
    await onRefresh();
  };

  const defaultPassedShotIds = (ep: M4DeliveryEpisode): string[] =>
    ep.shots.filter((sh) => sh.passed_jobs.length > 0).map((sh) => sh.shot_id);

  const selectedShotIdsForEp = (ep: M4DeliveryEpisode): string[] => {
    const passedSet = new Set(defaultPassedShotIds(ep));
    const custom = selectedShotIdsByEp[ep.id];
    if (custom === undefined) return defaultPassedShotIds(ep);
    return custom.filter((id) => passedSet.has(id));
  };

  const toggleEpShotSelection = (ep: M4DeliveryEpisode, shotId: string, checked: boolean) => {
    const current = selectedShotIdsForEp(ep);
    let next: string[];
    if (checked) {
      if (current.includes(shotId)) return;
      next = [...current, shotId];
    } else {
      next = current.filter((id) => id !== shotId);
    }
    setSelectedShotIdsByEp((prev) => ({ ...prev, [ep.id]: next }));
  };

  const moveEpSelectedShot = (ep: M4DeliveryEpisode, index: number, delta: -1 | 1) => {
    const current = [...selectedShotIdsForEp(ep)];
    const target = index + delta;
    if (target < 0 || target >= current.length) return;
    [current[index], current[target]] = [current[target], current[index]];
    setSelectedShotIdsByEp((prev) => ({ ...prev, [ep.id]: current }));
  };

  const handleAssemble = async (ep: M4DeliveryEpisode) => {
    const selectedIds = selectedShotIdsForEp(ep);
    const fullIds = ep.shots.map((sh) => sh.shot_id);
    const isFullDefaultOrder =
      ep.ready_to_assemble
      && selectedIds.length === fullIds.length
      && selectedIds.every((id, idx) => id === fullIds[idx]);
    if (!isFullDefaultOrder && selectedIds.length === 0) return;

    setBusyKey(`asm:${ep.id}`);
    try {
      const allOverrides = jobOverridesByEp[ep.id] ?? {};
      const selectedSet = new Set(selectedIds);
      const overrides = Object.fromEntries(
        Object.entries(allOverrides).filter(([sid]) => isFullDefaultOrder || selectedSet.has(sid)),
      );
      const res = await assembleM4EpisodeDelivery(projectId, ep.id, {
        ...(isFullDefaultOrder ? {} : { shot_ids: selectedIds }),
        job_overrides: overrides,
        include_subtitles: includeSubtitles,
        burn_subtitles: burnSubtitles,
        subtitle_font_size: normalizedFontSize,
        delivery_format: deliveryFormat,
      });
      await applyState(res.state);
      const scopeHint = res.delivery.is_partial
        ? `（自选 ${res.delivery.included_shot_codes?.length ?? selectedIds.length} 镜组合）`
        : '';
      onMessage?.(`已合成成片版本 v${res.delivery.version}${scopeHint}（SHA ${res.delivery.sha256.slice(0, 10)}）。`, 'success');
    } catch (err) {
      onMessage?.(`合成失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleBatchAssemble = async () => {
    const eps = (state?.episodes ?? []).filter((e) => e.ready_to_assemble);
    if (eps.length === 0) return;
    setBusyKey('asm:all');
    try {
      for (const ep of eps) {
        const res = await assembleM4EpisodeDelivery(projectId, ep.id, {
          job_overrides: jobOverridesByEp[ep.id] ?? {},
          include_subtitles: includeSubtitles,
          burn_subtitles: burnSubtitles,
          subtitle_font_size: normalizedFontSize,
          delivery_format: deliveryFormat,
        });
        setState(res.state);
      }
      await onRefresh();
      onMessage?.(`已完成 ${eps.length} 集成片装配。`, 'success');
    } catch (err) {
      onMessage?.(`批量合成失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleAcceptance = async (deliveryId: string, sha256: string, decision: 'accepted' | 'rejected') => {
    setBusyKey(`acc:${deliveryId}`);
    try {
      const res = await acceptM4Delivery(projectId, deliveryId, {
        decision,
        watched: Boolean(watchedByDeliv[deliveryId]),
        evidence: evidenceByDeliv[deliveryId] ?? '',
        expected_sha256: sha256,
      });
      await applyState(res.state);
      onMessage?.(decision === 'accepted' ? '已记录正式人工验收通过。' : '已记录驳回意见。', 'success');
    } catch (err) {
      onMessage?.(`验收提交失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleOpenFolder = async (deliveryId: string) => {
    setBusyKey(`folder:${deliveryId}`);
    try {
      const res = await openM4DeliveryFolder(projectId, deliveryId);
      onMessage?.(`已打开成片所在文件夹：${res.folder}`, 'success');
    } catch (err) {
      onMessage?.(`打开成片文件夹失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const handleOpenJobFolder = async (jobId: string) => {
    setBusyKey(`job-folder:${jobId}`);
    try {
      const res = await openM4JobFolder(projectId, jobId);
      onMessage?.(`已打开镜头视频所在文件夹：${res.folder}`, 'success');
    } catch (err) {
      onMessage?.(`打开镜头目录失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const openRetakeConfirm = (shot: M4DeliveryShot, selectedJob: M4DeliveryPassedJob | null) => {
    const origSeed = selectedJob?.run_config?.seed;
    const defaultSeed = typeof origSeed === 'number' && Number.isFinite(origSeed) ? origSeed + 1 : 78;
    setRetakeSeedByShot((prev) => ({
      ...prev,
      [shot.shot_id]: prev[shot.shot_id] ?? defaultSeed,
    }));
    setRetakeConfirmShotId(shot.shot_id);
  };

  const handleConfirmRetake = async (shot: M4DeliveryShot, selectedJob: M4DeliveryPassedJob | null) => {
    setBusyKey(`retake:${shot.shot_id}`);
    try {
      const origSeed = selectedJob?.run_config?.seed;
      const fallbackSeed = typeof origSeed === 'number' && Number.isFinite(origSeed) ? origSeed + 1 : 78;
      const seedVal = retakeSeedByShot[shot.shot_id] ?? fallbackSeed;
      await retakeM4Shot(projectId, shot.shot_id, buildRetakeConfig(shot.shot_id, selectedJob, seedVal));
      setRetakeConfirmShotId(null);
      await load({ silent: true });
      await onRefresh();
      onMessage?.(
        `已为 ${shot.shot_code} 建立单镜重制任务（种子 ${seedVal}）；原有通过视频完整保留，新版本通过后可在此切换选用。`,
        'success',
      );
    } catch (err) {
      onMessage?.(`重制 ${shot.shot_code} 失败：${err instanceof Error ? err.message : String(err)}`, 'error');
    } finally {
      setBusyKey(null);
    }
  };

  const facts = stage?.facts ?? {};
  const latestDelivery =
    (state?.deliveries ?? []).find((d) => Boolean(d.media_url))
    ?? (state?.episodes ?? []).flatMap((ep) => ep.deliveries).find((d) => Boolean(d.media_url))
    ?? null;

  return (
    <section className="m4-panel" aria-label="产出成片">
      <div className="m4-panel-head">
        <div>
          <h2>④ 产出成片</h2>
          <p className="m4-panel-desc">
            按①冻结顺序从本次四阶已通过的真实视频产物生成 EDL、FFmpeg 装配、校验哈希并逐集观看验收。
          </p>
        </div>
        <div className="m4-toolbar">
          {latestDelivery && (
            <button
              type="button"
              className="btn-secondary"
              disabled={busyKey !== null}
              onClick={() => void handleOpenFolder(latestDelivery.id)}
            >
              <FolderOpen size={14} aria-hidden="true" />{' '}
              {busyKey === `folder:${latestDelivery.id}` ? '正在打开...' : '打开成片文件夹'}
            </button>
          )}
          <span className={`m4-badge ${stage?.done ? 'ok' : 'warn'}`}>
            已验收 {String(facts.accepted_deliveries ?? 0)} / {String(facts.episodes ?? 0)} 集
          </span>
        </div>
      </div>

      {stage && stage.blockers.length > 0 && (
        <div className="m4-blocker-box" role="status">
          {stage.blockers.map((b, idx) => (
            <div key={`${b.code}-${idx}`}>• {b.message}</div>
          ))}
        </div>
      )}

      <div className="m4-ep-card">
        <div className="m4-ep-head">
          <strong>成片装配设置</strong>
          <div className="m4-toolbar">
            <label className="m4-toolbar">
              封装格式
              <select
                className="m4-input"
                aria-label="成片封装格式"
                value={deliveryFormat}
                onChange={(e) => {
                  formatOptionTouchedRef.current = true;
                  setDeliveryFormat(e.target.value as M4DeliveryFormat);
                }}
              >
                <option value="lossless_mkv">无损母带 (.mkv · 默认)</option>
                <option value="prores_mov">影视母带 ProRes (.mov)</option>
              </select>
            </label>
            <label className="m4-toolbar">
              <input
                type="checkbox"
                checked={includeSubtitles}
                onChange={(e) => {
                  const checked = e.target.checked;
                  subtitleOptionTouchedRef.current = true;
                  setIncludeSubtitles(checked);
                  if (!checked) setBurnSubtitles(false);
                }}
              />
              生成外挂 SRT 字幕
            </label>
            <label className="m4-toolbar">
              <input
                type="checkbox"
                checked={burnSubtitles}
                disabled={!includeSubtitles}
                onChange={(e) => setBurnSubtitles(e.target.checked)}
              />
              烧录字幕进画面
            </label>
            <label className="m4-toolbar">
              字幕字号（12–96）
              <input
                type="number"
                className="m4-input"
                style={{ width: 76 }}
                min={12}
                max={96}
                disabled={!includeSubtitles}
                value={subtitleFontSize}
                onChange={(e) => updateFontSize(Number(e.target.value))}
                onBlur={() => setSubtitleFontSize(normalizedFontSize)}
              />
            </label>
            <button
              type="button"
              className="btn-primary"
              disabled={busyKey !== null || !(state?.episodes ?? []).some((e) => e.ready_to_assemble)}
              onClick={() => void handleBatchAssemble()}
            >
              一键合成全部已就绪分集
            </button>
          </div>
        </div>
      </div>

      {loading && !state ? (
        <div className="m4-empty-box">正在加载四阶成片工作台...</div>
      ) : (
        (state?.episodes ?? []).map((ep) => {
          const passedIds = defaultPassedShotIds(ep);
          const selectedIds = selectedShotIdsForEp(ep);
          const selectedSet = new Set(selectedIds);
          const fullIds = ep.shots.map((sh) => sh.shot_id);
          const isFullDefaultOrder =
            ep.ready_to_assemble
            && selectedIds.length === fullIds.length
            && selectedIds.every((id, idx) => id === fullIds[idx]);
          const isDefaultPassedOrder =
            selectedIds.length === passedIds.length
            && selectedIds.every((id, idx) => id === passedIds[idx]);
          const shotById = new Map(ep.shots.map((sh) => [sh.shot_id, sh]));
          const canAssembleThisEp = isFullDefaultOrder || selectedIds.length > 0;
          const assembleBtnLabel = isFullDefaultOrder
            ? ep.deliveries.length > 0
              ? '合成新版本成片'
              : '合成当前集成片'
            : selectedIds.length > 0
              ? `合成已选 ${selectedIds.length} 镜成片`
              : '请先勾选已完成镜次';

          return (
          <div key={ep.id} className="m4-ep-card">
            <div className="m4-ep-head">
              <div className="m4-toolbar">
                <strong>
                  {ep.episode_code}：{ep.title || '未命名分集'}
                </strong>
                <span className={`m4-badge ${ep.ready_to_assemble ? 'ok' : passedIds.length > 0 ? 'busy' : 'warn'}`}>
                  已完成 {passedIds.length} / {ep.shots.length} 镜
                </span>
              </div>
              <div className="m4-toolbar">
                {passedIds.length > 0 && (
                  <>
                    <button
                      type="button"
                      className="btn-secondary"
                      disabled={busyKey !== null || isDefaultPassedOrder}
                      onClick={() => setSelectedShotIdsByEp((prev) => ({ ...prev, [ep.id]: passedIds }))}
                    >
                      全选已完成镜（{passedIds.length}）
                    </button>
                    <button
                      type="button"
                      className="btn-secondary"
                      disabled={busyKey !== null || selectedIds.length === 0}
                      onClick={() => setSelectedShotIdsByEp((prev) => ({ ...prev, [ep.id]: [] }))}
                    >
                      清空勾选
                    </button>
                  </>
                )}
                <button
                  type="button"
                  className="btn-primary"
                  disabled={busyKey !== null || !canAssembleThisEp}
                  onClick={() => void handleAssemble(ep)}
                >
                  {busyKey === `asm:${ep.id}` ? '正在合成...' : assembleBtnLabel}
                </button>
              </div>
            </div>

            {selectedIds.length > 0 && (
              <div className="m4-delivery-order-bar" aria-label={`${ep.episode_code} 手动组合顺序`}>
                <span className="m4-footer-note">
                  组合顺序（已选 {selectedIds.length} 镜{!isFullDefaultOrder ? ' · 自选组合' : ' · 全集顺序'}）：
                </span>
                <div className="m4-delivery-order-chips">
                  {selectedIds.map((sid, idx) => {
                    const sh = shotById.get(sid);
                    const code = sh?.shot_code ?? sid;
                    return (
                      <span key={sid} className="m4-delivery-order-chip">
                        <span>{idx + 1}. {code}</span>
                        {selectedIds.length > 1 && (
                          <>
                            <button
                              type="button"
                              className="m4-order-btn"
                              aria-label={`前移 ${code}`}
                              disabled={busyKey !== null || idx === 0}
                              onClick={() => moveEpSelectedShot(ep, idx, -1)}
                            >
                              ←
                            </button>
                            <button
                              type="button"
                              className="m4-order-btn"
                              aria-label={`后移 ${code}`}
                              disabled={busyKey !== null || idx === selectedIds.length - 1}
                              onClick={() => moveEpSelectedShot(ep, idx, 1)}
                            >
                              →
                            </button>
                          </>
                        )}
                      </span>
                    );
                  })}
                </div>
                {!isDefaultPassedOrder && (
                  <button
                    type="button"
                    className="m4-link-btn"
                    disabled={busyKey !== null}
                    onClick={() => setSelectedShotIdsByEp((prev) => ({ ...prev, [ep.id]: passedIds }))}
                  >
                    按①顺序重置
                  </button>
                )}
              </div>
            )}

            <div className="m4-delivery-shot-grid" aria-label={`${ep.episode_code} 镜头预览与重制列表`}>
              {ep.shots.map((sh) => {
                const selectedJobId = jobOverridesByEp[ep.id]?.[sh.shot_id] ?? sh.passed_jobs[0]?.id ?? '';
                const selectedJob = sh.passed_jobs.find((j) => j.id === selectedJobId) ?? sh.passed_jobs[0] ?? null;
                const latestStatus = sh.latest_job?.status ?? null;
                const isRetaking = Boolean(latestStatus && IN_FLIGHT_JOB_STATUSES.has(latestStatus));
                const isNeedsReview = latestStatus === 'NEEDS_REVIEW';
                const canRetake = Boolean(sh.can_retake);
                const confirming = retakeConfirmShotId === sh.shot_id;
                const origSeed = selectedJob?.run_config?.seed;
                const currentSeed = retakeSeedByShot[sh.shot_id] ?? (typeof origSeed === 'number' ? origSeed + 1 : 78);
                const hasPassed = sh.passed_jobs.length > 0;
                const isChecked = hasPassed && selectedSet.has(sh.shot_id);

                return (
                  <article key={sh.shot_id} className={`m4-delivery-shot-card ${isChecked ? 'is-selected' : ''}`}>
                    <div className="m4-ep-head">
                      <label className="m4-shot-cell-code m4-delivery-shot-check">
                        <input
                          type="checkbox"
                          aria-label={`勾选 ${sh.shot_code} 加入成片组合`}
                          checked={isChecked}
                          disabled={busyKey !== null || !hasPassed}
                          onChange={(e) => toggleEpShotSelection(ep, sh.shot_id, e.target.checked)}
                        />
                        <strong>{sh.shot_code}</strong>
                        <span className="m4-footer-note">{sh.target_seconds}s</span>
                      </label>
                      <div className="m4-toolbar">
                        {isRetaking && latestStatus && (
                          <span className="m4-badge busy">
                            重制中 · {JOB_STATUS_LABELS[latestStatus] ?? latestStatus}
                          </span>
                        )}
                        {isNeedsReview && <span className="m4-badge warn">待人工核对</span>}
                        <span className={`m4-badge ${sh.passed_jobs.length > 0 ? 'ok' : 'warn'}`}>
                          {sh.passed_jobs.length > 0 ? `就绪（${sh.passed_jobs.length} 版）` : '缺产物'}
                        </span>
                      </div>
                    </div>

                    {sh.summary && <div className="m4-shot-cell-summary" title={sh.summary}>{sh.summary}</div>}

                    {selectedJob?.media_url ? (
                      <div className="m4-delivery-video-wrap">
                        <video
                          key={selectedJob.id}
                          src={selectedJob.media_url}
                          controls
                          preload="metadata"
                          className="m4-delivery-shot-video"
                          aria-label={`预览 ${sh.shot_code} 已完成视频`}
                        />
                        <div className="m4-footer-note">
                          实测 {selectedJob.measured_duration_s ?? sh.target_seconds}s
                          {selectedJob.measured_width && selectedJob.measured_height
                            ? ` · ${selectedJob.measured_width}×${selectedJob.measured_height}`
                            : ''}
                          {' · '}SHA {selectedJob.output_sha256.slice(0, 10)}
                          {typeof selectedJob.elapsed_seconds === 'number'
                            ? ` · 拍摄耗时 ${formatElapsedSeconds(selectedJob.elapsed_seconds)}`
                            : ''}
                        </div>
                      </div>
                    ) : (
                      <div className="m4-empty-box">
                        {sh.passed_jobs.length > 0
                          ? '该版本暂无可预览的视频流路径。'
                          : '尚无通过质检的视频产物，请先在③排片生产完成拍摄。'}
                      </div>
                    )}

                    {sh.passed_jobs.length > 0 && (
                      <label className="m4-delivery-version-row">
                        <span className="m4-footer-note">当前预览与装配版本</span>
                        <select
                          className="m4-input"
                          aria-label={`${sh.shot_code} 选用通过产物`}
                          value={selectedJobId}
                          onChange={(e) =>
                            setJobOverridesByEp((prev) => ({
                              ...prev,
                              [ep.id]: { ...(prev[ep.id] ?? {}), [sh.shot_id]: e.target.value },
                            }))
                          }
                        >
                          {sh.passed_jobs.map((j, idx) => (
                            <option key={j.id} value={j.id}>
                              {idx === 0 ? '[最新通过] ' : '[历史保留] '}
                              {j.measured_duration_s ?? sh.target_seconds}s
                              {typeof j.elapsed_seconds === 'number'
                                ? ` · 拍摄耗时 ${formatElapsedSeconds(j.elapsed_seconds)}`
                                : ''}
                              {' · '}SHA {j.output_sha256.slice(0, 10)} ({j.provider})
                            </option>
                          ))}
                        </select>
                      </label>
                    )}

                    <div className="m4-toolbar">
                      <button
                        type="button"
                        className="btn-secondary"
                        disabled={busyKey !== null || !canRetake}
                        onClick={() => openRetakeConfirm(sh, selectedJob)}
                      >
                        <RotateCcw size={13} aria-hidden="true" />{' '}
                        {busyKey === `retake:${sh.shot_id}` ? '正在提交重制...' : '重制此镜'}
                      </button>
                      {selectedJob?.media_url && (
                        <button
                          type="button"
                          className="btn-secondary"
                          disabled={busyKey !== null}
                          onClick={() => void handleOpenJobFolder(selectedJob.id)}
                        >
                          <FolderOpen size={13} aria-hidden="true" />{' '}
                          {busyKey === `job-folder:${selectedJob.id}` ? '打开中...' : '打开镜头目录'}
                        </button>
                      )}
                      {onGoToProduction && (!canRetake || isNeedsReview) && (
                        <button
                          type="button"
                          className="m4-link-btn"
                          onClick={onGoToProduction}
                        >
                          去③调整 / 处理
                        </button>
                      )}
                    </div>

                    {!canRetake && sh.retake_blocker && (
                      <div className="m4-footer-note">
                        当前不可直接重制：{sh.retake_blocker.message}
                      </div>
                    )}

                    {sh.latest_job?.status === 'FAILED' && sh.latest_job.failure_detail && (
                      <div className="m4-footer-note">
                        最近一次任务失败（{sh.latest_job.failure_code ?? 'FAILED'}）：{sh.latest_job.failure_detail}
                      </div>
                    )}

                    {confirming && (
                      <div className="m4-blocker-box" role="alertdialog" aria-label={`确认重制 ${sh.shot_code}`}>
                        <div>
                          将沿用 {sh.shot_code} 的已冻结提示词与原拍摄参数（
                          {selectedJob?.run_config?.variant_id ?? 'h3-ref2va-int8-convrot'} /{' '}
                          {selectedJob?.run_config?.accelerator_id ?? 'native20'}）建立单镜重制任务；原有通过视频完整保留，新版本通过后可在此切换选用。
                        </div>
                        <div className="m4-toolbar">
                          <label className="m4-toolbar">
                            随机种子
                            <input
                              type="number"
                              className="m4-input"
                              style={{ width: 92 }}
                              aria-label={`${sh.shot_code} 重制随机种子`}
                              min={0}
                              value={currentSeed}
                              onChange={(e) => {
                                const parsed = Number(e.target.value);
                                setRetakeSeedByShot((prev) => ({
                                  ...prev,
                                  [sh.shot_id]: Number.isFinite(parsed) && parsed >= 0 ? Math.round(parsed) : 0,
                                }));
                              }}
                            />
                          </label>
                          <button
                            type="button"
                            className="btn-primary"
                            disabled={busyKey !== null}
                            onClick={() => void handleConfirmRetake(sh, selectedJob)}
                          >
                            确认重制此镜
                          </button>
                          {onGoToProduction && (
                            <button
                              type="button"
                              className="btn-secondary"
                              disabled={busyKey !== null}
                              onClick={() => {
                                setRetakeConfirmShotId(null);
                                onGoToProduction();
                              }}
                            >
                              去③改提示词/素材再重拍
                            </button>
                          )}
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
                  </article>
                );
              })}
            </div>

            {ep.deliveries.map((deliv) => {
              const fileExt = deliv.file_extension || (deliv.delivery_format === 'prores_mov' ? '.mov' : deliv.delivery_format === 'legacy_mp4' ? '.mp4' : '.mkv');
              const formatLabel = deliv.delivery_format === 'prores_mov'
                ? 'ProRes MOV'
                : deliv.delivery_format === 'legacy_mp4'
                  ? 'MP4'
                  : '无损 MKV';
              return (
              <div key={deliv.id} className="m4-mat-card">
                <div className="m4-ep-head">
                  <strong>
                    成片版本 v{deliv.version} · {formatLabel} · {deliv.duration_s ?? '?'}s · {deliv.width ?? '?'}×{deliv.height ?? '?'} ·
                    SHA {deliv.sha256.slice(0, 12)}
                    {typeof deliv.elapsed_seconds === 'number'
                      ? ` · 合成耗时 ${formatElapsedSeconds(deliv.elapsed_seconds)}`
                      : ''}
                    {deliv.is_mock ? '（Mock 演示件，不可验收）' : ''}
                  </strong>
                  <div className="m4-toolbar">
                    {deliv.is_partial && (
                      <span className="m4-badge busy">
                        自选组合（{deliv.included_shot_codes?.length ?? deliv.edl_json.length} 镜）
                      </span>
                    )}
                    <span
                      className={`m4-badge ${
                        deliv.acceptance?.decision === 'accepted'
                          ? 'ok'
                          : deliv.acceptance?.decision === 'rejected'
                            ? 'warn'
                            : ''
                      }`}
                    >
                      {deliv.acceptance ? `验收：${deliv.acceptance.decision}` : '待观看验收'}
                    </span>
                  </div>
                </div>
                {deliv.included_shot_codes && deliv.included_shot_codes.length > 0 && (
                  <div className="m4-footer-note">
                    包含镜次：{deliv.included_shot_codes.join(' → ')}
                  </div>
                )}

                {deliv.media_url && (
                  <video
                    src={deliv.media_url}
                    controls
                    width={480}
                    preload="metadata"
                    onError={() => setUnplayableDelivIds((prev) => ({ ...prev, [deliv.id]: true }))}
                  />
                )}
                {unplayableDelivIds[deliv.id] && (
                  <div className="m4-footer-note">
                    当前为无损母带（.mkv）或影视母带（ProRes .mov），浏览器无法直接解码播放；请点击「打开所在文件夹」或「下载成片」使用本机播放器或剪辑软件查看。
                  </div>
                )}

                <div className="m4-toolbar">
                  {deliv.media_url && (
                    <a className="btn-secondary" href={deliv.media_url} download={`${ep.episode_code}_v${deliv.version}${fileExt}`}>
                      下载成片 {fileExt.replace('.', '').toUpperCase()}
                    </a>
                  )}
                  {deliv.media_url && (
                    <button
                      type="button"
                      className="btn-secondary"
                      disabled={busyKey !== null}
                      onClick={() => void handleOpenFolder(deliv.id)}
                    >
                      <FolderOpen size={14} aria-hidden="true" />{' '}
                      {busyKey === `folder:${deliv.id}` ? '正在打开...' : '打开所在文件夹'}
                    </button>
                  )}
                  {deliv.subtitle_url && (
                    <a className="btn-secondary" href={deliv.subtitle_url} download={`${ep.episode_code}_v${deliv.version}.srt`}>
                      下载 SRT 字幕
                    </a>
                  )}
                </div>

                <div className="m4-toolbar">
                  <label className="m4-toolbar">
                    <input
                      type="checkbox"
                      checked={Boolean(watchedByDeliv[deliv.id])}
                      onChange={(e) => setWatchedByDeliv((prev) => ({ ...prev, [deliv.id]: e.target.checked }))}
                    />
                    已完整观看并核对画音与字幕
                  </label>
                  <input
                    className="m4-input"
                    style={{ maxWidth: 320 }}
                    placeholder="验收备注或驳回原因"
                    value={evidenceByDeliv[deliv.id] ?? ''}
                    onChange={(e) => setEvidenceByDeliv((prev) => ({ ...prev, [deliv.id]: e.target.value }))}
                  />
                  <button
                    type="button"
                    className="btn-primary"
                    disabled={busyKey !== null || deliv.is_mock}
                    onClick={() => void handleAcceptance(deliv.id, deliv.sha256, 'accepted')}
                  >
                    验收通过
                  </button>
                  <button
                    type="button"
                    className="btn-secondary"
                    disabled={busyKey !== null || deliv.is_mock}
                    onClick={() => void handleAcceptance(deliv.id, deliv.sha256, 'rejected')}
                  >
                    驳回返修
                  </button>
                </div>
                {deliv.media_url && !deliv.is_mock && <PostEnhancementPanel mode="manual4" projectId={projectId}
                  deliveryId={deliv.id} originalUrl={deliv.media_url} sha256={deliv.sha256}
                  accepted={deliv.acceptance?.decision === 'accepted'} />}
              </div>
              );
            })}
          </div>
          );
        })
      )}

      <div className="m4-footer-bar">
        <span className="m4-footer-note">仅接受来自四阶本轮已通过真实产物的 FFmpeg 装配结果，每次重装不覆盖历史版本。</span>
        <button
          type="button"
          className="btn-primary"
          disabled={!stage?.done}
          onClick={() => {
            void onRefresh();
            onMessage?.('已核对并确认本集四阶成片验收完成。', 'success');
          }}
        >
          成片验收完成
        </button>
      </div>
    </section>
  );
}
