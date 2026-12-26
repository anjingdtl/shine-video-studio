import { api, json, type MotionLoraResolution } from '../api';
import type { StyleLoraConfig } from '../shared/StyleLoraAssemblyPanel';

export type MVLoraSelection = {
  style_loras?: StyleLoraConfig[];
  motion_lora_preset?: string;
};

export type MVFrozenLoras = {
  style_loras: StyleLoraConfig[];
  motion_lora_resolution: MotionLoraResolution;
};

export type MVStageKey = 'creative' | 'timeline' | 'produce' | 'deliver';
export type MVPerformanceMode = 'singing' | 'dance' | 'narrative' | 'plate';
export type MVAudioLockMode = 'latent_mask' | 'add_guide' | 'none';
export type MVContinuityMode = 'latent_hold' | 'video_context' | 'internal_cut' | 'independent';
export type MVDeliveryProfile = 'lossless_mkv' | 'prores_mov' | 'stream_copy' | 'lossless_master' | 'high_quality_aac';
export type MVVocalRole = 'lead' | 'harmony' | 'unison' | 'overlap' | 'adlib' | 'instrumental' | 'unknown';

export type MVLyricWord = {
  word_id: string;
  text: string;
  start_sample: number;
  end_sample: number;
  char_start?: number | null;
  char_end?: number | null;
  chunk_index?: number | null;
  confidence?: number | null;
  origin?: string;
};

export type MVLyricLine = {
  line_id: string;
  occurrence_id?: string;
  text: string;
  start_sample: number | null;
  end_sample: number | null;
  origin: string;
  user_overridden?: boolean;
  held_tail_suggestion_sample?: number | null;
  warnings?: string[];
  words?: MVLyricWord[];
};

export type MVVocalSpan = {
  span_id: string;
  start_sample: number;
  end_sample: number;
  singer_ids: string[];
  vocal_role: MVVocalRole;
  uncertainty_reason?: string | null;
  overlap_suspected?: boolean;
  origin?: string;
  user_overridden?: boolean;
};

export type MVSingerTargetRef = {
  source: 'asset' | 'library' | 'entity';
  asset_id?: string;
  library_version_id?: string;
  entity_id?: string;
  name?: string;
};

export type MVSingerCastEntry = {
  label: string;
  role_mode: 'on_screen' | 'off_screen' | 'unassigned';
  target: MVSingerTargetRef | null;
  cluster_ids?: string[];
};

export type MVMusicPerformance = {
  schema_version: string;
  master_sha256: string;
  sample_rate: number;
  decoded_samples: number;
  source_analysis_id?: string | null;
  lyrics_source_text?: string;
  lyrics_origin?: string;
  lyric_lines: MVLyricLine[];
  vocal_spans: MVVocalSpan[];
  singer_cast_map: Record<string, MVSingerCastEntry>;
};

export type MVSingingAssignment = {
  start_sample: number;
  end_sample: number;
  singer_id?: string | null;
  target: MVSingerTargetRef | null;
  vocal_role: MVVocalRole;
  origin?: string;
  user_overridden?: boolean;
};

export type MVDanceChoices = {
  style: 'pop' | 'urban' | 'lyrical';
  intensity: 'gentle' | 'moderate' | 'strong';
  formation: 'single' | 'together';
  video_asset_id?: string;
  video_start_ms?: number;
  video_length_ms?: number;
};
export type MVDancePlan = MVDanceChoices & {
  version: 'mv-dance-1'; source: 'local' | 'llm';
  move: 'groove' | 'step_touch' | 'sweep' | 'quarter_turn' | 'side_travel' | 'resolve';
  entry_support: 'left' | 'right' | 'neutral'; exit_support: 'left' | 'right' | 'neutral';
  accent_samples: number[]; input_start: number; input_end: number;
};
export type MVDancePreset = 'none' | 'inherit' | 'mv_dance_v1_groove' | 'mv_dance_v1_beat' | 'mv_dance_v1_combo';
export type MVDanceProposal = {
  expected_revision_no: number; expected_master_sha256: string; source_analysis_id?: string;
  skipped: string[];
  rows: {
    segment_key: string; ordinal: number; plan: MVDancePlan; prompt_before: string; prompt_after: string;
    prior_motion: string | null; singing_preserved: boolean; continuity_mode: MVContinuityMode; candidate_present: boolean;
  }[];
};
export type MVDanceAdoption = {
  expected_revision_no: number; expected_master_sha256: string; source_analysis_id?: string;
  changes?: { segment_key: string; plan: MVDancePlan | null; preset: MVDancePreset }[];
  undo_revision_id?: string;
};

