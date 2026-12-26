import { api } from '../api';
import type { SetupSummary } from '../components/SetupEnvironmentStatus';
import { renderEngineLabel } from '../shared/RenderEnginePicker';
import { OpeningWorkshopLink, type OpeningSource } from '../shared/OpeningWorkshopLink';
import { PostEnhancementPanel } from '../shared/PostEnhancementPanel';
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowLeft, Check, Film, Lock, Music, Pause, Play, RefreshCw, Scissors,
  Settings2, Sparkles, Upload, Video,
} from 'lucide-react';
import {
  mvApi,
  type MVAudioLockMode,
  type MVContinuityMode,
  type MVDeliveryProfile,
  type MVLoraSelection,
  type MVMusicPerformance,
  type MVOverview,
  type MVPerformanceMode,
  type MVProposal,
  type MVBoundaryPreview,
  type MVBoundarySuggestion,
  type MVReferenceBinding,
  type MVSegmentPayload,
  type MVStageKey,
  type SharedLibraryAssetSummary,
} from './api';
import { MVLoraOptions, MVLoraReceipt } from './MVLoraOptions';
import { MVDanceDirector, mvDanceLabel } from './MVDanceDirector';
import { LyricsPerformancePanel } from './LyricsPerformancePanel';
import { SegmentPerformanceEditor } from './SegmentPerformanceEditor';
import './mv.css';

const MV_STAGES: Array<{ key: MVStageKey; num: string; label: string; hint: string }> = [
  { key: 'creative', num: '①', label: '音乐与创意', hint: '选歌曲、加人物、定风格' },
  { key: 'timeline', num: '②', label: '音乐导演与排片', hint: '试听、调整镜头和演唱分工' },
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
  latent_hold: '钉住续写（默认 · 保留上镜原始尾段，只续写后面的画面）',
  video_context: '视频上下文接续（备选 · 换机位/重新构图，保持人物与场景连续）',
  internal_cut: '镜内切接续（备选 · 承接上镜尾帧 + 0.5s 镜内硬切）',
  independent: '独立物理切镜（显式断开重置）',
};

const SHORT_CONT_LABELS: Record<MVContinuityMode, string> = {
  latent_hold: '钉住续写',
  video_context: '视频上下文接续',
  internal_cut: '镜内切接续',
  independent: '独立切镜',
};

/** 分组事实由服务端从整条时间轴的边界派生；这里只读成一句话，字段缺失时不渲染。 */
function describeMvGroup(group: { group_no?: number; group_index?: number; is_group_start?: boolean; input_summary?: string } | null | undefined): string {
  if (!group || typeof group.group_no !== 'number') return '';
  if (group.is_group_start) return `第 ${group.group_no} 组 · 组首`;
  return `第 ${group.group_no} 组 · 第 ${typeof group.group_index === 'number' ? group.group_index : '?'} 段`;
}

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

type MVRenderChoice = 'pdd8' | 'pika6' | 'tela' | 'native20';
const MV_RENDER_CHOICES: Record<MVRenderChoice, string> = {
  pdd8: 'ComfyUI · PDD 8步（默认）',
  pika6: 'ComfyUI · Pika 6步（可选）',
  tela: 'Tela · Mie-Tela',
  native20: 'ComfyUI · 原生20步（原项目设置）',
};

function rememberedMvChoice(projectId: string): MVRenderChoice | null {
  try {
    const saved = localStorage.getItem('shine:mv-engine:' + projectId);
    return saved === 'tela' || saved === 'pdd8' || saved === 'pika6' || saved === 'native20' ? saved : null;
  } catch {
    return null;
  }
}

function mvComfyChoice(accelerator: string | undefined): MVRenderChoice {
  if (accelerator === 'native20' || accelerator === 'pika6') return accelerator;
  return 'pdd8';
}

type Props = {
  projectId: string;
  initialStage?: MVStageKey;
  resume?: boolean;
  onBackToProjects: () => void;
  onGoSetup: () => void;
  onMessage?: (text: string) => void;
};

// Native timeupdate is intentionally coarse. It updates the scrubber, not the cut:
// read the same master on animation frames and keep the next muted take decoded.
function MVSyncPreview({ timeline, audioRef, playing, playheadS }: {
  timeline: NonNullable<MVOverview['timeline']>;
  audioRef: { current: HTMLAudioElement | null };
  playing: boolean;
  playheadS: number;
}) {
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const [index, setIndex] = useState(0);
  const segment = timeline.segments[index];
  const fps = timeline.fps_num / timeline.fps_den;
  const takes = timeline.segments.slice(index, index + 2).map((seg) =>
    seg.candidates.find((c) => c.id === seg.active_candidate_job_id && c.status === 'PASSED'));
  const activeId = takes[0]?.id;

  useLayoutEffect(() => {
    const video = videoRef.current;
    return () => { if (video && !video.paused) video.pause(); };
  }, [activeId]);

  useLayoutEffect(() => {
    const video = videoRef.current;
    const master = audioRef.current;
    let frame = 0;
    const sync = () => {
      const running = playing && master && !master.paused;
      const time = running ? master.currentTime : playheadS;
      const position = Math.min(Math.floor(time * fps), timeline.total_frames - 1);
      if (!segment || position < segment.start_frame || position >= segment.end_frame) {
        const next = timeline.segments.findIndex((s) => s.start_frame <= position && position < s.end_frame);
        if (next >= 0) setIndex(next);
        return;
      }
      if (!video) return;
      const offset = Math.max(0, Math.min(time - segment.start_frame / fps, (segment.target_frames - 1) / fps));
      if (!video.seeking && Math.abs(video.currentTime - offset) > (running ? 1.5 / fps : 0.001)) {
        video.currentTime = offset;
      }
      if (running && video.paused && !video.ended) void video.play().catch(() => undefined);
      if (!running && !video.paused) video.pause();
    };
    const tick = () => {
      sync();
      if (playing) frame = window.requestAnimationFrame(tick);
    };
    tick();
    video?.addEventListener('loadedmetadata', sync);
    video?.addEventListener('seeked', sync);
    return () => {
      window.cancelAnimationFrame(frame);
      video?.removeEventListener('loadedmetadata', sync);
      video?.removeEventListener('seeked', sync);
    };
  }, [activeId, audioRef, fps, playing, playheadS, segment, timeline]);

  return (
    <>
      {takes.map((take, i) => take?.media_url && (
        <video key={take.id} ref={i === 0 ? videoRef : undefined} hidden={i !== 0}
          src={take.media_url} muted playsInline preload="auto" />
      ))}
      {!takes[0]?.media_url && (
        <div className="mv-sync-placeholder">
          <Film size={32} style={{ opacity: 0.5 }} />
          <p>当前片段（{segment ? `#${segment.ordinal} ${segment.segment_key}` : '—'}）尚未生产完成</p>
        </div>
      )}
    </>
  );
}

