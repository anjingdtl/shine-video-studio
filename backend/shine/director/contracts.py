"""Typed contracts of the director journey: episode planning and scope identity.

Everything here is deterministic and side-effect free so the same project state
always produces the same plan, the same scope digest and therefore the same run
identity.  Language models may *propose* an episode boundary, but only this
module decides whether the proposal covers every confirmed shot exactly once.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable
from typing import Any

from pydantic import Field, model_validator

from shine.schemas import APIModel, ShotSpec

MAX_EPISODES = 200
MAX_SHOTS_PER_EPISODE = 400
DEFAULT_TARGET_SECONDS = 60
DEFAULT_TOLERANCE_SECONDS = 10
MAX_REPAIRS_PER_SHOT = 20
MAX_BATCH_SHOT_LIMIT = 50

#: Single authoritative continuity policy identifiers & initial experimental pre-roll default.
CONTINUITY_POLICY_CONTINUOUS_INTERNAL_CUT = "continuous_internal_cut"
CONTINUITY_POLICY_LEGACY = "legacy"
DEFAULT_INTERNAL_CUT_PREROLL_S = 0.5
#: The frame rate every H3 shot is rendered at; a held tail is counted in frames.
H3_MODEL_FPS = 24.0


class PackagePolicyContract(APIModel):
    """The typed, versioned execution policy a director package freezes.

    Strict types and an explicit upper bound on every number: a package that
    cannot say what it allows can never be executed honestly.  Unknown keys are
    refused, not silently ignored — a frozen contract has no room for fields
    nobody reads.
    """

    model_config = {**APIModel.model_config, "extra": "forbid"}

    auto_repair: bool = True
    max_repairs_per_shot: int = Field(default=2, ge=0, le=MAX_REPAIRS_PER_SHOT, strict=True)
    batch_shot_limit: int = Field(default=6, ge=1, le=MAX_BATCH_SHOT_LIMIT, strict=True)
    split_continuity: bool = Field(
        default=True,
        description=(
            "May a batch boundary fall inside a continuity chain?  When true the "
            "next series binds the earlier series' verified source media; when "
            "false a chain always stays inside one series."
        ),
    )
    max_wall_seconds: int = Field(default=0, ge=0, le=31_536_000, strict=True)
    min_free_gb: float = Field(default=0.0, ge=0.0, le=100_000.0)
    stop_on_blocker: bool = False
    deliver_partial_episode: bool = False


def canonical_json(payload: Any) -> str:
    """A stable serialisation: sorted keys, no NaN, UTF-8 preserved."""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest_of(payload: Any) -> str:
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


class PlannedEpisode(APIModel):
    """One episode boundary: an ordered, contiguous run of script or shot units.

    A *section* plan (script first) names the script sections an episode
    covers and has no shots yet; once each section was storyboarded the plan is
    materialised into the shots those sections really produced.  A *shot* plan
    (the compatible entry for hand-built shot lists) names shots directly.
    """

    episode_id: str = Field(min_length=1, max_length=80)
    order: int = Field(ge=1, le=MAX_EPISODES)
    title: str = Field(default="", max_length=200)
    shot_ids: list[str] = Field(default_factory=list, max_length=MAX_SHOTS_PER_EPISODE)
    section_ids: list[str] = Field(default_factory=list, max_length=MAX_SHOTS_PER_EPISODE)
    planned_seconds: float = Field(gt=0, allow_inf_nan=False)
    boundary_note: str = Field(default="", max_length=500)
    episode_script_id: str = Field(
        default="",
        max_length=80,
        description=(
            "The confirmed EpisodeScript contract this episode was built from. "
            "It is the episode's own identity: a delivery without it was cut "
            "by the server, not confirmed by the person."
        ),
    )
    episode_script_sha256: str = Field(default="", max_length=64)


class EpisodePlanPayload(APIModel):
    """The episode plan of one project revision.

    ``covered`` is the authoritative coverage map: every confirmed unit must
    appear exactly once.  A repeated unit (a recap) has to be declared, and an
    undeclared repeat is a hard validation error rather than a silent duplicate
    render.
    """

    schema_version: str = Field(default="1.0", max_length=8)
    mode: str = Field(default="shots", pattern="^(shots|sections)$")
    target_seconds: int = Field(ge=8, le=3600)
    tolerance_seconds: int = Field(default=DEFAULT_TOLERANCE_SECONDS, ge=0, le=900)
    episodes: list[PlannedEpisode] = Field(min_length=1, max_length=MAX_EPISODES)
    allowed_repeats: list[str] = Field(default_factory=list, max_length=200)
    out_of_scope_section_ids: list[str] = Field(default_factory=list, max_length=2000)
    """Sections the person's episode-count cap deliberately leaves unproduced.
    Declared scope, not an omission: the coverage gate reads the same fact."""
    source: dict[str, Any] = Field(default_factory=dict)
    """For a section plan: the outline artifact id/hash the sections came from."""

    @model_validator(mode="after")
    def contiguous_and_complete(self) -> EpisodePlanPayload:
        orders = [episode.order for episode in self.episodes]
        if orders != list(range(1, len(orders) + 1)):
            raise ValueError("EPISODE_ORDER_MUST_BE_CONTIGUOUS_FROM_ONE")
        ids = [episode.episode_id for episode in self.episodes]
        if len(set(ids)) != len(ids):
            raise ValueError("EPISODE_ID_REPEATED")
        if self.mode == "sections":
            seen_sections: list[str] = []
            for episode in self.episodes:
                if not episode.section_ids:
                    raise ValueError(f"EPISODE_HAS_NO_SECTIONS:{episode.episode_id}")
                if len(set(episode.section_ids)) != len(episode.section_ids):
                    raise ValueError(f"EPISODE_REPEATS_A_SECTION:{episode.episode_id}")
                seen_sections.extend(episode.section_ids)
            repeated_sections = {sid for sid in seen_sections if seen_sections.count(sid) > 1}
            if repeated_sections - set(self.allowed_repeats):
                raise ValueError("SECTION_COVERED_TWICE:" + ",".join(sorted(repeated_sections))[:400])
        else:
            for episode in self.episodes:
                if not episode.shot_ids:
                    raise ValueError(f"EPISODE_HAS_NO_SHOTS:{episode.episode_id}")
        seen: list[str] = []
        for episode in self.episodes:
            if len(set(episode.shot_ids)) != len(episode.shot_ids):
                raise ValueError(f"EPISODE_REPEATS_A_SHOT:{episode.episode_id}")
            seen.extend(episode.shot_ids)
        repeated = {shot for shot in seen if seen.count(shot) > 1}
        undeclared = repeated - set(self.allowed_repeats)
        if undeclared:
            raise ValueError("SHOT_COVERED_TWICE:" + ",".join(sorted(undeclared))[:400])
        return self

    def shot_order(self) -> list[str]:
        return [shot_id for episode in self.episodes for shot_id in episode.shot_ids]

    def section_order(self) -> list[str]:
        return [section_id for episode in self.episodes for section_id in episode.section_ids]

    def materialized(self) -> bool:
        """Whether every episode already names the shots it will produce."""
        return all(episode.shot_ids for episode in self.episodes)


def shot_order(shots: Iterable[Any]) -> list[Any]:
    """The project's production order for shots.

    ``Shot`` carries no explicit ordinal, so the order the shots were applied in
    — creation time, then id as a tie breaker — is the only deterministic one.
    It is resolved *once*, recorded in the episode plan and pinned by the
    package, so adding a shot later can never silently reorder an existing run.
    """
    return sorted(shots, key=lambda shot: (shot.created_at, shot.id))


def continuity_mode(shot: Any) -> str:
    try:
        return str(ShotSpec.model_validate(shot.spec).continuity.mode.value)
    except Exception:
        return "cut"


def shot_continuity_dependency_ids(
    shot: Any, ordered_shot_ids: list[str] | None = None, *, db,
) -> list[str | None]:
    """Return the required upstream shot IDs, retaining unresolved photographed sources."""
    try:
        spec = ShotSpec.model_validate(shot.spec)
    except Exception:
        return []
    continuity = spec.continuity
    mode = continuity.mode.value
    if mode == "cut":
        return []
    shot_id = getattr(shot, "id", None)
    prior_id: str | None = None
    if ordered_shot_ids and shot_id in ordered_shot_ids:
        idx = ordered_shot_ids.index(shot_id)
        if idx > 0:
            prior_id = ordered_shot_ids[idx - 1]
    if mode == "same_scene_cut":
        from shine.media.continuity import same_scene_cut_source_intents

        return [
            intent.shot_id
            for intent in same_scene_cut_source_intents(db, shot.project_id, spec, preceding_shot_id=prior_id)
        ]
    prev_id = continuity.previous_shot_id or prior_id
    return [prev_id] if prev_id else []


def _spec_of(shot_or_spec: Any) -> ShotSpec | None:
    if isinstance(shot_or_spec, ShotSpec):
        return shot_or_spec
    raw = getattr(shot_or_spec, "spec", shot_or_spec)
    if isinstance(raw, ShotSpec):
        return raw
    if not isinstance(raw, dict):
        return None
    try:
        return ShotSpec.model_validate(raw)
    except Exception:
        return None


def shot_boundary_kind(shot_or_spec: Any) -> str:
    """Single projection of a shot's physical/narrative boundary relation."""
    spec = _spec_of(shot_or_spec)
    if spec is None:
        raw = getattr(shot_or_spec, "spec", shot_or_spec)
        cont = raw.get("continuity") if isinstance(raw, dict) and isinstance(raw.get("continuity"), dict) else {}
        explicit = str(cont.get("boundary_kind") or "").strip().lower()
        if explicit in {"continuous", "internal_cut", "independent"}:
            return explicit
        mode = str(cont.get("mode") or "cut").strip().lower()
        if mode == "last_frame":
            return "internal_cut" if float(cont.get("pre_roll_s") or 0.0) > 0.0 else "continuous"
        return mode if mode != "cut" else "independent"
    if spec.continuity.boundary_kind is not None:
        return spec.continuity.boundary_kind
    mode = spec.continuity.mode.value
    if mode == "last_frame":
        return "internal_cut" if float(spec.continuity.pre_roll_s or 0.0) > 0.0 else "continuous"
    return "independent" if mode == "cut" else mode


