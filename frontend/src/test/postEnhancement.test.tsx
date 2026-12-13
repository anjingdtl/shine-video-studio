import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';

import { PostEnhancementPanel } from '../shared/PostEnhancementPanel';

const base = '/api/v1/platform/projects/p/post-enhancement-orders';
const source = { projectId: 'p', deliveryId: 'edit', sha256: 'a'.repeat(64), originalUrl: '/original' };
const order = {
  id: 'hq', video: { width: 928, height: 544 }, completed: 1, total: 3,
  geometry: { profile: 'qhd_fit', delivery_width: 2456, delivery_height: 1440,
    native_model_width: 1856, native_model_height: 1088, final_fit: 'up' },
};
const toggle = '后期高清化 · 保留原版';

function setup(orders: unknown[] = [], available = true) {
  const posts: Array<[string, unknown]> = [];
  const fetcher = vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') {
      expect(new Headers(init.headers).get('X-Shine-Local-Action')).toBe('1');
      posts.push([url, JSON.parse(String(init.body))]);
      return Response.json({ ...order, status: 'PENDING' });
    }
    expect(url).toBe(base + '?source_delivery_id=edit');
    return Response.json({ orders, available });
  });
  vi.stubGlobal('fetch', fetcher);
  return { fetcher, posts, user: userEvent.setup() };
}

afterEach(() => { vi.unstubAllGlobals(); });

it.each(['director7', 'manual4', 'mv'] as const)('uses the same derivative endpoint for %s', async mode => {
  const { user, fetcher, posts } = setup();
  render(<PostEnhancementPanel {...source} mode={mode} accepted={mode !== 'mv'} />);
  expect(fetcher).not.toHaveBeenCalled();
  await user.click(screen.getByText(toggle));
  await user.selectOptions(await screen.findByRole('combobox'), 'x2');
  await user.click(screen.getByRole('button', { name: mode === 'mv' ? '验收并高清化' : '开始高清化' }));
  await waitFor(() => expect(posts).toEqual([[base, {
    source_delivery_id: 'edit', expected_source_sha256: source.sha256, target_profile: 'x2', accept_mv: mode === 'mv',
  }]]));
  await waitFor(() => expect(fetcher.mock.calls.length).toBeGreaterThanOrEqual(3));
});

it('requires the existing watched decision only for new work; old derivatives stay accessible', async () => {
  const { user } = setup([{ ...order, status: 'DELIVERED', receipt: { sha256: 'ok' } }], false);
  render(<PostEnhancementPanel {...source} mode="manual4" />);
  await user.click(screen.getByText(toggle));
  expect(await screen.findByText('请先在本页观看并验收原版。')).toBeInTheDocument();
  expect(screen.queryByText('开始高清化')).not.toBeInTheDocument();
  expect(await screen.findByText(/再等比例插值放大/)).toBeInTheDocument();
  expect(screen.getByText('下载高清版')).toHaveAttribute('href', base + '/hq/media?download=true');
  await user.click(screen.getByText('对比播放 · 原版与高清版'));
  expect(screen.getByLabelText('高清版')).toHaveAttribute('src', base + '/hq/media');
  expect(screen.getByLabelText('原版')).toHaveAttribute('src', source.originalUrl);
});

it('does not offer a blind retry for an unknown prompt; uses server actions for all other states', async () => {
  const { user, posts } = setup([
    { ...order, status: 'NEEDS_REVIEW', error: '核对原请求', error_code: 'UNKNOWN' },
    { ...order, id: 'pending', status: 'RUNNING', can_cancel: true, current: 2 },
    { ...order, id: 'lost', status: 'FAILED', can_retry: true },
  ]);
  render(<PostEnhancementPanel {...source} mode="mv" />);
  await user.click(screen.getByText(toggle));
  expect(await screen.findByText(/核对原请求/)).toBeInTheDocument();
  await user.click(screen.getByText('取消后续处理'));
  await user.click(screen.getByText('继续未完成的部分'));
  expect(posts).toEqual([[base + '/pending/cancel', {}], [base + '/lost/retry', {}]]);
});

it('offers setup rather than enabling unprepared enhancement', async () => {
  const { user } = setup([], false);
  render(<PostEnhancementPanel {...source} mode="mv" />);
  await user.click(screen.getByText(toggle));
  expect(await screen.findByText(/前往基础配置/)).toHaveAttribute('href', '#setup');
  expect(screen.queryByText('验收并高清化')).not.toBeInTheDocument();
});
