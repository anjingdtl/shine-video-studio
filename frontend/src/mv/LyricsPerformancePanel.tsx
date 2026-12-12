import { useMemo, useState } from 'react';
import { Pause, Play, Plus, Scissors, Sparkles, UserCheck, Volume2 } from 'lucide-react';
import type {
  MVAnchorResult,
  MVAudioAnalysisOverview,
  MVMusicPerformance,
  MVReferenceItem,
  MVSingerCastEntry,
  MVVocalRole,
  MVVocalSpan,
  SharedLibraryAssetSummary,
} from './api';

const VOCAL_ROLE_LABELS: Record<MVVocalRole, string> = {
  lead: '主唱 (lead)',
  harmony: '和声 (harmony)',
  unison: '齐唱 (unison)',
  overlap: '重叠声部 (overlap)',
  adlib: '短应和/哼唱 (adlib)',
  instrumental: '确认器乐间奏',
  unknown: '不确定（待听辨）',
};

const UNCERTAINTY_LABELS: Record<string, string> = {
  short_adlib_unconfirmed: '短于有效声纹窗（请人工听辨）',
  low_energy: '人声能量较低（请听辨）',
  severe_accompaniment_leakage: '伴奏泄漏明显（请听辨）',
  below_similarity_threshold: '与已知歌手簇相似度偏低',
  possible_overlap_or_mixed_voice: '疑似多人重叠或混合声部',
  ambiguous_top1_top2_margin: '与多个歌手簇接近（需人工确认）',
  missing_or_invalid_embedding: '未能提取有效声纹',
};

type Props = {
  master: {
    id: string;
    sha256: string;
    sample_rate: number;
    decoded_samples: number;
    duration_s: number;
    media_url: string;
  };
  audioAnalysis?: MVAudioAnalysisOverview | null;
  draftPerformance: MVMusicPerformance | null;
  onChangeDraft: (next: MVMusicPerformance) => void;
  references: MVReferenceItem[];
  libraryAssets: SharedLibraryAssetSummary[];
  playheadS: number;
  isPlaying: boolean;
  auditionSource: 'master' | 'vocals';
  onChangeAuditionSource: (src: 'master' | 'vocals') => void;
  onAuditionRange: (startS: number, endS?: number) => void;
  onAdoptAndSave: (draft: MVMusicPerformance) => void;
  onCompareAnchor: (analysisId: string, span: MVVocalSpan) => Promise<MVAnchorResult>;
  onTriggerAnalysis: (action: 'start' | 'cancel', forceRetry?: boolean) => void;
  onGoSetup: () => void;
  busy: boolean;
  lockedCount: number;
};

function fmtSec(sec: number | null | undefined): string {
  if (sec == null || !Number.isFinite(sec)) return '—';
  const m = Math.floor(Math.max(0, sec) / 60);
  const rem = Math.max(0, sec) - m * 60;
  return `${String(m).padStart(2, '0')}:${rem.toFixed(2).padStart(5, '0')}`;
}

function editedSpansWithSuggestions(previous: MVVocalSpan[], suggested: MVVocalSpan[]): MVVocalSpan[] {
  const edited = previous.filter((span) => span.user_overridden);
  const editedIds = new Set(edited.map((span) => span.span_id));
  const remaining = suggested.filter((span) => !editedIds.has(span.span_id)).flatMap((span) => {
    let pieces = [span];
    for (const keep of edited) {
      pieces = pieces.flatMap((piece) => {
        if (keep.end_sample <= piece.start_sample || keep.start_sample >= piece.end_sample) return [piece];
        const outside: MVVocalSpan[] = [];
        if (piece.start_sample < keep.start_sample) outside.push({ ...piece, end_sample: keep.start_sample });
        if (keep.end_sample < piece.end_sample) outside.push({ ...piece, start_sample: keep.end_sample });
        return outside;
      });
    }
    return pieces.map((piece) => piece === span ? span : {
      ...piece, span_id: `${span.span_id}-${piece.start_sample}-${piece.end_sample}`,
    });
  });
  return [...remaining, ...edited].sort((a, b) => a.start_sample - b.start_sample || a.end_sample - b.end_sample);
}

