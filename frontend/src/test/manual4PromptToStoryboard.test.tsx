import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { M4Overview } from '../manual4/api/client';
import { StoryboardStagePage } from '../manual4/pages/StoryboardStagePage';
import { StudioStub, jsonResponse } from './studioStub';

let activeStub: StudioStub | null = null;

afterEach(() => {
  activeStub?.restore();
  activeStub = null;
  cleanup();
  vi.unstubAllGlobals();
  window.localStorage.clear();
});

function makeOverview(): M4Overview {
  return {
    project: {
      id: 'p-m4-prompts',
      title: '提示词直导前端测试',
      description: '',
      language: 'Chinese',
      max_shot_seconds: 15,
      workflow_kind: 'manual4',
      created_at: '2026-12-01T00:00:00Z',
    },
    readiness: {
      project_id: 'p-m4-prompts',
      workflow_kind: 'manual4',
      next_stage: 'storyboard',
      all_done: false,
      can_confirm_storyboard: false,
      can_start_production: false,
      can_assemble_delivery: false,
      summary: {},
      stages: [
        { key: 'storyboard', title: '① 人工分镜书', done: false, status: 'active', blocker_count: 1, blockers: [], facts: {} },
      ],
    },
    worker_online: true,
    gpu: { busy: false, active_leases: [], reconcile_required: [] },
    recent_events: [],
  };
}

