"""F1 tests: mode_policy single router and H3PromptCompiler 2.22.0."""

from __future__ import annotations

import re

import pytest

from shine.h3.compiler import (
    COMPILER_VERSION,
    KNOWN_COMPILER_VERSIONS,
    LEGACY_2210_VERSIONS,
    LEGACY_DIRECTOR_CONVERGENCE_V221_COMPILER_VERSION,
    H3PromptCompiler,
)
from shine.h3.mode_policy import (
    ALLOWED_GENERATION_MODES,
    ModePolicyError,
    allows,
    require_project_mode,
    resolve_shot_generation_mode,
)
from shine.schemas import (
    CharacterPlacement,
    ContinuityMode,
    DialogueLine,
    Facing,
    FrameRole,
    FrameZone,
    GenerationMode,
    ReferenceManifestItem,
    ReferenceUse,
    ShotBlocking,
    ShotEnvironment,
    ShotSpec,
    StyleBible,
    TemporalBeat,
)

pytestmark = pytest.mark.unit


def _style() -> StyleBible:
    return StyleBible(
        photography_language="35mm anamorphic lens, controlled steady camera.",
        shot_blocking="Clear foreground-midground-background spatial staging.",
        lighting_tone="Overcast diffused daylight, natural shadows.",
        color_palette="Muted slate stone, warm aged timber.",
        lens_texture="35mm film grain, weathered wood and stone.",
        editing_rhythm="Measured cinematic pacing.",
        sound_performance="Natural room ambience and physical Foley.",
        film_type="live_action",
    )


def test_f1_mode_policy_admission_allows_keyframe_modes_and_forbids_t2va():
    """H3's keyframe family takes a first frame, a last frame or both; only text-only is refused."""
    assert ALLOWED_GENERATION_MODES == frozenset({
        GenerationMode.REF2VA,
        GenerationMode.I2VA,
        GenerationMode.L2VA,
        GenerationMode.FL2VA,
    })
    for ok_mode in (
        GenerationMode.REF2VA, GenerationMode.I2VA, GenerationMode.L2VA, GenerationMode.FL2VA,
    ):
        assert allows(ok_mode) is True
        require_project_mode(ok_mode)
    assert allows(GenerationMode.T2VA) is False
    with pytest.raises(ModePolicyError) as exc:
        require_project_mode(GenerationMode.T2VA)
    assert exc.value.code == "PROJECT_REQUIRES_REF2VA"

    # A last-frame take needs a last frame; with none it is refused by name, never run as text-only.
    without_last = resolve_shot_generation_mode(explicit_mode=GenerationMode.L2VA, fl2va_ready=True)
    assert without_last.blocked_code == "FL2VA_FRAME_SLOT_MISSING"
    with_last = resolve_shot_generation_mode(
        explicit_mode=GenerationMode.L2VA, fl2va_ready=True,
        tail_continuity_mode="next_first_frame", has_next_first_frame_source=True,
    )
    assert with_last.blocked_code is None and with_last.uses_continuity_last_frame is True


def test_f1_auto_routing_requires_local_fl2va_ready():
    res = resolve_shot_generation_mode(
        fl2va_ready=False,
        visible_subjects=[],
        explicitly_empty=True,
        scene_picture_count=1,
        picture_count=1,
    )
    assert res.mode == GenerationMode.REF2VA
    assert res.source == "auto"
    assert res.reason_code == "FL2VA_NOT_READY_KEEP_REF2VA"


def test_f1_auto_routing_empty_scene_enters_i2va_when_ready():
    res = resolve_shot_generation_mode(
        fl2va_ready=True,
        visible_subjects=[],
        explicitly_empty=True,
        has_audio_reference=False,
        subject_count=0,
        scene_picture_count=1,
        picture_count=1,
        first_frame_asset_id="asset-scene-1",
    )
    assert res.mode == GenerationMode.I2VA
    assert res.source == "auto"
    assert res.reason_code == "AUTO_EMPTY_SCENE_I2VA"
    assert res.first_frame_asset_id == "asset-scene-1"
    assert res.blocked_code is None


