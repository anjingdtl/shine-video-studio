import type { MotionLoraResolution, MotionLoraSpec } from '../../api';
/** Isolated API client for Manual4 (`/api/v1/manual4/*` only).
 *  Never calls seven-stage endpoints. */

import type { MaterialPromptCompileResult, MaterialReparserMeta, SecondPassConfig, SecondPassOptions, StrategyOptions } from '../../api';

const M4_API_BASE = '/api/v1';

export type M4StageKey = 'storyboard' | 'materials' | 'production' | 'delivery';

export type M4Blocker = {
  code: string;
  stage: M4StageKey;
  message: string;
  action?: string;
  episode_id?: string;
  episode_code?: string;
  shot_id?: string;
  shot_code?: string;
  requirement_id?: string;
  run_id?: string;
};

export type M4StageSummary = {
  key: M4StageKey;
  title: string;
  done: boolean;
  status: 'done' | 'active' | 'blocked' | 'pending';
  blocker_count: number;
  blockers: M4Blocker[];
  facts: Record<string, unknown>;
};

export type M4ReadinessVerdict = {
  project_id: string;
  workflow_kind: 'manual4';
  next_stage: M4StageKey;
  all_done: boolean;
  stages: M4StageSummary[];
  can_confirm_storyboard: boolean;
  can_start_production: boolean;
  can_assemble_delivery: boolean;
  summary: Record<string, unknown>;
};

export type M4RunProgress = {
  run_id: string;
  status: string;
  created_at?: string | null;
  updated_at?: string | null;
  scope_kind: string;
  provider: string;
  phase: string;
  phase_label: string;
  is_working: boolean;
  progress_pct: number;
  total_jobs: number;
  passed_jobs: number;
  failed_jobs: number;
  needs_review_jobs: number;
  queued_jobs: number;
  current_shot_no: number;
  active_job: {
    id: string;
    shot_id: string;
    shot_code: string;
    status: string;
    ordinal: number;
  } | null;
};

export type M4Overview = {
  project: {
    id: string;
    title: string;
    description: string;
    language: string;
    max_shot_seconds: number;
    workflow_kind: 'manual4';
    created_at: string;
  };
  readiness: M4ReadinessVerdict;
  worker_online: boolean;
  gpu: {
    busy: boolean;
    active_leases: Array<Record<string, unknown>>;
    reconcile_required: Array<Record<string, unknown>>;
  };
  production_progress?: M4RunProgress | null;
  recent_events: Array<{
    id: string;
    stage: string;
    event_type: string;
    entity_type: string;
    entity_id: string;
    payload: Record<string, unknown>;
    created_at: string;
  }>;
};

export async function m4Request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers ?? undefined);
  const method = (init?.method ?? 'GET').toUpperCase();
  if (method !== 'GET' && method !== 'HEAD') {
    headers.set('x-shine-local-action', '1');
  }
  const response = await fetch(`${M4_API_BASE}${path}`, {
    ...init,
    headers,
  });
  if (!response.ok) {
    let detail = `HTTP ${response.status}`;
    try {
      const payload = await response.json();
      if (typeof payload?.detail === 'string') detail = payload.detail;
      else if (payload?.detail?.message) detail = payload.detail.message;
      else if (payload?.detail?.code) detail = payload.detail.code;
    } catch { /* ignore body parse error */ }
    throw new Error(detail);
  }
  if (response.status === 204) {
    return undefined as T;
  }
  return response.json() as Promise<T>;
}

export function fetchM4Overview(projectId: string): Promise<M4Overview> {
  return m4Request<M4Overview>(`/manual4/projects/${projectId}/overview`, { cache: 'no-store' });
}

export type M4RequestedAsset = {
  family: 'character' | 'scene' | 'prop';
  name: string;
  variant?: string;
};

export type M4DraftShot = {
  episode_code: string;
  shot_no: number;
  shot_code: string;
  target_seconds: number | null;
  summary: string;
  dialogue: Array<{ speaker: string; text: string }>;
  requested_assets: M4RequestedAsset[];
  source_span?: Record<string, unknown>;
  aspect_ratio?: string;
  continuity_mode?: string;
  source_prompt_text?: string;
  source_prompt_parsed_seconds?: number | null;
  source_prompt_duration_source?: 'header' | 'timeline' | 'none';
  source_prompt_verbatim_verified?: boolean;
};

export type M4DraftEpisode = {
  episode_no: number;
  episode_code: string;
  title: string;
  target_total_seconds: number | null;
  shots: M4DraftShot[];
};

export type M4StoryboardPayload = {
  import_mode?: 'storyboard' | 'prompts';
  episodes: M4DraftEpisode[];
  ambiguities: Array<{
    code: string;
    severity?: string;
    message: string;
    episode_code?: string;
    shot_code?: string;
    materials?: M4RequestedAsset[];
    same_base?: boolean;
  }>;
  extractor: string;
};

export type M4VideoReferenceHint = {
  shot_id: string;
  shot_code: string;
  labels: string[];
};

export type M4StoryboardState = {
  project_id: string;
  max_shot_seconds: number;
  draft: {
    revision_id: string | null;
    revision: number;
    status: string;
    source_sha256: string;
    summary_sha256: string;
    max_shot_seconds: number;
    payload: M4StoryboardPayload;
    confirmed_at: string | null;
  };
  confirmed: unknown | null;
  source_documents: Array<{ id: string; filename: string; source_format: string; sha256: string; byte_size: number }>;
  confirmed_episodes: Array<Record<string, unknown>>;
  confirmed_shots: Array<Record<string, unknown>>;
  video_reference_hints?: M4VideoReferenceHint[];
};

export function fetchM4StoryboardDraft(projectId: string): Promise<M4StoryboardState> {
  return m4Request<M4StoryboardState>(`/manual4/projects/${projectId}/storyboard/draft`, { cache: 'no-store' });
}