def shot_hold_seconds(shot_or_spec: Any) -> float:
    """Single projection of the held tail ahead of a shot on the model's timeline (seconds).

    A shot that continues the previous one opens with that shot's real tail, kept as the latents
    it was sampled with.  The model needs it as context, so it is rendered and then cut at
    delivery exactly like a pre-roll.  Shots that start on a cut hold nothing.
    """
    spec = _spec_of(shot_or_spec)
    frames = None
    if spec is None:
        raw = getattr(shot_or_spec, "spec", shot_or_spec)
        cont = raw.get("continuity") if isinstance(raw, dict) and isinstance(raw.get("continuity"), dict) else {}
        frames = cont.get("held_tail_frames")
    else:
        frames = spec.continuity.held_tail_frames
    return round(int(frames or 0) / H3_MODEL_FPS, 3)


def shot_pre_roll_seconds(shot_or_spec: Any) -> float:
    """Single projection of a shot's technical pre-roll P (seconds): the head the story starts after.

    An unbroken continuation has no pre-roll of its own.  One that opens on a held tail carries
    that tail as its pre-roll, and an in-shot cut carries the cut's pre-roll on top of the tail.
    Historical shots carry no ``pre_roll_s`` (P == 0), so E == G == duration_target_s.
    """
    spec = _spec_of(shot_or_spec)
    if spec is None:
        raw = getattr(shot_or_spec, "spec", shot_or_spec)
        cont = raw.get("continuity") if isinstance(raw, dict) and isinstance(raw.get("continuity"), dict) else {}
        if str(cont.get("mode") or "").strip().lower() != "last_frame":
            return 0.0
        if str(cont.get("boundary_kind") or "").strip().lower() == "continuous" and not cont.get("held_tail_frames"):
            return 0.0
        return round(max(0.0, float(cont.get("pre_roll_s") or 0.0)), 3)
    if spec.continuity.mode.value != "last_frame":
        return 0.0
    if spec.continuity.boundary_kind == "continuous" and not spec.continuity.held_tail_frames:
        return 0.0
    return round(max(0.0, float(spec.continuity.pre_roll_s or 0.0)), 3)


