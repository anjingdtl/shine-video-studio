import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { MVStudioApp } from '../mv/MVStudioApp';
import { StudioStub, jsonResponse } from './studioStub';
import { mvApi, type MVCandidateValidity, type MVOverview, type MVProductionRun } from '../mv/api';

const CURRENT: MVCandidateValidity = {
  status: 'current',
  selectable: true,
  deliverable: true,
  placement_valid: true,
  dependency_broken: false,
  changed_facts: [],
  reasons: [],
};

function validity(overrides: Partial<MVCandidateValidity>): MVCandidateValidity {
  return { ...CURRENT, ...overrides };
}

function makeOverview(overrides?: Partial<MVOverview>): MVOverview {
  return {
    project: {
      id: 'mv-p1',
      title: '霓虹天台 MV',
      description: '',
      language: 'Chinese',
      workflow_kind: 'mv',
      created_at: '2026-12-09T12:00:00Z',
    },
    settings: {
      fps_num: 24,
      fps_den: 1,
      width: 1344,
      height: 768,
      max_segment_s: 10,
      variant_id: 'h3-ref2va-int8-convrot',
      accelerator_id: 'pdd8',
      audio_lock_mode: 'latent_mask',
      song_language: 'Chinese',
      director_intent: 'Urban neon rooftop',
      lyrics_text: '',
      style_snapshot_sha256: null,
      revision: 1,
    },
    master: {
      id: 'm-1',
      version_no: 1,
      filename: 'test_song.flac',
      content_type: 'audio/flac',
      sha256: 'a'.repeat(64),
      byte_size: 4200000,
      container: 'flac',
      codec: 'flac',
      sample_rate: 48000,
      channels: 2,
      bit_depth: 16,
      decoded_samples: 48000 * 16,
      duration_s: 16.0,
      start_time_s: 0,
      media_url: '/api/v1/mv/projects/mv-p1/masters/m-1/media',
      created_at: '2026-12-09T12:00:00Z',
    },
    master_versions: [],
    // Simulate failed advisory analysis: manual timeline editing & production MUST still work!
    analysis: {
      id: 'an-1',
      status: 'FAILED',
      analyzer_name: 'ffmpeg_energy_v1',
      analyzer_version: '1.0.0',
      estimated_bpm: null,
      waveform_peaks: [],
      candidate_silences: [],
      candidate_beats: [],
      candidate_sections: [],
      lyrics_cues: [],
      error_detail: 'advisory analyzer skipped',
    },
    references: [
      {
        id: 'ref-1',
        asset_id: 'ref-1',
        source: 'asset',
        filename: 'singer.png',
        kind: 'image',
        family: 'image',
        role: 'subject',
        name: 'Lead Singer',
        content_type: 'image/png',
        sha256: 'b'.repeat(64),
        byte_size: 512000,
        media_url: '/api/v1/mv/projects/mv-p1/references/ref-1/media',
      },
    ],
    timeline: {
      id: 'tl-1',
      master_id: 'm-1',
      revision_no: 1,
      fps_num: 24,
      fps_den: 1,
      total_frames: 384,
      tail_residual_s: 0,
      source_kind: 'initial_import',
      frozen: false,
      segments: [
        {
          id: 's1',
          segment_key: 'seg-01',
          ordinal: 1,
          start_sample: 0,
          end_sample: 48000 * 8,
          start_s: 0,
          end_s: 8,
          start_frame: 0,
          end_frame: 192,
          target_frames: 192,
          performance_mode: 'singing',
          audio_lock_mode: 'latent_mask',
          continuity_mode: 'independent',
          continuity_source_segment_key: null,
          prompt_text: '<Picture 1> sings passionately on rooftop',
          compiled_prompt_text: '',
          compiled_prompt_sha256: '',
          compiler_version: '',
          reference_bindings: [{ source: 'asset', asset_id: 'ref-1', role: 'subject', name: 'Lead Singer' }],
          seed: 42,
          locked_by_user: false,
          active_candidate_job_id: 'job-1',
          selection: CURRENT,
          revision: 1,
          candidates: [
            {
              id: 'job-1',
              run_id: 'run-1',
              segment_id: 's1',
              segment_key: 'seg-01',
              segment_revision: 1,
              ordinal: 1,
              start_sample: 0,
              end_sample: 48000 * 8,
              start_frame: 0,
              end_frame: 192,
              target_frames: 192,
              render_frames: 192,
              trim_start_frame: 0,
              trim_frame_count: 192,
              pad_audio_frames: 0,
              fps_num: 24,
              fps_den: 1,
              width: 1344,
              height: 768,
              performance_mode: 'singing',
              audio_lock_mode: 'latent_mask',
              continuity_mode: 'independent',
              continuity_source_job_id: null,
              variant_id: 'h3-ref2va-int8-convrot',
              accelerator_id: 'pdd8',
              seed: 42,
              prompt_text: 'compiled',
              prompt_sha256: 'c'.repeat(64),
              compiler_version: 'shine-h3-mv-compiler/1.0.0',
              driving_audio_sha256: 'd'.repeat(64),
              status: 'PASSED',
              state_version: 2,
              attempt_count: 1,
              provider_job_id: 'prompt-abc',
              prompt_graph_sha256: 'e'.repeat(64),
              workflow_recipe_sha256: 'f'.repeat(64),
              trimmed_video_sha256: '1'.repeat(64),
              measured_frames: 192,
              measured_width: 1344,
              measured_height: 768,
              measured_fps: 24,
              measured_duration_s: 8,
              elapsed_seconds: 55.2,
              failure_code: null,
              failure_detail: null,
              stale: false,
              validity: CURRENT,
              seam_analysis: null,
              media_url: '/api/v1/mv/projects/mv-p1/jobs/job-1/media',
              attempts: [],
              created_at: '2026-12-09T12:01:00Z',
              updated_at: '2026-12-09T12:02:00Z',
            },
          ],
        },
        {
          id: 's2',
          segment_key: 'seg-02',
          ordinal: 2,
          start_sample: 48000 * 8,
          end_sample: 48000 * 16,
          start_s: 8,
          end_s: 16,
          start_frame: 192,
          end_frame: 384,
          target_frames: 192,
          performance_mode: 'dance',
          audio_lock_mode: 'latent_mask',
          continuity_mode: 'independent',
          continuity_source_segment_key: null,
          prompt_text: '<Picture 1> dances under neon lights',
          compiled_prompt_text: '',
          compiled_prompt_sha256: '',
          compiler_version: '',
          reference_bindings: [{ source: 'asset', asset_id: 'ref-1', role: 'subject', name: 'Lead Singer' }],
          seed: 43,
          locked_by_user: false,
          active_candidate_job_id: 'job-2',
          selection: CURRENT,
          revision: 1,
          candidates: [
            {
              id: 'job-2',
              run_id: 'run-1',
              segment_id: 's2',
              segment_key: 'seg-02',
              segment_revision: 1,
              ordinal: 2,
              start_sample: 48000 * 8,
              end_sample: 48000 * 16,
              start_frame: 192,
              end_frame: 384,
              target_frames: 192,
              render_frames: 192,
              trim_start_frame: 0,
              trim_frame_count: 192,
              pad_audio_frames: 0,
              fps_num: 24,
              fps_den: 1,
              width: 1344,
              height: 768,
              performance_mode: 'dance',
              audio_lock_mode: 'latent_mask',
              continuity_mode: 'independent',
              continuity_source_job_id: null,
              variant_id: 'h3-ref2va-int8-convrot',
              accelerator_id: 'pdd8',
              seed: 43,
              prompt_text: 'compiled',
              prompt_sha256: 'c'.repeat(64),
              compiler_version: 'shine-h3-mv-compiler/1.0.0',
              driving_audio_sha256: 'd'.repeat(64),
              status: 'PASSED',
              state_version: 2,
              attempt_count: 1,
              provider_job_id: 'prompt-def',
              prompt_graph_sha256: 'e'.repeat(64),
              workflow_recipe_sha256: 'f'.repeat(64),
              trimmed_video_sha256: '2'.repeat(64),
              measured_frames: 192,
              measured_width: 1344,
              measured_height: 768,
              measured_fps: 24,
              measured_duration_s: 8,
              elapsed_seconds: 51.0,
              failure_code: null,
              failure_detail: null,
              stale: false,
              validity: CURRENT,
              seam_analysis: null,
              media_url: '/api/v1/mv/projects/mv-p1/jobs/job-2/media',
              attempts: [],
              created_at: '2026-12-09T12:02:00Z',
              updated_at: '2026-12-09T12:03:00Z',
            },
          ],
        },
      ],
    },
    runs: [],
    deliveries: [],
    legacy_continuity: null,
    summary: {
      has_master: true,
      references_count: 1,
      segments_count: 2,
      completed_segments: 2,
      superseded_segments: 0,
      invalid_segments: 0,
      deliveries_count: 0,
      active_run_status: null,
      next_stage: 'deliver',
      all_done: false,
    },
    capabilities: {
      audio_lock_modes: ['latent_mask', 'add_guide', 'none'],
      performance_modes: ['singing', 'dance', 'narrative', 'plate'],
      continuity_modes: ['latent_hold', 'video_context', 'internal_cut', 'independent'],
      default_continuity_mode: 'latent_hold',
      delivery_profiles: ['stream_copy', 'lossless_master', 'high_quality_aac'],
      variants: ['h3-ref2va-int8-convrot'],
    },
    ...overrides,
  };
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function importedSong() {
  const ov = makeOverview();
  ov.runs = [];
  ov.timeline!.segments = ov.timeline!.segments.map((s) => ({
    ...s, prompt_text: '', reference_bindings: [], active_candidate_job_id: null,
    selection: null, candidates: [], locked_by_user: false, seed: null,
  }));
  return ov;
}

describe('MV master-clock preview', () => {
  it('preloads the next muted take, cuts on output frames, and never restarts audio across rapid seeks', async () => {
    const ov = makeOverview();
    // The sample boundary precedes frame 192; frame 191 still belongs to the first take.
    ov.timeline!.segments[0].end_s = ov.timeline!.segments[1].start_s = 7.99;
    ov.timeline!.segments[0].end_sample = ov.timeline!.segments[1].start_sample = 7.99 * ov.master!.sample_rate;
    vi.spyOn(mvApi, 'overview').mockResolvedValue(ov);
    vi.spyOn(mvApi, 'listSharedLibrary').mockResolvedValue([]);
    const starts: HTMLMediaElement[] = [];
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockImplementation(function (this: HTMLMediaElement) {
      starts.push(this);
      Object.defineProperty(this, 'paused', { configurable: true, value: false });
      return Promise.resolve();
    });
    vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(function (this: HTMLMediaElement) {
      Object.defineProperty(this, 'paused', { configurable: true, value: true });
    });
    let frame: FrameRequestCallback = () => { throw new Error('preview not ticking'); };
    vi.spyOn(window, 'requestAnimationFrame').mockImplementation((callback) => { frame = callback; return 1; });
    const { container } = render(
      <MVStudioApp projectId="mv-p1" initialStage="deliver" onBackToProjects={vi.fn()} onGoSetup={vi.fn()} />,
    );
    const play = await screen.findByRole('button', { name: /同步播放母带/ });
    const master = container.querySelector('audio')!;
    const current = () => container.querySelector<HTMLVideoElement>('.mv-sync-viewport video:not([hidden])')!;
    const next = container.querySelector<HTMLVideoElement>('.mv-sync-viewport video[hidden]')!;
    expect(current().src).toContain('job-1');
    expect(next.src).toContain('job-2');
    expect(next.muted && current().muted).toBe(true);
    await act(async () => { fireEvent.click(play); });
    // No timeupdate event around the cut. The audio clock alone advances.
    master.currentTime = 7.995;
    act(() => frame(1));
    expect(current().src).toContain('job-1');
    master.currentTime = 8.01;
    act(() => frame(2));
    expect(current()).toBe(next);
    expect(master.currentTime).toBe(8.01);
    const seek = screen.getByRole('slider', { name: 'MV 同步播放进度' });
    for (const t of [2, 11, 4, 14]) {
      fireEvent.change(seek, { target: { value: String(t) } });
      expect(current().src).toContain(t < 8 ? 'job-1' : 'job-2');
      expect(current().currentTime).toBe(t % 8);
      expect(current().muted).toBe(true);
      expect(master.currentTime).toBe(t);
    }
    expect(starts.filter((el) => el === master)).toHaveLength(1);
    expect(master.paused).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: /暂停同步预览/ }));
    expect(current().paused).toBe(true);
    fireEvent.change(seek, { target: { value: '7' } });
    expect(current().currentTime).toBe(7);
    expect(current().paused).toBe(true);
    // A second paused drag can land while the previous seek is still being decoded.
    Object.defineProperty(current(), 'seeking', { configurable: true, value: true });
    fireEvent.change(seek, { target: { value: '3' } });
    Object.defineProperty(current(), 'seeking', { configurable: true, value: false });
    fireEvent.seeked(current());
    expect(current().currentTime).toBe(3);
    expect(master.currentTime).toBe(3);
  });
});

