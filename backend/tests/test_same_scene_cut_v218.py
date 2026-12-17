"""Comprehensive tests for H3 Ref2VA same_scene_cut visual memory (compiler 2.18.0)."""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
import struct
import subprocess
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from shine.agents import continuity_engine as engine
from shine.agents import scene_director
from shine.comfy.capabilities import SOFT, continuity_capability
from shine.comfy.graph_compiler import compile_ref2va_workflow
from shine.comfyops.production_series import _next_runnable_item, _source_items
from shine.config import Settings
from shine.db import Base, make_engine, make_session_factory
from shine.foundation.h3 import continuity_first_frame_guide_slot, same_scene_cut_window
from shine.h3.compiler import (
    COMPILER_VERSION,
    KNOWN_COMPILER_VERSIONS,
    LEGACY_2170_VERSIONS,
    LEGACY_SAME_SCENE_CUT_V218_COMPILER_VERSION,
    LEGACY_SUBJECT_CONVERGENCE_V217_COMPILER_VERSION,
    H3PromptCompiler,
)
from shine.h3.rulebook import recompile_for_provenance
from shine.main import create_app
from shine.manual4.h3.spec_review import evaluate_prompt_reference_alignment, review_h3_prompt
from shine.manual4.storage.migrations import ensure_m4_schema
from shine.manual4.worker import execute_next_m4_run
from shine.media.continuity import (
    continuity_source_jobs,
    derive_continuity_media,
    prepare_continuity_artifact,
)
from shine.media.probe import probe_file
from shine.models import (
    Job,
    JobAttempt,
    JobDependency,
    MediaArtifact,
    ProductionSeries,
    ProductionSeriesItem,
    Project,
    Shot,
    StyleVersion,
    utcnow,
)
from shine.schemas import (
    ContinuityMode,
    ContinuitySettings,
    GenerationMode,
    ReferenceManifestItem,
    ReferenceUse,
    ShotBindingInput,
    ShotSpec,
    StyleBible,
)
from shine.services import (
    build_reference_manifest,
    mark_stale_descendants,
    resolve_scene_angle_views,
)

pytestmark = pytest.mark.unit

LOCAL_ACTION_HEADERS = {"x-shine-local-action": "1"}


def _minimal_png(width: int = 16, height: int = 16) -> bytes:
    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw = b"".join(b"\x00" + (b"\x20\x60\xd0" * width) for _ in range(height))
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b"")


def _style_en() -> StyleBible:
    return StyleBible(
        photography_language="Naturalistic 35mm live-action cinema with steady eye-level framing",
        color_palette="Warm tungsten practicals with cool rain-wet slate shadows",
        lighting_tone="Directional key from a tall window beside the wooden desk",
        lens_texture="35mm and 50mm anamorphic lenses with natural skin texture and gentle grain",
        shot_blocking="Balanced two-person desk staging anchored to fixed room landmarks",
        editing_rhythm="Measured dramatic pacing with clean hard cuts",
        sound_performance="Grounded room tone, subtle footsteps, no non-diegetic score",
        film_type="live_action",
    )


def _make_asset(asset_id: str, *, role: str, entity_id: str = "", provenance: dict | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        id=asset_id,
        role=role,
        entity_id=entity_id or asset_id,
        sha256=hashlib.sha256(asset_id.encode()).hexdigest(),
        storage_path=f"assets/{asset_id}.png",
        content_type="image/png",
        duration_s=None,
        provenance=provenance or {},
    )


def _make_scene_sheet_asset(asset_id: str = "scene-4v") -> SimpleNamespace:
    views = {}
    for angle in ("front", "left", "right", "reverse"):
        views[angle] = {
            "storage_path": f"assets/{asset_id}_{angle}.png",
            "sha256": hashlib.sha256(f"{asset_id}:{angle}".encode()).hexdigest(),
        }
    return _make_asset(
        asset_id,
        role="scene",
        entity_id="Study Room",
        provenance={"scene_sheet": {"version": 1, "views": views}},
    )


def _make_test_mp4(path: Path, duration_s: float, *, width: int = 320, height: int = 180) -> str:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg not installed")
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"color=c=blue:s={width}x{height}:r=24:d={duration_s}",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency=440:duration={duration_s}",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-shortest",
        str(path),
    ]
    res = subprocess.run(cmd, capture_output=True, timeout=60, check=False)
    assert res.returncode == 0, res.stderr.decode("utf-8", errors="replace")
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---------------------------------------------------------------------------
# 1.1 Data contract, hash compatibility, capability mapping & no guide slot
# ---------------------------------------------------------------------------


def test_continuity_contract_backcompat_and_capability_mapping():
    assert ContinuityMode.SAME_SCENE_CUT == "same_scene_cut"
    normalized = ContinuitySettings.model_validate({"mode": "SAME_SCENE_CUT_CONTINUITY"})
    assert normalized.mode == ContinuityMode.SAME_SCENE_CUT

    # Legacy default ShotSpec serialization omits all new fields -> byte-identical hash.
    legacy = ContinuitySettings(mode=ContinuityMode.CUT)
    dumped = legacy.model_dump(mode="json")
    assert set(dumped.keys()) == {
        "mode",
        "previous_shot_id",
        "previous_job_id",
        "reference_start_s",
        "reference_end_s",
        "notes",
    }
    assert "anchor_shot_id" not in dumped
    assert "anchor_job_id" not in dumped
    assert "carry_prev_tail" not in dumped
    assert "blocking_anchor" not in dumped

    # Non-default values serialize cleanly.
    rich = ContinuitySettings(
        mode=ContinuityMode.SAME_SCENE_CUT,
        anchor_shot_id="shot-1",
        anchor_job_id="job-1",
        carry_prev_tail=True,
        blocking_anchor="Li Wei on screen-left beside the wooden desk; Shen Qing on screen-right near the window",
    )
    rich_dump = rich.model_dump(mode="json")
    assert rich_dump["anchor_shot_id"] == "shot-1"
    assert rich_dump["anchor_job_id"] == "job-1"
    assert rich_dump["carry_prev_tail"] is True
    assert "Li Wei on screen-left" in rich_dump["blocking_anchor"]

    # Capability & graph compiler invariants.
    assert continuity_capability("same_scene_cut") == SOFT
    manifest = [
        ReferenceManifestItem(
            label="<Subject 1>",
            asset_id="c1",
            sha256="a" * 64,
            storage_key="c1.png",
            content_type="image/png",
            use_as=ReferenceUse.SUBJECT,
            asset_role="character",
        ),
        ReferenceManifestItem(
            label="<Video 1>",
            asset_id="v1",
            sha256="b" * 64,
            storage_key="v1.mp4",
            content_type="video/mp4",
            use_as=ReferenceUse.VIDEO,
            role="continuity_derivative",
            duration_s=4.0,
        ),
    ]
    assert continuity_first_frame_guide_slot(manifest, "same_scene_cut") is None
    compiled_graph = compile_ref2va_workflow(
        image_count=1,
        video_count=1,
        first_frame_guide_slot=continuity_first_frame_guide_slot(manifest, "same_scene_cut"),
    )
    assert all(node.get("class_type") != "MiniMaxH3AddGuide" for node in compiled_graph.graph.values())
    assert "reference_video_1" in compiled_graph.parameter_map


# ---------------------------------------------------------------------------
# 1.5 Compiler 2.17.0 byte-identical freeze & 2.18.0 same_scene_cut output
# ---------------------------------------------------------------------------


