import { api, json } from '../api';

export type MVStageKey = 'creative' | 'timeline' | 'produce' | 'deliver';
export type MVPerformanceMode = 'singing' | 'dance' | 'narrative' | 'plate';
export type MVAudioLockMode = 'latent_mask' | 'add_guide' | 'none';
export type MVContinuityMode = 'latent_hold' | 'video_context' | 'internal_cut' | 'independent';
export type MVDeliveryProfile = 'lossless_mkv' | 'prores_mov' | 'stream_copy' | 'lossless_master' | 'high_quality_aac';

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
  seed: number | null;
  locked_by_user: boolean;
  active_candidate_job_id: string | null;
  /** Verdict on the selected take; `null` when nothing is selected. */
  selection?: MVCandidateValidity | null;
  revision: number;
  candidates: MVRenderJob[];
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
  seed?: number | null;
  locked_by_user: boolean;
};

export type SharedLibraryAssetSummary = {
  id: string;
  title: string;
  category: string;
  current_version_id: string | null;
  current_version?: {
    id: string;
    filename: string;
    content_type?: string;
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
    payload: { expected_revision_no: number | null; segments: MVSegmentPayload[]; source_kind?: string },
  ) =>
    api<{ revision_no: number; overview: MVOverview }>(`/mv/projects/${projectId}/timeline`, json('PUT', payload)),

  proposeTimeline: (
    projectId: string,
    payload: { director_intent?: string; use_llm?: boolean; llm_profile_id?: string },
  ) =>
    api<MVProposal>(`/mv/projects/${projectId}/timeline/propose`, json('POST', payload)),

  applyProposal: (
    projectId: string,
    payload: { expected_revision_no: number | null; segments: MVSegmentPayload[] },
  ) =>
    api<{ revision_no: number; overview: MVOverview }>(`/mv/projects/${projectId}/timeline/apply-proposal`, json('POST', payload)),

  startRun: (
    projectId: string,
    payload: { scope_kind: 'all' | 'segments'; segment_keys?: string[]; seed_override?: number | null; idempotency_key?: string },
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
    payload: { delivery_profile: MVDeliveryProfile; upscale_enabled?: boolean },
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
