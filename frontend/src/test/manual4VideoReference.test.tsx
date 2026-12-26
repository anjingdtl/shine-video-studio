import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it } from 'vitest';
import { MaterialsStagePage } from '../manual4/pages/MaterialsStagePage';
import { ScheduleProduceStagePage } from '../manual4/pages/ScheduleProduceStagePage';
import { StoryboardStagePage } from '../manual4/pages/StoryboardStagePage';
import type {
  M4AssetVersion,
  M4MaterialsState,
  M4Overview,
  M4ProductionState,
  M4StoryboardState,
} from '../manual4/api/client';
import { StudioStub, jsonResponse } from './studioStub';

let stub: StudioStub;

const IMG_ASSET: M4AssetVersion = {
  id: 'img-1',
  project_id: 'p1',
  requirement_id: 'req-1',
  family: 'character',
  entity_name: '林晚',
  variant_name: '',
  source_kind: 'upload',
  filename: 'linwan.png',
  content_type: 'image/png',
  sha256: 'a'.repeat(64),
  byte_size: 1200,
  width: 512,
  height: 512,
  duration_s: null,
  status: 'promoted',
  is_mock: false,
  promoted_by: 'local-user',
  promoted_at: '2026-12-08T00:00:00Z',
  created_at: '2026-12-08T00:00:00Z',
  media_url: '/api/v1/manual4/projects/p1/assets/img-1/media',
  provenance: {},
};

const VID_ASSET_1: M4AssetVersion = {
  id: 'vid-1',
  project_id: 'p1',
  requirement_id: null,
  family: 'reference_video',
  entity_name: '步态参考',
  variant_name: '',
  source_kind: 'upload',
  filename: 'walk.mp4',
  content_type: 'video/mp4',
  sha256: 'b'.repeat(64),
  byte_size: 45000,
  width: 672,
  height: 384,
  duration_s: 6.0,
  status: 'promoted',
  is_mock: false,
  promoted_by: 'local-user',
  promoted_at: '2026-12-08T00:00:00Z',
  created_at: '2026-12-08T00:00:00Z',
  media_url: '/api/v1/manual4/projects/p1/assets/vid-1/media',
  provenance: { has_audio: true },
};

const VID_ASSET_2: M4AssetVersion = {
  ...VID_ASSET_1,
  id: 'vid-2',
  entity_name: '运镜参考',
  filename: 'cam.mp4',
  sha256: 'c'.repeat(64),
  media_url: '/api/v1/manual4/projects/p1/assets/vid-2/media',
  provenance: { has_audio: false },
};

const CLIP_ASSET: M4AssetVersion = {
  ...VID_ASSET_1,
  id: 'vid-clip-1',
  variant_name: '片段 1.0–4.0s · 静音',
  source_kind: 'video_clip',
  filename: 'walk-clip-001000-004000-mute.mp4',
  sha256: 'd'.repeat(64),
  duration_s: 3.0,
  status: 'candidate',
  media_url: '/api/v1/manual4/projects/p1/assets/vid-clip-1/media',
  provenance: {
    has_audio: false,
    video_clip: {
      source_asset_version_id: 'vid-1',
      start_s: 1.0,
      end_s: 4.0,
      keep_audio: false,
      trimmed: true,
    },
  },
};

const OVERVIEW = {
  project: { id: 'p1', title: '视频参考测试', max_shot_seconds: 15 },
  gpu: { busy: false },
  stages: [],
} as unknown as M4Overview;

function makeMaterialsState(assets: M4AssetVersion[] = []): M4MaterialsState {
  return {
    confirmed_revision: { id: 'rev-1', revision: 1 } as unknown as M4MaterialsState['confirmed_revision'],
    requirements: [],
    assets,
    shots: [
      {
        id: 'shot-1',
        shot_code: 'ep01-s01',
        episode_id: 'ep-1',
        shot_no: 1,
        revision: 1,
        target_seconds: 5,
        summary: '林晚撑伞回头',
        bindings: [
          {
            id: 'b-img',
            asset_version_id: 'img-1',
            use_as: 'image',
            role_label: '林晚',
            ordinal: 0,
            h3_label: '<Subject 1>',
            asset: IMG_ASSET,
          },
        ],
        reference_manifest_sha256: 'm'.repeat(64),
        ref2va_ready: true,
        ref2va_blocker: null,
      },
    ],
    slot_limits: { image: 9, audio: 3, video: 3, total: 12 },
    readiness: {} as M4MaterialsState['readiness'],
  };
}

