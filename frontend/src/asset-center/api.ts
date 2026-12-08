import { api, json, type SetupCapabilityState } from '../api';

export type LibraryRights = {
  id: string; source_type: string; license_kind: string; scope: string; statement?: string;
  subject?: string; allowed_project_ids: string[]; permitted_uses: string[]; commercial_allowed: boolean;
  status: string; expires_at: string | null; revoked_at: string | null; snapshot_hash?: string;
};
export type LibraryVersion = {
  id: string; ordinal: number; parent_version_id: string | null; filename: string; kind: string;
  content_type: string; content_sha256: string; byte_size: number; width: number | null; height: number | null;
  duration_s: number | null; elapsed_seconds?: number | null; source_mode: string; prompt: string; workflow_revision_hash: string | null; rights_snapshot_hash?: string;
  references_manifest: Array<Record<string, unknown>>; rights: LibraryRights | null;
  provenance: Record<string, any>; qc: Record<string, any> | null; status: string; is_mock: boolean;
  media_url: string;
};
export type LibraryAsset = {
  id: string; title: string; kind: string; category: string; tags: string[]; collection: string | null;
  favorite: boolean; status: string; state_version: number; version_count: number;
  /** 采用版本：只在人工晋升或显式选中时写入，所以新素材这里是空的。 */
  current_version: LibraryVersion | null;
  /** 最新版本（可能尚未晋升）。封面与状态读它，见 `coverVersion`。 */
  latest_version?: LibraryVersion | null;
  versions?: LibraryVersion[]; usage?: Array<Record<string, any>>;
};
/** 任务真正产出的那个版本，用素材库自己的口径描述（状态、尺寸、媒体地址）。
 *  任务行只记版本编号；结果卡与素材库详情读同一行，不会把同一张图说成两个样子。 */
export type TaskResultVersion = {
  id: string; asset_id: string; asset_title: string | null; asset_category: string | null;
  ordinal: number; status: string; kind: string; filename: string; content_type: string;
  width: number | null; height: number | null; sha256: string; is_mock: boolean;
  /** 产出这张图的库内媒体；继续修改时用它作底图。 */
  media_id: string | null; media_url: string;
};
/** 任务当初被要求的内容，即图片任务入口接受的请求体（不含幂等键）。
 *  「重新生成」带上新的幂等键原样走同一个入口，不另开提交路径。 */
export type ImageJobReplayRequest = Record<string, unknown> & { mode: string };
export type CharacterSheetOutputRef = {
  version_id: string;
  asset_id: string;
  ordinal: number;
  status: string;
  width: number | null;
  height: number | null;
  sha256: string;
  media_url: string;
  label?: string;
};

export type CharacterSheetTaskInfo = {
  enabled: boolean;
  layout_version: string;
  note: string;
  progress: {
    current_step: string | null;
    current_step_label: string | null;
    completed_steps: Array<Record<string, any>>;
    total_steps: number;
  };
  outputs: Partial<
    Record<
      'composite_sheet' | 'closeup_front' | 'fullbody_headless' | 'closeup_3_4' | 'fullbody_triview',
      CharacterSheetOutputRef
    >
  >;
};

export type LibraryTask = {
  id: string; kind: 'image' | 'voice'; mode: string; status: string; state_version: number; error_code: string | null;
  external_outcome: string; external_prompt_id: string | null; result_version_id: string | null;
  elapsed_seconds?: number | null;
  can_new_attempt?: boolean;
  capability: { state: string; can_generate?: boolean; reason?: string } | null; candidate_index: number | null;
  character_sheet?: CharacterSheetTaskInfo;
  image_engine?: ImageEngine;
  image_engine_progress?: CharacterSheetTaskInfo['progress'] | null;
  sheet_progress?: CharacterSheetTaskInfo['progress'] | null;
  attempts: Array<Record<string, any>>; created_at: string; updated_at: string;
  /** 仅当任务已经产出版本时存在。 */
  result_version?: TaskResultVersion;
  /** 仅图片任务有。 */
  request?: ImageJobReplayRequest;
};
export type ImageGraphReport = {
  complete?: boolean;
  missing_nodes?: string[];
  missing_inputs?: Array<string | { node_id?: string; class_type?: string; input?: string }>;
  invalid_options?: Array<{ node_id?: string; input?: string; value?: unknown }>;
  error_code?: string;
};

