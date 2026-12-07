import { cleanup, render, screen } from '@testing-library/react';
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
