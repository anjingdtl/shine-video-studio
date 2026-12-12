import { describe, expect, it } from 'vitest';
import type { MVLyricLine, MVVocalSpan } from '../mv/api';
import { auditionEnd, lyricVoices } from '../mv/lyricVoices';

// Known sample-clock fixtures, not a claim of acoustic recognition accuracy.
const clock = 48000;
const frame = clock / 24;
const line: MVLyricLine = {
  line_id: 'one', text: '晚风', origin: 'forced_alignment', start_sample: 0, end_sample: clock,
};
function voice(start: number, end: number, ...ids: string[]): MVVocalSpan {
  return {
    span_id: `${start}-${ids.join('-')}`, start_sample: start, end_sample: end,
    singer_ids: ids, vocal_role: ids.length > 1 ? 'overlap' : 'lead',
  };
}

describe('MV read-only lyric captions on the master clock', () => {
  it('plays the detected held note, without stretching lyrics or including a different verse', () => {
    const suggestion = { ...line, held_tail_suggestion_sample: 70000 };
    expect(auditionEnd(line, suggestion)).toBe(70000);
    expect(auditionEnd(line, suggestion, 58000)).toBe(58000);
    expect(auditionEnd(line, { ...suggestion, line_id: 'other' })).toBe(clock);
    expect(auditionEnd({ ...line, user_overridden: true }, suggestion)).toBe(clock);
    expect(auditionEnd(line, undefined)).toBe(clock);
    expect(line.end_sample).toBe(clock);
  });
  it('keeps repeated occurrences independent and excludes the next singer at the end boundary', () => {
    const repeat = { ...line, line_id: 'two', start_sample: clock, end_sample: 2 * clock };
    const spans = [voice(clock, 2 * clock, 'B'), voice(0, clock, 'A')];
    expect(lyricVoices(line, spans, frame)).toEqual({ timed: true, uncertain: false, parts: [['A']] });
    expect(lyricVoices(repeat, spans, frame).parts).toEqual([['B']]);
  });
  it('distinguishes a handoff, a real shared phrase and explicit harmony', () => {
    expect(lyricVoices(line, [voice(0, 24000, 'A'), voice(24000, clock, 'B')], frame).parts)
      .toEqual([['A'], ['B']]);
    expect(lyricVoices(line, [voice(12000, clock, 'B'), voice(0, 36000, 'A')], frame).parts)
      .toEqual([['A'], ['A', 'B'], ['B']]);
    expect(lyricVoices(line, [voice(0, clock, 'A', 'B')], frame).parts).toEqual([['A', 'B']]);
  });
  it('does not turn a one-sample overlap into a duet or erase a short final line', () => {
    const spans = [voice(0, 24001, 'A'), voice(24000, clock, 'B')];
    expect(lyricVoices(line, spans, frame)).toEqual({ timed: true, uncertain: true, parts: [['A'], ['B']] });
    const tail = { ...line, start_sample: clock - 480 };
    expect(lyricVoices(tail, spans, frame).parts).toEqual([['B']]);
    expect(lyricVoices(line, [voice(0, clock, 'A'), voice(clock - 1, 2 * clock, 'B')], frame).parts)
      .toEqual([['A']]);
  });
  it('uses actual aligned words rather than the silent space between them', () => {
    const words = [
      { word_id: 'a', text: '晚', start_sample: 0, end_sample: 12000 },
      { word_id: 'b', text: '风', start_sample: 36000, end_sample: clock },
    ];
    const spans = [voice(0, 12000, 'A'), voice(12000, 36000, 'B'), voice(36000, clock, 'A')];
    expect(lyricVoices({ ...line, words }, spans, frame)).toEqual({ timed: true, uncertain: false, parts: [['A']] });
  });
  it('does not invent a singer or time when timing, confidence or lyrics are missing', () => {
    const rejected = { ...voice(0, clock, 'A'), uncertainty_reason: 'low_energy' };
    expect(lyricVoices(line, [rejected], frame)).toEqual({ timed: true, uncertain: true, parts: [] });
    expect(lyricVoices(line, [{ ...voice(0, clock, 'A'), overlap_suspected: true }], frame).parts).toEqual([]);
    expect(lyricVoices(line, [voice(0, 24000, 'B')], frame).uncertain).toBe(true);
    expect(lyricVoices({ ...line, warnings: ['low_coverage'] }, [voice(0, clock, 'A')], frame).uncertain).toBe(true);
    for (const bad of [{ text: '' }, { end_sample: 0 }, { start_sample: null }, { end_sample: null }]) {
      expect(lyricVoices({ ...line, ...bad }, [voice(0, clock, 'A')], frame))
        .toEqual({ timed: false, uncertain: true, parts: [] });
    }
  });
  it('honours an existing manual override but never changes the adopted voice intervals', () => {
    const spans = [voice(0, clock, 'A'), { ...voice(12000, 36000, 'B'), user_overridden: true }];
    const before = structuredClone(spans);
    expect(lyricVoices(line, spans, frame).parts).toEqual([['A'], ['B'], ['A']]);
    expect(spans).toEqual(before);
  });
});
