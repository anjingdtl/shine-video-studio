import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { M4Overview, M4ProductionState } from '../manual4/api/client';
import { ScheduleProduceStagePage } from '../manual4/pages/ScheduleProduceStagePage';
import { StudioStub, jsonResponse } from './studioStub';

let activeStub: StudioStub | null = null;

afterEach(() => {
  activeStub?.restore();
  activeStub = null;
  cleanup();
  vi.unstubAllGlobals();
  window.localStorage.clear();
});

function makeBaseState(): M4ProductionState {
  return {
    confirmed_revision: { id: 'sb-1', revision: 1 },
    episodes: [
      {
        id: 'ep-1',
        episode_no: 1,
        episode_code: 'ep01',
        title: '雨夜重逢',
        planned_total_seconds: 14,
        shots: [
          {
            id: 'shot-1',
            episode_id: 'ep-1',
            shot_no: 1,
            shot_code: 'ep01-s01',
            revision: 1,
            target_seconds: 6,
            summary: '雨夜窄巷',
            dialogue: [],
            aspect_ratio: '16:9',
            continuity_mode: 'cut',
            reference_manifest: [],
            frozen_prompt: null,
            draft_prompt: null,
            active_prompt: null,
            prompt_valid_for_run: false,
            prompt_invalid_reason: 'M4_PROMPT_NOT_FROZEN',
            latest_job: null,
          },
          {
            id: 'shot-2',
            episode_id: 'ep-1',
            shot_no: 2,
            shot_code: 'ep01-s02',
            revision: 1,
            target_seconds: 8,
            summary: '走近路灯',
            dialogue: [],
            aspect_ratio: '16:9',
            continuity_mode: 'cut',
            reference_manifest: [],
            frozen_prompt: null,
            draft_prompt: null,
            active_prompt: null,
            prompt_valid_for_run: false,
            prompt_invalid_reason: 'M4_PROMPT_NOT_FROZEN',
            latest_job: null,
          },
        ],
      },
    ],
    runs: [],
    options: { variants: [], accelerators: [], frames: [] },
    readiness: {} as M4Overview['readiness'],
  };
}