def generation_seconds(shot: Any) -> float:
    """Physical H3 generation length G of one shot (seconds)."""
    spec = _spec_of(shot)
    if spec is not None:
        return round(float(spec.duration_target_s), 3)
    raw = getattr(shot, "spec", shot)
    if isinstance(raw, dict):
        try:
            return round(float(raw.get("duration_target_s") or 0.0), 3)
        except Exception:
            return 0.0
    return 0.0


def planned_seconds(shot: Any) -> float:
    """Effective story duration E = G - P of one shot (seconds).

    Historical shots carry no pre_roll_s (P == 0), so E == G == duration_target_s.
    Internal-cut continuity shots exclude the discarded technical pre-roll P so
    episode planning, shot tables, progress and delivery budgets stay on one truth.
    A shot that opens on a held tail counts that tail as pre-roll too.
    """
    gen_s = generation_seconds(shot)
    if gen_s <= 0.0:
        return 0.0
    pre_s = shot_pre_roll_seconds(shot)
    return round(max(0.0, gen_s - pre_s), 3)


def _visual_times(spec: ShotSpec, at: Callable[[float], float]) -> dict[str, Any]:
    """Map staging, visual cuts and performance beats on one clock."""
    new_timeline = [
        beat.model_copy(update={"start_s": at(beat.start_s), "end_s": at(beat.end_s)})
        for beat in spec.timeline
    ]
    new_cuts = [
        cut.model_copy(update={"start_s": at(cut.start_s)})
        for cut in spec.internal_cuts
    ]
    new_blocking = spec.blocking
    if new_blocking is not None and new_blocking.state_changes:
        new_blocking = new_blocking.model_copy(update={
            "state_changes": [
                change.model_copy(update={"start_s": at(change.start_s), "end_s": at(change.end_s)})
                for change in new_blocking.state_changes
            ]
        })
    return {"timeline": new_timeline, "internal_cuts": new_cuts, "blocking": new_blocking}