function makeProductionState(overrides?: Partial<M4ProductionState>): M4ProductionState {
  return {
    confirmed_revision: { id: 'rev-1', revision: 1 } as unknown as M4ProductionState['confirmed_revision'],
    promoted_assets: [IMG_ASSET, VID_ASSET_1, VID_ASSET_2],
    slot_limits: { image: 9, audio: 3, video: 3, total: 12 },
    episodes: [
      {
        id: 'ep-1',
        episode_no: 1,
        episode_code: 'ep01',
        title: '第1集',
        planned_total_seconds: 5,
        shots: [
          {
            id: 'shot-1',
            shot_code: 'ep01-s01',
            shot_no: 1,
            episode_no: 1,
            target_seconds: 5,
            aspect_ratio: '16:9',
            continuity_mode: 'none',
            summary: '林晚撑伞回头',
            dialogue: [],
            reference_manifest: [
              {
                asset_version_id: 'img-1',
                use_as: 'image',
                family: 'character',
                role_label: '林晚',
                h3_label: '<Subject 1>',
                media_url: IMG_ASSET.media_url,
                sha256: IMG_ASSET.sha256,
              },
              {
                asset_version_id: 'vid-1',
                use_as: 'video',
                family: 'reference_video',
                role_label: '步态参考',
                entity_name: '步态参考',
                h3_label: '<Video 1>',
                media_url: VID_ASSET_1.media_url,
                duration_s: 6.0,
                has_audio: true,
                sha256: VID_ASSET_1.sha256,
              },
              {
                asset_version_id: 'vid-2',
                use_as: 'video',
                family: 'reference_video',
                role_label: '运镜参考',
                entity_name: '运镜参考',
                h3_label: '<Video 2>',
                media_url: VID_ASSET_2.media_url,
                duration_s: 6.0,
                has_audio: false,
                sha256: VID_ASSET_2.sha256,
              },
              {
                asset_version_id: 'continuity:prev_tail:shot-0',
                use_as: 'video',
                family: 'continuity',
                role_label: '上一镜尾段空间更新(ep01-s00)',
                h3_label: '<Video 3>',
                is_continuity_slot: true,
                media_url: null,
                sha256: 'continuity:prev_tail:shot-0:r1',
              },
            ],
            reference_manifest_sha256: 'f'.repeat(64),
            frozen_prompt: null,
            draft_prompt: null,
            prompt_valid_for_run: false,
            latest_job: null,
          } as unknown as M4ProductionState['episodes'][number]['shots'][number],
        ],
      },
    ],
    runs: [
      {
        id: 'run-mock',
        provider: 'mock',
        status: 'COMPLETED',
        jobs: [
          { id: 'job-mock', shot_id: 'shot-1', status: 'PASSED', media_url: '/mock.mp4', measured_duration_s: 5.0 },
        ],
      },
      {
        id: 'run-real',
        provider: 'comfyui',
        status: 'COMPLETED',
        jobs: [
          { id: 'job-real', shot_id: 'shot-1', status: 'PASSED', media_url: '/real.mp4', measured_duration_s: 5.0 },
        ],
      },
    ] as unknown as M4ProductionState['runs'],
    options: {
      variants: [{ variant_id: 'h3-ref2va-int8-convrot', label: 'INT8', verified: true, accelerators: ['pdd8'] }],
      accelerators: [{ id: 'pdd8', steps: 8, requires_pdd: true, label: 'PDD 8', verified: true }] satisfies M4ProductionState['options']['accelerators'],
      frames: [],
    } as unknown as M4ProductionState['options'],
    readiness: {} as M4ProductionState['readiness'],
    ...overrides,
  };
}

beforeEach(() => {
  localStorage.clear();
});

afterEach(() => {
  stub?.restore();
  localStorage.clear();
});