describe('MV preparation', () => {
  it('保存镜头再前往制片：旧版拒绝保留原稿，重试只保存时间轴，不采用演唱分工或发单', async () => {
    const ov = importedSong();
    const changed = importedSong();
    changed.timeline!.revision_no = ov.timeline!.revision_no + 1;
    changed.timeline!.segments[0].prompt_text = '排练。';
    vi.spyOn(mvApi, 'overview').mockResolvedValue(ov);
    vi.spyOn(mvApi, 'listSharedLibrary').mockResolvedValue([]);
    const save = vi.spyOn(mvApi, 'saveTimeline').mockRejectedValueOnce(new Error('服务器拒绝这次保存'))
      .mockResolvedValue({ revision_no: changed.timeline!.revision_no, overview: changed });
    const run = vi.spyOn(mvApi, 'startRun');
    render(<MVStudioApp projectId="mv-p1" initialStage="timeline" onBackToProjects={vi.fn()} onGoSetup={vi.fn()} />);
    fireEvent.change(await screen.findByPlaceholderText(/中近景镜头/), { target: { value: '排练。' } });
    expect(screen.getAllByRole('button', { name: '保存时间轴' })).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: /保存并前往.*独立制片/ }));
    await screen.findByText(/服务器拒绝这次保存/);
    expect(screen.getByPlaceholderText(/中近景镜头/)).toHaveValue('排练。');
    expect(save).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: /^③ MV 独立制片/ }));
    await screen.findByRole('button', { name: /全曲一键开拍/ });
    expect(save).toHaveBeenCalledTimes(2);
    const write = save.mock.calls[1][1];
    expect(write.segments[0].prompt_text).toBe('排练。');
    expect(write.expected_revision_no).toBe(ov.timeline!.revision_no);
    expect(write).not.toHaveProperty('music_performance');
    expect(run).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: /② 音乐导演与排片/ }));
    expect(screen.getByPlaceholderText(/中近景镜头/)).toHaveValue('排练。');
    fireEvent.click(screen.getByRole('button', { name: /^前往.*独立制片/ }));
    expect(save).toHaveBeenCalledTimes(2);
  });

  it('续作初次按服务端阶段落位，刷新不抢走用户主动切换的页面', async () => {
    const ov = importedSong();
    ov.summary.next_stage = 'produce';
    const overview = vi.spyOn(mvApi, 'overview').mockResolvedValue(ov);
    vi.spyOn(mvApi, 'listSharedLibrary').mockResolvedValue([]);
    render(<MVStudioApp projectId="mv-p1" resume onBackToProjects={vi.fn()} onGoSetup={vi.fn()} />);
    await screen.findByRole('button', { name: /全曲一键开拍/ });
    expect(window.location.hash).toBe('#mv/produce');
    fireEvent.click(screen.getByRole('button', { name: /② 音乐导演与排片/ }));
    fireEvent.click(screen.getByRole('button', { name: '刷新' }));
    await waitFor(() => expect(overview).toHaveBeenCalledTimes(2));
    expect(await screen.findByPlaceholderText(/中近景镜头/)).toBeVisible();
    expect(screen.queryByText(/镜头修改尚未保存/)).toBeNull();
  });

  it('keeps creative input across import and saves the local first arrangement without starting a shoot', async () => {
    const ov = importedSong();
    const draft = makeOverview();
    draft.timeline!.source_kind = 'ai_proposal_applied';
    draft.timeline!.revision_no = 2;
    vi.spyOn(mvApi, 'overview').mockResolvedValue({ ...ov, master: null, timeline: null });
    vi.spyOn(mvApi, 'listSharedLibrary').mockResolvedValue([]);
    vi.spyOn(mvApi, 'uploadMaster').mockResolvedValue({ overview: ov });
    const save = vi.spyOn(mvApi, 'updateSettings').mockImplementation(async (_, settings) =>
      ({ ...ov, settings: { ...ov.settings, ...settings } }));
    const suggestion = {
      master_id: ov.master!.id, total_frames: 384, llm_used: false, source: 'local_fallback',
      segments: draft.timeline!.segments,
    };
    const propose = vi.spyOn(mvApi, 'proposeTimeline').mockResolvedValue(suggestion);
    const apply = vi.spyOn(mvApi, 'applyProposal').mockResolvedValue({ revision_no: 2, overview: draft });
    const shoot = vi.spyOn(mvApi, 'startRun');
    render(<MVStudioApp projectId="mv-p1" onBackToProjects={vi.fn()} onGoSetup={vi.fn()} />);
    fireEvent.change(await screen.findByLabelText(/一句话描述/), { target: { value: '雪夜剧场' } });
    fireEvent.change(screen.getByLabelText('画面方向'), { target: { value: '768x1344' } });
    fireEvent.change(screen.getByLabelText('导入歌曲'), {
      target: { files: [new File(['song'], 'test_song.flac')] },
    });
    fireEvent.click(await screen.findByRole('button', { name: /保存并自动排片/ }));
    expect(await screen.findByText(/已排好 2 个镜头/)).toBeTruthy();
    expect(save).toHaveBeenCalledWith('mv-p1', expect.objectContaining({
      director_intent: '雪夜剧场', width: 768, height: 1344, fps_num: 24,
      audio_lock_mode: 'latent_mask', max_segment_s: 10,
    }));
    expect(propose).toHaveBeenCalledWith('mv-p1', { director_intent: '雪夜剧场', use_llm: false });
    expect(apply).toHaveBeenCalledWith('mv-p1', { expected_revision_no: 1, segments: suggestion.segments });
    expect(shoot).not.toHaveBeenCalled();
  });

  it('names the binding returned by the arrangement, not the first card in a reversed gallery', async () => {
    const ov = importedSong();
    ov.references.unshift({ ...ov.references[0], id: 'ref-2', asset_id: 'ref-2', name: 'Other Singer' });
    const draft = makeOverview();
    draft.references = ov.references;
    draft.timeline!.revision_no = 2;
    draft.timeline!.source_kind = 'ai_proposal_applied';
    vi.spyOn(mvApi, 'overview').mockResolvedValue(ov);
    vi.spyOn(mvApi, 'listSharedLibrary').mockResolvedValue([]);
    vi.spyOn(mvApi, 'updateSettings').mockResolvedValue(ov);
    vi.spyOn(mvApi, 'proposeTimeline').mockResolvedValue({
      master_id: ov.master!.id, total_frames: 384, llm_used: false, source: 'local_fallback',
      segments: draft.timeline!.segments,
    });
    vi.spyOn(mvApi, 'applyProposal').mockResolvedValue({ revision_no: 2, overview: draft });
    render(<MVStudioApp projectId="mv-p1" onBackToProjects={vi.fn()} onGoSetup={vi.fn()} />);
    const action = await screen.findByRole('button', { name: /保存并自动排片/ });
    expect(screen.queryByText(/预填「Other Singer」/)).toBeNull();
    fireEvent.click(action);
    expect(await screen.findByText(/已排好 2 个镜头.*预填「Lead Singer」/)).toBeVisible();
  });

  it('preserves an unsaved shot when returning through preparation', async () => {
    const ov = importedSong();
    vi.spyOn(mvApi, 'overview').mockResolvedValue(ov);
    vi.spyOn(mvApi, 'listSharedLibrary').mockResolvedValue([]);
    vi.spyOn(mvApi, 'updateSettings').mockResolvedValue(ov);
    const propose = vi.spyOn(mvApi, 'proposeTimeline');
    render(<MVStudioApp projectId="mv-p1" initialStage="timeline" onBackToProjects={vi.fn()} onGoSetup={vi.fn()} />);
    fireEvent.change(await screen.findByPlaceholderText(/中近景镜头/), { target: { value: '雪落在剧场门外' } });
    fireEvent.click(screen.getByRole('button', { name: /① 音乐与创意/ }));
    fireEvent.click(screen.getByRole('button', { name: /保存并继续排片/ }));
    await waitFor(() => expect(screen.getByDisplayValue('雪落在剧场门外')).toBeVisible());
    expect(propose).not.toHaveBeenCalled();
  });

  it('does not replace a newer revision that arrives while saving', async () => {
    const ov = importedSong();
    const changed = makeOverview();
    changed.timeline!.id = 'another-timeline';
    changed.timeline!.revision_no = 2;
    vi.spyOn(mvApi, 'overview').mockResolvedValue(ov);
    vi.spyOn(mvApi, 'listSharedLibrary').mockResolvedValue([]);
    vi.spyOn(mvApi, 'updateSettings').mockResolvedValue(changed);
    const propose = vi.spyOn(mvApi, 'proposeTimeline');
    const apply = vi.spyOn(mvApi, 'applyProposal');
    render(<MVStudioApp projectId="mv-p1" onBackToProjects={vi.fn()} onGoSetup={vi.fn()} />);
    fireEvent.click(await screen.findByRole('button', { name: /保存并自动排片/ }));
    fireEvent.click(await screen.findByText('时间轴信息'));
    await waitFor(() => expect(screen.getByText(/v2 · 共 384 帧/)).toBeVisible());
    expect(propose).not.toHaveBeenCalled();
    expect(apply).not.toHaveBeenCalled();
  });
});