def shorten_visual_timeline(spec: ShotSpec, duration_s: float) -> dict[str, Any]:
    """Fit visual beats to a shorter shot. Dialogue and technical pre-roll keep their original times."""
    source = spec.duration_target_s
    if duration_s >= source:
        return {}
    anchor = float(spec.continuity.pre_roll_s or 0.0)
    ratio = (duration_s - anchor) / (source - anchor)

    def at(t: float) -> float:
        if t <= anchor:
            return t
        if t >= source:
            return duration_s
        return anchor + (t - anchor) * ratio

    return _visual_times(spec, at)


def _shift_shot_timeline(
    spec: ShotSpec,
    *,
    delta: float,
    pre_roll_s: float,
    boundary_kind: str | None,
    mode: str | None,
    held_tail_frames: int | None = None,
) -> ShotSpec:
    """Move a shot's whole model timeline by ``delta`` in one step and name its pre-roll."""

    def _shift(t: float) -> float:
        return round(max(0.0, float(t) + delta), 3)

    new_dialogue = [
        line.model_copy(update={"start_s": _shift(line.start_s), "end_s": _shift(line.end_s)})
        for line in spec.dialogue
    ]
    cont_patch: dict[str, Any] = {
        "pre_roll_s": pre_roll_s if pre_roll_s > 0.0 else None,
    }
    if boundary_kind is not None:
        cont_patch["boundary_kind"] = boundary_kind
    if mode is not None:
        cont_patch["mode"] = mode
    if held_tail_frames is not None:
        cont_patch["held_tail_frames"] = int(held_tail_frames)
    new_cont = spec.continuity.model_copy(update=cont_patch)
    return spec.model_copy(update={
        "duration_target_s": round(float(spec.duration_target_s) + delta, 3),
        "dialogue": new_dialogue,
        **_visual_times(spec, _shift),
        "continuity": new_cont,
    })


def retime_shot_spec_preroll(
    spec: ShotSpec,
    *,
    target_pre_roll_s: float,
    max_shot_seconds: float | None = None,
    boundary_kind: str | None = None,
    mode: str | None = None,
) -> ShotSpec:
    """Single authoritative story <-> model timeline converter (t_model = t_story + P).

    Shifts duration_target_s, dialogue, timeline, internal_cuts, and blocking
    state_changes by ``delta = target_pre_roll_s - current_pre_roll_s`` in one
    step, refusing any physical length outside [4.0, min(15.0, max_shot_seconds)].
    """
    cur_p = shot_pre_roll_seconds(spec)
    new_p = round(max(0.0, float(target_pre_roll_s)), 3)
    delta = round(new_p - cur_p, 3)
    new_gen_s = round(float(spec.duration_target_s) + delta, 3)
    cap = min(15.0, float(max_shot_seconds)) if max_shot_seconds is not None else 15.0
    if new_gen_s < 4.0 - 1e-6 or new_gen_s > cap + 1e-6:
        raise ValueError(f"SHOT_DURATION_OUT_OF_RANGE:{new_gen_s:.3f}:cap={cap:.3f}")
    return _shift_shot_timeline(
        spec, delta=delta, pre_roll_s=new_p, boundary_kind=boundary_kind, mode=mode,
    )


