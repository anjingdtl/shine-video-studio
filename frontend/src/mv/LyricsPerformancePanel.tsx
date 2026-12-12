import { useMemo, useState } from 'react';
import { Pause, Play, Plus, Scissors, Sparkles, UserCheck, Volume2 } from 'lucide-react';
import { auditionEnd, lyricVoices } from './lyricVoices';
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
  lead: '主唱',
  harmony: '和声',
  unison: '齐唱',
  overlap: '多人同时唱',
  adlib: '短应和/哼唱',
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
  samplesPerFrame: number;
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
  samplesPerFrame,
}: Props) {
  const [expanded, setExpanded] = useState(true);
  const [focusLine, setFocusLine] = useState<string | null>(null);
  const [editVoices, setEditVoices] = useState(false);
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
        // An unusable model interval stays unmatched, not a pair of fake times
        // or a validation error the user would have to repair by hand.
        ...(ln.start_sample != null && ln.end_sample != null && ln.end_sample <= ln.start_sample
          ? { start_sample: null, end_sample: null } : {}),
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
  const voiceLabel = (id: string) => {
    const entry = draftPerformance?.singer_cast_map[id];
    return entry?.target?.name || (id.startsWith('manual-') ? singerLabel(id) : singerLabel(id).replace(/^歌手 /, '人声 '));
  };

  const activeDraft = draftPerformance;
  const displayLines = activeDraft?.lyric_lines ?? report?.lyric_lines ?? [];
  const displaySpans = activeDraft?.vocal_spans ?? report?.vocal_spans ?? [];
  const matches = useMemo(() => displayLines.map((line) => lyricVoices(line, displaySpans, samplesPerFrame)),
    [displayLines, displaySpans, samplesPerFrame]);
  const timedCount = matches.filter((match) => match.timed).length;
  const focusedIndex = displayLines.findIndex((line) => line.line_id === focusLine);
  const focused = matches[focusedIndex];
  const visibleSingerIds = focused ? [...new Set(focused.parts.flat())] : allSingerIds;
  const useCurrent = !activeDraft || activeDraft.source_analysis_id === currentAnalysis?.id;
  const needsSync = useCurrent && report?.needs_manual_sync;
  const invalidTimes = displaySpans.some((span) => span.end_sample <= span.start_sample);

  return (
    <div className="mv-card mv-lyrics-panel" data-testid="mv-lyrics-performance-panel">
      <div className="mv-row" style={{ justifyContent: 'space-between' }}>
        <div>
          <h3>歌词与演唱分工</h3>
          <small style={{ opacity: 0.78 }}>
            {taskRunning
              ? task?.status === 'QUEUED'
                ? '歌词匹配已排队，本机空闲后自动继续。你可以先排片。'
                : '本机正在听歌、匹配歌词和人声。你可以继续排片，完成后这里会自动更新。'
              : report
                ? useCurrent ? `${report.lyrics_origin === 'asr_draft' ? '歌词由本机听写，可能有错字。' : ''}先试听，再为能听出的声音选人物。没有把握可以留空。`
                  : '有新的匹配结果。当前仍显示你上次的分工，换用新结果后再保存才会生效。'
                : audioAnalysis?.capability_ready
                  ? '导入歌曲后，本机会自动匹配歌词。之前导入的歌也可以点「自动匹配」。'
                  : '本机还没装歌词匹配工具。可去基础配置安装，也可以直接排片、拍摄。'}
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
          ) : audioAnalysis?.capability_ready && (
            <button
              type="button"
              className="btn-secondary"
              disabled={busy}
              data-testid="mv-trigger-audio-analysis"
              onClick={() => onTriggerAnalysis('start', Boolean(report || ['FAILED', 'ABANDONED', 'CANCELLED'].includes(task?.status ?? '')))}
            >
              <Sparkles size={13} /> {report ? '重新匹配' : '自动匹配'}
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
          这次没能匹配。可回到「① 音乐与创意」核对歌词，或稍后重试，不影响继续拍摄。
          <details><summary>查看原因</summary>{task.error_code}：{task.progress_message || task.error_detail}</details>
        </div>
      )}
      {needsSync && <p className="mv-warn-text">人声与原曲可能没对齐，以下分工仅供参考。请试听原曲，必要时重新匹配。</p>}

      {expanded && (
        <>
          <div className="mv-lyrics-guide">
            <div><b>准备</b>　只需一首歌。有歌词可在「① 音乐与创意」每行贴一句，重复的副歌也要写全。保存后自动匹配，不用填秒数。</div>
            <div><b>试听</b>　→ 是人声先后，+ 是声音重叠。不同编号可能是同一个人。先听这句，再点「配人物」选照片。</div>
            <div><b>没对上？</b>　可以先跳过。核对歌词和录音是否同版，改好歌词再保存。听不清的合声不会强行分给某个人。</div>
          </div>
          {/* Lyrics are always read-only; voice overrides remain optional. */}
          <div className="mv-shell">
            <div className="mv-subpanel">
              <div className="mv-row" style={{ justifyContent: 'space-between' }}>
                <strong>逐句试听{displayLines.length ? ` · ${timedCount}/${displayLines.length} 句有时间建议` : ''}</strong>
                {report && activeDraft && (
                  <button
                    type="button"
                    className="btn-secondary"
                    data-testid="mv-load-analysis-suggestions"
                    onClick={loadSuggestionsIntoDraft}
                  >
                    {useCurrent ? '重新载入匹配建议' : '换用本次匹配建议'}
                  </button>
                )}
              </div>
              {displayLines.length === 0 ? (
                <p style={{ opacity: 0.72, fontSize: '0.82rem', margin: 0 }}>
                  {taskRunning ? '匹配完成后，歌词会出现在这里。' : '暂无逐句结果。纯音乐或没有歌词时可跳过。'}
                </p>
              ) : (
                <div className="mv-scroll-list" role="list" aria-label="逐句歌词时间列表">
                  {displayLines.map((ln, idx) => {
                    const startS = ln.start_sample != null ? ln.start_sample / sr : null;
                    const endS = ln.end_sample != null ? ln.end_sample / sr : null;
                    const stop = auditionEnd(ln, useCurrent ? report?.lyric_lines?.[idx] : undefined,
                      displayLines[idx + 1]?.start_sample);
                    const stopS = stop == null ? undefined : stop / sr;
                    const active = startS != null && stopS != null && playheadS >= startS && playheadS < stopS;
                    const match = matches[idx];
                    const voices = match.parts.map((ids) => ids.map(voiceLabel).join(' + ')).join(' → ');
                    return (
                      <div key={ln.line_id} className={`mv-lyric-row ${active ? 'active' : ''}`} role="listitem">
                        <div className="mv-row" style={{ justifyContent: 'space-between' }}>
                          <span className="mv-lyric-text">{ln.text}</span>
                          <div className="mv-row">
                            <span className="mv-badge">{match.timed ? `${fmtSec(startS)} – ${fmtSec(endS)}` : '未匹配'}</span>
                            {match.timed && stopS != null && endS != null && stopS > endS && (
                              <small>含拖音试听至 {fmtSec(stopS)}</small>
                            )}
                            {!!match.parts.length && (
                              <button type="button" className="btn-text" aria-label={`给第${idx + 1}句配人物`}
                                aria-pressed={focusLine === ln.line_id} onClick={() => setFocusLine(ln.line_id)}>
                                配人物
                              </button>
                            )}
                            {match.timed && startS != null && (
                              <button
                                type="button"
                                className="btn-text"
                                aria-label={`试听歌词第${idx + 1}句`}
                                onClick={() => onAuditionRange(startS, stopS)}
                              >
                                <Play size={12} /> 试听
                              </button>
                            )}
                          </div>
                        </div>
                        <small className={needsSync || match.uncertain ? 'mv-warn-text' : undefined}>
                          {!match.timed ? '没有可靠的起止时间，已跳过。'
                            : !voices ? '没听清谁在唱，暂不指派。'
                              : `${voices}${needsSync || match.uncertain ? ' · 部分不确定，请试听' : ''}`}
                        </small>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>

            <div className="mv-row">
              <strong>{focused ? `第 ${focusedIndex + 1} 句的人声` : '谁来唱？'}</strong>
              {focused && (
                <button type="button" className="btn-text" onClick={() => setFocusLine(null)}>显示全部声音</button>
              )}
              <button type="button" className="btn-secondary" onClick={() => {
                setFocusLine(null);
                updateCastEntry(`manual-${crypto.randomUUID()}`, { label: `歌手 ${allSingerIds.length + 1}` });
              }}><Plus size={13} /> 新增歌手</button>
            </div>
            {visibleSingerIds.length > 0 && (
              <small>不同声音片段可能是同一个人。选一次照片，所有用到这个声音的句子都会跟着变。</small>
            )}
            <div className="mv-cluster-grid" aria-label="为声音选择画面人物">
              {visibleSingerIds.map((sid) => {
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
                      ) : <strong>{voiceLabel(sid)}</strong>}
                      {cluster && (
                        <small style={{ opacity: 0.75 }}>
                          约 {cluster.total_duration_s.toFixed(1)} 秒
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

            <details className="mv-subpanel" onToggle={(event) => setEditVoices(event.currentTarget.open)}>
              <summary>调整谁在唱（可选）· {displaySpans.length} 段声音</summary>
              <div className="mv-row" style={{ justifyContent: 'space-between' }}>
                <strong>接唱、合唱与无词哼唱</strong>
                <button type="button" className="btn-secondary" onClick={addVocalSpan}>
                  <Plus size={13} /> 新增声部区间
                </button>
              </div>
              {!editVoices ? null : !displaySpans.length ? (
                <p style={{ opacity: 0.72, fontSize: '0.82rem', margin: 0 }}>
                  还没有听到可分配的声音。可以跳过，或补充你知道的分工。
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
            </details>
          </div>

          <div className="mv-row" style={{ justifyContent: 'space-between', paddingTop: 6, borderTop: '1px solid var(--border, #2e3340)' }}>
            <small style={{ opacity: 0.78 }}>
              {invalidTimes ? '有一段声音的结束时间早于开始时间。可在「调整谁在唱」中检查。'
                : lockedCount > 0 ? `已锁定的 ${lockedCount} 个镜头保持不变。` : '采用后保存歌词、演唱分工和当前镜头，不会自动开拍。'}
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
