import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { ShotPromptModal } from '../components/ShotEditors';
import type { MotionLoraResolution } from '../api';
import type { M4Overview, M4ProductionState } from '../manual4/api/client';
import { ScheduleProduceStagePage } from '../manual4/pages/ScheduleProduceStagePage';
import { MotionLoraPresetPanel } from '../shared/MotionLoraPresetPanel';
import { StudioStub, jsonResponse } from './studioStub';

afterEach(() => { cleanup(); vi.restoreAllMocks(); localStorage.clear(); });

const resolution: MotionLoraResolution = {
  preset: 'crash_zoom', resolved_preset: 'crash_zoom', fallback_reason: null,
  motion_loras: [{ lora_id: 'zoom', lora_name: 'Crash_Zoom_MinimaxH3_v1.safetensors', sha256: 'a'.repeat(64),
    strength_model: 1, trigger_word: '', intent: 'crash_zoom' }],
};
const presets = ['orbit_360', 'crash_zoom', 'dutch_angle', 'combat_melee', 'combat_weapon', 'motion_repair'].map((id) => ({
  ...resolution, id, display_name: `预设 ${id}`, status: id === 'crash_zoom' ? 'READY' : 'NATIVE_FALLBACK',
  visibility_checked: true,
  loras: [{ lora_id: id, stem: `weight_${id}`, strength_model: 1, ready: id === 'crash_zoom', download_managed: false }],
}));
const presetRoute = { method: 'GET', pattern: /\/loras\?base_model=h3$/, respond: () => jsonResponse({ motion_presets: presets }) };

it('共享卡片显示六组只读状态与本地导入标签，选择立即回传且缺件仍可选', async () => {
  const stub = new StudioStub([presetRoute]);
  const changed = vi.fn();
  try {
    render(<><MotionLoraPresetPanel /><MotionLoraPresetPanel onChange={changed} /></>);
    const cards = screen.getByRole('region', { name: 'H3 专用 Motion LoRA 预设' });
    expect(await within(cards).findAllByRole('article')).toHaveLength(6);
    expect(within(cards).getByRole('link', { name: '前往基础配置' })).toHaveAttribute('href', '#setup');
    expect(within(cards).getByText('已就绪')).toBeInTheDocument();
    const select = screen.getByLabelText('Motion LoRA');
    expect(within(select).getAllByRole('option')).toHaveLength(8);
    expect(within(select).getByRole('option', { name: '预设 motion_repair' })).toBeEnabled();
    expect(within(select).getByRole('option', { name: '预设 dutch_angle' })).toBeEnabled();
    fireEvent.change(select, { target: { value: 'dutch_angle' } });
    expect(changed).toHaveBeenCalledTimes(1);
    expect(changed).toHaveBeenCalledWith('dutch_angle');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(stub.callsOf('GET', /base_model=h3/)).toHaveLength(1);
  } finally { stub.restore(); }
});

it('七阶单镜直接保存预设，并保留正在编辑的人工提示词', async () => {
  const view = { shot_id: 's1', shot_revision: 1, duration_target_s: 5, characters: [], dialogue: [],
    has_bindings: true, mode: 'Ref2VA', motion_lora_preset: 'auto', prompt: 'Original prompt',
    prompt_sha256: 'a', sections: {}, labels: {}, warnings: [], compiler_version: 'v1', frozen: null };
  const stub = new StudioStub([
    presetRoute,
    { method: 'GET', pattern: /shots\/s1\/prompt$/, respond: () => jsonResponse(view) },
    { method: 'PUT', pattern: /shots\/s1\/generation-mode$/, respond: () => jsonResponse({
      ...view, motion_lora_preset: 'crash_zoom', motion_lora_resolution: resolution,
    }) },
  ]);
  try {
    render(<ShotPromptModal projectId="p1" shot={{ shot_id: 's1', name: '第一镜', revision: 1, duration_target_s: 5 }} onClose={() => {}} />);
    const select = await screen.findByLabelText('Motion LoRA');
    await screen.findByRole('option', { name: '预设 crash_zoom' });
    const text = await screen.findByDisplayValue('Original prompt');
    fireEvent.change(text, { target: { value: 'Unsaved manual text' } });
    fireEvent.change(select, { target: { value: 'crash_zoom' } });
    await waitFor(() => expect(stub.callsOf('PUT', /generation-mode$/)[0]?.body).toEqual({ motion_lora_preset: 'crash_zoom' }));
    expect(text).toHaveValue('Unsaved manual text');
    expect(await screen.findByText('Motion LoRA · crash_zoom')).toBeInTheDocument();
  } finally { stub.restore(); }
});

it('四阶单镜沿原入口保存，运行态读取冻结 Motion LoRA 而非当前默认值', async () => {
  let active = false;
  const state = (): M4ProductionState => {
    const job = { id: 'j1', shot_id: 's1', status: 'RUNNING', attempts: [], execution: {
      generation_mode: 'Ref2VA', variant_id: 'ref', accelerator_id: 'pdd8',
      motion_lora_preset: 'crash_zoom', motion_lora_resolution: resolution,
    } };
    return { confirmed_revision: { id: 'r1', revision: 1 },
      episodes: [{ id: 'e1', episode_code: 'ep01', title: '湖边', planned_total_seconds: 5,
        shots: [{ id: 's1', shot_code: 'ep01-s01', revision: 1, target_seconds: 5, summary: '湖面空镜',
          dialogue: [], aspect_ratio: '16:9', continuity_mode: 'cut', reference_manifest: [],
          generation_mode_override: 'auto', resolved_generation_mode: 'Ref2VA', motion_lora_preset: 'none',
          frozen_prompt: null, draft_prompt: null, active_prompt: null, prompt_valid_for_run: true,
          latest_job: active ? job : null }] }],
      runs: active ? [{ id: 'run1', status: 'RUNNING', jobs: [job], config: { variant_id: 'ref', accelerator_id: 'pdd8' } }] : [],
      options: { variants: [{ variant_id: 'ref', label: 'Ref2VA', verified: true }], accelerators: [], frames: [] },
      readiness: {},
    } as unknown as M4ProductionState;
  };
  const stub = new StudioStub([
    presetRoute,
    { method: 'GET', pattern: /production\/state$/, respond: () => jsonResponse(state()) },
    { method: 'PUT', pattern: /shots\/s1\/render-options$/, respond: () => { active = true; return jsonResponse({ shot_id: 's1', state: state() }); } },
  ]);
  try {
    render(<ScheduleProduceStagePage overview={{ project: { id: 'p1' }, gpu: { busy: false } } as M4Overview}
      onRefresh={async () => {}} onNextStage={() => {}} />);
    const select = await screen.findByLabelText('ep01-s01 Motion LoRA');
    await within(select).findByRole('option', { name: '预设 crash_zoom' });
    fireEvent.change(select, { target: { value: 'crash_zoom' } });
    await waitFor(() => expect(stub.callsOf('PUT', /render-options$/)[0]?.body).toEqual({ motion_lora_preset: 'crash_zoom' }));
    expect(await screen.findByText('Motion LoRA · crash_zoom')).toBeInTheDocument();
    expect(select).toHaveValue('crash_zoom');
    expect(select).toBeDisabled();
  } finally { stub.restore(); }
});
