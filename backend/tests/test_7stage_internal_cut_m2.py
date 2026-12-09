"""M2 unit & integration tests: mode_policy, Guide graph, H3PromptCompiler 2.25.0, real PNG derivation."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest

from shine.foundation.h3 import compile_h3_ref2va_graph, continuity_first_frame_guide_slot
from shine.h3.compiler import (
    COMPILER_VERSION,
    LEGACY_FL2VA_EMPTY_CLEAN_V223_COMPILER_VERSION,
    H3PromptCompiler,
)
from shine.h3.mode_policy import resolve_shot_generation_mode
from shine.media.continuity import derive_continuity_media
from shine.schemas import (
    GenerationMode,
    ReferenceManifestItem,
    ReferenceUse,
    ShotSpec,
    StyleBible,
)


def _style() -> StyleBible:
    return StyleBible(
        film_type="live_action",
        photography_language="restrained classical camera blocking with motivated movement",
        shot_blocking="clean left-right staging anchored to set landmarks",
        color_palette="warm amber tungsten key with cool rainy twilight fill",
        lighting_tone="naturalistic practical lamp light with deep shadow falloff",
        lens_texture="50mm anamorphic prime with fine 35mm film grain",
        editing_rhythm="measured dramatic beats with clear breath tails",
        sound_performance="diegetic room ambience with natural speech clarity",
    )


def _manifest_with_continuity() -> list[ReferenceManifestItem]:
    return [
        ReferenceManifestItem(
            label="<Subject 1>",
            asset_id="asset-char-1",
            sha256="a" * 64,
            storage_key="char1.png",
            content_type="image/png",
            use_as=ReferenceUse.SUBJECT,
            role="林晚",
            ordinal=0,
            entity_id="林晚",
            asset_role="character",
        ),
        ReferenceManifestItem(
            label="<Picture 2>",
            asset_id="asset-scene-1",
            sha256="b" * 64,
            storage_key="scene1.png",
            content_type="image/png",
            use_as=ReferenceUse.PICTURE,
            role="location",
            ordinal=1,
            asset_role="scene",
        ),
        ReferenceManifestItem(
            label="<Picture 3>",
            asset_id="art-cont-tail-1",
            sha256="c" * 64,
            storage_key="tail1.png",
            content_type="image/png",
            use_as=ReferenceUse.PICTURE,
            role="continuity_derivative",
            ordinal=2,
        ),
        ReferenceManifestItem(
            label="<Audio 1>",
            asset_id="asset-voice-1",
            sha256="d" * 64,
            storage_key="voice1.wav",
            content_type="audio/wav",
            use_as=ReferenceUse.AUDIO,
            role="林晚",
            ordinal=3,
            duration_s=4.0,
            entity_id="林晚",
            asset_role="voice",
        ),
    ]


def test_mode_policy_keeps_internal_cut_last_frame_in_ref2va_and_preserves_continuous_i2va():
    # Even when fl2va_ready=True, no audio, no video, no new cast:
    # internal_cut MUST stay Ref2VA (+ first-frame Guide), never auto-routed to I2VA!
    res_internal = resolve_shot_generation_mode(
        fl2va_ready=True,
        visible_subjects=["林晚"],
        previous_visible_subjects=["林晚"],
        has_audio_reference=False,
        has_video_reference=False,
        subject_count=1,
        picture_count=2,
        scene_picture_count=1,
        continuity_mode="last_frame",
        continuity_boundary_kind="internal_cut",
        has_continuity_source=True,
    )
    assert res_internal.mode == GenerationMode.REF2VA
    assert res_internal.source == "auto"
    assert res_internal.reason_code == "AUTO_INTERNAL_CUT_CONTINUITY_REF2VA"

    # Safe continuous last_frame (boundary_kind='continuous') preserves auto I2VA!
    res_cont = resolve_shot_generation_mode(
        fl2va_ready=True,
        visible_subjects=["林晚"],
        previous_visible_subjects=["林晚"],
        has_audio_reference=False,
        has_video_reference=False,
        subject_count=1,
        picture_count=2,
        scene_picture_count=1,
        continuity_mode="last_frame",
        continuity_boundary_kind="continuous",
        has_continuity_source=True,
    )
    assert res_cont.mode == GenerationMode.I2VA
    assert res_cont.reason_code == "AUTO_CONTINUITY_I2VA"

    # Explicit user override I2VA on internal_cut when fl2va_ready=False refuses
    # with STRATEGY_BLOCKED (no silent downgrade).
    res_blocked = resolve_shot_generation_mode(
        explicit_mode="I2VA",
        fl2va_ready=False,
        continuity_mode="last_frame",
        continuity_boundary_kind="internal_cut",
        has_continuity_source=True,
    )
    assert res_blocked.mode == GenerationMode.I2VA
    assert res_blocked.blocked_code == "STRATEGY_BLOCKED"


def test_ref2va_guide_slot_and_compiled_graph_wire_continuity_png_to_frame_zero():
    manifest = _manifest_with_continuity()
    guide_slot = continuity_first_frame_guide_slot(manifest, "last_frame")
    assert guide_slot == 3  # <Subject 1> (slot 1), <Picture 2> (slot 2), continuity <Picture 3> (slot 3)

    compiled_with_guide = compile_h3_ref2va_graph(
        image_count=3,
        audio_count=1,
        video_count=0,
        first_frame_guide_slot=guide_slot,
    )
    compiled_no_guide = compile_h3_ref2va_graph(
        image_count=3,
        audio_count=1,
        video_count=0,
        first_frame_guide_slot=None,
    )
    assert compiled_with_guide.graph_sha256 != compiled_no_guide.graph_sha256
    graph = compiled_with_guide.graph
    assert graph["32"]["class_type"] == "MiniMaxH3AddGuide"
    assert graph["32"]["inputs"]["frame_idx"] == 0
    # LoadImage node id for 1-based slot 3 is str(40 + 3 - 1) == "42".
    assert graph["32"]["inputs"]["image"] == ["42", 0]
    assert graph["50"]["inputs"]["conditioning"] == ["32", 0]


def test_compiler_v225_internal_cut_preroll_structure_and_v223_byte_identical_replay():
    assert COMPILER_VERSION == "shine-h3-compiler/2.25.0"
    compiler = H3PromptCompiler()
    manifest = _manifest_with_continuity()
    style = _style()

    spec = ShotSpec.model_validate({
        "story_beat": "{{C1}} looks up across the counter in the reverse angle.",
        "duration_target_s": 7.5,
        "style_version_id": "style-v1",
        "characters": ["林晚"],
        "character_tokens": {"{{C1}}": "林晚"},
        "camera": {
            "composition": "Reverse medium close-up framing {{C1}} on screen right.",
            "shot_size": "MCU",
            "move": "static",
            "movement": "The camera holds still.",
            "camera_setup": "reverse_focus",
            "scene_angle": "reverse",
        },
        "dialogue": [
            {"speaker_id": "林晚", "text": "表修好了吗？", "start_s": 1.0, "end_s": 2.4},
        ],
        "internal_cuts": [
            {
                "start_s": 4.5,
                "beat_id": "B3",
                "visual_description": "Close-up on the ticking brass pocket watch on the velvet tray.",
                "characters": [],
            }
        ],
        "timeline": [
            {
                "start_s": 0.5,
                "end_s": 4.5,
                "action": "{{C1}} leans slightly toward the desk lamp.",
                "expression": "Curious eyes.",
                "camera": "The camera holds still.",
                "subjects": ["林晚"],
            },
            {
                "start_s": 4.5,
                "end_s": 7.5,
                "action": "The second hand ticks past twelve on the velvet tray.",
                "expression": "",
                "camera": "The camera holds still.",
                "subjects": [],
            },
        ],
        "entry_state": "{{C1}} looks toward the desk lamp.",
        "exit_state": "The pocket watch gleams on the velvet tray.",
        "continuity": {
            "mode": "last_frame",
            "previous_shot_id": "shot-prev-1",
            "boundary_kind": "internal_cut",
            "pre_roll_s": 0.5,
        },
    })

    res_v225 = compiler.compile(spec=spec, style=style, manifest=manifest, compiler_version=COMPILER_VERSION)
    assert res_v225.compiler_version == "shine-h3-compiler/2.25.0"
    detailed = res_v225.sections["detailed_description"]
    # [Shot 1] holds <Picture 3> from 0.00s to 0.50s with no dialogue/story action.
    lines = detailed.splitlines()
    assert lines[0].startswith("[Shot 1] From 0.00s to 0.50s, open directly on <Picture 3>")
    assert "<d>" not in lines[0]
    # [Shot 2] opens with a clean hard cut at 00:00.500 and holds the main shot & dialogue.
    assert lines[1].startswith("[Shot 2] At 00:00.500, a clean hard cut to a new camera angle")
    assert "<d>[Chinese] 表修好了吗？</d>" in lines[1]
    assert "continue directly from <Picture 3>" not in lines[1]
    # Story internal cut becomes [Shot 3] at 00:04.500!
    assert lines[2].startswith("[Shot 3] At 00:04.500, a clean hard cut to an empty frame")
    # Subject definitions scope <Picture 3> to [Shot 1] pre-roll only, and <Picture 2> scene plate to [Shot 2].
    subj_defs = res_v225.sections["subject_definitions"]
    retention = res_v225.sections["retention_analysis"]
    assert "0.00s to 0.50s" in subj_defs
    assert "<Picture 2> is the empty environment and lighting reference for [Shot 2]" in subj_defs
    assert "pre-roll visual context" in retention
    assert "<Picture 2> ([Shot 2] environment reference)" in retention

    # Continuous last_frame (without internal_cut pre-roll) stays BYTE-IDENTICAL between 2.23.0 and 2.25.0!
    cont_spec = ShotSpec.model_validate({
        "story_beat": "{{C1}} steps forward smoothly.",
        "duration_target_s": 6.0,
        "style_version_id": "style-v1",
        "characters": ["林晚"],
        "character_tokens": {"{{C1}}": "林晚"},
        "continuity": {"mode": "last_frame", "previous_shot_id": "shot-prev-1"},
    })
    c_223 = compiler.compile(
        spec=cont_spec, style=style, manifest=manifest,
        compiler_version=LEGACY_FL2VA_EMPTY_CLEAN_V223_COMPILER_VERSION,
    )
    c_225 = compiler.compile(
        spec=cont_spec, style=style, manifest=manifest,
        compiler_version=COMPILER_VERSION,
    )
    assert c_225.prompt == c_223.prompt
    assert c_225.prompt_sha256 == c_223.prompt_sha256


def test_compiler_v225_internal_cut_to_empty_frame_declares_no_characters():
    compiler = H3PromptCompiler()
    manifest = [
        ReferenceManifestItem(
            label="<Picture 1>",
            asset_id="asset-scene-empty",
            sha256="b" * 64,
            storage_key="empty.png",
            content_type="image/png",
            use_as=ReferenceUse.PICTURE,
            role="location",
            ordinal=0,
            asset_role="scene",
        ),
        ReferenceManifestItem(
            label="<Picture 2>",
            asset_id="art-cont-tail-2",
            sha256="c" * 64,
            storage_key="tail2.png",
            content_type="image/png",
            use_as=ReferenceUse.PICTURE,
            role="continuity_derivative",
            ordinal=1,
        ),
    ]
    spec = ShotSpec.model_validate({
        "story_beat": "Rain falls on the empty cobblestone alley.",
        "duration_target_s": 5.5,
        "style_version_id": "style-v1",
        "characters": [],
        "blocking": {"axis": "group_1", "placements": []},
        "continuity": {
            "mode": "last_frame",
            "previous_shot_id": "shot-prev-1",
            "boundary_kind": "internal_cut",
            "pre_roll_s": 0.5,
        },
    })
    res = compiler.compile(spec=spec, style=_style(), manifest=manifest)
    lines = res.sections["detailed_description"].splitlines()
    assert lines[0].startswith("[Shot 1] From 0.00s to 0.50s, open directly on <Picture 2>")
    assert lines[1].startswith("[Shot 2] At 00:00.500, a clean hard cut to an empty frame with no characters visible.")


@pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
    reason="ffmpeg/ffprobe unavailable",
)
def test_derive_continuity_media_extracts_real_last_decodable_png_and_rejects_hash_mismatch(tmp_path: Path):
    src = tmp_path / "source.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "color=c=red:s=160x90:r=24:d=0.5",
            "-f", "lavfi", "-i", "color=c=blue:s=160x90:r=24:d=0.5",
            "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]",
            "-map", "[v]", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(src),
        ],
        check=True,
        capture_output=True,
    )
    sha = hashlib.sha256(src.read_bytes()).hexdigest()
    media = derive_continuity_media(src, sha, "last_frame")
    assert media.content_type == "image/png"
    assert media.content.startswith(b"\x89PNG\r\n\x1a\n")
    assert media.source_sha256 == sha

    with pytest.raises(ValueError, match="CONTINUITY_SOURCE_HASH_MISMATCH"):
        derive_continuity_media(src, "0" * 64, "last_frame")