export type MVSegmentPerformancePlan = {
  dance_director?: MVDancePlan;

  on_screen_refs?: MVSingerTargetRef[];
  listener_refs?: MVSingerTargetRef[];
  singing_assignments?: MVSingingAssignment[];
  off_screen_singer_ids?: string[];
};

export type MVSegmentPerformanceProjection = {
  segment_key: string;
  has_adopted_contract: boolean;
  held_preroll_end_s: number;
  phrases: Array<{
    start_sample: number;
    end_sample: number;
    start_s: number;
    end_s: number;
    local_start_s: number;
    local_end_s: number;
    vocal_role: MVVocalRole;
    singer_ids: string[];
    on_screen_singers: MVSingerTargetRef[];
    listeners: MVSingerTargetRef[];
    off_screen_singers: string[];
    off_screen_singer_count: number;
    unassigned_singers: string[];
    uncertainty_reason?: string | null;
  }>;
  on_screen_singers: string[];
  listeners: string[];
  off_screen_singers: string[];
  mismatched_singers: Array<{
    singer_id: string;
    label?: string;
    target?: MVSingerTargetRef;
    start_s: number;
    end_s: number;
  }>;
  unconfirmed_span_count: number;
  has_instrumental_only: boolean;
  summary_text: string;
};

export type MVPerformanceAdvice = {
  code: string;
  severity: 'info' | 'warn' | 'err';
  message: string;
};

export type MVSingerCluster = {
  cluster_id: string;
  singer_id: string;
  label: string;
  window_count: number;
  total_duration_s: number;
  representative_clips: Array<{
    window_id: string;
    start_sample: number;
    end_sample: number;
    start_s: number;
    end_s: number;
    score?: number;
  }>;
};

export type MVAudioAnalysisReport = {
  schema_version?: string;
  audio_source?: 'separated_vocals' | 'master_fallback' | string;
  lyrics_source_text?: string;
  lyrics_origin?: string;
  asr_draft_text?: string | null;
  needs_manual_sync?: boolean;
  separation_delay?: { note?: string | null };
  lyric_lines?: MVLyricLine[];
  vocal_spans?: MVVocalSpan[];
  clusters?: MVSingerCluster[];
  warnings?: string[];
};

export type MVAudioAnalysisOverview = {
  capability_ready: boolean;
  capability_readiness?: Record<string, unknown>;
  current_input_sha256: string | null;
  lyrics_sha256?: string;
  task: {
    id: string;
    status: string;
    input_sha256: string | null;
    stage: string | null;
    progress_message: string | null;
    step_results: Record<string, unknown>;
    error_code: string | null;
    error_detail: string | null;
    analysis_id: string | null;
    created_at: string;
  } | null;
  current_analysis: {
    id: string;
    source_task_id: string | null;
    input_sha256: string | null;
    schema_version: string | null;
    status: string;
    report: MVAudioAnalysisReport | null;
    vocals_media_url: string | null;
    vocals_offset_s?: number;
    created_at: string;
  } | null;
  cast_migration_suggestions?: Record<string, {
    suggested_from_singer_id: string;
    overlap_ratio: number;
    cast_entry: MVSingerCastEntry;
  }>;
};