def test_compiler_217_frozen_and_218_same_scene_cut_compilation():
    assert LEGACY_SUBJECT_CONVERGENCE_V217_COMPILER_VERSION == "shine-h3-compiler/2.17.0"
    assert LEGACY_SAME_SCENE_CUT_V218_COMPILER_VERSION == "shine-h3-compiler/2.18.0"
    assert COMPILER_VERSION == "shine-h3-compiler/2.25.0"
    assert LEGACY_SUBJECT_CONVERGENCE_V217_COMPILER_VERSION in LEGACY_2170_VERSIONS
    assert LEGACY_SUBJECT_CONVERGENCE_V217_COMPILER_VERSION in KNOWN_COMPILER_VERSIONS
    assert COMPILER_VERSION in KNOWN_COMPILER_VERSIONS

    compiler = H3PromptCompiler()
    style = _style_en()

    # 1) 2.17.0 byte-identical provenance replay check on standard Ref2VA cut shot.
    cut_spec = ShotSpec(
        style_version_id="sv-1",
        story_beat="Li Wei examines the brass clock on the oak desk.",
        characters=["Li Wei"],
        duration_target_s=6.0,
        camera={"composition": "Medium shot across the oak desk.", "movement": "The camera holds still."},
        sound={"environment": "Quiet study room."},
    )
    cut_manifest = [
        ReferenceManifestItem(
            label="<Subject 1>",
            asset_id="c1",
            sha256="1" * 64,
            storage_key="c1.png",
            content_type="image/png",
            use_as=ReferenceUse.SUBJECT,
            entity_id="Li Wei",
            asset_role="character",
        ),
        ReferenceManifestItem(
            label="<Picture 2>",
            asset_id="s1",
            sha256="2" * 64,
            storage_key="s1.png",
            content_type="image/png",
            use_as=ReferenceUse.PICTURE,
            role="scene_angle:front",
            asset_role="scene",
        ),
    ]
    c217 = compiler.compile(
        spec=cut_spec,
        style=style,
        manifest=cut_manifest,
        project_language="Chinese",
        mode_hint=GenerationMode.REF2VA,
        compiler_version=LEGACY_SUBJECT_CONVERGENCE_V217_COMPILER_VERSION,
    )
    c218_cut = compiler.compile(
        spec=cut_spec,
        style=style,
        manifest=cut_manifest,
        project_language="Chinese",
        mode_hint=GenerationMode.REF2VA,
        compiler_version=LEGACY_SAME_SCENE_CUT_V218_COMPILER_VERSION,
    )
    assert c217.compiler_version == "shine-h3-compiler/2.17.0"
    assert c218_cut.compiler_version == "shine-h3-compiler/2.18.0"
    assert c217.prompt == c218_cut.prompt  # Non-same_scene_cut shot stays identical across 2.17 -> 2.18.

    polluted_style = style.model_copy(update={
        "shot_blocking": "Li Wei and Shen Qing face each other beside a tall pagoda.",
        "editing_rhythm": "Use the tall pagoda as the visual anchor for every cut.",
    })
    original = polluted_style.model_dump(mode="json")
    for shot_spec, bible in (
        (cut_spec, polluted_style),
        (cut_spec.model_copy(update={"prompt_style": polluted_style}), style),
    ):
        new_render = compiler.compile(
            spec=shot_spec, style=bible, manifest=cut_manifest, mode_hint=GenerationMode.REF2VA,
        )
        assert "tall pagoda" not in new_render.prompt
        assert "Shen Qing" not in new_render.prompt
        assert "oak desk" in new_render.prompt
        assert style.lighting_tone.rstrip(".") in new_render.prompt
        assert new_render.sections["non_diegetic_music"] == "N/A"
        historical_render = compiler.compile(
            spec=shot_spec, style=bible, manifest=cut_manifest, mode_hint=GenerationMode.REF2VA,
            compiler_version=LEGACY_SAME_SCENE_CUT_V218_COMPILER_VERSION,
        )
        assert "tall pagoda" in historical_render.prompt
    assert polluted_style.model_dump(mode="json") == original

    frozen_req = SimpleNamespace(
        compiler_version=LEGACY_SUBJECT_CONVERGENCE_V217_COMPILER_VERSION,
        shot_spec=cut_spec,
        style_snapshot=style,
        reference_manifest=cut_manifest,
        generation_mode=GenerationMode.REF2VA,
        project_language="Chinese",
        compiled_prompt=c217.prompt,
        compiled_prompt_sections=c217.sections,
        prompt_sha256=c217.prompt_sha256,
        strategy=None,
    )
    replayed, variant = recompile_for_provenance(frozen_req)
    assert variant is None
    assert replayed.prompt == c217.prompt
    assert replayed.prompt_sha256 == c217.prompt_sha256

    # 2) 2.18.0 same_scene_cut with <Video 1> + <Video 2> + downgraded scene plate + blocking_anchor.
    ssc_spec = ShotSpec(
        style_version_id="sv-1",
        story_beat="Over-the-shoulder reverse shot on Shen Qing replying across the oak desk.",
        characters=["Li Wei", "Shen Qing"],
        duration_target_s=6.0,
        camera={
            "composition": "Reverse medium close-up over Li Wei's shoulder favoring Shen Qing.",
            "movement": "The camera holds still.",
            "camera_setup": "ots_focus",
            "scene_angle": "reverse",
        },
        continuity=ContinuitySettings(
            mode=ContinuityMode.SAME_SCENE_CUT,
            anchor_shot_id="shot-est",
            anchor_job_id="job-est",
            previous_shot_id="shot-prev",
            previous_job_id="job-prev",
            carry_prev_tail=True,
            blocking_anchor="Li Wei on screen-left beside the oak desk; Shen Qing on screen-right near the tall window",
        ),
        sound={"environment": "Quiet study room."},
    )
    ssc_manifest = [
        ReferenceManifestItem(
            label="<Subject 1>",
            asset_id="c1",
            sha256="1" * 64,
            storage_key="c1.png",
            content_type="image/png",
            use_as=ReferenceUse.SUBJECT,
            entity_id="Li Wei",
            asset_role="character",
        ),
        ReferenceManifestItem(
            label="<Subject 2>",
            asset_id="c2",
            sha256="2" * 64,
            storage_key="c2.png",
            content_type="image/png",
            use_as=ReferenceUse.SUBJECT,
            entity_id="Shen Qing",
            asset_role="character",
        ),
        ReferenceManifestItem(
            label="<Picture 3>",
            asset_id="s1",
            sha256="3" * 64,
            storage_key="s1_reverse.png",
            content_type="image/png",
            use_as=ReferenceUse.PICTURE,
            role="scene_angle:reverse",
            asset_role="scene",
        ),
        ReferenceManifestItem(
            label="<Picture 4>",
            asset_id="p_anchor",
            sha256="4" * 64,
            storage_key="anchor_mid.png",
            content_type="image/png",
            use_as=ReferenceUse.PICTURE,
            role="continuity_derivative",
        ),
        ReferenceManifestItem(
            label="<Video 1>",
            asset_id="v2",
            sha256="5" * 64,
            storage_key="v2.mp4",
            content_type="video/mp4",
            use_as=ReferenceUse.VIDEO,
            role="continuity_derivative",
            duration_s=2.0,
        ),
    ]
    c218 = compiler.compile(
        spec=ssc_spec,
        style=style,
        manifest=ssc_manifest,
        project_language="Chinese",
        mode_hint=GenerationMode.REF2VA,
        compiler_version=LEGACY_SAME_SCENE_CUT_V218_COMPILER_VERSION,
    )
    defs = c218.sections["subject_definitions"]
    ret = c218.sections["retention_analysis"]
    summary = c218.sections["summary"]
    desc = c218.sections["detailed_description"]

    assert (
        "<Picture 4> is the still establishing spatial, lighting, and wardrobe reference "
        "from the current scene."
        in defs
    )
    assert (
        "<Video 1> is the preceding-shot spatial update showing the latest performer positions "
        "and held props."
        in defs
    )
    assert "<Picture 3> is the visible wall architecture and background detail reference" in defs
    assert "integrated directly inside the live scene lighting and environment from 0.0s" in ret
    assert "<Picture 4> ([Shot 1] scene spatial memory): partially_preserved" in ret
    assert "<Video 1> (preceding-shot spatial update): partially_preserved" in ret
    assert "do NOT continue" not in ret
    assert "without continuing" not in desc
    assert "video continuation" not in summary
    # Camera-first: new camera setup must appear BEFORE spatial continuity reference in [Shot 1].
    cam_pos = desc.index("Reverse medium close-up")
    cont_pos = desc.index("Maintain the exact room landmarks")
    assert cam_pos < cont_pos
    assert "<Picture 4>" in desc and "<Video 1>" in desc
    assert (
        "Spatial axis lock: Li Wei on screen-left beside the oak desk; "
        "Shen Qing on screen-right near the tall window."
    ) in desc
    assert "non_diegetic_music:\nN/A" in c218.prompt


# ---------------------------------------------------------------------------
# 1.3 12-file slot budget & reverse-angle scene plate complement
# ---------------------------------------------------------------------------


