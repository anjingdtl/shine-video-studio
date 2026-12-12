import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowLeft, Check, Film, Lock, Music, Pause, Play, RefreshCw, Scissors,
  Settings2, Sparkles, Upload, Video,
} from 'lucide-react';
import {
  mvApi,
  type MVAudioLockMode,
  type MVContinuityMode,
  type MVDeliveryProfile,
  type MVMusicPerformance,
  type MVOverview,
  type MVPerformanceMode,
  type MVProposal,
  type MVReferenceBinding,
  type MVSegmentPayload,
  type MVStageKey,
  type SharedLibraryAssetSummary,
} from './api';
import { LyricsPerformancePanel } from './LyricsPerformancePanel';
import { SegmentPerformanceEditor } from './SegmentPerformanceEditor';
import './mv.css';

const MV_STAGES: Array<{ key: MVStageKey; num: string; label: string; hint: string }> = [
  { key: 'creative', num: '①', label: '音乐与创意', hint: '导入原始母带、素材与导演意图' },
  { key: 'timeline', num: '②', label: '音乐导演与排片', hint: '唯一音乐时间轴 · AI初排与手工编辑' },
  { key: 'produce', num: '③', label: 'MV 独立制片', hint: 'Audio Lock 逐段出片与局部重拍' },
  { key: 'deliver', num: '④', label: '成片与交付', hint: '母带主时钟同步预览与高保真封装' },
];

const PERF_LABELS: Record<MVPerformanceMode, string> = {
  singing: '演唱表演 (singing)',
  dance: '自由舞蹈 (dance)',
  narrative: '剧情演绎 (narrative)',
  plate: '环境空镜 (plate)',
};

const LOCK_LABELS: Record<MVAudioLockMode, string> = {
  latent_mask: '原生音频潜空间锁定 (Audio Lock)',
  add_guide: '原生音频条件引导 (AddGuide · 实验)',
  none: '无音频驱动（纯画面）',
};

const CONT_LABELS: Record<MVContinuityMode, string> = {
  latent_hold: '钉住续写（默认 · 上镜尾段原样保留，只续写后面的画面 · 连拍多段人物不变形）',
  video_context: '视频上下文接续（备选 · 换机位/重新构图，保持人物与场景连续）',
  internal_cut: '镜内切接续（备选 · 承接上镜尾帧 + 0.5s 镜内硬切）',
  independent: '独立物理切镜（显式断开重置）',
};

const PRIMARY_MV_PROFILES: MVDeliveryProfile[] = ['lossless_mkv', 'prores_mov'];

const PROFILE_LABELS: Record<MVDeliveryProfile, string> = {
  lossless_mkv: '无损母带 .mkv（默认 · 画面无损 + 原音轨直封装）',
  prores_mov: '影视母带 ProRes .mov（ProRes 422 HQ + 24-bit PCM）',
  stream_copy: '原音轨直封装（兼容旧档位）',
  lossless_master: '无损母带版（MKV / FLAC 校验 PCM）',
  high_quality_aac: '高品质发布版（MP4 / AAC 320kbps · 有损）',
};

/** Labels for a selected take the server did not judge `current`. */
const SELECTION_LABELS: Record<string, string> = {
  superseded: '版本已变化',
  invalid: '候选已失效',
  incomplete: '候选未完成',
  missing: '待生产',
};

function isCurrent(selection: { status: string } | null | undefined): boolean {
  return selection?.status === 'current';
}

function fmtTime(sec: number): string {
  const s = Math.max(0, sec);
  const m = Math.floor(s / 60);
  const rem = s - m * 60;
  return `${String(m).padStart(2, '0')}:${rem.toFixed(2).padStart(5, '0')}`;
}