describe('Manual4 阶段① 提示词直导逆向解析分镜与自动预填', () => {
  it('切换提示词直导提交 import_mode=prompts，展示时间轴推导标黄、只读原文折叠、±2s 漂移提示与确认默认预填', async () => {
    const user = userEvent.setup();
    let capturedFormData: FormData | null = null;
    let capturedConfirmBody: Record<string, unknown> | null = null;
    let confirmCalls = 0;
    let currentDraftRevision = 1;

    const importedDraft = {
      revision_id: 'rev-1',
      revision: 1,
      status: 'DRAFT',
      source_sha256: 'a'.repeat(64),
      summary_sha256: 'b'.repeat(64),
      max_shot_seconds: 15,
      confirmed_at: null,
      payload: {
        import_mode: 'prompts' as const,
        extractor: 'deterministic',
        ambiguities: [
          {
            code: 'M4_DURATION_INFERRED_FROM_TIMELINE',
            severity: 'warning',
            episode_code: 'ep01',
            shot_code: 'ep01-s01',
            message: '镜头 ep01-s01 未标注头部总秒数，已按正文时间轴最大尾秒自动填入 8.5s，请核对确认。',
          },
        ],
        episodes: [
          {
            episode_no: 1,
            episode_code: 'ep01',
            title: '第 1 集',
            target_total_seconds: null,
            shots: [
              {
                episode_code: 'ep01',
                shot_no: 1,
                shot_code: 'ep01-s01',
                target_seconds: 8.5,
                summary: '雨夜窄巷林晚回头',
                dialogue: [{ speaker: '林晚', text: '你来了？' }],
                requested_assets: [{ family: 'character' as const, name: '林晚', variant: '' }],
                source_prompt_text: '[0-4s] 雨夜窄巷。\n[4-8.5s] <Subject 1> 回头说：<d>你来了？</d>',
                source_prompt_parsed_seconds: 8.5,
                source_prompt_duration_source: 'timeline' as const,
                source_prompt_verbatim_verified: true,
              },
              {
                episode_code: 'ep01',
                shot_no: 2,
                shot_code: 'ep01-s02',
                target_seconds: 6,
                summary: '路灯下停步',
                dialogue: [],
                requested_assets: [{ family: 'character' as const, name: '林晚', variant: '' }],
                source_prompt_text: '<Subject 1> stops beneath the warm lantern.',
                source_prompt_parsed_seconds: 6,
                source_prompt_duration_source: 'header' as const,
                source_prompt_verbatim_verified: true,
              },
            ],
          },
        ],
      },
    };

    activeStub = new StudioStub([
      {
        method: 'GET',
        pattern: /storyboard\/draft$/,
        respond: () =>
          jsonResponse({
            project_id: 'p-m4-prompts',
            max_shot_seconds: 15,
            draft: {
              revision_id: null,
              revision: 0,
              status: 'EMPTY',
              source_sha256: '',
              summary_sha256: '',
              max_shot_seconds: 15,
              payload: { episodes: [], ambiguities: [], extractor: 'manual' },
              confirmed_at: null,
            },
            confirmed: null,
            source_documents: [],
            confirmed_episodes: [],
            confirmed_shots: [],
          }),
      },
      {
        method: 'GET',
        pattern: /llm-options$/,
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
        pattern: /storyboard\/import$/,
        respond: (_url, init) => {
          if (init?.body instanceof FormData) {
            capturedFormData = init.body;
          }
          return jsonResponse({ document: { id: 'doc-1' }, draft: importedDraft }, 201);
        },
      },
      {
        method: 'PUT',
        pattern: /storyboard\/draft$/,
        respond: (_url, init) => {
          const parsed = JSON.parse(String(init?.body ?? '{}'));
          if (parsed.expected_revision !== currentDraftRevision) {
            return jsonResponse({ detail: { message: '分镜草稿已在别处更新' } }, 409);
          }
          currentDraftRevision = 2;
          return jsonResponse({
            draft: {
              ...importedDraft,
              revision: 2,
              payload: parsed.payload,
            },
          });
        },
      },
      {
        method: 'POST',
        pattern: /storyboard\/confirm$/,
        respond: (_url, init) => {
          capturedConfirmBody = JSON.parse(String(init?.body ?? '{}'));
          confirmCalls += 1;
          if (confirmCalls === 1) {
            return jsonResponse({ detail: {
              code: 'M4_EPISODE_DURATION_DEVIATION',
              message: '请确认以实际镜头时长之和为准',
            } }, 409);
          }
          return jsonResponse({
            confirmed: { ...importedDraft, revision: 2, status: 'CONFIRMED' },
            invalidated_prompts: [],
            prefilled_prompts: ['ep01-s01'],
            prefill_skipped: [{ shot_code: 'ep01-s02', reason: 'existing_prompt_preserved' }],
            requirements_count: 1,
          });
        },
      },
    ]);

    const onMessage = vi.fn();
    render(
      <StoryboardStagePage
        overview={makeOverview()}
        onRefresh={async () => {}}
        onNextStage={() => {}}
        onMessage={onMessage}
      />,
    );

    // Wait for llm-options to load, then switch to 提示词直导
    const promptModeBtn = await screen.findByRole('button', { name: '提示词直导（逆向建分镜）' });
    await user.click(promptModeBtn);
    expect(promptModeBtn).toHaveAttribute('aria-pressed', 'true');

    // Auto-checked auxiliary LLM with remote consent gate active
    const llmCheckbox = screen.getByLabelText(/启用辅助模型抽取角色\/场景\/道具/);
    expect(llmCheckbox).toBeChecked();
    const consentCheckbox = await screen.findByLabelText(/确认允许将提示词文本发送至远程 LLM 接口/);
    const parseBtn = screen.getByRole('button', { name: '解析粘贴文本' });

    const pasteBox = screen.getByRole('textbox', { name: '粘贴整份提示词文本' });
    fireEvent.change(pasteBox, { target: { value: 'ep01-s01\n[0-4s] 雨夜窄巷。\n[4-8.5s] 回头。' } });
    expect(parseBtn).toBeDisabled();

    await user.click(consentCheckbox);
    expect(parseBtn).toBeEnabled();
    await user.click(parseBtn);

    await waitFor(() => expect(capturedFormData).not.toBeNull());
    expect(capturedFormData!.get('import_mode')).toBe('prompts');
    expect(capturedFormData!.get('use_llm')).toBe('true');
    expect(capturedFormData!.get('remote_consent')).toBe('true');

    // Timeline-inferred duration yellow badge is displayed for shot 1
    expect(await screen.findByText('时间轴尾秒推导，请核对')).toBeVisible();
    expect(screen.getAllByText('原文逐字保真')).toHaveLength(2);

    // Expand read-only source prompt preview for shot 1
    const toggleBtns = screen.getAllByRole('button', { name: '查看原文提示词（只读）' });
    await user.click(toggleBtns[0]);
    const pre = screen.getByLabelText('原文提示词 ep01-s01');
    expect(pre).toHaveTextContent('[4-8.5s] <Subject 1> 回头说：<d>你来了？</d>');

    // Edit shot 2 duration from 6 -> 10 (drift > 2s) shows inline warning
    const dur2 = screen.getByRole('spinbutton', { name: '时长 ep01-s02' });
    fireEvent.change(dur2, { target: { value: '10' } });
    expect(screen.getByText(/与原提示词秒数（6s）偏差超 ±2s/)).toBeVisible();

    // Confirm prefill checkbox is rendered & checked by default
    const prefillCheckbox = screen.getByLabelText(/确认后自动将原文提示词预填至 ③ 阶段草稿/);
    expect(prefillCheckbox).toBeChecked();

    await user.click(screen.getByRole('button', { name: '确认并冻结分镜计划' }));

    expect(await screen.findByText(/请确认以实际镜头时长之和为准/)).toBeVisible();
    expect(screen.getByText('草稿第 2 版')).toBeVisible();
    await user.click(screen.getByLabelText(/如有分集总时长偏差/));
    await user.click(screen.getByRole('button', { name: '确认并冻结分镜计划' }));

    await waitFor(() => expect(capturedConfirmBody).not.toBeNull());
    expect(capturedConfirmBody).toMatchObject({
      expected_revision: 2,
      expected_summary_sha256: importedDraft.summary_sha256,
      prefill_prompt_drafts: true,
    });
    expect(await screen.findByText(/已自动预填 1 镜提示词草稿（跳过 1 镜已有内容）/)).toBeVisible();
    expect(confirmCalls).toBe(2);
    expect(onMessage).toHaveBeenCalledWith(
      expect.stringContaining('已自动预填 1 镜提示词草稿（跳过 1 镜已有内容）'),
      'success',
    );
  });
});
