import type { MVLyricLine, MVVocalSpan } from './api';

/** The aligner may identify a sustained vocal after the last word. Include it
 * in playback only; it is not proof of a word boundary or singer identity. */
export function auditionEnd(line: MVLyricLine, suggestion?: MVLyricLine, nextStart?: number | null) {
  const end = line.end_sample;
  if (end == null || line.user_overridden || !suggestion?.held_tail_suggestion_sample
    || line.line_id !== suggestion.line_id || line.text !== suggestion.text
    || line.start_sample !== suggestion.start_sample || end !== suggestion.end_sample) return end;
  return Math.max(end, Math.min(suggestion.held_tail_suggestion_sample, nextStart ?? Infinity));
}

/**
 * Read-only caption for a line, not a new assignment. The editable/adopted
 * vocal_spans remain the only input to the shot compiler. Never join on text:
 * repeated refrains are distinct occurrences on the master's sample clock.
 */
export function lyricVoices(line: MVLyricLine, spans: MVVocalSpan[], samplesPerFrame: number) {
  const start = line.start_sample;
  const end = line.end_sample;
  const parts: string[][] = [];
  if (start == null || end == null || end <= start || !line.text.trim()) {
    return { timed: false, uncertain: true, parts };
  }
  const inLine = spans.filter((s) => s.start_sample < end && s.end_sample > start);
  const words = (line.words ?? []).filter((w) => w.end_sample > w.start_sample);
  const bounds = [...new Set([start, end, ...inLine.flatMap((s) => [
    Math.max(start, s.start_sample), Math.min(end, s.end_sample),
  ])])].sort((a, b) => a - b);
  let uncertain = Boolean(line.warnings?.length);
  for (let i = 1; i < bounds.length; i++) {
    const a = bounds[i - 1];
    const b = bounds[i];
    // A musical break between two aligned words isn't a lyric.
    const sung = words.filter((w) => w.start_sample < b && w.end_sample > a);
    if (words.length && !sung.length) continue;
    const covering = inLine.filter((s) => s.start_sample <= a && s.end_sample >= b);
    const edited = covering.filter((s) => s.user_overridden);
    const active = edited.length ? edited : covering;
    const named = active.filter((s) => s.vocal_role !== 'unknown' && s.vocal_role !== 'instrumental'
      && !s.uncertainty_reason && !s.overlap_suspected && s.singer_ids.length);
    if (!named.length || named.length !== active.length) uncertain = true;
    if (!named.length) continue;

    // A sub-frame intersection at a cut is not evidence of a duet. Keep a
    // whole short line, a whole word and explicit multi-voice assignments.
    if (b - a < samplesPerFrame && b - a < end - start
      && !sung.some((w) => w.start_sample >= a && w.end_sample <= b)
      && !named.some((s) => s.singer_ids.length > 1)) {
      uncertain = true;
      continue;
    }
    const ids = [...new Set(named.flatMap((s) => s.singer_ids))].sort();
    const prev = parts.at(-1);
    if (!prev || prev.length !== ids.length || ids.some((id, j) => prev[j] !== id)) parts.push(ids);
  }
  return { timed: true, uncertain: uncertain || !parts.length, parts };
}
