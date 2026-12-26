/* 分组接续（七阶分镜表）：组号只读服务端派生，按连续表演分组走「建议 → 预览 → 应用」同一套转换，
 * 开场图用途与冲突由服务端按实际图序裁决。后端的分组事实由 backend/tests/test_grouped_continuity_7stage.py
 * 固定；这里固定界面把它们如实暴露，并且没有冲突才写入。 */
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { EpisodeStoryboardPanel } from '../components/StreamlinePanels';
import { StudioStub, jsonResponse } from './studioStub';

let stub: StudioStub;
beforeEach(() => { stub = new StudioStub([]); });
afterEach(() => { stub.restore(); vi.restoreAllMocks(); });

const PROJECT = 'p1';
const STATE = {
  task_id: 'run-1', status: 'SUCCEEDED', state_version: 3,
  episodes: [{ episode_id: 'ep-01', order: 1, status: 'APPLIED', shot_ids: ['s1', 's2', 's3', 's4'],
    units: [{ index: 0, production_section_id: 'sec-1', state: 'APPLIED', shot_count: 4,
      material_notices: [], section_order: 1, section_title: '第1场' }] }],
};

function group(groupNo: number, groupIndex: number, isGroupStart: boolean) {
  return {
    shot_key: 'x', shot_code: String(groupIndex), group_no: groupNo, group_index: groupIndex,
    chain_length: 2, is_group_start: isGroupStart, reads_tail: !isGroupStart, saves_tail: isGroupStart,
    clean_independent: isGroupStart, source_kind: isGroupStart ? 'none' : 'latent_hold',
    source_summary: isGroupStart ? '独立原始参考' : '读取钉住尾段', input_summary: '服务端给的一句话',
  };
}

function shotRow(overrides: Record<string, unknown>) {
  return {
    shot_id: 's1', position: 1, name: '镜头 1', revision: 1, section_id: 'sec-1',
    story_beat: '老周把怀表贴近耳朵。', characters: ['老周'], dialogue: [],
    duration_target_s: 5, editorial_seconds: 5, h3_segment_count: 1, h3_generation_seconds: 5,
    internal_cuts: [], continuity_mode: 'cut', continuity_boundary_kind: 'independent',
    previous_shot_id: null, required_asset_ids: [], opening_placements: {},
    opening_guide_slot: null, opening_guide_blockers: [], bound_pictures: [],
    prompt: { status: 'compiled', reason: null, revision: null, mode: null, chars: null, frozen_at: null },
    ...overrides,
  };
}

const SHOTS = [
  shotRow({ shot_id: 's1', position: 1, continuity_group: group(1, 1, true) }),
  shotRow({ shot_id: 's2', position: 2, continuity_mode: 'last_frame', continuity_boundary_kind: 'continuous',
    previous_shot_id: 's1', continuity_group: group(1, 2, false) }),
  shotRow({ shot_id: 's3', position: 3, continuity_mode: 'cut', continuity_group: group(2, 1, true) }),
  shotRow({ shot_id: 's4', position: 4, continuity_mode: 'last_frame', continuity_boundary_kind: 'continuous',
    previous_shot_id: 's3', continuity_group: group(2, 2, false) }),
];

function stubEpisode(shots = SHOTS, confirmed = false) {
  stub.add({ method: 'GET', pattern: /projects\/p1\/director\/storyboard\/state$/,
    respond: () => jsonResponse(STATE) });
  stub.add({ method: 'GET', pattern: /projects\/p1\/director\/storyboard\/episodes\/ep-01\/shots$/,
    respond: () => jsonResponse({ episode_id: 'ep-01', shots, total_editorial_seconds: 20,
      shot_count: shots.length, boundary_revision: 'tok-1' }) });
  stub.add({ method: 'GET', pattern: /projects\/p1\/episode-plans$/, respond: () => jsonResponse(confirmed
    ? [{ version: 1, status: 'CONFIRMED', payload: { episodes: STATE.episodes } }] : []) });
}