export function importM4Storyboard(
  projectId: string,
  input: {
    file?: File;
    text?: string;
    filename?: string;
    importMode?: 'storyboard' | 'prompts';
    useLlm?: boolean;
    llmProfileId?: string;
    remoteConsent?: boolean;
  },
): Promise<{ document: Record<string, unknown>; draft: M4StoryboardState['draft'] }> {
  const form = new FormData();
  if (input.file) form.append('file', input.file);
  if (input.text !== undefined) form.append('text', input.text);
  if (input.filename) form.append('filename', input.filename);
  if (input.importMode) form.append('import_mode', input.importMode);
  if (input.useLlm) form.append('use_llm', 'true');
  if (input.llmProfileId) form.append('llm_profile_id', input.llmProfileId);
  if (input.remoteConsent) form.append('remote_consent', 'true');
  return m4Request(`/manual4/projects/${projectId}/storyboard/import`, { method: 'POST', body: form });
}

export function saveM4StoryboardDraft(
  projectId: string,
  payload: M4StoryboardPayload,
  expectedRevision?: number,
): Promise<{ draft: M4StoryboardState['draft'] }> {
  return m4Request(`/manual4/projects/${projectId}/storyboard/draft`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ payload, expected_revision: expectedRevision ?? null }),
  });
}

export function confirmM4Storyboard(
  projectId: string,
  opts: {
    expectedRevision?: number;
    expectedSummarySha256?: string;
    acknowledgeDurationMismatch?: boolean;
    prefillPromptDrafts?: boolean;
  },
): Promise<{
  confirmed: M4StoryboardState['draft'];
  invalidated_prompts: string[];
  prefilled_prompts?: string[];
  prefill_skipped?: Array<{ shot_code: string; reason: string }>;
  requirements_count: number;
  video_reference_hints?: M4VideoReferenceHint[];
}> {
  return m4Request(`/manual4/projects/${projectId}/storyboard/confirm`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      expected_revision: opts.expectedRevision ?? null,
      expected_summary_sha256: opts.expectedSummarySha256,
      acknowledge_duration_mismatch: Boolean(opts.acknowledgeDurationMismatch),
      prefill_prompt_drafts: opts.prefillPromptDrafts ?? true,
    }),
  });
}

export type M4AssetVersion = {
  id: string;
  project_id: string;
  requirement_id: string | null;
  family: string;
  entity_name: string;
  variant_name: string;
  source_kind: string;
  filename: string;
  content_type: string;
  sha256: string;
  byte_size: number;
  width: number | null;
  height: number | null;
  duration_s: number | null;
  elapsed_seconds?: number | null;
  sheet_mode?: 'character_sheet' | 'scene_sheet' | null;
  status: string;
  is_mock: boolean;
  library_asset_id?: string | null;
  library_version_id?: string | null;
  library_rights_id?: string | null;
  rights_status?: string | null;
  library_task_id?: string | null;
  provenance: Record<string, unknown>;
  promoted_by: string | null;
  promoted_at: string | null;
  created_at: string;
  media_url: string;
};

export type M4MaterialSourceChoice = '' | 'generate' | 'import_center' | 'upload' | 'reuse' | 'decline';

export type M4SheetStepProgress = {
  current_step?: string | null;
  current_step_label?: string | null;
  completed_steps?: Array<Record<string, unknown>>;
  total_steps?: number;
};

export type M4MaterialTask = {
  task_id: string;
  status: string;
  external_outcome?: string | null;
  external_prompt_id?: string | null;
  error_code?: string | null;
  elapsed_seconds?: number | null;
  character_sheet_mode?: boolean;
  character_sheet_progress?: M4SheetStepProgress | null;
  scene_sheet_mode?: boolean;
  scene_sheet_progress?: M4SheetStepProgress | null;
  image_engine?: 'qwen_image_2_1' | 'moss_krea2';
  image_engine_progress?: M4SheetStepProgress | null;
  updated_at?: string | null;
};

export type M4CompiledMaterialPrompt = {
  prompt: string;
  negative_prompt: string;
  prompt_sha256: string;
  user_edited: boolean;
  reparser_meta: MaterialReparserMeta;
};

export type M4MaterialRequirement = {
  id: string;
  project_id: string;
  storyboard_revision_id: string;
  family: string;
  entity_name: string;
  variant_name: string;
  canonical_key: string;
  description: string;
  compiled_prompt?: M4CompiledMaterialPrompt | null;
  shot_ids: string[];
  status: string;
  bound_asset_version_id: string | null;
  pending_task_id?: string | null;
  pending_task?: M4MaterialTask | null;
  source_choice?: M4MaterialSourceChoice;
  user_declined: boolean;
  bound_asset: M4AssetVersion | null;
  candidates: M4AssetVersion[];
  reusable_assets: M4AssetVersion[];
};

export function compileM4MaterialPrompts(projectId: string, body: {
  requirement_ids?: string[]; force?: boolean; llm_profile_id?: string; remote_consent?: boolean;
}) {
  return m4Request<MaterialPromptCompileResult & { state: M4MaterialsState }>(
    `/manual4/projects/${projectId}/materials/compile-prompts`,
    { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) },
  );
}

export function saveM4CompiledMaterialPrompt(projectId: string, reqId: string, body: {
  expected_sha256: string; prompt: string; negative_prompt: string;
}) {
  return m4Request<M4CompiledMaterialPrompt>(
    `/manual4/projects/${projectId}/materials/${reqId}/compiled-prompt`,
    { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) },
  );
}

export type M4ShotBinding = {
  id: string;
  asset_version_id: string;
  use_as: string;
  role_label: string;
  ordinal: number;
  h3_label?: string | null;
  asset: M4AssetVersion | null;
};