def apply_continuity_boundary_to_spec(
    spec: ShotSpec,
    target_cont: Any,
    *,
    max_shot_seconds: float | None = None,
    default_internal_cut_preroll_s: float = DEFAULT_INTERNAL_CUT_PREROLL_S,
) -> ShotSpec:
    """Apply a normalized planned ``ContinuitySettings`` to a planned ``ShotSpec`` once.

    Uses ``retime_shot_spec_preroll`` for the single story<->model clock shift so story seconds
    ``E = G - P`` stay unchanged and a round trip ``P: 0 -> 0.5 -> 0`` restores exact timestamps
    without cumulative drift. Strips ``held_tail_frames`` (H belongs only to frozen requests).
    Validates the final ``ShotSpec`` and raises ``ValueError`` on an illegal result.
    """
    cur_p = shot_pre_roll_seconds(spec)
    target_p = 0.0
    is_internal_cut = (
        target_cont.mode.value == "last_frame" and target_cont.boundary_kind == "internal_cut"
    )
    if spec.continuity.held_tail_frames:
        # H lives only on frozen requests: take the tail off the clock first so P is
        # edited on the plan (t_model = t_story + P), never on top of a held tail.
        hold = round(int(spec.continuity.held_tail_frames) / H3_MODEL_FPS, 3)
        spec = _shift_shot_timeline(
            spec, delta=-hold, pre_roll_s=max(0.0, round(cur_p - hold, 3)),
            boundary_kind=spec.continuity.boundary_kind, mode=spec.continuity.mode.value,
            held_tail_frames=0,
        )
        cur_p = shot_pre_roll_seconds(spec)
    if is_internal_cut:
        target_p = (
            float(target_cont.pre_roll_s)
            if target_cont.pre_roll_s is not None and float(target_cont.pre_roll_s) > 0
            else float(default_internal_cut_preroll_s)
        )
    working = spec
    if abs(target_p - cur_p) > 1e-6:
        working = retime_shot_spec_preroll(
            spec,
            target_pre_roll_s=target_p,
            max_shot_seconds=max_shot_seconds,
            boundary_kind=(target_cont.boundary_kind or "independent"),
            mode=target_cont.mode.value,
        )
    cont_data = target_cont.model_dump()
    cont_data["pre_roll_s"] = round(target_p, 3) if target_p > 0 else None
    cont_data["held_tail_frames"] = None
    cont = type(target_cont).model_validate(cont_data)
    edited = working.model_copy(update={"continuity": cont})
    return ShotSpec.model_validate(edited.model_dump(mode="json"))


def retime_shot_spec_for_hold(spec: ShotSpec, hold_seconds: float) -> ShotSpec:
    """Put a held tail ahead of a shot on the model's timeline (t_model = t_story + P + H).

    The previous shot's kept tail comes first, so dialogue, timeline, story cuts and
    state changes all move behind it and the take is that much longer.  The story keeps
    its own length: the director's cap limits the story, not the held head.  The boundary
    kind is written explicitly, since the tail gives even an unbroken continuation a pre-roll.
    """
    hold = round(max(0.0, float(hold_seconds)), 3)
    if hold <= 0.0 or spec.continuity.held_tail_frames:
        # Nothing to put ahead of the shot, or the tail is already ahead of it.
        return spec
    frames = int(round(hold * H3_MODEL_FPS))
    anchored = spec.model_copy(update={"continuity": spec.continuity.model_copy(update={
        "boundary_kind": shot_boundary_kind(spec),
        "held_tail_frames": frames,
    })})
    return _shift_shot_timeline(
        anchored, delta=hold, pre_roll_s=round(shot_pre_roll_seconds(anchored) + hold, 3),
        boundary_kind=None, mode=None, held_tail_frames=frames,
    )


def shot_holds_tail(shot_or_spec: Any) -> bool:
    """Whether a take of this shot opens on the previous take's own final latent rows.

    Read off the shot's plan alone: a shot that continues the previous one has no other way to
    continue (its final frame is never drawn again from a picture), and a shot that starts on a
    cut holds nothing.
    """
    from shine.h3.mode_policy import HELD_TAIL_MODES

    spec = _spec_of(shot_or_spec)
    if spec is not None:
        continuity = spec.continuity
        return continuity.mode.value in HELD_TAIL_MODES and bool(
            continuity.previous_job_id or continuity.previous_shot_id
        )
    raw = getattr(shot_or_spec, "spec", shot_or_spec)
    continuity = raw.get("continuity") if isinstance(raw, dict) else None
    if not isinstance(continuity, dict):
        return False
    return str(continuity.get("mode") or "").strip().lower() in HELD_TAIL_MODES and bool(
        continuity.get("previous_job_id") or continuity.get("previous_shot_id")
    )