const rowView = (mode: string, boundaryKind: string, groupNo: number, readsTail: boolean) => ({
  continuity_mode: mode, boundary_kind: boundaryKind, pre_roll_s: null, previous_shot_id: null,
  duration_target_s: 5, editorial_seconds: 5, opening_placements: {}, opening_guide_slot: null,
  opening_guide_blockers: [], group_no: groupNo, chain_length: 2, reads_tail: readsTail,
  saves_tail: !readsTail, input_summary: '', source_kind: '',
});

function stubGrouping(previewConflicts: unknown[] = []) {
  stub.add({ method: 'POST', pattern: /boundaries\/suggest$/,
    respond: () => jsonResponse({
      episode_id: 'ep-01', base_revision: 'tok-1', group_size: 2,
      proposals: [
        { shot_id: 's1', position: 1, name: '', current_mode: 'cut', current_boundary_kind: 'independent',
          boundary: 'unchanged', reason: '本集第一镜，保持独立起拍' },
        { shot_id: 's2', position: 2, name: '', current_mode: 'last_frame', current_boundary_kind: 'continuous',
          boundary: 'continue', reason: '组内续接前镜尾段' },
        { shot_id: 's3', position: 3, name: '', current_mode: 'cut', current_boundary_kind: 'independent',
          boundary: 'independent', reason: '每 2 镜一组：从本镜独立起拍，断开累积续写' },
        { shot_id: 's4', position: 4, name: '', current_mode: 'last_frame', current_boundary_kind: 'continuous',
          boundary: 'continue', reason: '组内续接前镜尾段' },
      ],
    }) });
  stub.add({ method: 'POST', pattern: /boundaries\/preview$/,
    respond: () => jsonResponse({
      ok: previewConflicts.length === 0, episode_id: 'ep-01', base_revision: 'tok-1',
      current_base_revision: 'tok-1', base_revision_stale: false, applied: false, already_applied: false,
      applied_count: 1, unchanged_count: 3, needs_refreeze: false, invalidated_job_ids: [],
      conflicts: previewConflicts,
      items: [
        { shot_id: 's1', position: 1, name: '', boundary: 'unchanged', reason: '', changed: false,
          revision: 1, invalidated_job_ids: [], before: rowView('cut', 'independent', 1, false),
          after: rowView('cut', 'independent', 1, false), prompt_frozen_before: false },
        { shot_id: 's3', position: 3, name: '', boundary: 'independent',
          reason: '每 2 镜一组：从本镜独立起拍，断开累积续写', changed: true, revision: 1,
          invalidated_job_ids: [], before: rowView('last_frame', 'continuous', 1, true),
          after: rowView('cut', 'independent', 2, false), prompt_frozen_before: false },
      ],
      groups_after: [],
    }) });
  stub.add({ method: 'POST', pattern: /boundaries\/apply$/,
    respond: () => jsonResponse({
      ok: true, episode_id: 'ep-01', base_revision: 'tok-1', current_base_revision: 'tok-2',
      applied: true, already_applied: false, idempotent_replay: false, applied_count: 1,
      unchanged_count: 3, needs_refreeze: false, invalidated_job_ids: [], conflicts: [], items: [],
    }) });
}

