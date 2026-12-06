import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { ShotInspection } from '../api';
import ShotPanel from '../components/ShotPanel';
import { ShotSpatialPromptInspector } from '../components/ShotSpatialPromptInspector';

const SAMPLE_INSPECTION: ShotInspection = {
  spatial: {
    non_proportional: true,
    scale: 'open valley battlefield',
    landmarks: ['northern ridge', 'river crossing'],
    regions: [
      { id: 'south_slope', description: 'Southern allied slope' },
      { id: 'north_ridge', description: 'Northern enemy ridge' },
    ],
    formations: [
      {
        id: 'allied_vanguard',
        label: 'Allied Vanguard',
        region_id: 'south_slope',
        facing: 'facing north',
        extent: '',
        contact: 'unengaged',
        gaps: [
          { target: 'enemy_host', band: 'far', note: 'across the wide river' },
          { target: 'river_crossing', band: 'unknown', note: 'mist obscures gap' },
        ],
      },
      {
        id: 'enemy_host',
        label: 'Enemy Host',
        region_id: 'north_ridge',
        facing: 'facing south',
        extent: '',
        contact: 'unengaged',
        gaps: [],
      },
    ],
    actors: [
      {
        character: 'General Lin',
        region_id: 'south_slope',
        formation_id: 'allied_vanguard',
        position: 'command rock',
        posture: 'standing',
        facing: 'facing north',
        prop_state: null,
        visible_in_opening: true,
        visible_in_shot: true,
        gaze_target: '',
        zone: 'left_third',
        screen_facing: 'right',
      },
      {
        character: 'Enemy Commander',
        region_id: 'north_ridge',
        formation_id: 'enemy_host',
        position: 'ridge banner',
        posture: 'mounted',
        facing: 'facing south',
        prop_state: null,
        visible_in_opening: false,
        visible_in_shot: false,
        gaze_target: '',
        zone: '',
        screen_facing: '',
      },
    ],
    movements: [
      {
        subject: 'General Lin',
        start_s: 2,
        end_s: 5,
        from_position: 'command rock',
        to_position: 'slope edge',
        posture: 'walking',
        facing: 'facing north',
        prop_state: null,
        movement: 'steps two paces toward the ridge',
      },
    ],
    camera_intent: {
      shot_size: 'medium close',
      camera_setup: 'single_closeup',
      move: 'slow_push_in',
      focus_subject: 'General Lin',
    },
    sub_shots: [
      { index: 1, start_s: 0, visible_subjects: ['General Lin'], explicit_empty: false, inherited_legacy: false },
      { index: 2, start_s: 5.5, visible_subjects: [], explicit_empty: true, inherited_legacy: false },
    ],
  },
  visibility: {
    visible_subjects: ['General Lin'],
    offscreen_speakers: ['Scout Chen'],
    narrator_present: false,
  },
  prompt_inspector: {
    compiler_version: 'shine-h3-compiler/2.21.0',
    prompt_sha256: '1'.repeat(64),
    manifest_sha256: '2'.repeat(64),
    char_count: 420,
    estimated_tokens: 105,
    sections: {
      subject_definitions: '<Subject 1>: General Lin (match face, hairstyle, age and outfit when visible).',
      detailed_description: 'General Lin steps toward the slope edge while Scout Chen calls from off-screen.',
    },
    references: [
      {
        label: '<Subject 1>',
        asset_id: 'asset-gen',
        use_as: 'subject',
        role: 'General Lin',
        asset_role: 'character',
        entity_id: 'General Lin',
        sha256: 'a'.repeat(64),
        purpose: '身份参考（仅在入画时保持外观，不要求每帧出现）',
      },
    ],
    hard_facts: [
      { source_field: 'spec.blocking.placements / internal_cuts.characters', label: '本镜可见人物', value: 'General Lin' },
    ],
    soft_suggestions: [
      { source_field: 'spec.camera.shot_size', label: '景别', value: 'medium close' },
    ],
    omitted_facts: [
      { source_field: 'spec.world.formations', reason: '远距离敌方阵营保留在画外世界事实，不写入本镜画面描述。' },
    ],
  },
};

