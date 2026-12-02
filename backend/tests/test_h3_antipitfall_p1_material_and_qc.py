"""Phase P1 tests: prop single-state & layout_regions split, source-drift warning, high-SNR QC & reseed_first."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from shine.h3.compiler import (
    LEGACY_ANTIPITFALL_V214_COMPILER_VERSION,
    LEGACY_IMAGE_ONLY_STYLE_V213_COMPILER_VERSION,
    H3PromptCompiler,
)
from shine.materialprep import catalog, image_prompts
from shine.materialprep.contracts import MaterialImageBrief, MaterialVisualDirection
from shine.quality.basic_review import (
    detect_baked_in_letterbox,
    detect_duplicate_face_filtered,
    detect_internal_hard_cut,
    detect_opening_frame_jump,
    detect_orbit_loop_closure,
    evaluate_h3_high_snr_checks,
)
from shine.quality.gates import (
    GATE_FINAL,
    GATE_TECHNICAL,
    default_policy,
    evaluate_gates,
)
from shine.schemas import (
    GenerationMode,
    ReferenceManifestItem,
    ReferenceUse,
    SemanticFinding,
    SemanticReviewResult,
    ShotBindingInput,
    ShotSpec,
    TechnicalCheck,
    TechnicalQCResult,
)
from shine.services import build_reference_manifest
from tests.test_unified_world_camera_v210 import STYLE, scene_front, subject_li

pytestmark = pytest.mark.unit


def _uniform_frame(width: int, height: int, value: float) -> list[list[float]]:
    return [[float(value) for _ in range(width)] for _ in range(height)]


def _gradient_frame(width: int, height: int, *, offset: float = 0.0, invert: bool = False) -> list[list[float]]:
    rows: list[list[float]] = []
    for r in range(height):
        row: list[float] = []
        for c in range(width):
            val = ((r * 7 + c * 5) % 180) + 30.0 + offset
            if invert:
                val = 240.0 - val
            row.append(max(0.0, min(255.0, val)))
        rows.append(row)
    return rows


def test_prop_image_prompt_enforces_single_state_structure_order_and_human_scale():
    # 1. Ordinary object prop enforces single physical state only.
    cup_prompt = image_prompts.compose(
        "prop",
        MaterialImageBrief(appearance="A cracked celadon porcelain teacup with brass rim"),
        visual_direction=MaterialVisualDirection(era="late Tang China"),
    )
    assert "single physical state only" in cup_prompt.prompt.lower()
    assert "grip -> guard -> blade -> tip" not in cup_prompt.prompt

    # 2. Longblade / handheld weapon enforces grip -> guard -> blade -> tip structural order.
    sword_prompt = image_prompts.compose(
        "prop",
        MaterialImageBrief(appearance="A weathered Tang iron sword with hemp-wrapped handle"),
        visual_direction=MaterialVisualDirection(era="Tang China"),
    )
    assert "single physical state only" in sword_prompt.prompt.lower()
    assert "grip -> guard -> blade -> tip" in sword_prompt.prompt

    # 3. Large appendage prop (greatsword / wings / cloak) adds relative human body scale reference.
    greatsword_prompt = image_prompts.compose(
        "prop",
        MaterialImageBrief(appearance="A dark iron greatsword with crimson cloak tassel"),
        visual_direction=MaterialVisualDirection(era="dark fantasy"),
    )
    assert "grip -> guard -> blade -> tip" in greatsword_prompt.prompt
    assert "relative scale proportioned against a standing adult human body height" in greatsword_prompt.prompt


def test_lantern_staff_uses_a_shaft_contract_in_images_and_only_in_new_h3_prompts():
    name = "brass lantern staff"
    still = image_prompts.compose("prop", MaterialImageBrief(appearance=f"A {name} with a linen-wrapped grip."))
    assert "straight, continuous shaft from its foot through the grip to its attached head" in still.prompt
    assert "grip -> guard -> blade -> tip" not in still.prompt

    spec = ShotSpec(story_beat=f"{{{{C1}}}} holds the {name} beside her.", duration_target_s=8,
                    style_version_id="style-1", characters=["李嗣业"], character_tokens={"{{C1}}": "李嗣业"})
    manifest = [subject_li(), ReferenceManifestItem(
        label="<Picture 2>", asset_id="lantern", sha256="b" * 64, storage_key="assets/lantern.png",
        content_type="image/png", use_as=ReferenceUse.PICTURE, asset_role="prop", entity_id=name,
    )]
    compiler = H3PromptCompiler()
    current = compiler.compile(spec=spec, style=STYLE, manifest=manifest, mode_hint=GenerationMode.REF2VA)
    stored = compiler.compile(spec=spec, style=STYLE, manifest=manifest, mode_hint=GenerationMode.REF2VA,
                              compiler_version=LEGACY_ANTIPITFALL_V214_COMPILER_VERSION)
    assert "shaft straight and at its reference length" in current.sections["subject_definitions"]
    assert "clear gap between the prop and the performer's face" in current.sections["subject_definitions"]
    assert "shaft straight" not in stored.prompt
    assert current.sections["non_diegetic_music"] == stored.sections["non_diegetic_music"] == "N/A"

    on_bench = spec.model_copy(update={
        "story_beat": "{{C1}} walks past the stone bench.",
        "prop_anchors": {name: "resting flat on the stone bench"},
    })
    grounded = compiler.compile(spec=on_bench, style=STYLE, manifest=manifest, mode_hint=GenerationMode.REF2VA)
    previous = compiler.compile(spec=on_bench, style=STYLE, manifest=manifest, mode_hint=GenerationMode.REF2VA,
                                compiler_version="shine-h3-compiler/2.15.0")
    assert "contact shadow directly beneath it" in grounded.prompt
    assert "shaft and its attached head remain joined as one rigid prop" in grounded.sections["subject_definitions"]
    assert "while held" not in grounded.sections["subject_definitions"].lower()
    assert "attached head" not in previous.sections["subject_definitions"]


def test_dual_state_prop_layout_regions_splits_into_anchored_subjects_in_v214_only():
    char_asset = SimpleNamespace(
        id="char-1",
        sha256="a" * 64,
        storage_path="assets/char-1.png",
        content_type="image/png",
        duration_s=None,
        entity_id="李嗣业",
        role="character",
        provenance={},
    )
    fan_asset = SimpleNamespace(
        id="prop-fan",
        sha256="b" * 64,
        storage_path="assets/fan-dual.png",
        content_type="image/png",
        duration_s=None,
        entity_id="折扇",
        role="prop",
        provenance={
            "layout_regions": [
                {"label": "closed", "region": "left"},
                {"label": "open", "region": "right"},
            ]
        },
    )
    spec = ShotSpec(
        story_beat="{{C1}} snaps open the folding fan (<Subject 2> to <Subject 3>).",
        duration_target_s=5.0,
        style_version_id="style-1",
        characters=["李嗣业"],
        character_tokens={"{{C1}}": "李嗣业"},
        prop_anchors={"折扇": "held in hand"},
    )
    manifest = build_reference_manifest(
        [
            ShotBindingInput(asset_id="char-1", use_as=ReferenceUse.SUBJECT, role="李嗣业", ordinal=0),
            ShotBindingInput(asset_id="prop-fan", use_as=ReferenceUse.PICTURE, role="折扇", ordinal=1),
        ],
        {"char-1": char_asset, "prop-fan": fan_asset},
        shot_spec=spec,
    )
    assert manifest[1].layout_regions == [
        {"label": "closed", "region": "LEFT"},
        {"label": "open", "region": "RIGHT"},
    ]
    # Single-state asset omits layout_regions completely from serialized JSON (zero hash drift).
    assert "layout_regions" not in manifest[0].model_dump(mode="json")

    compiler = H3PromptCompiler()
    c214 = compiler.compile(
        spec=spec,
        style=STYLE,
        manifest=manifest,
        project_language="Chinese",
        mode_hint=GenerationMode.REF2VA,
        compiler_version=LEGACY_ANTIPITFALL_V214_COMPILER_VERSION,
    )
    subj_defs = c214.sections["subject_definitions"]
    assert "<Subject 2> is the closed prop state shown on the LEFT of <Picture 2>" in subj_defs
    assert "<Subject 3> is the open prop state shown on the RIGHT of <Picture 2>" in subj_defs

    # Historical <= 2.13.0 bypasses layout_regions splitting completely.
    legacy_spec = spec.model_copy(update={"story_beat": "{{C1}} holds the folding fan steadily."})
    c213_with_meta = compiler.compile(
        spec=legacy_spec,
        style=STYLE,
        manifest=manifest,
        project_language="Chinese",
        mode_hint=GenerationMode.REF2VA,
        compiler_version=LEGACY_IMAGE_ONLY_STYLE_V213_COMPILER_VERSION,
    )
    manifest_no_meta = [manifest[0], manifest[1].model_copy(update={"layout_regions": None})]
    c213_without_meta = compiler.compile(
        spec=legacy_spec,
        style=STYLE,
        manifest=manifest_no_meta,
        project_language="Chinese",
        mode_hint=GenerationMode.REF2VA,
        compiler_version=LEGACY_IMAGE_ONLY_STYLE_V213_COMPILER_VERSION,
    )
    assert c213_with_meta.prompt == c213_without_meta.prompt
    assert c213_with_meta.prompt_sha256 == c213_without_meta.prompt_sha256
    assert "<Subject 2>" not in c213_with_meta.sections["subject_definitions"]


def test_reference_source_drift_warning_is_non_blocking_for_video_frame_feedback():
    # Clean original still raises no warning.
    assert catalog.assess_reference_source_drift({"source_kind": "uploaded_still"}, family="character") is None
    assert catalog.assess_reference_source_drift({"source_kind": "video_frame"}, family="scene") is None

    # Video frame feedback into character portrait or prop master emits a non-blocking warning.
    char_warn = catalog.assess_reference_source_drift(
        {"source_kind": "extracted_frame", "source_video_job_id": "job-42"},
        family="character",
    )
    assert char_warn is not None
    assert char_warn["code"] == "REFERENCE_SOURCE_DRIFT_WARNING"
    assert char_warn["severity"] == "warning"
    assert char_warn["blocking"] is False
    assert char_warn["recommended_action"] == "use_original_master_still"

    prop_warn = catalog.assess_reference_source_drift(
        {"derived_from": "continuity_derivative", "is_video_frame_extract": True},
        family="prop",
    )
    assert prop_warn is not None
    assert prop_warn["code"] == "REFERENCE_SOURCE_DRIFT_WARNING"
    assert prop_warn["blocking"] is False


def test_high_snr_qc_checks_detect_anomalies_and_respect_false_positive_boundaries():
    # 1. opening_frame_jump: smooth opening passes; abrupt jump between frame 0->1 warns.
    smooth_frames = [_uniform_frame(16, 16, 100 + i * 2) for i in range(6)]
    assert detect_opening_frame_jump(smooth_frames).status == "pass"

    jump_frames = [_uniform_frame(16, 16, 20), _uniform_frame(16, 16, 140), *_uniform_frame(16, 16, 142)[:0]]
    jump_frames.extend([_uniform_frame(16, 16, 142), _uniform_frame(16, 16, 144), _uniform_frame(16, 16, 145)])
    jump_check = detect_opening_frame_jump(jump_frames)
    assert jump_check.status == "warning"
    assert float(jump_check.measured) > 35.0

    # 2. baked_in_letterbox: clean active frame passes; pure-black fade does not false-positive; black bars warn.
    clean_frame = _gradient_frame(20, 20)
    assert detect_baked_in_letterbox([clean_frame]).status == "pass"
    all_black_fade = _uniform_frame(20, 20, 4.0)
    assert detect_baked_in_letterbox([all_black_fade]).status == "pass"

    letterboxed = [
        [0.0] * 20 if (r < 3 or r >= 17) else [150.0] * 20
        for r in range(20)
    ]
    lb_check = detect_baked_in_letterbox([letterboxed])
    assert lb_check.status == "warning"
    assert float(lb_check.measured) == pytest.approx(0.30, abs=1e-3)

    # 3. orbit_loop_closure_corr: skipped on non-orbit shots; passes when loop closes; warns when corr < 0.85.
    f0 = _gradient_frame(16, 16)
    f_end_good = _gradient_frame(16, 16, offset=2.0)
    f_end_bad = _gradient_frame(16, 16, invert=True)
    assert detect_orbit_loop_closure([f0, f_end_bad], camera_intent="dolly_in").status == "skipped"
    assert detect_orbit_loop_closure([f0, f_end_good], camera_intent="orbit_360").status == "pass"
    orbit_bad = detect_orbit_loop_closure([f0, f_end_bad], camera_intent="orbit_360")
    assert orbit_bad.status == "warning"
    assert float(orbit_bad.measured) < 0.85

    # 4. duplicate_face_filtered: skips multi-character shots; filters low-score & tiny background statue boxes;
    #    flags genuine duplicate subject faces on solo shots.
    noisy_detections = [
        {"score": 0.94, "bbox": [100, 100, 300, 300]},  # primary face, area = 40000
        {"score": 0.50, "bbox": [350, 100, 520, 270]},  # low score < 0.65 -> filtered
        {"score": 0.88, "bbox": [10, 10, 80, 80]},      # background statue, area = 4900 < 0.25 * 40000 -> filtered
    ]
    assert detect_duplicate_face_filtered(noisy_detections, expected_subject_count=1).status == "pass"

    dup_detections = [
        {"score": 0.94, "bbox": [100, 100, 300, 300]},  # primary face, area = 40000
        {"score": 0.82, "bbox": [350, 100, 480, 230]},  # duplicate face, area = 16900 >= 10000 -> flagged
    ]
    dup_check = detect_duplicate_face_filtered(dup_detections, expected_subject_count=1)
    assert dup_check.status == "warning"
    assert dup_check.measured == 2
    assert detect_duplicate_face_filtered(dup_detections, expected_subject_count=2).status == "skipped"


def test_gates_attach_reseed_first_on_mild_h3_anomalies():
    shot = ShotSpec(
        story_beat="Solo walk along the courtyard.",
        duration_target_s=5.0,
        style_version_id="style-1",
        characters=["李嗣业"],
    )
    jump_frames = [_uniform_frame(16, 16, 10), _uniform_frame(16, 16, 180), _uniform_frame(16, 16, 180)]
    snr_checks = evaluate_h3_high_snr_checks(
        frames=jump_frames,
        camera_intent="orbit_360",
        face_detections=[
            {"score": 0.95, "bbox": [0, 0, 100, 100]},
            {"score": 0.80, "bbox": [120, 0, 180, 60]},
        ],
        expected_subject_count=1,
    )
    technical = TechnicalQCResult(
        result="passed",
        checks=[
            TechnicalCheck(name="file_exists", status="pass"),
            TechnicalCheck(name="decode", status="pass"),
            *snr_checks,
        ],
        tool="ffprobe+ffmpeg",
        artifact_sha256="a" * 64,
        byte_size=102400,
        duration_s=5.0,
        width=1280,
        height=720,
        fps=24.0,
        has_audio=True,
    )
    gates, _fused = evaluate_gates(
        policy=default_policy(),
        shot_spec=shot,
        technical=technical,
    )
    tech_gate = next(g for g in gates if g.gate_name == GATE_TECHNICAL)
    final_gate = next(g for g in gates if g.gate_name == GATE_FINAL)
    assert tech_gate.evidence["recommended_action"] == "reseed_first"
    assert "opening_frame_jump" in tech_gate.evidence["warning_checks"]
    assert "duplicate_face_filtered" in tech_gate.evidence["warning_checks"]
    assert final_gate.evidence["recommended_action"] == "reseed_first"

    # Mild semantic composition drift without technical warning also surfaces reseed_first on final gate.
    clean_tech = technical.model_copy(update={"checks": [TechnicalCheck(name="decode", status="pass")]})
    sem = SemanticReviewResult(
        reviewer="vlm-local",
        model="qwen-vl",
        is_mock=False,
        input_sha256="b" * 64,
        verdict="needs_review",
        overall_confidence=0.72,
        findings=[
            SemanticFinding(
                code="SLIGHT_COMPOSITION_DRIFT",
                category="composition",
                severity="soft",
                confidence=0.82,
                message="Opening framing slightly drifted from anchor.",
            )
        ],
    )
    gates2, _ = evaluate_gates(
        policy=default_policy(),
        shot_spec=shot,
        technical=clean_tech,
        semantic_results=[sem],
    )
    final_gate2 = next(g for g in gates2 if g.gate_name == GATE_FINAL)
    assert final_gate2.evidence["recommended_action"] == "reseed_first"


def test_internal_cut_is_persistent_and_full_frame_and_reaches_existing_gates():
    before = _gradient_frame(32, 32)
    after = _gradient_frame(32, 32, invert=True)
    clip = [before] * 24 + [after] * 24
    warning = detect_internal_hard_cut(clip)
    assert warning.status == "warning" and "23→24" in warning.detail
    assert detect_opening_frame_jump(clip).status == "pass"
    assert detect_internal_hard_cut([before] * 24 + [after] + [before] * 24).status == "pass"
    brighter = [[value + 40 for value in row] for row in before]
    assert detect_internal_hard_cut([before] * 24 + [brighter] * 24).status == "pass"
    assert detect_internal_hard_cut([_gradient_frame(32, 32, offset=i) for i in range(48)]).status == "pass"

    shot = ShotSpec(story_beat="A traveler walks along the path.", duration_target_s=8, style_version_id="style-1")
    technical = TechnicalQCResult(result="passed", checks=[warning], tool="ffmpeg",
                                  artifact_sha256="a" * 64, byte_size=1)
    gates, _fused = evaluate_gates(policy=default_policy(), shot_spec=shot, technical=technical)
    assert next(g for g in gates if g.gate_name == GATE_TECHNICAL).evidence["warning_checks"] == ["internal_hard_cut"]
    assert next(g for g in gates if g.gate_name == GATE_FINAL).evidence["recommended_action"] == "reseed_first"
    # Verify reference manifest items remain clean when layout_regions is absent.
    assert [m.label for m in [subject_li(), scene_front("<Picture 2>")]] == ["<Subject 1>", "<Picture 2>"]