export type M4MaterialShot = {
  id: string;
  episode_id: string;
  shot_no: number;
  shot_code: string;
  revision: number;
  target_seconds: number;
  summary: string;
  requested_assets?: M4RequestedAsset[];
  bindings: M4ShotBinding[];
  reference_manifest_sha256?: string;
  ref2va_ready: boolean;
  ref2va_blocker?: { code: string; message: string } | null;
};

export type M4DirectorStyleOption = {
  id: string;
  name_zh: string;
  version: string;
  summary_zh: string;
  categories: string[];
  sha256: string;
  source: string;
  technique_count: number;
};

export type M4DirectorStyleBindingSummary = {
  profile_id: string;
  profile_version: string;
  strength: 'subtle' | 'balanced' | 'strong' | string;
  resolution_sha256: string;
  name_zh?: string;
  summary_zh?: string;
  film_type?: string | null;
};

export type M4MaterialsState = {
  confirmed_revision: { id: string; revision: number } | null;
  director_style?: M4DirectorStyleBindingSummary | null;
  available_director_styles?: M4DirectorStyleOption[];
  image_engine?: 'qwen_image_2_1' | 'moss_krea2';
  engine_params?: { refiner_denoise?: number; moss_variant?: 'sft' | 'base'; use_moss_fast_lora?: boolean };
  slot_limits?: { image: number; audio: number; video: number; total?: number };
  requirements: M4MaterialRequirement[];
  assets: M4AssetVersion[];
  shots: M4MaterialShot[];
  readiness: M4Overview['readiness'];
};

export type M4LlmOption = {
  id: string;
  name: string;
  provider: string;
  model: string;
  base_url: string;
  is_local?: boolean;
};

export type M4LibraryItem = {
  library_asset_id: string;
  library_version_id: string;
  content_sha256: string;
  media_kind: string;
  category: string;
  rights_id: string;
  rights_status: string;
  filename: string;
  title: string;
  project_authorized: boolean;
  media_url: string;
};

export type M4SystemStatus = {
  line: 'manual4';
  runtime_version: string;
  schema_version: string;
  environment: import('../../api').EnvironmentSnapshot;
};

export function fetchM4SystemStatus(): Promise<M4SystemStatus> {
  return m4Request<M4SystemStatus>('/manual4/system/status', { cache: 'no-store' });
}

export function fetchM4LlmOptions(projectId: string): Promise<M4LlmOption[]> {
  return m4Request<M4LlmOption[]>(`/manual4/projects/${projectId}/llm-options`, { cache: 'no-store' });
}

export function fetchM4MaterialTask(projectId: string, taskId: string): Promise<M4MaterialTask> {
  return m4Request(`/manual4/projects/${projectId}/materials/tasks/${taskId}`, { cache: 'no-store' });
}

export function searchM4Library(
  projectId: string,
  params?: { kind?: string; category?: string; query?: string },
): Promise<{ items: M4LibraryItem[]; total: number }> {
  const qs = new URLSearchParams();
  if (params?.kind) qs.set('kind', params.kind);
  if (params?.category) qs.set('category', params.category);
  if (params?.query) qs.set('query', params.query);
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  return m4Request(`/manual4/projects/${projectId}/materials/library${suffix}`, { cache: 'no-store' });
}