export type MVAdoptionImpact = {
  affected_segments: Array<{ segment_key: string; ordinal: number; selection: string }>;
  locked_count: number;
};

export type MVAnchorResult = {
  analysis_id: string;
  start_sample: number;
  end_sample: number;
  window_count: number;
  scores: Array<{ cluster_id: string; cosine_similarity: number }>;
  note: string;
};

export type MVReferenceBinding = {
  source: 'asset' | 'library';
  asset_id?: string;
  library_version_id?: string;
  role: string;
  name?: string;
};

export type MVReferenceItem = {
  id: string;
  asset_id: string;
  source: 'asset' | 'library';
  filename: string;
  kind: string;
  family: 'image' | 'video';
  role: string;
  name: string;
  content_type: string;
  sha256: string;
  byte_size: number;
  media_url: string;
};

export type MVJobAttempt = {
  id: string;
  attempt_no: number;
  status: string;
  prompt_id: string | null;
  prompt_graph_sha256: string | null;
  error_code: string | null;
  error_detail: string | null;
  created_at: string;
};

/**
 * The server's single adjudication of one take standing for one segment.  The workbench
 * only reads it; it never re-derives whether a take is usable.
 * - `current`: may be delivered as this segment.
 * - `superseded`: same music, older production facts — a historical version the user may adopt.
 * - `invalid`: another master / interval, or the upstream it continued from is no longer selected.
 * - `incomplete` / `missing`: not a finished take / nothing selected.
 */
export type MVCandidateValidity = {
  status: 'current' | 'superseded' | 'invalid' | 'incomplete' | 'missing';
  selectable: boolean;
  deliverable: boolean;
  placement_valid: boolean;
  dependency_broken: boolean;
  changed_facts: string[];
  reasons: string[];
};

/** Advisory measurement of an internal-cut opening. Review information only, never a gate. */
export type MVSeamAnalysis = {
  preroll_status?: string | null;
  planned_pre_roll_s?: number | null;
  detected_cut_frame?: number | null;
  detected_cut_s?: number | null;
  cut_deviation_s?: number | null;
  cut_confidence?: number | null;
  planned_trim_start_frame?: number | null;
  effective_trim_start_frame?: number | null;
  audio_video_mapping_locked?: boolean | null;
  preroll_residual_frames?: number | null;
  review_note?: string | null;
};

export type MVRenderJob = {
  render_provider?: "comfyui" | "tela";
  render_protocol?: string;
  frozen_loras?: MVFrozenLoras | null;
  id: string;
  run_id: string;
  segment_id: string;
  segment_key: string;
  segment_revision: number;
  ordinal: number;
  start_sample: number;
  end_sample: number;
  start_frame: number;
  end_frame: number;
  target_frames: number;
  render_frames: number;
  trim_start_frame: number;
  trim_frame_count: number;
  pad_audio_frames: number;
  fps_num: number;
  fps_den: number;
  width: number;
  height: number;
  performance_mode: MVPerformanceMode;
  audio_lock_mode: MVAudioLockMode;
  continuity_mode: MVContinuityMode;
  continuity_source_job_id: string | null;
  variant_id: string;
  accelerator_id: string;
  seed: number;
  prompt_text: string;
  prompt_sha256: string;
  compiler_version: string;
  driving_audio_sha256: string | null;
  status: string;
  state_version: number;
  attempt_count: number;
  provider_job_id: string | null;
  prompt_graph_sha256: string | null;
  workflow_recipe_sha256: string | null;
  trimmed_video_sha256: string | null;
  measured_frames: number | null;
  measured_width: number | null;
  measured_height: number | null;
  measured_fps: number | null;
  measured_duration_s: number | null;
  elapsed_seconds: number | null;
  failure_code: string | null;
  failure_detail: string | null;
  stale: boolean;
  validity?: MVCandidateValidity | null;
  seam_analysis?: MVSeamAnalysis | null;
  media_url: string | null;
  attempts: MVJobAttempt[];
  created_at: string;
  updated_at: string;
};