def request_shot_spec(shot_or_spec: Any) -> Any:
    """The spec a take of this shot is generated from.

    The plan's own timeline with the held tail ahead of it (``t_model = t_plan + P + H``).  It is
    the one converter every reader of the model's clock goes through: the compiler, the
    manual-prompt editor, the seam trim and the request the Worker executes.  A shot that holds
    nothing is returned as it is.
    """
    spec = _spec_of(shot_or_spec)
    if spec is None or not shot_holds_tail(spec):
        return shot_or_spec
    from shine.comfy.latent_tail import TAIL_LATENT_FRAMES

    return retime_shot_spec_for_hold(spec, TAIL_LATENT_FRAMES / H3_MODEL_FPS)


def episode_video_seconds(shots: Iterable[Any], *, target_seconds: float) -> float:
    """The one per-episode video-plan verdict.

    Once shots exist, the episode's planned video length is the sum of its
    landed shot durations; before any shot exists the plan is the person's
    target.  The scene-coverage estimate (original-text seconds) is a separate
    fact that only feeds the header coverage note — never the per-episode plan
    shown on the book, the production cards or the run summary.
    """
    landed = list(shots)
    if not landed:
        return round(float(target_seconds), 3)
    return round(sum(planned_seconds(shot) for shot in landed), 3)


def duration_target_verdict(actual_seconds: float, target_seconds: float,
                            tolerance_seconds: float) -> dict | None:
    """The one duration-goal verdict shared by plan and episode confirmation.

    ``target_seconds`` is the episode plan's goal; a total inside
    ``[target - tolerance, target + tolerance]`` fits. Outside it, the verdict
    returns the named deviation the confirmation must surface so the person
    either adjusts the durations or explicitly acknowledges the deviation —
    never a silent pass. Returns None when the total fits.
    """
    low = max(4.0, target_seconds - tolerance_seconds)
    high = target_seconds + tolerance_seconds
    if low <= actual_seconds <= high:
        return None
    return {
        "code": "DURATION_TARGET_DEVIATION",
        "actual_seconds": round(actual_seconds, 1),
        "target_seconds": round(target_seconds, 1),
        "tolerance_seconds": round(tolerance_seconds, 1),
        "window_low_s": round(low, 1),
        "window_high_s": round(high, 1),
        "deviation_seconds": round(actual_seconds - target_seconds, 1),
    }


def derive_episode_plan(
    shots: Iterable[Any],
    *,
    target_seconds: int = DEFAULT_TARGET_SECONDS,
    tolerance_seconds: int = DEFAULT_TOLERANCE_SECONDS,
    title_prefix: str = "第{n}集",
) -> EpisodePlanPayload:
    """Split the confirmed shots into narrative episodes around a target length.

    The splitter only ever cuts *between* shots, and only on a shot that does
    not continue the previous one, so a continuity chain and a single line of
    dialogue are never severed by an episode boundary.  When the target cannot
    be honoured (one very long scene, or shots that all continue each other),
    the resulting episode is longer than the target and says so in
    ``boundary_note``; nothing is truncated to make a number.
    """
    ordered = shot_order(shots)
    if not ordered:
        raise ValueError("EPISODE_PLAN_REQUIRES_SHOTS")
    low = max(1, target_seconds - tolerance_seconds)
    high = target_seconds + tolerance_seconds
    episodes: list[PlannedEpisode] = []
    current: list[Any] = []
    total = 0.0

    def close(note: str = "") -> None:
        nonlocal current, total
        if not current:
            return
        episodes.append(
            PlannedEpisode(
                episode_id=f"ep-{len(episodes) + 1:02d}",
                order=len(episodes) + 1,
                title=title_prefix.format(n=len(episodes) + 1),
                shot_ids=[shot.id for shot in current],
                planned_seconds=round(total, 3),
                boundary_note=note,
            )
        )
        current = []
        total = 0.0

    for index, shot in enumerate(ordered):
        current.append(shot)
        total += planned_seconds(shot)
        last = index == len(ordered) - 1
        if last:
            break
        next_shot = ordered[index + 1]
        # A boundary must not break a continuity chain: the next shot would
        # depend on a job that lives in another series.
        if continuity_mode(next_shot) != "cut":
            continue
        if total >= low and (total >= target_seconds or continuity_mode(shot) == "cut"):
            close("natural_cut_at_target" if total >= target_seconds else "cut_at_lower_tolerance")
        elif total >= high:
            close("exceeded_upper_tolerance")
    close("final_episode")

    if len(episodes) > MAX_EPISODES:
        raise ValueError("EPISODE_PLAN_EXCEEDS_MAX_EPISODES")
    long_ones = [e for e in episodes if e.planned_seconds > high]
    if long_ones:
        for episode in long_ones:
            episode.boundary_note = (
                (episode.boundary_note + "; " if episode.boundary_note else "")
                + f"planned {episode.planned_seconds:.1f}s exceeds {high}s: no valid cut point"
            )
    return EpisodePlanPayload(
        target_seconds=target_seconds,
        tolerance_seconds=tolerance_seconds,
        episodes=episodes,
        allowed_repeats=[],
    )