export function adoptM4LibraryVersion(
  projectId: string,
  body: { version_id: string; requirement_id?: string | null; shot_ids?: string[]; family?: string },
): Promise<{ asset: M4AssetVersion; bound_shots: string[]; state: M4MaterialsState }> {
  return m4Request(`/manual4/projects/${projectId}/materials/library/adopt`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

export function fetchM4Materials(projectId: string): Promise<M4MaterialsState> {
  return m4Request<M4MaterialsState>(`/manual4/projects/${projectId}/materials/requirements`, { cache: 'no-store' });
}

export function createM4MaterialRequirement(
  projectId: string,
  body: {
    family: 'character' | 'scene' | 'prop' | 'voice' | 'reference_video';
    entity_name: string;
    variant_name?: string;
    description?: string;
    shot_ids?: string[];
  },
): Promise<{ requirement_id: string; restored: boolean; state: M4MaterialsState }> {
  return m4Request(`/manual4/projects/${projectId}/materials/requirements`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

export function setM4DirectorStyle(
  projectId: string,
  body: { profile_id: string | null; strength?: 'subtle' | 'balanced' | 'strong'; film_type?: string | null },
): Promise<{ director_style: M4DirectorStyleBindingSummary | null; state: M4MaterialsState }> {
  return m4Request(`/manual4/projects/${projectId}/director-style`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

export function updateM4ProjectImageEngine(
  projectId: string,
  body: { image_engine: 'qwen_image_2_1' | 'moss_krea2'; engine_params?: Record<string, unknown> },
): Promise<{ image_engine: 'qwen_image_2_1' | 'moss_krea2'; engine_params: Record<string, unknown>; state: M4MaterialsState }> {
  return m4Request(`/manual4/projects/${projectId}/image-engine`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

export function selectOrGenerateM4Material(
  projectId: string,
  reqId: string,
  body: {
    mode: 'generate' | 'reuse' | 'set_source';
    source_choice?: M4MaterialSourceChoice;
    asset_version_id?: string;
    prompt?: string;
    width?: number;
    height?: number;
    seed?: number;
    steps?: number;
    character_sheet_mode?: boolean;
    scene_sheet_mode?: boolean;
    image_engine?: 'qwen_image_2_1' | 'moss_krea2';
    engine_params?: Record<string, unknown>;
    use_llm_prompt?: boolean;
    llm_profile_id?: string;
    remote_consent?: boolean;
  },
): Promise<{
  mode: string;
  status?: string;
  source_choice?: M4MaterialSourceChoice;
  task_id?: string | null;
  prompt_compiler?: string;
  prompt_compiler_warning?: string | null;
  asset: M4AssetVersion | null;
  state: M4MaterialsState;
}> {
  return m4Request(`/manual4/projects/${projectId}/materials/${reqId}/select-or-generate`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

export function declineM4Material(
  projectId: string,
  reqId: string,
  reason = '',
): Promise<{ requirement_id: string; status: string; state: M4MaterialsState }> {
  return m4Request(`/manual4/projects/${projectId}/materials/${reqId}/decline`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ reason }),
  });
}

export type M4MaterialBatchAction = 'generate' | 'promote_latest' | 'decline';

export function batchM4Requirements(
  projectId: string,
  body: {
    action: M4MaterialBatchAction;
    requirement_ids: string[];
    prompts_by_req?: Record<string, string>;
    reason?: string;
    character_sheet_mode?: boolean;
    scene_sheet_mode?: boolean;
    image_engine?: 'qwen_image_2_1' | 'moss_krea2';
    engine_params?: Record<string, unknown>;
    use_llm_prompt?: boolean;
    llm_profile_id?: string;
    remote_consent?: boolean;
  },
): Promise<{
  action: M4MaterialBatchAction;
  applied_ids: string[];
  skipped: Array<{ requirement_id: string; entity_name?: string; reason: string }>;
  errors: Array<{ requirement_id: string; entity_name?: string; code?: string; message: string }>;
  state: M4MaterialsState;
}> {
  return m4Request(`/manual4/projects/${projectId}/materials/batch`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

export function uploadM4Asset(
  projectId: string,
  input: { family: string; entity_name: string; variant_name?: string; requirement_id?: string; file: File },
): Promise<{ asset: M4AssetVersion; state: M4MaterialsState }> {
  const form = new FormData();
  form.append('family', input.family);
  form.append('entity_name', input.entity_name);
  if (input.variant_name) form.append('variant_name', input.variant_name);
  if (input.requirement_id) form.append('requirement_id', input.requirement_id);
  form.append('file', input.file);
  return m4Request(`/manual4/projects/${projectId}/assets/upload`, { method: 'POST', body: form });
}

export function promoteM4Asset(
  projectId: string,
  assetId: string,
  requirementId?: string,
): Promise<{ asset: M4AssetVersion; bound_shots: string[]; state: M4MaterialsState }> {
  return m4Request(`/manual4/projects/${projectId}/assets/${assetId}/promote`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ requirement_id: requirementId ?? null }),
  });
}

export function putM4ShotBindings(
  projectId: string,
  shotId: string,
  bindings: Array<{ asset_version_id: string; use_as?: string; role_label?: string }>,
  expectedManifestSha256?: string,
): Promise<{ shot_id: string; state: M4MaterialsState }> {
  return m4Request(`/manual4/projects/${projectId}/shots/${shotId}/bindings`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      bindings,
      ...(expectedManifestSha256 ? { expected_manifest_sha256: expectedManifestSha256 } : {}),
    }),
  });
}

export function deriveM4VideoClip(
  projectId: string,
  assetId: string,
  body: { start_s?: number | null; end_s?: number | null; keep_audio?: boolean },
): Promise<{
  asset: M4AssetVersion;
  reused_source: boolean;
  reused_existing: boolean;
  state: M4MaterialsState;
}> {
  return m4Request(`/manual4/projects/${projectId}/assets/${assetId}/derive-video`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      start_s: body.start_s ?? null,
      end_s: body.end_s ?? null,
      keep_audio: Boolean(body.keep_audio),
    }),
  });
}

export function adoptM4JobOutputAsReference(
  projectId: string,
  jobId: string,
): Promise<{ asset: M4AssetVersion; reused_existing: boolean; state: M4MaterialsState }> {
  return m4Request(`/manual4/projects/${projectId}/jobs/${jobId}/adopt-as-video-reference`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
  });
}

export type M4PromptRevision = {
  id: string;
  shot_id: string;
  revision: number;
  status: string;
  prompt_text: string;
  prompt_sha256: string;
  shot_revision: number;
  target_seconds: number;
  generation_mode: string;
  reference_manifest: Array<{
    asset_version_id: string;
    h3_label: string;
    role_label: string;
    use_as: string;
    family?: string;
    image_slot?: number | null;
    media_url?: string;
    reference_purpose?: string;
    duration_s?: number;
    entity_name?: string;
    is_continuity_slot?: boolean;
    has_audio?: boolean;
    soundtrack?: boolean;
    audio_label?: string | null;
    video_clip?: {
      source_asset_version_id?: string;
      start_s?: number;
      end_s?: number;
      keep_audio?: boolean;
      trimmed?: boolean;
    } | null;
    sha256: string;
  }>;
  reference_manifest_sha256: string;
  warnings: Array<{ code: string; severity: string; message: string }>;
  frozen_by: string | null;
  frozen_at: string | null;
  invalidated_reason: string | null;
  updated_at: string;
};

export type M4Job = {
  execution?: {
    motion_lora_preset?: string;
    motion_lora_resolution?: MotionLoraResolution | null;
    motion_loras?: MotionLoraSpec[];
    generation_mode?: string | null;
    variant_id?: string | null;
    accelerator_id?: string | null;
    effective_strategy_sha256?: string | null;
  } | null;
  id: string;
  run_id: string;
  episode_id: string;
  shot_id: string;
  shot_revision: number;
  ordinal: number;
  status: string;
  attempt_count: number;
  target_seconds: number;
  continuity_mode: string;
  provider: string;
  output_sha256: string;
  output_bytes: number;
  measured_duration_s: number | null;
  measured_width: number | null;
  measured_height: number | null;
  measured_fps: number | null;
  qc_result: Record<string, unknown>;
  failure_code: string | null;
  failure_detail: string;
  elapsed_seconds?: number | null;
  media_url: string | null;
  attempts?: Array<{
    id: string;
    attempt_no: number;
    status: string;
    prompt_id?: string | null;
    prompt_graph_sha256?: string | null;
    error_code?: string | null;
    error_detail?: string | null;
    created_at: string;
  }>;
};

