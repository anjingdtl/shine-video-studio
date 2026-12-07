import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import { ScheduleProduceStagePage } from '../manual4/pages/ScheduleProduceStagePage';
import type { M4Overview, M4ProductionState } from '../manual4/api/client';
import { StudioStub, jsonResponse } from './studioStub';

afterEach(() => { cleanup(); localStorage.clear(); });

it('全局明确区分两族权重，运行中的单镜只显示冻结快照里的模式与实际权重', async () => {
  const job = { id: 'j1', shot_id: 's1', status: 'RUNNING', attempts: [],
    execution: { generation_mode: 'I2VA', variant_id: 'frozen-fl2va', accelerator_id: 'frozen-turbo8' } };
  const state = {
    confirmed_revision: { id: 'r1', revision: 1 },
    episodes: [{ id: 'e1', episode_code: 'ep01', title: '湖边', planned_total_seconds: 5,
      shots: [{ id: 's1', shot_code: 'ep01-s01', revision: 1, target_seconds: 5, summary: '湖面空镜',
        dialogue: [], aspect_ratio: '16:9', continuity_mode: 'cut', reference_manifest: [],
        generation_mode_override: 'auto', resolved_generation_mode: 'Ref2VA',
        frozen_prompt: null, draft_prompt: null, active_prompt: null, prompt_valid_for_run: true,
        latest_job: job }] }],
    runs: [{ id: 'run1', status: 'RUNNING', jobs: [job],
      config: { variant_id: 'frozen-ref2va', accelerator_id: 'native20' } }],
    options: { variants: [{ variant_id: 'frozen-ref2va', label: 'Ref2VA', verified: true }],
      accelerators: [], frames: [],
      fl2va: { variant_id: 'server-fl2va', default_accelerator_id: 'server-turbo8' } },
    readiness: {},
  } as unknown as M4ProductionState;
  localStorage.setItem('shine.m4.scheduleConfig.p1', JSON.stringify({ variantId: 'unsaved-ref2va' }));
  const stub = new StudioStub([{ method: 'GET', pattern: /production\/state$/, respond: () => jsonResponse(state) }]);
  try {
    render(<ScheduleProduceStagePage overview={{ project: { id: 'p1' }, gpu: { busy: true } } as M4Overview}
      onRefresh={async () => {}} onNextStage={() => {}} />);
    expect(await screen.findByText('本次执行：I2VA · frozen-fl2va · frozen-turbo8')).toBeInTheDocument();
    expect(screen.getByLabelText('Ref2VA 权重')).toHaveValue('frozen-ref2va');
    expect(screen.getByLabelText('Ref2VA 权重')).toBeDisabled();
    expect(screen.getByLabelText('ep01-s01 生成模式')).toHaveValue('I2VA');
    expect(screen.getByLabelText('ep01-s01 生成模式')).toBeDisabled();
    expect(screen.getByLabelText('H3 模式与权重对应关系')).toHaveTextContent('server-fl2va · server-turbo8');
  } finally { stub.restore(); }
});

it('FL2VA 镜头展示并可手动切换后一镜首帧尾帧衔接', async () => {
  let savedPayload: Record<string, unknown> | null = null;
  const makeState = (tailMode: 'auto' | 'next_first_frame' | 'off') => ({
    confirmed_revision: { id: 'r1', revision: 1 },
    episodes: [{ id: 'e2', episode_code: 'ep02', title: '异化', planned_total_seconds: 16,
      shots: [{ id: 's6', shot_code: 'ep02-s06', revision: 4, target_seconds: 8, summary: '白光异化',
        dialogue: [], aspect_ratio: '16:9', continuity_mode: 'last_frame', tail_continuity_mode: tailMode,
        next_first_frame_source: { has_next_shot: true, available: true, shot_id: 's7', shot_code: 'ep02-s07', job_id: 'j7' },
        reference_manifest: [], generation_mode_override: 'FL2VA', resolved_generation_mode: 'FL2VA',
        mode_resolution: {
          mode: 'FL2VA', source: 'explicit', reason_code: 'USER_SELECTED_FL2VA',
          reason: '用户手动指定 FL2VA 模式（尾帧自动接续后一镜 ep02-s07 首帧）。',
          uses_continuity_first_frame: true, uses_continuity_last_frame: tailMode !== 'off',
        },
        frozen_prompt: null, draft_prompt: null, active_prompt: null, prompt_valid_for_run: true,
        latest_job: null }] }],
    runs: [],
    options: { variants: [{ variant_id: 'v-ref', label: 'Ref2VA', verified: true }], accelerators: [], frames: [] },
    readiness: {},
  }) as unknown as M4ProductionState;

  const stub = new StudioStub([
    { method: 'GET', pattern: /production\/state$/, respond: () => jsonResponse(makeState('auto')) },
    {
      method: 'PUT',
      pattern: /shots\/s6\/render-options$/,
      respond: (_url, init) => {
        savedPayload = JSON.parse(String(init?.body || '{}')) as Record<string, unknown>;
        return jsonResponse({ shot_id: 's6', state: makeState((savedPayload?.tail_continuity_mode as 'next_first_frame') || 'auto') });
      },
    },
  ]);
  try {
    render(<ScheduleProduceStagePage overview={{ project: { id: 'p1' }, gpu: { busy: false } } as M4Overview}
      onRefresh={async () => {}} onNextStage={() => {}} />);
    const tailSelect = await screen.findByLabelText('ep02-s06 尾帧衔接');
    expect(tailSelect).toHaveValue('auto');
    expect(screen.getByText('FL2VA 帧源：首帧 = 上一镜尾帧 · 尾帧 = 后一镜 ep02-s07 首帧')).toBeInTheDocument();
    fireEvent.change(tailSelect, { target: { value: 'next_first_frame' } });
    await waitFor(() => expect(savedPayload).toEqual({ tail_continuity_mode: 'next_first_frame' }));
    expect(screen.getByLabelText('ep02-s06 尾帧衔接')).toHaveValue('next_first_frame');
  } finally { stub.restore(); }
});