describe('MV optional H3 assembly', () => {
  function registry() {
    return new StudioStub([{
      method: 'GET', pattern: /\/loras(?:\?base_model=h3)?$/,
      respond: () => jsonResponse({
        items: [{ id: 'realism', display_name: '人像写实', origin: 'discovered', sha256: 'e'.repeat(64),
          filename: 'realism.safetensors', status: 'READY', default_strength: 0.5,
          usage_hint: '真人电影或真人 MV 可选。' }],
        motion_presets: [{ id: 'motion_repair', display_name: '动作修复', description: '仅显式选择',
          status: 'READY', motion_loras: [], loras: [] }],
      }),
    }]);
  }

  it('keeps project choices opt-in, reads registry only on opening and preserves the timeline', async () => {
    const ov = makeOverview();
    ov.settings.lora_supported = true;
    vi.spyOn(mvApi, 'overview').mockResolvedValue(ov);
    vi.spyOn(mvApi, 'listSharedLibrary').mockResolvedValue([]);
    const update = vi.spyOn(mvApi, 'updateSettings').mockResolvedValue(ov);
    const save = vi.spyOn(mvApi, 'saveTimeline');
    const stub = registry();
    try {
      render(<MVStudioApp projectId="mv-p1" onBackToProjects={vi.fn()} onGoSetup={vi.fn()} />);
      const entry = await screen.findByText(/全片动作与风格.*默认关闭/);
      expect(stub.callsOf('GET', /\/loras/)).toHaveLength(0);
      fireEvent.click(entry);
      const preset = await screen.findByLabelText('全片动作预设');
      expect(preset).toHaveValue('none');
      expect(await within(preset).findByRole('option', { name: '动作修复' })).toBeEnabled();
      expect(within(preset).queryByText('自动')).toBeNull();
      expect(await screen.findByText('真人电影或真人 MV 可选。')).toBeTruthy();
      fireEvent.change(preset, { target: { value: 'motion_repair' } });
      fireEvent.click(screen.getByRole('button', { name: '保存设置' }));
      await waitFor(() => expect(update).toHaveBeenCalledWith('mv-p1', expect.objectContaining({
        lora_selection: { motion_lora_preset: 'motion_repair' },
      })));
      expect(save).not.toHaveBeenCalled();
    } finally { stub.restore(); }
  });

  it('lets a single segment switch both channels off while neighbors continue following the project', async () => {
    const ov = makeOverview();
    ov.settings.lora_supported = true;
    ov.settings.lora_selection = { motion_lora_preset: 'motion_repair' };
    vi.spyOn(mvApi, 'overview').mockResolvedValue(ov);
    vi.spyOn(mvApi, 'listSharedLibrary').mockResolvedValue([]);
    const save = vi.spyOn(mvApi, 'saveTimeline').mockResolvedValue({ revision_no: 2, overview: ov });
    const stub = registry();
    try {
      render(<MVStudioApp projectId="mv-p1" initialStage="timeline" onBackToProjects={vi.fn()} onGoSetup={vi.fn()} />);
      fireEvent.click(await screen.findByText(/本段动作与风格.*跟随全片/));
      const preset = await screen.findByLabelText('本段动作预设');
      expect(preset).toHaveValue('');
      expect(await within(preset).findByRole('option', { name: '动作修复' })).toBeEnabled();
      fireEvent.change(preset, { target: { value: 'none' } });
      fireEvent.click(screen.getByRole('checkbox', { name: /风格跟随全片/ }));
      fireEvent.click(screen.getAllByRole('button', { name: '保存时间轴' })[0]);
      await waitFor(() => expect(save).toHaveBeenCalledOnce());
      const submitted = save.mock.calls[0][1].segments;
      expect(submitted.map((s) => s.lora_selection)).toEqual([
        { motion_lora_preset: 'none', style_loras: [] }, null,
      ]);
      expect(submitted.map((s) => [s.start_sample, s.end_sample, s.prompt_text])).toEqual(
        ov.timeline!.segments.map((s) => [s.start_sample, s.end_sample, s.prompt_text]));
    } finally { stub.restore(); }
  });
});