export type M4StyleLoraConfig = {
  lora_id: string;
  lora_name: string;
  sha256: string;
  strength_model: number;
  trigger_word: string;
};

export type M4ProductionRun = {
  id: string;
  project_id: string;
  execution_snapshot_id: string;
  scope_kind: string;
  scope_target_ids?: string[];
  provider: string;
  config?: {
    variant_id?: string;
    accelerator_id?: string;
    resolution_scale?: number;
    second_pass?: SecondPassConfig | null;
    upscale?: { enabled?: boolean; engine?: string; variant?: string; quality_preset?: string } | null;
    seed?: number;
    provider?: string;
    style_loras?: M4StyleLoraConfig[];
  } | null;
  status: string;
  worker_id: string | null;
  error_code: string | null;
  error_detail: string;
  jobs: M4Job[];
  created_at: string;
};

export type M4PromptReferenceAlignment = {
  status: 'empty' | 'aligned' | 'partial' | 'mismatch';
  referenced_labels: string[];
  matched: Array<{
    label: string;
    h3_label: string;
    image_slot?: number | null;
    asset_version_id?: string | null;
    family?: string | null;
    entity_name?: string | null;
    role_label?: string;
    use_as?: string | null;
  }>;
  unresolved_labels: string[];
  slot_mismatches: Array<{
    subject_label: string;
    prompt_picture_label: string;
    expected_picture_label: string;
    message: string;
  }>;
  unreferenced_bindings: Array<{
    h3_label: string;
    image_slot?: number | null;
    asset_version_id?: string | null;
    family?: string | null;
    entity_name?: string | null;
    role_label?: string;
    use_as?: string | null;
  }>;
};

export type M4ShotModeResolution = {
  mode: 'Ref2VA' | 'I2VA' | 'FL2VA' | string;
  source: 'explicit' | 'auto' | string;
  reason_code: string;
  reason: string;
  ignores_audio_references?: boolean;
  ignores_subject_references?: boolean;
  warning?: string | null;
  uses_continuity_first_frame?: boolean;
  uses_continuity_last_frame?: boolean;
  holds_tail_latent?: boolean;
  blocked_code?: string | null;
  blocked_message?: string | null;
};

export type M4NextFirstFrameSource = {
  has_next_shot: boolean;
  available: boolean;
  shot_id?: string | null;
  shot_code?: string | null;
  job_id?: string | null;
  reason_code?: string | null;
  message?: string | null;
};

export type M4ProductionShot = {
  motion_lora_preset?: string;
  motion_lora_resolution?: MotionLoraResolution | null;
  id: string;
  episode_id: string;
  shot_no: number;
  shot_code: string;
  revision: number;
  target_seconds: number;
  summary: string;
  dialogue: Array<{ speaker: string; text: string }>;
  aspect_ratio: string;
  continuity_mode: string;
  tail_continuity_mode?: 'auto' | 'next_first_frame' | 'off' | string;
  next_first_frame_source?: M4NextFirstFrameSource | null;
  generation_mode_override?: 'auto' | 'Ref2VA' | 'I2VA' | 'FL2VA' | string;
  resolved_generation_mode?: 'Ref2VA' | 'I2VA' | 'FL2VA' | string;
  mode_resolution?: M4ShotModeResolution | null;
  effective_variant_id?: string | null;
  effective_accelerator_id?: string | null;
  second_pass_supported?: boolean;
  frame_roles?: Record<string, 'first_frame' | 'last_frame'>;
  /** 本镜的开场状态与图位：由服务端按实际图序解析，前端只显示。 */
  anchor_shot_id?: string | null;
  carry_prev_tail?: boolean;
  blocking_anchor?: string;
  first_frame_guide_slot?: number | null;
  opening_guide?: M4OpeningGuide | null;
  latent_hold_frames?: number;
  pre_roll_s?: number;
  continuity_group?: M4ContinuityGroup | null;
  stage1_source_prompt?: string | null;
  stage1_prompt_origin?: 'source_prompt' | 'storyboard_summary' | null;
  reference_manifest: M4PromptRevision['reference_manifest'];
  reference_manifest_sha256?: string;
  prompt_reference_alignment?: M4PromptReferenceAlignment;
  frozen_prompt: M4PromptRevision | null;
  draft_prompt: M4PromptRevision | null;
  active_prompt: M4PromptRevision | null;
  prompt_valid_for_run: boolean;
  prompt_invalid_reason: string | null;
  latest_job: M4Job | null;
};

export type M4ProductionState = {
  confirmed_revision: { id: string; revision: number } | null;
  /** 分镜边界的乐观并发令牌：批量预览与应用必须带回同一个值，过期即拒绝覆盖。 */
  boundary_revision?: string | null;
  promoted_assets?: M4AssetVersion[];
  episodes: Array<{
    id: string;
    episode_no: number;
    episode_code: string;
    title: string;
    planned_total_seconds: number;
    shots: M4ProductionShot[];
  }>;
  runs: M4ProductionRun[];
  slot_limits?: { image: number; audio: number; video: number; total?: number };
  options: {
    render_backends?: StrategyOptions['render_backends'];
    fl2va?: StrategyOptions['fl2va'];
    variants: Array<{ variant_id: string; label: string; verified: boolean; lora_supported?: boolean; accelerators: string[] }>;
    accelerators: Array<{
      id: string;
      steps: number;
      requires_pdd: boolean | null;
      label?: string;
      providers?: string[];
      variant_ids?: string[];
      note?: string;
      verified?: boolean;
      unverified_reason?: string | null;
      blockers?: Array<{ code?: string; detail?: string }>;
    }>;
    second_pass?: SecondPassOptions;
    upscale?: Array<{
      engine: string;
      variant?: string;
      enabled: boolean;
      status?: string;
      blockers?: Array<{ code?: string; detail?: string }>;
    }>;
    optional_capabilities?: Record<string, unknown>;
    frames: Array<{ orientation: string; aspect_ratio: string; scale: number; width: number; height: number }>;
  };
  readiness: M4Overview['readiness'];
};