def test_budget_reservation_protects_subjects_and_picks_reverse_plate():
    scene_asset = _make_scene_sheet_asset("scene-4v")
    subjects = [_make_asset(f"char-{i}", role="character", entity_id=f"Char{i}") for i in range(1, 7)]
    props = [_make_asset(f"prop-{i}", role="prop", entity_id=f"key{i}") for i in range(1, 4)]
    video_anchor = SimpleNamespace(
        id="vid-anchor",
        role="continuity_derivative",
        entity_id=None,
        sha256="a" * 64,
        storage_path="cont/anchor.mp4",
        content_type="video/mp4",
        duration_s=4.0,
        provenance={},
    )
    video_tail = SimpleNamespace(
        id="vid-tail",
        role="continuity_derivative",
        entity_id=None,
        sha256="b" * 64,
        storage_path="cont/tail.mp4",
        content_type="video/mp4",
        duration_s=2.5,
        provenance={},
    )

    assets = {a.id: a for a in [*subjects, *props, scene_asset, video_anchor, video_tail]}
    # 6 subjects + 3 active props + 1 scene + 2 videos = 12 total -> tight budget (>=11):
    # same-direction cut omits scene plate to stay strictly within budget while keeping 100% subjects & props.
    bindings = [
        *[ShotBindingInput(asset_id=s.id, use_as=ReferenceUse.SUBJECT, ordinal=i) for i, s in enumerate(subjects)],
        *[ShotBindingInput(asset_id=p.id, use_as=ReferenceUse.PICTURE, ordinal=6 + i) for i, p in enumerate(props)],
        ShotBindingInput(asset_id=scene_asset.id, use_as=ReferenceUse.PICTURE, ordinal=9),
        ShotBindingInput(asset_id=video_anchor.id, use_as=ReferenceUse.VIDEO, role="continuity_derivative", ordinal=10),
        ShotBindingInput(asset_id=video_tail.id, use_as=ReferenceUse.VIDEO, role="continuity_derivative", ordinal=11),
    ]
    same_dir_spec = ShotSpec(
        style_version_id="sv-1",
        story_beat="Medium close-up with key1, key2, key3 visible on the table.",
        characters=[f"Char{i}" for i in range(1, 7)],
        duration_target_s=6.0,
        camera={"composition": "Medium close-up.", "move": "pan", "scene_angle": "front", "scene_angle_end": "left"},
        continuity=ContinuitySettings(
            mode=ContinuityMode.SAME_SCENE_CUT,
            anchor_shot_id="s1",
            previous_shot_id="s2",
            carry_prev_tail=True,
        ),
    )
    manifest = build_reference_manifest(bindings, assets, shot_spec=same_dir_spec)
    assert len(manifest) <= 12
    subject_ids = {m.asset_id for m in manifest if m.use_as == ReferenceUse.SUBJECT}
    assert subject_ids == {s.id for s in subjects}
    assert all(m.asset_id != scene_asset.id for m in manifest)  # omitted on tight same-direction cut
    assert sum(1 for m in manifest if m.use_as == ReferenceUse.VIDEO) == 2

    # 180-degree reverse/OTS shot under same_scene_cut caps scene plates to 1 and selects complementary 'reverse' view
    # even when camera declares a cross-angle move and scene_angle_end.
    reverse_spec = ShotSpec(
        style_version_id="sv-1",
        story_beat="Over-the-shoulder reverse shot on Char2.",
        characters=["Char1", "Char2"],
        duration_target_s=6.0,
        camera={
            "composition": "Over-the-shoulder reverse angle.",
            "camera_setup": "ots_focus",
            "move": "pan",
            "scene_angle_end": "left",
        },
        continuity=ContinuitySettings(
            mode=ContinuityMode.SAME_SCENE_CUT,
            anchor_shot_id="s1",
            previous_shot_id="s1",
        ),
    )
    expanded = resolve_scene_angle_views(
        scene_asset,
        reverse_spec,
        extra_image_slots=5,
        extra_total_slots=5,
        same_scene_cut=True,
    )
    assert len(expanded) == 1
    assert expanded[0]["angle"] == "reverse"

    rev_bindings = [
        ShotBindingInput(asset_id=subjects[0].id, use_as=ReferenceUse.SUBJECT, ordinal=0),
        ShotBindingInput(asset_id=subjects[1].id, use_as=ReferenceUse.SUBJECT, ordinal=1),
        ShotBindingInput(asset_id=scene_asset.id, use_as=ReferenceUse.PICTURE, ordinal=2),
    ]
    rev_manifest = build_reference_manifest(rev_bindings, assets, shot_spec=reverse_spec)
    scene_items = [m for m in rev_manifest if m.asset_role == "scene"]
    assert len(scene_items) == 1
    assert scene_items[0].role == "scene_angle:reverse"
    assert not any(item.role == "continuity_derivative" for item in rev_manifest)
    reverse_prompt = H3PromptCompiler().compile(
        spec=reverse_spec, style=_style_en(), manifest=rev_manifest, mode_hint=GenerationMode.REF2VA,
    )
    shot_opening = reverse_prompt.sections["detailed_description"]
    assert shot_opening.startswith("[Shot 1] The first rendered frame is already in this camera setup.")
    assert shot_opening.index("over-the-shoulder") < shot_opening.index("Photography language:")
    assert "Keep the room landmarks and practical lighting from <Picture 3>" in reverse_prompt.prompt
    assert "established in shot s1" not in reverse_prompt.prompt


# ---------------------------------------------------------------------------
# 1.2 Multi-source continuity derivation, content-addressed reuse & DAG invalidation
# ---------------------------------------------------------------------------


