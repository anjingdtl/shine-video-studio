"""Preserve explicitly authored editorial timecodes across render segments."""

import re
from itertools import combinations

# H3 renders one segment of 4 to 15 seconds.  The editorial cut table is the
# user's own timing; the render segments are derived from it and must cover
# it exactly, so both boundaries come from the same two numbers.
MIN_SEGMENT_S = 4.0
MAX_SEGMENT_S = 15.0
MIN_SEGMENT_MS = int(MIN_SEGMENT_S * 1000)
MAX_SEGMENT_MS = int(MAX_SEGMENT_S * 1000)


def editorial_timing_preview(
    brief: str,
    max_segment_s: float = MAX_SEGMENT_S,
    *,
    pre_roll_s: float = 0.0,
) -> dict | None:
    """Group an explicit cut table without changing its timestamps or creating jobs.

    ``max_segment_s`` is the project's per-shot ceiling (never above H3's own
    15-second maximum); it is the same cap the director prompt and the landed
    spec are checked against, so the computed segmentation cannot promise a
    shot the duration verdict would then reject.

    When ``pre_roll_s > 0`` (internal-cut continuity policy), every non-opening
    segment reserves ``pre_roll_s`` inside the physical generation ceiling so
    ``G = E + P`` always satisfies ``MIN_SEGMENT_S <= G <= max_segment_s``
    without silently inflating the user's cap.
    """
    max_segment_ms = int(min(MAX_SEGMENT_S, max_segment_s) * 1000)
    pre_roll_ms = max(0, round(float(pre_roll_s or 0.0) * 1000))
    min_story_ms = 2000 if pre_roll_ms > 0 else MIN_SEGMENT_MS
    brief = brief.replace("\r\n", "\n")
    table = re.search(r"(?m)^\|\s*#\s*\|\s*切点\s*\|\s*时长\s*\|[^\n]*\n"
                      r"\|[-: |]+\n((?:\|[^\n]+(?:\n|$))+)", brief)
    if not table:
        return None
    boundaries = [0]
    for index, line in enumerate(table[1].splitlines(), 1):
        row = re.match(r"\|\s*(\d+)\s*\|\s*(\d{1,2}\.\d{1,3})\s*\|\s*(\d{1,2}\.\d{1,3})s\s*\|", line)
        if not row or int(row[1]) != index:
            return None
        start, length = (round(float(row[i]) * 1000) for i in (2, 3))
        if start != boundaries[-1] or length <= 0:
            return None
        boundaries.append(start + length)
    count = len(boundaries) - 1
    if not 1 <= count <= 100:
        return None

    def _segment_valid(pos: int, story_ms: int) -> bool:
        pr = pre_roll_ms if pos > 0 else 0
        gen_ms = story_ms + pr
        return story_ms >= (min_story_ms if pos > 0 else MIN_SEGMENT_MS) and MIN_SEGMENT_MS <= gen_ms <= max_segment_ms

    options = []
    for first, second in combinations(range(1, count), 2):
        indices = (0, first, second, count)
        lengths = [boundaries[b] - boundaries[a] for a, b in zip(indices, indices[1:], strict=False)]
        if all(_segment_valid(pos, length) for pos, length in enumerate(lengths)):
            options.append((max(lengths) - min(lengths), indices))
    indices = min(options)[1] if options else ()
    if not indices:
        # A table that has no three-segment grouping still has a legal
        # grouping in most cases: two editorial shots, or a short table, are
        # common.  The crew is served one grouping; without it the model is
        # asked to invent an arithmetic the server then rejects.
        indices = _fallback_indices(boundaries, count, max_segment_ms, pre_roll_ms=pre_roll_ms)
    segments_out = []
    for seg_pos, (a, b) in enumerate(zip(indices, indices[1:], strict=False)):
        story_s = (boundaries[b] - boundaries[a]) / 1000
        seg_pr_s = round(pre_roll_ms / 1000, 3) if (seg_pos > 0 and pre_roll_ms > 0) else 0.0
        entry: dict = {
            "first_shot": a + 1,
            "last_shot": b,
            "duration_s": story_s,
        }
        if pre_roll_ms > 0:
            entry["effective_duration_s"] = story_s
            entry["pre_roll_s"] = seg_pr_s
            entry["generation_duration_s"] = round(story_s + seg_pr_s, 3)
        segments_out.append(entry)
    return {
        "editorial_shot_count": count,
        "cut_starts_s": [boundary / 1000 for boundary in boundaries[:-1]],
        "total_s": boundaries[-1] / 1000,
        **({"pre_roll_s": round(pre_roll_ms / 1000, 3)} if pre_roll_ms > 0 else {}),
        "segments": segments_out,
    }