def derive_episode_plan_from_sections(
    sections: list[dict[str, Any]],
    *,
    target_seconds: int = DEFAULT_TARGET_SECONDS,
    tolerance_seconds: int = DEFAULT_TOLERANCE_SECONDS,
    source: dict[str, Any] | None = None,
    title_prefix: str = "第{n}集",
    max_episodes: int | None = None,
) -> EpisodePlanPayload:
    """Plan episodes from the confirmed script *before* any shot exists.

    The units are the outline's production sections in script order, each with
    its estimated narrative duration.  A boundary only ever falls between whole
    sections, so a scene — and every line of dialogue in it — stays inside one
    episode.  When one section alone is longer than the target the episode says
    so; nothing is cut to make a number.  The estimate is a planning value: the
    real duration is measured from the delivered reel.
    """
    ordered = sorted(sections, key=lambda row: int(row.get("order") or 0))
    if not ordered:
        raise ValueError("EPISODE_PLAN_REQUIRES_SECTIONS")
    low = max(1, target_seconds - tolerance_seconds)
    high = target_seconds + tolerance_seconds
    episodes: list[PlannedEpisode] = []
    current: list[dict[str, Any]] = []
    total = 0.0

    def close(note: str) -> None:
        nonlocal current, total
        if not current:
            return
        episodes.append(PlannedEpisode(
            episode_id=f"ep-{len(episodes) + 1:02d}",
            order=len(episodes) + 1,
            title=title_prefix.format(n=len(episodes) + 1),
            shot_ids=[],
            section_ids=[str(row["production_section_id"]) for row in current],
            planned_seconds=round(max(total, 1.0), 3),
            boundary_note=note,
        ))
        current = []
        total = 0.0

    for index, section in enumerate(ordered):
        seconds = float(section.get("estimated_duration_s") or 0.0)
        if current and total + seconds > high and total >= low:
            close("section_boundary_at_target")
        current.append(section)
        total += seconds
        if index == len(ordered) - 1:
            break
        if total >= target_seconds:
            close("section_boundary_at_target")
    close("final_episode")
    out_of_scope: list[str] = []
    if max_episodes is not None and len(episodes) > max_episodes:
        # The person's count is a cap, not a quota: episodes beyond it are not
        # produced, and their sections are declared out of scope instead of
        # being silently dumped into the last episode.
        out_of_scope = [sid for ep in episodes[max_episodes:] for sid in ep.section_ids]
        episodes = episodes[:max_episodes]
    if len(episodes) > MAX_EPISODES:
        raise ValueError("EPISODE_PLAN_EXCEEDS_MAX_EPISODES")
    for episode in episodes:
        if episode.planned_seconds > high:
            episode.boundary_note = (
                (episode.boundary_note + "; " if episode.boundary_note else "")
                + f"planned {episode.planned_seconds:.1f}s exceeds {high}s: one scene is longer than the target"
            )
    return EpisodePlanPayload(
        mode="sections",
        target_seconds=target_seconds,
        tolerance_seconds=tolerance_seconds,
        episodes=episodes,
        allowed_repeats=[],
        out_of_scope_section_ids=out_of_scope,
        source=source or {},
    )


