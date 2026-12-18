"""Deterministic inter-shot continuity seam analysis and safe overlap trimming.

Reads only real decoded media frames via FFmpeg (no ML models, no database
locks).  Measures boundary pixel MAE, luminance delta, and warm-cool shift
across consecutive cuts, removes duplicated anchored opening frames or
continuity backtrack overlaps on ``last_frame`` joins, and returns structured
telemetry for ``edit_rules["seam_report"]``.
"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_PROBE_WIDTH = 96
_PROBE_HEIGHT = 54
_PROBE_FRAME_BYTES = _PROBE_WIDTH * _PROBE_HEIGHT * 3

_MAX_AUTO_TRIM_S = 1.5
_MIN_REMAINING_S = 2.0
_DIALOGUE_HEAD_BUFFER_S = 0.3

# Rule A: MiniMaxH3AddGuide(frame_idx=0) anchors f000 to prev[-1]; skip exact/near-frozen
# duplicate guide frames at cut entry (bounded by _MAX_ANCHOR_SKIP_FRAMES).
_ANCHOR_MATCH_MAE_THRESHOLD = 12.0
_ANCHOR_STATIC_DELTA_THRESHOLD = 2.5
_MAX_ANCHOR_SKIP_FRAMES = 4

# Rule B: Legacy/soft last_frame clips may rewind into prev and catch up to prev[-1].
_BACKTRACK_IMPROVEMENT_MARGIN = 5.0
_BACKTRACK_MATCH_MAE_CEILING = 20.0

# Rule C: Internal-cut pre-roll (last_frame + boundary_kind="internal_cut", pre_roll_s > 0).
# Detect the real decoded hard-cut frame around planned_pre_roll_s; never blind-cut
# fixed 0.5s when no reliable hard cut is observed (e.g. dissolve, flash, or huge drift).

# Held tail: a shot that continues the previous one opens on that take's own final latent rows
# (held_tail_frames in the frozen request).  They render the previous shot's last frames again
# exactly, so the head they form is a known duplicate: it is cut at its known length, and on an
# internal-cut shot the pre-roll after it is still looked for by Rule C.
_PREROLL_SEARCH_BEFORE_S = 0.35
_PREROLL_SEARCH_AFTER_S = 0.90
_PREROLL_MAX_DEVIATION_S = 0.85
_PREROLL_CUT_MIN_MAE = 18.0
_PREROLL_CUT_STRONG_MAE = 35.0
_PREROLL_CUT_MIN_HIST_L1 = 0.45
_PREROLL_CUT_MIN_PEAK_RATIO = 2.8
_PREROLL_CUT_MIN_NEIGHBOR_RATIO = 1.6
_PREROLL_CUT_MIN_DEPARTURE_MAE = 16.0
_PREROLL_DIALOGUE_GUARD_S = 0.05


@dataclass(frozen=True)
class SeamAnalysis:
    boundary_index: int
    prev_shot_id: str | None
    curr_shot_id: str | None
    continuity_mode: str
    status: str  # "measured" | "unavailable"
    boundary_mae_raw: float | None = None
    boundary_mae_trimmed: float | None = None
    prev_end_rgb: tuple[float, float, float] | None = None
    curr_start_rgb_raw: tuple[float, float, float] | None = None
    curr_start_rgb_trimmed: tuple[float, float, float] | None = None
    delta_luma_raw: float | None = None
    delta_luma_trimmed: float | None = None
    delta_warmth_raw: float | None = None
    delta_warmth_trimmed: float | None = None
    recommended_in_s: float = 0.0
    trimmed_frames: int = 0
    trim_reason: str | None = None
    backtrack_detected: bool = False
    boundary_kind: str | None = None
    planned_pre_roll_s: float | None = None
    detected_cut_frame: int | None = None
    detected_cut_s: float | None = None
    cut_deviation_s: float | None = None
    cut_confidence: float | None = None
    preroll_status: str | None = None
    held_tail_frames: int = 0

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "boundary_index": self.boundary_index,
            "prev_shot_id": self.prev_shot_id,
            "curr_shot_id": self.curr_shot_id,
            "continuity_mode": self.continuity_mode,
            "status": self.status,
            "boundary_mae_raw": self.boundary_mae_raw,
            "boundary_mae_trimmed": self.boundary_mae_trimmed,
            "prev_end_rgb": list(self.prev_end_rgb) if self.prev_end_rgb else None,
            "curr_start_rgb_raw": list(self.curr_start_rgb_raw) if self.curr_start_rgb_raw else None,
            "curr_start_rgb_trimmed": list(self.curr_start_rgb_trimmed) if self.curr_start_rgb_trimmed else None,
            "delta_luma_raw": self.delta_luma_raw,
            "delta_luma_trimmed": self.delta_luma_trimmed,
            "delta_warmth_raw": self.delta_warmth_raw,
            "delta_warmth_trimmed": self.delta_warmth_trimmed,
            "recommended_in_s": self.recommended_in_s,
            "trimmed_frames": self.trimmed_frames,
            "trim_reason": self.trim_reason,
            "backtrack_detected": self.backtrack_detected,
        }
        if self.boundary_kind is not None:
            payload["boundary_kind"] = self.boundary_kind
        if self.planned_pre_roll_s is not None:
            payload["planned_pre_roll_s"] = self.planned_pre_roll_s
        if self.detected_cut_frame is not None:
            payload["detected_cut_frame"] = self.detected_cut_frame
        if self.detected_cut_s is not None:
            payload["detected_cut_s"] = self.detected_cut_s
        if self.cut_deviation_s is not None:
            payload["cut_deviation_s"] = self.cut_deviation_s
        if self.cut_confidence is not None:
            payload["cut_confidence"] = self.cut_confidence
        if self.preroll_status is not None:
            payload["preroll_status"] = self.preroll_status
        if self.held_tail_frames:
            payload["held_tail_frames"] = self.held_tail_frames
        return payload


def _decode_rgb_frames(
    path: Path,
    *,
    ffmpeg_path: str,
    sseof_s: float | None = None,
    duration_s: float | None = None,
) -> list[bytes]:
    executable = shutil.which(ffmpeg_path)
    if not executable or not path.is_file():
        return []
    cmd = [executable, "-v", "error", "-nostdin"]
    if sseof_s is not None:
        cmd += ["-sseof", f"{sseof_s:.3f}"]
    cmd += ["-i", str(path)]
    if duration_s is not None:
        cmd += ["-t", f"{duration_s:.3f}"]
    cmd += [
        "-vf",
        f"scale={_PROBE_WIDTH}:{_PROBE_HEIGHT}",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-",
    ]
    try:
        completed = subprocess.run(cmd, capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if completed.returncode != 0 or len(completed.stdout) < _PROBE_FRAME_BYTES:
        return []
    count = len(completed.stdout) // _PROBE_FRAME_BYTES
    return [completed.stdout[i * _PROBE_FRAME_BYTES : (i + 1) * _PROBE_FRAME_BYTES] for i in range(count)]


def _mean_rgb(frame: bytes) -> tuple[float, float, float]:
    pixels = _PROBE_WIDTH * _PROBE_HEIGHT
    r = sum(frame[0::3]) / pixels
    g = sum(frame[1::3]) / pixels
    b = sum(frame[2::3]) / pixels
    return (round(r, 1), round(g, 1), round(b, 1))


def _luma(rgb: tuple[float, float, float]) -> float:
    return 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]


def _warmth(rgb: tuple[float, float, float]) -> float:
    return rgb[0] - rgb[2]


def _mae(a: bytes, b: bytes) -> float:
    return sum(abs(x - y) for x, y in zip(a, b, strict=True)) / len(a)


def _hist_l1(a: bytes, b: bytes) -> float:
    """Normalized 16-bin RGB histogram L1 distance in [0.0, 6.0]."""
    ha = [0] * 48
    hb = [0] * 48
    pixels = _PROBE_WIDTH * _PROBE_HEIGHT
    for i in range(0, len(a), 3):
        ha[a[i] >> 4] += 1
        ha[16 + (a[i + 1] >> 4)] += 1
        ha[32 + (a[i + 2] >> 4)] += 1
        hb[b[i] >> 4] += 1
        hb[16 + (b[i + 1] >> 4)] += 1
        hb[32 + (b[i + 2] >> 4)] += 1
    return sum(abs(x - y) for x, y in zip(ha, hb, strict=True)) / float(pixels)


def _detect_preroll_hard_cut(
    curr_frames: list[bytes],
    *,
    eff_fps: float,
    planned_pre_roll_s: float,
    curr_duration_s: float,
    first_dialogue_start_s: float | None = None,
    first_story_cut_s: float | None = None,
) -> tuple[int | None, float | None, float | None, float | None, str]:
    """Detect the real hard-cut frame terminating technical pre-roll around ``planned_pre_roll_s``.

    Returns ``(frame_idx, cut_s, deviation_s, confidence, status)``.
    Never blind-cuts when no sharp persistent hard cut is observed (e.g. dissolve,
    transient flash, continuous motion, excessive deviation, or dialogue overlap).
    """
    n = len(curr_frames)
    if n < 6:
        return None, None, None, None, "cut_not_detected_kept_raw"

    # Compute adjacent frame pixel MAE across decoded head window.
    diffs = [0.0] + [_mae(curr_frames[t], curr_frames[t - 1]) for t in range(1, n)]

    min_s = max(0.10, planned_pre_roll_s - _PREROLL_SEARCH_BEFORE_S)
    max_s = min(
        planned_pre_roll_s + _PREROLL_SEARCH_AFTER_S,
        max(0.0, curr_duration_s - _MIN_REMAINING_S),
    )
    if first_story_cut_s is not None:
        max_s = min(max_s, max(0.0, float(first_story_cut_s) - 0.30))

    lo = max(2, int(round(min_s * eff_fps)))
    hi = min(n - 3, int(round(max_s * eff_fps)))
    if hi < lo:
        return None, None, None, None, "cut_not_detected_kept_raw"

    candidates: list[tuple[float, float, int, float]] = []
    for t in range(lo, hi + 1):
        d = diffs[t]
        if d < _PREROLL_CUT_MIN_MAE:
            continue
        hist_d = _hist_l1(curr_frames[t], curr_frames[t - 1])
        if hist_d < _PREROLL_CUT_MIN_HIST_L1 and d < _PREROLL_CUT_STRONG_MAE:
            continue
        neighbors = [diffs[k] for k in range(max(1, t - 3), min(n, t + 4)) if k != t]
        if not neighbors:
            continue
        ordered_nb = sorted(neighbors)
        med_nb = ordered_nb[len(ordered_nb) // 2]
        max_nb = ordered_nb[-1]
        peak_ratio = d / max(med_nb, 1.5)
        if peak_ratio < _PREROLL_CUT_MIN_PEAK_RATIO or d <= max_nb * _PREROLL_CUT_MIN_NEIGHBOR_RATIO:
            continue
        # Reject transient flashes: new shot must persist past t+2 and diverge from t-1.
        post_persist = _mae(curr_frames[t + 2], curr_frames[t - 1])
        post_settle = _mae(curr_frames[t + 2], curr_frames[t])
        if post_persist < 0.65 * d or post_settle > 0.65 * d:
            continue
        # Must depart meaningfully from the inherited opening frame f[0].
        if _mae(curr_frames[t], curr_frames[0]) < _PREROLL_CUT_MIN_DEPARTURE_MAE:
            continue
        cut_s = round(t / eff_fps, 3)
        dev = abs(cut_s - planned_pre_roll_s)
        conf = round(min(1.0, (peak_ratio / 6.0) * 0.6 + min(1.0, hist_d / 1.5) * 0.4), 3)
        candidates.append((dev, -conf, t, conf))

    if not candidates:
        # Distinguish gradual dissolve/morph from no transition.
        window_diffs = diffs[lo : hi + 1]
        gradual_frames = sum(1 for val in window_diffs if val >= 2.0)
        end_depart = _mae(curr_frames[min(hi + 2, n - 1)], curr_frames[0])
        if gradual_frames >= 4 and end_depart >= _PREROLL_CUT_MIN_DEPARTURE_MAE:
            return None, None, None, 0.0, "dissolve_detected_kept_raw"
        return None, None, None, 0.0, "cut_not_detected_kept_raw"

    candidates.sort()
    best_dev, _neg_conf, best_t, best_conf = candidates[0]
    cut_s = round(best_t / eff_fps, 3)
    deviation_s = round(cut_s - planned_pre_roll_s, 3)
    if abs(deviation_s) > _PREROLL_MAX_DEVIATION_S + 1e-6:
        return best_t, cut_s, deviation_s, best_conf, "deviation_too_large_kept_raw"
    if first_dialogue_start_s is not None and cut_s > float(first_dialogue_start_s) - _PREROLL_DIALOGUE_GUARD_S:
        return best_t, cut_s, deviation_s, best_conf, "skipped_dialogue_protection"
    return best_t, cut_s, deviation_s, best_conf, "trimmed_at_detected_cut"


def analyze_continuity_seam(
    prev_video: Path,
    curr_video: Path,
    *,
    boundary_index: int = 1,
    prev_shot_id: str | None = None,
    curr_shot_id: str | None = None,
    continuity_mode: str = "cut",
    boundary_kind: str | None = None,
    planned_pre_roll_s: float = 0.0,
    curr_duration_s: float = 0.0,
    held_tail_frames: int = 0,
    curr_fps: float = 24.0,
    first_dialogue_start_s: float | None = None,
    first_story_cut_s: float | None = None,
    user_locked_cut: bool = False,
    ffmpeg_path: str = "ffmpeg",
) -> SeamAnalysis:
    """Measure boundary continuity metrics and compute a safe ``in_s`` trim if needed."""
    eff_fps = float(curr_fps) if curr_fps and curr_fps > 0 else 24.0
    # A held tail is the previous take's own final rows, rendered again exactly.  Its length is
    # known, so the head it forms is cut at that length and never searched for.
    held_frames = max(0, int(held_tail_frames or 0))
    held_seconds = round(held_frames / eff_fps, 3)
    is_internal_cut = (
        continuity_mode == "last_frame"
        and str(boundary_kind or "").strip().lower() == "internal_cut"
        and float(planned_pre_roll_s or 0.0) > 0.0
    )
    planned_p = round(float(planned_pre_roll_s or 0.0), 3) if is_internal_cut else None
    prev_frames = _decode_rgb_frames(prev_video, ffmpeg_path=ffmpeg_path, sseof_s=-0.5)
    min_window = (
        max(2.0, float(planned_pre_roll_s) + _PREROLL_SEARCH_AFTER_S + 0.35)
        if is_internal_cut
        else max(0.5, _MAX_AUTO_TRIM_S + 0.25)
    )
    head_window_s = min(min_window, curr_duration_s if curr_duration_s > 0 else min_window)
    curr_frames = _decode_rgb_frames(curr_video, ffmpeg_path=ffmpeg_path, duration_s=head_window_s)
    if not prev_frames or not curr_frames:
        return SeamAnalysis(
            boundary_index=boundary_index,
            prev_shot_id=prev_shot_id,
            curr_shot_id=curr_shot_id,
            continuity_mode=continuity_mode,
            status="unavailable",
            boundary_kind=boundary_kind if is_internal_cut else None,
            planned_pre_roll_s=planned_p,
            preroll_status="unavailable" if is_internal_cut else None,
            held_tail_frames=held_frames,
        )

    prev_end = prev_frames[-1]
    prev_rgb = _mean_rgb(prev_end)
    curr_rgb_raw = _mean_rgb(curr_frames[0])
    mae_raw = round(_mae(curr_frames[0], prev_end), 2)
    d_luma_raw = round(_luma(curr_rgb_raw) - _luma(prev_rgb), 2)
    d_warmth_raw = round(_warmth(curr_rgb_raw) - _warmth(prev_rgb), 2)

    trimmed_frames = 0
    recommended_in_s = 0.0
    trim_reason: str | None = None
    backtrack_detected = False
    detected_cut_frame: int | None = None
    detected_cut_s: float | None = None
    cut_deviation_s: float | None = None
    cut_confidence: float | None = None
    preroll_status: str | None = None

    if is_internal_cut:
        det_frame, det_s, dev_s, conf, status = _detect_preroll_hard_cut(
            curr_frames,
            eff_fps=eff_fps,
            planned_pre_roll_s=float(planned_pre_roll_s),
            curr_duration_s=curr_duration_s,
            first_dialogue_start_s=first_dialogue_start_s,
            first_story_cut_s=first_story_cut_s,
        )
        detected_cut_frame = det_frame
        detected_cut_s = det_s
        cut_deviation_s = dev_s
        cut_confidence = conf
        if user_locked_cut:
            preroll_status = "user_locked_cut"
            trim_reason = "preroll_user_locked_cut"
        elif status == "trimmed_at_detected_cut" and det_frame is not None and det_s is not None:
            preroll_status = status
            trimmed_frames = det_frame
            recommended_in_s = det_s
            trim_reason = "trim_internal_cut_preroll"
        else:
            preroll_status = status
            trim_reason = f"preroll_{status}"
            if held_frames and curr_duration_s - held_seconds >= _MIN_REMAINING_S:
                # The pre-roll stays for review, but the held tail ahead of it repeats frames the
                # previous shot already delivered: that head is never kept.
                trimmed_frames = held_frames
                recommended_in_s = held_seconds
                trim_reason = "trim_held_tail"
    elif (held_frames and not user_locked_cut
          and curr_duration_s - held_seconds >= _MIN_REMAINING_S):
        # An unbroken continuation opens on the previous take's own final rows: a duplicate of what
        # the previous shot already delivered, cut at its known length.
        trimmed_frames = held_frames
        recommended_in_s = held_seconds
        trim_reason = "trim_held_tail"
        preroll_status = "held_tail_trimmed"
    elif continuity_mode == "last_frame" and not user_locked_cut and curr_duration_s > _MIN_REMAINING_S:
        max_trim_s = min(_MAX_AUTO_TRIM_S, max(0.0, curr_duration_s - _MIN_REMAINING_S))
        if first_dialogue_start_s is not None:
            max_trim_s = min(max_trim_s, max(0.0, float(first_dialogue_start_s) - _DIALOGUE_HEAD_BUFFER_S))
        max_trim_frames = min(len(curr_frames) - 1, int(max_trim_s * eff_fps))
        if max_trim_frames >= 1:
            if mae_raw <= _ANCHOR_MATCH_MAE_THRESHOLD:
                skip_limit = min(_MAX_ANCHOR_SKIP_FRAMES, max_trim_frames)
                skip = 1
                while skip < skip_limit:
                    if (
                        _mae(curr_frames[skip], prev_end) <= _ANCHOR_MATCH_MAE_THRESHOLD
                        and _mae(curr_frames[skip], curr_frames[skip - 1]) < _ANCHOR_STATIC_DELTA_THRESHOLD
                    ):
                        skip += 1
                    else:
                        break
                trimmed_frames = skip
                recommended_in_s = round(skip / eff_fps, 3)
                trim_reason = "dedupe_anchored_opening_frame"
            else:
                maes = [_mae(curr_frames[t], prev_end) for t in range(max_trim_frames + 1)]
                best_t = min(range(len(maes)), key=lambda idx: maes[idx])
                if (
                    best_t >= 2
                    and maes[best_t] + _BACKTRACK_IMPROVEMENT_MARGIN < maes[0]
                    and maes[best_t] <= _BACKTRACK_MATCH_MAE_CEILING
                ):
                    skip = min(best_t + 1, max_trim_frames)
                    trimmed_frames = skip
                    recommended_in_s = round(skip / eff_fps, 3)
                    trim_reason = "trim_continuity_backtrack"
                    backtrack_detected = True

    idx_after = min(trimmed_frames, len(curr_frames) - 1)
    curr_rgb_trimmed = _mean_rgb(curr_frames[idx_after])
    mae_trimmed = round(_mae(curr_frames[idx_after], prev_end), 2)
    d_luma_trimmed = round(_luma(curr_rgb_trimmed) - _luma(prev_rgb), 2)
    d_warmth_trimmed = round(_warmth(curr_rgb_trimmed) - _warmth(prev_rgb), 2)

    return SeamAnalysis(
        boundary_index=boundary_index,
        prev_shot_id=prev_shot_id,
        curr_shot_id=curr_shot_id,
        continuity_mode=continuity_mode,
        status="measured",
        boundary_mae_raw=mae_raw,
        boundary_mae_trimmed=mae_trimmed,
        prev_end_rgb=prev_rgb,
        curr_start_rgb_raw=curr_rgb_raw,
        curr_start_rgb_trimmed=curr_rgb_trimmed,
        delta_luma_raw=d_luma_raw,
        delta_luma_trimmed=d_luma_trimmed,
        delta_warmth_raw=d_warmth_raw,
        delta_warmth_trimmed=d_warmth_trimmed,
        recommended_in_s=recommended_in_s,
        trimmed_frames=trimmed_frames,
        trim_reason=trim_reason,
        backtrack_detected=backtrack_detected,
        boundary_kind=boundary_kind if is_internal_cut else None,
        planned_pre_roll_s=planned_p,
        detected_cut_frame=detected_cut_frame,
        detected_cut_s=detected_cut_s,
        cut_deviation_s=cut_deviation_s,
        cut_confidence=cut_confidence,
        preroll_status=preroll_status,
        held_tail_frames=held_frames,
    )


def apply_seam_analysis_to_edl(
    clips: list[dict[str, Any]],
    *,
    jobs_by_id: dict[str, Any],
    paths_by_artifact_id: dict[str, Path],
    fps_by_artifact_id: dict[str, float] | None = None,
    locked_shot_ids: set[str] | frozenset[str] = frozenset(),
    ffmpeg_path: str = "ffmpeg",
) -> list[dict[str, Any]]:
    """Inspect all adjacent cuts in an EDL, trim safe overlaps on ``last_frame``, return telemetry.

    A clip whose take opened on a held tail gets ``held_tail_s``: how many seconds of its cut head
    sat ahead of the shot's own timeline.  The subtitles, whose lines are written on that timeline,
    read that number instead of guessing.
    """
    report: list[dict[str, Any]] = []
    if len(clips) < 2:
        return report
    fps_map = fps_by_artifact_id or {}
    for index in range(1, len(clips)):
        prev_clip = clips[index - 1]
        curr_clip = clips[index]
        prev_job = jobs_by_id.get(prev_clip.get("job_id"))
        curr_job = jobs_by_id.get(curr_clip.get("job_id"))
        prev_path = paths_by_artifact_id.get(prev_clip.get("artifact_id"))
        curr_path = paths_by_artifact_id.get(curr_clip.get("artifact_id"))
        if prev_job is None or curr_job is None or prev_path is None or curr_path is None:
            continue
        request = curr_job.request or {}
        spec = request.get("shot_spec") or {}
        continuity = spec.get("continuity") or {}
        mode = str(continuity.get("mode") or "cut").lower()
        b_kind = str(continuity.get("boundary_kind") or "").strip().lower() or None
        planned_pre = float(continuity.get("pre_roll_s") or 0.0)
        # Historical native Comfy takes declared the duplicate head in the shot spec.
        # Mie carries the same head but must name the actual preceding take and its
        # original tail checksum. Neither mock nor old Tela HTTP has a native head.
        provider = str(getattr(curr_job, "provider", "comfyui") or "comfyui")
        declared_frames = int(continuity.get("held_tail_frames") or 0)
        held_frames = declared_frames if provider == "comfyui" else 0
        if provider == "tela":
            from shine.tela.mie_graph import is_mie_tela_protocol

            hold = request.get("hold_latent")
            if (
                is_mie_tela_protocol(request.get("tela_runtime"))
                and isinstance(hold, dict)
                and hold.get("frames") == declared_frames
                and hold.get("source_job_id") == prev_clip.get("job_id")
                and hold.get("sha256")
                and hold.get("sha256") == getattr(prev_job, "tail_latent_sha256", None)
            ):
                held_frames = declared_frames
        held_seconds = round(held_frames / float(fps_map.get(curr_clip.get("artifact_id") or "") or 24.0), 3)
        dialogue = sorted(
            (line for line in (spec.get("dialogue") or []) if isinstance(line, dict)),
            key=lambda row: float(row.get("start_s") or 0.0),
        )
        first_dialogue = float(dialogue[0]["start_s"]) if dialogue else None
        story_cuts = sorted(
            float(c["start_s"])
            for c in (spec.get("internal_cuts") or [])
            if isinstance(c, dict) and c.get("start_s") is not None
        )
        first_story_cut = story_cuts[0] if story_cuts else None
        shot_id = str(curr_clip.get("shot_id") or curr_job.shot_id)
        analysis = analyze_continuity_seam(
            prev_path,
            curr_path,
            boundary_index=index,
            prev_shot_id=str(prev_clip.get("shot_id") or prev_job.shot_id),
            curr_shot_id=shot_id,
            continuity_mode=mode,
            boundary_kind=b_kind,
            planned_pre_roll_s=planned_pre,
            curr_duration_s=float(curr_clip.get("out_s") or 0.0),
            held_tail_frames=held_frames,
            curr_fps=float(fps_map.get(curr_clip.get("artifact_id") or "") or 24.0),
            first_dialogue_start_s=first_dialogue,
            first_story_cut_s=first_story_cut,
            user_locked_cut=shot_id in locked_shot_ids,
            ffmpeg_path=ffmpeg_path,
        )
        undetected = analysis.preroll_status not in {
            None, "trimmed_at_detected_cut", "user_locked_cut", "held_tail_trimmed",
        }
        if (
            analysis.status == "measured"
            and analysis.recommended_in_s > float(curr_clip.get("in_s") or 0.0)
            and float(curr_clip.get("out_s") or 0.0) - analysis.recommended_in_s >= _MIN_REMAINING_S
        ):
            curr_clip["in_s"] = analysis.recommended_in_s
            if analysis.trim_reason == "trim_internal_cut_preroll":
                note = (
                    f"；已按实测硬切点剪除 {analysis.recommended_in_s:.3f}s 技术预卷"
                    f"（第 {analysis.detected_cut_frame} 帧，计划 {planned_pre:.2f}s）"
                )
            elif analysis.trim_reason == "dedupe_anchored_opening_frame":
                note = f"；已跳过 {analysis.trimmed_frames} 帧接缝重复首帧"
            elif analysis.trim_reason == "trim_held_tail":
                note = f"；已剪除 {analysis.recommended_in_s:.3f}s 钉住续写的保留段"
                if undetected:
                    note += f"；未检出可靠预卷硬切（{analysis.preroll_status}），预卷保留原片待复核"
            else:
                note = f"；已修剪 {analysis.recommended_in_s:.3f}s 接缝回溯段"
            if held_frames and analysis.trim_reason in {"trim_internal_cut_preroll", "trim_held_tail"}:
                # How much of the cut head sat ahead of the shot's own timeline.  The subtitles
                # read this one number; nothing recomputes it from the frames.
                curr_clip["held_tail_s"] = held_seconds
            curr_clip["reason"] = f"{curr_clip.get('reason', '')}{note}"
        elif analysis.status == "measured" and undetected:
            curr_clip["reason"] = (
                f"{curr_clip.get('reason', '')}；未检出可靠预卷硬切（{analysis.preroll_status}），保留原片待复核"
            )
        report.append(analysis.as_dict())
    return report


__all__ = [
    "SeamAnalysis",
    "analyze_continuity_seam",
    "apply_seam_analysis_to_edl",
]