def _fallback_indices(
    boundaries: list[int],
    count: int,
    max_segment_ms: int = MAX_SEGMENT_MS,
    *,
    pre_roll_ms: int = 0,
) -> tuple[int, ...]:
    """The best legal grouping when no three-segment grouping exists.

    The search minimises the longest render segment and prefers more segments
    when two groupings are equally balanced, so the result follows the
    editorial table as closely as H3's 4-to-15-second window allows.
    """
    memo: dict[tuple[int, int, bool], tuple[int, tuple[int, ...]] | None] = {}
    min_story_ms = 2000 if pre_roll_ms > 0 else MIN_SEGMENT_MS

    def solve(segments: int, start: int, is_first: bool):
        """The smallest achievable longest segment for shots[start:] in `segments` parts."""
        if start == count:
            return None
        pr = 0 if is_first else pre_roll_ms
        min_len = MIN_SEGMENT_MS if is_first else max(min_story_ms, MIN_SEGMENT_MS - pr)
        max_len = max_segment_ms - pr
        if max_len < min_len:
            return None
        if segments == 1:
            length = boundaries[count] - boundaries[start]
            if min_len <= length <= max_len:
                return (length + pr, (count,))
            return None
        key = (segments, start, is_first)
        if key in memo:
            return memo[key]
        best = None
        for cut in range(start + 1, count):
            length = boundaries[cut] - boundaries[start]
            if length < min_len:
                continue
            if length > max_len:
                break
            rest = solve(segments - 1, cut, False)
            if rest is None:
                continue
            candidate = (max(length + pr, rest[0]), (cut, *rest[1]))
            if best is None or candidate[0] < best[0]:
                best = candidate
        memo[key] = best
        return best

    candidates = []
    for segments in range(1, count + 1):
        result = solve(segments, 0, True)
        if result is not None:
            candidates.append((result[0], -segments, result[1]))
    if not candidates:
        return ()
    best = min(candidates)
    return (0, *best[2])


def editorial_shot_lengths(timing: dict) -> list[float]:
    """The length of every editorial shot, in table order."""
    starts = list(timing["cut_starts_s"]) + [timing["total_s"]]
    return [round(end - start, 3) for start, end in zip(starts, starts[1:], strict=False)]


def editorial_timing_blocker(timing: dict, max_segment_s: float = MAX_SEGMENT_S) -> dict | None:
    """Why an editorial cut table cannot become H3 render segments, if it cannot.

    Some cut tables have no legal grouping at all: a 1.7 second shot cannot be
    a render segment, and merging it with a neighbour produces a segment that
    is not 4 to 15 seconds.  Asking a model to satisfy such a table is asking
    the impossible, so the run is refused with the real reason instead of a
    contract rejection the model could never repair.
    """
    if timing.get("segments"):
        return None
    lengths = editorial_shot_lengths(timing)
    return {
        "code": "EDITORIAL_TIMING_UNGROUPABLE",
        "editorial_shot_count": timing["editorial_shot_count"],
        "editorial_shot_lengths_s": lengths,
        "total_s": timing["total_s"],
        "min_segment_s": MIN_SEGMENT_S,
        "max_segment_s": min(MAX_SEGMENT_S, max_segment_s),
        "shortest_shot_s": min(lengths) if lengths else None,
        "longest_shot_s": max(lengths) if lengths else None,
    }


def editorial_timing_plan(timing: dict, beat_ids: list[str] | None = None) -> dict:
    """The exact render-segment recipe the crew must emit.

    The plan is computed, not negotiated: the server checks the director's
    plan against this same arithmetic, so giving the crew the finished
    numbers is the only way for the model and the server to agree.  When the
    beat ids are known they are resolved here, because a segment's opening
    beat and every internal cut are addressed by beat id.
    """
    if len(beat_ids or []) != timing["editorial_shot_count"]:
        beat_ids = None
    starts = timing["cut_starts_s"]
    segments = []
    for index, segment in enumerate(timing["segments"], 1):
        first, last = segment["first_shot"], segment["last_shot"]
        segment_start = starts[first - 1]
        cuts = []
        for shot_no in range(first + 1, last + 1):
            cuts.append({
                "editorial_shot": shot_no,
                "beat_id": beat_ids[shot_no - 1] if beat_ids else None,
                "start_s": round(starts[shot_no - 1] - segment_start, 3),
            })
        segments.append({
            "index": index,
            "editorial_shots": [first, last],
            "opening_beat_id": beat_ids[first - 1] if beat_ids else None,
            "beat_ids": [beat_ids[first - 1], beat_ids[last - 1]] if beat_ids else None,
            "duration_s": segment["duration_s"],
            "segment_start_s": segment_start,
            "cuts": cuts,
        })
    return {
        "total_s": timing["total_s"],
        "editorial_shot_count": timing["editorial_shot_count"],
        "editorial_shot_lengths_s": editorial_shot_lengths(timing),
        "segment_count": len(segments),
        "segments": segments,
        "beat_ids": list(beat_ids) if beat_ids else None,
    }
