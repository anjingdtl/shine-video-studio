import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import ShotPanel from '../components/ShotPanel';

describe('ShotPanel prompt compile rule validation preview', () => {
  it('renders rule_validation violations and next_step in required-action when preview fails rules', () => {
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
          compiled_prompt: 'detailed_description:\n雨巷暖灯下撑伞前行',
          sections: { detailed_description: '雨巷暖灯下撑伞前行' },
          prompt_sha256: 'b'.repeat(64),
          compiler_version: '2.1.0',
          rule_version: 'h3-prompt-writing@d21241f0a4b3',
          labels: {},
          warnings: ['官方 H3 规则校验未通过：H3_ENGLISH（字段 compiled_prompt）'],
          rule_validation: {
            rulepack_id: 'minimax-h3-official-v1',
            rulepack_hash: 'c'.repeat(64),
            rulepack_locked: false,
            passed: false,
            violations: [
              {
                rule_id: 'H3_ENGLISH',
                affected_field: 'compiled_prompt',
                evidence: 'CJK found outside dialogue or quoted visible text: 雨巷暖灯下撑伞前行',
                remediation: 'Describe visuals in English; preserve spoken words and visible text in their original language.',
              },
            ],
            next_step: '请把镜头画面描述改为英文（台词与引号内的可见文字可保留原文），修改后重新确认拍摄方案并重试。',
          },
          reference_manifest: [],
          style_version_id: 'style-1',
          style_hash: 'a'.repeat(64),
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

    expect(screen.getByText('规则预检提示（共 1 项）')).toBeInTheDocument();
    expect(screen.getAllByText(/雨巷暖灯下撑伞前行/).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/请把镜头画面描述改为英文/)).toBeInTheDocument();
    const list = document.querySelector('.required-action .rule-violation-list');
    expect(list?.textContent).toContain('H3_ENGLISH');
    expect(list?.textContent).toContain('compiled_prompt');
  });
});