describe('MVStudioApp (UI-01)', () => {
  it.each([
    ['pdd8', {}],
    ['pika6', { accelerator_id: 'pika6' }],
    ['tela', { provider: 'tela' }],
  ])('uses the single production choice for %s without editing the project default', async (route, request) => {
    const projectId = 'mv-choice-' + route;
    localStorage.removeItem('shine:mv-engine:' + projectId);
    const ov = makeOverview();
    ov.project.id = projectId;
    const stub = new StudioStub([
      { method: 'GET', pattern: /\/setup\/summary/, respond: () => ({ body: {
        capabilities: { h3_pika: { state: 'READY' } },
        tela: { capabilities: { mv: { available: true } } },
      } }) },
    ]);
    vi.spyOn(mvApi, 'overview').mockResolvedValue(ov);
    vi.spyOn(mvApi, 'listSharedLibrary').mockResolvedValue([]);
    const start = vi.spyOn(mvApi, 'startRun').mockResolvedValue({
      run_id: 'active', status: 'QUEUED', job_ids: ['new'], overview: ov,
    });
    try {
      render(<MVStudioApp projectId={projectId} onBackToProjects={vi.fn()} onGoSetup={vi.fn()} />);
      fireEvent.click(await screen.findByRole('button', { name: /MV 独立制片/ }));
      const pick = screen.getByRole<HTMLSelectElement>('combobox', { name: 'MV 出镜方案' });
      expect(pick.value).toBe('pdd8');
      await waitFor(() => expect([...pick.options].map(({ value, disabled }) => [value, disabled])).toEqual([
        ['pdd8', false], ['pika6', false], ['tela', false],
      ]));
      if (route !== 'pdd8') fireEvent.change(pick, { target: { value: route } });
      fireEvent.click(screen.getByRole('button', { name: '全曲一键开拍' }));
      await waitFor(() => expect(start).toHaveBeenCalledTimes(1));
      const payload = start.mock.calls[0][1];
      expect(payload).toMatchObject({ scope_kind: 'all', ...request });
      if (!('provider' in request)) expect(payload).not.toHaveProperty('provider');
      if (!('accelerator_id' in request)) expect(payload).not.toHaveProperty('accelerator_id');
      expect(stub.calls.some(call => call.method === 'PATCH' && call.url.includes('/settings'))).toBe(false);
    } finally {
      stub.restore();
      localStorage.removeItem('shine:mv-engine:' + projectId);
    }
  });

  it('renders all 4 stages, allows manual timeline save even when analysis failed, and triggers run + delivery directly', async () => {
    const ov = makeOverview();
    vi.spyOn(mvApi, 'overview').mockResolvedValue(ov);
    vi.spyOn(mvApi, 'listSharedLibrary').mockResolvedValue([]);
    const saveSpy = vi.spyOn(mvApi, 'saveTimeline').mockResolvedValue({ revision_no: 2, overview: ov });
    const runSpy = vi.spyOn(mvApi, 'startRun').mockResolvedValue({
      run_id: 'run-2', status: 'QUEUED', job_ids: ['j-new'], overview: ov,
    });
    const deliverSpy = vi.spyOn(mvApi, 'assembleDelivery').mockResolvedValue({
      delivery: {
        id: 'del-1', project_id: 'mv-p1', master_id: 'm-1', timeline_revision_id: 'tl-1',
        version_no: 1, delivery_profile: 'stream_copy', upscale_enabled: false, status: 'COMPLETED',
        selection_snapshot: [], output_path: 'mv/mv-p1/deliveries/v001/out.mkv',
        output_sha256: '9'.repeat(64), output_bytes: 8000000, container: 'matroska',
        video_codec: 'h264', audio_codec: 'flac', audio_sample_rate: 48000, audio_channels: 2,
        audio_stream_copied: true, master_sha256_before: 'a'.repeat(64), master_sha256_after: 'a'.repeat(64),
        pcm_verified: true, expected_video_frames: 384, measured_video_frames: 384,
        measured_video_duration_s: 16, measured_audio_duration_s: 16, duration_delta_s: 0,
        evidence: {}, media_url: '/api/v1/mv/projects/mv-p1/deliveries/del-1/media',
        created_at: '2026-12-09T12:05:00Z',
      },
      overview: ov,
    });

    render(
      <MVStudioApp
        projectId="mv-p1"
        onBackToProjects={vi.fn()}
        onGoSetup={vi.fn()}
      />,
    );

    await waitFor(() => {
      expect(screen.getByText('霓虹天台 MV')).toBeTruthy();
    });
    expect(screen.getByText(/test_song\.flac/)).toBeTruthy();
    expect(screen.getByText(/48000 Hz/)).toBeTruthy();

    // Switch to ② timeline and save manually despite analysis.status === 'FAILED'
    fireEvent.click(screen.getAllByRole('button', { name: /音乐导演与排片/ })[0]);
    expect(screen.getByText(/共 384 帧/)).toBeTruthy();
    fireEvent.click(screen.getAllByRole('button', { name: '保存时间轴' })[0]);
    await waitFor(() => expect(saveSpy).toHaveBeenCalledTimes(1));

    // Switch to ③ produce and start full run with zero extra confirmation popups
    fireEvent.click(screen.getAllByRole('button', { name: /MV 独立制片/ })[0]);
    fireEvent.click(screen.getByRole('button', { name: /全曲一键开拍/ }));
    await waitFor(() => expect(runSpy).toHaveBeenCalledWith('mv-p1', expect.objectContaining({ scope_kind: 'all' })));

    // Switch to ④ deliver and assemble default lossless_mkv master
    fireEvent.click(screen.getAllByRole('button', { name: /成片与交付/ })[0]);
    fireEvent.click(screen.getByRole('button', { name: /合成并导出高保真 MV 成片/ }));
    await waitFor(() => expect(deliverSpy).toHaveBeenCalledWith('mv-p1', expect.objectContaining({ delivery_profile: 'lossless_mkv' })));
  });

  it('splits a segment into a left take and a right take that continues from the left one\'s held tail', async () => {
    const ov = makeOverview();
    // seg-02 continues from the whole of seg-01 before the split.
    if (!ov.timeline) throw new Error('overview fixture has no timeline');
    ov.timeline.segments[1].continuity_source_segment_key = 'seg-01';
    vi.spyOn(mvApi, 'overview').mockResolvedValue(ov);
    vi.spyOn(mvApi, 'listSharedLibrary').mockResolvedValue([]);
    const saveSpy = vi.spyOn(mvApi, 'saveTimeline').mockResolvedValue({ revision_no: 2, overview: ov });

    render(
      <MVStudioApp
        projectId="mv-p1"
        onBackToProjects={vi.fn()}
        onGoSetup={vi.fn()}
      />,
    );
    await waitFor(() => {
      expect(screen.getByText('霓虹天台 MV')).toBeTruthy();
    });

    fireEvent.click(screen.getAllByRole('button', { name: /音乐导演与排片/ })[0]);
    fireEvent.click(screen.getByRole('button', { name: /#1 演唱表演/ }));
    fireEvent.change(screen.getByPlaceholderText('切分秒数（留空中点切分）'), { target: { value: '4' } });
    fireEvent.click(screen.getByRole('button', { name: /拆分此段/ }));
    fireEvent.click(screen.getAllByRole('button', { name: '保存时间轴' })[0]);
    await waitFor(() => expect(saveSpy).toHaveBeenCalledTimes(1));

    // The halves were one shot, so the right one holds the left one's tail; whatever continued
    // from the whole segment now continues from the right half.
    const segments = saveSpy.mock.calls[0][1].segments;
    expect(segments).toHaveLength(3);
    expect(segments[0]).toMatchObject({ segment_key: 'seg-01', start_sample: 0, end_sample: 48000 * 4, continuity_mode: 'independent' });
    expect(segments[1]).toMatchObject({
      start_sample: 48000 * 4, end_sample: 48000 * 8,
      continuity_mode: 'latent_hold', continuity_source_segment_key: 'seg-01',
    });
    expect(segments[2].continuity_source_segment_key).toBe(segments[1].segment_key);
  });
});

// P1-02: the workbench renders the server's verdict and never re-derives it.
describe('MVStudioApp candidate validity (server verdict)', () => {
  function renderWith(ov: MVOverview) {
    vi.spyOn(mvApi, 'overview').mockResolvedValue(ov);
    vi.spyOn(mvApi, 'listSharedLibrary').mockResolvedValue([]);
    render(<MVStudioApp projectId="mv-p1" initialStage="deliver" onBackToProjects={vi.fn()} onGoSetup={vi.fn()} />);
    return screen.findByTestId('mv-studio-app');
  }

  it('shows a superseded selection as a historical version and offers the one explicit adoption', async () => {
    const ov = makeOverview();
    const seg = ov.timeline!.segments[0];
    const reasons = ['制片事实已变更（表演提示词），这是变更前的历史版本；可重拍，或明确采纳。'];
    seg.selection = validity({ status: 'superseded', deliverable: false, changed_facts: ['表演提示词'], reasons });
    seg.candidates[0].validity = validity({
      status: 'superseded',
      deliverable: false,
      changed_facts: ['表演提示词'],
      reasons,
    });
    ov.summary.completed_segments = 1;
    ov.summary.superseded_segments = 1;
    const selectSpy = vi.spyOn(mvApi, 'selectCandidate').mockResolvedValue({
      segment_key: 'seg-01',
      active_candidate_job_id: 'job-1',
      invalidated_dependant_job_ids: [],
      validity: CURRENT,
      overview: makeOverview(),
    });

    await renderWith(ov);

    // The verdict, its reason and the changed fact are shown as the server worded them.
    expect(screen.getByTestId('mv-selection-seg-01').textContent).toContain('版本已变化：制片事实已变更（表演提示词）');
    expect(screen.getByText(/1 个片段没有当前有效的采用候选/)).toBeTruthy();
    // The cut cannot be exported while a selected take is not current.
    expect((screen.getByRole('button', { name: /合成并导出高保真 MV 成片/ }) as HTMLButtonElement).disabled).toBe(true);

    const adopt = screen.getByTestId('mv-candidate-seg-01-job-1');
    expect(adopt.textContent).toContain('历史版本（表演提示词） · 确认采纳');
    fireEvent.click(adopt);
    await waitFor(() => expect(selectSpy).toHaveBeenCalledWith('mv-p1', 'seg-01', 'job-1'));
  });

  it('shows an unselected take with current facts as usable, not as a historical version', async () => {
    const ov = makeOverview();
    const seg = ov.timeline!.segments[0];
    seg.candidates.push({ ...seg.candidates[0], id: 'job-1b', seed: 43, validity: CURRENT });
    seg.active_candidate_job_id = 'job-1b';
    seg.selection = CURRENT;

    await renderWith(ov);

    expect(screen.getByTestId('mv-candidate-seg-01-job-1').textContent).toContain('当前版本可用');
    expect(screen.getByTestId('mv-candidate-seg-01-job-1b').textContent).toContain('当前采用');
  });

  it('never offers a take that cannot sit on this segment (another master / interval)', async () => {
    const ov = makeOverview();
    const seg = ov.timeline!.segments[1];
    seg.selection = null;
    seg.active_candidate_job_id = null;
    seg.candidates[0].validity = validity({
      status: 'invalid',
      selectable: false,
      deliverable: false,
      placement_valid: false,
      reasons: ['候选对应的是另一版音乐母带，音画映射不适用于当前母带。'],
    });
    ov.summary.completed_segments = 1;

    await renderWith(ov);

    const unusable = screen.getByTestId('mv-candidate-seg-02-job-2');
    expect(unusable.textContent).toContain('不可用于当前片段');
    expect((unusable as HTMLButtonElement).disabled).toBe(true);
  });

  it('keeps showing the measured internal cut as review information, not as a blocker', async () => {
    const ov = makeOverview();
    ov.timeline!.segments[0].candidates[0].seam_analysis = {
      preroll_status: 'trimmed_at_detected_cut',
      detected_cut_frame: 20,
      preroll_residual_frames: 8,
      review_note: '实测镜内硬切比计划点晚 8 帧，片段开头保留了等量的上一镜画面；音画映射未改变。',
    };
    vi.spyOn(mvApi, 'overview').mockResolvedValue(ov);
    vi.spyOn(mvApi, 'listSharedLibrary').mockResolvedValue([]);
    render(<MVStudioApp projectId="mv-p1" initialStage="produce" onBackToProjects={vi.fn()} onGoSetup={vi.fn()} />);

    const advisory = await screen.findByTestId('mv-seam-advisory-seg-01');
    expect(advisory.textContent).toContain('比计划点晚 8 帧');
    expect(advisory.textContent).toContain('音画映射未改变');
    // An advisory cut measurement disables nothing: the segment is still current and production stays open.
    expect(within(advisory.closest('tr')!).getByText('PASSED')).toBeTruthy();
    expect((screen.getByRole('button', { name: /全曲一键开拍/ }) as HTMLButtonElement).disabled).toBe(false);
  });
});

// P2-05: batch controls follow the server's state machine; the page adds no state of its own.
describe('MVStudioApp batch controls (server state machine)', () => {
  function withRun(status: string, jobStatuses: string[]): MVOverview {
    const ov = makeOverview();
    const job = ov.timeline!.segments[0].candidates[0];
    const run: MVProductionRun = {
      id: 'run-1',
      timeline_revision_id: 'tl-1',
      scope_kind: 'all',
      scope_segment_keys: [],
      status,
      worker_id: null,
      lease_id: null,
      error_code: null,
      error_detail: null,
      jobs: jobStatuses.map((jobStatus, index) => ({
        ...job,
        id: `job-${index + 1}`,
        status: jobStatus,
        failure_code: jobStatus === 'NEEDS_REVIEW' ? 'COMFY_SUBMISSION_UNCERTAIN' : null,
        failure_detail: jobStatus === 'NEEDS_REVIEW' ? '提交结果未知' : null,
      })),
      created_at: '2026-12-10T12:00:00Z',
      updated_at: '2026-12-10T12:00:00Z',
    };
    return { ...ov, runs: [run] };
  }

  async function renderProducing(ov: MVOverview) {
    vi.spyOn(mvApi, 'overview').mockResolvedValue(ov);
    vi.spyOn(mvApi, 'listSharedLibrary').mockResolvedValue([]);
    render(<MVStudioApp projectId="mv-p1" initialStage="produce" onBackToProjects={vi.fn()} onGoSetup={vi.fn()} />);
    return screen.findByTestId('mv-studio-app');
  }

  it('separates progress of a new engine take from already adopted segments and retained delivery', async () => {
    const ov = withRun('RUNNING', ['RUNNING', 'QUEUED']);
    ov.summary = { ...ov.summary, completed_segments: 2, segments_count: 2, deliveries_count: 1, all_done: true };
    await renderProducing(ov);
    expect(screen.getByRole('heading', { name: /本次批次已完成 0 \/ 2 段/ })).toBeTruthy();
    expect(screen.getByText('已有成片（本次另计）')).toBeTruthy();
  });

  it('offers no resume for a batch parked on an unknown submission, and abandons it only on a second explicit click', async () => {
    const controlSpy = vi.spyOn(mvApi, 'controlRun').mockResolvedValue({
      run_id: 'run-1',
      status: 'CANCELLED',
      overview: makeOverview(),
    });
    await renderProducing(withRun('NEEDS_REVIEW', ['PASSED', 'NEEDS_REVIEW', 'QUEUED']));

    const advisory = screen.getByTestId('mv-run-needs-review');
    expect(advisory.textContent).toContain('1 个任务已提交但结果未核对');
    expect(advisory.textContent).toContain('不会自动重投');
    expect(screen.queryByRole('button', { name: /恢复生产/ })).toBeNull();
    expect(screen.queryByTestId('mv-run-pause')).toBeNull();
    expect(screen.queryByTestId('mv-run-cancel')).toBeNull();

    const abandon = screen.getByTestId('mv-run-abandon');
    fireEvent.click(abandon);
    expect(controlSpy).not.toHaveBeenCalled();
    expect(screen.getByTestId('mv-run-abandon').textContent).toContain('再次点击确认放弃');

    fireEvent.click(screen.getByTestId('mv-run-abandon'));
    await waitFor(() => expect(controlSpy).toHaveBeenCalledWith('mv-p1', 'run-1', 'cancel'));
  });

  it('disables repeated controls and does not promise that cancellation waits for a delivered segment', async () => {
    await renderProducing(withRun('PAUSE_REQUESTED', ['RUNNING']));
    const pause = screen.getByTestId('mv-run-pause') as HTMLButtonElement;
    expect(pause.disabled).toBe(true);
    expect(pause.textContent).toContain('本段结束后暂停');
    expect((screen.getByTestId('mv-run-cancel') as HTMLButtonElement).disabled).toBe(false);

    cleanup();
    await renderProducing(withRun('CANCEL_REQUESTED', ['RUNNING']));
    const cancel = screen.getByTestId('mv-run-cancel') as HTMLButtonElement;
    expect(cancel.disabled).toBe(true);
    expect(cancel.textContent).toContain('正在停止批次');
    expect(cancel.textContent).not.toContain('本段结束后取消');
    expect((screen.getByTestId('mv-run-pause') as HTMLButtonElement).disabled).toBe(true);
  });

  it.each(['QUEUED', 'RUNNING'])('offers pause and cancel while the batch is %s', async (status) => {
    await renderProducing(withRun(status, ['QUEUED']));
    expect((screen.getByTestId('mv-run-pause') as HTMLButtonElement).disabled).toBe(false);
    expect((screen.getByTestId('mv-run-cancel') as HTMLButtonElement).disabled).toBe(false);
    expect(screen.queryByRole('button', { name: /恢复生产/ })).toBeNull();
  });

  it('can cancel the remainder of a paused run without resuming or resubmitting it', async () => {
    const ov = withRun('PAUSED', ['PASSED', 'QUEUED']);
    const control = vi.spyOn(mvApi, 'controlRun').mockResolvedValue({
      run_id: ov.runs[0].id, status: 'CANCELLED', overview: makeOverview(),
    });
    await renderProducing(ov);
    expect((screen.getByRole('button', { name: /恢复生产/ }) as HTMLButtonElement).disabled).toBe(false);
    expect(screen.queryByTestId('mv-run-pause')).toBeNull();
    expect(screen.queryByTestId('mv-run-abandon')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /取消剩余任务/ }));
    await waitFor(() => expect(control).toHaveBeenCalledWith('mv-p1', ov.runs[0].id, 'cancel'));
    expect(control).toHaveBeenCalledTimes(1);
  });

  it('tells a work frozen on a retired continuation strategy to start a new MV project', async () => {
    const onBackToProjects = vi.fn();
    const message = '该MV作品使用的旧版接续策略已停止支持。请新建MV项目，使用新版钉住续写能力重新开始制作。';
    vi.spyOn(mvApi, 'overview').mockResolvedValue(makeOverview({
      legacy_continuity: {
        retired_modes: ['tail_context'],
        segment_keys: ['seg-02'],
        message,
      },
    }));
    vi.spyOn(mvApi, 'listSharedLibrary').mockResolvedValue([]);

    render(<MVStudioApp projectId="mv-p1" onBackToProjects={onBackToProjects} onGoSetup={vi.fn()} />);

    const banner = await screen.findByTestId('mv-legacy-continuity');
    expect(banner.textContent).toContain(message);
    expect(banner.textContent).toContain('seg-02');
    expect(banner.textContent).toContain('tail_context');
    fireEvent.click(screen.getByRole('button', { name: '新建 MV 项目' }));
    expect(onBackToProjects).toHaveBeenCalledTimes(1);
  });

  it('shows no legacy notice for a work on the current strategies', async () => {
    vi.spyOn(mvApi, 'overview').mockResolvedValue(makeOverview());
    vi.spyOn(mvApi, 'listSharedLibrary').mockResolvedValue([]);
    render(<MVStudioApp projectId="mv-p1" onBackToProjects={vi.fn()} onGoSetup={vi.fn()} />);
    await screen.findByText('霓虹天台 MV');
    expect(screen.queryByTestId('mv-legacy-continuity')).toBeNull();
  });

  it('loads lyrics/singer suggestions, supports intra-line split & overlap, and adopts atomically while protecting locked segments', async () => {
    const base = makeOverview({
      audio_analysis: {
        capability_ready: true,
        current_input_sha256: 'e'.repeat(64),
        task: null,
        current_analysis: {
          id: 'an-enh-1',
          source_task_id: 'task-1',
          input_sha256: 'e'.repeat(64),
          schema_version: 'mv.music-analysis/1',
          status: 'READY',
          vocals_media_url: '/api/v1/mv/projects/mv-p1/analyses/an-enh-1/vocals',
          created_at: '2026-12-12T10:00:00Z',
          report: {
            audio_source: 'separated_vocals',
            lyrics_source_text: '夜风轻轻吹过\n星光落在肩头',
            lyrics_origin: 'forced_alignment',
            asr_draft_text: '夜风轻轻吹过 星光落在肩头',
            clusters: [
              {
                cluster_id: 'cluster-a',
                singer_id: 'singer-a',
                label: '歌手 A',
                window_count: 3,
                total_duration_s: 6.0,
                representative_clips: [
                  { window_id: 'w1', start_sample: 48000, end_sample: 144000, start_s: 1.0, end_s: 3.0 },
                ],
              },
              {
                cluster_id: 'cluster-b',
                singer_id: 'singer-b',
                label: '歌手 B',
                window_count: 2,
                total_duration_s: 4.0,
                representative_clips: [],
              },
            ],
            lyric_lines: [
              {
                line_id: 'line-1',
                text: '夜风轻轻吹过',
                start_sample: 48000,
                end_sample: 192000,
                origin: 'forced_alignment',
              },
            ],
            vocal_spans: [
              {
                span_id: 'vs-1',
                start_sample: 48000,
                end_sample: 192000,
                singer_ids: ['singer-a'],
                vocal_role: 'lead',
                origin: 'campplus_cluster',
              },
            ],
          },
        },
      },
    });
    // Lock seg-01 so adoption MUST protect its reference_bindings
    base.timeline!.segments[0].locked_by_user = true;
    base.timeline!.segments[0].reference_bindings = [];

    vi.spyOn(mvApi, 'overview').mockResolvedValue(base);
    vi.spyOn(mvApi, 'listSharedLibrary').mockResolvedValue([]);
    const saveSpy = vi.spyOn(mvApi, 'saveTimeline').mockResolvedValue({ revision_no: 2, overview: base });

    render(<MVStudioApp projectId="mv-p1" initialStage="timeline" onBackToProjects={vi.fn()} onGoSetup={vi.fn()} />);
    await screen.findByTestId('mv-lyrics-performance-panel');

    // New suggestions are already available: no extra load or manual lyric timing.
    expect(screen.queryByTestId('mv-load-analysis-suggestions')).toBeNull();
    expect(screen.getByText(/1\/1 句有时间建议/)).toBeVisible();
    expect(screen.getByRole('button', { name: '试听歌词第1句' })).toBeVisible();
    expect(screen.queryByLabelText(/第1句(起唱秒|结束秒)/)).toBeNull();
    expect(screen.queryByText(/延长拖音/)).toBeNull();
    expect(screen.getByTestId('mv-cluster-card-singer-b')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '给第1句配人物' }));
    expect(screen.queryByTestId('mv-cluster-card-singer-b')).toBeNull();
    expect(screen.getByText('第 1 句的人声')).toBeVisible();

    // Map cluster A -> Lead Singer (ref-1)
    const selectA = screen.getByLabelText('歌手 A对应画面角色') as HTMLSelectElement;
    fireEvent.change(selectA, { target: { value: 'asset:ref-1' } });
    // Reloading an existing draft preserves the cast for the same source.
    fireEvent.click(screen.getByTestId('mv-load-analysis-suggestions'));
    expect(selectA.value).toBe('asset:ref-1');

    // Split vocal span inside line (intra-line switch)
    fireEvent.click(screen.getByText(/调整谁在唱/));
    fireEvent.click(await screen.findByRole('button', { name: '拆分声部区间1' }));
    const splitButtons = screen.getAllByRole('button', { name: /拆分声部区间/ });
    expect(splitButtons.length).toBe(2);

    // Adopt once -> single atomic saveTimeline with music_performance & master sha, locked seg-01 untouched
    fireEvent.click(screen.getByTestId('mv-adopt-performance-btn'));
    await waitFor(() => expect(saveSpy).toHaveBeenCalledTimes(1));
    const [pid, payload] = saveSpy.mock.calls[0];
    expect(pid).toBe('mv-p1');
    expect(payload.expected_master_sha256).toBe('a'.repeat(64));
    expect(payload.music_performance?.singer_cast_map['singer-a'].target?.asset_id).toBe('ref-1');
    expect(payload.music_performance?.lyric_lines[0]).toMatchObject({
      start_sample: 48000, end_sample: 192000, origin: 'forced_alignment',
    });
    expect(payload.music_performance?.vocal_spans.length).toBe(2);
    expect(payload.segments[0].locked_by_user).toBe(true);
    expect(payload.segments[0].reference_bindings).toEqual([]);
  });

  it('keeps manual editing and production available when optional audio analysis fails or is uninstalled', async () => {
    const failed = makeOverview({
      audio_analysis: {
        capability_ready: false,
        current_input_sha256: 'f'.repeat(64),
        task: {
          id: 'task-fail',
          status: 'FAILED',
          input_sha256: 'f'.repeat(64),
          stage: 'SEPARATE',
          progress_message: '模型尚未安装',
          step_results: {},
          error_code: 'MV_AUDIO_CAPABILITY_MISSING',
          error_detail: 'models missing',
          analysis_id: null,
          created_at: '2026-12-12T10:00:00Z',
        },
        current_analysis: null,
      },
    });
    vi.spyOn(mvApi, 'overview').mockResolvedValue(failed);
    vi.spyOn(mvApi, 'listSharedLibrary').mockResolvedValue([]);

    render(<MVStudioApp projectId="mv-p1" initialStage="produce" onBackToProjects={vi.fn()} onGoSetup={vi.fn()} />);
    const shootBtn = (await screen.findByRole('button', { name: /全曲一键开拍/ })) as HTMLButtonElement;
    expect(shootBtn.disabled).toBe(false);
  });
});

