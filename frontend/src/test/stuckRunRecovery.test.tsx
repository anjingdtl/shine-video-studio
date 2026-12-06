/** 中断拍摄的恢复入口（2026-11-21 用户报障）：
 *  顶栏「有任务待核对 · 去处理」必须直达卡住作品的视频生产页；⑥ 运行卡必须
 *  就地露出真实原因和可执行动作，把重拍定位到具体镜头。
 *  测试通过 stub 提供这些台账事实。
 */
import { render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import userEvent from '@testing-library/user-event';

import App from '../App';
import { StudioStub, SYSTEM_STATUS, baseProject, baseRoutes, gotoDirectorPage, jsonResponse, productionMode } from './studioStub';

let stub: StudioStub;

beforeEach(() => {
  stub = new StudioStub(baseRoutes(baseProject({ frozen_style_version_id: 'style-1' })));
});

afterEach(() => {
  stub.restore();
  vi.restoreAllMocks();
});

const RECONCILE_MODE = productionMode({
  mode: 'RECONCILE_REQUIRED', label: '有任务待核对', action: 'check_fix',
  code: 'LEASE_RECONCILE_REQUIRED', render_provider: 'comfyui', runtime_status: 'ACTIVE',
  detail: '有结果不确定的生成任务需要人工核对，系统不会自动重试或覆盖。',
  focus: { project_id: 'proj-1', run_id: 'run-1' },
});

function stubSystem() {
  stub.add({ method: 'GET', pattern: /\/api\/v1\/system\/status$/,
    respond: () => jsonResponse({ ...SYSTEM_STATUS, render_mode: 'comfyui', production_mode: RECONCILE_MODE }) });
}

function stuckJob(overrides: Record<string, unknown> = {}) {
  return {
    id: 'job-1', project_id: 'proj-1', shot_id: 'shot-1', shot_name: '镜头1', shot_revision: 1,
    status: 'NEEDS_REVIEW', state_version: 3, provider: 'comfyui', simulated: false,
    video_created: false, paused: false, stale: false,
    failure_code: 'COMFY_ACTIVATION_RECONCILIATION_REQUIRED',
    provider_job_id: 'prompt-1', semantic_retries: 0, max_semantic_retries: 2,
    style_version_id: 'style-1', generation_mode: 'Ref2VA', workflow_profile_id: null,
    compiled_prompt_sha256: null, artifact_id: null, last_qc_result: null, last_repair_plan: null,
    request: { reference_manifest: [] }, attempts: [], repairs: [],
    created_at: '2026-11-21T00:00:00Z', updated_at: '2026-11-21T00:00:00Z',
    ...overrides,
  };
}

function stubStuckRun(jobs: Array<Record<string, unknown>>, runOverrides: Record<string, unknown> = {}) {
  stub.add({ method: 'GET', pattern: /\/api\/v1\/projects\/proj-1\/jobs$/,
    respond: () => jsonResponse(jobs) });
  stub.add({ method: 'GET', pattern: /\/api\/v1\/production-runs\/run-1$/,
    respond: () => jsonResponse({
      id: 'run-1', project_id: 'proj-1', package_id: 'package-1', package_revision: 1,
      manifest_sha256: 'd'.repeat(64), scope_digest: 'c'.repeat(64), status: 'NEEDS_REVIEW',
      state_version: 7, control_reason: 'SERIES_SHOT_NEEDS_REVIEW', blocker_count: 1,
      scope: { episode_ids: ['ep-01'], all_episodes: true, shot_count: 2 },
      counters: {},
      progress: { required_episode_count: 1, delivered_episode_count: 0, producing_episode_count: 0,
        blocked_episode_count: 1, batch_count: 1, passed_batch_count: 0,
        delivered_seconds: 0, passed_shot_count: 1 },
      created_at: '2026-11-21T00:00:00Z', started_at: '2026-11-21T00:00:01Z',
      finished_at: null, last_progress_at: '2026-11-21T00:10:00Z', heartbeat_at: null,
      episodes: [{ id: 'ep-row-1', episode_id: 'ep-01', position: 1, title: '第1集',
        status: 'BLOCKED', shot_count: 2, shot_ids: ['shot-1', 'shot-2'],
        passed_shot_count: 1, batches: [] }],
      ...runOverrides,
    }) });
  stub.add({ method: 'GET', pattern: /\/api\/v1\/projects\/proj-1\/director\/overview/,
    respond: () => jsonResponse({
      project_id: 'proj-1', title: '雨夜钟表铺',
      plan: { version: 1, sha256: 'b'.repeat(64), status: 'CONFIRMED', episode_count: 1 },
      style: { version: 1, sha256: 'a'.repeat(64) },
      counts: { episode_count: 1, confirmed_episode_count: 1, shootable_episode_count: 0,
        delivered_episode_count: 0, shot_count: 2, passed_shot_count: 1 },
      episodes: [{
        episode_id: 'ep-01', order: 1, title: '第1集', planned_seconds: 12,
        state: 'SHOOTING', state_label: '拍摄中',
        storyboard: { section_count: 1, landed_section_count: 1, pending_sections: [],
          ledger_task_id: 'task-1', ledger_task_status: 'APPLIED', state_version: 1, blocker: null },
        shots: { landed_count: 2, confirmed_count: 2, confirmed: true, problems: [] },
        materials: { missing_count: 0, missing: [] },
        package: null,
        production: { run_id: 'run-1', status: 'NEEDS_REVIEW', shot_count: 2, passed_shot_count: 1 },
        delivery: null, next_action: { kind: 'WAIT', label: '等待核对' },
      }],
      next_action: null, package: null,
      run: { run_id: 'run-1', status: 'NEEDS_REVIEW', active: true, scope_episode_ids: ['ep-01'] },
      storyboard_task: null,
    }) });
}

describe('顶栏待核对入口', () => {
  it('「去处理」直达卡住作品的视频生产页，而不是基础配置', async () => {
    stubSystem();
    stubStuckRun([stuckJob()]);
    const user = userEvent.setup();
    render(<App />);

    await user.click(await screen.findByRole('button', { name: /去处理/ }));
    await waitFor(() => expect(window.location.hash).toBe('#d/run'));
    expect(await screen.findByText('运行等待人工核对')).toBeInTheDocument();
    expect(screen.queryByText('先把机器调好，再让 AI 开工。')).toBeNull();
  });
});

describe('⑥ 运行卡的人工决定面', () => {
  it('未知结果镜头先核对或放弃，确认放弃后才提供该镜的重拍动作', async () => {
    stubSystem();
    const jobs = [stuckJob()];
    stubStuckRun(jobs);
    let abandoned: string | null = null;
    stub.add({ method: 'POST', pattern: /\/api\/v1\/operator\/jobs\/job-1\/abandon$/,
      respond: () => {
        abandoned = 'job-1';
        jobs[0] = stuckJob({ status: 'FAILED', failure_code: 'USER_ABANDONED_UNRECONCILED' });
        return jsonResponse({ status: 'FAILED', resubmitted: false });
      } });
    vi.spyOn(window, 'confirm').mockReturnValue(true);

    const user = userEvent.setup();
    render(<App />);
    await gotoDirectorPage(user, /第 6 阶段：视频生产/);

    expect(await screen.findByText('拍摄停在等待你决定的镜头')).toBeInTheDocument();
    expect(screen.getByText(/「镜头1」结果未知/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '重拍「镜头1」' })).toBeNull();
    await user.click(screen.getByRole('button', { name: /放弃未知结果（保留产物，不重投）/ }));
    await waitFor(() => expect(abandoned).toBe('job-1'));

    await user.click(await screen.findByRole('button', { name: '重拍「镜头1」' }));
    await waitFor(() => expect(window.location.hash).toBe('#d/deliver'));
  });

  it('已放弃的镜头只指去重拍，不再重复放弃', async () => {
    stubSystem();
    stubStuckRun([stuckJob({ status: 'FAILED', failure_code: 'USER_ABANDONED_UNRECONCILED' })]);
    const user = userEvent.setup();
    render(<App />);
    await gotoDirectorPage(user, /第 6 阶段：视频生产/);

    expect(await screen.findByText(/「镜头1」已放弃未知结果/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /放弃未知结果/ })).toBeNull();
    expect(screen.getByRole('button', { name: '重拍「镜头1」' })).toBeInTheDocument();
  });

  it('范围外的待核对镜头不出现在本运行卡里', async () => {
    stubSystem();
    stubStuckRun([stuckJob({ shot_id: 'shot-other', shot_name: '别的镜头' })]);
    const user = userEvent.setup();
    render(<App />);
    await gotoDirectorPage(user, /第 6 阶段：视频生产/);

    expect(await screen.findByText('运行等待人工核对')).toBeInTheDocument();
    expect(screen.queryByText('拍摄停在等待你决定的镜头')).toBeNull();
  });

  it('点击继续未完成镜头仍停在 NEEDS_REVIEW 时展示服务端解释', async () => {
    stubSystem();
    stubStuckRun([stuckJob({ status: 'FAILED', failure_code: 'USER_ABANDONED_UNRECONCILED' })]);
    stub.add({ method: 'POST', pattern: /\/api\/v1\/production-runs\/run-1\/resume$/,
      respond: () => jsonResponse({
        id: 'run-1', status: 'NEEDS_REVIEW', state_version: 2,
        message: '第 1 镜上次结果已放弃。重拍这一镜，选用通过质检的新版本后再继续。',
      }, 202) });

    const user = userEvent.setup();
    render(<App />);
    await gotoDirectorPage(user, /第 6 阶段：视频生产/);

    await user.click(await screen.findByRole('button', { name: '继续未完成镜头' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('第 1 镜上次结果已放弃');
  });

  it('建任务前拒绝时显示具体镜头和上限，并在既有继续入口发送明确同意', async () => {
    stubStuckRun([], { blockers: [{
      episode_id: 'ep-01', location: '第 1 集第 2 镜「镜头2」', shot_id: 'shot-2', shot_position: 2,
      code: 'H3_REFERENCE_LIMIT', message: '原有 9 张参考图，接拍还会加上上一镜的末帧。这一镜共需 10 张参考图，H3 每镜最多支持 9 张参考图。',
      next_step: '点「切开这一镜并继续」会用现有参考素材独立开场，保留已通过的镜头。', cut_and_resume: true,
    }] });
    const resumeCalls: unknown[] = [];
    stub.add({ method: 'POST', pattern: /\/api\/v1\/production-runs\/run-1\/resume$/,
      respond: (_url, init) => {
        resumeCalls.push(JSON.parse(String(init?.body)));
        return jsonResponse({ id: 'run-1', status: 'RUNNING', state_version: 8 }, 202);
      } });
    const user = userEvent.setup();
    render(<App />);
    await gotoDirectorPage(user, /第 6 阶段：视频生产/);

    expect(await screen.findByText('拍摄已停，等待处理')).toBeInTheDocument();
    expect(screen.getByText('第 1 集第 2 镜「镜头2」')).toBeInTheDocument();
    expect(screen.getByText(/共需 10 张参考图/)).toBeInTheDocument();
    expect(screen.queryByText(/正在生成第/)).toBeNull();
    expect(resumeCalls).toEqual([]);
    await user.click(screen.getByRole('button', { name: '切开这一镜并继续' }));
    expect(resumeCalls).toEqual([{ cut_shot_id: 'shot-2', expected_state_version: 7 }]);
  });

  it('同一镜头已有更新一轮任务（如已通过）时，旧轮次已放弃记录不再重复弹窗', async () => {
    stubSystem();
    stubStuckRun([
      stuckJob({ id: 'job-old', status: 'FAILED', failure_code: 'USER_ABANDONED_UNRECONCILED', created_at: '2026-11-21T00:00:00Z' }),
      stuckJob({ id: 'job-new', status: 'PASSED', failure_code: null, created_at: '2026-11-21T00:10:00Z' }),
    ]);
    const user = userEvent.setup();
    render(<App />);
    await gotoDirectorPage(user, /第 6 阶段：视频生产/);

    expect(await screen.findByText('运行等待人工核对')).toBeInTheDocument();
    expect(screen.queryByText('拍摄停在等待你决定的镜头')).toBeNull();
  });

  it('规则包拒绝派发时以 required-action 展示规则 ID、违规字段、证据与整改建议', async () => {
    stubStuckRun([], {
      control_reason: 'BATCH_DISPATCH_REFUSED',
      blockers: [{
        episode_id: 'ep-01',
        location: '第 1 集第 1 镜「Shot 1」',
        shot_id: 'shot-1',
        shot_position: 1,
        code: 'H3_ENGLISH',
        message: '官方 H3 规则校验未通过：H3_ENGLISH（字段 compiled_prompt）：CJK found outside dialogue or quoted visible text: 雨巷暖灯下',
        next_step: '请把镜头画面描述改为英文（台词与引号内的可见文字可保留原文），修改后重新确认拍摄方案并重试。',
        violations: [{
          rule_id: 'H3_ENGLISH',
          affected_field: 'compiled_prompt',
          evidence: 'CJK found outside dialogue or quoted visible text: 雨巷暖灯下',
          remediation: 'Describe visuals in English; preserve spoken words and visible text in their original language.',
        }],
      }],
    });
    const user = userEvent.setup();
    render(<App />);
    await gotoDirectorPage(user, /第 6 阶段：视频生产/);

    expect(await screen.findByText('第 1 集第 1 镜「Shot 1」')).toBeInTheDocument();
    expect(screen.getAllByText(/雨巷暖灯下/).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/请把镜头画面描述改为英文/)).toBeInTheDocument();
    expect(screen.getByText(/错误编号 H3_ENGLISH/)).toBeInTheDocument();
    const list = document.querySelector('.required-action .rule-violation-list');
    expect(list).not.toBeNull();
    expect(list?.textContent).toContain('H3_ENGLISH');
    expect(list?.textContent).toContain('compiled_prompt');
    expect(list?.textContent).toContain('Describe visuals in English');
  });
});
