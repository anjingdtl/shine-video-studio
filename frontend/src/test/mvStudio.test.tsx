import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { MVStudioApp } from '../mv/MVStudioApp';
import { mvApi, type MVOverview } from '../mv/api';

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
    summary: {
      has_master: true,
      references_count: 1,
      segments_count: 2,
      completed_segments: 2,
      deliveries_count: 0,
      active_run_status: null,
      next_stage: 'deliver',
      all_done: false,
    },
    capabilities: {
      audio_lock_modes: ['latent_mask', 'add_guide', 'none'],
      performance_modes: ['singing', 'dance', 'narrative', 'plate'],
      continuity_modes: ['independent', 'last_frame', 'video_context'],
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

describe('MVStudioApp (UI-01)', () => {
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

    // Switch to ④ deliver and assemble high-fidelity stream_copy master
    fireEvent.click(screen.getAllByRole('button', { name: /成片与交付/ })[0]);
    fireEvent.click(screen.getByRole('button', { name: /合成并导出高保真 MV 成片/ }));
    await waitFor(() => expect(deliverSpy).toHaveBeenCalledWith('mv-p1', expect.objectContaining({ delivery_profile: 'stream_copy' })));
  });
});