export type MVSegment = {
  id: string;
  segment_key: string;
  ordinal: number;
  start_sample: number;
  end_sample: number;
  start_s: number;
  end_s: number;
  start_frame: number;
  end_frame: number;
  target_frames: number;
  performance_mode: MVPerformanceMode;
  audio_lock_mode: MVAudioLockMode;
  continuity_mode: MVContinuityMode;
  continuity_source_segment_key: string | null;
  prompt_text: string;
  compiled_prompt_text: string;
  compiled_prompt_sha256: string;
  compiler_version: string;
  reference_bindings: MVReferenceBinding[];
  lora_selection?: MVLoraSelection | null;
  performance_plan?: MVSegmentPerformancePlan | null;
  performance_projection?: MVSegmentPerformanceProjection | null;
  performance_advice?: MVPerformanceAdvice[];
  seed: number | null;
  locked_by_user: boolean;
  active_candidate_job_id: string | null;
  /** Verdict on the selected take; `null` when nothing is selected. */
  selection?: MVCandidateValidity | null;
  /** 分组事实由服务端从整条时间轴的边界派生，反映的是已保存的时间轴。 */
  continuity_group?: MVContinuityGroup | null;
  revision: number;
  candidates: MVRenderJob[];
};

export type MVContinuityGroup = {
  shot_key: string;
  shot_code: string;
  group_no: number;
  group_index: number;
  chain_length: number;
  is_group_start: boolean;
  reads_tail: boolean;
  saves_tail: boolean;
  clean_independent: boolean;
  source_kind: string;
  source_summary: string;
  input_summary: string;
  locked?: boolean;
};

export type MVBoundary = 'unchanged' | 'independent' | 'continue' | 'video_context' | 'internal_cut';

export type MVBoundaryChange = {
  segment_key?: string | null;
  boundary: MVBoundary | string;
  reason?: string;
  opening?: {
    asset_version_id?: string | null;
    source?: 'asset' | 'library' | null;
    placement?: 'reference' | 'guide_frame_0' | 'remove' | null;
  } | null;
};

export type MVBoundaryConflict = {
  code: string;
  segment_key?: string | null;
  message: string;
  options?: string[];
};

export type MVBoundaryPreview = {
  ok: boolean;
  revision_no: number;
  expected_revision_no: number | null;
  revision_stale: boolean;
  applied_count: number;
  applied: boolean;
  master_sha256: string | null;
  conflicts: MVBoundaryConflict[];
  items: Array<{
    segment_key: string;
    ordinal: number;
    touched: boolean;
    changed: boolean;
    skipped_locked: boolean;
    before: { continuity_mode: MVContinuityMode; continuity_source_segment_key: string | null; group?: MVContinuityGroup | null };
    after: { continuity_mode: MVContinuityMode; continuity_source_segment_key: string | null; group?: MVContinuityGroup | null };
    timing: { start_sample: number; end_sample: number; start_sample_unchanged: boolean; end_sample_unchanged: boolean };
  }>;
  locked_items?: Array<{ segment_key: string; reason: string }>;
  overview?: MVOverview;
};

export type MVBoundarySuggestion = {
  changes: MVBoundaryChange[];
  reasons: Array<{ segment_key: string; reason: string }>;
  preserved_items: Array<{ segment_key: string; continuity_mode: MVContinuityMode; reason: string }>;
  locked_items: Array<{ segment_key: string; reason: string; continuity_mode: MVContinuityMode }>;
  group_size: number;
  scope_count: number;
  preview?: MVBoundaryPreview | null;
};