def test_f1_auto_routing_continuity_safety_guards():
    # Every shot that continues the previous one holds that shot's own final latent rows in
    # Ref2VA, whatever else it binds: the previous shot's final frame is never a picture to
    # re-draw (that re-drawing is what made a chain drift one generation per shot).
    def continued(**extra):
        return resolve_shot_generation_mode(**{
            "fl2va_ready": True,
            "visible_subjects": ["Lin"],
            "previous_visible_subjects": ["Lin"],
            "continuity_mode": "last_frame",
            "has_continuity_source": True,
            **extra,
        })

    safe = continued()
    assert safe.mode == GenerationMode.REF2VA
    assert safe.source == "auto"
    assert safe.reason_code == "AUTO_CONTINUITY_LATENT_HOLD"
    assert safe.holds_tail_latent is True
    assert safe.uses_continuity_first_frame is False
    assert safe.blocked_code is None

    # A bound last-frame picture stays what it is in Ref2VA, a reference; it is no anchor.
    bound_last = continued(last_frame_bound=True, last_frame_asset_id="asset-tail")
    assert bound_last.mode == GenerationMode.REF2VA
    assert bound_last.holds_tail_latent is True
    assert bound_last.last_frame_asset_id == "asset-tail"
    assert bound_last.warning and "参考图" in bound_last.warning

    # Audio reference, video reference and a newly entering performer change nothing.
    for extra in (
        {"has_audio_reference": True},
        {"has_video_reference": True},
        {"visible_subjects": ["Lin", "Stranger"]},
    ):
        guarded = continued(**extra)
        assert guarded.mode == GenerationMode.REF2VA
        assert guarded.reason_code == "AUTO_CONTINUITY_LATENT_HOLD"
        assert guarded.holds_tail_latent is True
        assert guarded.ignores_audio_references is False
        assert guarded.ignores_subject_references is False

    # The rule does not depend on the FL2VA option pack.
    without_fl2va = resolve_shot_generation_mode(
        fl2va_ready=False,
        continuity_mode="last_frame",
        has_continuity_source=True,
    )
    assert without_fl2va.holds_tail_latent is True
    assert without_fl2va.reason_code == "AUTO_CONTINUITY_LATENT_HOLD"

    # same_scene_cut starts on a cut: Ref2VA, and nothing is held.
    same_scene = resolve_shot_generation_mode(
        fl2va_ready=True,
        visible_subjects=["Lin"],
        previous_visible_subjects=["Lin"],
        has_audio_reference=False,
        continuity_mode="same_scene_cut",
        has_continuity_source=True,
    )
    assert same_scene.mode == GenerationMode.REF2VA
    assert same_scene.reason_code == "AUTO_SAME_SCENE_CUT_REF2VA"
    assert same_scene.holds_tail_latent is False


def test_f1_explicit_override_warns_on_ignored_refs_and_blocks_missing_weights():
    blocked = resolve_shot_generation_mode(
        explicit_mode="I2VA",
        fl2va_ready=False,
        picture_count=1,
        scene_picture_count=1,
    )
    assert blocked.mode == GenerationMode.I2VA
    assert blocked.blocked_code == "STRATEGY_BLOCKED"

    forced = resolve_shot_generation_mode(
        explicit_mode="FL2VA",
        fl2va_ready=True,
        has_audio_reference=True,
        subject_count=2,
        first_frame_bound=True,
        last_frame_bound=True,
        first_frame_asset_id="a1",
        last_frame_asset_id="a2",
    )
    assert forced.mode == GenerationMode.FL2VA
    assert forced.blocked_code is None
    assert forced.ignores_audio_references is True
    assert forced.ignores_subject_references is True
    assert forced.warning and "忽略" in forced.warning

    missing_last = resolve_shot_generation_mode(
        explicit_mode="FL2VA",
        fl2va_ready=True,
        first_frame_bound=True,
        last_frame_bound=False,
    )
    assert missing_last.blocked_code == "FL2VA_FRAME_SLOT_MISSING"