export type ImageEngine = 'qwen_image_2_1' | 'moss_krea2';
export type MossEngineParams = {
  refiner_denoise: number;
  moss_variant: 'sft' | 'base';
  use_moss_fast_lora: boolean;
};
export type ImageCapability = {
  state: string; can_generate?: boolean; can_validate?: boolean; reason: string; max_total_images?: number;
  graph_report?: ImageGraphReport | null; verified_families?: string[]; inherits?: string;
  lora_id?: string; lora_sha256?: string; lora_status?: string; lora_ready?: boolean; lora_required?: boolean;
  setup_hint?: string; layout_version?: string;
  blockers?: Array<{ code: string; filename?: string; stages?: Record<string, ImageGraphReport> }>;
  /** 基础配置那张卡对这份请求的结论，原样带来。能不能生成（`can_generate`）就是它的答案，
   *  页面只读不算。 */
  setup?: SetupCapabilityVerdict;
  /** 这一种方式是否已经在本机留过证。只是事实，不是生产的前提。 */
  verified?: boolean;
};

export type CapabilityReport = {
  workspaces: string[];
  image_capabilities: Record<string, ImageCapability>;
  image_engines?: {
    default_engine: ImageEngine;
    engines: Record<ImageEngine, {
      label: string; supported_modes: string[]; runtime: { layer?: string; fingerprint?: string };
      sheet_capabilities?: Record<'character' | 'scene', ImageCapability>;
    }>;
  };
  voice_capabilities: Record<string, { state: string; reason: string; can_generate?: boolean; can_queue?: boolean }>;
  t2i_runtime: Record<string, any>;
};

export function getCapabilities(options?: Pick<MossEngineParams, 'moss_variant' | 'use_moss_fast_lora'>) {
  const query = options ? '?' + new URLSearchParams({
    moss_variant: options.moss_variant, use_moss_fast_lora: String(options.use_moss_fast_lora),
  }) : '';
  return api<CapabilityReport>(`/asset-center/capabilities${query}`);
}
/** 基础配置里一张能力卡的结论：状态词、一句话说明和下一步，逐字来自
 *  `GET /api/v1/setup/summary`——基础配置页、导演基础配置面板与机器进度条读的同一个
 *  端点、同一个裁决（环境就绪与能力标签的唯一位置）。素材中心只读这份结论，
 *  不再从出图能力报告里另算一套「已验证 / 待验证」。 */