describe('Manual4 整份提示词批量导入与 ±2s 阻断', () => {
  it('解析预览对超 ±2s 镜标红禁选，手动改词解除冲突后一键填入草稿', async () => {
    const user = userEvent.setup();
    let currentState = makeBaseState();

    activeStub = new StudioStub([
      {
        method: 'GET',
        pattern: /manual4\/projects\/p1\/production\/state$/,
        respond: () => jsonResponse(currentState),
      },
      {
        method: 'GET',
        pattern: /manual4\/projects\/p1\/llm-options$/,
        respond: () =>
          jsonResponse([
            {
              id: 'llm-remote',
              name: 'DeepSeek',
              provider: 'openai_compatible',
              model: 'deepseek-chat',
              base_url: 'https://api.deepseek.com',
              is_local: false,
            },
          ]),
      },
      {
        method: 'POST',
        pattern: /manual4\/projects\/p1\/prompts\/bulk-parse$/,
        respond: () =>
          jsonResponse({
            source_filename: 'pasted_prompts.txt',
            segments: [
              {
                segment_index: 0,
                matched_shot_id: 'shot-1',
                matched_shot_code: 'ep01-s01',
                match_mode: 'shot_code',
                planned_seconds: 6,
                parsed_seconds: 6,
                duration_check: {
                  status: 'exact',
                  delta_seconds: 0,
                  blocking: false,
                  code: null,
                  message: '提示词时长 6s 与预订时长 6s 一致。',
                },
                prompt_text: 'detailed_description:\nShot 1 original prompt',
                existing_prompt_status: null,
                will_overwrite_existing: false,
                verbatim_verified: true,
                h3_warnings: [],
              },
              {
                segment_index: 1,
                matched_shot_id: 'shot-2',
                matched_shot_code: 'ep01-s02',
                match_mode: 'shot_code',
                planned_seconds: 8,
                parsed_seconds: 12,
                duration_check: {
                  status: 'mismatch',
                  delta_seconds: 4,
                  blocking: true,
                  code: 'M4_PROMPT_DURATION_MISMATCH',
                  message: '设置与提示词不符：提示词标注 12s 与预订时长 8s 不符（偏差 +4s，超过 ±2s），请回 ① 人工分镜调整该镜时长，或手动修改本镜提示词。',
                },
                prompt_text: 'detailed_description:\nShot 2 too long 12s prompt',
                existing_prompt_status: null,
                will_overwrite_existing: false,
                verbatim_verified: true,
                h3_warnings: [],
              },
            ],
            summary: {
              extractor: 'deterministic',
              total_segments: 2,
              matched_count: 2,
              unmatched_count: 0,
              mismatch_count: 1,
              missing_shot_codes: [],
            },
          }),
      },
      {
        method: 'POST',
        pattern: /manual4\/projects\/p1\/prompts\/bulk-apply$/,
        respond: (_url, init) => {
          const body = JSON.parse(String(init?.body ?? '{}')) as {
            items: Array<{ shot_id: string; prompt_text: string }>;
          };
          const nextState = makeBaseState();
          for (const item of body.items) {
            const sh = nextState.episodes[0].shots.find((s) => s.id === item.shot_id);
            if (sh) {
              const rev = {
                id: `draft-${sh.id}`,
                shot_id: sh.id,
                revision: 1,
                status: 'DRAFT',
                prompt_text: item.prompt_text,
                prompt_sha256: 'a'.repeat(64),
                shot_revision: 1,
                target_seconds: sh.target_seconds,
                generation_mode: 'Ref2VA',
                reference_manifest: [],
                reference_manifest_sha256: 'b'.repeat(64),
                warnings: [],
                frozen_by: null,
                frozen_at: null,
                invalidated_reason: null,
                updated_at: '',
              };
              sh.draft_prompt = rev;
              if (sh.id === 'shot-1') {
                sh.frozen_prompt = { ...rev, id: 'previous-freeze', status: 'FROZEN', prompt_text: '上一个冻结版' };
                sh.active_prompt = sh.frozen_prompt;
                sh.prompt_valid_for_run = true;
              } else {
                sh.active_prompt = rev;
              }
            }
          }
          currentState = nextState;
          return jsonResponse({
            applied_shot_ids: body.items.map((i) => i.shot_id),
            blocked: [],
            skipped: [],
            errors: [],
            state: currentState,
          });
        },
      },
    ]);

    const onGoToStoryboard = vi.fn();
    const page = (
      <ScheduleProduceStagePage
        overview={{ project: { id: 'p1' }, worker_online: true, gpu: { busy: false } } as unknown as M4Overview}
        onRefresh={async () => {}}
        onNextStage={() => {}}
        onGoToStoryboard={onGoToStoryboard}
      />
    );
    const view = render(page);

    const openBtn = await screen.findByRole('button', { name: '整份提示词导入' });
    await user.click(openBtn);

    const dialog = await screen.findByRole('dialog', { name: '整份提示词批量导入' });
    const pasteBox = within(dialog).getByLabelText('粘贴整份提示词文本');
    await user.type(pasteBox, 'ep01-s01 (6s)\nShot 1\nep01-s02 (12s)\nShot 2');

    // Verify remote LLM consent gate in modal
    await user.click(within(dialog).getByLabelText(/启用 LLM 辅助切段/));
    const parseBtn = within(dialog).getByRole('button', { name: '开始解析并预览' });
    expect(parseBtn).toBeDisabled();
    await user.click(within(dialog).getByLabelText(/我同意将提示词文本发送至该远端模型/));
    expect(parseBtn).toBeEnabled();

    await user.click(parseBtn);

    // Step 2 preview: segment 1 checked, segment 2 mismatch disabled & blocked
    const cb1 = await within(dialog).findByLabelText('选择导入第 1 段');
    const cb2 = within(dialog).getByLabelText('选择导入第 2 段');
    expect(cb1).toBeChecked();
    expect(cb2).toBeDisabled();
    expect(cb2).not.toBeChecked();
    expect(within(dialog).getByText(/超 ±2s 冲突 1 镜/)).toBeInTheDocument();
    expect(within(dialog).getByText(/设置与提示词不符：提示词标注 12s 与预订时长 8s 不符/)).toBeInTheDocument();

    const seg2Textarea = within(dialog).getByLabelText('第 2 段提示词内容');
    const originalPrompt = 'detailed_description:\nShot 2 too long 12s prompt';
    const adjustedPrompt = 'detailed_description:\nShot 2 adjusted to 8s';
    const markEditedButton = () => within(dialog).getByRole('button', { name: '标记已手动修改提示词' });
    expect(markEditedButton()).toBeDisabled();
    expect(within(dialog).getByText('请先修改下方提示词后再解除冲突')).toBeInTheDocument();
    fireEvent.change(seg2Textarea, { target: { value: originalPrompt.replace('Shot 2', 'Shot  2') } });
    expect(markEditedButton()).toBeDisabled();

    await user.clear(seg2Textarea);
    expect(markEditedButton()).toBeDisabled();
    await user.type(seg2Textarea, adjustedPrompt);
    expect(markEditedButton()).toBeEnabled();
    await user.click(markEditedButton());

    await waitFor(() => {
      expect(cb2).toBeEnabled();
      expect(cb2).toBeChecked();
    });

    fireEvent.change(seg2Textarea, { target: { value: originalPrompt } });
    expect(cb2).toBeDisabled();
    expect(markEditedButton()).toBeDisabled();
    fireEvent.change(seg2Textarea, { target: { value: adjustedPrompt } });
    await user.click(markEditedButton());

    const target = within(dialog).getByLabelText('第 2 段目标镜头');
    const duplicateWarning = '目标镜头重复，提交时仅保留首条';
    const duplicateSummary = '已选项中有 1 段重复绑定，提交时每个镜头仅保留首条。';
    await user.selectOptions(target, 'shot-1');
    expect(cb2.closest('.m4-bulk-row')).toHaveClass('is-duplicate');
    expect(within(dialog).getByText(duplicateWarning)).toBeInTheDocument();
    expect(within(dialog).getByText(duplicateSummary)).toBeInTheDocument();
    await user.click(cb2);
    expect(within(dialog).queryByText(duplicateWarning)).not.toBeInTheDocument();
    expect(within(dialog).queryByText(duplicateSummary)).not.toBeInTheDocument();
    await user.selectOptions(target, 'shot-2');

    const applyBtn = within(dialog).getByRole('button', { name: '确认填入已选镜头草稿（2 镜）' });
    await user.click(applyBtn);

    await waitFor(() => expect(activeStub?.callsOf('POST', /prompts\/bulk-apply$/)).toHaveLength(1));
    expect(activeStub.callsOf('POST', /prompts\/bulk-apply$/)[0].body).toMatchObject({
      items: [
        { shot_id: 'shot-1', prompt_text: 'detailed_description:\nShot 1 original prompt', parsed_seconds: 6 },
        { shot_id: 'shot-2', prompt_text: adjustedPrompt, parsed_seconds: null },
      ],
    });

    // Main page draft textareas are populated and batch-freeze updates to 2 shots
    await waitFor(() => {
      expect(screen.queryByRole('dialog', { name: '整份提示词批量导入' })).toBeNull();
    });
    const mainTextareas = screen.getAllByPlaceholderText(/填写这一镜提交给 MiniMax-H3/);
    expect(mainTextareas[0]).toHaveValue('detailed_description:\nShot 1 original prompt');
    expect(mainTextareas[1]).toHaveValue(adjustedPrompt);
    expect(screen.getByRole('button', { name: /批量冻结已输入提示词（2 镜）/ })).toBeEnabled();

    view.unmount();
    render(page);
    await waitFor(() => {
      expect(screen.getAllByPlaceholderText(/填写这一镜提交给 MiniMax-H3/)[0])
        .toHaveValue('detailed_description:\nShot 1 original prompt');
    });
    expect(screen.getByRole('button', { name: /批量冻结已输入提示词（2 镜）/ })).toBeEnabled();
  });
});