def test_f1_fl2va_next_first_frame_continuity_auto_manual_and_off():
    # A continued opening is a held tail in Ref2VA.  Keyframe modes have no tail to hold, so an
    # explicit I2VA/FL2VA override on a shot that continues the previous one is refused by name
    # instead of silently dropping the continuation.
    for mode in ("I2VA", "FL2VA"):
        for tail_mode in ("auto", "next_first_frame", "off"):
            overridden = resolve_shot_generation_mode(
                explicit_mode=mode,
                fl2va_ready=True,
                continuity_mode="last_frame",
                has_continuity_source=True,
                first_frame_bound=True,
                last_frame_bound=True,
                tail_continuity_mode=tail_mode,
                has_next_first_frame_source=True,
                next_shot_code="ep02-s07",
            )
            assert overridden.source == "explicit"
            assert overridden.mode.value == mode
            assert overridden.blocked_code == "LATENT_HOLD_REQUIRES_REF2VA"
            assert overridden.blocked_message and "Ref2VA" in overridden.blocked_message
    # Explicit Ref2VA on the same shot is the mode the continuation runs in.
    explicit_ref2va = resolve_shot_generation_mode(
        explicit_mode="Ref2VA",
        fl2va_ready=True,
        continuity_mode="last_frame",
        has_continuity_source=True,
    )
    assert explicit_ref2va.mode == GenerationMode.REF2VA
    assert explicit_ref2va.blocked_code is None

    # Pinning this shot's last frame onto the next shot's first frame needs FL2VA, which cannot
    # hold a tail: the two requests are refused together, never one of them dropped.
    pinned = resolve_shot_generation_mode(
        fl2va_ready=True,
        visible_subjects=["Lin"],
        previous_visible_subjects=["Lin"],
        continuity_mode="last_frame",
        has_continuity_source=True,
        tail_continuity_mode="next_first_frame",
        has_next_first_frame_source=True,
        next_shot_code="ep02-s07",
    )
    assert pinned.mode == GenerationMode.REF2VA
    assert pinned.blocked_code == "TAIL_FRAME_ANCHOR_UNSUPPORTED_WITH_LATENT_HOLD"
    assert pinned.blocked_message and "尾帧" in pinned.blocked_message

    # The same opt-in on a shot that starts on a cut still bridges to the next shot's first frame.
    cut_bridge = resolve_shot_generation_mode(
        fl2va_ready=True,
        continuity_mode="cut",
        first_frame_bound=True,
        tail_continuity_mode="next_first_frame",
        has_next_first_frame_source=True,
        next_shot_code="ep02-s07",
    )
    assert cut_bridge.mode == GenerationMode.FL2VA
    assert cut_bridge.reason_code == "AUTO_EXPLICIT_FIRST_LAST_FL2VA"
    assert cut_bridge.uses_continuity_last_frame is True

    explicit_bridge = resolve_shot_generation_mode(
        explicit_mode="FL2VA",
        fl2va_ready=True,
        continuity_mode="cut",
        first_frame_bound=True,
        tail_continuity_mode="next_first_frame",
        has_next_first_frame_source=True,
        next_shot_code="ep02-s07",
    )
    assert explicit_bridge.blocked_code is None
    assert explicit_bridge.uses_continuity_last_frame is True
    assert "ep02-s07" in explicit_bridge.reason

    # ...and refuses by name when that next shot has no passed take to take a frame from.
    missing_next_video = resolve_shot_generation_mode(
        explicit_mode="FL2VA",
        fl2va_ready=True,
        continuity_mode="cut",
        first_frame_bound=True,
        tail_continuity_mode="next_first_frame",
        has_next_first_frame_source=False,
        next_shot_code="ep02-s07",
    )
    assert missing_next_video.blocked_code == "FL2VA_FRAME_SLOT_MISSING"
    assert missing_next_video.blocked_message and "ep02-s07" in missing_next_video.blocked_message


def _ref(
    label: str,
    asset_id: str,
    use_as: ReferenceUse,
    *,
    role: str = "",
    asset_role: str | None = None,
    entity_id: str | None = None,
    frame_role: FrameRole | None = None,
) -> ReferenceManifestItem:
    return ReferenceManifestItem(
        label=label,
        asset_id=asset_id,
        use_as=use_as,
        role=role,
        asset_role=asset_role,
        entity_id=entity_id,
        frame_role=frame_role,
        sha256="a" * 64,
        storage_key=f"assets/{asset_id}.png",
        content_type="image/png",
    )