export type M4RunConfigInput = {
  scope_kind: string;
  scope_target_ids: string[];
  variant_id: string;
  accelerator_id: string;
  resolution_scale: number;
  second_pass?: SecondPassConfig | null;
  upscale?: { enabled: boolean; engine?: 'relayvsr'; variant?: 'x2'; quality_preset?: 'balanced' | 'quality' | 'fast' } | null;
  seed: number;
  provider?: string;
  style_loras?: M4StyleLoraConfig[];
};

export function fetchM4ProductionState(projectId: string): Promise<M4ProductionState> {
  return m4Request<M4ProductionState>(`/manual4/projects/${projectId}/production/state`, { cache: 'no-store' });
}

export function updateM4ShotOptions(
  projectId: string,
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
    blocking_anchor?: string;
  },
): Promise<{ shot_id: string; state: M4ProductionState }> {
  return m4Request(`/manual4/projects/${projectId}/shots/${shotId}/render-options`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(opts),
  });
}

export function saveM4PromptDraft(
  projectId: string,
  shotId: string,
  promptText: string,
  newRevision = false,
): Promise<{ prompt: M4PromptRevision; state: M4ProductionState }> {
  return m4PromptDraft(projectId, shotId, promptText, newRevision ? 'save_revision' : 'save');
}

export type M4PromptPreview = {
  tier: 'A' | 'B' | 'C';
  prompt_text: string;
  warnings: M4PromptRevision['warnings'];
  reference_alignment?: M4PromptReferenceAlignment;
};

export function previewM4PromptDraft(projectId: string, shotId: string, promptText: string): Promise<{
  preview: M4PromptPreview;
}> {
  return m4PromptDraft(projectId, shotId, promptText, 'preview');
}

function m4PromptDraft<T>(
  projectId: string, shotId: string, promptText: string, operation: 'save' | 'preview' | 'save_revision',
): Promise<T> {
  return m4Request(`/manual4/projects/${projectId}/shots/${shotId}/prompt/draft`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ prompt_text: promptText, operation }),
  });
}

export function freezeM4Prompt(
  projectId: string,
  shotId: string,
  promptText?: string,
): Promise<{ prompt: M4PromptRevision; state: M4ProductionState }> {
  return m4Request(`/manual4/projects/${projectId}/shots/${shotId}/prompt/freeze`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ prompt_text: promptText ?? null }),
  });
}

export function batchFreezeM4Prompts(
  projectId: string,
  items: Array<{ shot_id: string; prompt_text?: string | null }>,
): Promise<{
  frozen_shot_ids: string[];
  skipped: Array<{ shot_id: string; shot_code: string; code?: string; reason: string }>;
  errors: Array<{ shot_id: string; shot_code: string; code?: string; message: string }>;
  state: M4ProductionState;
}> {
  return m4Request(`/manual4/projects/${projectId}/prompts/batch-freeze`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ items }),
  });
}

export type M4BulkPromptDurationCheck = {
  status: 'unlabeled' | 'exact' | 'within_tolerance' | 'mismatch';
  delta_seconds: number | null;
  blocking: boolean;
  code: string | null;
  message: string;
};

export type M4BulkPromptSegment = {
  segment_index: number;
  matched_shot_id: string | null;
  matched_shot_code: string | null;
  match_mode: 'shot_code' | 'shot_no' | 'positional' | 'unmatched';
  planned_seconds: number | null;
  parsed_seconds: number | null;
  duration_check: M4BulkPromptDurationCheck | null;
  prompt_text: string;
  existing_prompt_status: string | null;
  will_overwrite_existing: boolean;
  verbatim_verified: boolean;
  h3_warnings: Array<{ code: string; severity: string; field?: string; message: string }>;
  reference_alignment?: M4PromptReferenceAlignment | null;
};

export type M4BulkPromptParseResult = {
  source_filename: string;
  segments: M4BulkPromptSegment[];
  summary: {
    extractor: 'deterministic' | 'llm_assisted' | 'structured_json';
    total_segments: number;
    matched_count: number;
    unmatched_count: number;
    mismatch_count: number;
    missing_shot_codes: string[];
  };
};

export type M4BulkPromptApplyItem = {
  shot_id: string;
  prompt_text: string;
  parsed_seconds?: number | null;
};

export type M4BulkPromptApplyResult = {
  applied_shot_ids: string[];
  blocked: Array<{
    shot_id: string;
    shot_code: string;
    code: string;
    message: string;
    parsed_seconds: number | null;
    planned_seconds: number;
    delta_seconds: number | null;
    duration_check: M4BulkPromptDurationCheck;
  }>;
  skipped: Array<{ shot_id: string; shot_code: string; code?: string; reason: string }>;
  errors: Array<{ shot_id: string; shot_code: string; code?: string; message: string }>;
  state: M4ProductionState;
};