export type SetupCapabilityVerdict = {
  key: string; label: string; state: SetupCapabilityState; summary: string | null;
  optional?: boolean;
  next_step: { code: string; label: string; reason?: string | null; action: string } | null;
  /** 用户视角的两行：① 文件齐不齐、② 跑不跑得通。`run.state` 为 `BLOCKED` 才是真的还不能用。 */
  two_step?: {
    files: { state: string; label: string };
    run: { state: string; label: string; reason?: string | null };
  } | null;
};
export function getSetupCapabilities() {
  return api<{ capabilities: Record<string, SetupCapabilityVerdict> }>('/setup/summary')
    .then((snapshot) => snapshot.capabilities);
}
export function listLibraryAssets(q = '', category = '') {
  const params = new URLSearchParams({ q, limit: '100' });
  if (category) params.set('category', category);
  return api<{ items: LibraryAsset[]; limit: number; offset: number }>(`/asset-center/assets?${params}`);
}
export function getLibraryAsset(id: string) {
  return api<LibraryAsset>(`/asset-center/assets/${id}`);
}
export function createLibraryAsset(body: Record<string, unknown>) {
  return api<LibraryAsset>('/asset-center/assets', json('POST', body));
}
export function patchLibraryAsset(id: string, body: Record<string, unknown>) {
  return api<LibraryAsset>(`/asset-center/assets/${id}`, json('PATCH', body));
}
export function archiveLibraryAsset(id: string) {
  return api<LibraryAsset>(`/asset-center/assets/${id}/archive`, json('POST', {}));
}
export function uploadLibraryMedia(file: File, purpose: 'source' | 'reference' | 'mask' | 'audio_import' | 'voice_sample' | 'video_import') {
  const form = new FormData();
  form.set('file', file);
  form.set('asset_kind', purpose === 'video_import' ? 'video' : purpose === 'audio_import' || purpose === 'voice_sample' ? 'audio' : 'image');
  form.set('purpose', purpose);
  return api<Record<string, any>>('/asset-center/uploads', { method: 'POST', body: form });
}
export function createImageJobs(body: Record<string, unknown>) {
  return api<{ items: LibraryTask[]; capability: any; notice: string }>('/asset-center/image-jobs', json('POST', body));
}
export function listLibraryImageTasks(limit = 4, offset = 0) {
  return api<{ items: LibraryTask[]; total: number; limit: number; offset: number; has_more: boolean }>(
    `/asset-center/image-jobs?limit=${limit}&offset=${offset}`,
  );
}
export function deleteLibraryTaskCandidate(taskId: string) {
  return api<{ id: string; deleted: boolean }>(`/asset-center/image-jobs/${encodeURIComponent(taskId)}/candidate`, {
    method: 'DELETE',
  });
}
export function getVisualFacts(projectId: string) {
  return api<{ project_id: string; project_title: string; film_style: string; film_type: string | null; world: string; style_version: number | null }>(`/asset-center/visual-facts?project_id=${encodeURIComponent(projectId)}`);
}
export function createVoiceJob(body: Record<string, unknown>) {
  return api<{ item: LibraryTask; capability: any; notice: string }>('/asset-center/voice-jobs', json('POST', body));
}
export function getLibraryTask(id: string, kind: 'image' | 'voice' = 'image') {
  return api<LibraryTask>(`/asset-center/${kind}-jobs/${id}`);
}
export function reconcileLibraryImageTask(id: string) {
  return api<{ next_action?: string }>(`/asset-center/image-jobs/${id}/reconcile`, json('POST', { evidence: '用户在任务卡片中明确触发只读对账。' }));
}
export function newLibraryImageAttempt(id: string) {
  return api<LibraryTask>(`/asset-center/image-jobs/${id}/new-attempt`, json('POST', { confirmed: true, idempotency_key: crypto.randomUUID() }));
}
export function qcLibraryVersion(id: string) {
  return api<LibraryVersion>(`/asset-center/versions/${id}/qc`, json('POST', {}));
}
export function grantVersionPromotion(id: string) {
  return api<{ grant_id: string; snapshot: string }>(`/asset-center/versions/${id}/grant`, json('POST', {}));
}
export function promoteLibraryVersion(id: string, body: { grant_id: string; snapshot: string; evidence: string }) {
  return api<LibraryVersion>(`/asset-center/versions/${id}/promote`, json('POST', body));
}
const PROMOTION_EVIDENCE = '已检查内容和技术质量，确认晋升为全局正式版本。';
/** 技术检查 → 一次性授权 → 人工晋升，一条链路。
 *
 *  素材库详情和图片工坊的结果卡都走它：「确认入库」在任何入口都是同一个用户动作、
 *  同一个执行者，不会因为换了页面就少一道检查或多一个后门。 */
export async function reviewAndPromoteVersion(version: { id: string; status: string }): Promise<LibraryVersion> {
  let current = version;
  if (current.status === 'CANDIDATE' || current.status === 'QC_FAILED') current = await qcLibraryVersion(current.id);
  if (current.status !== 'READY_FOR_REVIEW') throw new Error(`该版本状态为${current.status}，不能晋升。`);
  const { grant_id, snapshot } = await grantVersionPromotion(current.id);
  return promoteLibraryVersion(current.id, { grant_id, snapshot, evidence: PROMOTION_EVIDENCE });
}
export function listLibraryVoices() {
  return api<{ items: Array<Record<string, any>> }>('/asset-center/voice-profiles');
}
export function createVoiceFreezeGrant(id: string) {
  return api<{ grant_id: string; snapshot: string }>(`/asset-center/voice-profiles/${id}/grant`, json('POST', {}));
}
export function freezeLibraryVoice(id: string, body: Record<string, unknown>) {
  return api<Record<string, any>>(`/asset-center/voice-profiles/${id}/freeze`, json('POST', body));
}
export function assignLibraryVersion(body: Record<string, unknown>) {
  return api<Record<string, any>>('/asset-center/assignments', json('POST', body));
}
export function listAssignments(projectId?: string) {
  const query = projectId ? `?project_id=${encodeURIComponent(projectId)}` : '';
  return api<{ items: Array<Record<string, any>> }>(`/asset-center/assignments${query}`);
}
export function searchLibraryForProject(projectId: string, q: string, category?: string,
                                         scope: 'project' | 'library' = 'project') {
  const query = new URLSearchParams({ q, scope });
  if (category) query.set('category', category);
  return api<{ items: Array<{ asset: LibraryAsset; version: LibraryVersion }> }>(`/projects/${projectId}/asset-center/search?${query}`);
}
export function saveProjectAssetToLibrary(projectId: string, assetId: string, body: Record<string, unknown>) {
  return api<LibraryAsset>(`/projects/${projectId}/assets/${assetId}/save-to-library`, json('POST', body));
}