export type MVProductionRun = {
  id: string;
  timeline_revision_id: string;
  scope_kind: string;
  scope_segment_keys: string[];
  status: string;
  worker_id: string | null;
  lease_id: string | null;
  error_code: string | null;
  error_detail: string | null;
  jobs: MVRenderJob[];
  created_at: string;
  updated_at: string;
};

export type MVDelivery = {
  id: string;
  project_id: string;
  master_id: string;
  timeline_revision_id: string;
  version_no: number;
  delivery_profile: MVDeliveryProfile;
  upscale_enabled: boolean;
  status: string;
  selection_snapshot: Array<Record<string, unknown>>;
  output_path: string | null;
  output_sha256: string | null;
  output_bytes: number | null;
  container: string | null;
  video_codec: string | null;
  audio_codec: string | null;
  audio_sample_rate: number | null;
  audio_channels: number | null;
  audio_stream_copied: boolean;
  master_sha256_before: string | null;
  master_sha256_after: string | null;
  pcm_verified: boolean | null;
  expected_video_frames: number | null;
  measured_video_frames: number | null;
  measured_video_duration_s: number | null;
  measured_audio_duration_s: number | null;
  duration_delta_s: number | null;
  evidence: Record<string, unknown>;
  media_url: string | null;
  created_at: string;
};

export type MVOverview = {
  dance_undo_revision_id?: string;
  project: {
    id: string;
    title: string;
    description: string;
    language: string;
    workflow_kind: 'mv';
    created_at: string;
  };
  settings: {
    fps_num: number;
    fps_den: number;
    width: number;
    height: number;
    max_segment_s: number;
    variant_id: string;
    accelerator_id: string;
    audio_lock_mode: MVAudioLockMode;
    song_language: string;
    director_intent: string;
    lyrics_text: string;
    style_snapshot_sha256: string | null;
    lora_supported?: boolean;
    lora_selection?: MVLoraSelection | null;
    revision: number;
  };
  master: {
    id: string;
    version_no: number;
    filename: string;
    content_type: string;
    sha256: string;
    byte_size: number;
    container: string;
    codec: string;
    sample_rate: number;
    channels: number;
    bit_depth: number | null;
    decoded_samples: number;
    duration_s: number;
    start_time_s: number;
    media_url: string;
    created_at: string;
  } | null;
  master_versions: Array<{
    id: string;
    version_no: number;
    filename: string;
    sha256: string;
    duration_s: number;
    is_current: boolean;
    created_at: string;
  }>;
  analysis: {
    id: string;
    status: string;
    analyzer_name: string;
    analyzer_version: string;
    estimated_bpm: number | null;
    waveform_peaks: number[];
    candidate_silences: Array<{ time_s: number; sample: number; kind: string; rms: number }>;
    candidate_beats: Array<{ time_s: number; sample: number; strength: number }>;
    candidate_sections: Array<{ index: number; start_s: number; end_s: number; label: string; advisory: boolean }>;
    lyrics_cues: Array<{ time_s: number; sample: number; text: string; source: string }>;
    error_detail: string | null;
  } | null;
  audio_analysis?: MVAudioAnalysisOverview | null;
  references: MVReferenceItem[];
  timeline: {
    id: string;
    master_id: string;
    revision_no: number;
    fps_num: number;
    fps_den: number;
    total_frames: number;
    tail_residual_s: number;
    source_kind: string;
    frozen: boolean;
    music_performance?: MVMusicPerformance | null;
    segments: MVSegment[];
  } | null;
  runs: MVProductionRun[];
  deliveries: MVDelivery[];
  /**
   * Present only while the work still carries a continuation strategy that has been retired.
   * The server reads it off the work's own frozen rows; the workbench shows it and tells the
   * user to restart on the current engine. Nothing historical is rewritten.
   */
  legacy_continuity: {
    retired_modes: string[];
    segment_keys: string[];
    message: string;
  } | null;
  summary: {
    has_master: boolean;
    references_count: number;
    segments_count: number;
    /** Selected takes the adjudication lets into the cut. */
    completed_segments: number;
    superseded_segments?: number;
    invalid_segments?: number;
    legacy_continuity_segments?: number;
    deliveries_count: number;
    active_run_status: string | null;
    next_stage: MVStageKey | null;
    all_done: boolean;
  };
  capabilities: {
    audio_lock_modes: MVAudioLockMode[];
    performance_modes: MVPerformanceMode[];
    continuity_modes: MVContinuityMode[];
    /** The join a new segment gets when nothing else is chosen (what a split's right half uses). */
    default_continuity_mode: MVContinuityMode;
    delivery_profiles: MVDeliveryProfile[];
    variants: string[];
  };
};