describe('ShotSpatialPromptInspector (M3)', () => {
  it('renders non-proportional spatial schematic, honest unknown band, visibility, movements and read-only Prompt Inspector', () => {
    const { container } = render(<ShotSpatialPromptInspector inspection={SAMPLE_INSPECTION} defaultOpen />);

    // Strictly read-only: no inputs, textareas, selects or editable buttons inside the inspector.
    expect(container.querySelector('.shot-inspector-root')?.getAttribute('data-readonly')).toBe('true');
    expect(container.querySelectorAll('input, textarea, select, button')).toHaveLength(0);

    // Non-proportional badge & SVG aria label
    expect(screen.getByText('只读 · 非比例示意')).toBeInTheDocument();
    expect(screen.getByRole('img', { name: '俯视空间示意（非比例示意）' })).toBeInTheDocument();

    // Visibility separation: visible vs offscreen speaker vs explicit empty post-cut
    expect(screen.getByText('当前可见：General Lin')).toBeInTheDocument();
    expect(screen.getAllByText('画外说话：Scout Chen').length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/明确空画面 \[\]/)).toBeInTheDocument();

    // Distance bands including honest unknown
    expect(screen.getByText(/far（远距）/)).toBeInTheDocument();
    expect(screen.getByText(/unknown（未声明）/)).toBeInTheDocument();

    // Movement derived strictly from blocking.state_changes
    expect(screen.getByText(/command rock → slope edge/)).toBeInTheDocument();

    // Prompt Inspector metadata, compiler version, hashes, hard/soft/omitted facts, references
    expect(screen.getAllByText('shine-h3-compiler/2.21.0').length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(`${'1'.repeat(16)}…`)).toBeInTheDocument();
    expect(screen.getByText(`${'2'.repeat(16)}…`)).toBeInTheDocument();
    expect(screen.getByText(/身份参考（仅在入画时保持外观，不要求每帧出现）/)).toBeInTheDocument();
    expect(screen.getByText(/远距离敌方阵营保留在画外世界事实/)).toBeInTheDocument();
  });

  it('mounts read-only inside ShotPanel prompt preview without affecting existing compile preview', () => {
    render(
      <ShotPanel
        assets={[]}
        shots={[]}
        currentStyle={{
          id: 'style-1',
          project_id: 'proj-1',
          version: 1,
          sha256: 'a'.repeat(64),
          snapshot: {
            film_type: 'live_action',
            photography_language: 'cinematic',
            shot_blocking: 'balanced',
            color_palette: 'amber',
            lighting_tone: 'warm',
            lens_texture: '35mm',
            editing_rhythm: 'measured',
            sound_performance: 'ambient',
          },
          approved_by: 'local-user',
          approval_note: '',
          frozen_at: '2026-12-06T00:00:00Z',
        }}
        preview={{
          shot_id: 'shot-1',
          shot_revision: 1,
          mode: 'Ref2VA',
          compiled_prompt: 'detailed_description:\nGeneral Lin steps forward.',
          sections: { detailed_description: 'General Lin steps forward.' },
          prompt_sha256: '1'.repeat(64),
          compiler_version: 'shine-h3-compiler/2.21.0',
          rule_version: 'h3-prompt-writing@d21241f0a4b3',
          labels: { '<Subject 1>': 'asset-gen' },
          warnings: [],
          reference_manifest: [],
          style_version_id: 'style-1',
          style_hash: 'a'.repeat(64),
          inspection: SAMPLE_INSPECTION,
        }}
        busy={false}
        onCreate={vi.fn()}
        onSaveBindings={vi.fn()}
        onAdoptStyle={vi.fn()}
        onPreview={vi.fn()}
        onQueue={vi.fn()}
        setPreview={vi.fn()}
      />,
    );

    expect(screen.getByText('俯视空间示意')).toBeInTheDocument();
    expect(screen.getByText('H3 提示词检查器（Prompt Inspector）')).toBeInTheDocument();
  });
});