def test_same_scene_cut_window_derivation_and_multi_source_invalidation(tmp_path: Path):
    # Window bounds check.
    assert same_scene_cut_window(4.0, "scene_anchor") == (0.0, 4.0)
    assert same_scene_cut_window(6.0, "scene_anchor") == (0.5, 4.5)
    assert same_scene_cut_window(6.0, "prev_tail") == (4.0, 6.0)
    assert same_scene_cut_window(2.0, "prev_tail") == (0.0, 2.0)
    with pytest.raises(ValueError, match="CONTINUITY_REFERENCE_WINDOW_INVALID"):
        same_scene_cut_window(1.5, "scene_anchor")

    # Real FFmpeg derivation: scene_anchor -> mid-clip PNG (<Picture N>), prev_tail -> 2.0s silent MP4 (<Video 1>).
    src_6s = tmp_path / "anchor_6s.mp4"
    sha_6s = _make_test_mp4(src_6s, 6.0)
    anchor_media = derive_continuity_media(src_6s, sha_6s, "same_scene_cut", role_slot="scene_anchor")
    assert anchor_media.content_type == "image/png"
    assert anchor_media.start_s == 3.0 and anchor_media.end_s is None and anchor_media.duration_s is None
    assert anchor_media.content[:8] == b"\x89PNG\r\n\x1a\n"

    tail_media = derive_continuity_media(src_6s, sha_6s, "same_scene_cut", role_slot="prev_tail")
    assert tail_media.content_type == "video/mp4"
    assert tail_media.start_s == 4.0 and tail_media.end_s == 6.0
    assert 1.8 <= (tail_media.duration_s or 0) <= 2.2
    out_tail = tmp_path / "derived_tail.mp4"
    out_tail.write_bytes(tail_media.content)
    info_t = probe_file(out_tail)
    assert info_t.has_video and not info_t.has_audio

    # DB integration: continuity_source_jobs, prepare_continuity_artifact reuse,
    # mark_stale_descendants invalidation, and production_series DAG independence.
    db_path = tmp_path / "shine.db"
    eng = make_engine(f"sqlite:///{db_path.as_posix()}")
    Base.metadata.create_all(eng)
    session_factory = make_session_factory(eng)
    settings = Settings(data_dir=tmp_path, database_url=f"sqlite:///{db_path.as_posix()}")

    with session_factory.begin() as db:
        proj = Project(title="SSC Test", language="Chinese")
        db.add(proj)
        db.flush()
        sv = StyleVersion(
            project_id=proj.id,
            version=1,
            snapshot=_style_en().model_dump(mode="json"),
            sha256="s" * 64,
            approved_by="user",
        )
        db.add(sv)
        db.flush()

        wide_camera = {"scene_angle": "front", "camera_height": "eye_level", "shot_size": "medium wide shot"}

        def _shot(name: str, cont: ContinuitySettings) -> Shot:
            row = Shot(
                project_id=proj.id,
                name=name,
                revision=1,
                spec=ShotSpec(
                    style_version_id=sv.id,
                    story_beat=f"Beat for {name}",
                    characters=["Li Wei", "Shen Qing"],
                    duration_target_s=6.0,
                    camera=wide_camera,
                    continuity=cont,
                ).model_dump(mode="json"),
            )
            db.add(row)
            db.flush()
            return row

        s1 = _shot("S1-est", ContinuitySettings(mode=ContinuityMode.CUT))
        s2 = _shot(
            "S2-cut",
            ContinuitySettings(mode=ContinuityMode.SAME_SCENE_CUT, anchor_shot_id=s1.id, previous_shot_id=s1.id),
        )
        s3 = _shot(
            "S3-cut-independent",
            ContinuitySettings(mode=ContinuityMode.SAME_SCENE_CUT, anchor_shot_id=s1.id, previous_shot_id=s2.id),
        )
        s4 = _shot(
            "S4-carry-tail",
            ContinuitySettings(
                mode=ContinuityMode.SAME_SCENE_CUT,
                anchor_shot_id=s1.id,
                previous_shot_id=s2.id,
                carry_prev_tail=True,
            ),
        )

        # Store real MP4 under data_dir for S1 and S2 passed jobs.
        rel_1 = f"projects/{proj.id}/renders/s1.mp4"
        abs_1 = tmp_path / rel_1
        abs_1.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src_6s, abs_1)
        rel_2 = f"projects/{proj.id}/renders/s2.mp4"
        abs_2 = tmp_path / rel_2
        shutil.copyfile(src_6s, abs_2)

        def _passed_job(shot: Shot, rel: str) -> Job:
            j = Job(
                project_id=proj.id,
                shot_id=shot.id,
                shot_revision=shot.revision,
                style_version_id=sv.id,
                request={},
                idempotency_key=f"idem-{shot.id}",
                status="PASSED",
                provider="comfyui",
                generation_mode="Ref2VA",
                stale=False,
            )
            db.add(j)
            db.flush()
            att = JobAttempt(
                job_id=j.id,
                attempt_no=1,
                request_fingerprint=f"fp-{shot.id}",
                lease_owner="worker-test",
                lease_expires_at=utcnow(),
                status="PASSED",
                output_sha256=sha_6s,
                output_bytes=abs_1.stat().st_size,
            )
            db.add(att)
            db.flush()
            art = MediaArtifact(
                project_id=proj.id,
                job_id=j.id,
                attempt_id=att.id,
                artifact_kind="video",
                storage_path=rel,
                sha256=sha_6s,
                byte_size=abs_1.stat().st_size,
                content_type="video/mp4",
                is_mock=False,
                provenance={},
            )
            db.add(art)
            db.flush()
            j.artifact_id = art.id
            return j

        j1 = _passed_job(s1, rel_1)
        j2 = _passed_job(s2, rel_2)
        proj_id, s1_id, s2_id, s3_id, s4_id, j1_id, j2_id = (
            proj.id, s1.id, s2.id, s3.id, s4.id, j1.id, j2.id
        )

    # Verify continuity_source_jobs resolves 1 source for S3 (carry_prev_tail=False) and 2 for S4 (True).
    with session_factory() as db:
        spec3 = ShotSpec.model_validate(db.get(Shot, s3_id).spec)
        spec4 = ShotSpec.model_validate(db.get(Shot, s4_id).spec)
        src3 = continuity_source_jobs(db, proj_id, spec3)
        src4 = continuity_source_jobs(db, proj_id, spec4)
        assert [(slot, j.id) for slot, j in src3] == [("scene_anchor", j1_id)]
        assert [(slot, j.id) for slot, j in src4] == [("scene_anchor", j1_id), ("prev_tail", j2_id)]
        tight_camera = {**spec3.camera, "shot_size": "medium close-up", "camera_setup": "single_focus"}
        solo = spec3.model_copy(update={"camera": tight_camera, "characters": ["Li Wei"]})
        assert continuity_source_jobs(db, proj_id, solo) == []
        # Cross-scale wide -> medium close also routes to the scene plate (R4 Phase B B6 showed shot-type collapse).
        matching_cast_tight = spec3.model_copy(update={"camera": tight_camera})
        assert continuity_source_jobs(db, proj_id, matching_cast_tight) == []
        # Same-scale coaxial same-cast keeps the still scene_anchor.
        matching_cast_same_scale = spec3.model_copy(update={"camera": {**spec3.camera, "camera_setup": "single_focus"}})
        assert [(role, job.id) for role, job in continuity_source_jobs(db, proj_id, matching_cast_same_scale)] == [
            ("scene_anchor", j1_id),
        ]

    # Content-addressed reuse in prepare_continuity_artifact with role_slot.
    art_a1 = prepare_continuity_artifact(
        session_factory, settings, proj_id, j1_id, "same_scene_cut", role_slot="scene_anchor"
    )
    art_a2 = prepare_continuity_artifact(
        session_factory, settings, proj_id, j1_id, "same_scene_cut", role_slot="scene_anchor"
    )
    art_tail = prepare_continuity_artifact(
        session_factory, settings, proj_id, j2_id, "same_scene_cut", role_slot="prev_tail"
    )
    assert art_a1 == art_a2
    assert art_tail != art_a1
    with session_factory() as db:
        assert db.get(MediaArtifact, art_a1).provenance["role_slot"] == "scene_anchor"
        assert db.get(MediaArtifact, art_tail).provenance["role_slot"] == "prev_tail"

    # ProductionSeries DAG: if S1 PASSED and S2 FAILED, S3 (depends only on S1) is STILL runnable,
    # while S4 (carry_prev_tail=True, depends on S1 + S2) is BLOCKED.
    with session_factory.begin() as db:
        j2_failed = Job(
            project_id=proj_id,
            shot_id=s2_id,
            shot_revision=1,
            style_version_id=db.get(Job, j1_id).style_version_id,
            request={},
            idempotency_key="idem-s2-fail",
            status="FAILED",
            failure_code="TEST_FAIL",
            provider="comfyui",
            generation_mode="Ref2VA",
        )
        db.add(j2_failed)
        db.flush()
        series = ProductionSeries(
            project_id=proj_id, status="RUNNING", provider="comfyui", shot_count=4, completed_count=1
        )
        db.add(series)
        db.flush()
        it1 = ProductionSeriesItem(
            series_id=series.id, shot_id=s1_id, position=0, status="PASSED", job_id=j1_id, continuity_mode="cut"
        )
        it2 = ProductionSeriesItem(
            series_id=series.id,
            shot_id=s2_id,
            position=1,
            status="BLOCKED",
            job_id=j2_failed.id,
            continuity_mode="same_scene_cut",
        )
        it3 = ProductionSeriesItem(
            series_id=series.id, shot_id=s3_id, position=2, status="PENDING", continuity_mode="same_scene_cut"
        )
        it4 = ProductionSeriesItem(
            series_id=series.id, shot_id=s4_id, position=3, status="PENDING", continuity_mode="same_scene_cut"
        )
        db.add_all([it1, it2, it3, it4])
        db.flush()
        deps3 = _source_items(db, it3, [it1, it2, it3, it4])
        deps4 = _source_items(db, it4, [it1, it2, it3, it4])
        assert [dep[0] for dep in deps3] == ["scene_anchor"]
        assert [dep[0] for dep in deps4] == ["scene_anchor", "prev_tail"]
        nxt, _ = _next_runnable_item(db, series.id)
        assert nxt is not None and nxt.shot_id == s3_id

        # Neither the low-angle tail nor the pre-movement wide anchor may
        # dictate the opening after a blocking change.
        previous = db.get(Shot, s2_id)
        previous.spec = {**previous.spec, "camera": {
            **wide_camera, "camera_height": "low_angle", "shot_size": "medium shot",
        }}
        earlier_items = [it1, it2, it3, it4]
        assert _source_items(db, it4, earlier_items) == []
        assert continuity_source_jobs(db, proj_id, spec4) == []

        # A target OTS takes its own empty board, so a failed establishing shot
        # cannot block it. No photographed source job is frozen for this route.
        board_shot = db.get(Shot, s3_id)
        original_spec = board_shot.spec
        board_shot.spec = {**board_shot.spec, "camera": {
            "scene_angle": "reverse", "camera_setup": "ots_focus", "shot_size": "medium close-up",
        }}
        board_spec = ShotSpec.model_validate(board_shot.spec)
        assert _source_items(db, it3, earlier_items) == []
        assert continuity_source_jobs(db, proj_id, board_spec) == []
        j1 = db.get(Job, j1_id)
        j1.status = "FAILED"
        nxt, _ = _next_runnable_item(db, series.id)
        assert nxt is not None and nxt.shot_id == s3_id
        j1.status = "PASSED"
        board_shot.spec = original_spec

        # Downstream invalidation when establishing anchor S1 is revised.
        j3 = Job(
            project_id=proj_id,
            shot_id=s3_id,
            shot_revision=1,
            style_version_id=db.get(Job, j1_id).style_version_id,
            request={},
            idempotency_key="idem-s3-ok",
            status="PASSED",
            provider="comfyui",
            generation_mode="Ref2VA",
        )
        db.add(j3)
        db.flush()
        db.add(JobDependency(parent_job_id=j1_id, child_job_id=j3.id, kind="continuity:same_scene_cut:scene_anchor"))
        db.flush()
        affected = mark_stale_descendants(db, [j1_id], project_id=proj_id)
        assert j3.id in affected
        assert db.get(Job, j3.id).stale is True


# ---------------------------------------------------------------------------
# 1.4 review_scene_board deterministic checks & landing rows pass-through
# ---------------------------------------------------------------------------


def _sample_scene(*, four_beats: bool = False) -> dict:
    beats = [
        {
            "beat_type": "action",
            "visible_action": "Li Wei and Shen Qing sit across the desk.",
            "characters": ["Li Wei", "Shen Qing"],
            "spoken_lines": [],
        },
        {
            "beat_type": "dialogue",
            "visible_action": "Li Wei speaks across the desk.",
            "characters": ["Li Wei"],
            "spoken_lines": [{"speaker": "Li Wei", "emotion": "calm", "text": "你来早了。"}],
        },
        {
            "beat_type": "dialogue",
            "visible_action": "Shen Qing answers quietly.",
            "characters": ["Shen Qing"],
            "spoken_lines": [{"speaker": "Shen Qing", "emotion": "calm", "text": "账本带来了。"}],
        },
    ]
    if four_beats:
        beats.append(
            {
                "beat_type": "action",
                "visible_action": "Li Wei looks down at the ledger.",
                "characters": ["Li Wei"],
                "spoken_lines": [],
            }
        )
    return {"location": "Study Room", "beats": beats}