export function parseM4BulkPrompts(
  projectId: string,
  input: {
    file?: File;
    text?: string;
    filename?: string;
    episodeId?: string;
    useLlm?: boolean;
    forceLlm?: boolean;
    llmProfileId?: string;
    remoteConsent?: boolean;
  },
): Promise<M4BulkPromptParseResult> {
  const form = new FormData();
  if (input.file) form.append('file', input.file);
  if (input.text !== undefined) form.append('text', input.text);
  if (input.filename) form.append('filename', input.filename);
  if (input.episodeId) form.append('episode_id', input.episodeId);
  if (input.useLlm) form.append('use_llm', 'true');
  if (input.forceLlm) form.append('force_llm', 'true');
  if (input.llmProfileId) form.append('llm_profile_id', input.llmProfileId);
  if (input.remoteConsent) form.append('remote_consent', 'true');
  return m4Request<M4BulkPromptParseResult>(`/manual4/projects/${projectId}/prompts/bulk-parse`, {
    method: 'POST',
    body: form,
  });
}

export function applyM4BulkPrompts(
  projectId: string,
  items: M4BulkPromptApplyItem[],
  extractor?: string,
): Promise<M4BulkPromptApplyResult> {
  return m4Request<M4BulkPromptApplyResult>(`/manual4/projects/${projectId}/prompts/bulk-apply`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ items, extractor: extractor ?? null }),
  });
}

export function previewM4Snapshot(
  projectId: string,
  config: M4RunConfigInput,
): Promise<{ snapshot_sha256: string; items: Array<Record<string, unknown>> }> {
  return m4Request(`/manual4/projects/${projectId}/production/snapshot/preview`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(config),
  });
}

export function createM4Run(
  projectId: string,
  config: M4RunConfigInput,
): Promise<{ run: M4ProductionRun; state: M4ProductionState }> {
  return m4Request(`/manual4/projects/${projectId}/production/runs`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(config),
  });
}

export function controlM4Run(
  projectId: string,
  runId: string,
  action: 'pause' | 'resume' | 'cancel',
): Promise<{ run: M4ProductionRun; state: M4ProductionState }> {
  return m4Request(`/manual4/projects/${projectId}/production/runs/${runId}/${action}`, {
    method: 'POST',
  });
}

export function retakeM4Shot(
  projectId: string,
  shotId: string,
  config: M4RunConfigInput,
): Promise<{ run: M4ProductionRun; state: M4ProductionState }> {
  return m4Request(`/manual4/projects/${projectId}/shots/${shotId}/retake`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(config),
  });
}

export function reconcileM4Job(
  projectId: string,
  jobId: string,
  decision: 'requeue' | 'mark_failed',
): Promise<{ job: M4Job; state: M4ProductionState }> {
  return m4Request(`/manual4/projects/${projectId}/jobs/${jobId}/reconcile`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ decision }),
  });
}

export function openM4JobFolder(
  projectId: string,
  jobId: string,
): Promise<{ folder: string; file: string }> {
  return m4Request(`/manual4/projects/${projectId}/jobs/${jobId}/open-folder`, {
    method: 'POST',
  });
}

export type M4DeliveryAcceptance = {
  id: string;
  delivery_id: string;
  decision: 'accepted' | 'rejected';
  watched: boolean;
  evidence: string;
  delivery_sha256: string;
  actor: string;
  created_at: string;
};

export type M4DeliveryFormat = 'lossless_mkv' | 'prores_mov';

export type M4Delivery = {
  id: string;
  project_id: string;
  run_id: string | null;
  episode_id: string;
  version: number;
  status: string;
  shots_digest: string;
  edl_json: Array<{ ordinal: number; shot_id: string; shot_code: string; job_id: string; sha256: string; in_s: number; out_s: number }>;
  included_shot_codes?: string[];
  is_partial?: boolean;
  sha256: string;
  byte_size: number | null;
  duration_s: number | null;
  width: number | null;
  height: number | null;
  fps: number | null;
  delivery_format?: M4DeliveryFormat | 'legacy_mp4';
  file_extension?: string;
  content_type?: string;
  elapsed_seconds?: number | null;
  is_mock: boolean;
  has_subtitles: boolean;
  media_url: string | null;
  subtitle_url: string | null;
  acceptance: M4DeliveryAcceptance | null;
  created_at: string;
};

export type M4DeliveryPassedJob = {
  id: string;
  output_sha256: string;
  measured_duration_s: number | null;
  measured_width?: number | null;
  measured_height?: number | null;
  measured_fps?: number | null;
  elapsed_seconds?: number | null;
  provider: string;
  media_url?: string | null;
  run_config?: Partial<M4RunConfigInput> | null;
  created_at: string;
};

export type M4DeliveryLatestJob = {
  id: string;
  status: string;
  provider: string;
  elapsed_seconds?: number | null;
  failure_code?: string | null;
  failure_detail?: string | null;
  media_url?: string | null;
  created_at: string;
};

export type M4DeliveryShot = {
  shot_id: string;
  shot_code: string;
  target_seconds: number;
  summary?: string;
  can_retake?: boolean;
  retake_blocker?: { code: string; message: string } | null;
  latest_job?: M4DeliveryLatestJob | null;
  passed_jobs: M4DeliveryPassedJob[];
};

export type M4DeliveryEpisode = {
  id: string;
  episode_no: number;
  episode_code: string;
  title: string;
  ready_to_assemble: boolean;
  passed_shots_count?: number;
  can_assemble_selected?: boolean;
  shots: M4DeliveryShot[];
  deliveries: M4Delivery[];
};

export type M4DeliveryState = {
  confirmed_revision: { id: string; revision: number } | null;
  has_active_run?: boolean;
  assembly_defaults?: {
    include_subtitles: boolean;
    burn_subtitles: boolean;
    subtitle_font_size: number;
    delivery_format?: M4DeliveryFormat;
  };
  episodes: M4DeliveryEpisode[];
  deliveries: M4Delivery[];
  readiness: M4Overview['readiness'];
};

