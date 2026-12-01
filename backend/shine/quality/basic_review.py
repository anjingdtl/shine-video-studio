"""Evidence-based basic self-review, separate from production approval.

This evaluator does not run reviewers or authorize assets. Callers must supply
results for the same artifact and preserve the underlying evidence. It is not
yet connected to the worker or the production final gate.
"""

import hashlib
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from statistics import median
from typing import Any, Literal

from pydantic import ConfigDict, Field

from shine.schemas import APIModel, SemanticFinding, ShotSpec, TechnicalCheck, TechnicalQCResult

Status = Literal["passed", "failed", "needs_review", "not_applicable"]


class CharacterObservation(APIModel):
    """One visual observation; never a claim about dialogue or style."""

    model_config = ConfigDict(extra="forbid", strict=True)
    character: str = Field(min_length=1, max_length=80)
    status: Literal["passed", "failed", "needs_review"]
    observation: str = Field(min_length=1, max_length=240)
    reference_compared: bool


class CharacterReviewResponse(APIModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    characters: list[CharacterObservation] = Field(max_length=20)


def validate_character_response(
    response: CharacterReviewResponse, *, expected_characters: list[str], reference_characters: set[str]
) -> None:
    """Require explicit, unambiguous coverage and honest reference claims.

    Matching a text name alone cannot establish identity against a reference.
    A bound reference requires comparison before that character can pass.
    """
    names = [item.character for item in response.characters]
    if (len(names) != len(expected_characters) or len(set(names)) != len(names)
            or set(names) != set(expected_characters)):
        raise ValueError("CHARACTER_COVERAGE_INVALID")
    for item in response.characters:
        has_reference = item.character in reference_characters
        if (item.status == "passed"
                and item.observation.strip().casefold() in {"passed", "pass", "ok", "yes", "通过", "合格"}):
            raise ValueError("CHARACTER_OBSERVATION_MISSING")
        # Constrained decoding can force-close a string at the schema's exact
        # maxLength, yielding valid JSON while cutting a sentence mid-token.
        # Such an observation cannot support a pass, even if the model says
        # it compared a reference. Keep failure/uncertainty conservative.
        if item.status == "passed" and len(item.observation) == 240:
            raise ValueError("CHARACTER_OBSERVATION_POSSIBLY_TRUNCATED")
        if item.reference_compared and not has_reference:
            raise ValueError("CHARACTER_REFERENCE_UNBOUND")
        if has_reference and item.status == "passed" and not item.reference_compared:
            raise ValueError("CHARACTER_REFERENCE_NOT_COMPARED")
        if len(expected_characters) > 1 and not has_reference and item.status == "passed":
            raise ValueError("CHARACTER_IDENTITY_UNBOUND")


@dataclass(frozen=True)
class CharacterEvidence:
    character: str
    status: Literal["passed", "failed", "needs_review"]
    artifact_sha256: str
    reviewer: str
    is_mock: bool


def character_evidence_from_response(
    response: CharacterReviewResponse,
    *,
    expected_characters: list[str],
    reference_characters: set[str],
    artifact_sha256: str,
    reviewer: str,
    is_mock: bool,
) -> tuple[CharacterEvidence, ...]:
    """Convert a validated response; caller is responsible for execution provenance."""
    validate_character_response(
        response, expected_characters=expected_characters, reference_characters=reference_characters
    )
    return tuple(
        CharacterEvidence(item.character, item.status, artifact_sha256, reviewer, is_mock)
        for item in response.characters
    )


@dataclass(frozen=True)
class DialogueEvidence:
    artifact_sha256: str
    model: str
    is_mock: bool
    matched_script: bool
    findings: tuple[SemanticFinding, ...] = ()
    transcript_text: str | None = None
    transcript_sha256: str | None = None
    transcript_truncated: bool = False


def dialogue_evidence_from_transcript(shot: ShotSpec, transcript, artifact_sha256: str) -> DialogueEvidence:
    """Convert a completed ASR result; empty or unmatched script never counts as a match.

    The caller must bind the ASR execution to the artifact and check its
    provenance; this helper does not turn an untrusted transcript into proof.
    """
    from shine.quality.semantic import _normalize, dialogue_findings

    expected = [_normalize(line.text) for line in shot.dialogue]
    spoken = _normalize(transcript.text)
    matched = bool(expected and spoken)
    cursor = 0
    for line in expected:
        found = spoken.find(line, cursor) if line else -1
        if found < 0:
            matched = False
            break
        cursor = found + len(line)
    return DialogueEvidence(
        artifact_sha256=artifact_sha256,
        model=transcript.model or "",
        is_mock=transcript.is_mock,
        matched_script=matched,
        findings=tuple(dialogue_findings(shot, transcript)),
        transcript_text=transcript.text[:20000],
        transcript_sha256=hashlib.sha256(transcript.text.encode("utf-8")).hexdigest(),
        transcript_truncated=len(transcript.text) > 20000,
    )


@dataclass(frozen=True)
class BasicReview:
    resolution: Status
    characters: Status
    dialogue: Status
    result: Literal["passed", "failed", "needs_review"]


def evaluate_basic_review(
    *,
    shot: ShotSpec,
    technical: TechnicalQCResult | None,
    expected_resolution: tuple[int, int],
    characters: tuple[CharacterEvidence, ...] = (),
    dialogue: DialogueEvidence | None = None,
) -> BasicReview:
    """Evaluate only resolution, declared characters, and scripted dialogue.

    The expected dimensions must be supplied by the caller from the render
    request; video metadata alone does not establish expected resolution.
    Technical integrity checks are prerequisites to interpreting the video.
    """
    if (len(expected_resolution) != 2
            or any(type(value) is not int or value <= 0 for value in expected_resolution)):
        raise ValueError("Expected resolution must contain two positive integers")
    resolution: Status = "needs_review"
    digest = technical.artifact_sha256 if technical else ""
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        digest = ""
    required_checks = {"file_exists", "file_nonempty", "container", "stream_metadata", "resolution", "decode"}
    if technical:
        checks = {name: [c.status for c in technical.checks if c.name == name] for name in required_checks}
        if any("fail" in statuses for statuses in checks.values()):
            resolution = "failed"
        elif (digest and technical.byte_size > 0 and technical.tool not in {"", "none"}
              and all(statuses == ["pass"] for statuses in checks.values())):
            if (type(technical.width) is int and technical.width > 0
                    and type(technical.height) is int and technical.height > 0):
                resolution = "passed" if (technical.width, technical.height) == expected_resolution else "failed"

    character_status: Status = "not_applicable" if not shot.characters else "needs_review"
    if shot.characters:
        evidence_by_name = {item.character: item for item in characters}
        valid = (digest and len(characters) == len(shot.characters)
                 and len(evidence_by_name) == len(characters)
                 and set(evidence_by_name) == set(shot.characters)
                 and all(item.artifact_sha256 == digest and item.reviewer and item.is_mock is False
                         for item in characters))
        if valid:
            if any(item.status == "failed" for item in characters):
                character_status = "failed"
            elif all(item.status == "passed" for item in characters):
                character_status = "passed"

    dialogue_status: Status = "not_applicable" if not shot.dialogue else "needs_review"
    if (shot.dialogue and dialogue and digest and dialogue.artifact_sha256 == digest
            and dialogue.model and dialogue.is_mock is False):
        if any(f.severity == "hard" for f in dialogue.findings):
            dialogue_status = "failed"
        elif dialogue.findings or dialogue.matched_script is not True:
            dialogue_status = "needs_review"
        else:
            dialogue_status = "passed"

    statuses = (resolution, character_status, dialogue_status)
    result: Literal["passed", "failed", "needs_review"] = (
        "failed" if "failed" in statuses else "needs_review" if "needs_review" in statuses else "passed"
    )
    return BasicReview(resolution, character_status, dialogue_status, result)


def evaluate_basic_gates(
    *, shot: ShotSpec, technical: TechnicalQCResult | None, expected_resolution: tuple[int, int],
    artifact_sha256: str, characters: tuple[CharacterEvidence, ...] = (),
    dialogue: DialogueEvidence | None = None, character_response: dict | None = None,
    character_error: str | None = None, audio_error: str | None = None, offline_simulation: bool = False,
):
    """Record the three self-review decisions with their scope and evidence."""
    from shine.quality.gates import GateOutcome, _as_advisory, _final_gate
    from shine.schemas import FusedQCResult, HardFailure

    # Do not attach valid evidence for some other file to this attempt.
    if technical and technical.artifact_sha256 != artifact_sha256:
        technical = None
    basic = evaluate_basic_review(shot=shot, technical=technical, expected_resolution=expected_resolution,
                                  characters=characters, dialogue=dialogue)
    character_mock = any(item.is_mock is not False for item in characters)
    dialogue_mock = bool(dialogue and dialogue.is_mock is not False)

    def gate(name, status, required, *, is_mock=False, model=None, evidence=None):
        return GateOutcome(
            gate_name=name, status=status, required=required, is_mock=is_mock,
            coverage=("mock_covered" if is_mock else "covered" if status in {"passed", "failed"} else "not_covered"),
            model=model,
            error_code=f"BASIC_{name.upper()}_{status.upper()}" if status in {"failed", "needs_review"} else None,
            evidence={"scope": "basic-self-review-v1", **(evidence or {})},
        )

    resolution_status = ("needs_review" if offline_simulation and basic.resolution == "passed" else basic.resolution)
    from shine.quality.gates import recommended_action_for_technical

    reseed_action = recommended_action_for_technical(technical)
    technical_gate = gate("technical", resolution_status, True, is_mock=offline_simulation, evidence={
        "expected_resolution": list(expected_resolution),
        "technical": technical.model_dump(mode="json") if technical else None,
        "offline_simulation": offline_simulation,
        **({"recommended_action": reseed_action} if reseed_action else {}),
    })
    character_gate = gate("semantic", basic.characters, bool(shot.characters), is_mock=character_mock,
                          model=characters[0].reviewer if characters else None,
                          evidence={"characters": character_response, "expected_characters": shot.characters,
                                    "error": character_error})
    audio_gate = gate("audio", basic.dialogue, bool(shot.dialogue), is_mock=dialogue_mock,
                      model=dialogue.model if dialogue else None,
                      evidence={"script_matched": dialogue.matched_script if dialogue else None,
                                "finding_codes": [f.code for f in dialogue.findings] if dialogue else [],
                                "artifact_sha256": dialogue.artifact_sha256 if dialogue else None,
                                "transcript": dialogue.transcript_text if dialogue else None,
                                "transcript_sha256": dialogue.transcript_sha256 if dialogue else None,
                                "transcript_truncated": dialogue.transcript_truncated if dialogue else False,
                                "error": audio_error})
    # Small local VLM/ASR checks remain visible as suggestions for later human
    # review. They do not gate creation of the shot or the assembled episode.
    character_gate = _as_advisory(character_gate)
    audio_gate = _as_advisory(audio_gate)
    style_gate = gate("style", "not_applicable", False, evidence={"reason": "outside basic self-review"})
    final = _final_gate([technical_gate, character_gate, audio_gate, style_gate])
    final.evidence["scope"] = "basic-self-review-v1"
    gates = [technical_gate, character_gate, audio_gate, style_gate, final]
    hard_failures = [HardFailure(code=f"BASIC_{name.upper()}_FAILED", evidence=f"Basic {name} check failed")
                     for name, status in (("resolution", basic.resolution), ("character", basic.characters),
                                          ("dialogue", basic.dialogue)) if status == "failed"]
    coverage = {"technical": technical_gate.coverage, "semantic": character_gate.coverage,
                "asr": audio_gate.coverage, "style": style_gate.coverage, "final": final.coverage,
                "scope": "basic-self-review-v1"}
    fused = FusedQCResult(result=final.status, technical=technical, hard_failures=hard_failures,
                          review_confidence=0.0, human_review_required=final.status != "passed",
                          is_mock=any(g.is_mock for g in gates), coverage=coverage)
    return gates, fused


# --- High-SNR H3 binary/switch QC checks (P1 / v2.14) ---------------------------
# High-signal deterministic checks:
# 1. opening_frame_jump
# 2. internal_hard_cut
# 3. baked_in_letterbox
# 4. orbit_loop_closure_corr (orbit_360 only)
# 5. duplicate_face_filtered (solo shots only, score & area filtered)
# No Hough tilt heuristics or global frame-diff jitter estimators.

DEFAULT_OPENING_JUMP_MAX_FRAMES = 5
DEFAULT_OPENING_JUMP_THRESHOLD = 35.0
INTERNAL_CUT_MIN_MAD = 35.0
INTERNAL_CUT_MAX_CORRELATION = 0.55
DEFAULT_LETTERBOX_BLACK_LUMA = 16.0
DEFAULT_LETTERBOX_BORDER_RATIO = 0.08
DEFAULT_LETTERBOX_DARK_PIXEL_FRACTION = 0.96
DEFAULT_ORBIT_LOOP_MIN_CORR = 0.85
DEFAULT_DUPLICATE_FACE_MIN_SCORE = 0.65
DEFAULT_DUPLICATE_FACE_MIN_AREA_RATIO = 0.25


def _frame_to_luma_grid(frame: Any) -> list[list[float]]:
    """Convert a 2D grayscale or 3D RGB array/list/PIL image into a 2D float luma grid (0..255)."""
    if hasattr(frame, "convert") and hasattr(frame, "getdata") and hasattr(frame, "size"):
        gray = frame.convert("L")
        width, height = gray.size
        pixels = gray.tobytes()
        return [
            [float(pixels[r * width + c]) for c in range(width)]
            for r in range(height)
        ]
    raw = frame.tolist() if hasattr(frame, "tolist") else frame
    if not isinstance(raw, Sequence) or not raw:
        return []
    first_row = raw[0]
    if not isinstance(first_row, Sequence) or not first_row:
        return []
    first_px = first_row[0]
    if isinstance(first_px, Sequence) and not isinstance(first_px, str | bytes):
        grid: list[list[float]] = []
        for row in raw:
            out_row: list[float] = []
            for px in row:
                if len(px) >= 3:
                    out_row.append(0.299 * float(px[0]) + 0.587 * float(px[1]) + 0.114 * float(px[2]))
                else:
                    out_row.append(float(px[0]))
            grid.append(out_row)
        return grid
    return [[float(val) for val in row] for row in raw]


def _mean_abs_diff(grid_a: list[list[float]], grid_b: list[list[float]]) -> float:
    height = min(len(grid_a), len(grid_b))
    if height == 0:
        return 0.0
    width = min(len(grid_a[0]), len(grid_b[0]))
    if width == 0:
        return 0.0
    total = 0.0
    for r in range(height):
        row_a = grid_a[r]
        row_b = grid_b[r]
        for c in range(width):
            total += abs(row_a[c] - row_b[c])
    return total / float(height * width)


def _pearson_corr(grid_a: list[list[float]], grid_b: list[list[float]]) -> float:
    height = min(len(grid_a), len(grid_b))
    if height == 0:
        return 0.0
    width = min(len(grid_a[0]), len(grid_b[0]))
    if width == 0:
        return 0.0
    n = height * width
    sum_a = 0.0
    sum_b = 0.0
    for r in range(height):
        row_a = grid_a[r]
        row_b = grid_b[r]
        for c in range(width):
            sum_a += row_a[c]
            sum_b += row_b[c]
    mean_a = sum_a / n
    mean_b = sum_b / n
    cov = 0.0
    var_a = 0.0
    var_b = 0.0
    for r in range(height):
        row_a = grid_a[r]
        row_b = grid_b[r]
        for c in range(width):
            da = row_a[c] - mean_a
            db = row_b[c] - mean_b
            cov += da * db
            var_a += da * da
            var_b += db * db
    denom = math.sqrt(var_a * var_b)
    if denom <= 1e-12:
        return 1.0 if abs(mean_a - mean_b) <= 1.0 else 0.0
    return max(-1.0, min(1.0, cov / denom))


def detect_opening_frame_jump(
    frames: Sequence[Any],
    *,
    max_frames: int = DEFAULT_OPENING_JUMP_MAX_FRAMES,
    threshold: float = DEFAULT_OPENING_JUMP_THRESHOLD,
) -> TechnicalCheck:
    """Detect sudden luminance jump between adjacent frames in the opening window (first 5 frames)."""
    window = [_frame_to_luma_grid(frame) for frame in list(frames or ())[:max(2, max_frames)]]
    window = [grid for grid in window if grid and grid[0]]
    if len(window) < 2:
        return TechnicalCheck(
            name="opening_frame_jump",
            status="skipped",
            detail="fewer than 2 opening frames supplied",
        )
    diffs = [_mean_abs_diff(window[i], window[i + 1]) for i in range(len(window) - 1)]
    max_mad = max(diffs)
    peak_idx = diffs.index(max_mad)
    if max_mad > threshold:
        return TechnicalCheck(
            name="opening_frame_jump",
            status="warning",
            measured=round(max_mad, 3),
            detail=(
                f"opening frame jump detected between frame {peak_idx} and {peak_idx + 1} "
                f"(MAD={max_mad:.2f} > {threshold:.2f}); reseed_first recommended"
            ),
        )
    return TechnicalCheck(
        name="opening_frame_jump",
        status="pass",
        measured=round(max_mad, 3),
        detail=f"opening frames smooth (max MAD={max_mad:.2f} <= {threshold:.2f})",
    )


def detect_internal_hard_cut(frames: Sequence[Any]) -> TechnicalCheck:
    """Find a one-frame, persistent replacement of the full shot image."""
    name = "internal_hard_cut"
    grids = [_frame_to_luma_grid(frame) for frame in frames]
    first = DEFAULT_OPENING_JUMP_MAX_FRAMES - 1  # 0→1 through 3→4 belong to opening QC.
    if len(grids) < first + 4 or any(not grid or not grid[0] for grid in grids):
        return TechnicalCheck(name=name, status="skipped", detail="insufficient contiguous video frames")
    diffs = [_mean_abs_diff(a, b) for a, b in zip(grids, grids[1:], strict=False)]
    # Leave two decoded frames on each side so a flash that returns to the
    # same image cannot be called a cut.
    indices = range(first, len(diffs) - 2)
    for idx in sorted(indices, key=diffs.__getitem__, reverse=True):
        mad = diffs[idx]
        if mad < INTERNAL_CUT_MIN_MAD:
            break
        neighbors = diffs[idx - 2:idx] + diffs[idx + 1:idx + 3]
        if mad < 3 * median(neighbors):
            continue
        before, after = grids[idx], grids[idx + 1]
        if _pearson_corr(before, after) > INTERNAL_CUT_MAX_CORRELATION:
            continue  # A luminance step can leave the spatial structure intact.
        outside_before, outside_after = grids[idx - 2], grids[idx + 3]
        if (_mean_abs_diff(outside_before, outside_after) < INTERNAL_CUT_MIN_MAD
                or _pearson_corr(outside_before, outside_after) > INTERNAL_CUT_MAX_CORRELATION):
            continue
        height, width = min(len(before), len(after)), min(len(before[0]), len(after[0]))
        quadrants = [
            _mean_abs_diff([line[x:x_end] for line in before[y:y_end]],
                           [line[x:x_end] for line in after[y:y_end]])
            for y, y_end in ((0, height // 2), (height // 2, height))
            for x, x_end in ((0, width // 2), (width // 2, width))
        ]
        if min(quadrants) >= INTERNAL_CUT_MIN_MAD / 2:
            return TechnicalCheck(name=name, status="warning", measured=round(mad, 3), detail=(
                f"persistent full-frame discontinuity at frames {idx}→{idx + 1} (MAD={mad:.2f})"
            ))
    peak = max(diffs[i] for i in indices)
    return TechnicalCheck(name=name, status="pass", measured=round(peak, 3),
                          detail=f"no persistent full-frame discontinuity (peak adjacent MAD={peak:.2f})")


def detect_baked_in_letterbox(
    frames: Sequence[Any],
    *,
    black_luma: float = DEFAULT_LETTERBOX_BLACK_LUMA,
    border_ratio_threshold: float = DEFAULT_LETTERBOX_BORDER_RATIO,
    dark_pixel_fraction: float = DEFAULT_LETTERBOX_DARK_PIXEL_FRACTION,
) -> TechnicalCheck:
    """Detect solid pure-black letterbox/pillarbox bars baked inside active video pixels."""
    all_frames = list(frames or ())
    if not all_frames:
        return TechnicalCheck(
            name="baked_in_letterbox",
            status="skipped",
            detail="no frames supplied",
        )
    step = max(1, len(all_frames) // 5)
    sampled = [_frame_to_luma_grid(f) for f in all_frames[::step][:5]]
    sampled = [grid for grid in sampled if grid and grid[0]]
    if not sampled:
        return TechnicalCheck(
            name="baked_in_letterbox",
            status="skipped",
            detail="empty frame grids",
        )

    worst_ratio = 0.0
    worst_axis = "none"
    for grid in sampled:
        h = len(grid)
        w = len(grid[0])
        if h < 4 or w < 4:
            continue

        def _row_is_black(row_idx: int, cur_grid: list[list[float]] = grid, width: int = w) -> bool:
            dark = sum(1 for val in cur_grid[row_idx] if val <= black_luma)
            return (dark / width) >= dark_pixel_fraction

        def _col_is_black(col_idx: int, cur_grid: list[list[float]] = grid, height: int = h) -> bool:
            dark = sum(1 for r in range(height) if cur_grid[r][col_idx] <= black_luma)
            return (dark / height) >= dark_pixel_fraction

        top = 0
        while top < h and _row_is_black(top):
            top += 1
        bottom = 0
        while bottom < h - top and _row_is_black(h - 1 - bottom):
            bottom += 1
        left = 0
        while left < w and _col_is_black(left):
            left += 1
        right = 0
        while right < w - left and _col_is_black(w - 1 - right):
            right += 1

        # Guard against pure-black fade frames: require active interior content brighter than black.
        inner_r0, inner_r1 = top, h - bottom
        inner_c0, inner_c1 = left, w - right
        if inner_r1 <= inner_r0 or inner_c1 <= inner_c0:
            continue
        inner_sum = 0.0
        inner_cnt = (inner_r1 - inner_r0) * (inner_c1 - inner_c0)
        for r in range(inner_r0, inner_r1):
            for c in range(inner_c0, inner_c1):
                inner_sum += grid[r][c]
        if (inner_sum / inner_cnt) <= black_luma + 8.0:
            continue

        horiz_ratio = (top + bottom) / float(h)
        vert_ratio = (left + right) / float(w)
        if horiz_ratio > worst_ratio:
            worst_ratio = horiz_ratio
            worst_axis = f"top/bottom ({top}+{bottom}/{h})"
        if vert_ratio > worst_ratio:
            worst_ratio = vert_ratio
            worst_axis = f"left/right ({left}+{right}/{w})"

    if worst_ratio >= border_ratio_threshold:
        return TechnicalCheck(
            name="baked_in_letterbox",
            status="warning",
            measured=round(worst_ratio, 4),
            detail=(
                f"baked-in black bars detected on {worst_axis} "
                f"(ratio={worst_ratio:.3f} >= {border_ratio_threshold:.3f})"
            ),
        )
    return TechnicalCheck(
        name="baked_in_letterbox",
        status="pass",
        measured=round(worst_ratio, 4),
        detail=f"no baked-in letterbox bars (max border ratio={worst_ratio:.3f})",
    )


def detect_orbit_loop_closure(
    frames: Sequence[Any],
    *,
    camera_intent: str | None = None,
    min_corr: float = DEFAULT_ORBIT_LOOP_MIN_CORR,
) -> TechnicalCheck:
    """Measure first-vs-last frame grayscale correlation strictly for ``orbit_360`` shots."""
    if str(camera_intent or "").strip().lower() != "orbit_360":
        return TechnicalCheck(
            name="orbit_loop_closure_corr",
            status="skipped",
            detail="camera_intent is not orbit_360",
        )
    all_frames = list(frames or ())
    if len(all_frames) < 2:
        return TechnicalCheck(
            name="orbit_loop_closure_corr",
            status="skipped",
            detail="fewer than 2 frames supplied for orbit_360 closure check",
        )
    first_grid = _frame_to_luma_grid(all_frames[0])
    last_grid = _frame_to_luma_grid(all_frames[-1])
    if not first_grid or not last_grid:
        return TechnicalCheck(
            name="orbit_loop_closure_corr",
            status="skipped",
            detail="empty first or last frame",
        )
    corr = _pearson_corr(first_grid, last_grid)
    if corr < min_corr:
        return TechnicalCheck(
            name="orbit_loop_closure_corr",
            status="warning",
            measured=round(corr, 4),
            detail=f"orbit_360 loop closure correlation {corr:.3f} < {min_corr:.2f}",
        )
    return TechnicalCheck(
        name="orbit_loop_closure_corr",
        status="pass",
        measured=round(corr, 4),
        detail=f"orbit_360 loop closure correlation {corr:.3f} >= {min_corr:.2f}",
    )


def _face_box_area(det: Mapping[str, Any]) -> float:
    if det.get("area") is not None:
        return max(0.0, float(det["area"]))
    bbox = det.get("bbox")
    if isinstance(bbox, Sequence) and len(bbox) == 4:
        x1, y1, x2, y2 = (float(v) for v in bbox)
        return max(0.0, x2 - x1) * max(0.0, y2 - y1)
    w = float(det.get("w") or det.get("width") or 0.0)
    h = float(det.get("h") or det.get("height") or 0.0)
    return max(0.0, w) * max(0.0, h)


def detect_duplicate_face_filtered(
    face_detections: Sequence[Mapping[str, Any]] | None,
    *,
    expected_subject_count: int = 1,
    min_score: float = DEFAULT_DUPLICATE_FACE_MIN_SCORE,
    min_area_ratio: float = DEFAULT_DUPLICATE_FACE_MIN_AREA_RATIO,
) -> TechnicalCheck:
    """Detect duplicated faces on solo shots after filtering low-score & small background boxes."""
    if expected_subject_count != 1:
        return TechnicalCheck(
            name="duplicate_face_filtered",
            status="skipped",
            detail=f"expected_subject_count={expected_subject_count} (check applies to solo shots only)",
        )
    if face_detections is None:
        return TechnicalCheck(
            name="duplicate_face_filtered",
            status="skipped",
            detail="no face detections supplied",
        )
    scored: list[tuple[float, float]] = []
    for det in face_detections:
        if not isinstance(det, Mapping):
            continue
        score = float(det.get("score") or 0.0)
        area = _face_box_area(det)
        if score >= min_score and area > 0.0:
            scored.append((score, area))
    if not scored:
        return TechnicalCheck(
            name="duplicate_face_filtered",
            status="pass",
            measured=0,
            detail="no high-confidence duplicate faces detected",
        )
    primary_area = max(area for _, area in scored)
    min_area = primary_area * min_area_ratio
    kept = [(score, area) for score, area in scored if area >= min_area]
    if len(kept) >= 2:
        return TechnicalCheck(
            name="duplicate_face_filtered",
            status="warning",
            measured=len(kept),
            detail=(
                f"{len(kept)} high-confidence faces retained on solo shot "
                f"(score >= {min_score:.2f}, area >= {min_area_ratio:.2f} * primary); reseed_first recommended"
            ),
        )
    return TechnicalCheck(
        name="duplicate_face_filtered",
        status="pass",
        measured=len(kept),
        detail=f"{len(kept)} primary face retained after score/area filtering",
    )


def evaluate_h3_high_snr_checks(
    *,
    frames: Sequence[Any] | None = None,
    camera_intent: str | None = None,
    face_detections: Sequence[Mapping[str, Any]] | None = None,
    expected_subject_count: int = 1,
    opening_jump_threshold: float = DEFAULT_OPENING_JUMP_THRESHOLD,
    letterbox_ratio_threshold: float = DEFAULT_LETTERBOX_BORDER_RATIO,
    orbit_min_corr: float = DEFAULT_ORBIT_LOOP_MIN_CORR,
    duplicate_face_min_score: float = DEFAULT_DUPLICATE_FACE_MIN_SCORE,
    duplicate_face_min_area_ratio: float = DEFAULT_DUPLICATE_FACE_MIN_AREA_RATIO,
) -> list[TechnicalCheck]:
    """Run high-SNR H3 checks on contiguous frames and available detections."""
    return [
        detect_opening_frame_jump(frames or (), threshold=opening_jump_threshold),
        detect_internal_hard_cut(frames or ()),
        detect_baked_in_letterbox(frames or (), border_ratio_threshold=letterbox_ratio_threshold),
        detect_orbit_loop_closure(frames or (), camera_intent=camera_intent, min_corr=orbit_min_corr),
        detect_duplicate_face_filtered(
            face_detections,
            expected_subject_count=expected_subject_count,
            min_score=duplicate_face_min_score,
            min_area_ratio=duplicate_face_min_area_ratio,
        ),
    ]