def _sample_shot(
    sid: str,
    beat_ids: list[str],
    *,
    shot_size: str = "medium shot",
    camera_setup: str = "flank_axis_two_shot",
    scene_angle: str = "front",
    motivation: str = "shot_reverse_shot",
    placements: list[dict] | None = None,
    dialogue: list[dict] | None = None,
    continuity_mode: str | None = None,
    carry_prev_tail: bool = False,
    blocking_anchor: str = "",
) -> dict:
    return {
        "id": sid,
        "beat_ids": beat_ids,
        "duration_s": 5.0,
        "visual_description": "A steady interior shot in the study room.",
        "location": "Study Room",
        "dialogue": dialogue or [],
        "camera": {
            "composition": "Balanced eye-level framing inside the study room.",
            "shot_size": shot_size,
            "move": "static",
            "movement": "The camera holds still.",
            "camera_setup": camera_setup,
            "scene_angle": scene_angle,
        },
        "blocking": {
            "axis": "desk-axis",
            "placements": placements
            or [
                {"character": "Li Wei", "zone": "left_mg", "facing": "facing_right", "posture": "seated calmly"},
                {"character": "Shen Qing", "zone": "right_mg", "facing": "facing_left", "posture": "seated calmly"},
            ],
        },
        "environment": {
            "depth": "Bookshelves line the back wall.",
            "light": "Soft window key.",
            "micro_motion": "Dust drifts.",
        },
        "timeline": [
            {
                "start_s": 0.0,
                "end_s": 5.0,
                "action": "Steady exchange at the desk.",
                "expression": "Focused.",
                "camera": "The camera holds still.",
            }
        ],
        "entry_state": "Calm posture at the desk.",
        "exit_state": "Calm posture at the desk.",
        "transition_motivation": motivation,
        **({"continuity_mode": continuity_mode} if continuity_mode else {}),
        **({"carry_prev_tail": True} if carry_prev_tail else {}),
        **({"blocking_anchor": blocking_anchor} if blocking_anchor else {}),
    }


def test_review_scene_board_anchor_validation_warnings_and_landing_rows():
    scene = _sample_scene()
    ctx = {"max_shot_seconds": 10.0, "continuity_predecessor": False}

    # 1) Reject extreme close-up as explicit establishing anchor.
    li_pl = [{"character": "Li Wei", "zone": "left_mg", "facing": "facing_right", "posture": "seated"}]
    sq_pl = [{"character": "Shen Qing", "zone": "right_mg", "facing": "facing_left", "posture": "seated"}]
    li_dlg = [{"speaker_id": "Li Wei", "text": "你来早了。", "start_s": 0.8, "end_s": 2.4}]
    sq_dlg = [{"speaker_id": "Shen Qing", "text": "账本带来了。", "start_s": 0.8, "end_s": 2.6}]

    bad_anchor_board = {
        "establishing_anchor_shot_id": "S1",
        "shots": [
            _sample_shot(
                "S1", ["B1"],
                shot_size="extreme close-up", camera_setup="insert_detail", motivation="establishing_reset",
            ),
            _sample_shot(
                "S2", ["B2"], camera_setup="single_focus", scene_angle="left", placements=li_pl, dialogue=li_dlg,
            ),
            _sample_shot(
                "S3", ["B3"], camera_setup="reverse_focus", scene_angle="reverse", placements=sq_pl, dialogue=sq_dlg,
            ),
        ],
    }
    v_bad = engine.review_scene_board(bad_anchor_board, scene, ctx)
    assert any(r["code"] == "ESTABLISHING_ANCHOR_TOO_TIGHT" for r in v_bad.refusals)

    # 2) Valid medium establishing anchor + spatial_layout -> S2/S3 resolve to same_scene_cut;
    #    flipped blocking_anchor without carry_prev_tail triggers soft SAME_SCENE_BLOCKING_AXIS_FLIP warning.
    good_board = {
        "spatial_layout": {
            "landmarks": ["tall window on right", "oak desk center"],
            "initial_positions": ["Li Wei left", "Shen Qing right"],
            "establishing_anchor_shot_id": "S1",
        },
        "shots": [
            _sample_shot(
                "S1", ["B1"],
                shot_size="medium wide shot", camera_setup="establishing_wide", motivation="establishing_reset",
            ),
            _sample_shot(
                "S2", ["B2"],
                shot_size="medium close-up", camera_setup="single_focus", scene_angle="left",
                placements=li_pl, dialogue=li_dlg,
                blocking_anchor="Li Wei on screen-left beside the oak desk",
            ),
            _sample_shot(
                "S3", ["B3"],
                shot_size="medium close-up", camera_setup="reverse_focus", scene_angle="reverse",
                placements=sq_pl, dialogue=sq_dlg,
                blocking_anchor="Li Wei on screen-right beside the oak desk",
            ),
        ],
    }
    rows, v_good = scene_director.landing_rows(good_board, scene, ctx)
    assert v_good.accepted, v_good.refusals
    assert [r["mode"] for r in rows] == ["cut", "same_scene_cut", "same_scene_cut"]
    assert rows[1]["anchor_shot_id"] == "S1"
    assert rows[2]["anchor_shot_id"] == "S1"
    assert "Li Wei on screen-left" in rows[1]["blocking_anchor"]
    assert any(w["code"] == "SAME_SCENE_BLOCKING_AXIS_FLIP" for w in v_good.warnings)

    # 3) All-cut 4-shot same-scene sequence without spatial_layout emits soft SAME_SCENE_ALL_CUT_WARNING.
    scene4 = _sample_scene(four_beats=True)
    all_cut_board = {
        "shots": [
            _sample_shot(
                "S1", ["B1"],
                shot_size="medium wide shot", camera_setup="establishing_wide", motivation="establishing_reset",
            ),
            _sample_shot(
                "S2", ["B2"],
                shot_size="medium close-up", camera_setup="single_focus", scene_angle="left",
                placements=li_pl, dialogue=li_dlg,
            ),
            _sample_shot(
                "S3", ["B3"],
                shot_size="medium close-up", camera_setup="reverse_focus", scene_angle="reverse",
                placements=sq_pl, dialogue=sq_dlg,
            ),
            _sample_shot(
                "S4", ["B4"],
                shot_size="close-up", camera_setup="single_focus", scene_angle="left",
                placements=li_pl,
            ),
        ],
    }
    v_all_cut = engine.review_scene_board(all_cut_board, scene4, ctx)
    assert v_all_cut.accepted, v_all_cut.refusals
    assert any(w["code"] == "SAME_SCENE_ALL_CUT_WARNING" for w in v_all_cut.warnings)


# ---------------------------------------------------------------------------
# 1.6 Manual4 independent closed loop (migration, manifest, spec_review, worker)
# ---------------------------------------------------------------------------