export function fetchM4DeliveryState(projectId: string): Promise<M4DeliveryState> {
  return m4Request<M4DeliveryState>(`/manual4/projects/${projectId}/delivery/state`, { cache: 'no-store' });
}

export function assembleM4EpisodeDelivery(
  projectId: string,
  episodeId: string,
  opts?: {
    shot_ids?: string[];
    job_overrides?: Record<string, string>;
    include_subtitles?: boolean;
    burn_subtitles?: boolean;
    subtitle_font_size?: number;
    delivery_format?: M4DeliveryFormat;
  },
): Promise<{ delivery: M4Delivery; state: M4DeliveryState }> {
  return m4Request(`/manual4/projects/${projectId}/episodes/${episodeId}/deliveries/assemble`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(opts ?? {}),
  });
}

export function acceptM4Delivery(
  projectId: string,
  deliveryId: string,
  body: { decision: 'accepted' | 'rejected'; watched: boolean; evidence: string; expected_sha256: string },
): Promise<{ acceptance: M4DeliveryAcceptance; state: M4DeliveryState }> {
  return m4Request(`/manual4/projects/${projectId}/deliveries/${deliveryId}/accept`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

export function openM4DeliveryFolder(
  projectId: string,
  deliveryId: string,
): Promise<{ folder: string; file: string }> {
  return m4Request(`/manual4/projects/${projectId}/deliveries/${deliveryId}/open-folder`, {
    method: 'POST',
  });
}

// ---------------------------------------------------------------------------
// 分组接续：组号由服务端从边界事实派生；批量预览与应用是同一套转换。
// ---------------------------------------------------------------------------

export type M4ContinuityGroup = {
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
  locked: boolean;
};

export type M4OpeningGuideConflict = {
  code: string;
  message: string;
  options?: string[];
};

/** 本镜显式选定的第 0 帧引导图位，以及它不能生效时的具名原因。 */
export type M4OpeningGuide = {
  slot: number | null;
  asset_version_id?: string | null;
  placement?: string | null;
  requested_placement?: string | null;
  h3_label?: string | null;
  first_frame_candidates?: Array<{ slot: number; asset_version_id: string; h3_label?: string | null }>;
  conflict?: M4OpeningGuideConflict | null;
  suppressed_reason?: string | null;
};

export type M4Boundary = 'unchanged' | 'independent' | 'continue' | 'same_scene_cut';

export type M4BoundaryOpening = {
  asset_version_id?: string | null;
  placement?: 'reference' | 'guide_frame_0' | 'remove' | null;
};

export type M4BoundaryChangeItem = {
  shot_id?: string | null;
  shot_code?: string | null;
  boundary: M4Boundary;
  reason?: string;
  anchor_shot_id?: string | null;
  carry_prev_tail?: boolean | null;
  opening?: M4BoundaryOpening | null;
};

export type M4BoundaryConflict = {
  code: string;
  shot_id?: string | null;
  shot_code?: string | null;
  message: string;
  options?: string[];
  detail?: Record<string, unknown>;
};

export type M4BoundaryShotState = {
  shot_id?: string;
  shot_code?: string;
  shot_revision?: number;
  continuity_mode: string;
  anchor_shot_id?: string | null;
  carry_prev_tail?: boolean;
  frame_roles?: Record<string, string | null>;
  manifest_sha256?: string;
  bound_asset_version_ids?: string[];
  guide_slot?: number | null;
  guide_placement?: string;
  latent_hold_frames?: number;
  target_seconds?: number;
  group?: M4ContinuityGroup | null;
};

export type M4BoundaryResult = {
  ok: boolean;
  base_revision?: string | null;
  base_revision_stale?: boolean;
  current_base_revision?: string | null;
  changes_count?: number;
  applied?: boolean;
  already_applied?: boolean;
  idempotent_replay?: boolean;
  applied_count: number;
  needs_refreeze: Array<{ shot_id: string; shot_code: string; reason: string | null }>;
  image_jobs_to_create?: number;
  locked_items?: Array<{ shot_id: string; shot_code: string; reason: string }>;
  conflicts: M4BoundaryConflict[];
  items: Array<{
    shot_id: string;
    shot_code: string;
    before: M4BoundaryShotState;
    after: M4BoundaryShotState;
    changed: boolean;
    needs_refreeze: boolean;
    refreeze_reason?: string | null;
    has_frozen_prompt?: boolean;
    reason?: string;
  }>;
  groups_after?: M4ContinuityGroup[];
  state?: M4ProductionState;
};

export type M4BoundaryProposal = {
  shot_id: string;
  shot_code: string;
  boundary: M4Boundary;
  current_mode: string;
  mode_override?: string | null;
  is_episode_first?: boolean;
  reason: string;
};

/** 纯读的分组意向；精确的前后对照与冲突仍由 previewM4Boundaries 给出。 */
export type M4BoundarySuggestion = {
  base_revision: string | null;
  group_size: number;
  episode_id?: string | null;
  proposals: M4BoundaryProposal[];
};

export function previewM4Boundaries(
  projectId: string,
  body: { base_revision?: string | null; changes: M4BoundaryChangeItem[] },
): Promise<M4BoundaryResult> {
  return m4Request(`/manual4/projects/${projectId}/shots/boundary-preview`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

export function applyM4Boundaries(
  projectId: string,
  body: {
    base_revision?: string | null;
    changes: M4BoundaryChangeItem[];
    idempotency_key?: string | null;
  },
): Promise<M4BoundaryResult> {
  return m4Request(`/manual4/projects/${projectId}/shots/boundary-apply`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

export function suggestM4Boundaries(
  projectId: string,
  body: { episode_id?: string | null; shot_ids?: string[]; group_size?: number },
): Promise<M4BoundarySuggestion> {
  return m4Request(`/manual4/projects/${projectId}/shots/boundary-suggest`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}