describe('MV optional dance director', () => {
  it('keeps plain MV off and adopts only the checked proposal rows at the original revision', async () => {
    const ov = importedSong();
    const first = ov.timeline!.segments[0];
    vi.spyOn(mvApi, 'overview').mockResolvedValue(ov);
    vi.spyOn(mvApi, 'listSharedLibrary').mockResolvedValue([]);
    const run = vi.spyOn(mvApi, 'startRun');
    const propose = vi.spyOn(mvApi, 'proposeTimeline').mockResolvedValue({
      master_id: ov.master!.id, total_frames: ov.timeline!.total_frames, llm_used: false, source: 'local_rules',
      segments: [],
      dance_director: {
        expected_revision_no: ov.timeline!.revision_no, expected_master_sha256: ov.master!.sha256,
        rows: [{
          segment_key: first.segment_key, ordinal: first.ordinal, prompt_before: first.prompt_text,
          prompt_after: 'Grounded movement', prior_motion: null, singing_preserved: true,
          continuity_mode: first.continuity_mode, candidate_present: !!first.active_candidate_job_id,
          plan: { version: 'mv-dance-1', style: 'pop', intensity: 'moderate', formation: 'single', source: 'local',
            move: 'groove', entry_support: 'neutral', exit_support: 'right', accent_samples: [],
            input_start: first.start_sample, input_end: first.end_sample },
        }], skipped: [],
      },
    });
    const adopt = vi.spyOn(mvApi, 'applyDance').mockResolvedValue({
      timeline_revision_id: 'new-timeline', revision_no: 2,
      changed_segment_keys: [first.segment_key], preserved_segment_keys: [], overview: ov,
    });
    render(<MVStudioApp projectId="mv-p1" initialStage="timeline" onBackToProjects={vi.fn()} onGoSetup={vi.fn()} />);
    const title = await screen.findByText('舞蹈导演', { exact: true });
    expect(title.closest('details')).not.toHaveAttribute('open');
    expect(propose).not.toHaveBeenCalled();
    expect(adopt).not.toHaveBeenCalled();
    // jsdom does not simulate native summary animation.
    title.closest('details')!.open = true;
    fireEvent.click(screen.getByRole('button', { name: '预览选中段编舞' }));
    const preview = await screen.findByRole('region', { name: '编舞预览' });
    fireEvent.change(within(preview).getByRole('combobox', { name: '第 1 段动作' }), { target: { value: 'sweep' } });
    fireEvent.change(within(preview).getByRole('combobox', { name: '第 1 段模型' }),
      { target: { value: 'mv_dance_v1_groove' } });
    const accept = within(preview).getByRole('button', { name: '采用已勾选编舞' });
    fireEvent.click(within(preview).getByRole('checkbox', { name: /采用第 1 段/ }));
    expect(accept).toBeDisabled();
    fireEvent.click(within(preview).getByRole('checkbox', { name: /采用第 1 段/ }));
    fireEvent.click(accept);
    await waitFor(() => expect(adopt).toHaveBeenCalledTimes(1));
    const body = adopt.mock.calls[0][1];
    expect(body.expected_revision_no).toBe(ov.timeline!.revision_no);
    expect(body.expected_master_sha256).toBe(ov.master!.sha256);
    expect(body.changes).toEqual([expect.objectContaining({
      segment_key: first.segment_key, preset: 'mv_dance_v1_groove', plan: expect.objectContaining({ move: 'sweep' }),
    })]);
    expect(body).not.toHaveProperty('segments');
    expect(run).not.toHaveBeenCalled();
  });

  it('does not replace unsaved ordinary timeline work on prepare', async () => {
    vi.spyOn(mvApi, 'overview').mockResolvedValue(importedSong());
    vi.spyOn(mvApi, 'listSharedLibrary').mockResolvedValue([]);
    const propose = vi.spyOn(mvApi, 'proposeTimeline');
    render(<MVStudioApp projectId="mv-p1" initialStage="timeline" onBackToProjects={vi.fn()} onGoSetup={vi.fn()} />);
    (await screen.findByText('舞蹈导演',{ exact: true })).closest('details')!.open = true;
    fireEvent.change(screen.getByPlaceholderText(/中近景镜头/), { target: { value: '保留本稿。' } });
    expect(screen.getByRole('button', { name: '预览选中段编舞' })).toBeDisabled();
    expect(propose).not.toHaveBeenCalled();
    expect(screen.getByText(/还有未保存的段落编辑/)).toBeVisible();
  });

  it('selects only overlapping editable shots by time or the ordinary current shot, without changing the timeline', async () => {
    const ov = importedSong();
    const [first, second] = ov.timeline!.segments;
    const rate = ov.master!.sample_rate;
    ov.timeline!.music_performance = {
      schema_version: 'mv_music_performance_v1', master_sha256: ov.master!.sha256,
      sample_rate: rate, decoded_samples: ov.master!.decoded_samples,
      lyric_lines: [], singer_cast_map: {}, vocal_spans: [
        { span_id: 'confirmed-gap', start_sample: second.start_sample, end_sample: second.start_sample + rate,
          singer_ids: [], vocal_role: 'instrumental', user_overridden: true },
        { span_id: 'uncertain', start_sample: first.start_sample, end_sample: first.end_sample,
          singer_ids: [], vocal_role: 'instrumental', uncertainty_reason: '未确认' },
      ],
    };
    vi.spyOn(mvApi, 'overview').mockResolvedValue(ov);
    vi.spyOn(mvApi, 'listSharedLibrary').mockResolvedValue([]);
    const proposal = vi.spyOn(mvApi, 'proposeTimeline');
    const save = vi.spyOn(mvApi, 'saveTimeline');
    render(<MVStudioApp projectId="mv-p1" initialStage="timeline" onBackToProjects={vi.fn()} onGoSetup={vi.fn()} />);
    (await screen.findByText('舞蹈导演',{ exact: true })).closest('details')!.open = true;
    const group = within(screen.getByRole('group', { name: '给哪些片段编舞' }));
    const pick1 = group.getByRole('checkbox', { name: '第 1 段' });
    const pick2 = group.getByRole('checkbox', { name: '第 2 段' });
    fireEvent.click(group.getByRole('button', { name: '只选正在编辑的段' }));
    expect(pick1).toBeChecked();
    expect(pick2).not.toBeChecked();
    fireEvent.click(group.getByRole('button', { name: '选择已确认间奏所在段' }));
    expect(pick1).not.toBeChecked();
    expect(pick2).toBeChecked();
    fireEvent.click(group.getByRole('button', { name: '全选可编舞段' }));
    expect(pick1).toBeChecked();
    expect(pick2).toBeChecked();
    group.getByText('按歌曲时间选段').closest('details')!.open = true;
    fireEvent.change(group.getByRole('spinbutton', { name: '选段起点（秒）' }), { target: { value: second.start_sample / rate } });
    fireEvent.change(group.getByRole('spinbutton', { name: '选段终点（秒）' }), { target: { value: (second.start_sample + rate) / rate } });
    fireEvent.click(group.getByRole('button', { name: '选中时间范围内的段落' }));
    expect(pick1).not.toBeChecked();
    expect(pick2).toBeChecked();
    expect(proposal).not.toHaveBeenCalled();
    expect(save).not.toHaveBeenCalled();
  });
});