export type MVProposal = {
  dance_director?: MVDanceProposal;
  master_id: string;
  total_frames: number;
  llm_used: boolean;
  source: string;
  segments: Array<{
    segment_key: string;
    ordinal: number;
    start_sample: number;
    end_sample: number;
    start_frame: number;
    end_frame: number;
    target_frames: number;
    performance_mode: MVPerformanceMode;
    audio_lock_mode: MVAudioLockMode;
    continuity_mode: MVContinuityMode;
    continuity_source_segment_key: string | null;
    prompt_text: string;
    reference_bindings: MVReferenceBinding[];
    lora_selection?: MVLoraSelection | null;
    locked_by_user: boolean;
  }>;
};

export type MVSegmentPayload = {
  segment_key?: string;
  start_sample: number;
  end_sample: number;
  performance_mode: MVPerformanceMode;
  audio_lock_mode?: MVAudioLockMode;
  continuity_mode: MVContinuityMode;
  continuity_source_segment_key?: string | null;
  prompt_text: string;
  reference_bindings: MVReferenceBinding[];
  lora_selection?: MVLoraSelection | null;
  performance_plan?: MVSegmentPerformancePlan | null;
  seed?: number | null;
  locked_by_user: boolean;
};

export type SharedLibraryAssetSummary = {
  kind?: string;
  id: string;
  title: string;
  category: string;
  current_version_id: string | null;
  current_version?: {
    id: string;
    filename: string;
    content_type?: string; media_url?: string; content_sha256?: string; width?: number; height?: number;
  } | null;
};