def test_manual4_same_scene_cut_end_to_end(tmp_path: Path):
    # 1) Verify schema incremental migration adds new columns onto an existing v4 DB.
    m4_db_path = tmp_path / "m4_upgrade.sqlite"
    m4_eng = make_engine(f"sqlite:///{m4_db_path.as_posix()}")
    meta = ensure_m4_schema(m4_eng)
    assert int(meta["manual4_schema_version"]) >= 5
    with sqlite3.connect(m4_db_path) as conn:
        shot_cols = {row[1] for row in conn.execute('PRAGMA table_info("m4_shots")').fetchall()}
        job_cols = {row[1] for row in conn.execute('PRAGMA table_info("m4_jobs")').fetchall()}
    assert {"anchor_shot_id", "carry_prev_tail", "blocking_anchor"}.issubset(shot_cols)
    assert "anchor_job_id" in job_cols
    m4_eng.dispose()

    # 2) Full Manual4 API + Worker loop: S1 (cut) -> S2 (same_scene_cut) -> S3 (same_scene_cut + carry_prev_tail).
    db_path = tmp_path / "shine.db"
    database_url = f"sqlite:///{db_path.as_posix()}"
    eng = make_engine(database_url)
    Base.metadata.create_all(eng)
    factory = make_session_factory(eng)
    settings = Settings(data_dir=tmp_path, database_url=database_url, node_pack_gate="diagnose")
    app = create_app(settings=settings, database_url=database_url, asset_root=tmp_path)
    app.state.engine.dispose()
    app.state.engine = eng
    app.state.session_factory = factory

    try:
        client = TestClient(app)
        pid = client.post(
            "/api/v1/platform/manual4-projects",
            headers=LOCAL_ACTION_HEADERS,
            json={"title": "四阶同场景视觉记忆闭环", "max_shot_seconds": 15.0},
        ).json()["id"]
        raw_text = (
            "第1集：茶室对谈（目标总时长：18s）\n"
            "第1镜（6s）：中全景定场，林晚与陈默隔桌而坐。\n"
            "人物：林晚\n"
            "第2镜（6s）：反打中近景，林晚轻推茶杯。\n"
            "人物：林晚\n"
            "第3镜（6s）：林晚起身后切特写。\n"
            "人物：林晚\n"
        )
        assert client.post(
            f"/api/v1/manual4/projects/{pid}/storyboard/import",
            headers=LOCAL_ACTION_HEADERS,
            data={"text": raw_text, "filename": "plan.txt"},
        ).status_code in (200, 201)
        assert client.post(
            f"/api/v1/manual4/projects/{pid}/storyboard/confirm",
            headers=LOCAL_ACTION_HEADERS,
            json={"acknowledge_duration_mismatch": False},
        ).status_code == 200

        mat = client.get(f"/api/v1/manual4/projects/{pid}/materials/requirements").json()
        req_id = mat["requirements"][0]["id"]
        up = client.post(
            f"/api/v1/manual4/projects/{pid}/assets/upload",
            headers=LOCAL_ACTION_HEADERS,
            data={"family": "character", "entity_name": "林晚", "requirement_id": req_id},
            files={"file": ("linwan.png", _minimal_png(), "image/png")},
        ).json()["asset"]
        prom = client.post(
            f"/api/v1/manual4/projects/{pid}/assets/{up['id']}/promote",
            headers=LOCAL_ACTION_HEADERS,
            json={},
        )
        assert prom.status_code == 200

        state = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
        shots = state["episodes"][0]["shots"]
        assert len(shots) == 3
        s1_id, s2_id, s3_id = shots[0]["id"], shots[1]["id"], shots[2]["id"]

        # Configure S2 (same_scene_cut -> S1) and S3 (same_scene_cut -> S1 + carry_prev_tail=True).
        r2 = client.put(
            f"/api/v1/manual4/projects/{pid}/shots/{s2_id}/render-options",
            headers=LOCAL_ACTION_HEADERS,
            json={
                "continuity_mode": "same_scene_cut",
                "anchor_shot_id": s1_id,
                "blocking_anchor": "Lin Wan on screen-left beside the tea table",
            },
        )
        assert r2.status_code == 200, r2.text
        r3 = client.put(
            f"/api/v1/manual4/projects/{pid}/shots/{s3_id}/render-options",
            headers=LOCAL_ACTION_HEADERS,
            json={
                "continuity_mode": "same_scene_cut",
                "anchor_shot_id": s1_id,
                "carry_prev_tail": True,
                "blocking_anchor": "Lin Wan stands on screen-left near the window",
            },
        )
        assert r3.status_code == 200, r3.text

        # Inspect manifests and spec_review alignment: still <Picture 2> anchor + optional <Video 1> prev_tail.
        state2 = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
        s2_manifest = state2["episodes"][0]["shots"][1]["reference_manifest"]
        s3_manifest = state2["episodes"][0]["shots"][2]["reference_manifest"]
        assert [m["h3_label"] for m in s2_manifest if m.get("is_continuity_slot")] == ["<Picture 2>"]
        assert [m["h3_label"] for m in s3_manifest if m.get("is_continuity_slot")] == ["<Picture 2>", "<Video 1>"]

        p1 = (
            "subject_definitions:\n<Subject 1> is shown in <Picture 1>.\n\n"
            "summary:\n[reference generation] Reference labels used: <Subject 1>.\n\n"
            "retention_analysis:\n<Subject 1>: fully_preserved.\n\n"
            "detailed_description:\n[Shot 1] Wide establishing shot of <Subject 1> seated at the tea table.\n\n"
            "overall_soundscape:\nQuiet room ambience.\n\n"
            "non_diegetic_music:\nN/A"
        )
        p2 = (
            "subject_definitions:\n<Subject 1> is shown in <Picture 1>.\n"
            "<Picture 2> is the still establishing spatial reference.\n\n"
            "summary:\n[reference generation] Reference labels used: <Subject 1>, <Picture 2>.\n\n"
            "retention_analysis:\n<Subject 1>: fully_preserved.\n<Picture 2>: partially_preserved.\n\n"
            "detailed_description:\n[Shot 1] Medium close-up of <Subject 1>, maintaining the room landmarks "
            "and lighting from <Picture 2>.\n\n"
            "overall_soundscape:\nQuiet room ambience.\n\n"
            "non_diegetic_music:\nN/A"
        )
        p3 = (
            "subject_definitions:\n<Subject 1> is shown in <Picture 1>.\n"
            "<Picture 2> is the still establishing spatial reference.\n"
            "<Video 1> is the preceding-shot spatial update.\n\n"
            "summary:\n[reference generation] Reference labels used: <Subject 1>, <Picture 2>, <Video 1>.\n\n"
            "retention_analysis:\n<Subject 1>: fully_preserved.\n<Picture 2>: partially_preserved.\n"
            "<Video 1>: partially_preserved.\n\n"
            "detailed_description:\n[Shot 1] Tight close-up of <Subject 1>, maintaining the lighting of "
            "<Picture 2> and updated blocking from <Video 1>.\n\n"
            "overall_soundscape:\nQuiet room ambience.\n\n"
            "non_diegetic_music:\nN/A"
        )
        align3 = evaluate_prompt_reference_alignment(p3, s3_manifest)
        assert align3["status"] == "aligned"
        assert align3["unresolved_labels"] == []
        warn3 = review_h3_prompt(p3, reference_manifest=s3_manifest, duration_s=6.0)
        assert not any(w["code"] == "H3_LABELS" for w in warn3)

        for sid, ptext in ((s1_id, p1), (s2_id, p2), (s3_id, p3)):
            fr = client.post(
                f"/api/v1/manual4/projects/{pid}/shots/{sid}/prompt/freeze",
                headers=LOCAL_ACTION_HEADERS,
                json={"prompt_text": ptext},
            )
            assert fr.status_code == 200, fr.text

        # Create production run and execute with a real-MP4 video stub.
        run_resp = client.post(
            f"/api/v1/manual4/projects/{pid}/production/runs",
            headers=LOCAL_ACTION_HEADERS,
            json={"scope_kind": "project", "provider": "mock", "resolution_scale": 0.5, "seed": 42},
        )
        assert run_resp.status_code in (200, 201), run_resp.text
        run_data = run_resp.json()["run"]
        jobs_created = run_data["jobs"]
        assert jobs_created[1]["anchor_job_id"] == jobs_created[0]["id"]
        assert jobs_created[2]["anchor_job_id"] == jobs_created[0]["id"]
        assert jobs_created[2]["previous_job_id"] == jobs_created[1]["id"]

        stub_mp4_path = tmp_path / "m4_stub_6s.mp4"
        # The frozen request at scale 0.5 asks for 672x384: the stub must render what was asked.
        _make_test_mp4(stub_mp4_path, 6.0, width=672, height=384)
        mp4_6s_bytes = stub_mp4_path.read_bytes()
        calls: list[dict] = []

        def _video_stub(**kwargs):
            calls.append(kwargs)
            return {"bytes": mp4_6s_bytes, "is_mock": False, "filename": f"{kwargs['shot_code']}.mp4"}

        m4_factory = app.state.m4_session_factory
        m4_root = app.state.m4_root
        executed_run_id = execute_next_m4_run(
            factory,
            m4_factory,
            settings,
            m4_root,
            worker_id="test-m4-ssc",
            video_stub=_video_stub,
        )
        assert executed_run_id == run_data["id"]
        after_run = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
        assert after_run["runs"][0]["status"] == "COMPLETED", after_run["runs"][0]
        assert len(calls) == 3

        # S1: 1 image, 0 video, no guide.
        s1_keys = [k for k, _, _, _ in calls[0]["references"]]
        assert s1_keys == ["reference_image_1"]
        assert calls[0]["has_continuity_frame"] is False

        # S2: 1 subject image + 1 derived still PNG (<Picture 2> scene_anchor), NO guide frame.
        s2_keys = [k for k, _, _, _ in calls[1]["references"]]
        assert s2_keys == ["reference_image_1", "reference_image_2"]
        assert calls[1]["has_continuity_frame"] is False

        # S3: 1 subject image + 1 derived still PNG (<Picture 2>) + 1 short video (<Video 1> prev_tail), NO guide frame.
        s3_keys = [k for k, _, _, _ in calls[2]["references"]]
        assert s3_keys == ["reference_image_1", "reference_image_2", "reference_video_1"]
        assert calls[2]["has_continuity_frame"] is False

        # Revising S1 invalidates S2/S3 manifest_digest because S1.revision changed.
        bump = client.put(
            f"/api/v1/manual4/projects/{pid}/shots/{s1_id}/render-options",
            headers=LOCAL_ACTION_HEADERS,
            json={"aspect_ratio": "9:16"},
        )
        assert bump.status_code == 200
        state_after = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
        assert state_after["episodes"][0]["shots"][1]["prompt_valid_for_run"] is False
        assert state_after["episodes"][0]["shots"][1]["prompt_invalid_reason"] == "M4_REFERENCE_MANIFEST_CHANGED"
        assert state_after["episodes"][0]["shots"][2]["prompt_valid_for_run"] is False
    finally:
        eng.dispose()
        app.state.m4_engine.dispose()


# ---------------------------------------------------------------------------
# 1.7 R4 Counterexample audit: cast subset, blocking change, 180/OTS, messy
# camera fields, missing/unreadable scene plates, package vs job consistency,
# and series resume unpack
# ---------------------------------------------------------------------------