def test_f1_compiler_222_i2va_empty_scene_and_continuity_zero_dangling_tags():
    from shine.h3.compiler import (
        LEGACY_2220_VERSIONS,
        LEGACY_FL2VA_V222_COMPILER_VERSION,
    )

    compiler = H3PromptCompiler()
    assert COMPILER_VERSION == "shine-h3-compiler/2.25.0"
    assert LEGACY_DIRECTOR_CONVERGENCE_V221_COMPILER_VERSION == "shine-h3-compiler/2.21.0"
    assert LEGACY_FL2VA_V222_COMPILER_VERSION == "shine-h3-compiler/2.22.0"
    assert len(LEGACY_2210_VERSIONS) == 29
    assert len(LEGACY_2220_VERSIONS) == 30
    assert len(KNOWN_COMPILER_VERSIONS) == 33

    # 1. Pure empty environment I2VA (2.23.0 clean + 2.22.0 exact historical replay)
    empty_spec = ShotSpec(
        story_beat="Slow dolly across an empty ancient stone courtyard under drifting morning mist.",
        duration_target_s=5.0,
        style_version_id="style-1",
        characters=[],
        camera={"shot_size": "wide", "movement": "Slow forward dolly."},
        blocking=ShotBlocking(axis="group_1", placements=[]),
        environment=ShotEnvironment(
            depth="Ancient tiled courtyard.",
            light="Morning mist.",
            micro_motion="Drifting mist.",
        ),
        timeline=[
            TemporalBeat(
                start_s=0.0,
                end_s=5.0,
                action="Mist drifts past stone eaves.",
                camera="Slow dolly.",
                subjects=[],
            )
        ],
    )
    empty_manifest = [
        _ref(
            "<Picture 1>",
            "scene-1",
            ReferenceUse.PICTURE,
            role="location",
            asset_role="location",
            frame_role=FrameRole.FIRST,
        )
    ]
    res_empty_v222 = compiler.compile(
        spec=empty_spec,
        style=_style(),
        manifest=empty_manifest,
        project_language="Chinese",
        mode_hint=GenerationMode.I2VA,
        compiler_version=LEGACY_FL2VA_V222_COMPILER_VERSION,
    )
    assert res_empty_v222.compiler_version == "shine-h3-compiler/2.22.0"
    assert "completely unpopulated environment of <Picture 1>" in res_empty_v222.prompt
    assert "empty of people" in res_empty_v222.prompt

    res_empty = compiler.compile(
        spec=empty_spec,
        style=_style(),
        manifest=empty_manifest,
        project_language="Chinese",
        mode_hint=GenerationMode.I2VA,
    )
    assert res_empty.compiler_version == "shine-h3-compiler/2.25.0"
    assert res_empty.mode == GenerationMode.I2VA
    assert (
        "preserve the exact framing, architecture, color temperature, and lighting of <Picture 1>"
        in res_empty.prompt
    )
    assert "Performers act with closed mouths" not in res_empty.prompt
    assert "real human performers" not in res_empty.prompt
    assert "Blocking:" not in res_empty.prompt
    assert "Editing rhythm:" not in res_empty.prompt
    assert "Color palette:" not in res_empty.prompt
    assert "Lighting and tone:" not in res_empty.prompt
    assert "impact acoustics" not in res_empty.prompt
    assert "Full, dynamic diegetic soundscape throughout" in res_empty.prompt
    assert "this shot has no dialogue." in res_empty.prompt
    assert not re.findall(r"<(?:Subject|Audio|Video)\s+\d+>", res_empty.prompt)

    # 2. Tail-frame continuity I2VA with {{C1}} token resolved without <Subject N>
    cont_spec = ShotSpec(
        story_beat="Lin turns toward the gate.",
        duration_target_s=5.0,
        style_version_id="style-1",
        characters=["林将军"],
        camera={"shot_size": "MS", "movement": "Steady follow."},
        blocking=ShotBlocking(
            axis="group_1",
            placements=[
                CharacterPlacement(
                    character="林将军",
                    zone=FrameZone.LEFT_MG,
                    facing=Facing.FACING_CAMERA,
                    posture="standing",
                )
            ],
        ),
        continuity={"mode": ContinuityMode.LAST_FRAME, "previous_shot_id": "shot-1"},
        timeline=[
            TemporalBeat(
                start_s=0.0,
                end_s=5.0,
                action="{{C1}} raises a lantern and steps forward.",
                camera="Steady follow.",
                subjects=["林将军"],
            )
        ],
        character_tokens={"{{C1}}": "林将军"},
    )
    cont_manifest = [
        _ref(
            "<Picture 1>",
            "cont-tail-1",
            ReferenceUse.PICTURE,
            role="continuity_derivative",
            frame_role=FrameRole.FIRST,
        )
    ]
    res_cont = compiler.compile(
        spec=cont_spec,
        style=_style(),
        manifest=cont_manifest,
        project_language="Chinese",
        mode_hint=GenerationMode.I2VA,
    )
    assert "continue directly from the exact composition" in res_cont.prompt
    assert "{{C1}}" not in res_cont.prompt
    assert not re.findall(r"<(?:Subject|Audio|Video)\s+\d+>", res_cont.prompt)

    # 3. Dual first + last frame FL2VA
    fl2va_manifest = [
        _ref("<Picture 1>", "f1", ReferenceUse.PICTURE, role="location", frame_role=FrameRole.FIRST),
        _ref("<Picture 2>", "f2", ReferenceUse.PICTURE, role="location", frame_role=FrameRole.LAST),
    ]
    res_fl = compiler.compile(
        spec=empty_spec,
        style=_style(),
        manifest=fl2va_manifest,
        project_language="Chinese",
        mode_hint=GenerationMode.FL2VA,
    )
    assert res_fl.mode == GenerationMode.FL2VA
    assert "Transition smoothly and continuously from the locked opening frame of <Picture 1>" in res_fl.prompt
    assert "to the closing composition of <Picture 2>" in res_fl.prompt
    assert "and posture of <Picture 2>" not in res_fl.prompt
    assert "Performers act with closed mouths" not in res_fl.prompt
    assert "<Picture 2>" in res_fl.prompt
    assert not re.findall(r"<(?:Subject|Audio|Video)\s+\d+>", res_fl.prompt)