export const mvApi = {
  overview: (projectId: string) =>
    api<MVOverview>(`/mv/projects/${projectId}/overview`),

  updateSettings: (projectId: string, payload: Partial<MVOverview['settings']>) =>
    api<MVOverview>(`/mv/projects/${projectId}/settings`, json('PATCH', payload)),

  uploadMaster: async (projectId: string, file: File): Promise<{ overview: MVOverview }> => {
    const fd = new FormData();
    fd.append('file', file);
    return api<{ overview: MVOverview }>(`/mv/projects/${projectId}/master`, {
      method: 'POST',
      headers: { 'x-shine-local-action': '1' },
      body: fd,
    });
  },

  uploadReference: async (
    projectId: string,
    file: File,
    role: string,
    name: string,
  ): Promise<MVReferenceItem> => {
    const fd = new FormData();
    fd.append('file', file);
    fd.append('role', role);
    fd.append('name', name);
    return api<MVReferenceItem>(`/mv/projects/${projectId}/references`, {
      method: 'POST',
      headers: { 'x-shine-local-action': '1' },
      body: fd,
    });
  },

  saveTimeline: (
    projectId: string,
    payload: {
      expected_revision_no: number | null;
      expected_master_sha256?: string | null;
      segments: MVSegmentPayload[];
      source_kind?: string;
      music_performance?: MVMusicPerformance | null;
      clear_music_performance?: boolean;
    },
  ) =>
    api<{ revision_no: number; overview: MVOverview; adoption_impact?: MVAdoptionImpact }>(
      `/mv/projects/${projectId}/timeline`, json('PUT', payload),
    ),

  triggerAnalysis: (
    projectId: string,
    payload: {
      action: 'start' | 'cancel';
      force_retry?: boolean;
      master_id?: string;
      expected_master_sha256?: string;
      lyrics_sha256?: string;
      idempotency_key?: string;
      task_id?: string;
    },
  ) =>
    api<{ status: string; task_id?: string | null; overview: MVOverview }>(
      `/mv/projects/${projectId}/analysis`,
      json('POST', payload),
    ),

  compareSingerAnchor: (projectId: string, anchor: { analysis_id: string; start_sample: number; end_sample: number }) =>
    api<MVAnchorResult>(`/mv/projects/${projectId}/analysis`, json('POST', { action: 'anchor', anchor })),

  proposeTimeline: (
    projectId: string,
    payload: {
      director_intent?: string; use_llm?: boolean; llm_profile_id?: string;
      dance_choices?: MVDanceChoices; dance_segment_keys?: string[];
    },
  ) =>
    api<MVProposal>(`/mv/projects/${projectId}/timeline/propose`, json('POST', payload)),

  applyProposal: (
    projectId: string,
    payload: { expected_revision_no: number | null; segments: MVSegmentPayload[] },
  ) =>
    api<{ revision_no: number; overview: MVOverview }>(`/mv/projects/${projectId}/timeline/apply-proposal`, json('POST', payload)),

  applyDance: (projectId: string, dance_director: MVDanceAdoption) => api<{
    timeline_revision_id: string; revision_no: number; changed_segment_keys: string[];
    preserved_segment_keys: string[]; overview: MVOverview;
  }>(`/mv/projects/${projectId}/timeline/apply-proposal`, json('POST', { dance_director })),

  /** 纯读的分组意向：不改段数、采样区间、歌词与演唱分工；预演基于已保存的时间轴。 */
  suggestBoundaries: (projectId: string, payload: { segment_keys?: string[] | null; group_size: number }) =>
    api<MVBoundarySuggestion>(`/mv/projects/${projectId}/continuity/boundaries/suggest`, json('POST', payload)),

  startRun: (
    projectId: string,
    payload: {
      scope_kind: 'all' | 'segments'; segment_keys?: string[]; seed_override?: number | null;
      idempotency_key?: string; provider?: 'tela'; accelerator_id?: 'pdd8' | 'pika6' | 'native20';
    },
  ) =>
    api<{ run_id: string; status: string; job_ids: string[]; overview: MVOverview }>(
      `/mv/projects/${projectId}/runs`,
      json('POST', payload),
    ),

  controlRun: (projectId: string, runId: string, action: 'pause' | 'resume' | 'cancel') =>
    api<{ run_id: string; status: string; overview: MVOverview }>(
      `/mv/projects/${projectId}/runs/${runId}/${action}`,
      json('POST', {}),
    ),

  selectCandidate: (projectId: string, segmentKey: string, jobId: string) =>
    api<{
      segment_key: string;
      active_candidate_job_id: string;
      invalidated_dependant_job_ids: string[];
      validity: MVCandidateValidity;
      overview: MVOverview;
    }>(
      `/mv/projects/${projectId}/segments/${encodeURIComponent(segmentKey)}/select-candidate`,
      json('POST', { job_id: jobId }),
    ),

  assembleDelivery: (
    projectId: string,
    payload: { delivery_profile: MVDeliveryProfile },
  ) =>
    api<{ delivery: MVDelivery; overview: MVOverview }>(
      `/mv/projects/${projectId}/deliveries`,
      json('POST', payload),
    ),

  listSharedLibrary: async (): Promise<SharedLibraryAssetSummary[]> => {
    try {
      const res = await api<SharedLibraryAssetSummary[] | { items?: SharedLibraryAssetSummary[] }>('/asset-center/assets');
      return Array.isArray(res) ? res : (res.items ?? []);
    } catch {
      return [];
    }
  },
};
