"""Pinned Pika Flex is an optional Ref2VA recipe, never a migration of PDD8."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from shine.comfy.graph_compiler import (
    FL2VA_VARIANT_ID,
    INT8_VARIANT_ID,
    PDD_FILE,
    PIKA_ACCELERATOR_ID,
    VIDEO_VAE,
    W6A8_VARIANT_ID,
    GraphCompileError,
    SecondPassSpec,
    StyleLoraSpec,
    compile_mv_ref2va_workflow,
    compile_ref2va_workflow,
    default_context_window,
    ref2va_accelerator_ids,
)
from shine.comfy.latent_tail import TAIL_LATENT_FRAMES
from shine.comfyops.capability import CAPABILITY_H3_PIKA
from shine.comfyops.mode_capabilities import _pika_runtime_capability, core_mode_node_types
from shine.strategy import GenerationStrategy, accelerator_options, strategy_blockers


def test_pika_matches_official_template_but_uses_existing_continuity():
    normal = compile_ref2va_workflow(accelerator_id=PIKA_ACCELERATOR_ID, image_count=2, tail_latent=True)
    hold = compile_ref2va_workflow(
        accelerator_id=PIKA_ACCELERATOR_ID, image_count=2, hold_latent_frames=TAIL_LATENT_FRAMES,
        render_frames=175, tail_latent=True,
    )
    def node(workflow, kind):
        return [entry["inputs"] for entry in workflow.graph.values() if entry["class_type"] == kind]
    assert node(normal, "LoraLoaderModelOnly") == [{
        "model": ["10",0],
        "lora_name":"pika_h3_flex_ref2va_v1_bf16.safetensors",
        "strength_model": 1.0,
    }]
    assert node(normal, "ManualSigmas") == [{"sigmas":"1.0, 0.972973, 0.923077, 0.8, 0.571429, 0.333333, 0.0"}]
    assert node(normal, "KSamplerSelect") == [{"sampler_name":"lcm"}]
    assert node(normal, "BasicGuider")[0]["model"] == ["11",0]
    assert not {"MiniMaxH3SigmaShift", "MiniMaxH3PDDAccApply", "BasicScheduler",
                "SolAttnPatch", "MiniMaxH3MemoryEfficientSageAttentionPatch"} & set(normal.required_nodes)
    assert {"vae_name":"minimax_h3_video_vae_int8_convrot.safetensors"} in node(normal, "VAELoader")
    assert hold.model_identity["pika_recipe"] == normal.model_identity["pika_recipe"]
    assert hold.recipe_sha256 != normal.recipe_sha256
    assert node(hold, "ReplaceVideoLatentFrames")[0]["index"] == 0
    assert [part["batch_size"] for part in node(hold, "EmptyImage") if part["color"] == 0] == [12]
    assert node(hold, "LoadLatent") and node(normal, "SaveLatent")
    assert hold.model_identity["pinned_continuation"]["audio_policy"] == "generate"


def test_pika_does_not_change_production_pdd_or_minimum_base_readiness():
    base = compile_ref2va_workflow(accelerator_id="pdd8", image_count=2)
    assert base.recipe_sha256 == "c8c45f13846d72965a18501c48d77746853625d969276d6e44f48b8246a0ff9f"
    assert base.graph["19"]["inputs"]["pdd_file"] == PDD_FILE
    assert base.graph["21"]["inputs"]["vae_name"] == VIDEO_VAE
    assert "ManualSigmas" not in core_mode_node_types()
    assert PIKA_ACCELERATOR_ID in ref2va_accelerator_ids(INT8_VARIANT_ID)
    assert PIKA_ACCELERATOR_ID not in ref2va_accelerator_ids(W6A8_VARIANT_ID)
    assert GenerationStrategy().accelerator_id == "pdd8"


@pytest.mark.parametrize("params", [
    {"video_count": 1},
    {"audio_count": 1},
    {"first_frame_guide_slot": 1},
    {"second_pass": SecondPassSpec()},
    {"style_loras":(StyleLoraSpec(lora_id="style",lora_name="style.safetensors",sha256="a"*64),)},
    {"variant_id": W6A8_VARIANT_ID},
    {"context_window": default_context_window()},
])
def test_pika_refuses_unverified_combinations_without_fallback(params):
    with pytest.raises(GraphCompileError, match="Pika") as error:
        compile_ref2va_workflow(accelerator_id=PIKA_ACCELERATOR_ID, image_count=2, **params)
    assert error.value.code == "PIKA_REF2VA_UNSUPPORTED"


def test_fl2va_cannot_silently_use_or_replace_pika():
    shot = GenerationStrategy(accelerator_id=PIKA_ACCELERATOR_ID).for_shot_mode("I2VA")
    assert shot.accelerator_id == PIKA_ACCELERATOR_ID and shot.model_variant_id == FL2VA_VARIANT_ID
    assert "FL2VA_ACCELERATOR_UNSUPPORTED" in {x["code"] for x in strategy_blockers(shot, None)}


def test_pika_mv_locks_audio_and_uses_the_same_video_tail_workflow():
    base = compile_mv_ref2va_workflow(image_count=2, accelerator_id="pika6", render_frames=107)
    pinned = compile_mv_ref2va_workflow(
        image_count=2, accelerator_id="pika6", render_frames=107, hold_latent_frames=TAIL_LATENT_FRAMES,
    )
    old = compile_mv_ref2va_workflow(image_count=2)
    assert old.graph_sha256 == "3af9748d171c7e8a5b871e27ad35bca3601af80dc8f497cd3321437a253353e7"
    assert old.recipe_sha256 == "5ba82e2cba6f6bd2637a4851b42cf38e05f67ff143bf4eef96195f6e0778394f"
    for comp in (base, pinned):
        def node(kind, graph=comp.graph):
            return [value["inputs"] for value in graph.values() if value["class_type"] == kind]

        def source(ref, graph=comp.graph):
            return graph[ref[0]]

        assert node("ManualSigmas") == [{"sigmas": "1.0, 0.972973, 0.923077, 0.8, 0.571429, 0.333333, 0.0"}]
        assert node("KSamplerSelect") == [{"sampler_name": "lcm"}]
        assert [value["lora_name"] for value in node("LoraLoaderModelOnly")] == [
            "pika_h3_flex_ref2va_v1_bf16.safetensors",
        ]
        assert {"vae_name": "minimax_h3_video_vae_int8_convrot.safetensors"} in node("VAELoader")
        av = source(node("SamplerCustomAdvanced")[0]["latent_image"])
        assert av["class_type"] == "LTXVConcatAVLatent"
        audio = source(av["inputs"]["audio_latent"])
        assert audio["class_type"] == "SetLatentNoiseMask"
        assert source(audio["inputs"]["mask"])["inputs"]["value"] == 0.0
        assert source(audio["inputs"]["samples"])["class_type"] == "VAEEncodeAudio"
        assert "audio" not in node("CreateVideo")[0]
        assert not node("VAEDecodeAudio") and not node("MiniMaxH3PDDAccApply")
        assert node("SaveLatent")
        if comp is pinned:
            assert node("ReplaceVideoLatentFrames")[0]["index"] == 0
            assert node("LoadLatent")
            assert comp.model_identity["pinned_continuation"]["audio_policy"] == "locked_pcm"
            assert [row["batch_size"] for row in node("EmptyImage") if row["color"] == 0] == [12]
        else:
            assert not node("ReplaceVideoLatentFrames") and not node("LoadLatent")
    assert not base.model_identity.get("pinned_continuation")
    assert base.recipe_sha256 != pinned.recipe_sha256


@pytest.mark.parametrize("params", [
    {"audio_lock_mode": "add_guide"},
    {"audio_lock_mode": "none"},
    {"video_count": 1},
    {"first_frame_guide_slot": 1},
    {"variant_id": W6A8_VARIANT_ID},
    {"style_loras": (StyleLoraSpec(lora_id="style", lora_name="style.safetensors", sha256="a"*64),)},
    {"context_window": default_context_window()},
    {"render_frames": 9999},
    {"fps": 25},
])
def test_pika_mv_has_no_implicit_alternative_route(params):
    with pytest.raises(GraphCompileError) as error:
        compile_mv_ref2va_workflow(accelerator_id="pika6", image_count=1, **params)
    assert error.value.code == "MV_ACCELERATOR_UNSUPPORTED"


def test_pika_options_only_equate_available_with_existing_setup_fact(monkeypatch):
    from shine.comfyops import setup_summary

    fake = SimpleNamespace()
    monkeypatch.setattr(setup_summary, "resolve_installation", lambda *_: {"selected": None})
    monkeypatch.setattr(setup_summary,"sealed_optional_capabilities",lambda *_: None)
    def option():
        return next(row for row in accelerator_options(fake) if row["accelerator_id"] == PIKA_ACCELERATOR_ID)
    def report(state, note):
        def project(db, settings, capability, **kwargs):
            assert capability == CAPABILITY_H3_PIKA
            return {"state":state,"next_step":{"reason":note}}
        return project
    monkeypatch.setattr(setup_summary, "capability_report", report("MISSING", "准备权重"))
    assert not option()["verified"]
    assert option()["blockers"][0]["message"] == "准备权重"
    assert option()["providers"] == ["comfyui"]
    assert option()["variant_ids"] == [INT8_VARIANT_ID]
    monkeypatch.setattr(setup_summary, "capability_report", report("READY", ""))
    assert option()["verified"] and not option()["blockers"]


def test_live_combo_must_be_the_exact_served_relative_paths(monkeypatch):
    from shine.comfyops import mode_capabilities

    monkeypatch.setattr(mode_capabilities, "validate_against_object_info",
                        lambda *_: {"missing_nodes":[],"missing_inputs":[]})
    object_info = {
        "LoraLoaderModelOnly":{"input":{"required":{"lora_name":[["pika_h3_flex_ref2va_v1_bf16.safetensors"]]}}},
        "VAELoader":{"input":{"required":{"vae_name":[["alt/minimax_h3_video_vae_int8_convrot.safetensors"]]}}},
    }
    assert not _pika_runtime_capability(object_info)["available"]
    object_info["VAELoader"]["input"]["required"]["vae_name"][0].append("minimax_h3_video_vae_int8_convrot.safetensors")
    assert _pika_runtime_capability(object_info)["available"]


def test_optional_pika_catalog_failure_does_not_break_base_renderer(monkeypatch):
    from fastapi import HTTPException

    from shine.comfyops import mode_capabilities

    def missing():
        raise HTTPException(404, "DEPLOYMENT_CATALOG_MISSING")

    monkeypatch.setattr(mode_capabilities, "pika_recipe_identity", missing)
    result = mode_capabilities.probe_optional_capabilities({
        "MiniMaxH3PDDAccApply": {}, "ShineH3SamplingMode": {},
    })
    assert result["pdd"]["available"]
    assert not result[CAPABILITY_H3_PIKA]["available"]

def test_existing_exact_pika_files_are_found_but_wait_for_the_standard_hash_receipt(tmp_path, monkeypatch):
    from shine.comfyops import setup_summary

    relative = "vae/minimax_h3_video_vae_int8_convrot.safetensors"
    primary = tmp_path / "models" / relative
    primary.parent.mkdir(parents=True)
    primary.write_bytes(b"sample")
    item = {"relative_path": relative, "sha256": "1" * 64, "size": 6}
    catalog = {"catalog_id": "test-pika", "components": [{
        "component_id": "test-vae", "kind": "model", "destination_family": "vae", "files": [item],
    }]}
    monkeypatch.setattr(setup_summary, "_catalog_for", lambda _: catalog)

    def status():
        return setup_summary.capability_report(
            None, None, CAPABILITY_H3_PIKA, installation={"root": str(tmp_path)}, project_id=None,
        )

    assert status()["facts"]["FILES_FOUND"]
    assert status()["facts"]["FILES_VERIFIED"] is False
    assert status()["missing_files"] == []
    assert status()["state"] == "FOUND"
    alternate = primary.parent / "alternate" / primary.name
    alternate.parent.mkdir()
    primary.rename(alternate)
    assert not status()["facts"]["FILES_FOUND"]
    assert status()["missing_files"]