def test_same_scene_cut_r4_routing_counterexamples_and_resume_plan(tmp_path: Path):
    from shine.comfyops.production_series import peek_series_resume_plan
    from shine.media.continuity import is_reverse_scene_view, same_scene_cut_source_intents
    from shine.schemas import CharacterPlacement, Facing, FrameZone, ShotBlocking

    db_path = tmp_path / "r4_counter.db"
    eng = make_engine(f"sqlite:///{db_path.as_posix()}")
    Base.metadata.create_all(eng)
    session_factory = make_session_factory(eng)
    try:
        with session_factory.begin() as db:
            proj = Project(title="R4 Counterexamples", language="Chinese")
            db.add(proj)
            db.flush()
            sv = StyleVersion(
                project_id=proj.id,
                version=1,
                snapshot=_style_en().model_dump(mode="json"),
                sha256="c" * 64,
                approved_by="user",
            )
            db.add(sv)
            db.flush()

            anchor_blocking = ShotBlocking(
                axis="study-axis",
                placements=[
                    CharacterPlacement(
                        character="Li Wei", zone=FrameZone.LEFT_MG, facing=Facing.FACING_RIGHT, posture="seated calmly"
                    ),
                    CharacterPlacement(
                        character="Shen Qing",
                        zone=FrameZone.RIGHT_MG,
                        facing=Facing.FACING_LEFT,
                        posture="seated calmly",
                    ),
                ],
            )
            anchor_shot = Shot(
                project_id=proj.id,
                name="S1-anchor",
                revision=1,
                spec=ShotSpec(
                    style_version_id=sv.id,
                    story_beat="Wide two-shot across the study desk.",
                    characters=["Li Wei", "Shen Qing"],
                    duration_target_s=5.0,
                    camera={"scene_angle": "front", "camera_height": "eye_level", "shot_size": "medium wide shot"},
                    blocking=anchor_blocking,
                    continuity=ContinuitySettings(mode=ContinuityMode.CUT),
                ).model_dump(mode="json"),
            )
            db.add(anchor_shot)
            db.flush()

            prev_same_cam_shot = Shot(
                project_id=proj.id,
                name="S2-prev-same",
                revision=1,
                spec=ShotSpec(
                    style_version_id=sv.id,
                    story_beat="Li Wei rises from his chair beside the desk.",
                    characters=["Li Wei", "Shen Qing"],
                    duration_target_s=5.0,
                    camera={"scene_angle": "Front ", "camera_height": "eye-level", "shot_size": "Medium Wide (MWS)"},
                    blocking=anchor_blocking,
                    continuity=ContinuitySettings(mode=ContinuityMode.SAME_SCENE_CUT, anchor_shot_id=anchor_shot.id),
                ).model_dump(mode="json"),
            )
            db.add(prev_same_cam_shot)
            db.flush()

            def _spec(
                *,
                camera: dict,
                characters: list[str] | None = None,
                blocking: ShotBlocking | None = None,
                carry_prev_tail: bool = False,
                previous_shot_id: str | None = None,
            ) -> ShotSpec:
                return ShotSpec(
                    style_version_id=sv.id,
                    story_beat="Test beat",
                    characters=characters if characters is not None else ["Li Wei", "Shen Qing"],
                    duration_target_s=5.0,
                    camera=camera,
                    blocking=blocking,
                    continuity=ContinuitySettings(
                        mode=ContinuityMode.SAME_SCENE_CUT,
                        anchor_shot_id=anchor_shot.id,
                        previous_shot_id=previous_shot_id or anchor_shot.id,
                        carry_prev_tail=carry_prev_tail,
                    ),
                )

            # 1) Positive: same axis, same cast, inconsistent camera formatting -> keeps still anchor.
            pos_still = _spec(
                camera={"scene_angle": " Front ", "camera_height": "eye-level", "shot_size": "Medium Wide (MWS)"},
                blocking=anchor_blocking,
            )
            assert [i.role_slot for i in same_scene_cut_source_intents(db, proj.id, pos_still)] == ["scene_anchor"]

            # 2) Positive: compatible tail with changed blocking & carry_prev_tail=True -> anchor + prev_tail.
            moved_blocking = ShotBlocking(
                axis="study-axis",
                placements=[
                    CharacterPlacement(
                        character="Li Wei",
                        zone=FrameZone.RIGHT_BG,
                        facing=Facing.FACING_LEFT,
                        posture="standing upright",
                    ),
                    CharacterPlacement(
                        character="Shen Qing",
                        zone=FrameZone.RIGHT_MG,
                        facing=Facing.FACING_LEFT,
                        posture="seated calmly",
                    ),
                ],
            )
            pos_tail = _spec(
                camera={"scene_angle": "front", "camera_height": "eye_level", "shot_size": "MWS"},
                blocking=moved_blocking,
                carry_prev_tail=True,
                previous_shot_id=prev_same_cam_shot.id,
            )
            assert [(i.role_slot, i.shot_id) for i in same_scene_cut_source_intents(db, proj.id, pos_tail)] == [
                ("scene_anchor", anchor_shot.id),
                ("prev_tail", prev_same_cam_shot.id),
            ]

            # 3) Counterexample: cast subset even at SAME wide scale -> must route to empty scene plate.
            subset_wide = _spec(
                camera={"scene_angle": "front", "camera_height": "eye_level", "shot_size": "medium wide shot"},
                characters=["Li Wei"],
            )
            assert same_scene_cut_source_intents(db, proj.id, subset_wide) == []

            # 4) Counterexample: same camera & cast, blocking changed without carry_prev_tail -> empty plate.
            changed_blocking_no_tail = _spec(
                camera={"scene_angle": "front", "camera_height": "eye_level", "shot_size": "medium wide shot"},
                blocking=moved_blocking,
                carry_prev_tail=False,
            )
            assert same_scene_cut_source_intents(db, proj.id, changed_blocking_no_tail) == []

            # 5) Counterexample: 180-degree / OTS spelling variants -> reverse view & empty plate.
            for rev_cam in (
                {"scene_angle": "Reverse ", "shot_size": "medium wide shot"},
                {"angle": "reverse_angle", "shot_size": "medium wide shot"},
                {"composition": "180-degree reverse shot across the desk"},
                {"composition": "Counter-shot over the shoulder"},
                {"camera_setup": "OTS_Focus", "shot_size": "medium wide shot"},
            ):
                assert is_reverse_scene_view(rev_cam) is True
                assert same_scene_cut_source_intents(db, proj.id, _spec(camera=rev_cam)) == []

            # 6) Counterexample: missing/inconsistent shot_size, height, or None values -> empty plate, never crash.
            from shine.media.continuity import same_scene_cut_needs_scene_plate

            for messy_cam in (
                {"scene_angle": "front", "shot_size": "closeup"},
                {"scene_angle": "front", "composition": "Tight close-up on both hands"},
                {"scene_angle": "front", "shot_size": "medium wide shot", "camera_height": "Low-Angle"},
                {"scene_angle": "front", "shot_size": "medium wide shot", "composition": "Low-angle framing"},
                {"composition": "Unstructured framing note without angle or scale"},
            ):
                assert same_scene_cut_source_intents(db, proj.id, _spec(camera=messy_cam)) == []
            assert same_scene_cut_needs_scene_plate(
                {"scene_angle": None, "shot_size": "ECU", "camera_height": None},
                {"scene_angle": "front", "shot_size": "medium wide shot"},
                anchor_has_extra_performers=False,
            ) is True

            # 7) peek_series_resume_plan must unpack 4-tuple _source_items without crashing.
            series = ProductionSeries(
                project_id=proj.id, status="NEEDS_REVIEW", provider="comfyui", shot_count=2, completed_count=0,
            )
            db.add(series)
            db.flush()
            j1_fail = Job(
                project_id=proj.id, shot_id=anchor_shot.id, shot_revision=1, style_version_id=sv.id,
                request={}, idempotency_key="r4-resume-j1", status="FAILED", failure_code="TEST_FAIL",
                provider="comfyui", generation_mode="Ref2VA",
            )
            db.add(j1_fail)
            db.flush()
            it1 = ProductionSeriesItem(
                series_id=series.id, shot_id=anchor_shot.id, position=0, status="BLOCKED",
                job_id=j1_fail.id, continuity_mode="cut",
            )
            it2 = ProductionSeriesItem(
                series_id=series.id, shot_id=prev_same_cam_shot.id, position=1, status="PENDING",
                continuity_mode="same_scene_cut",
            )
            db.add_all([it1, it2])
            db.flush()
            plan = peek_series_resume_plan(db, series)
            assert plan["resumable"] is False
            assert plan["reason"] == "SERIES_NO_RUNNABLE_ITEMS"
    finally:
        eng.dispose()