export function MVStudioApp({
  projectId,
  initialStage,
  resume = false,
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
  const [projectLoras, setProjectLoras] = useState<MVLoraSelection>({});

  // Shared asset center picker
  const [libraryAssets, setLibraryAssets] = useState<SharedLibraryAssetSummary[]>([]);

  // Timeline editing state
  const [draftSegments, setDraftSegments] = useState<MVSegmentPayload[]>([]);
  const [draftPerformance, setDraftPerformance] = useState<MVMusicPerformance | null>(null);
  const draftBase = useRef<{
    revision: number; masterSha: string; segments: MVSegmentPayload[]; performance: MVMusicPerformance | null;
  } | null>(null);
  const landedProject = useRef<string | null>(null);
  const overviewEpoch = useRef(0);
  const [selectedSegKey, setSelectedSegKey] = useState<string>('');
  const [splitAtSeconds, setSplitAtSeconds] = useState<string>('');
  const [proposal, setProposal] = useState<MVProposal | null>(null);
  /** 分组建议的预演：只读自服务端已保存的时间轴；「放入草稿」后才改本地草稿，仍经「保存时间轴」一次落库。 */
  const [groupDraft, setGroupDraft] = useState<{
    suggestion: MVBoundarySuggestion;
    preview: MVBoundaryPreview | null;
  } | null>(null);
  const [groupSize, setGroupSize] = useState(2);

  // Delivery controls
  const [deliveryProfile, setDeliveryProfile] = useState<MVDeliveryProfile>('lossless_mkv');
  const [retakeSeed, setRetakeSeed] = useState<string>('');
  const [chosenRoute, setChosenRoute] = useState<MVRenderChoice | null>(() => rememberedMvChoice(projectId));
  const [routeSetup, setRouteSetup] = useState<SetupSummary | null>(null);
  useEffect(() => {
    setChosenRoute(rememberedMvChoice(projectId));
    setRouteSetup(null);
  }, [projectId]);
  useEffect(() => {
    if (stage !== 'produce') return;
    let mounted = true;
    // A single choice for this run; machine availability still comes from Setup.
    void api<SetupSummary>('/setup/summary').then((res) => {
      if (mounted) setRouteSetup(res);
    }).catch(() => { if (mounted) setRouteSetup(null); });
    return () => { mounted = false; };
  }, [projectId, stage]);
  const route = chosenRoute ?? mvComfyChoice(overview?.settings.accelerator_id);
  const telaSetup = routeSetup?.tela;
  const pikaSetup = routeSetup?.capabilities?.h3_pika;
  const mvTelaNeedsSetup = telaSetup?.capabilities?.mv?.available === false;
  const mvPikaNeedsSetup = Boolean(pikaSetup && pikaSetup.state !== 'READY' && pikaSetup.state !== 'VERIFIED_RENDER');
  const routeNeedsSetup = route === 'tela' ? mvTelaNeedsSetup : route === 'pika6' && mvPikaNeedsSetup;
  function changeRoute(choice: MVRenderChoice) {
    setChosenRoute(choice);
    try { localStorage.setItem('shine:mv-engine:' + projectId, choice); } catch { /* optional preference */ }
  }

  // Master-clock synced preview (shared with lyrics/cluster audition)
  const audioRef = useRef<HTMLAudioElement | null>(null);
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

  const syncLocalFromOverview = useCallback((ov: MVOverview, resetDrafts: boolean, keepSettings = false) => {
    // A refresh started before a save must not put an older timeline back on screen.
    overviewEpoch.current += 1;
    setOverview(ov);
    if (!resetDrafts) return;
    setGroupDraft(null);
    if (!keepSettings) {
      setDirectorIntent(ov.settings.director_intent);
      setLyricsText(ov.settings.lyrics_text);
      setSongLanguage(ov.settings.song_language);
      setResolutionKey(`${ov.settings.width}x${ov.settings.height}`);
      setFpsKey(`${ov.settings.fps_num}/${ov.settings.fps_den}`);
      setMaxSegmentS(ov.settings.max_segment_s);
      setAudioLockMode(ov.settings.audio_lock_mode);
      setProjectLoras(ov.settings.lora_selection ?? {});
    }
    setProposal(null);
    if (ov.timeline && ov.master) {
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
        lora_selection: s.lora_selection ?? null,
        seed: s.seed,
        locked_by_user: s.locked_by_user,
      }));
      draftBase.current = {
        revision: ov.timeline.revision_no, masterSha: ov.master.sha256, segments: nextDraft,
        performance: ov.timeline.music_performance ?? null,
      };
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
    const epoch = overviewEpoch.current;
    try {
      const ov = await mvApi.overview(projectId);
      if (epoch !== overviewEpoch.current) return;
      syncLocalFromOverview(ov, resetDrafts);
      setError('');
    } catch (err) {
      if (epoch === overviewEpoch.current) setError(errMsg(err));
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
    if (initialStage) {
      landedProject.current = projectId;
      setStage(initialStage);
    }
  }, [initialStage, projectId]);

  useEffect(() => {
    if (resume && !initialStage && overview && landedProject.current !== projectId) {
      // Use the same next step shown in the portfolio. Later polling must not move the user.
      landedProject.current = projectId;
      const target = overview.summary.all_done ? 'deliver' : overview.summary.next_stage ?? 'creative';
      setStage(target);
      window.history.replaceState(null, '', `#mv/${target}`);
    }
  }, [initialStage, resume, overview, projectId]);

  const switchStage = (next: MVStageKey) => {
    if (next === 'deliver') playRangeEndRef.current = null;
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
      syncLocalFromOverview(res.overview, true, true);
      reportInfo(`已导入「${file.name}」，原曲保留。可先试听，再为歌曲配上画面。`);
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

  // All draft edits replace the array. Never auto-arrange over a local edit, an
  // existing arrangement or another tab's newer revision.
  const segmentsEdited = !!draftBase.current && draftBase.current.segments !== draftSegments;
  const performanceEdited = !!draftBase.current && draftBase.current.performance !== draftPerformance;
  const hasDraftEdits = segmentsEdited || performanceEdited;
  const freshImport = overview?.timeline?.source_kind === 'initial_import'
    && !overview.timeline.music_performance && !proposal && !hasDraftEdits
    && overview.timeline.revision_no === draftBase.current?.revision
    && overview.timeline.segments.every((s) => !s.locked_by_user && !s.prompt_text
      && !s.reference_bindings.length && !s.performance_plan && !s.candidates.length);
  const autoArrange = freshImport && overview.references.some((r) => r.role === 'subject' && r.family === 'image');

  const applyArrangement = async (suggestion: MVProposal, revision: number) => {
    const res = await mvApi.applyProposal(projectId, {
      expected_revision_no: revision,
      segments: suggestion.segments,
    });
    syncLocalFromOverview(res.overview, true);
    return res;
  };

  const handleSaveSettings = async (continueToTimeline = false) => {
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
        lora_selection: projectLoras,
        song_language: songLanguage,
        director_intent: directorIntent,
        lyrics_text: lyricsText,
      });
      const sameTimeline = ov.timeline?.id === overview?.timeline?.id;
      syncLocalFromOverview(ov, !sameTimeline && !hasDraftEdits);
      reportInfo('设置已保存。');
      if (!continueToTimeline || !ov.timeline) return;
      if (autoArrange && sameTimeline) {
        const suggestion = await mvApi.proposeTimeline(projectId, {
          director_intent: ov.settings.director_intent, use_llm: false,
        });
        if (suggestion.master_id === ov.timeline.master_id) {
          const res = await applyArrangement(suggestion, ov.timeline.revision_no);
          const { timeline, references } = res.overview;
          const binding = timeline?.segments[0]?.reference_bindings[0];
          reportInfo(`已排好 ${timeline?.segments.length} 个镜头，可试听、调整。`
            + (binding?.name ? `首镜已预填「${binding.name}」。` : '')
            + (binding?.role !== 'subject' || references.filter((r) => r.role === 'subject').length > 1
              ? '请在下方核对谁唱哪一段。' : '满意后再去「③ MV 独立制片」开拍。'));
        }
      }
      switchStage('timeline');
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

  /** 这条绑定「本来」的用途：本项目参考图自带的用途，或公共素材中心里的类别。 */
  const originalBindingRole = (b: MVReferenceBinding): string => {
    if (b.source === 'asset') return overview?.references.find((r) => r.id === b.asset_id)?.role ?? 'subject';
    const item = libraryAssets.find((a) => a.current_version_id === b.library_version_id);
    return item?.category === 'scene' ? 'scene' : 'subject';
  };

  const setBindingRole = (index: number, role: string) => {
    if (!selectedDraft) return;
    updateSelectedDraft({
      reference_bindings: selectedDraft.reference_bindings.map((b, idx) => (idx === index ? { ...b, role } : b)),
    });
  };

  const removeBindingAt = (index: number) => {
    if (!selectedDraft) return;
    updateSelectedDraft({ reference_bindings: selectedDraft.reference_bindings.filter((_, idx) => idx !== index) });
  };

  /** 按连续表演分组：建议与预演只读；放入草稿后仍由「保存时间轴」这一个入口落库。 */
  const handleSuggestGrouping = async () => {
    if (!overview?.timeline || busy) return;
    setBusy(true);
    setError('');
    try {
      const suggestion = await mvApi.suggestBoundaries(projectId, { group_size: groupSize });
      setGroupDraft({ suggestion, preview: suggestion.preview ?? null });
    } catch (err) {
      setError(errMsg(err));
    } finally {
      setBusy(false);
    }
  };

  const putGroupingIntoDraft = () => {
    const preview = groupDraft?.preview;
    const base = draftBase.current;
    if (!preview || !base || preview.revision_stale || preview.revision_no !== base.revision
        || preview.master_sha256 !== base.masterSha) {
      setError('时间轴版本已变化，当前草稿已保留。请核对时间轴后重新预演。');
      return;
    }
    const conflicting = new Set(preview.conflicts.map((c) => c.segment_key ?? ''));
    const byKey = new Map(preview.items.map((item) => [item.segment_key, item]));
    let toIndependent = 0;
    let toContinue = 0;
    let skipped = 0;
    const next = draftSegments.map((seg, idx) => {
      const key = seg.segment_key ?? '';
      const item = byKey.get(key);
      if (!item?.changed || item.skipped_locked || conflicting.has(key)) return seg;
      // A local edit or split can outlive the saved revision used for rehearsal.
      // Never re-infer a different source or overwrite a locally locked boundary.
      if (seg.locked_by_user || seg.start_sample !== item.timing.start_sample
          || seg.end_sample !== item.timing.end_sample
          || seg.continuity_mode !== item.before.continuity_mode
          || (seg.continuity_source_segment_key ?? null) !== item.before.continuity_source_segment_key
          || (item.after.continuity_source_segment_key
            && item.after.continuity_source_segment_key !== draftSegments[idx - 1]?.segment_key)) {
        skipped += 1;
        return seg;
      }
      if (item.after.continuity_mode === 'independent') toIndependent += 1;
      else toContinue += 1;
      return { ...seg, continuity_mode: item.after.continuity_mode,
        continuity_source_segment_key: item.after.continuity_source_segment_key };
    });
    if (toIndependent + toContinue) setDraftSegments(next);
    setGroupDraft(null);
    reportInfo(
      `分组建议已放入草稿：${toIndependent} 段改为独立起拍，${toContinue} 段续接前段`
      + `${skipped ? `，${skipped} 段保留本地修改或锁定` : ''}`
      + `${conflicting.size ? `，${conflicting.size} 段因冲突跳过` : ''}`
      + (toIndependent + toContinue ? '。点「保存时间轴」后生效。' : '。'),
    );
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

  const handleSaveTimeline = async (next?: MVStageKey) => {
    const base = draftBase.current;
    if (!base || busy) return;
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
      // A singer proposal is never adopted as a side-effect of saving shot edits.
      if (performanceEdited) setDraftPerformance(draftPerformance);
      reportInfo(`时间轴 v${res.revision_no} 已保存并完成全局帧映射校验。`);
      if (next) switchStage(next);
    } catch (err) {
      setError(errMsg(err));
    } finally {
      setBusy(false);
    }
  };

  const goToStage = (next: MVStageKey) => {
    if (segmentsEdited && (next === 'produce' || next === 'deliver')) {
      void handleSaveTimeline(next);
    } else {
      switchStage(next);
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
      const res = await applyArrangement(proposal, overview.timeline.revision_no);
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
        ...(route === 'tela' ? { provider: 'tela' as const }
          : chosenRoute ? { accelerator_id: route } : {}),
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
        ? `（${res.invalidated_dependant_job_ids.length} 个旧候选不再匹配新的上游画面）`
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
          {overview.summary.all_done && <span className="mv-badge ok"><Check size={12} />{activeRun ? '已有成片（本次另计）' : '已交付'}</span>}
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
            aria-current={stage === item.key ? 'step' : undefined}
            disabled={busy}
            onClick={() => goToStage(item.key)}
          >
            <strong>{item.num} {item.label}</strong>
            <span>{segmentsEdited && (item.key === 'produce' || item.key === 'deliver')
              ? '保存镜头修改后前往' : item.hint}</span>
          </button>
        ))}
      </nav>

      {hasDraftEdits && <div className="mv-advisory warn" role="status">
        {segmentsEdited && '镜头修改尚未保存。前往③或④会先保存，离开作品前请保存时间轴。'}
        {performanceEdited && '演唱分工未采用。要用于开拍，请在②单独「采用并保存到排片」。'}
      </div>}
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
          <h2>1. 选一首歌</h2>
          <p style={{ margin: 0, opacity: 0.8, fontSize: '0.84rem' }}>
            支持 WAV、FLAC、MP3 等格式。成片使用你的原曲，不会改写原文件。
          </p>
          <label className="btn-primary" style={{ width: 'fit-content', cursor: 'pointer' }}>
            <Upload size={14} /> {master ? '更换歌曲版本' : '导入歌曲'}
            <input
              type="file"
              aria-label="导入歌曲"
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
              <strong>v{master.version_no} · {master.filename}</strong>
              <div className="mv-row">
                <button type="button" className="btn-secondary" onClick={toggleMasterPlayback}>
                  {isPlaying ? <><Pause size={14} /> 暂停试听</> : <><Play size={14} /> 试听原母带</>}
                </button>
                <span style={{ fontSize: '0.84rem', opacity: 0.85 }}>
                  {fmtTime(playheadS)} / {fmtTime(master.duration_s)}
                  {overview.analysis?.estimated_bpm ? ` · 参考 BPM ≈ ${overview.analysis.estimated_bpm}` : ''}
                </span>
              </div>
              <details className="mv-prep-options">
                <summary>原曲信息</summary>
                <div className="mv-meta-grid">
                  <div className="mv-meta-item"><small>精确时长</small><b>{master.duration_s.toFixed(3)}s</b></div>
                  <div className="mv-meta-item"><small>采样率 / 声道</small><b>{master.sample_rate} Hz / {master.channels}ch</b></div>
                  <div className="mv-meta-item"><small>编码 / 位深</small><b>{master.codec} / {master.bit_depth ? `${master.bit_depth}-bit` : '未提供'}</b></div>
                  <div className="mv-meta-item"><small>解码样本数</small><b>{master.decoded_samples.toLocaleString()}</b></div>
                  <div className="mv-meta-item"><small>母带 SHA-256</small><b>{master.sha256.slice(0, 12)}…</b></div>
                </div>
              </details>
            </>
          ) : null}

          <h3>2. 谁来演？</h3>
          <small>先上传主唱照片，就能按音乐自动安排镜头。场景、服装和其他人物可以稍后再加。</small>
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
                  <small style={{ opacity: 0.7 }}>{r.role === 'subject' ? '人物' : '参考素材'} · {r.family === 'image' ? '图片' : '视频'}</small>
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="mv-card">
          <h2>3. 想拍成什么样？</h2>
          <label className="mv-field">
            <span>用一句话描述画面和氛围（可选）</span>
            <textarea
              rows={3}
              value={directorIntent}
              onChange={(e) => setDirectorIntent(e.target.value)}
              placeholder="例如：霓虹雨夜天台与废弃剧院交替，暖金逆光，镜头随副歌渐进推近，人物自然抒情演唱…"
            />
          </label>
          <label className="mv-field">
            <span>画面方向</span>
            <select value={resolutionKey} onChange={(e) => setResolutionKey(e.target.value)}>
              <option value="1344x768">横屏 · 适合电脑和电视</option>
              <option value="768x1344">竖屏 · 适合手机</option>
              <option value="960x960">方形</option>
            </select>
          </label>
          <details className="mv-prep-options" open={!!activeAnalysisTask}>
            <summary>歌词与演唱语言（可选）{lyricsText.trim() ? ' · 已填写歌词' : ''}</summary>
          <label className="mv-field">
            <span>歌词（每行一句，副歌重复也要贴全）</span>
            <textarea
              rows={4}
              value={lyricsText}
              onChange={(e) => setLyricsText(e.target.value)}
              placeholder="直接粘贴歌词，不用写时间。留空时由本机尝试听写。"
            />
          </label>
          {master && overview.audio_analysis && (
            <div className="mv-prep-next" data-testid="mv-stage1-audio-analysis-status">
              <div className="mv-row" style={{ justifyContent: 'space-between' }}>
                <span>
                  {activeAnalysisTask
                    ? (activeAnalysisTask.status === 'QUEUED' ? '歌词匹配已排队，你可以先排片。' : '本机正在自动匹配歌词与人声。')
                    : overview.audio_analysis.current_analysis?.report
                      ? '匹配结果已就绪，到「② 音乐导演与排片」逐句试听。'
                      : overview.audio_analysis.capability_ready
                        ? '保存歌词后自动匹配。没写歌词时，本机会尝试听写。'
                        : '尚未安装歌词匹配工具。可以去基础配置安装，不影响先排片。'}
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
                          reportInfo('已填入本机听写草稿，请核对歌词后保存。');
                        }
                      }}
                    >
                      填入听写草稿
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
            <label className="mv-field">
              <span>演唱语言</span>
              <input value={songLanguage} onChange={(e) => setSongLanguage(e.target.value)} />
            </label>
          </details>
          <details className="mv-prep-options">
            <summary>高级设置 · {resolutionKey.replace('x', '×')} · 每镜最长 {maxSegmentS} 秒</summary>
          <div className="mv-form-grid">
            <label className="mv-field">
              <span>帧率</span>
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
          </div>
          </details>
          <MVLoraOptions value={projectLoras} onChange={setProjectLoras}
            supported={!!overview.settings.lora_supported} disabled={busy} />
          <small className="mv-prep-next">
            {!master ? '导入歌曲后就能排片。也可以先保存想法。'
              : autoArrange
                ? `按音乐节奏分镜，自动填写参考图和镜头描述。${overview.references.filter((r) => r.role === 'subject').length > 1 ? '多人演唱请在下一步安排分工。' : ''}可再修改，不会自动开拍。`
                : freshImport ? '可在下一步手动分镜、选择人物，或从素材库选图。'
                  : '保留当前分镜与演唱分工，不会重新排片。'}
          </small>
          <div className="mv-row">
            {master && (
              <button type="button" className="btn-primary" disabled={busy} onClick={() => void handleSaveSettings(true)}>
                {autoArrange ? '保存并自动排片 →' : '保存并继续排片 →'}
              </button>
            )}
            <button type="button" className={master ? 'btn-secondary' : 'btn-primary'} disabled={busy} onClick={() => void handleSaveSettings()}>
              保存设置
            </button>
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
                  <h2>试听与分镜 · {draftSegments.length} 个镜头</h2>
                  <small style={{ opacity: 0.75 }}>
                    点波形试听，点镜头调整画面。只需改你不满意的部分。
                  </small>
                  <details className="mv-timing-detail">
                    <summary>时间轴信息</summary>
                    <small>v{timeline.revision_no} · 共 {timeline.total_frames} 帧 · 尾差 {(timeline.tail_residual_s * 1000).toFixed(1)} ms</small>
                  </details>
                </div>
                <div className="mv-row">
                  <button type="button" className="btn-secondary" onClick={toggleMasterPlayback}>
                    {isPlaying ? <><Pause size={14} /> 暂停</> : <><Play size={14} /> 试听</>}
                  </button>
                  <button type="button" className="btn-secondary" disabled={busy} onClick={() => void handlePropose(true)}>
                    <Sparkles size={14} /> AI 导演初排
                  </button>
                  <button type="button" className="btn-secondary" disabled={busy} onClick={() => void handlePropose(false)}>
                    按音乐节奏分镜
                  </button>
                  {timeline.segments.length >= 3 && <>
                    <label className="mv-field" style={{ flexDirection: 'row', alignItems: 'center', gap: 6 }}
                      title="每隔多少段从本段独立起拍一次；组内段落续接前段（钉住续写）。建议先预演，放入草稿后仍由「保存时间轴」一次落库。">
                      <span>每组</span>
                      <select aria-label="每组段数" value={groupSize} disabled={busy}
                        onChange={(e) => setGroupSize(Number(e.target.value))} style={{ width: 84 }}>
                        {[2, 3, 4, 5, 6].map((n) => <option key={n} value={n}>{n} 段</option>)}
                      </select>
                    </label>
                    <button type="button" className="btn-secondary" disabled={busy} onClick={() => void handleSuggestGrouping()}>
                      按连续表演分组
                    </button>
                  </>}
                  <button type="button" className="btn-secondary" disabled={busy} onClick={() => void handleSaveTimeline()}>
                    保存时间轴
                  </button>
                </div>
              </div>

              {groupDraft && (
                <div className="mv-card" role="dialog" aria-label="分组接续预演" style={{ borderColor: '#818cf8' }} data-testid="mv-group-draft">
                  <div className="mv-row" style={{ justifyContent: 'space-between' }}>
                    <span><b>按连续表演分组 · 每 {groupDraft.suggestion.group_size} 段一个新组</b></span>
                    <button type="button" className="btn-text" onClick={() => setGroupDraft(null)}>忽略</button>
                  </div>
                  <small style={{ opacity: 0.8, display: 'block', marginTop: 4 }}>
                    组首从本段独立起拍、不读前段尾段；组内段落续接前段（钉住续写）。段数、音乐区间、歌词与演唱分工都不变；
                    手工锁定段和已选定的特殊切法保持不动。预演基于已保存的时间轴
                    {groupDraft.preview ? ` v${groupDraft.preview.revision_no}` : ''}，放入草稿后点「保存时间轴」才落库。
                  </small>
                  {groupDraft.preview?.revision_stale && (
                    <div className="mv-advisory warn" role="alert" style={{ marginTop: 6 }}>时间轴在预演期间已更新，请忽略后重新发起。</div>
                  )}
                  {(groupDraft.preview?.conflicts ?? []).length > 0 && (
                    <div className="mv-advisory warn" role="alert" style={{ marginTop: 6 }}>
                      有 {(groupDraft.preview?.conflicts ?? []).length} 段不能这样调整，放入草稿时会跳过：
                      {(groupDraft.preview?.conflicts ?? []).map((c) => (
                        <div key={`${c.segment_key ?? ''}-${c.code}`}>{c.segment_key}：{c.message}</div>
                      ))}
                    </div>
                  )}
                  <ol style={{ margin: '8px 0', paddingLeft: 20, fontSize: '0.84rem' }}>
                    {groupDraft.suggestion.changes.filter((c) => c.boundary !== 'unchanged').map((c) => {
                      const item = groupDraft.preview?.items.find((it) => it.segment_key === c.segment_key);
                      const conflicting = (groupDraft.preview?.conflicts ?? []).some((x) => x.segment_key === c.segment_key);
                      return (
                        <li key={c.segment_key ?? ''} data-testid={`mv-group-row-${c.segment_key}`}
                          style={conflicting ? { opacity: 0.55 } : undefined}>
                          #{item?.ordinal ?? '?'} {c.segment_key}：{SHORT_CONT_LABELS[item?.before.continuity_mode ?? 'independent']}
                          {' → '}
                          <b>{c.boundary === 'independent' ? '独立起拍（新组首）' : '续接前段（钉住续写）'}</b>
                          {item?.after.group && typeof item.after.group.group_no === 'number' ? ` · 第 ${item.after.group.group_no} 组` : ''}
                          {c.reason ? ` — ${c.reason}` : ''}
                        </li>
                      );
                    })}
                  </ol>
                  {(groupDraft.suggestion.locked_items.length > 0 || groupDraft.suggestion.preserved_items.length > 0) && (
                    <small style={{ opacity: 0.75, display: 'block' }}>
                      保持不动：{[
                        ...groupDraft.suggestion.locked_items.map((x) => `${x.segment_key}（${x.reason}）`),
                        ...groupDraft.suggestion.preserved_items.map((x) => `${x.segment_key}（${x.reason}）`),
                      ].join('、')}
                    </small>
                  )}
                  <div className="mv-row" style={{ marginTop: 8 }}>
                    <button type="button" className="btn-primary" disabled={busy} onClick={putGroupingIntoDraft}>
                      放入草稿
                    </button>
                  </div>
                </div>
              )}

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
                          #{idx + 1} {seg.locked_by_user ? '🔒' : ''} {PERF_LABELS[seg.performance_mode].split(' ')[0]}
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
              samplesPerFrame={master.sample_rate * timeline.fps_den / timeline.fps_num}
            />

            <MVDanceDirector key={projectId} projectId={projectId} overview={overview} dirty={segmentsEdited}
              currentSegmentKey={selectedDraft?.segment_key}
              onAdopted={(next, message) => {
                syncLocalFromOverview(next, true);
                if (performanceEdited) setDraftPerformance(draftPerformance);
                reportInfo(message);
              }} />

            {selectedDraft && (
              <fieldset className="mv-grid-2 mv-shot-edits" disabled={busy}>
                <div className="mv-card">
                  <div className="mv-row" style={{ justifyContent: 'space-between' }}>
                    <div>
                      <h3>编辑片段 #{selectedDraftIndex + 1} ({selectedDraft.segment_key})</h3>
                      {describeMvGroup(selectedServerSeg?.continuity_group) && (
                        <small style={{ opacity: 0.75 }} title={selectedServerSeg?.continuity_group?.input_summary}
                          data-testid={`mv-segment-group-${selectedServerSeg?.segment_key}`}>
                          已保存时间轴：{describeMvGroup(selectedServerSeg?.continuity_group)}
                          {' · '}{SHORT_CONT_LABELS[selectedServerSeg?.continuity_mode ?? selectedDraft.continuity_mode]}
                          {segmentsEdited ? '（草稿有未保存的改动，组号随保存后更新）' : ''}
                        </small>
                      )}
                    </div>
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

                  <MVLoraOptions key={selectedDraft.segment_key} value={selectedDraft.lora_selection}
                    defaults={overview.settings.lora_selection ?? {}} supported={!!overview.settings.lora_supported}
                    disabled={busy} danceOwnsMotion={!!selectedDraft.performance_plan?.dance_director}
                    onChange={(lora_selection) => updateSelectedDraft({ lora_selection })} />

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
                    {selectedDraft.continuity_mode === 'independent' && <OpeningWorkshopLink
                      className="btn-text" context={{ shot: 'MV · ' + selectedDraft.segment_key,
                        action: selectedDraft.prompt_text || PERF_LABELS[selectedDraft.performance_mode],
                        width: overview.settings.width, height: overview.settings.height,
                        references: selectedDraft.reference_bindings.flatMap((b): OpeningSource[] => {
                          if (b.source === 'asset') {
                            const ref = overview.references.find(r => r.id === b.asset_id && r.family === 'image');
                            return ref ? [{ label: ref.name, filename: ref.filename, media_url: ref.media_url,
                              role: b.role, sha256: ref.sha256 }] : [];
                          }
                          const chosen = libraryAssets.find(a => a.current_version_id === b.library_version_id);
                          const ver = chosen?.current_version;
                          if (!chosen || !ver || !(chosen.kind === 'image' || ver.content_type?.startsWith('image/'))) return [];
                          return [{ label: chosen.title, filename: ver.filename, role: b.role,
                            media_url: ver.media_url || '/api/v1/asset-center/versions/' + ver.id + '/media',
                            version_id: ver.id, sha256: ver.content_sha256, width: ver.width, height: ver.height }];
                        }) }}>
                      去图片工坊制作构图参考</OpeningWorkshopLink>}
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

                  {selectedDraft.reference_bindings.length > 0 && (
                    <div className="mv-row" style={{ flexWrap: 'wrap', gap: 8, marginTop: 10 }} aria-label="本段已绑定参考">
                      <small style={{ opacity: 0.75 }}>本段已绑定：</small>
                      {selectedDraft.reference_bindings.map((b, idx) => {
                        const original = originalBindingRole(b);
                        const name = b.name
                          || overview.references.find((r) => r.id === b.asset_id)?.name
                          || libraryAssets.find((a) => a.current_version_id === b.library_version_id)?.title
                          || b.asset_id?.slice(0, 8) || b.library_version_id?.slice(0, 8) || '参考';
                        return (
                          <span key={`${b.source}-${b.asset_id ?? b.library_version_id ?? idx}`}
                            className="mv-row" style={{ gap: 6, fontSize: '0.82rem' }}>
                            <span>{name}</span>
                            <select aria-label={`${name} 用途`} value={b.role === 'composition' ? 'composition' : original}
                              onChange={(e) => setBindingRole(idx, e.target.value)}>
                              <option value={original}>参考（{original === 'subject' ? '人物' : original === 'scene' ? '场景' : original}）</option>
                              <option value="composition">构图参考（开场画面）</option>
                            </select>
                            <button type="button" className="btn-text" aria-label={`移除 ${name}`}
                              onClick={() => removeBindingAt(idx)}>移除</button>
                          </span>
                        );
                      })}
                      <small style={{ opacity: 0.7, flexBasis: '100%' }}>
                        构图参考只作为普通图片参考送入 H3，用来交代这一段的开场画面与站位；不会自动替换人物或场景主素材。
                      </small>
                    </div>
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
                    <button type="button" className="btn-primary" onClick={() => goToStage('produce')}>
                      {segmentsEdited ? '保存并前往' : '前往'} ③ MV 独立制片 →
                    </button>
                  </div>
                </div>
              </fieldset>
            )}
          </>
        )}
      </section>

      {/* ==================== STAGE 3: MV 独立制片 ==================== */}
      <section hidden={stage !== 'produce'} className="mv-shell" aria-label="MV 独立制片">
        <div className="mv-card">
          <div className="mv-row" style={{ justifyContent: 'space-between' }}>
            <div>
              <h2>
                {activeRun
                  ? <>MV 独立制片（本次批次已完成 {activeRun.jobs.filter((job) => job.status === 'PASSED').length} / {activeRun.jobs.length} 段）</>
                  : <>MV 独立制片（当前已采用 {overview.summary.completed_segments} / {overview.summary.segments_count} 段）</>}
              </h2>
              <small style={{ opacity: 0.75 }}>
                两套引擎共用本机唯一 GPU 排队；母带与音乐区间不会切换。请先在「② 排片」保存时间轴并绑定素材。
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
                  系统不会自动重投，也不能直接恢复。请先核对该批次的渲染记录；如确认不再等待，可放弃这些未知结果并结束批次，再重拍相关片段。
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
              <div className="render-engine-choice">
                <label>
                  MV 出镜方案：
                  <select
                    className="m4-input" aria-label="MV 出镜方案"
                    value={activeRun ? (activeRun.jobs[0]?.render_provider === 'tela'
                      ? 'tela' : mvComfyChoice(activeRun.jobs[0]?.accelerator_id)) : route}
                    disabled={busy || Boolean(activeRun)}
                    onChange={(event) => changeRoute(event.target.value as MVRenderChoice)}
                  >
                    <option value="pdd8">{MV_RENDER_CHOICES.pdd8}</option>
                    <option value="pika6" disabled={mvPikaNeedsSetup && route !== 'pika6' && !activeRun}>
                      {MV_RENDER_CHOICES.pika6}{mvPikaNeedsSetup && !activeRun ? ' · 待整备' : ''}
                    </option>
                    <option value="tela" disabled={mvTelaNeedsSetup && route !== 'tela' && !activeRun}>
                      {MV_RENDER_CHOICES.tela}{telaSetup?.binary?.version ? ' v' + telaSetup.binary.version : ''}
                      {mvTelaNeedsSetup && !activeRun ? ' · 待整备' : ''}
                    </option>
                    {(route === 'native20' || overview.settings.accelerator_id === 'native20'
                      || activeRun?.jobs[0]?.accelerator_id === 'native20'
                        && activeRun?.jobs[0]?.render_provider !== 'tela') && (
                      <option value="native20">{MV_RENDER_CHOICES.native20}</option>
                    )}
                  </select>
                </label>
                {activeRun ? <small style={{ marginLeft: 7 }}>当前批次已锁定</small> : (
                  <p className="strategy-note">
                    {route === 'pika6'
                      ? '支持 24 fps、原生锁音、普通图片参考、单窗独立镜与钉住续写。不叠其他 LoRA。'
                      : route === 'tela' ? '锁定现有母带，接拍使用 Mie-Tela 原始尾段。'
                        : '通过原 ComfyUI 流程渲染。'}
                    {' '}只作用于本次开拍或重拍，不改已交付版本。
                  </p>
                )}
              </div>
              <button
                type="button"
                className="btn-primary"
                disabled={busy || Boolean(activeRun) || !timeline || routeNeedsSetup}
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
                    {activeRun.status === 'CANCEL_REQUESTED' ? '正在停止批次…' : '取消批次'}
                  </button>
                </>
              )}
              {!activeRun && overview.runs[0]?.status === 'PAUSED' && (
                <>
                  <button type="button" className="btn-primary" disabled={busy} onClick={() => void handleControlRun(overview.runs[0].id, 'resume')}>
                    恢复生产
                  </button>
                  <button type="button" className="btn-secondary" disabled={busy} onClick={() => void handleControlRun(overview.runs[0].id, 'cancel')}>
                    取消剩余任务（保留已完成镜头）
                  </button>
                </>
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
                        {describeMvGroup(seg.continuity_group) && (
                          <div style={{ fontSize: '0.76rem', opacity: 0.8 }} title={seg.continuity_group?.input_summary}>
                            {describeMvGroup(seg.continuity_group)}
                          </div>
                        )}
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
                        {seg.performance_plan?.dance_director && <div>
                          {mvDanceLabel(seg.lora_selection?.motion_lora_preset, seg.performance_plan.dance_director)}
                        </div>}
                        <small style={{ opacity: 0.75 }}>{seg.audio_lock_mode === 'latent_mask' ? '母带锁定' : LOCK_LABELS[seg.audio_lock_mode]} · {SHORT_CONT_LABELS[seg.continuity_mode]}</small>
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
                            <MVLoraReceipt frozen={latest.frozen_loras} />
                            {latest.elapsed_seconds != null && <span style={{ marginLeft: 6, fontSize: '0.78rem' }}>{latest.elapsed_seconds.toFixed(1)}s</span>}
                            {latest.provider_job_id && <div style={{ fontSize: '0.72rem', opacity: 0.65 }}>prompt: {latest.provider_job_id.slice(0, 10)}…</div>}
                            <small>{latest.render_provider !== 'tela'
                              && ['pdd8', 'pika6', 'native20'].includes(latest.accelerator_id)
                              ? MV_RENDER_CHOICES[mvComfyChoice(latest.accelerator_id)]
                              : renderEngineLabel(latest.render_provider ?? 'comfyui', latest.render_protocol)}</small>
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
                            disabled={busy || Boolean(activeRun) || routeNeedsSetup}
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
              {stage === 'deliver' && timeline && (
                <MVSyncPreview timeline={timeline} audioRef={audioRef} playing={isPlaying} playheadS={playheadS} />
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
                {d.media_url && d.output_sha256 && <PostEnhancementPanel mode="mv" projectId={projectId}
                  deliveryId={d.id} sha256={d.output_sha256} originalUrl={d.media_url} />}
              </div>
            ))
          )}
        </div>
      </section>
    </div>
  );
}