describe('分组接续 · 七阶分镜表', () => {
  it('组号与组内位置只读服务端派生的事实', async () => {
    stubEpisode();
    render(<EpisodeStoryboardPanel projectId={PROJECT} />);
    expect(await screen.findByText('第 1 组 · 组首 · 独立起拍')).toBeInTheDocument();
    expect(screen.getByText('第 1 组 · 第 2 镜')).toBeInTheDocument();
    expect(screen.getByText('第 2 组 · 组首 · 独立起拍')).toBeInTheDocument();
    expect(screen.getByText('第 2 组 · 第 2 镜')).toBeInTheDocument();
    // 后面没有镜来续写的末镜不保存尾段，组号这句话里也就没有「存尾段」。
    expect(screen.queryByText(/存尾段/)).toBeNull();
    expect(screen.getByRole('combobox', { name: '第 2 镜 衔接' })).toHaveValue('continue');
    expect(screen.getByRole('combobox', { name: '第 4 镜 衔接' })).toHaveValue('continue');
  });

  it('按连续表演分组：先预览，没有冲突才应用，并带回同一个边界令牌', async () => {
    stubEpisode();
    stubGrouping();
    render(<EpisodeStoryboardPanel projectId={PROJECT} />);
    await userEvent.setup().click(await screen.findByRole('button', { name: '按连续表演分组' }));
    const dialog = await screen.findByRole('dialog', { name: '分组边界预览' });
    expect(await within(dialog).findByText(/将修改 1 镜边界/)).toBeInTheDocument();
    expect(within(dialog).getByTestId('storyboard-boundary-row-3')).toHaveTextContent('续接前镜（钉住续写）');
    expect(within(dialog).getByTestId('storyboard-boundary-row-3')).toHaveTextContent('独立起拍');
    // 预览阶段只是读：还没有写入。
    expect(stub.callsOf('POST', /boundaries\/apply$/)).toHaveLength(0);
    expect(stub.callsOf('POST', /boundaries\/preview$/)[0].body).toMatchObject({ base_revision: 'tok-1' });
    await userEvent.setup().click(within(dialog).getByRole('button', { name: '应用分组（修改 1 镜）' }));
    await waitFor(() => expect(stub.callsOf('POST', /boundaries\/apply$/)).toHaveLength(1));
    const applied = stub.callsOf('POST', /boundaries\/apply$/)[0].body as {
      base_revision: string; changes: Array<{ shot_id: string; boundary: string }>;
    };
    expect(applied.base_revision).toBe('tok-1');
    expect(applied.changes.map((c) => [c.shot_id, c.boundary])).toEqual([
      ['s1', 'unchanged'], ['s2', 'continue'], ['s3', 'independent'], ['s4', 'continue'],
    ]);
  });

  it('预览里有冲突时整批不能应用', async () => {
    stubEpisode();
    stubGrouping([{ shot_id: 's3', position: 3, code: 'GUIDE_CONFLICTS_WITH_TAIL_HOLD',
      message: '第 0 帧引导与钉住续写互斥：请将本镜边界改为独立起拍，或将该图改回普通参考。' }]);
    render(<EpisodeStoryboardPanel projectId={PROJECT} />);
    await userEvent.setup().click(await screen.findByRole('button', { name: '按连续表演分组' }));
    expect(await screen.findByText(/第 3 镜：第 0 帧引导与钉住续写互斥/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '应用分组（修改 1 镜）' })).toBeDisabled();
    expect(stub.callsOf('POST', /boundaries\/apply$/)).toHaveLength(0);
  });

  it('开场图面板按图设置用途；续接镜里被压住的引导图如实说明并可由用户选一边', async () => {
    stubEpisode([shotRow({
      shot_id: 's1', position: 1, continuity_mode: 'last_frame', continuity_boundary_kind: 'continuous',
      previous_shot_id: 's0', continuity_group: group(1, 2, false),
      opening_placements: { 'pic-open': 'guide_frame_0' }, opening_guide_slot: null,
      opening_guide_blockers: [{ code: 'GUIDE_CONFLICTS_WITH_TAIL_HOLD',
        message: '第 0 帧引导与钉住续写互斥：请将本镜边界改为独立起拍，或将该图改回普通参考。',
        options: ['independent', 'use_reference'], slots: [2] }],
      bound_pictures: [
        { asset_id: 'pic-subject', slot: 1, label: '<Subject 1>', filename: '老周.png', role: 'CHAR_A',
          frame_role: null, opening_placement: 'reference' },
        { asset_id: 'pic-open', slot: 2, label: '<Picture 2>', filename: '开场机位.png', role: null,
          frame_role: null, opening_placement: 'guide_frame_0' },
      ],
    })]);
    stub.add({ method: 'PATCH', pattern: /projects\/p1\/director\/storyboard\/shots\/s1$/,
      respond: () => jsonResponse({ shot_id: 's1', revision: 2, changed: true }) });
    render(<EpisodeStoryboardPanel projectId={PROJECT} />);
    expect(await screen.findByText('开场图引导未生效')).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole('button', { name: '开场图' }));
    const panel = await screen.findByRole('group', { name: '第 1 镜 开场图' });
    const picture = within(panel).getByAltText('开场机位.png');
    expect(picture.getAttribute('src')).toMatch(/\/assets\/pic-open\/media$/);
    expect(picture.style.objectFit).toBe('cover');
    expect(picture.style.aspectRatio).toBe('1344 / 768');
    expect(within(panel).getByText('第 0 帧引导与钉住续写互斥：请将本镜边界改为独立起拍，或将该图改回普通参考。'))
      .toBeInTheDocument();
    expect(within(panel).getByRole('combobox', { name: '<Picture 2> 开场用途' })).toHaveValue('guide_frame_0');
    expect(within(panel).getByRole('combobox', { name: '<Subject 1> 开场用途' })).toHaveValue('reference');
    await userEvent.setup().click(within(panel).getByRole('button', { name: '改回普通参考' }));
    await waitFor(() => expect(stub.callsOf('PATCH', /storyboard\/shots\/s1$/)).toHaveLength(1));
    expect(stub.callsOf('PATCH', /storyboard\/shots\/s1$/)[0].body)
      .toMatchObject({ expected_revision: 1, opening_placements: { 'pic-open': 'reference' } });
  });

  it('已确认分集仍能通过原镜头表修订衔接和开场图', async () => {
    stubEpisode([shotRow({ bound_pictures: [
      { asset_id: 'pic-a', slot: 1, label: '机位', opening_placement: 'reference' },
    ] }), SHOTS[1]], true);
    render(<EpisodeStoryboardPanel projectId={PROJECT} />);
    await screen.findByText(/修改衔接或开场图用途会创建镜头新修订/);
    const user = userEvent.setup();
    const dock = document.querySelector<HTMLDetailsElement>('details.episode-dock')!;
    if (!dock.open) await user.click(dock.querySelector('summary')!);
    expect(screen.getByRole('combobox', { name: '第 2 镜 衔接' })).toBeEnabled();
    await user.click(screen.getAllByRole('button', { name: '开场图' })[0]);
    expect(await screen.findByRole('combobox', { name: '机位 开场用途' })).toBeEnabled();
  });

  it('把一张图设为第 0 帧引导时，同镜其余引导图一次改回普通参考', async () => {
    stubEpisode([shotRow({
      shot_id: 's1', position: 1, continuity_group: group(1, 1, true),
      opening_placements: { 'pic-a': 'guide_frame_0' },
      bound_pictures: [
        { asset_id: 'pic-a', slot: 1, label: '<Picture 1>', filename: '机位甲.png', role: null,
          frame_role: null, opening_placement: 'guide_frame_0' },
        { asset_id: 'pic-b', slot: 2, label: '<Picture 2>', filename: '机位乙.png', role: null,
          frame_role: null, opening_placement: 'reference' },
      ],
    })]);
    stub.add({ method: 'PATCH', pattern: /projects\/p1\/director\/storyboard\/shots\/s1$/,
      respond: () => jsonResponse({ shot_id: 's1', revision: 2, changed: true, opening_guide_slot: 2,
        opening_guide_blockers: [] }) });
    render(<EpisodeStoryboardPanel projectId={PROJECT} />);
    await userEvent.setup().click(await screen.findByRole('button', { name: '开场图' }));
    await userEvent.setup().selectOptions(
      await screen.findByRole('combobox', { name: '<Picture 2> 开场用途' }), 'guide_frame_0');
    await waitFor(() => expect(stub.callsOf('PATCH', /storyboard\/shots\/s1$/)).toHaveLength(1));
    expect(stub.callsOf('PATCH', /storyboard\/shots\/s1$/)[0].body).toMatchObject({
      expected_revision: 1, opening_placements: { 'pic-a': 'reference', 'pic-b': 'guide_frame_0' },
    });
  });
});