function fmtBytes(n: number | null | undefined): string {
  if (!n || n <= 0) return '0 KB';
  if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(2)} MB`;
  return `${Math.max(1, Math.round(n / 1024))} KB`;
}

function errMsg(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

type Props = {
  projectId: string;
  initialStage?: MVStageKey;
  onBackToProjects: () => void;
  onGoSetup: () => void;
  onMessage?: (text: string) => void;
};

export function MVStudioApp({
  projectId,
  initialStage,
  onBackToProjects,
  onGoSetup,
  onMessage,
}: Props) {
  const [stage, setStage] = useState<MVStageKey>(initialStage ?? 'creative');
  const [overview, setOverview] = useState<MVOverview | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [abandonArmed, setAbandonArmed] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  // Editable project settings form
  const [directorIntent, setDirectorIntent] = useState('');
  const [lyricsText, setLyricsText] = useState('');
  const [songLanguage, setSongLanguage] = useState('Chinese');
  const [resolutionKey, setResolutionKey] = useState('1344x768');
  const [fpsKey, setFpsKey] = useState('24/1');
  const [maxSegmentS, setMaxSegmentS] = useState(8);
  const [audioLockMode, setAudioLockMode] = useState<MVAudioLockMode>('latent_mask');
  const [acceleratorId, setAcceleratorId] = useState('pdd8');

  // Shared asset center picker
  const [libraryAssets, setLibraryAssets] = useState<SharedLibraryAssetSummary[]>([]);

  // Timeline editing state
  const [draftSegments, setDraftSegments] = useState<MVSegmentPayload[]>([]);
  const [draftPerformance, setDraftPerformance] = useState<MVMusicPerformance | null>(null);
  const draftBase = useRef<{ revision: number; masterSha: string } | null>(null);
  const [selectedSegKey, setSelectedSegKey] = useState<string>('');
  const [splitAtSeconds, setSplitAtSeconds] = useState<string>('');
  const [proposal, setProposal] = useState<MVProposal | null>(null);

  // Delivery controls
  const [deliveryProfile, setDeliveryProfile] = useState<MVDeliveryProfile>('lossless_mkv');
  const [upscaleEnabled, setUpscaleEnabled] = useState(false);
  const [retakeSeed, setRetakeSeed] = useState<string>('');

  // Master-clock synced preview (shared with lyrics/cluster audition)
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const playRangeEndRef = useRef<number | null>(null);
  const pendingAudioSeek = useRef<{ masterTime: number; resume: boolean } | null>(null);
  const [auditionSource, setAuditionSource] = useState<'master' | 'vocals'>('master');
  const [isPlaying, setIsPlaying] = useState(false);
  const [playheadS, setPlayheadS] = useState(0);
  const vocalPreview = stage === 'timeline' && auditionSource === 'vocals'
    && overview?.audio_analysis?.current_analysis?.vocals_media_url
    ? overview.audio_analysis.current_analysis : null;
  const playbackOffsetS = vocalPreview?.vocals_offset_s ?? 0;

  const reportInfo = useCallback((msg: string) => {
    setNotice(msg);
    onMessage?.(msg);
  }, [onMessage]);

  const syncLocalFromOverview = useCallback((ov: MVOverview, resetDrafts: boolean) => {
    setOverview(ov);
    if (!resetDrafts) return;
    setDirectorIntent(ov.settings.director_intent);
    setLyricsText(ov.settings.lyrics_text);
    setSongLanguage(ov.settings.song_language);
    setResolutionKey(`${ov.settings.width}x${ov.settings.height}`);
    setFpsKey(`${ov.settings.fps_num}/${ov.settings.fps_den}`);
    setMaxSegmentS(ov.settings.max_segment_s);
    setAudioLockMode(ov.settings.audio_lock_mode);
    setAcceleratorId(ov.settings.accelerator_id);
    if (ov.timeline && ov.master) {
      draftBase.current = { revision: ov.timeline.revision_no, masterSha: ov.master.sha256 };
      const nextDraft: MVSegmentPayload[] = ov.timeline.segments.map((s) => ({
        segment_key: s.segment_key,
        start_sample: s.start_sample,
        end_sample: s.end_sample,
        performance_mode: s.performance_mode,
        audio_lock_mode: s.audio_lock_mode,
        continuity_mode: s.continuity_mode,
        continuity_source_segment_key: s.continuity_source_segment_key,
        prompt_text: s.prompt_text,
        reference_bindings: s.reference_bindings,
        performance_plan: s.performance_plan ?? null,
        seed: s.seed,
        locked_by_user: s.locked_by_user,
      }));
      setDraftSegments(nextDraft);
      setDraftPerformance(ov.timeline.music_performance ?? null);
      setSelectedSegKey((prev) =>
        nextDraft.some((d) => d.segment_key === prev) ? prev : (nextDraft[0]?.segment_key ?? ''),
      );
    } else {
      draftBase.current = null;
      setDraftSegments([]);
      setDraftPerformance(null);
      setSelectedSegKey('');
    }
  }, []);

  const loadOverview = useCallback(async (resetDrafts = false) => {
    try {
      const ov = await mvApi.overview(projectId);
      syncLocalFromOverview(ov, resetDrafts);
      setError('');
    } catch (err) {
      setError(errMsg(err));
    } finally {
      setLoading(false);
    }
  }, [projectId, syncLocalFromOverview]);

  useEffect(() => {
    setLoading(true);
    void loadOverview(true);
    void mvApi.listSharedLibrary().then(setLibraryAssets);
  }, [projectId, loadOverview]);

  useEffect(() => {
    if (initialStage) setStage(initialStage);
  }, [initialStage]);

  const switchStage = (next: MVStageKey) => {
    if (stage === 'timeline' && next !== 'timeline' && auditionSource === 'vocals') handleChangeAuditionSource('master');
    setStage(next);
    window.history.replaceState(null, '', `#mv/${next}`);
  };

  // Poll while an MV production run is active
  const activeRun = useMemo(
    () => overview?.runs.find((r) => ['QUEUED', 'PENDING', 'RUNNING', 'PAUSE_REQUESTED', 'CANCEL_REQUESTED'].includes(r.status)) ?? null,
    [overview],
  );
  // A batch parked on an unknown submission is no longer active.  The server never resubmits
  // it and refuses to resume it; only the user's explicit decision (cancel) may give it up.
  const reviewRun = useMemo(
    () => (!activeRun && overview?.runs[0]?.status === 'NEEDS_REVIEW' ? overview.runs[0] : null),
    [overview, activeRun],
  );
  const activeAnalysisTask = useMemo(() => {
    const t = overview?.audio_analysis?.task;
    return t && (t.status === 'QUEUED' || t.status === 'RUNNING') ? t : null;
  }, [overview]);
  useEffect(() => {
    setAbandonArmed(false);
  }, [reviewRun?.id]);
  useEffect(() => {
    if (!activeRun && !activeAnalysisTask) return;
    const timer = window.setInterval(() => {
      void loadOverview(false);
    }, 3000);
    return () => window.clearInterval(timer);
  }, [activeRun, activeAnalysisTask, loadOverview]);

  const selectedServerSeg = useMemo(
    () => overview?.timeline?.segments.find((s) => s.segment_key === selectedSegKey) ?? null,
    [overview, selectedSegKey],
  );
  const selectedDraftIndex = useMemo(
    () => draftSegments.findIndex((s) => s.segment_key === selectedSegKey),
    [draftSegments, selectedSegKey],
  );
  const selectedDraft = selectedDraftIndex >= 0 ? draftSegments[selectedDraftIndex] : null;

  // Master-clock segment lookup for synchronized preview
  const previewSeg = useMemo(() => {
    if (!overview?.timeline || !overview.master) return null;
    const sample = Math.min(
      Math.max(0, Math.floor(playheadS * overview.master.sample_rate)),
      Math.max(0, overview.master.decoded_samples - 1),
    );
    return (
      overview.timeline.segments.find((s) => sample >= s.start_sample && sample < s.end_sample)
      ?? overview.timeline.segments[overview.timeline.segments.length - 1]
      ?? null
    );
  }, [overview, playheadS]);

  const previewCandidate = useMemo(() => {
    if (!previewSeg) return null;
    return previewSeg.candidates.find((c) => c.id === previewSeg.active_candidate_job_id && c.status === 'PASSED') ?? null;
  }, [previewSeg]);

  // Synchronize muted video element strictly to master audio clock
  useEffect(() => {
    const vid = videoRef.current;
    const aud = audioRef.current;
    if (!vid || !previewSeg || !previewCandidate?.media_url) return;
    const localOffset = Math.max(0, playheadS - previewSeg.start_s);
    if (Math.abs((vid.currentTime || 0) - localOffset) > 0.18) {
      try {
        vid.currentTime = localOffset;
      } catch {
        // Ignore seek before metadata loaded
      }
    }
    if (aud && !aud.paused && vid.paused) {
      void vid.play().catch(() => undefined);
    } else if ((!aud || aud.paused) && !vid.paused) {
      vid.pause();
    }
  }, [playheadS, previewSeg, previewCandidate]);

  const toggleMasterPlayback = () => {
    const aud = audioRef.current;
    if (!aud) return;
    playRangeEndRef.current = null;
    if (aud.paused) {
      void aud.play().then(() => setIsPlaying(true)).catch(() => undefined);
    } else {
      aud.pause();
      setIsPlaying(false);
    }
  };

  const seekMaster = (sec: number) => {
    const aud = audioRef.current;
    const dur = overview?.master?.duration_s ?? 0;
    const clamped = Math.max(0, Math.min(dur, sec));
    playRangeEndRef.current = null;
    setPlayheadS(clamped);
    if (aud) aud.currentTime = Math.max(0, clamped + playbackOffsetS);
  };

  const handleAuditionRange = (startS: number, endS?: number) => {
    const aud = audioRef.current;
    const dur = overview?.master?.duration_s ?? 0;
    const clampedStart = Math.max(0, Math.min(dur, startS));
    playRangeEndRef.current = endS != null && endS > clampedStart ? Math.min(dur, endS) : null;
    setPlayheadS(clampedStart);
    if (aud) {
      aud.currentTime = Math.max(0, clampedStart + playbackOffsetS);
      void aud.play().then(() => setIsPlaying(true)).catch(() => undefined);
    }
  };

  const handleChangeAuditionSource = (nextSrc: 'master' | 'vocals') => {
    if (auditionSource === nextSrc) return;
    const aud = audioRef.current;
    if (aud) {
      pendingAudioSeek.current ??= {
        masterTime: aud.readyState > 0 ? Math.max(0, aud.currentTime - playbackOffsetS) : playheadS,
        resume: !aud.paused,
      };
    }
    setAuditionSource(nextSrc);
  };

  const handleTriggerAnalysis = async (action: 'start' | 'cancel', forceRetry = false) => {
    setBusy(true);
    setError('');
    try {
      const res = await mvApi.triggerAnalysis(projectId, action === 'start' ? {
        action,
        force_retry: forceRetry,
        master_id: overview?.master?.id,
        expected_master_sha256: overview?.master?.sha256,
        lyrics_sha256: overview?.audio_analysis?.lyrics_sha256,
        idempotency_key: crypto.randomUUID(),
      } : { action, task_id: overview?.audio_analysis?.task?.id });
      syncLocalFromOverview(res.overview, false);
      reportInfo(action === 'cancel' ? '已请求取消后台歌词与声部分析。' : '已提交本机后台歌词与声部分析，完成后可试听并按需采用。');
    } catch (err) {
      setError(errMsg(err));
    } finally {
      setBusy(false);
    }
  };

  const handleAdoptPerformanceAndSave = async (draft: MVMusicPerformance) => {
    const base = draftBase.current;
    if (!base) return;
    setBusy(true);
    setError('');
    try {
      const res = await mvApi.saveTimeline(projectId, {
        expected_revision_no: base.revision,
        expected_master_sha256: base.masterSha,
        segments: draftSegments,
        music_performance: draft,
        source_kind: 'lyrics_performance_adoption',
      });
      syncLocalFromOverview(res.overview, true);
      const affected = res.adoption_impact?.affected_segments.map((seg) => `第 ${seg.ordinal} 段`) ?? [];
      const impact = !res.adoption_impact ? '' : affected.length > 0
        ? `本次涉及 ${affected.join('、')}，可在制片页查看候选变化。` : '本次保留了各段的制片安排。';
      reportInfo(`已采用歌词和演唱分工，保存为时间轴 v${res.revision_no}。${impact}`);
    } catch (err) {
      setError(errMsg(err));
    } finally {
      setBusy(false);
    }
  };

  // Actions
  const handleUploadMaster = async (file: File | null) => {
    if (!file) return;
    setBusy(true);
    setError('');
    try {
      const res = await mvApi.uploadMaster(projectId, file);
      syncLocalFromOverview(res.overview, true);
      reportInfo(`原始歌曲母带「${file.name}」已导入并生成初始时间轴（源字节保持不变）。`);
    } catch (err) {
      setError(errMsg(err));
    } finally {
      setBusy(false);
    }
  };

  const handleUploadRef = async (file: File | null, role: string) => {
    if (!file) return;
    setBusy(true);
    setError('');
    try {
      await mvApi.uploadReference(projectId, file, role, file.name.replace(/\.[^.]+$/, ''));
      await loadOverview(false);
      reportInfo(`参考素材「${file.name}」已加入 MV 素材列表。`);
    } catch (err) {
      setError(errMsg(err));
    } finally {
      setBusy(false);
    }
  };

  const handleSaveSettings = async () => {
    setBusy(true);
    setError('');
    try {
      const [w, h] = resolutionKey.split('x').map(Number);
      const [fn, fd] = fpsKey.split('/').map(Number);
      const ov = await mvApi.updateSettings(projectId, {
        width: w,
        height: h,
        fps_num: fn,
        fps_den: fd,
        max_segment_s: maxSegmentS,
        audio_lock_mode: audioLockMode,
        accelerator_id: acceleratorId,
        song_language: songLanguage,
        director_intent: directorIntent,
        lyrics_text: lyricsText,
      });
      syncLocalFromOverview(ov, true);
      reportInfo('MV 创意与制作参数已保存。');
    } catch (err) {
      setError(errMsg(err));
    } finally {
      setBusy(false);
    }
  };

  const updateSelectedDraft = (patch: Partial<MVSegmentPayload>) => {
    if (selectedDraftIndex < 0) return;
    setDraftSegments((prev) => prev.map((item, idx) => (idx === selectedDraftIndex ? { ...item, ...patch } : item)));
  };

  const toggleBinding = (binding: MVReferenceBinding) => {
    if (!selectedDraft) return;
    const keyOf = (b: MVReferenceBinding) =>
      b.source === 'library' ? `lib:${b.library_version_id}` : `asset:${b.asset_id}`;
    const targetKey = keyOf(binding);
    const exists = selectedDraft.reference_bindings.some((b) => keyOf(b) === targetKey);
    const next = exists
      ? selectedDraft.reference_bindings.filter((b) => keyOf(b) !== targetKey)
      : [...selectedDraft.reference_bindings, binding];
    updateSelectedDraft({ reference_bindings: next });
  };

  const applySelectedBindingsToAll = () => {
    if (!selectedDraft) return;
    setDraftSegments((prev) =>
      prev.map((seg) => (seg.locked_by_user ? seg : { ...seg, reference_bindings: [...selectedDraft.reference_bindings] })),
    );
    reportInfo('已将当前段的参考素材绑定应用到所有未锁定片段（点击「保存时间轴」后落库）。');
  };

  const handleSplitSelected = () => {
    if (!selectedDraft || !overview?.master) return;
    const sr = overview.master.sample_rate;
    const t = splitAtSeconds.trim() ? Number(splitAtSeconds) : NaN;
    const splitSample = Number.isFinite(t)
      ? Math.round(t * sr)
      : Math.floor((selectedDraft.start_sample + selectedDraft.end_sample) / 2);
    if (splitSample <= selectedDraft.start_sample + sr * 0.25 || splitSample >= selectedDraft.end_sample - sr * 0.25) {
      setError('切分点必须落在当前段内部且两端各保留至少 0.25 秒。');
      return;
    }
    const left: MVSegmentPayload = { ...selectedDraft, end_sample: splitSample };
    const rightKey = `seg-${Math.random().toString(36).slice(2, 8)}`;
    // The two halves were one shot, so the right one continues from the left by the default join.
    const right: MVSegmentPayload = {
      ...selectedDraft,
      segment_key: rightKey,
      start_sample: splitSample,
      end_sample: selectedDraft.end_sample,
      continuity_mode: overview.capabilities.default_continuity_mode,
      continuity_source_segment_key: left.segment_key,
      locked_by_user: false,
    };
    setDraftSegments((prev) => {
      const tail = prev.slice(selectedDraftIndex + 1).map((item, idx) =>
        idx === 0 && item.continuity_source_segment_key === left.segment_key
          ? { ...item, continuity_source_segment_key: rightKey }
          : item,
      );
      return [...prev.slice(0, selectedDraftIndex), left, right, ...tail];
    });
    setSplitAtSeconds('');
    setError('');
  };

  const handleMergeWithNext = () => {
    if (selectedDraftIndex < 0 || selectedDraftIndex >= draftSegments.length - 1) return;
    const cur = draftSegments[selectedDraftIndex];
    const nxt = draftSegments[selectedDraftIndex + 1];
    const merged: MVSegmentPayload = { ...cur, end_sample: nxt.end_sample };
    setDraftSegments((prev) => [
      ...prev.slice(0, selectedDraftIndex),
      merged,
      ...prev.slice(selectedDraftIndex + 2),
    ]);
  };

  const handleAdjustEndSeconds = (newEndSec: number) => {
    if (!overview?.master || selectedDraftIndex < 0 || selectedDraftIndex >= draftSegments.length - 1) return;
    const sr = overview.master.sample_rate;
    const cur = draftSegments[selectedDraftIndex];
    const nxt = draftSegments[selectedDraftIndex + 1];
    const newSample = Math.round(newEndSec * sr);
    if (newSample <= cur.start_sample + sr * 0.25 || newSample >= nxt.end_sample - sr * 0.25) return;
    setDraftSegments((prev) =>
      prev.map((item, idx) => {
        if (idx === selectedDraftIndex) return { ...item, end_sample: newSample };
        if (idx === selectedDraftIndex + 1) return { ...item, start_sample: newSample };
        return item;
      }),
    );
  };

  const handleSaveTimeline = async () => {
    const base = draftBase.current;
    if (!base) return;
    setBusy(true);
    setError('');
    try {
      const res = await mvApi.saveTimeline(projectId, {
        expected_revision_no: base.revision,
        expected_master_sha256: base.masterSha,
        segments: draftSegments,
        source_kind: 'manual_edit',
      });
      syncLocalFromOverview(res.overview, true);
      setDraftPerformance(draftPerformance);
      reportInfo(`时间轴 v${res.revision_no} 已保存并完成全局帧映射校验。`);
    } catch (err) {
      setError(errMsg(err));
    } finally {
      setBusy(false);
    }
  };

  const handlePropose = async (useLlm: boolean) => {
    setBusy(true);
    setError('');
    try {
      const prop = await mvApi.proposeTimeline(projectId, { director_intent: directorIntent, use_llm: useLlm });
      setProposal(prop);
      reportInfo(`已生成排片建议（${prop.segments.length} 段，来源：${prop.source}）。可核对后一键应用，不会覆写已锁定段。`);
    } catch (err) {
      setError(errMsg(err));
    } finally {
      setBusy(false);
    }
  };

  const handleApplyProposal = async () => {
    if (!proposal || !overview?.timeline) return;
    setBusy(true);
    setError('');
    try {
      const res = await mvApi.applyProposal(projectId, {
        expected_revision_no: overview.timeline.revision_no,
        segments: proposal.segments,
      });
      syncLocalFromOverview(res.overview, true);
      setProposal(null);
      reportInfo(`已应用排片建议至时间轴 v${res.revision_no}（手工锁定段保持不变）。`);
    } catch (err) {
      setError(errMsg(err));
    } finally {
      setBusy(false);
    }
  };

  const handleStartRun = async (scope: 'all' | 'segments', keys?: string[]) => {
    setBusy(true);
    setError('');
    try {
      const parsedSeed = retakeSeed.trim() ? Number(retakeSeed.trim()) : null;
      const res = await mvApi.startRun(projectId, {
        scope_kind: scope,
        segment_keys: keys,
        seed_override: Number.isFinite(parsedSeed) ? parsedSeed : null,
      });
      syncLocalFromOverview(res.overview, false);
      reportInfo(scope === 'all' ? '已启动全曲 MV 生产批次，后台唯一 Worker 将逐段渲染。' : `已启动局部重拍（${keys?.join(', ')}）。`);
      if (stage !== 'produce') switchStage('produce');
    } catch (err) {
      setError(errMsg(err));
    } finally {
      setBusy(false);
    }
  };

  const handleControlRun = async (runId: string, action: 'pause' | 'resume' | 'cancel') => {
    setBusy(true);
    setError('');
    try {
      const res = await mvApi.controlRun(projectId, runId, action);
      syncLocalFromOverview(res.overview, false);
      reportInfo(`生产批次状态已更新为 ${res.status}。`);
    } catch (err) {
      setError(errMsg(err));
    } finally {
      setBusy(false);
    }
  };

  const handleSelectCandidate = async (segmentKey: string, jobId: string) => {
    setBusy(true);
    setError('');
    try {
      const res = await mvApi.selectCandidate(projectId, segmentKey, jobId);
      syncLocalFromOverview(res.overview, false);
      const staleNote = res.invalidated_dependant_job_ids.length
        ? `（已标记 ${res.invalidated_dependant_job_ids.length} 个直接依赖下游候选待重拍）`
        : '';
      reportInfo(`已切换片段 ${segmentKey} 的成片采用版本${staleNote}。`);
    } catch (err) {
      setError(errMsg(err));
    } finally {
      setBusy(false);
    }
  };

  const handleAssembleDelivery = async () => {
    setBusy(true);
    setError('');
    try {
      const res = await mvApi.assembleDelivery(projectId, {
        delivery_profile: deliveryProfile,
        upscale_enabled: upscaleEnabled,
      });
      syncLocalFromOverview(res.overview, false);
      reportInfo(`高保真 MV 成片 v${res.delivery.version_no} 导出完成（${res.delivery.container}/${res.delivery.audio_codec}）。`);
    } catch (err) {
      setError(errMsg(err));
    } finally {
      setBusy(false);
    }
  };

  if (loading && !overview) {
    return <section className="mv-card">正在读取 MV Studio 工作台…</section>;
  }
  if (!overview) {
    return (
      <section className="mv-card">
        <p className="failure" role="alert">{error || '无法读取 MV 作品数据。'}</p>
        <div className="mv-row">
          <button type="button" className="btn-secondary" onClick={onBackToProjects}>返回项目管理</button>
          <button type="button" className="btn-secondary" onClick={() => void loadOverview(true)}>重试</button>
        </div>
      </section>
    );
  }

  const master = overview.master;
  const timeline = overview.timeline;

  return (
    <div className="mv-shell" data-testid="mv-studio-app">
      <header className="mv-topbar">
        <div className="mv-topbar-title">
          <button type="button" className="btn-text" onClick={onBackToProjects}>
            <ArrowLeft size={14} /> 项目管理
          </button>
          <Music size={18} />
          <h1>{overview.project.title}</h1>
          <span className="mv-badge">Shine MV Studio V1.0</span>
          {activeRun && <span className="mv-badge warn">生产中 · {activeRun.status}</span>}
          {overview.summary.all_done && <span className="mv-badge ok"><Check size={12} />已交付</span>}
        </div>
        <div className="mv-row">
          <button type="button" className="btn-secondary" onClick={() => void loadOverview(false)} disabled={busy}>
            <RefreshCw size={14} /> 刷新
          </button>
          <button type="button" className="btn-secondary" onClick={onGoSetup}>
            <Settings2 size={14} /> 基础配置
          </button>
        </div>
      </header>

      {overview.legacy_continuity && (
        <div className="mv-card" role="alert" data-testid="mv-legacy-continuity" style={{ borderColor: '#f59e0b' }}>
          <strong>旧版接续策略已停止支持</strong>
          <span>{overview.legacy_continuity.message}</span>
          <span>
            仍在使用旧策略的片段：{overview.legacy_continuity.segment_keys.join('、')}
            （{overview.legacy_continuity.retired_modes.join(' / ')}）
          </span>
          <div className="mv-row">
            <button type="button" className="btn-primary" onClick={onBackToProjects}>
              新建 MV 项目
            </button>
          </div>
        </div>
      )}

      <nav className="mv-stage-rail" aria-label="MV 制作四阶段">
        {MV_STAGES.map((item) => (
          <button
            key={item.key}
            type="button"
            className={`mv-stage-tab ${stage === item.key ? 'active' : ''}`}
            onClick={() => switchStage(item.key)}
          >
            <strong>{item.num} {item.label}</strong>
            <span>{item.hint}</span>
          </button>
        ))}
      </nav>

      {error && (
        <div className="mv-card" role="alert" style={{ borderColor: '#ef4444' }}>
          <strong>操作未完成</strong>
          <span>{error}</span>
          <div className="mv-row">
            <button type="button" className="btn-secondary" onClick={onGoSetup}>检查基础配置</button>
            <button type="button" className="btn-text" onClick={() => setError('')}>关闭提示</button>
          </div>
        </div>
      )}
      {notice && !error && (
        <div className="mv-card" role="status" style={{ borderColor: 'rgba(34,197,94,0.45)' }}>
          <span>{notice}</span>
        </div>
      )}

      {/* Hidden single authoritative master audio element shared by Timeline & Delivery preview */}
      {master && (
        <audio
          ref={audioRef}
          src={vocalPreview?.vocals_media_url ?? master.media_url}
          preload="metadata"
          onLoadedMetadata={(event) => {
            const pending = pendingAudioSeek.current;
            if (!pending) return;
            pendingAudioSeek.current = null;
            const audio = event.currentTarget;
            audio.currentTime = Math.max(0, Math.min(audio.duration, pending.masterTime + playbackOffsetS));
            if (pending.resume) void audio.play().catch(() => undefined);
          }}
          onTimeUpdate={(e) => {
            if (pendingAudioSeek.current) return;
            const cur = Math.max(0, Math.min(master.duration_s, e.currentTarget.currentTime - playbackOffsetS));
            setPlayheadS(cur);
            if (playRangeEndRef.current != null && cur >= playRangeEndRef.current) {
              e.currentTarget.pause();
              playRangeEndRef.current = null;
              setIsPlaying(false);
            }
          }}
          onEnded={() => {
            playRangeEndRef.current = null;
            setIsPlaying(false);
          }}
          onPause={() => setIsPlaying(false)}
          onPlay={() => setIsPlaying(true)}
        />
      )}

      {/* ==================== STAGE 1: 音乐与创意 ==================== */}
      <section hidden={stage !== 'creative'} className="mv-grid-2" aria-label="音乐与创意">
        <div className="mv-card">
          <h2>1. 原始歌曲母带（源字节永久受保护）</h2>
          <p style={{ margin: 0, opacity: 0.8, fontSize: '0.84rem' }}>
            支持 WAV / FLAC / MP3 等 FFmpeg 可解码格式。母带文件永不转码覆盖，H3 生成音轨永不进入成片。
          </p>
          <label className="btn-primary" style={{ width: 'fit-content', cursor: 'pointer' }}>
            <Upload size={14} /> {master ? '导入新版本母带' : '上传原始歌曲母带'}
            <input
              type="file"
              accept="audio/*,.wav,.flac,.mp3,.m4a,.ogg"
              style={{ display: 'none' }}
              disabled={busy}
              onChange={(e) => {
                void handleUploadMaster(e.target.files?.[0] ?? null);
                e.currentTarget.value = '';
              }}
            />
          </label>

          {master ? (
            <>
              <div className="mv-meta-grid">
                <div className="mv-meta-item"><small>当前版本</small><b>v{master.version_no} · {master.filename}</b></div>
                <div className="mv-meta-item"><small>精确时长</small><b>{fmtTime(master.duration_s)} ({master.duration_s.toFixed(3)}s)</b></div>
                <div className="mv-meta-item"><small>采样率 / 声道</small><b>{master.sample_rate} Hz / {master.channels}ch</b></div>
                <div className="mv-meta-item"><small>编码 / 位深</small><b>{master.codec} / {master.bit_depth ? `${master.bit_depth}-bit` : '未提供'}</b></div>
                <div className="mv-meta-item"><small>解码样本数</small><b>{master.decoded_samples.toLocaleString()}</b></div>
                <div className="mv-meta-item"><small>母带 SHA-256</small><b>{master.sha256.slice(0, 12)}…</b></div>
              </div>
              <div className="mv-row">
                <button type="button" className="btn-secondary" onClick={toggleMasterPlayback}>
                  {isPlaying ? <><Pause size={14} /> 暂停试听</> : <><Play size={14} /> 试听原母带</>}
                </button>
                <span style={{ fontSize: '0.84rem', opacity: 0.85 }}>
                  {fmtTime(playheadS)} / {fmtTime(master.duration_s)}
                  {overview.analysis?.estimated_bpm ? ` · 参考 BPM ≈ ${overview.analysis.estimated_bpm}` : ''}
                </span>
              </div>
            </>
          ) : (
            <p style={{ opacity: 0.7 }}>尚未导入歌曲。导入后即可直接进入人工或 AI 排片。</p>
          )}

          <h3>2. 人物、场景与参考素材</h3>
          <div className="mv-row">
            <label className="btn-secondary" style={{ cursor: 'pointer' }}>
              <Upload size={14} /> 上传人物参考图
              <input
                type="file"
                accept="image/*"
                style={{ display: 'none' }}
                disabled={busy}
                onChange={(e) => { void handleUploadRef(e.target.files?.[0] ?? null, 'subject'); e.currentTarget.value = ''; }}
              />
            </label>
            <label className="btn-secondary" style={{ cursor: 'pointer' }}>
              <Upload size={14} /> 上传场景/服装/视频参考
              <input
                type="file"
                accept="image/*,video/*"
                style={{ display: 'none' }}
                disabled={busy}
                onChange={(e) => { void handleUploadRef(e.target.files?.[0] ?? null, 'scene'); e.currentTarget.value = ''; }}
              />
            </label>
          </div>
          {overview.references.length > 0 && (
            <div className="mv-ref-grid">
              {overview.references.map((r) => (
                <div key={r.id} className="mv-ref-card">
                  {r.family === 'image' ? (
                    <img className="mv-ref-thumb" src={r.media_url} alt={r.name} />
                  ) : (
                    <video className="mv-ref-thumb" src={r.media_url} muted />
                  )}
                  <b style={{ fontSize: '0.8rem', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{r.name}</b>
                  <small style={{ opacity: 0.7 }}>{r.role} · {r.family}</small>
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="mv-card">
          <h2>3. 导演意图与 MV 制片规格</h2>
          <label className="mv-field">
            <span>导演整体意图（自然语言描述风格、场景、情绪与镜头氛围）</span>
            <textarea
              rows={4}
              value={directorIntent}
              onChange={(e) => setDirectorIntent(e.target.value)}
              placeholder="例如：霓虹雨夜天台与废弃剧院交替，暖金逆光，镜头随副歌渐进推近，人物自然抒情演唱…"
            />
          </label>
          <label className="mv-field">
            <span>可选歌词 / LRC 时间戳（仅辅助排片，不强转短剧对白）</span>
            <textarea
              rows={4}
              value={lyricsText}
              onChange={(e) => setLyricsText(e.target.value)}
              placeholder="[00:00.00] 粘贴 LRC 或纯文本歌词（可留空）"
            />
          </label>
          {master && overview.audio_analysis && (
            <div className="mv-advisory info" data-testid="mv-stage1-audio-analysis-status">
              <div className="mv-row" style={{ justifyContent: 'space-between' }}>
                <span>
                  {activeAnalysisTask
                    ? (activeAnalysisTask.progress_message || '正在后台执行本机歌词对时与演唱者簇分析…')
                    : overview.audio_analysis.current_analysis?.report
                      ? '本机歌词对时与歌手簇建议已就绪，可在「② 音乐导演与排片」试听并采用。'
                      : overview.audio_analysis.capability_ready
                        ? '本机歌词对时模型已就绪；保存歌词或在「② 排片」可启动分析。'
                        : '可选「歌词对时与演唱者建议」增强模型尚未安装（不影响手动 MV 排片与生产）。'}
                </span>
                <div className="mv-row">
                  {overview.audio_analysis.current_analysis?.report?.asr_draft_text && (
                    <button
                      type="button"
                      className="btn-secondary"
                      data-testid="mv-fill-asr-draft"
                      onClick={() => {
                        const draft = overview.audio_analysis?.current_analysis?.report?.asr_draft_text || '';
                        if (draft) {
                          setLyricsText(draft);
                          reportInfo('已填入本机 ASR 识别草稿（识别建议），请核对并点击「保存设置」。');
                        }
                      }}
                    >
                      填入 ASR 识别草稿（识别建议）
                    </button>
                  )}
                  {!overview.audio_analysis.capability_ready && (
                    <button type="button" className="btn-text" onClick={onGoSetup}>
                      基础配置安装
                    </button>
                  )}
                </div>
              </div>
            </div>
          )}
          <div className="mv-form-grid">
            <label className="mv-field">
              <span>演唱语言</span>
              <input value={songLanguage} onChange={(e) => setSongLanguage(e.target.value)} />
            </label>
            <label className="mv-field">
              <span>输出画幅</span>
              <select value={resolutionKey} onChange={(e) => setResolutionKey(e.target.value)}>
                <option value="1344x768">16:9 横屏 (1344×768)</option>
                <option value="768x1344">9:16 竖屏 (768×1344)</option>
                <option value="960x960">1:1 方形 (960×960)</option>
              </select>
            </label>
            <label className="mv-field">
              <span>目标帧率（有理数）</span>
              <select value={fpsKey} onChange={(e) => setFpsKey(e.target.value)}>
                <option value="24/1">24 fps (H3 原生推荐)</option>
                <option value="25/1">25 fps (PAL)</option>
                <option value="24000/1001">23.976 fps (24000/1001)</option>
              </select>
            </label>
            <label className="mv-field">
              <span>单段最大时长 (4–24 秒；超过 10 秒的段按长镜头一次采样，更慢但中途没有接缝)</span>
              <input
                type="number"
                min={4}
                max={24}
                step={0.5}
                value={maxSegmentS}
                onChange={(e) => setMaxSegmentS(Number(e.target.value))}
              />
            </label>
            <label className="mv-field">
              <span>音频驱动模式</span>
              <select value={audioLockMode} onChange={(e) => setAudioLockMode(e.target.value as MVAudioLockMode)}>
                {(Object.keys(LOCK_LABELS) as MVAudioLockMode[]).map((k) => (
                  <option key={k} value={k}>{LOCK_LABELS[k]}</option>
                ))}
              </select>
            </label>
            <label className="mv-field">
              <span>H3 采样预设</span>
              <select value={acceleratorId} onChange={(e) => setAcceleratorId(e.target.value)}>
                <option value="pdd8">PDD 8 步加速（默认推荐）</option>
                <option value="native20">原生 20 步采样</option>
              </select>
            </label>
          </div>
          <div className="mv-row">
            <button type="button" className="btn-primary" disabled={busy} onClick={() => void handleSaveSettings()}>
              保存设置
            </button>
            {master && (
              <button type="button" className="btn-secondary" onClick={() => switchStage('timeline')}>
                前往 ② 音乐导演与排片 →
              </button>
            )}
          </div>
        </div>
      </section>

      {/* ==================== STAGE 2: 音乐导演与排片 ==================== */}
      <section hidden={stage !== 'timeline'} className="mv-shell" aria-label="音乐导演与排片">
        {!master || !timeline ? (
          <div className="mv-card">
            <p>请先在「① 音乐与创意」导入原始歌曲母带，系统将自动建立精确采样坐标时间轴。</p>
            <button type="button" className="btn-primary" style={{ width: 'fit-content' }} onClick={() => switchStage('creative')}>
              去导入歌曲
            </button>
          </div>
        ) : (
          <>
            <div className="mv-card">
              <div className="mv-row" style={{ justifyContent: 'space-between' }}>
                <div>
                  <h2>唯一音乐时间轴（v{timeline.revision_no} · 共 {timeline.total_frames} 帧 · 尾差 {(timeline.tail_residual_s * 1000).toFixed(1)} ms）</h2>
                  <small style={{ opacity: 0.75 }}>
                    所有区间以母带采样坐标为唯一事实，总帧数覆盖母带末尾，无累积漂移。
                  </small>
                </div>
                <div className="mv-row">
                  <button type="button" className="btn-secondary" onClick={toggleMasterPlayback}>
                    {isPlaying ? <><Pause size={14} /> 暂停</> : <><Play size={14} /> 试听</>}
                  </button>
                  <button type="button" className="btn-secondary" disabled={busy} onClick={() => void handlePropose(true)}>
                    <Sparkles size={14} /> AI 导演初排
                  </button>
                  <button type="button" className="btn-secondary" disabled={busy} onClick={() => void handlePropose(false)}>
                    按能量低谷自动分段
                  </button>
                  <button type="button" className="btn-primary" disabled={busy} onClick={() => void handleSaveTimeline()}>
                    保存时间轴
                  </button>
                </div>
              </div>

              {proposal && (
                <div className="mv-card" style={{ borderColor: '#818cf8' }}>
                  <div className="mv-row" style={{ justifyContent: 'space-between' }}>
                    <span>
                      已生成 <b>{proposal.segments.length}</b> 段排片建议（来源：{proposal.source}）；应用时将自动保留手工锁定段。
                    </span>
                    <div className="mv-row">
                      <button type="button" className="btn-primary" disabled={busy} onClick={() => void handleApplyProposal()}>
                        一键应用建议
                      </button>
                      <button type="button" className="btn-text" onClick={() => setProposal(null)}>忽略</button>
                    </div>
                  </div>
                </div>
              )}

              <div className="mv-waveform-box">
                <div
                  className="mv-waveform-bars"
                  title="点击波形任意位置跳转试听"
                  onClick={(e) => {
                    const rect = e.currentTarget.getBoundingClientRect();
                    const ratio = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
                    seekMaster(ratio * master.duration_s);
                  }}
                >
                  {(overview.analysis?.waveform_peaks?.length ? overview.analysis.waveform_peaks : Array.from({ length: 120 }, () => 0.35)).map((pk, idx) => (
                    <div
                      key={idx}
                      className="mv-waveform-bar"
                      style={{ height: `${Math.max(8, Math.round(pk * 100))}%` }}
                    />
                  ))}
                  <div
                    className="mv-playhead"
                    style={{ left: `${master.duration_s > 0 ? (playheadS / master.duration_s) * 100 : 0}%` }}
                  />
                </div>

                <div className="mv-timeline-track" role="list" aria-label="时间轴片段列表">
                  {draftSegments.map((seg, idx) => {
                    const widthPct = ((seg.end_sample - seg.start_sample) / master.decoded_samples) * 100;
                    const serverSeg = timeline.segments.find((s) => s.segment_key === seg.segment_key);
                    const selection = serverSeg?.selection ?? null;
                    // Only the server's verdict marks a segment done, stale or invalid.
                    const pillState = isCurrent(selection)
                      ? 'done'
                      : selection?.status === 'invalid'
                        ? 'invalid'
                        : selection && selection.status !== 'missing'
                          ? 'stale'
                          : '';
                    const selectionLabel = selection ? SELECTION_LABELS[selection.status] : undefined;
                    return (
                      <button
                        key={seg.segment_key ?? idx}
                        type="button"
                        style={{ flex: `0 0 ${Math.max(4, widthPct)}%` }}
                        className={`mv-seg-pill ${seg.segment_key === selectedSegKey ? 'selected' : ''} ${pillState}`}
                        title={selection?.reasons?.length ? selection.reasons.join(' ') : undefined}
                        onClick={() => {
                          setSelectedSegKey(seg.segment_key ?? '');
                          seekMaster(seg.start_sample / master.sample_rate);
                        }}
                      >
                        <strong style={{ fontSize: '0.8rem' }}>
                          #{idx + 1} {seg.locked_by_user ? '🔒' : ''} {seg.performance_mode}
                        </strong>
                        <small>
                          {(seg.start_sample / master.sample_rate).toFixed(1)}s–{(seg.end_sample / master.sample_rate).toFixed(1)}s
                          {selectionLabel ? ` · ${selectionLabel}` : ''}
                        </small>
                      </button>
                    );
                  })}
                </div>
              </div>
            </div>

            <LyricsPerformancePanel
              master={master}
              audioAnalysis={overview.audio_analysis}
              draftPerformance={draftPerformance}
              onChangeDraft={setDraftPerformance}
              references={overview.references}
              libraryAssets={libraryAssets}
              playheadS={playheadS}
              isPlaying={isPlaying}
              auditionSource={vocalPreview ? 'vocals' : 'master'}
              onChangeAuditionSource={handleChangeAuditionSource}
              onAuditionRange={handleAuditionRange}
              onAdoptAndSave={(draft) => void handleAdoptPerformanceAndSave(draft)}
              onCompareAnchor={(analysis_id, span) => mvApi.compareSingerAnchor(projectId, {
                analysis_id, start_sample: span.start_sample, end_sample: span.end_sample,
              })}
              onTriggerAnalysis={(action, forceRetry) => void handleTriggerAnalysis(action, forceRetry)}
              onGoSetup={onGoSetup}
              busy={busy}
              lockedCount={draftSegments.filter((s) => s.locked_by_user).length}
            />

            {selectedDraft && (
              <div className="mv-grid-2">
                <div className="mv-card">
                  <div className="mv-row" style={{ justifyContent: 'space-between' }}>
                    <h3>编辑片段 #{selectedDraftIndex + 1} ({selectedDraft.segment_key})</h3>
                    <label className="mv-row" style={{ fontSize: '0.82rem', cursor: 'pointer' }}>
                      <input
                        type="checkbox"
                        checked={selectedDraft.locked_by_user}
                        onChange={(e) => updateSelectedDraft({ locked_by_user: e.target.checked })}
                      />
                      <Lock size={13} /> 手工锁定（AI 排片不覆写）
                    </label>
                  </div>

                  <div className="mv-form-grid">
                    <label className="mv-field">
                      <span>起始时间 (秒)</span>
                      <input value={(selectedDraft.start_sample / master.sample_rate).toFixed(3)} readOnly />
                    </label>
                    <label className="mv-field">
                      <span>结束时间 (秒 · 联动下一段)</span>
                      <input
                        type="number"
                        step={0.1}
                        disabled={selectedDraftIndex >= draftSegments.length - 1}
                        value={Number((selectedDraft.end_sample / master.sample_rate).toFixed(3))}
                        onChange={(e) => handleAdjustEndSeconds(Number(e.target.value))}
                      />
                    </label>
                    <label className="mv-field">
                      <span>表演模式</span>
                      <select
                        value={selectedDraft.performance_mode}
                        onChange={(e) => {
                          const pm = e.target.value as MVPerformanceMode;
                          updateSelectedDraft({
                            performance_mode: pm,
                            audio_lock_mode: pm === 'plate' ? 'none' : (selectedDraft.audio_lock_mode === 'none' ? audioLockMode : selectedDraft.audio_lock_mode),
                          });
                        }}
                      >
                        {(Object.keys(PERF_LABELS) as MVPerformanceMode[]).map((k) => (
                          <option key={k} value={k}>{PERF_LABELS[k]}</option>
                        ))}
                      </select>
                    </label>
                    <label className="mv-field">
                      <span>驱动模式</span>
                      <select
                        value={selectedDraft.audio_lock_mode ?? audioLockMode}
                        onChange={(e) => updateSelectedDraft({ audio_lock_mode: e.target.value as MVAudioLockMode })}
                      >
                        {(Object.keys(LOCK_LABELS) as MVAudioLockMode[]).map((k) => (
                          <option key={k} value={k}>{LOCK_LABELS[k]}</option>
                        ))}
                      </select>
                    </label>
                    <label className="mv-field">
                      <span>接续模式</span>
                      <select
                        value={selectedDraft.continuity_mode}
                        onChange={(e) => {
                          const cm = e.target.value as MVContinuityMode;
                          const prevKey = selectedDraftIndex > 0 ? draftSegments[selectedDraftIndex - 1].segment_key : null;
                          updateSelectedDraft({
                            continuity_mode: cm,
                            continuity_source_segment_key: cm === 'independent' ? null : prevKey,
                          });
                        }}
                      >
                        {overview.capabilities.continuity_modes.map((k) => (
                          <option key={k} value={k} disabled={k !== 'independent' && selectedDraftIndex === 0}>
                            {CONT_LABELS[k] ?? k}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label className="mv-field">
                      <span>固定种子（留空随机）</span>
                      <input
                        type="number"
                        value={selectedDraft.seed ?? ''}
                        onChange={(e) => updateSelectedDraft({ seed: e.target.value ? Number(e.target.value) : null })}
                      />
                    </label>
                  </div>

                  <div className="mv-row">
                    <input
                      type="number"
                      step={0.1}
                      placeholder="切分秒数（留空中点切分）"
                      value={splitAtSeconds}
                      onChange={(e) => setSplitAtSeconds(e.target.value)}
                      style={{ width: 190, padding: '6px 8px', borderRadius: 8, border: '1px solid var(--border, #2e3340)', background: 'var(--bg, #0f1117)', color: 'inherit' }}
                    />
                    <button type="button" className="btn-secondary" onClick={handleSplitSelected}>
                      <Scissors size={14} /> 拆分此段
                    </button>
                    <button
                      type="button"
                      className="btn-secondary"
                      disabled={selectedDraftIndex >= draftSegments.length - 1}
                      onClick={handleMergeWithNext}
                    >
                      与下一段合并
                    </button>
                  </div>

                  <label className="mv-field">
                    <span>自然语言表演与运镜提示词（可用 &lt;Picture 1&gt; 引用下方绑定素材；支持手写 [Shot 2] At 00:03.000 做镜内切镜）</span>
                    <textarea
                      rows={5}
                      value={selectedDraft.prompt_text}
                      onChange={(e) => updateSelectedDraft({ prompt_text: e.target.value })}
                      placeholder="例如：中近景镜头，<Picture 1> 在霓虹夜色天台深情演唱，随节奏轻微摆动身体并抬手，镜头缓慢推近…"
                    />
                  </label>

                  {selectedServerSeg?.performance_projection && (
                    <div className="mv-advisory info" data-testid="mv-seg-performance-projection">
                      <strong>本段演唱分工投影：</strong>
                      {selectedServerSeg.performance_projection.summary_text}
                      {selectedServerSeg.performance_advice?.map((adv, idx) => (
                        <div key={idx} className={`mv-advisory ${adv.severity === 'err' ? 'err' : adv.severity === 'warn' ? 'warn' : 'info'}`}>
                          建议：{adv.message}
                        </div>
                      ))}
                    </div>
                  )}

                  {selectedDraft.performance_mode !== 'plate' && (
                    <SegmentPerformanceEditor
                      segment={selectedDraft}
                      sampleRate={master.sample_rate}
                      cast={draftPerformance?.singer_cast_map ?? {}}
                      update={(performance_plan) => updateSelectedDraft({ performance_plan })}
                    />
                  )}

                  {selectedServerSeg?.compiled_prompt_text && (
                    <details>
                      <summary style={{ cursor: 'pointer', fontSize: '0.82rem', opacity: 0.8 }}>
                        查看最近一次 H3PromptCompiler 编译结果（{selectedServerSeg.compiler_version}）
                      </summary>
                      <pre style={{ whiteSpace: 'pre-wrap', fontSize: '0.76rem', opacity: 0.85, maxHeight: 180, overflow: 'auto' }}>
                        {selectedServerSeg.compiled_prompt_text}
                      </pre>
                    </details>
                  )}
                </div>

                <div className="mv-card">
                  <div className="mv-row" style={{ justifyContent: 'space-between' }}>
                    <h3>绑定参考素材（Ref2VA 必选至少 1 项）</h3>
                    <button type="button" className="btn-text" onClick={applySelectedBindingsToAll}>
                      应用到全部未锁定段
                    </button>
                  </div>

                  {overview.references.length > 0 ? (
                    <div className="mv-ref-grid">
                      {overview.references.map((r) => {
                        const isBound = selectedDraft.reference_bindings.some(
                          (b) => b.source === 'asset' && b.asset_id === r.id,
                        );
                        return (
                          <button
                            key={r.id}
                            type="button"
                            className={`mv-ref-card ${isBound ? 'bound' : ''}`}
                            style={{ cursor: 'pointer', color: 'inherit', textAlign: 'left' }}
                            onClick={() => toggleBinding({ source: 'asset', asset_id: r.id, role: r.role, name: r.name })}
                          >
                            {r.family === 'image' ? (
                              <img className="mv-ref-thumb" src={r.media_url} alt={r.name} />
                            ) : (
                              <video className="mv-ref-thumb" src={r.media_url} muted />
                            )}
                            <b style={{ fontSize: '0.78rem' }}>{isBound ? '✓ ' : ''}{r.name}</b>
                            <small style={{ opacity: 0.7 }}>{r.role}</small>
                          </button>
                        );
                      })}
                    </div>
                  ) : (
                    <p style={{ opacity: 0.75, fontSize: '0.84rem' }}>
                      本项目暂无本地上传参考图，可回「① 音乐与创意」上传，或直接从下方公共素材中心选用。
                    </p>
                  )}

                  {libraryAssets.filter((a) => a.current_version_id).length > 0 && (
                    <>
                      <h3 style={{ marginTop: 8 }}>从公共素材中心选用（支持角色二视图定妆照）</h3>
                      <div className="mv-row">
                        {libraryAssets.filter((a) => a.current_version_id).slice(0, 12).map((item) => {
                          const verId = item.current_version_id!;
                          const isBound = selectedDraft.reference_bindings.some(
                            (b) => b.source === 'library' && b.library_version_id === verId,
                          );
                          return (
                            <button
                              key={item.id}
                              type="button"
                              className={isBound ? 'btn-primary' : 'btn-secondary'}
                              onClick={() => toggleBinding({
                                source: 'library',
                                library_version_id: verId,
                                role: item.category === 'scene' ? 'scene' : 'subject',
                                name: item.title,
                              })}
                            >
                              {isBound ? '✓ ' : '+ '}{item.title}
                            </button>
                          );
                        })}
                      </div>
                    </>
                  )}

                  <div className="mv-row" style={{ marginTop: 'auto', paddingTop: 12 }}>
                    <button type="button" className="btn-primary" disabled={busy} onClick={() => void handleSaveTimeline()}>
                      保存时间轴
                    </button>
                    <button type="button" className="btn-secondary" onClick={() => switchStage('produce')}>
                      前往 ③ MV 独立制片 →
                    </button>
                  </div>
                </div>
              </div>
            )}
          </>
        )}
      </section>

      {/* ==================== STAGE 3: MV 独立制片 ==================== */}
      <section hidden={stage !== 'produce'} className="mv-shell" aria-label="MV 独立制片">
        <div className="mv-card">
          <div className="mv-row" style={{ justifyContent: 'space-between' }}>
            <div>
              <h2>MV 独立制片（已完成 {overview.summary.completed_segments} / {overview.summary.segments_count} 段）</h2>
              <small style={{ opacity: 0.75 }}>
                共用本机唯一 GPU 租约与受管 ComfyUI；请先在「② 排片」保存时间轴并绑定素材后开拍。
              </small>
              {(overview.summary.superseded_segments ?? 0) > 0 && (
                <div className="mv-advisory warn" data-testid="mv-summary-superseded">
                  {(overview.summary.superseded_segments ?? 0)} 个片段的采用版本已因制片事实变更而待确认：可重拍，或在 ④ 成片与交付中明确采纳历史版本。
                </div>
              )}
              {(overview.summary.invalid_segments ?? 0) > 0 && (
                <div className="mv-advisory err" data-testid="mv-summary-invalid">
                  {(overview.summary.invalid_segments ?? 0)} 个片段的采用候选已失效（母带、音乐区间或上游接续已变），需重拍后才能进入成片。
                </div>
              )}
              {reviewRun && (
                <div className="mv-advisory err" data-testid="mv-run-needs-review">
                  该批次有 {reviewRun.jobs.filter((job) => job.status === 'NEEDS_REVIEW').length} 个任务已提交但结果未核对，
                  系统不会自动重投，也不能直接恢复。请先在 ComfyUI 核对；如确认不再等待，可放弃这些未知结果并结束批次，再重拍相关片段。
                  <button
                    type="button"
                    className="btn-secondary"
                    data-testid="mv-run-abandon"
                    style={{ marginLeft: 8 }}
                    disabled={busy}
                    onClick={() => {
                      if (abandonArmed) void handleControlRun(reviewRun.id, 'cancel');
                      else setAbandonArmed(true);
                    }}
                  >
                    {abandonArmed ? '再次点击确认放弃' : '放弃未知结果并结束批次'}
                  </button>
                </div>
              )}
            </div>
            <div className="mv-row">
              <button
                type="button"
                className="btn-primary"
                disabled={busy || Boolean(activeRun) || !timeline}
                onClick={() => void handleStartRun('all')}
              >
                <Video size={14} /> 全曲一键开拍
              </button>
              {activeRun && (
                <>
                  {/* A pause or cancel already asked for waits for the current segment; asking again adds nothing. */}
                  <button
                    type="button"
                    className="btn-secondary"
                    data-testid="mv-run-pause"
                    disabled={busy || activeRun.status === 'PAUSE_REQUESTED' || activeRun.status === 'CANCEL_REQUESTED'}
                    onClick={() => void handleControlRun(activeRun.id, 'pause')}
                  >
                    {activeRun.status === 'PAUSE_REQUESTED' ? '本段结束后暂停…' : '暂停后续提交'}
                  </button>
                  <button
                    type="button"
                    className="btn-secondary"
                    data-testid="mv-run-cancel"
                    disabled={busy || activeRun.status === 'CANCEL_REQUESTED'}
                    onClick={() => void handleControlRun(activeRun.id, 'cancel')}
                  >
                    {activeRun.status === 'CANCEL_REQUESTED' ? '本段结束后取消…' : '取消批次'}
                  </button>
                </>
              )}
              {!activeRun && overview.runs[0]?.status === 'PAUSED' && (
                <button type="button" className="btn-primary" disabled={busy} onClick={() => void handleControlRun(overview.runs[0].id, 'resume')}>
                  恢复生产
                </button>
              )}
              <button type="button" className="btn-secondary" onClick={() => switchStage('deliver')}>
                前往 ④ 成片与交付 →
              </button>
            </div>
          </div>

          {timeline && (
            <table className="mv-table">
              <thead>
                <tr>
                  <th>片段</th>
                  <th>音乐区间 / 帧数</th>
                  <th>模式 / 音频锁 / 接续</th>
                  <th>最新状态 &amp; 耗时</th>
                  <th>候选预览</th>
                  <th>局部重拍</th>
                </tr>
              </thead>
              <tbody>
                {timeline.segments.map((seg) => {
                  const latest = seg.candidates[0] ?? null;
                  const activeCand = seg.candidates.find((c) => c.id === seg.active_candidate_job_id) ?? null;
                  return (
                    <tr key={seg.id}>
                      <td>
                        <b>#{seg.ordinal} {seg.segment_key}</b>
                        <div style={{ fontSize: '0.76rem', opacity: 0.7 }}>
                          素材 {seg.reference_bindings.length} 项
                        </div>
                      </td>
                      <td>
                        {fmtTime(seg.start_s)} – {fmtTime(seg.end_s)}
                        <div style={{ fontSize: '0.76rem', opacity: 0.7 }}>
                          目标 {seg.target_frames} 帧{latest ? ` · 实生成 ${latest.render_frames} 帧` : ''}
                        </div>
                      </td>
                      <td>
                        <div>{seg.performance_mode}</div>
                        <small style={{ opacity: 0.75 }}>{seg.audio_lock_mode} · {seg.continuity_mode}</small>
                        {seg.performance_projection?.has_adopted_contract && (
                          <div className="mv-advisory info" style={{ marginTop: 4 }}>
                            {seg.performance_projection.summary_text}
                          </div>
                        )}
                        {seg.performance_advice?.map((adv, idx) => (
                          <div key={idx} className={`mv-advisory ${adv.severity === 'warn' ? 'warn' : 'info'}`}>
                            {adv.message}
                          </div>
                        ))}
                      </td>
                      <td>
                        {latest ? (
                          <>
                            <span className={`mv-badge ${latest.status === 'PASSED' ? 'ok' : latest.status === 'FAILED' || latest.status === 'NEEDS_REVIEW' ? 'err' : 'warn'}`}>
                              {latest.status}
                            </span>
                            {latest.elapsed_seconds != null && <span style={{ marginLeft: 6, fontSize: '0.78rem' }}>{latest.elapsed_seconds.toFixed(1)}s</span>}
                            {latest.provider_job_id && <div style={{ fontSize: '0.72rem', opacity: 0.65 }}>prompt: {latest.provider_job_id.slice(0, 10)}…</div>}
                            {latest.failure_detail && <div style={{ color: '#f87171', fontSize: '0.78rem' }}>{latest.failure_code}: {latest.failure_detail}</div>}
                            {seg.selection && !isCurrent(seg.selection) && (
                              <div
                                className={`mv-advisory ${seg.selection.status === 'invalid' ? 'err' : 'warn'}`}
                                data-testid={`mv-selection-${seg.segment_key}`}
                              >
                                {SELECTION_LABELS[seg.selection.status]}：{seg.selection.reasons.join(' ')}
                              </div>
                            )}
                            {activeCand?.seam_analysis?.review_note && (
                              <div className="mv-advisory info" data-testid={`mv-seam-advisory-${seg.segment_key}`}>
                                镜内切点：{activeCand.seam_analysis.review_note}
                              </div>
                            )}
                          </>
                        ) : (
                          <span style={{ opacity: 0.65 }}>未排产</span>
                        )}
                      </td>
                      <td>
                        {activeCand?.media_url ? (
                          <video src={activeCand.media_url} muted controls style={{ width: 170, borderRadius: 6 }} />
                        ) : (
                          <span style={{ opacity: 0.6, fontSize: '0.8rem' }}>暂无纯视频候选</span>
                        )}
                      </td>
                      <td>
                        <div className="mv-row">
                          <input
                            type="number"
                            placeholder="新种子(可选)"
                            value={retakeSeed}
                            onChange={(e) => setRetakeSeed(e.target.value)}
                            style={{ width: 105, padding: '4px 6px', borderRadius: 6, border: '1px solid var(--border, #2e3340)', background: 'var(--bg, #0f1117)', color: 'inherit', fontSize: '0.78rem' }}
                          />
                          <button
                            type="button"
                            className="btn-secondary"
                            disabled={busy || Boolean(activeRun)}
                            onClick={() => void handleStartRun('segments', [seg.segment_key])}
                          >
                            重拍此段
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </div>
      </section>

      {/* ==================== STAGE 4: 成片与交付 ==================== */}
      <section hidden={stage !== 'deliver'} className="mv-grid-2" aria-label="成片与交付">
        <div className="mv-card">
          <h2>1. 原始母带主时钟 · 音画同步预览</h2>
          <small style={{ opacity: 0.78 }}>
            预览以原始音乐母带为唯一主时钟，视频元素全程静音并按全局采样-帧映射自动切换，H3 音轨绝不播放或混入。
          </small>
          <div className="mv-sync-stage">
            <div className="mv-sync-viewport">
              {previewCandidate?.media_url ? (
                <video
                  ref={videoRef}
                  key={previewCandidate.id}
                  src={previewCandidate.media_url}
                  muted
                  playsInline
                />
              ) : (
                <div className="mv-sync-placeholder">
                  <Film size={32} style={{ opacity: 0.5 }} />
                  <p>当前片段（{previewSeg ? `#${previewSeg.ordinal} ${previewSeg.segment_key}` : '—'}）尚未生产完成</p>
                </div>
              )}
            </div>

            {master && (
              <div className="mv-row">
                <button type="button" className="btn-primary" onClick={toggleMasterPlayback}>
                  {isPlaying ? <><Pause size={14} /> 暂停同步预览</> : <><Play size={14} /> 同步播放母带 + MV</>}
                </button>
                <input
                  type="range"
                  min={0}
                  max={master.duration_s}
                  step={0.04}
                  value={playheadS}
                  onChange={(e) => seekMaster(Number(e.target.value))}
                  style={{ flex: 1 }}
                  aria-label="MV 同步播放进度"
                />
                <span style={{ fontSize: '0.84rem' }}>{fmtTime(playheadS)} / {fmtTime(master.duration_s)}</span>
              </div>
            )}
          </div>

          <h3>2. 逐段候选切换（历史版本永不覆盖）</h3>
          {timeline && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              {timeline.segments.map((seg) => {
                const passed = seg.candidates.filter((c) => c.status === 'PASSED');
                return (
                  <div key={seg.id} className="mv-meta-item">
                    <div className="mv-row" style={{ justifyContent: 'space-between' }}>
                      <b>#{seg.ordinal} {seg.segment_key} ({fmtTime(seg.start_s)}–{fmtTime(seg.end_s)} · {seg.target_frames}f)</b>
                      <small>{passed.length} 个已完成候选</small>
                    </div>
                    {seg.performance_projection?.has_adopted_contract && (
                      <div className="mv-advisory info" style={{ marginTop: 2 }}>
                        演唱分工：{seg.performance_projection.summary_text}
                      </div>
                    )}
                    {seg.selection && !isCurrent(seg.selection) && seg.selection.status !== 'missing' && (
                      <div className={`mv-advisory ${seg.selection.status === 'invalid' ? 'err' : 'warn'}`}>
                        {SELECTION_LABELS[seg.selection.status]}：{seg.selection.reasons.join(' ')}
                      </div>
                    )}
                    <div className="mv-row" style={{ marginTop: 6 }}>
                      {passed.length === 0 ? (
                        <small style={{ opacity: 0.7 }}>尚未生成通过帧数核验的候选</small>
                      ) : (
                        passed.map((cand, idx) => {
                          const selected = cand.id === seg.active_candidate_job_id;
                          // Whether a take is current, a historical version or unusable for this
                          // segment is the server's verdict; the button only renders it.
                          const validity = cand.validity ?? null;
                          const changed = validity?.changed_facts?.length
                            ? `（${validity.changed_facts.join('、')}）`
                            : '';
                          const label = !validity
                            ? `候选 ${passed.length - idx} (seed ${cand.seed})`
                            : validity.status === 'invalid'
                              ? `不可用于当前片段 · 候选 ${passed.length - idx}`
                              : validity.status === 'current'
                                ? selected
                                  ? `✓ 当前采用 · 候选 ${passed.length - idx} (seed ${cand.seed})`
                                  : `当前版本可用 · 候选 ${passed.length - idx} (seed ${cand.seed})`
                                : `${selected ? '✓ 已选 · ' : ''}历史版本${changed} · ${selected ? '确认采纳' : '采纳'}`;
                          return (
                            <button
                              key={cand.id}
                              type="button"
                              className={selected && isCurrent(seg.selection) ? 'btn-primary' : 'btn-secondary'}
                              disabled={busy || validity?.selectable !== true}
                              title={validity?.reasons?.length ? validity.reasons.join(' ') : undefined}
                              data-testid={`mv-candidate-${seg.segment_key}-${cand.id}`}
                              onClick={() => void handleSelectCandidate(seg.segment_key, cand.id)}
                            >
                              {label}
                            </button>
                          );
                        })
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>

        <div className="mv-card">
          <h2>3. 高保真 MV 合成与交付</h2>
          <label className="mv-field">
            <span>成片封装格式</span>
            <select value={deliveryProfile} onChange={(e) => setDeliveryProfile(e.target.value as MVDeliveryProfile)}>
              {PRIMARY_MV_PROFILES.map((k) => (
                <option key={k} value={k}>{PROFILE_LABELS[k]}</option>
              ))}
            </select>
          </label>
          <label className="mv-row" style={{ fontSize: '0.84rem', cursor: 'pointer' }}>
            <input type="checkbox" checked={upscaleEnabled} onChange={(e) => setUpscaleEnabled(e.target.checked)} />
            启用验收后纯视频高清化兼容路径（失败时自动保留原清晰度成片，绝不重编码音频）
          </label>
          <button
            type="button"
            className="btn-primary"
            disabled={busy || !timeline || overview.summary.completed_segments < overview.summary.segments_count}
            onClick={() => void handleAssembleDelivery()}
          >
            合成并导出高保真 MV 成片
          </button>
          {timeline && overview.summary.completed_segments < overview.summary.segments_count && (
            <small style={{ opacity: 0.75 }}>
              还有 {overview.summary.segments_count - overview.summary.completed_segments} 个片段没有当前有效的采用候选
              {(overview.summary.superseded_segments ?? 0) > 0
                ? `（其中 ${overview.summary.superseded_segments} 个是制片事实变更后的历史版本，可重拍或在上方采纳）`
                : ''}
              {(overview.summary.invalid_segments ?? 0) > 0
                ? `（${overview.summary.invalid_segments} 个候选已失效，需重拍）`
                : ''}
              ；完整覆盖整首母带后即可导出。
            </small>
          )}

          <h3>导出历史（不可覆盖 · 含母带校验实证）</h3>
          {overview.deliveries.length === 0 ? (
            <p style={{ opacity: 0.7 }}>尚未导出 MV 成片。</p>
          ) : (
            overview.deliveries.map((d) => (
              <div key={d.id} className="mv-meta-item" style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                <div className="mv-row" style={{ justifyContent: 'space-between' }}>
                  <b>v{d.version_no} · {d.delivery_profile}</b>
                  <span className="mv-badge ok">{d.container} / {d.video_codec} + {d.audio_codec}</span>
                </div>
                <div style={{ fontSize: '0.78rem', opacity: 0.85 }}>
                  {d.audio_sample_rate} Hz · {d.audio_channels}ch · {d.audio_stream_copied ? '原音轨直封装' : d.delivery_profile === 'prores_mov' ? '24-bit 无损 PCM' : d.delivery_profile === 'high_quality_aac' ? '有损 AAC 发布版' : '无损 FLAC 封装'}
                  {d.pcm_verified === true ? ' · PCM 逐样本核验一致' : ''}
                </div>
                <div style={{ fontSize: '0.76rem', opacity: 0.75 }}>
                  帧数 {d.measured_video_frames}/{d.expected_video_frames} · 尾差 {d.duration_delta_s != null ? `${(d.duration_delta_s * 1000).toFixed(1)} ms` : '—'} · 大小 {fmtBytes(d.output_bytes)}
                </div>
                {d.media_url && (
                  <div className="mv-row">
                    <a className="btn-secondary" href={d.media_url} target="_blank" rel="noreferrer">
                      下载 / 打开成片
                    </a>
                  </div>
                )}
              </div>
            ))
          )}
        </div>
      </section>
    </div>
  );
}