it('①分镜页只读展示已确认文本中的 <Video N> 标签提示', async () => {
  const sbState: M4StoryboardState = {
    project_id: 'p1',
    max_shot_seconds: 15,
    draft: {
      revision_id: 'rev-1',
      revision: 1,
      status: 'CONFIRMED',
      source_sha256: 's'.repeat(64),
      summary_sha256: 'u'.repeat(64),
      max_shot_seconds: 15,
      payload: {
        episodes: [],
        ambiguities: [],
        extractor: 'manual',
      },
      confirmed_at: '2026-12-08T00:00:00Z',
    },
    confirmed: { id: 'rev-1', revision: 1, status: 'CONFIRMED' } as unknown as M4StoryboardState['confirmed'],
    source_documents: [],
    confirmed_episodes: [],
    confirmed_shots: [],
    video_reference_hints: [{ shot_id: 'shot-1', shot_code: 'ep01-s01', labels: ['<Video 1>', '<Video 2>'] }],
  };
  stub = new StudioStub([
    { method: 'GET', pattern: /manual4\/projects\/p1\/storyboard\/draft$/, respond: () => jsonResponse(sbState) },
    { method: 'GET', pattern: /manual4\/projects\/p1\/llm-options$/, respond: () => jsonResponse([]) },
  ]);

  render(<StoryboardStagePage overview={OVERVIEW} onRefresh={async () => {}} onNextStage={() => {}} />);

  const banner = await screen.findByRole('status', { name: '分镜文本中的视频参考标签' });
  expect(banner).toHaveTextContent('ep01-s01 → <Video 1>、<Video 2>');
});

it('②素材页零视频时常驻视频参考入口、展示元数据并支持裁剪片段弹窗', async () => {
  const emptyState = makeMaterialsState([]);
  const withVideoState = makeMaterialsState([VID_ASSET_1]);
  const withClipState = makeMaterialsState([VID_ASSET_1, CLIP_ASSET]);
  let currentState = emptyState;
  stub = new StudioStub([
    { method: 'GET', pattern: /manual4\/projects\/p1\/materials\/requirements$/, respond: () => jsonResponse(currentState) },
    { method: 'GET', pattern: /manual4\/projects\/p1\/materials\/library/, respond: () => jsonResponse({ items: [], total: 0 }) },
    {
      method: 'POST',
      pattern: /manual4\/projects\/p1\/assets\/upload$/,
      respond: () => {
        currentState = withVideoState;
        return jsonResponse({ asset: VID_ASSET_1, state: withVideoState });
      },
    },
    {
      method: 'POST',
      pattern: /manual4\/projects\/p1\/assets\/vid-1\/derive-video$/,
      respond: () => {
        currentState = withClipState;
        return jsonResponse({ asset: CLIP_ASSET, reused_source: false, reused_existing: false, state: withClipState });
      },
    },
  ]);

  const user = userEvent.setup();
  render(<MaterialsStagePage overview={OVERVIEW} onRefresh={async () => {}} onNextStage={() => {}} />);

  const region = await screen.findByRole('region', { name: '视频参考' });
  expect(region).toHaveTextContent('视频参考（0 条）');
  expect(within(region).getByRole('button', { name: /从素材中心选用视频/ })).toBeInTheDocument();

  const fileInput = within(region).getByLabelText('上传视频参考');
  await user.upload(fileInput, new File(['mp4'], 'walk.mp4', { type: 'video/mp4' }));

  await waitFor(() => expect(region).toHaveTextContent('视频参考（1 条）'));
  expect(region).toHaveTextContent('walk.mp4');
  expect(region).toHaveTextContent('672×384');

  await user.click(within(region).getByRole('button', { name: '裁剪片段' }));
  const dialog = await screen.findByRole('dialog', { name: '裁剪视频参考' });
  expect(dialog).toHaveTextContent('00:00.000');

  await user.click(within(dialog).getByRole('button', { name: '生成片段' }));
  await waitFor(() => expect(stub.callsOf('POST', /assets\/vid-1\/derive-video$/)).toHaveLength(1));
  expect(stub.callsOf('POST', /assets\/vid-1\/derive-video$/)[0].body).toMatchObject({ keep_audio: false });
});

