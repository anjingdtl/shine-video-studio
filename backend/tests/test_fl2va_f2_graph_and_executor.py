"""F2 tests: FL2VA dynamic graph compilation, frozen hashes, OOM low-vram fallback, and cross-mode VRAM release."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from shine.comfy.graph_compiler import (
    FL2VA_DEFAULT_ACCELERATOR_ID,
    FL2VA_TURBO_4STEP_LORA,
    FL2VA_TURBO_8STEP_LORA,
    FL2VA_UNET,
    FL2VA_VARIANT_ID,
    FL2VA_WORKFLOW_DEFINITION,
    GraphCompileError,
    SecondPassSpec,
    compile_fl2va_workflow,
    is_low_vram_guard_variant,
    low_vram_attention_form_of_graph,
    resolve_frozen_graph_execution_form,
)
from shine.foundation.h3 import (
    ComfyH3Executor,
    H3ExecutionRequest,
    H3ReferenceInput,
    active_renderer_unet_family,
    compile_h3_graph,
    prepare_renderer_unet_family,
    record_renderer_unet_family,
    reset_renderer_unet_family,
)

pytestmark = pytest.mark.unit


def _object_info_for_graph(graph: dict) -> dict:
    info: dict = {}
    for node in graph.values():
        cls = node["class_type"]
        req = info.setdefault(cls, {"input": {"required": {}}})["input"]["required"]
        for key in node.get("inputs", {}):
            req.setdefault(key, ["ANY"])
    return info


def test_f2_compile_i2va_and_fl2va_graph_topology_and_accelerators():
    # I2VA with default 8-step turbo
    i2va = compile_fl2va_workflow(generation_mode="I2VA")
    assert i2va.mode == "I2VA"
    assert i2va.variant_id == FL2VA_VARIANT_ID
    assert i2va.accelerator_id == FL2VA_DEFAULT_ACCELERATOR_ID
    assert i2va.checkpoint_id == FL2VA_UNET
    assert i2va.graph["10"]["inputs"]["unet_name"] == FL2VA_UNET
    assert i2va.graph["10a"]["class_type"] == "LoraLoaderModelOnly"
    assert i2va.graph["10a"]["inputs"]["lora_name"] == FL2VA_TURBO_8STEP_LORA
    assert i2va.graph["17"]["inputs"]["steps"] == 8
    assert i2va.graph["31"]["class_type"] == "MiniMaxH3ImageToVideo"
    assert "first_frame" in i2va.graph["31"]["inputs"]
    assert "last_frame" not in i2va.graph["31"]["inputs"]
    assert i2va.graph["50"]["class_type"] == "BasicGuider"
    assert sorted(k for k in i2va.parameter_map if k.startswith("reference_")) == ["reference_image_1"]
    assert i2va.execution_identity()["definition"] == FL2VA_WORKFLOW_DEFINITION
    assert i2va.execution_identity()["generation_mode"] == "I2VA"

    # FL2VA with 4-step turbo
    fl2va_4 = compile_fl2va_workflow(generation_mode="FL2VA", accelerator_id="fl2v-turbo-4step")
    assert fl2va_4.mode == "FL2VA"
    assert fl2va_4.graph["10a"]["inputs"]["lora_name"] == FL2VA_TURBO_4STEP_LORA
    assert fl2va_4.graph["17"]["inputs"]["steps"] == 4
    assert fl2va_4.graph["31"]["inputs"]["first_frame"] == ["40", 0]
    assert fl2va_4.graph["31"]["inputs"]["last_frame"] == ["41", 0]
    assert sorted(k for k in fl2va_4.parameter_map if k.startswith("reference_")) == [
        "reference_image_1",
        "reference_image_2",
    ]
    assert fl2va_4.recipe_sha256 != i2va.recipe_sha256

    # Native 50-step (no turbo LoRA, uses CFGGuider)
    native50 = compile_fl2va_workflow(generation_mode="FL2VA", accelerator_id="native-50")
    assert "10a" not in native50.graph
    assert native50.graph["17"]["inputs"]["steps"] == 50
    assert native50.graph["50"]["class_type"] == "CFGGuider"
    assert native50.graph["50"]["inputs"]["cfg"] == 3.0

    # Second pass is refused on I2VA / FL2VA
    with pytest.raises(GraphCompileError) as exc:
        compile_fl2va_workflow(generation_mode="I2VA", second_pass=SecondPassSpec())
    assert exc.value.code == "SECOND_PASS_UNSUPPORTED_FOR_MODE"


def test_f2_fl2va_frozen_hash_and_low_vram_oom_guard():
    guarded = compile_fl2va_workflow(generation_mode="FL2VA", low_vram_attention=True)
    unguarded = compile_fl2va_workflow(generation_mode="FL2VA", low_vram_attention=False)
    assert "15" in guarded.graph and "15" not in unguarded.graph
    assert guarded.recipe_sha256 == unguarded.recipe_sha256
    assert guarded.graph_sha256 != unguarded.graph_sha256

    assert low_vram_attention_form_of_graph(
        guarded.graph_sha256,
        generation_mode="FL2VA",
        variant_id=FL2VA_VARIANT_ID,
        accelerator_id=FL2VA_DEFAULT_ACCELERATOR_ID,
    ) is True
    assert low_vram_attention_form_of_graph(
        unguarded.graph_sha256,
        generation_mode="FL2VA",
        variant_id=FL2VA_VARIANT_ID,
        accelerator_id=FL2VA_DEFAULT_ACCELERATOR_ID,
    ) is False
    assert resolve_frozen_graph_execution_form(
        "deadbeef" * 8,
        generation_mode="FL2VA",
        variant_id=FL2VA_VARIANT_ID,
        accelerator_id=FL2VA_DEFAULT_ACCELERATOR_ID,
    ) is None
    assert is_low_vram_guard_variant(
        guarded.graph_sha256,
        expected_graph_sha256=unguarded.graph_sha256,
        generation_mode="FL2VA",
        variant_id=FL2VA_VARIANT_ID,
        accelerator_id=FL2VA_DEFAULT_ACCELERATOR_ID,
    ) is True


def test_f2_cross_mode_unet_switch_triggers_free_models_once_per_switch():
    class StubClient:
        def __init__(self, url: str):
            self.base_url = url
            self.free_calls = 0

        def free_models(self):
            self.free_calls += 1

    client = StubClient("http://127.0.0.1:8199")
    reset_renderer_unet_family(client)
    try:
        # First call (Ref2VA) -> no unload
        assert prepare_renderer_unet_family(client, "Ref2VA") is False
        record_renderer_unet_family(client, "Ref2VA")
        assert active_renderer_unet_family(client) == "ref2va"
        assert client.free_calls == 0

        # Same family (Ref2VA -> Ref2VA) -> no unload
        assert prepare_renderer_unet_family(client, "Ref2VA") is False
        assert client.free_calls == 0

        # Switch Ref2VA -> I2VA (fl2va family) -> triggers free_models!
        assert prepare_renderer_unet_family(client, "I2VA") is True
        record_renderer_unet_family(client, "I2VA")
        assert active_renderer_unet_family(client) == "fl2va"
        assert client.free_calls == 1

        # Same family (I2VA -> FL2VA, both fl2va) -> no unload
        assert prepare_renderer_unet_family(client, "FL2VA") is False
        record_renderer_unet_family(client, "FL2VA")
        assert client.free_calls == 1

        # Switch back FL2VA -> Ref2VA -> triggers free_models again!
        assert prepare_renderer_unet_family(client, "Ref2VA") is True
        record_renderer_unet_family(client, "Ref2VA")
        assert client.free_calls == 2
    finally:
        reset_renderer_unet_family(client)


def test_f2_executor_runs_fl2va_and_unloads_on_ref2va_to_fl2va_transition(tmp_path: Path):
    img1 = tmp_path / "first.png"
    img2 = tmp_path / "last.png"
    img1.write_bytes(b"PNG_FIRST")
    img2.write_bytes(b"PNG_LAST")

    ref_graph = compile_h3_graph(generation_mode="Ref2VA", image_count=1, accelerator_id="native20")
    fl_graph = compile_h3_graph(generation_mode="FL2VA", accelerator_id="fl2v-turbo-8step")
    merged_obj_info = {**_object_info_for_graph(ref_graph.graph), **_object_info_for_graph(fl_graph.graph)}

    class FakeClient:
        base_url = "http://127.0.0.1:8197"

        def __init__(self):
            self.free_calls = 0
            self.submitted_graphs: list[dict] = []

        def object_info(self):
            return merged_obj_info

        def upload_file(self, filename, raw, **_kw):
            return {"name": filename, "subfolder": "shine"}

        def free_models(self):
            self.free_calls += 1

        def queue_prompt(self, prompt, *, extra_data=None):
            self.submitted_graphs.append(prompt)
            return {"prompt_id": f"pid-{len(self.submitted_graphs)}"}

        def history(self, prompt_id=None):
            return {
                prompt_id: {
                    "status": {"status_str": "success", "completed": True},
                    "outputs": {"57": {"videos": [{"filename": "out.mp4", "subfolder": "", "type": "output"}]}},
                }
            }

        def queue(self):
            return {"queue_running": [], "queue_pending": []}

        def view(self, filename, **_kw):
            return b"FAKE_MP4_BYTES"

    client = FakeClient()
    reset_renderer_unet_family(client)
    executor = ComfyH3Executor()
    try:
        # 1. Execute Ref2VA shot
        p1 = "Ref2VA prompt"
        req1 = H3ExecutionRequest(
            generation_mode="Ref2VA",
            prompt_text=p1,
            prompt_sha256=hashlib.sha256(p1.encode()).hexdigest(),
            duration_s=5.0,
            width=768,
            height=448,
            seed=42,
            variant_id="h3-ref2va-int8-convrot",
            accelerator_id="native20",
            references=[
                H3ReferenceInput("image", img1, "first.png", "image/png", hashlib.sha256(b"PNG_FIRST").hexdigest())
            ],
        )
        r1 = executor.execute(client, req1, poll_interval_s=0.01)
        assert r1.status == "completed"
        assert client.free_calls == 0

        # 2. Execute FL2VA shot -> must call free_models before submitting FL2VA graph
        p2 = "FL2VA dual-frame prompt"
        req2 = H3ExecutionRequest(
            generation_mode="FL2VA",
            prompt_text=p2,
            prompt_sha256=hashlib.sha256(p2.encode()).hexdigest(),
            duration_s=5.0,
            width=768,
            height=448,
            seed=43,
            variant_id=FL2VA_VARIANT_ID,
            accelerator_id="fl2v-turbo-8step",
            references=[
                H3ReferenceInput("image", img1, "first.png", "image/png", hashlib.sha256(b"PNG_FIRST").hexdigest())
            ],
            last_frame_reference=H3ReferenceInput(
                "image", img2, "last.png", "image/png", hashlib.sha256(b"PNG_LAST").hexdigest()
            ),
        )
        r2 = executor.execute(client, req2, poll_interval_s=0.01)
        assert r2.status == "completed"
        assert client.free_calls == 1
        assert client.submitted_graphs[-1]["31"]["class_type"] == "MiniMaxH3ImageToVideo"
        assert client.submitted_graphs[-1]["40"]["inputs"]["image"] == "shine/first.png"
        assert client.submitted_graphs[-1]["41"]["inputs"]["image"] == "shine/last.png"
    finally:
        reset_renderer_unet_family(client)


def test_f2_profile_metadata_declares_continuity_for_fl2va_graphs():
    from shine.comfy.capabilities import HARD, SOFT, profile_metadata

    fl2va_compiled = compile_fl2va_workflow(generation_mode="FL2VA")
    meta = profile_metadata(
        fl2va_compiled.graph,
        "FL2VA",
        fl2va_compiled.parameter_map,
        fl2va_compiled.media_transfers,
    )
    assert SOFT in meta["continuity_modes"]
    assert HARD in meta["continuity_modes"]
    assert meta["hard_continuity"] == "VERIFIED_NATIVE_FL2VA"

    i2va_compiled = compile_fl2va_workflow(generation_mode="I2VA")
    meta_i2 = profile_metadata(
        i2va_compiled.graph,
        "I2VA",
        i2va_compiled.parameter_map,
        i2va_compiled.media_transfers,
    )
    assert SOFT in meta_i2["continuity_modes"]
    assert HARD in meta_i2["continuity_modes"]