def test_f1_all_29_historical_versions_replay_deterministically_and_ref2va_matches_221():
    compiler = H3PromptCompiler()
    spec = ShotSpec(
        story_beat="General watches the courtyard.",
        duration_target_s=6.0,
        style_version_id="style-1",
        characters=["General"],
        dialogue=[DialogueLine(speaker_id="General", text="戒备。", start_s=0.5, end_s=2.0)],
        camera={"shot_size": "MCU", "composition": "Medium close-up.", "movement": "Hold steady."},
        blocking=ShotBlocking(
            axis="group_1",
            placements=[
                CharacterPlacement(
                    character="General",
                    zone=FrameZone.CENTER_MG,
                    facing=Facing.FACING_CAMERA,
                    posture="standing",
                )
            ],
        ),
        timeline=[
            TemporalBeat(
                start_s=0.0,
                end_s=6.0,
                action="{{C1}} scans the horizon.",
                camera="Hold steady.",
                subjects=["General"],
            )
        ],
        character_tokens={"{{C1}}": "General"},
    )
    manifest = [
        _ref("<Subject 1>", "char-1", ReferenceUse.SUBJECT, role="General", entity_id="General"),
        _ref("<Picture 2>", "scene-1", ReferenceUse.PICTURE, role="location", asset_role="location"),
    ]
    # All 29 historical versions (1.2.1..2.21.0) replay cleanly and deterministically.
    for ver in LEGACY_2210_VERSIONS:
        first = compiler.compile(
            spec=spec,
            style=_style(),
            manifest=manifest,
            project_language="Chinese",
            mode_hint=GenerationMode.REF2VA,
            compiler_version=ver,
        )
        second = compiler.compile(
            spec=spec,
            style=_style(),
            manifest=manifest,
            project_language="Chinese",
            mode_hint=GenerationMode.REF2VA,
            compiler_version=ver,
        )
        assert first.compiler_version == ver
        assert first.prompt == second.prompt
        assert first.prompt_sha256 == second.prompt_sha256

    # Ref2VA in 2.22.0 stays byte-identical to 2.21.0!
    v221 = compiler.compile(
        spec=spec, style=_style(), manifest=manifest, project_language="Chinese",
        mode_hint=GenerationMode.REF2VA, compiler_version=LEGACY_DIRECTOR_CONVERGENCE_V221_COMPILER_VERSION,
    )
    v222 = compiler.compile(
        spec=spec, style=_style(), manifest=manifest, project_language="Chinese",
        mode_hint=GenerationMode.REF2VA, compiler_version=COMPILER_VERSION,
    )
    assert v222.prompt == v221.prompt
    assert v222.prompt_sha256 == v221.prompt_sha256
