import { useState } from 'react';
import type { ReactNode } from 'react';

export type OpeningSource = {
  label: string; filename: string; role: string; media_url: string;
  version_id?: string | null; sha256?: string; width?: number | null; height?: number | null;
};
export type OpeningContext = {
  shot: string; action: string; blocking?: string; width?: number; height?: number; references: OpeningSource[];
};
// This is a tab handoff, not a second library, render request or binding. The producing tab
// (including its unsaved changes) stays open. The URL contains no prompt or source names.
const PREFIX = 'shine-opening-handoff:';
const MAX_AGE = 24 * 60 * 60 * 1000;
export function stashOpening(id: string, ctx: OpeningContext) {
  const now = Date.now();
  for (const key of Object.keys(localStorage)) {
    if (!key.startsWith(PREFIX)) continue;
    try {
      const old = JSON.parse(localStorage.getItem(key) || 'null');
      if (!old || now - Number(old.at || 0) > MAX_AGE) localStorage.removeItem(key);
    } catch { localStorage.removeItem(key); }
  }
  localStorage.setItem(PREFIX + id, JSON.stringify({ at: now, ctx }));
}
export function readOpening(hash: string): { id: string; context: OpeningContext | null } | null {
  if (!hash.startsWith('#a/images?')) return null;
  const id = new URLSearchParams(hash.split('?')[1]).get('opening');
  if (!id || !/^[a-zA-Z0-9-]{8,80}$/.test(id)) return null;
  try {
    const key = PREFIX + id;
    const previous = sessionStorage.getItem(key);
    const raw = previous ?? localStorage.getItem(key);
    if (!raw) return { id, context: null };
    const handoff = JSON.parse(raw);
    if ((!previous && Date.now() - Number(handoff.at || 0) > MAX_AGE) ||
        typeof handoff.ctx?.shot !== 'string' || !Array.isArray(handoff.ctx?.references)) return { id, context: null };
    if (!previous) { sessionStorage.setItem(key, raw); localStorage.removeItem(key); }
    return { id, context: handoff.ctx };
  } catch { return { id, context: null }; }
}
export function openingSeed(ctx: OpeningContext) {
  const rank = (s: OpeningSource) => /composition|scene_view|构图/i.test(s.role) ? -1
    : /scene|background|location|environment|场景/i.test(s.role) ? 0 : /prop|道具/i.test(s.role) ? 2 : 1;
  const sorted = [...ctx.references].sort((a, b) => rank(a) - rank(b));
  const seen = new Set<string>();
  const refs = sorted.flatMap(s => {
    if (!s.version_id || seen.has(s.version_id)) return [];
    seen.add(s.version_id);
    return [s];
  });
  const prompt = [
    '制作一张开场定格：保留原素材里的人物身份、服装、场景和光向。只画动作开始时的状态，不要拼贴、文字或运动模糊。',
    ctx.action && '本镜内容：' + ctx.action, ctx.blocking && '调度与站位：' + ctx.blocking,
    ctx.width && ctx.height && '目标画幅：' + ctx.width + '×' + ctx.height,
    sorted.length && '参考来源：' + sorted.map(s => s.label || s.filename).join('、'),
  ].filter(Boolean).join('\n');
  return { title: ctx.shot + ' · 开场构图', prompt, category: 'scene',
    mode: refs.length > 1 ? 'MULTIREF' : refs.length ? 'I2I' : 'T2I', width: ctx.width, height: ctx.height,
    references: refs.map((s, order) => ({ id: 'version:' + s.version_id, version_id: s.version_id,
      filename: s.filename, sha256: s.sha256 || '', width: s.width ?? null, height: s.height ?? null,
      media_url: s.media_url, rights_id: '', role: !order ? (rank(s) <= 0 || /prop|道具/i.test(s.role) ? 'canvas' : 'subject') :
        rank(s) <= 0 ? 'scene' : /prop|道具/i.test(s.role) ? 'prop' : 'subject', order })),
  };
}
export function OpeningWorkshopLink({ context, children, ...attrs }: {
  context: OpeningContext; children: ReactNode; className?: string; title?: string; 'data-testid'?: string;
}) {
  const [id] = useState(() => Array.from(crypto.getRandomValues(new Uint32Array(4)), n => n.toString(16).padStart(8, '0')).join(''));
  const [error, setError] = useState('');
  function save(e: React.MouseEvent<HTMLAnchorElement>) {
    try { stashOpening(id, context); setError(''); }
    catch { e.preventDefault(); setError('浏览器无法保存本镜草稿，原作品没有改动。'); }
  }
  return <><a {...attrs} href={'#a/images?opening=' + id} target="_blank" rel="noopener noreferrer"
    onClick={save} onAuxClick={(e) => { if (e.button === 1) save(e); }}>{children}</a>
    {error && <small role="status">{error}</small>}</>;
}