def test_same_scene_cut_missing_or_unreadable_reverse_plate_never_falls_back_to_front(tmp_path: Path):
    from fastapi import HTTPException

    from shine.director.models import DirectorEpisodePlan
    from shine.director.package import build_package, confirm_package, package_readiness
    from shine.models import Asset, ShotAssetBinding, WorkflowProfile
    from shine.schemas import CreateJob, RenderProvider
    from shine.services import SceneAnglePlateError, make_render_request, shot_static_blockers

    # 1) Direct resolver/manifest: missing 'reverse' view key must NOT pick 'front'/'left'/'right' or master.
    partial_views = {
        angle: {
            "storage_path": f"assets/scene_{angle}.png",
            "sha256": hashlib.sha256(f"scene:{angle}".encode()).hexdigest(),
        }
        for angle in ("front", "left", "right")
    }
    scene_no_reverse = _make_asset(
        "scene-no-rev",
        role="scene",
        entity_id="Study Room",
        provenance={"scene_sheet": {"version": 1, "views": partial_views}},
    )
    rev_spec = ShotSpec(
        style_version_id="sv-1",
        story_beat="Over-the-shoulder reverse shot on Shen Qing.",
        characters=["Shen Qing"],
        duration_target_s=5.0,
        camera={"camera_setup": "ots_focus", "scene_angle": "reverse", "shot_size": "medium close-up"},
        continuity=ContinuitySettings(mode=ContinuityMode.SAME_SCENE_CUT, anchor_shot_id="s1"),
    )
    with pytest.raises(SceneAnglePlateError) as exc_missing:
        resolve_scene_angle_views(scene_no_reverse, rev_spec, same_scene_cut=True)
    assert exc_missing.value.code == "SCENE_ANGLE_VIEW_MISSING"

    # Also refuses when reverse is implied only by camera_setup without explicit scene_angle.
    implied_rev_spec = rev_spec.model_copy(
        update={"camera": {"camera_setup": "ots_focus", "shot_size": "medium close-up"}}
    )
    with pytest.raises(SceneAnglePlateError) as exc_implied:
        resolve_scene_angle_views(scene_no_reverse, implied_rev_spec, same_scene_cut=True)
    assert exc_implied.value.code == "SCENE_ANGLE_VIEW_MISSING"

    empty_sheet = _make_asset(
        "empty-sheet", role="scene", entity_id="Study Room",
        provenance={"scene_sheet": {"version": 1, "views": {}}},
    )
    with pytest.raises(SceneAnglePlateError) as exc_empty:
        resolve_scene_angle_views(empty_sheet, implied_rev_spec)
    assert exc_empty.value.code == "SCENE_ANGLE_VIEW_MISSING"
    assert exc_empty.value.details["angle"] == "reverse"

    # 2) Unreadable reverse file on disk: package_readiness and make_render_request must both fail closed.
    db_path = tmp_path / "r4_plates.db"
    eng = make_engine(f"sqlite:///{db_path.as_posix()}")
    Base.metadata.create_all(eng)
    session_factory = make_session_factory(eng)
    settings = Settings(data_dir=tmp_path, database_url=f"sqlite:///{db_path.as_posix()}")
    (tmp_path / "assets").mkdir(parents=True, exist_ok=True)
    char_png = _minimal_png(16, 16)
    char_sha = hashlib.sha256(char_png).hexdigest()
    scene_png = _minimal_png(24, 16)
    scene_sha = hashlib.sha256(scene_png).hexdigest()
    front_png = _minimal_png(32, 16)
    front_sha = hashlib.sha256(front_png).hexdigest()
    reverse_png = _minimal_png(40, 16)
    reverse_sha = hashlib.sha256(reverse_png).hexdigest()
    (tmp_path / "assets" / "char.png").write_bytes(char_png)
    (tmp_path / "assets" / "scene_master.png").write_bytes(scene_png)
    (tmp_path / "assets" / "scene_front.png").write_bytes(front_png)
    # Intentionally omit assets/scene_reverse.png on disk first.

    try:
        with session_factory.begin() as db:
            proj = Project(title="R4 Plate Consistency", language="Chinese")
            db.add(proj)
            db.flush()
            sv = StyleVersion(
                project_id=proj.id,
                version=1,
                snapshot=_style_en().model_dump(mode="json"),
                sha256="p" * 64,
                approved_by="user",
            )
            db.add(sv)
            db.flush()
            proj.frozen_style_version_id = sv.id

            a_char = Asset(
                project_id=proj.id, kind="image", role="character", entity_id="Shen Qing",
                filename="char.png", content_type="image/png", storage_path="assets/char.png",
                sha256=char_sha, byte_size=len(char_png), approved=True, locked=True, provenance={},
            )
            a_scene = Asset(
                project_id=proj.id, kind="image", role="scene", entity_id="Study Room",
                filename="scene_master.png", content_type="image/png", storage_path="assets/scene_master.png",
                sha256=scene_sha, byte_size=len(scene_png), approved=True, locked=True,
                provenance={
                    "scene_sheet": {
                        "version": 1,
                        "views": {
                            "front": {"storage_path": "assets/scene_front.png", "sha256": front_sha},
                            "reverse": {"storage_path": "assets/scene_reverse.png", "sha256": reverse_sha},
                        },
                    }
                },
            )
            db.add_all([a_char, a_scene])
            db.flush()

            s1 = Shot(
                project_id=proj.id, name="S1", revision=1,
                spec=ShotSpec(
                    style_version_id=sv.id, story_beat="Establish room.", characters=["Shen Qing"],
                    duration_target_s=5.0,
                    camera={"scene_angle": "front", "shot_size": "medium wide shot", "camera_height": "eye_level"},
                    continuity=ContinuitySettings(mode=ContinuityMode.CUT),
                ).model_dump(mode="json"),
            )
            db.add(s1)
            db.flush()
            s2 = Shot(
                project_id=proj.id, name="S2-reverse", revision=1,
                spec=ShotSpec(
                    style_version_id=sv.id, story_beat="Reverse close-up on Shen Qing.", characters=["Shen Qing"],
                    duration_target_s=5.0,
                    camera={"scene_angle": "reverse", "camera_setup": "reverse_focus", "shot_size": "close-up"},
                    continuity=ContinuitySettings(mode=ContinuityMode.SAME_SCENE_CUT, anchor_shot_id=s1.id),
                ).model_dump(mode="json"),
            )
            db.add(s2)
            db.flush()
            for sh in (s1, s2):
                db.add_all([
                    ShotAssetBinding(shot_id=sh.id, asset_id=a_char.id, use_as="subject", ordinal=0),
                    ShotAssetBinding(shot_id=sh.id, asset_id=a_scene.id, use_as="picture", ordinal=1),
                ])
            profile = WorkflowProfile(
                project_id=proj.id, name="ref2va-test", mode="Ref2VA",
                graph={"1": {"class_type": "Prompt", "inputs": {"text": ""}}},
                graph_sha256="g" * 64,
                parameter_map={
                    "prompt": "1.inputs.text",
                    "reference_subject_1": "2.inputs.image",
                    "reference_picture_1": "3.inputs.image",
                },
                media_transfers={},
            )
            db.add(profile)
            db.flush()
            from shine.director.contracts import derive_episode_plan

            plan_payload = derive_episode_plan([s1, s2], target_seconds=10, tolerance_seconds=5).model_dump(mode="json")
            ep_plan = DirectorEpisodePlan(
                project_id=proj.id, version=1, status="CONFIRMED",
                target_seconds=10, tolerance_seconds=5,
                payload=plan_payload,
                sha256="e" * 64,
            )
            db.add(ep_plan)
            db.flush()
            pkg = build_package(db, proj, workflow_profile_id=profile.id, plan=ep_plan)

            readiness_missing = package_readiness(db, pkg, asset_root=tmp_path)
            assert readiness_missing["ready"] is False
            assert any(
                b["code"] == "SCENE_ANGLE_VIEW_UNREADABLE" and b.get("shot_id") == s2.id
                for b in readiness_missing["blockers"]
            )
            assert not any(
                b.get("shot_id") == s2.id for b in readiness_missing["pending_dependencies"]
            )

            body = CreateJob(shot_id=s2.id, provider=RenderProvider.COMFYUI, workflow_profile_id=profile.id)
            with pytest.raises(HTTPException) as job_exc:
                make_render_request(
                    db, proj, s2, body,
                    offline=True, settings=settings,
                )
            assert job_exc.value.status_code == 409
            assert job_exc.value.detail["code"] == "SCENE_ANGLE_VIEW_UNREADABLE"
            with pytest.raises(HTTPException) as series_exc:
                shot_static_blockers(db, proj, s2, body=body, asset_root=tmp_path)
            assert series_exc.value.status_code == 409
            assert series_exc.value.detail == job_exc.value.detail

            # Restoring the reverse plate unblocks both package_readiness and make_render_request consistently.
            (tmp_path / "assets" / "scene_reverse.png").write_bytes(reverse_png)
            readiness_ok = package_readiness(db, pkg, asset_root=tmp_path)
            assert readiness_ok["ready"] is True, readiness_ok["blockers"]
            req, _, _ = make_render_request(
                db, proj, s2,
                CreateJob(shot_id=s2.id, provider=RenderProvider.COMFYUI, workflow_profile_id=profile.id),
                offline=True, settings=settings,
            )
            scene_refs = [item for item in req.reference_manifest if item.asset_role == "scene"]
            assert len(scene_refs) == 1
            assert scene_refs[0].role == "scene_angle:reverse"
            assert scene_refs[0].storage_key == "assets/scene_reverse.png"
            assert scene_refs[0].sha256 == reverse_sha

            confirm_package(db, pkg, actor="local-user", asset_root=tmp_path)
            frozen_hash = pkg.manifest_sha256
            (tmp_path / "assets" / "scene_reverse.png").write_bytes(b"")
            with pytest.raises(HTTPException) as reconfirm:
                confirm_package(db, pkg, actor="local-user", asset_root=tmp_path)
            assert reconfirm.value.status_code == 409
            assert any(row["code"] == "SCENE_ANGLE_VIEW_UNREADABLE" for row in reconfirm.value.detail["blockers"])
            assert pkg.status == "CONFIRMED" and pkg.manifest_sha256 == frozen_hash
    finally:
        eng.dispose()
