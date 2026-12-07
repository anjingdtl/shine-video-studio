import { act, cleanup, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { ElapsedTime } from '../shared/ElapsedTime';

afterEach(() => { cleanup(); vi.useRealTimers(); });

it('依据服务端 UTC 起点走秒，刷新不归零，停机或完成后固定在服务端结束时间', () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date('2026-12-07T00:01:05Z'));
  const props = { startedAt: '2026-12-07T00:00:00', running: true };
  const view = render(<ElapsedTime {...props} />);
  expect(screen.getByLabelText('运行耗时')).toHaveTextContent('1分5秒');
  act(() => { vi.advanceTimersByTime(2000); });
  expect(screen.getByLabelText('运行耗时')).toHaveTextContent('1分7秒');
  view.unmount();
  const resumed = render(<ElapsedTime {...props} />);
  expect(screen.getByLabelText('运行耗时')).toHaveTextContent('1分7秒');
  resumed.rerender(<ElapsedTime {...props} running={false} endedAt="2026-12-07T08:01:10+08:00" />);
  act(() => { vi.advanceTimersByTime(60000); });
  expect(screen.getByLabelText('运行耗时')).toHaveTextContent('1分10秒');
});

it('缺失或无效时间不编造耗时，客户端时钟偏差不产生负数', () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date('2026-12-07T00:00:00Z'));
  const view = render(<ElapsedTime startedAt="bad timestamp" running />);
  expect(screen.getByLabelText('运行耗时')).toHaveTextContent('等待时间记录');
  view.rerender(<ElapsedTime startedAt="2026-12-07T00:01:00Z" running />);
  expect(screen.getByLabelText('运行耗时')).toHaveTextContent('0秒');
});