export function LyricsPerformancePanel({
  master,
  audioAnalysis,
  draftPerformance,
  onChangeDraft,
  references,
  libraryAssets,
  playheadS,
  isPlaying,
  auditionSource,
  onChangeAuditionSource,
  onAuditionRange,
  onAdoptAndSave,
  onCompareAnchor,
  onTriggerAnalysis,
  onGoSetup,
  busy,
  lockedCount,
}: Props) {
  const [expanded, setExpanded] = useState(true);
  const [anchor, setAnchor] = useState<MVAnchorResult | null>(null);
  const [anchorError, setAnchorError] = useState('');
  const [anchorBusy, setAnchorBusy] = useState(false);
  const sr = master.sample_rate || 44100;
  const currentAnalysis = audioAnalysis?.current_analysis ?? null;
  const report = currentAnalysis?.report ?? null;
  const task = audioAnalysis?.task ?? null;
  const taskRunning = Boolean(task && (task.status === 'QUEUED' || task.status === 'RUNNING'));
  const vocalsUrl = currentAnalysis?.vocals_media_url ?? null;

  const characterChoices = useMemo(() => {
    const list: Array<{
      value: string;
      label: string;
      thumb?: string;
      target: NonNullable<MVSingerCastEntry['target']>;
    }> = [];
    for (const r of references) {
      if (r.family !== 'image') continue;
      list.push({
        value: `asset:${r.id}`,
        label: r.name || r.filename,
        thumb: r.media_url,
        target: { source: 'asset', asset_id: r.id, name: r.name || r.filename },
      });
    }
    for (const a of libraryAssets) {
      if (!a.current_version_id || (a.current_version?.content_type && !a.current_version.content_type.startsWith('image/'))) continue;
      list.push({
        value: `library:${a.current_version_id}`,
        label: `[素材中心] ${a.title}`,
        target: { source: 'library', library_version_id: a.current_version_id, name: a.title },
      });
    }
    return list;
  }, [references, libraryAssets]);

  const clusters = report?.clusters ?? [];
  const allSingerIds = useMemo(() => {
    const ids = new Set<string>();
    for (const c of clusters) ids.add(c.singer_id);
    if (draftPerformance) {
      for (const k of Object.keys(draftPerformance.singer_cast_map || {})) ids.add(k);
      for (const sp of draftPerformance.vocal_spans || []) {
        for (const s of sp.singer_ids || []) ids.add(s);
      }
    }
    return Array.from(ids);
  }, [clusters, draftPerformance]);

  const suggestionDraft = (): MVMusicPerformance => {
    const castMap: Record<string, MVSingerCastEntry> = {};
    for (const c of clusters) {
      castMap[c.singer_id] = {
        label: c.label,
        role_mode: 'unassigned',
        target: null,
        cluster_ids: [c.cluster_id],
      };
    }
    return {
      schema_version: 'mv.music-performance/1',
      master_sha256: master.sha256,
      sample_rate: sr,
      decoded_samples: master.decoded_samples,
      source_analysis_id: currentAnalysis?.id ?? null,
      lyrics_source_text: report?.lyrics_source_text ?? '',
      lyrics_origin: report?.lyrics_origin ?? 'manual',
      lyric_lines: (report?.lyric_lines ?? []).map((ln) => ({
        ...ln,
        words: ln.words ?? [],
      })),
      vocal_spans: (report?.vocal_spans ?? []).map((sp) => ({ ...sp })),
      singer_cast_map: castMap,
    };
  };
  const ensureDraft = () => draftPerformance ?? suggestionDraft();

  const loadSuggestionsIntoDraft = () => {
    if (!report) return;
    const next = suggestionDraft();
    if (!draftPerformance) { onChangeDraft(next); return; }
    const previous = draftPerformance;
    const sameAnalysis = next.source_analysis_id === previous.source_analysis_id;
    const vocalSpans = editedSpansWithSuggestions(previous.vocal_spans, next.vocal_spans);
    const editedSingers = new Set(previous.vocal_spans.filter((span) => span.user_overridden).flatMap((span) => span.singer_ids));
    for (const [id, entry] of Object.entries(previous.singer_cast_map)) {
      if ((sameAnalysis && id in next.singer_cast_map) || editedSingers.has(id) || id.startsWith('manual-')) {
        next.singer_cast_map[id] = entry;
      }
    }
    const lyricLines = next.lyrics_source_text === previous.lyrics_source_text
      ? next.lyric_lines.map((line) => previous.lyric_lines.find((prev) =>
        prev.line_id === line.line_id && prev.text === line.text && prev.user_overridden,
      ) ?? line)
      : next.lyric_lines;
    onChangeDraft({ ...next, lyric_lines: lyricLines, vocal_spans: vocalSpans });
  };

  const updateCastEntry = (singerId: string, patch: Partial<MVSingerCastEntry>) => {
    const base = ensureDraft();
    const cur = base.singer_cast_map[singerId] ?? {
      label: singerId,
      role_mode: 'unassigned' as const,
      target: null,
      cluster_ids: [],
    };
    onChangeDraft({
      ...base,
      singer_cast_map: {
        ...base.singer_cast_map,
        [singerId]: { ...cur, ...patch },
      },
    });
  };

  const toSample = (sec: number) => Math.max(0, Math.min(master.decoded_samples, Math.round(sec * sr)));

  const updateLineTime = (lineIdx: number, field: 'start_sample' | 'end_sample', secVal: number) => {
    const base = ensureDraft();
    const sampleVal = Number.isFinite(secVal) ? toSample(secVal) : null;
    const nextLines = base.lyric_lines.map((ln, idx) =>
      idx === lineIdx
        ? { ...ln, [field]: sampleVal, origin: 'user_corrected', user_overridden: true }
        : ln,
    );
    onChangeDraft({ ...base, lyric_lines: nextLines });
  };

  const updateVocalSpan = (spanIdx: number, patch: Partial<MVVocalSpan>) => {
    const base = ensureDraft();
    const nextSpans = base.vocal_spans.map((sp, idx) =>
      idx === spanIdx
        ? { ...sp, ...patch, origin: 'user_corrected', user_overridden: true }
        : sp,
    );
    onChangeDraft({ ...base, vocal_spans: nextSpans });
  };

  const toggleSpanSinger = (spanIdx: number, singerId: string) => {
    const base = ensureDraft();
    const cur = base.vocal_spans[spanIdx];
    if (!cur) return;
    const has = cur.singer_ids.includes(singerId);
    const nextSingers = has ? cur.singer_ids.filter((s) => s !== singerId) : [...cur.singer_ids, singerId];
    let nextRole = cur.vocal_role;
    if (nextSingers.length === 0) nextRole = 'unknown';
    else if (nextSingers.length >= 2 && ['lead', 'unknown', 'instrumental'].includes(nextRole)) nextRole = 'overlap';
    else if (['unknown', 'instrumental'].includes(nextRole)) nextRole = 'lead';
    updateVocalSpan(spanIdx, {
      singer_ids: nextSingers,
      vocal_role: nextRole,
      uncertainty_reason: null,
      overlap_suspected: false,
    });
  };

  const splitVocalSpan = (spanIdx: number) => {
    const base = ensureDraft();
    const sp = base.vocal_spans[spanIdx];
    if (!sp) return;
    const playSample = Math.round(playheadS * sr);
    const usePlayhead = playSample > sp.start_sample && playSample < sp.end_sample;
    const mid = usePlayhead ? playSample : Math.floor((sp.start_sample + sp.end_sample) / 2);
    if (mid <= sp.start_sample || mid >= sp.end_sample) return;
    const left: MVVocalSpan = {
      ...sp,
      end_sample: mid,
      origin: 'user_corrected',
      user_overridden: true,
    };
    const right: MVVocalSpan = {
      ...sp,
      span_id: `vocal-${crypto.randomUUID()}`,
      start_sample: mid,
      end_sample: sp.end_sample,
      origin: 'user_corrected',
      user_overridden: true,
    };
    onChangeDraft({
      ...base,
      vocal_spans: [
        ...base.vocal_spans.slice(0, spanIdx),
        left,
        right,
        ...base.vocal_spans.slice(spanIdx + 1),
      ],
    });
  };

  const addVocalSpan = () => {
    const base = ensureDraft();
    const s = Math.max(0, Math.min(master.decoded_samples - 1, toSample(playheadS)));
    const e = Math.min(master.decoded_samples, s + Math.round(sr * 2.0));
    const next: MVVocalSpan = {
      span_id: `vocal-manual-${crypto.randomUUID()}`,
      start_sample: s,
      end_sample: Math.max(s + 1, e),
      singer_ids: [],
      vocal_role: 'unknown',
      uncertainty_reason: null,
      origin: 'user_added',
      user_overridden: true,
    };
    onChangeDraft({ ...base, vocal_spans: [...base.vocal_spans, next] });
  };

  const compareAnchor = async (span: MVVocalSpan) => {
    if (!currentAnalysis) return;
    setAnchorBusy(true);
    setAnchorError('');
    setAnchor(null);
    try { setAnchor(await onCompareAnchor(currentAnalysis.id, span)); }
    catch (error) { setAnchorError(error instanceof Error ? error.message : String(error)); }
    finally { setAnchorBusy(false); }
  };

  const singerLabel = (id: string) => draftPerformance?.singer_cast_map[id]?.label
    || clusters.find((cluster) => cluster.singer_id === id)?.label || id;

  const activeDraft = draftPerformance;
  const displayLines = activeDraft?.lyric_lines ?? report?.lyric_lines ?? [];
  const displaySpans = activeDraft?.vocal_spans ?? report?.vocal_spans ?? [];
  const invalidTimes = displaySpans.some((span) => span.end_sample <= span.start_sample)
    || displayLines.some((line) => line.start_sample != null && line.end_sample != null && line.end_sample <= line.start_sample);

  return (
    <div className="mv-card mv-lyrics-panel" data-testid="mv-lyrics-performance-panel">
      <div className="mv-row" style={{ justifyContent: 'space-between' }}>
        <div>
          <h3>歌词对时与演唱者</h3>
          <small style={{ opacity: 0.78 }}>
            {taskRunning
              ? (task?.progress_message || '已生成波形；正在后台对齐歌词与分析演唱者簇。你可以继续排片。')
              : report
                ? `建议来源为${report.audio_source === 'separated_vocals' ? '分离人声' : '原母带'}。${report.lyrics_origin === 'asr_draft' ? '歌词来自识别草稿，请试听核对。' : ''}`
                : audioAnalysis?.capability_ready
                  ? '可启动本机歌词对齐与声纹聚类建议，或直接手工标注演唱区间。'
                  : '本机尚未安装歌词对时增强模型，仍可手工标注声部与正常排片生产。'}
          </small>
        </div>
        <div className="mv-row">
          {vocalsUrl && (
            <div className="mv-audition-toggle" role="group" aria-label="试听音轨切换">
              <button
                type="button"
                className={auditionSource === 'master' ? 'btn-primary' : 'btn-secondary'}
                aria-pressed={auditionSource === 'master'}
                onClick={() => onChangeAuditionSource('master')}
              >
                <Volume2 size={13} /> 原母带
              </button>
              <button
                type="button"
                className={auditionSource === 'vocals' ? 'btn-primary' : 'btn-secondary'}
                aria-pressed={auditionSource === 'vocals'}
                onClick={() => onChangeAuditionSource('vocals')}
                title="分离人声仅供分析和试听，H3 驱动与成片始终使用原母带"
              >
                分离人声(试听)
              </button>
            </div>
          )}
          {taskRunning ? (
            <button
              type="button"
              className="btn-secondary"
              disabled={busy}
              onClick={() => onTriggerAnalysis('cancel')}
            >
              取消分析
            </button>
          ) : (
            <button
              type="button"
              className="btn-secondary"
              disabled={busy}
              data-testid="mv-trigger-audio-analysis"
              onClick={() => onTriggerAnalysis('start', Boolean(report || ['FAILED', 'ABANDONED', 'CANCELLED'].includes(task?.status ?? '')))}
            >
              <Sparkles size={13} /> {report ? '重新分析' : '分析歌词与声部'}
            </button>
          )}
          {!audioAnalysis?.capability_ready && (
            <button type="button" className="btn-text" onClick={onGoSetup}>
              前往基础配置
            </button>
          )}
          <button type="button" className="btn-text" onClick={() => setExpanded((v) => !v)}>
            {expanded ? '收起' : '展开'}
          </button>
        </div>
      </div>

      {task?.status === 'FAILED' && (
        <div className="mv-advisory warn" role="status">
          本机音频分析未完成（{task.error_code || '执行失败'}）：{task.progress_message || task.error_detail || '请重试，仍可手动排片与拍摄。'}
        </div>
      )}
      {report?.needs_manual_sync && <p className="mv-warn-text">分离人声与母带的偏移未能确认，请用原母带核对时间。</p>}

      {expanded && (
        <>
          <div className="mv-row">
            <strong>演唱者与画面角色</strong>
            <button type="button" className="btn-secondary" onClick={() => {
              updateCastEntry(`manual-${crypto.randomUUID()}`, { label: `歌手 ${allSingerIds.length + 1}` });
            }}><Plus size={13} /> 新增歌手</button>
          </div>
          <div className="mv-cluster-grid" aria-label="歌手簇到画面角色映射">
            {allSingerIds.map((sid) => {
              const cluster = clusters.find((c) => c.singer_id === sid);
              const castEntry = activeDraft?.singer_cast_map?.[sid];
              const currentValue =
                castEntry?.role_mode === 'off_screen'
                  ? '__off_screen__'
                  : castEntry?.target
                    ? (castEntry.target.source === 'library'
                      ? `library:${castEntry.target.library_version_id}`
                      : `asset:${castEntry.target.asset_id}`)
                    : '';
              const chosenRef = characterChoices.find((c) => c.value === currentValue);
              const migrationHint = audioAnalysis?.cast_migration_suggestions?.[sid];
              return (
                <div key={sid} className="mv-cluster-card" data-testid={`mv-cluster-card-${sid}`}>
                  <div className="mv-row" style={{ justifyContent: 'space-between' }}>
                    {sid.startsWith('manual-') ? (
                      <input aria-label="手工歌手名称" value={castEntry?.label || ''}
                        onChange={(event) => updateCastEntry(sid, { label: event.target.value })} />
                    ) : <strong>{singerLabel(sid)}</strong>}
                    {cluster && (
                      <small style={{ opacity: 0.75 }}>
                        {cluster.window_count} 窗 · {cluster.total_duration_s.toFixed(1)}s
                      </small>
                    )}
                  </div>
                  {cluster && cluster.representative_clips.length > 0 && (
                    <div className="mv-row">
                      {cluster.representative_clips.slice(0, 2).map((clip, idx) => (
                        <button
                          key={clip.window_id}
                          type="button"
                          className="btn-secondary"
                          aria-label={`试听${cluster.label}代表片段${idx + 1}`}
                          onClick={() => onAuditionRange(clip.start_s, clip.end_s)}
                        >
                          {isPlaying && playheadS >= clip.start_s && playheadS <= clip.end_s
                            ? <><Pause size={12} /> {fmtSec(clip.start_s)}</>
                            : <><Play size={12} /> 片段{idx + 1} ({fmtSec(clip.start_s)})</>}
                        </button>
                      ))}
                    </div>
                  )}
                  <div className="mv-row" style={{ alignItems: 'center' }}>
                    {chosenRef?.thumb && (
                      <img src={chosenRef.thumb} alt={chosenRef.label} className="mv-cluster-thumb" />
                    )}
                    <select
                      aria-label={`${singerLabel(sid)}对应画面角色`}
                      value={currentValue}
                      style={{ flex: 1 }}
                      onChange={(e) => {
                        const val = e.target.value;
                        if (!val) {
                          updateCastEntry(sid, { role_mode: 'unassigned', target: null });
                        } else if (val === '__off_screen__') {
                          updateCastEntry(sid, { role_mode: 'off_screen', target: null });
                        } else {
                          const found = characterChoices.find((c) => c.value === val);
                          if (found) {
                            updateCastEntry(sid, { role_mode: 'on_screen', target: found.target });
                          }
                        }
                      }}
                    >
                      <option value="">暂不指定画面角色</option>
                      <option value="__off_screen__">画外演唱（画中人物不唱）</option>
                      {characterChoices.map((ch) => (
                        <option key={ch.value} value={ch.value}>{ch.label}</option>
                      ))}
                    </select>
                  </div>
                  {migrationHint && !currentValue && (
                    <button
                      type="button"
                      className="btn-text"
                      onClick={() => updateCastEntry(sid, {
                        role_mode: migrationHint.cast_entry.role_mode,
                        target: migrationHint.cast_entry.target,
                      })}
                    >
                      采用上次重合片段的角色（重合 {Math.round(migrationHint.overlap_ratio * 100)}%）
                    </button>
                  )}
                </div>
              );
            })}
          </div>

          {/* Two separate editable lists: Lyric Lines & Vocal Spans */}
          <div className="mv-grid-2">
            <div className="mv-subpanel">
              <div className="mv-row" style={{ justifyContent: 'space-between' }}>
                <strong>逐句歌词时间（{displayLines.length} 句）</strong>
                {report && (
                  <button
                    type="button"
                    className="btn-secondary"
                    data-testid="mv-load-analysis-suggestions"
                    onClick={loadSuggestionsIntoDraft}
                  >
                    载入本次分析建议
                  </button>
                )}
              </div>
              {displayLines.length === 0 ? (
                <p style={{ opacity: 0.72, fontSize: '0.82rem', margin: 0 }}>
                  暂无逐句歌词时间。可在「① 音乐与创意」填写歌词后点击「分析歌词与声部」。
                </p>
              ) : (
                <div className="mv-scroll-list" role="list" aria-label="逐句歌词时间列表">
                  {displayLines.map((ln, idx) => {
                    const startS = ln.start_sample != null ? ln.start_sample / sr : null;
                    const endS = ln.end_sample != null ? ln.end_sample / sr : null;
                    const active = startS != null && endS != null && playheadS >= startS && playheadS < endS;
                    const lineSpans = displaySpans.filter((sp) => ln.start_sample != null && ln.end_sample != null
                      && sp.start_sample < ln.end_sample && sp.end_sample > ln.start_sample);
                    const lineSingers = [...new Set(lineSpans.flatMap((sp) => sp.singer_ids))];
                    return (
                      <div key={ln.line_id} className={`mv-lyric-row ${active ? 'active' : ''}`} role="listitem">
                        <div className="mv-row" style={{ justifyContent: 'space-between' }}>
                          <span className="mv-lyric-text">{ln.text}</span>
                          <div className="mv-row">
                            <span className="mv-badge">{ln.user_overridden ? '已手改' : '时间建议'}</span>
                            {startS != null && (
                              <button
                                type="button"
                                className="btn-text"
                                aria-label={`试听歌词第${idx + 1}句`}
                                onClick={() => onAuditionRange(startS, endS ?? undefined)}
                              >
                                <Play size={12} /> 试听
                              </button>
                            )}
                          </div>
                        </div>
                        <small>{lineSingers.length ? lineSingers.map(singerLabel).join('、') : '声部待确认'}</small>
                        <div className="mv-row" style={{ fontSize: '0.78rem' }}>
                          <label className="mv-inline-num">
                            起
                            <input
                              type="number"
                              min={0}
                              step="any"
                              aria-label={`第${idx + 1}句起唱秒`}
                              value={startS != null ? Number(startS.toFixed(6)) : ''}
                              onChange={(e) => updateLineTime(idx, 'start_sample', e.currentTarget.valueAsNumber)}
                            />
                            s
                          </label>
                          <label className="mv-inline-num">
                            止
                            <input
                              type="number"
                              min={0}
                              step="any"
                              aria-label={`第${idx + 1}句结束秒`}
                              value={endS != null ? Number(endS.toFixed(6)) : ''}
                              onChange={(e) => updateLineTime(idx, 'end_sample', e.currentTarget.valueAsNumber)}
                            />
                            s
                          </label>
                          {ln.held_tail_suggestion_sample != null && (
                            <button
                              type="button"
                              className="btn-text"
                              onClick={() => updateLineTime(idx, 'end_sample', ln.held_tail_suggestion_sample! / sr)}
                            >
                              延长拖音至 {fmtSec(ln.held_tail_suggestion_sample / sr)}
                            </button>
                          )}
                        </div>
                        {ln.warnings && ln.warnings.length > 0 && (
                          <small className="mv-warn-text">异常提示：{ln.warnings.join('、')}</small>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>

            <div className="mv-subpanel">
              <div className="mv-row" style={{ justifyContent: 'space-between' }}>
                <strong>声部区间（支持句内换人、多声部重叠与无词哼唱）</strong>
                <button type="button" className="btn-secondary" onClick={addVocalSpan}>
                  <Plus size={13} /> 新增声部区间
                </button>
              </div>
              {displaySpans.length === 0 ? (
                <p style={{ opacity: 0.72, fontSize: '0.82rem', margin: 0 }}>
                  暂无声部区间。可点击「载入本次分析建议」或「新增声部区间」手工标注。
                </p>
              ) : (
                <div className="mv-scroll-list" role="list" aria-label="声部归属区间列表">
                  {displaySpans.map((sp, idx) => {
                    const startS = sp.start_sample / sr;
                    const endS = sp.end_sample / sr;
                    const active = playheadS >= startS && playheadS < endS;
                    const uncertain = sp.vocal_role === 'unknown' || (sp.singer_ids.length === 0 && sp.vocal_role !== 'instrumental');
                    return (
                      <div key={sp.span_id} className={`mv-span-row ${active ? 'active' : ''} ${uncertain ? 'uncertain' : ''}`} role="listitem">
                        <div className="mv-row" style={{ justifyContent: 'space-between' }}>
                          <span style={{ fontSize: '0.8rem', fontWeight: 600 }}>
                            {fmtSec(startS)} – {fmtSec(endS)}
                            {sp.user_overridden && <span className="mv-badge ok" style={{ marginLeft: 6 }}>单句覆盖</span>}
                            {sp.overlap_suspected && <span className="mv-badge warn" style={{ marginLeft: 6 }}>疑似重叠</span>}
                          </span>
                          <div className="mv-row">
                            <button
                              type="button"
                              className="btn-text"
                              aria-label={`试听声部区间${idx + 1}`}
                              onClick={() => onAuditionRange(startS, endS)}
                            >
                              <Play size={12} /> 试听
                            </button>
                            <button
                              type="button"
                              className="btn-text"
                              aria-label={`拆分声部区间${idx + 1}`}
                              onClick={() => splitVocalSpan(idx)}
                            >
                              <Scissors size={12} /> 句内拆分
                            </button>
                            {currentAnalysis && clusters.length > 0 && (
                              <button type="button" className="btn-text" disabled={anchorBusy}
                                onClick={() => void compareAnchor(sp)}>用此段比较声纹</button>
                            )}
                            <button type="button" className="btn-text" aria-label={`移除声部区间${idx + 1}`}
                              onClick={() => {
                                const draft = ensureDraft();
                                onChangeDraft({ ...draft, vocal_spans: draft.vocal_spans.filter((_, index) => index !== idx) });
                              }}>移除</button>
                          </div>
                        </div>
                        <div className="mv-row">
                          {(['start_sample', 'end_sample'] as const).map((field, index) => (
                            <label key={field} className="mv-inline-num">
                              {index === 0 ? '起' : '止'}
                              <input type="number" min={0} step="any"
                                aria-label={`声部区间${idx + 1}${index === 0 ? '起唱秒' : '结束秒'}`}
                                value={Number((sp[field] / sr).toFixed(6))}
                                onChange={(event) => {
                                  if (Number.isFinite(event.currentTarget.valueAsNumber)) {
                                    updateVocalSpan(idx, { [field]: toSample(event.currentTarget.valueAsNumber) });
                                  }
                                }} /> s
                            </label>
                          ))}
                        </div>
                        <div className="mv-row" style={{ flexWrap: 'wrap', gap: 6 }}>
                          {allSingerIds.map((sid) => {
                            const checked = sp.singer_ids.includes(sid);
                            const label = singerLabel(sid);
                            return (
                              <label key={sid} className={`mv-chip-check ${checked ? 'checked' : ''}`}>
                                <input
                                  type="checkbox"
                                  checked={checked}
                                  onChange={() => toggleSpanSinger(idx, sid)}
                                />
                                {label}
                              </label>
                            );
                          })}
                          <select
                            aria-label={`声部区间${idx + 1}角色类型`}
                            value={sp.vocal_role}
                            onChange={(e) => {
                              const role = e.target.value as MVVocalRole;
                              updateVocalSpan(idx, {
                                vocal_role: role,
                                ...(['unknown', 'instrumental'].includes(role)
                                  ? { singer_ids: [], uncertainty_reason: null, overlap_suspected: false } : {}),
                              });
                            }}
                            style={{ fontSize: '0.78rem', padding: '2px 6px' }}
                          >
                            {(Object.keys(VOCAL_ROLE_LABELS) as MVVocalRole[]).map((rk) => (
                              <option key={rk} value={rk}>{VOCAL_ROLE_LABELS[rk]}</option>
                            ))}
                          </select>
                        </div>
                        {uncertain && (
                          <small className="mv-warn-text">
                            待确认：{UNCERTAINTY_LABELS[sp.uncertainty_reason || ''] || sp.uncertainty_reason || '未指定演唱者，请试听后选择或设为器乐间奏'}
                          </small>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
              {anchorError && <p role="status" className="mv-warn-text">{anchorError}</p>}
              {anchor && anchor.analysis_id === currentAnalysis?.id && (
                <div role="status" className="mv-advisory info">
                  <strong>参考片段 {fmtSec(anchor.start_sample / sr)}–{fmtSec(anchor.end_sample / sr)}</strong>
                  <p>余弦相似度仅供听辨参考。{anchor.scores.slice(0, 3).map((score) =>
                    `${clusters.find((cluster) => cluster.cluster_id === score.cluster_id)?.label ?? score.cluster_id} ${score.cosine_similarity.toFixed(2)}`,
                  ).join(' · ')}</p>
                </div>
              )}
            </div>
          </div>

          <div className="mv-row" style={{ justifyContent: 'space-between', paddingTop: 6, borderTop: '1px solid var(--border, #2e3340)' }}>
            <small style={{ opacity: 0.78 }}>
              {invalidTimes ? '请先让每个区间的结束时间晚于开始时间。'
                : lockedCount > 0 ? `本次保存将保留 ${lockedCount} 个锁定片段的镜头内容。` : '采用后保存为新的时间轴版本。'}
            </small>
            <button
              type="button"
              className="btn-primary"
              disabled={busy || invalidTimes || !(activeDraft || report)}
              data-testid="mv-adopt-performance-btn"
              onClick={() => onAdoptAndSave(ensureDraft())}
            >
              <UserCheck size={14} /> 采用并保存到排片
            </button>
          </div>
        </>
      )}
    </div>
  );
}
