import { beforeEach, expect, it, vi } from 'vitest';

/** 「确认入库」只有一条链：技术检查 → 一次性授权 → 人工晋升。
 *
 *  素材库详情和图片工坊的结果卡调用的是同一个 `reviewAndPromoteVersion`。
 *  这里只替换最底层的请求函数，对真实实现验证三步的顺序与每一步的前提，
 *  这样无论从哪个页面点进来，都不会少一道检查或多一个后门。 */

const requestMock = vi.hoisted(() => vi.fn());

vi.mock('../api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api')>()),
  api: requestMock,
}));

import { getSetupCapabilities, reviewAndPromoteVersion } from '../asset-center/api';

type Call = [method: string, path: string, body: unknown];

let calls: Call[] = [];

function respond(statusAfterQc: string) {
  requestMock.mockImplementation(async (path: string, init?: RequestInit) => {
    calls.push([init?.method ?? 'GET', path, init?.body ? JSON.parse(String(init.body)) : null]);
    if (path.endsWith('/qc')) return { id: 'v1', status: statusAfterQc };
    if (path.endsWith('/grant')) return { grant_id: 'grant-1', snapshot: 'snapshot-1' };
    if (path.endsWith('/promote')) return { id: 'v1', status: 'PROMOTED' };
    throw new Error(`unexpected request: ${path}`);
  });
}

const base = '/asset-center/versions/v1';

beforeEach(() => {
  calls = [];
  requestMock.mockReset();
});

it('还没检查的候选：先检查，通过后授权，再人工晋升', async () => {
  respond('READY_FOR_REVIEW');
  const version = await reviewAndPromoteVersion({ id: 'v1', status: 'CANDIDATE' });
  expect(version).toEqual({ id: 'v1', status: 'PROMOTED' });
  expect(calls).toEqual([
    ['POST', `${base}/qc`, {}],
    ['POST', `${base}/grant`, {}],
    ['POST', `${base}/promote`, {
      grant_id: 'grant-1', snapshot: 'snapshot-1', evidence: expect.stringContaining('确认晋升为全局正式版本'),
    }],
  ]);
});

it('技术检查未通过的版本先复检，而不是直接拒绝或直接放行', async () => {
  respond('READY_FOR_REVIEW');
  await reviewAndPromoteVersion({ id: 'v1', status: 'QC_FAILED' });
  expect(calls.map(([method, path]) => [method, path])).toEqual([
    ['POST', `${base}/qc`], ['POST', `${base}/grant`], ['POST', `${base}/promote`],
  ]);
});

it('已经通过检查的候选不重复检查', async () => {
  respond('READY_FOR_REVIEW');
  await reviewAndPromoteVersion({ id: 'v1', status: 'READY_FOR_REVIEW' });
  expect(calls.map(([method, path]) => [method, path])).toEqual([
    ['POST', `${base}/grant`], ['POST', `${base}/promote`],
  ]);
});

it('复检仍然不通过就到此为止：不授权，也不晋升', async () => {
  respond('QC_FAILED');
  await expect(reviewAndPromoteVersion({ id: 'v1', status: 'CANDIDATE' })).rejects.toThrow('该版本状态为QC_FAILED，不能晋升。');
  expect(calls.map(([method, path]) => [method, path])).toEqual([['POST', `${base}/qc`]]);
});

it('已晋升的版本不会被再晋升一次', async () => {
  respond('READY_FOR_REVIEW');
  await expect(reviewAndPromoteVersion({ id: 'v1', status: 'PROMOTED' })).rejects.toThrow('该版本状态为PROMOTED，不能晋升。');
  expect(calls).toEqual([]);
});

it('素材中心的环境结论读的是基础配置页同一个端点，且原样返回每张能力卡', async () => {
  // 实测教训：`/setup/environment` 是主机环境探测报告，它的 capabilities 是空的；
  // 能力卡的结论只在 `/setup/summary` 里。读错端点会让环境行永远停在「读取中」，
  // 而组件测试里自己假设形状的 mock 拦不住，所以在这里钉住真实端点与真实取值路径。
  const image = { key: 'image', label: '素材出图（Qwen-Image 2.1）', state: 'READY', optional: false,
    summary: '出图环境已准备好，尚需生成一次验证样片。',
    next_step: { code: 'TRIAL_NOT_RUN', label: '生成一次验证样片', action: 'TRIAL' } };
  const moss = { key: 'moss_krea2', label: 'MOSS + Krea 2 电影质感出图', state: 'MISSING', optional: true, summary: null, next_step: null };
  requestMock.mockImplementation(async (path: string) => {
    calls.push(['GET', path, null]);
    if (path !== '/setup/summary') throw new Error(`unexpected request: ${path}`);
    return { snapshot_version: 1, capabilities: { h3: { key: 'h3' }, image, moss_krea2: moss }, verdict: { mode: 'x' } };
  });
  const capabilities = await getSetupCapabilities();
  expect(calls.map(([, path]) => path)).toEqual(['/setup/summary']);
  expect(capabilities.image).toEqual(image);
  expect(capabilities.moss_krea2).toEqual(moss);
});
