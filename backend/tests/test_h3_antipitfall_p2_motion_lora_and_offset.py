"""Phase P2 tests: specialized H3 camera/combat motion LoRA routing & motion-context offset."""

from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

from shine.comfy.graph_compiler import (
    MOTION_LORA_NODE_IDS,
    GraphCompileError,
    MotionLoraSpec,
    compile_ref2va_workflow,
)
from shine.comfyops.loras import (
    extract_safetensors_trigger_caption,
    h3_motion_lora_presets,
    resolve_h3_motion_loras,
)
from shine.h3.compiler import PromptCompilationError, apply_motion_context_offset

pytestmark = pytest.mark.unit


def _write_safetensors(
    path: Path, *, metadata: dict[str, str] | None = None, payload_seed: bytes = b"\x00\x01"
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    header: dict[str, object] = {
        "lora_up.weight": {"dtype": "F16", "shape": [2], "data_offsets": [0, 4]},
    }
    if metadata:
        header["__metadata__"] = metadata
    header_bytes = json.dumps(header, separators=(",", ":")).encode("utf-8")
    body = (payload_seed * 2)[:4]
    path.write_bytes(struct.pack("<Q", len(header_bytes)) + header_bytes + body)
    return path


def test_motion_lora_catalog_forbids_jojocodex_and_defaults_to_zero_on_ordinary_shots(tmp_path):
    catalog = h3_motion_lora_presets()
    assert catalog["schema_version"] == "shine-h3-motion-lora-presets/1"
    assert "camera_motion_h3_lora_v1_3000_pruned" in catalog["forbidden_auto_loras"]
    assert set(catalog["presets"]) == {
        "orbit_360",
        "crash_zoom",
        "dutch_angle",
        "motion_repair",
        "combat_melee",
        "combat_weapon",
    }

    # Even if Jojocodex generic camera LoRA sits on disk, it is NEVER auto-mounted.
    _write_safetensors(tmp_path / "camera_motion_h3_lora_v1_3000_pruned.safetensors")
    for ordinary_intent in (None, "", "none", "static", "slow_push_in", "dialogue"):
        assert resolve_h3_motion_loras(ordinary_intent, search_roots=[tmp_path]) == ()

    # Graph compiler explicitly refuses Jojocodex even if manually injected.
    banned = MotionLoraSpec(
        lora_id="generic-jojocodex",
        lora_name="MiniMax-H3/camera_motion_h3_lora_v1_3000_pruned.safetensors",
        sha256="a" * 64,
        strength_model=0.8,
        intent="orbit_360",
    )
    with pytest.raises(GraphCompileError) as exc:
        compile_ref2va_workflow(image_count=2, motion_loras=[banned])
    assert exc.value.code == "MOTION_LORA_FORBIDDEN_GENERIC"


def test_missing_specialized_motion_loras_silently_fallback_to_native_h3(tmp_path):
    empty_dir = tmp_path / "isolated-packages"
    empty_dir.mkdir(parents=True, exist_ok=True)
    for intent in ("orbit_360", "crash_zoom", "dutch_angle", "combat_melee", "combat_weapon"):
        assert resolve_h3_motion_loras(intent, search_roots=[empty_dir]) == ()

    # Native graph compilation with empty motion_loras is byte-identical to default compilation.
    baseline = compile_ref2va_workflow(image_count=2, accelerator_id="pdd8")
    fallback = compile_ref2va_workflow(image_count=2, accelerator_id="pdd8", motion_loras=())
    assert baseline.graph_sha256 == fallback.graph_sha256
    assert baseline.recipe_sha256 == fallback.recipe_sha256
    assert baseline.execution_identity() == fallback.execution_identity()
    assert "motion_loras" not in baseline.execution_identity()


def test_installed_specialized_motion_loras_assemble_exact_weights_order_and_trigger(tmp_path):
    pkg = tmp_path / "isolated-packages" / "minimax-h3-motion"
    orbit_caption = "smooth 360 degree orbital camera movement around subject"
    orbit_path = _write_safetensors(
        pkg / "minimax_h3_flf2v_lora_v1.safetensors",
        metadata={
            "ss_tag_frequency": json.dumps({"dataset_orbit": {orbit_caption: 42, "short tag": 5}}),
        },
        payload_seed=b"\x10\x11",
    )
    _write_safetensors(pkg / "Crash_Zoom_MinimaxH3_v1.safetensors", payload_seed=b"\x20\x21")
    _write_safetensors(pkg / "H3_Dutch_Angle_Slider_v1.safetensors", payload_seed=b"\x30\x31")
    _write_safetensors(pkg / "H3_Combat_V2.safetensors", payload_seed=b"\x40\x41")
    _write_safetensors(pkg / "Bunny_weapon_combatV1.safetensors", payload_seed=b"\x50\x51")
    _write_safetensors(pkg / "Motion_Repair_V2.safetensors", payload_seed=b"\x60\x61")

    # 1. orbit_360 extracts full caption from safetensors __metadata__.ss_tag_frequency.
    assert extract_safetensors_trigger_caption(orbit_path) == orbit_caption
    orbit_specs = resolve_h3_motion_loras("orbit_360", search_roots=[tmp_path / "isolated-packages"])
    assert len(orbit_specs) == 1
    assert orbit_specs[0].strength_model == 1.0
    assert orbit_specs[0].trigger_word == orbit_caption
    assert orbit_specs[0].lora_name.endswith("minimax_h3_flf2v_lora_v1.safetensors")

    # 2. dutch_angle mounts with weight 2.0 (above style LoRA 1.5 cap).
    dutch_specs = resolve_h3_motion_loras("dutch_angle", search_roots=[tmp_path / "isolated-packages"])
    assert len(dutch_specs) == 1
    assert dutch_specs[0].strength_model == 2.0
    dutch_wf = compile_ref2va_workflow(image_count=2, accelerator_id="pdd8", motion_loras=dutch_specs)
    assert dutch_wf.graph[MOTION_LORA_NODE_IDS[0]]["inputs"]["strength_model"] == 2.0

    # 3. combat_melee stacks Combat_V2 (0.9) -> Motion_Repair_V2 (0.7).
    melee_specs = resolve_h3_motion_loras("combat_melee", search_roots=[tmp_path / "isolated-packages"])
    assert [(s.lora_id, s.strength_model) for s in melee_specs] == [
        ("h3-motion-combat-v2", 0.9),
        ("h3-motion-repair-v2", 0.7),
    ]

    # 4. combat_weapon stacks Combat_V2 (0.9) -> Bunny_weapon_combatV1 (0.9) -> Motion_Repair_V2 (0.7) in exact order.
    weapon_specs = resolve_h3_motion_loras("combat_weapon", search_roots=[tmp_path / "isolated-packages"])
    assert [(s.lora_id, s.strength_model) for s in weapon_specs] == [
        ("h3-motion-combat-v2", 0.9),
        ("h3-motion-weapon-combat-v1", 0.9),
        ("h3-motion-repair-v2", 0.7),
    ]
    weapon_wf = compile_ref2va_workflow(image_count=2, accelerator_id="pdd8", motion_loras=weapon_specs)
    n1, n2, n3 = MOTION_LORA_NODE_IDS
    assert weapon_wf.graph[n1]["inputs"]["model"] == ["10", 0]
    assert weapon_wf.graph[n1]["inputs"]["lora_name"].endswith("H3_Combat_V2.safetensors")
    assert weapon_wf.graph[n1]["inputs"]["strength_model"] == 0.9
    assert weapon_wf.graph[n2]["inputs"]["model"] == [n1, 0]
    assert weapon_wf.graph[n2]["inputs"]["lora_name"].endswith("Bunny_weapon_combatV1.safetensors")
    assert weapon_wf.graph[n2]["inputs"]["strength_model"] == 0.9
    assert weapon_wf.graph[n3]["inputs"]["model"] == [n2, 0]
    assert weapon_wf.graph[n3]["inputs"]["lora_name"].endswith("Motion_Repair_V2.safetensors")
    assert weapon_wf.graph[n3]["inputs"]["strength_model"] == 0.7
    assert weapon_wf.graph["12"]["inputs"]["model"] == [n3, 0]
    assert len(weapon_wf.execution_identity()["motion_loras"]) == 3


def test_apply_motion_context_offset_handles_segment_zero_continuation_and_bounds():
    # First segment (segment_index=0) adds 0.0s.
    assert apply_motion_context_offset(0.0, segment_index=0, motion_context_enabled=True) == 0.0
    assert apply_motion_context_offset(4.25, segment_index=0, motion_context_enabled=True) == 4.25

    # Continuation segment (segment_index>=1) adds 22 / 24 = +0.917s.
    assert apply_motion_context_offset(0.0, segment_index=1, motion_context_enabled=True) == pytest.approx(0.917)
    assert apply_motion_context_offset(2.0, segment_index=1, motion_context_enabled=True) == pytest.approx(2.917)
    assert apply_motion_context_offset(2.0, segment_index=2, motion_context_enabled=True) == pytest.approx(2.917)

    # Disabled flag preserves original timestamp even on segment >= 1.
    assert apply_motion_context_offset(2.0, segment_index=1, motion_context_enabled=False) == 2.0
    assert apply_motion_context_offset(2.0, segment_index=1) == 2.0

    # Shifted timestamp exceeding 15.0s raises named PromptCompilationError.
    with pytest.raises(PromptCompilationError) as exc:
        apply_motion_context_offset(14.5, segment_index=1, motion_context_enabled=True)
    assert exc.value.code == "H3_MOTION_CONTEXT_TIMING"