def derive_episode_plan_by_count(
    sections: list[dict[str, Any]],
    *,
    episode_count: int,
    target_seconds: int = DEFAULT_TARGET_SECONDS,
    tolerance_seconds: int = DEFAULT_TOLERANCE_SECONDS,
    source: dict[str, Any] | None = None,
    title_prefix: str = "第{n}集",
) -> EpisodePlanPayload:
    """Plan up to ``episode_count`` episodes, each governed by the target length.

    The streamline entry: the person names a per-episode target and an episode
    count.  The TARGET governs scope — sections are packed whole into episodes
    around ``target_seconds`` (the same single packing verdict as the
    sections entry), and the count is a cap on how many of those episodes are
    produced from the front of the script.  Sections beyond the cap are
    declared in ``out_of_scope_section_ids`` and shown in the book preview, so
    a 60s/1-episode decision can never silently become a whole-script run.
    Nothing is truncated inside a scene; a single over-long scene keeps its own
    episode and says so in ``boundary_note``.
    """
    ordered = sorted(sections, key=lambda row: int(row.get("order") or 0))
    if not ordered:
        raise ValueError("EPISODE_PLAN_REQUIRES_SECTIONS")
    if episode_count < 1:
        raise ValueError("EPISODE_COUNT_INVALID")
    if episode_count > len(ordered):
        raise ValueError("EPISODE_COUNT_EXCEEDS_SECTIONS")
    if episode_count > MAX_EPISODES:
        raise ValueError("EPISODE_PLAN_EXCEEDS_MAX_EPISODES")
    return derive_episode_plan_from_sections(
        ordered,
        target_seconds=target_seconds,
        tolerance_seconds=tolerance_seconds,
        source={**(source or {}), "episode_count": episode_count},
        title_prefix=title_prefix,
        max_episodes=episode_count,
    )


def validate_section_coverage(payload: EpisodePlanPayload, section_ids: Iterable[str]) -> list[str]:
    """Coverage problems of a section plan against the confirmed outline sections."""
    confirmed = list(section_ids)
    planned = payload.section_order()
    declared_out = set(payload.out_of_scope_section_ids)
    problems: list[str] = []
    # Declared out-of-scope sections are the person's explicit cap decision,
    # not an omission; the same coverage gate reads that one fact.
    missing = [sid for sid in confirmed if sid not in set(planned) and sid not in declared_out]
    unknown = sorted((set(planned) | declared_out) - set(confirmed))
    if declared_out & set(planned):
        problems.append("SECTION_DECLARED_BOTH_IN_AND_OUT_OF_SCOPE")
    if missing:
        problems.append("SECTIONS_NOT_COVERED:" + ",".join(missing)[:400])
    if unknown:
        problems.append("PLAN_REFERENCES_UNKNOWN_SECTIONS:" + ",".join(unknown)[:400])
    order = [sid for sid in confirmed if sid in set(planned)]
    if [sid for sid in planned if sid in set(confirmed)] != order:
        problems.append("SECTIONS_OUT_OF_SCRIPT_ORDER")
    return problems


def validate_episode_coverage(payload: EpisodePlanPayload, confirmed_shot_ids: Iterable[str]) -> list[str]:
    """The coverage problems of a plan against the project's real shots.

    Returns readable problems; an empty list means the plan covers the project
    exactly once and may be confirmed.
    """
    confirmed = set(confirmed_shot_ids)
    planned = payload.shot_order()
    problems: list[str] = []
    missing = sorted(confirmed - set(planned))
    unknown = sorted(set(planned) - confirmed)
    if missing:
        problems.append("SHOTS_NOT_COVERED:" + ",".join(missing)[:400])
    if unknown:
        problems.append("PLAN_REFERENCES_UNKNOWN_SHOTS:" + ",".join(unknown)[:400])
    if len(planned) != len(set(planned)) and not payload.allowed_repeats:
        problems.append("SHOT_COVERED_TWICE")
    return problems


def scope_digest(
    project_id: str,
    episodes: list[dict[str, Any]],
    *,
    style: dict[str, Any] | None,
    binding: dict[str, Any] | None,
    script: dict[str, Any] | None,
) -> str:
    """The identity of *what* a package covers, independent of its revision.

    It is computed from the full per-episode manifests (the shots and their
    revisions), never from a summary, so two packages that cover the same
    shots with the same identities share a scope digest even at different
    revisions.
    """
    payload: dict[str, Any] = {
        "project_id": project_id,
        "episode_ids": [episode["episode_id"] for episode in episodes],
        "shot_ids": [shot["shot_id"] for episode in episodes for shot in episode["shots"]],
        "shot_revisions": [[shot["revision"] for shot in episode["shots"]] for episode in episodes],
        "style": style,
        "binding": binding,
        "script": script,
    }
    shot_generation_routes = [
        [
            {
                "shot_id": shot.get("shot_id"),
                "mode": (shot.get("generation") or {}).get("mode"),
                "effective_strategy_sha256": (shot.get("generation") or {}).get("effective_strategy_sha256"),
                "reference_manifest_sha256": (shot.get("generation") or {}).get("reference_manifest_sha256"),
            }
            for shot in episode["shots"]
        ]
        for episode in episodes
        if any(isinstance(shot.get("generation"), dict) for shot in episode["shots"])
    ]
    if shot_generation_routes:
        payload["shot_generation_routes"] = shot_generation_routes
    return digest_of(payload)