it('③排片页展示连续性占槽计数、替换视频文案、排序上移下移、裁剪一步应用并过滤 Mock 成片', async () => {
  const prodState = makeProductionState();
  stub = new StudioStub([
    { method: 'GET', pattern: /manual4\/projects\/p1\/production\/state$/, respond: () => jsonResponse(prodState) },
    { method: 'GET', pattern: /manual4\/projects\/p1\/llm-options$/, respond: () => jsonResponse([]) },
    {
      method: 'PUT',
      pattern: /manual4\/projects\/p1\/shots\/shot-1\/bindings$/,
      respond: () => jsonResponse({ shot_id: 'shot-1', state: makeMaterialsState([IMG_ASSET, VID_ASSET_1, VID_ASSET_2]) }),
    },
    {
      method: 'POST',
      pattern: /manual4\/projects\/p1\/assets\/vid-1\/derive-video$/,
      respond: () => jsonResponse({ asset: CLIP_ASSET, reused_source: false, reused_existing: false, state: makeMaterialsState([VID_ASSET_1, CLIP_ASSET]) }),
    },
    {
      method: 'POST',
      pattern: /manual4\/projects\/p1\/assets\/vid-clip-1\/promote$/,
      respond: () => jsonResponse({ asset: { ...CLIP_ASSET, status: 'promoted' }, state: makeMaterialsState([VID_ASSET_1, { ...CLIP_ASSET, status: 'promoted' }]) }),
    },
  ]);

  const user = userEvent.setup();
  render(<ScheduleProduceStagePage overview={OVERVIEW} onRefresh={async () => {}} onNextStage={() => {}} />);

  const panel = await screen.findByLabelText('ep01-s01 参考素材管理');
  // Counts 2 user videos + 1 continuity prev_tail = 3/3
  expect(panel).toHaveTextContent('视频参考 3/3（含连续性尾段 1）');
  // Video replace label says 替换视频 instead of 换图
  expect(within(panel).getAllByText('替换视频').length).toBeGreaterThanOrEqual(2);
  // Virtual continuity slot has no remove/replace buttons; reuse dropdown excludes mock run
  const reuseSelect = within(panel).getByLabelText('复用已生成镜头作为 ep01-s01 的视频参考');
  expect(within(reuseSelect).getAllByRole('option')).toHaveLength(2); // placeholder + job-real only

  // Reorder <Video 2> up -> swaps vid-1 and vid-2 and sends expected_manifest_sha256
  await user.click(within(panel).getByRole('button', { name: '上移 ep01-s01 <Video 2>' }));
  await waitFor(() => expect(stub.callsOf('PUT', /shots\/shot-1\/bindings$/)).toHaveLength(1));
  const reorderBody = stub.callsOf('PUT', /shots\/shot-1\/bindings$/)[0].body as {
    bindings: Array<{ asset_version_id: string }>;
    expected_manifest_sha256: string;
  };
  expect(reorderBody.bindings.map((b) => b.asset_version_id)).toEqual(['img-1', 'vid-2', 'vid-1']);
  expect(reorderBody.expected_manifest_sha256).toBe('f'.repeat(64));

  // Clip in Stage 3 -> derives, promotes, and replaces binding on shot-1 in one flow
  await user.click(within(panel).getByRole('button', { name: '裁剪或静音 ep01-s01 <Video 1>' }));
  const dialog = await screen.findByRole('dialog', { name: '裁剪视频参考' });
  await user.click(within(dialog).getByRole('button', { name: '生成并应用到本镜' }));
  await waitFor(() => expect(stub.callsOf('POST', /assets\/vid-clip-1\/promote$/)).toHaveLength(1));
  await waitFor(() => expect(stub.callsOf('PUT', /shots\/shot-1\/bindings$/)).toHaveLength(2));
  const clipBindBody = stub.callsOf('PUT', /shots\/shot-1\/bindings$/)[1].body as {
    bindings: Array<{ asset_version_id: string }>;
  };
  expect(clipBindBody.bindings.map((b) => b.asset_version_id)).toEqual(['img-1', 'vid-clip-1', 'vid-2']);
});
