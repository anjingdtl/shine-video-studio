import { useEffect, useState } from 'react';
import { formatElapsedSeconds } from './formatElapsed';

function timestamp(value?: string | null): number | null {
  if (!value) return null;
  const parsed = Date.parse(/(?:Z|[+-]\d{2}:?\d{2})$/i.test(value) ? value : `${value}Z`);
  return Number.isFinite(parsed) ? parsed : null;
}

/** 只让时钟走动；起止时间与运行状态始终读取服务端台账，刷新页面不会归零。 */
export function ElapsedTime({ startedAt, endedAt, running, label = '运行耗时' }: {
  startedAt?: string | null;
  endedAt?: string | null;
  running: boolean;
  label?: string;
}) {
  const [now, setNow] = useState(Date.now);
  const start = timestamp(startedAt);
  const end = timestamp(endedAt);
  useEffect(() => {
    setNow(Date.now());
    if (!running || start === null) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [running, start]);
  const seconds = start !== null && (running || end !== null)
    ? Math.max(0, ((running ? now : end!) - start) / 1000) : null;
  return <p className="run-progress-note run-elapsed" aria-label={label}>
    {label}：{seconds === null ? '等待时间记录' : formatElapsedSeconds(seconds)}
  </p>;
}
