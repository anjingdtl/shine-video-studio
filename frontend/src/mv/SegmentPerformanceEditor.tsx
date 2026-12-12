import { useId } from 'react';
import type {
  MVSegmentPayload, MVSegmentPerformancePlan, MVSingerCastEntry, MVSingerTargetRef, MVSingingAssignment, MVVocalRole,
} from './api';

const NON_CHARACTER_ROLES = new Set(['scene', 'location', 'environment', 'plate', 'outfit', 'prop', 'costume', 'continuity']);
const ROLES: Partial<Record<MVVocalRole, string>> = { lead: '主唱', harmony: '和声', unison: '齐唱', adlib: '短应和' };

function refKey(ref: MVSingerTargetRef | null): string {
  if (!ref) return '';
  if (ref.library_version_id) return `library:${ref.library_version_id}`;
  if (ref.asset_id) return `asset:${ref.asset_id}`;
  return ref.entity_id ? `entity:${ref.entity_id}` : '';
}

export function SegmentPerformanceEditor({ segment, sampleRate, cast, update }: {
  segment: MVSegmentPayload;
  sampleRate: number;
  cast: Record<string, MVSingerCastEntry>;
  update: (plan: MVSegmentPerformancePlan) => void;
}) {
  const labelId = useId();
  const plan = segment.performance_plan ?? {};
  const characterRefs = segment.reference_bindings.filter((ref) => !NON_CHARACTER_ROLES.has(ref.role ?? 'subject'));
  const onScreen = plan.on_screen_refs ?? [];
  const inShot = onScreen.length === 0 ? characterRefs : characterRefs.filter((ref) =>
    onScreen.some((shown) => refKey(shown) === refKey(ref)),
  );
  const offScreen = plan.off_screen_singer_ids ?? [];
  const assignments = plan.singing_assignments ?? [];
  const patch = (changes: Partial<MVSegmentPerformancePlan>) => update({ ...plan, ...changes });
  const updateAssignment = (row: number, changes: Partial<MVSingingAssignment>) => patch({
    singing_assignments: assignments.map((assignment, index) => index === row ? { ...assignment, ...changes } : assignment),
  });

  return (
    <details className="mv-subpanel">
      <summary>本段画面表演</summary>
      <div className="mv-row">
        <label htmlFor={labelId}>指定哪些角色入镜</label>
        <select id={labelId} multiple size={Math.min(4, Math.max(2, characterRefs.length))}
          value={onScreen.map(refKey)} onChange={(event) => {
            const selected = new Set(Array.from(event.currentTarget.selectedOptions, (option) => option.value));
            patch({ on_screen_refs: characterRefs.filter((ref) => selected.has(refKey(ref))) });
          }}>
          {characterRefs.map((ref, index) => <option key={refKey(ref)} value={refKey(ref)}>{ref.name || `角色 ${index + 1}`}</option>)}
        </select>
        <small>{characterRefs.length ? '留空时，沿用本段全部已绑定的角色。' : '可从本段参考素材里绑定角色。'}</small>
      </div>
      {!!Object.keys(cast).length && (
        <div className="mv-row" role="group" aria-label="本段画外演唱">
          <span>本段画外演唱</span>
          {Object.entries(cast).map(([id, entry]) => (
            <label key={id} className="mv-chip-check">
              <input type="checkbox" checked={offScreen.includes(id)} onChange={(event) => {
                patch({ off_screen_singer_ids: event.currentTarget.checked ? [...offScreen, id] : offScreen.filter((sid) => sid !== id) });
              }} />{entry.label || id}
            </label>
          ))}
        </div>
      )}
      <div className="mv-row">
        <button className="btn-secondary" type="button" onClick={() => patch({ singing_assignments: [...assignments, {
          start_sample: segment.start_sample,
          end_sample: segment.end_sample,
          target: inShot[0] ?? null,
          vocal_role: 'lead',
          origin: 'user_corrected',
          user_overridden: true,
        }] })}>指定区间内的对口型角色</button>
        <small>此时间使用母带秒数。区间外沿用本段安排。</small>
      </div>
      {assignments.map((item, index) => (
        <div className="mv-row" key={index}>
          {(['start_sample', 'end_sample'] as const).map((field, fieldIndex) => (
            <label className="mv-inline-num" key={field}>
              {fieldIndex ? '止' : '起'}
              <input type="number" step="any" min={segment.start_sample / sampleRate} max={segment.end_sample / sampleRate}
                aria-label={`表演区间${index + 1}${fieldIndex ? '结束秒' : '起唱秒'}`}
                value={Number((item[field] / sampleRate).toFixed(6))} onChange={(event) => {
                  const sample = Math.round(event.currentTarget.valueAsNumber * sampleRate);
                  if (Number.isFinite(sample)) updateAssignment(index, { [field]: sample });
                }} /> s
            </label>
          ))}
          <select aria-label={`表演区间${index + 1}的画面角色`} value={refKey(item.target)} onChange={(event) => {
            updateAssignment(index, { target: inShot.find((ref) => refKey(ref) === event.currentTarget.value) ?? null });
          }}>
            <option value="">画面无人对口型</option>
            {inShot.map((ref, i) => <option key={refKey(ref)} value={refKey(ref)}>{ref.name || `角色 ${i + 1}`}</option>)}
          </select>
          {!!Object.keys(cast).length && (
            <select aria-label={`表演区间${index + 1}对应的歌手`} value={item.singer_id ?? ''}
              onChange={(event) => updateAssignment(index, { singer_id: event.currentTarget.value || null })}>
              <option value="">歌手未指定</option>
              {Object.entries(cast).map(([id, entry]) => <option key={id} value={id}>{entry.label || id}</option>)}
            </select>
          )}
          <select aria-label={`表演区间${index + 1}的声部`} value={item.vocal_role}
            onChange={(event) => updateAssignment(index, { vocal_role: event.currentTarget.value as MVVocalRole })}>
            {Object.entries(ROLES).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
          <button className="btn-text" type="button" onClick={() => patch({
            singing_assignments: assignments.filter((_, row) => row !== index),
          })}>移除此表演区间</button>
        </div>
      ))}
    </details>
  );
}
