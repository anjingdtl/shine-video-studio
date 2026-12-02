/** Shared elapsed-time formatter used across seven-stage, manual4, and Asset Center. */
export function formatElapsedSeconds(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s}秒`;
  const mins = Math.floor(s / 60);
  const rem = s % 60;
  return `${mins}分${rem}秒（${s}秒）`;
}
