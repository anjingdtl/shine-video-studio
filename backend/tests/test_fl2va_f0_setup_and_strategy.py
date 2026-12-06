"""F0 tests: optional H3 FL2VA setup capability and strategy matrix / blockers."""

from __future__ import annotations

import pytest

from shine.comfy.graph_compiler import (
    FL2VA_ACCELERATORS,
    FL2VA_DEFAULT_ACCELERATOR_ID,
    FL2VA_REQUIRED_NODES,
    FL2VA_TURBO_4STEP_LORA,
    FL2VA_TURBO_8STEP_LORA,
    FL2VA_UNET,
    FL2VA_VARIANT_ID,
    LMS_SECOND_PASS_RECIPE,
    STANDARD_SECOND_PASS_RECIPE,
)
from shine.comfyops import setup_summary
from shine.comfyops.capability import CAPABILITIES, CAPABILITY_H3_FL2VA
from shine.comfyops.mode_capabilities import probe_optional_capabilities
from shine.strategy import (
    DEFAULT_STRATEGY,
    GenerationStrategy,
    SecondPassConfig,
    UpscaleConfig,
    strategy_blockers,
    strategy_options,
)
from tests.conftest import make_studio

pytestmark = pytest.mark.unit


def _make_fake_comfy_root(tmp_path, *, with_unet=True, with_8step=True, with_4step=False, with_node=True):
    root = tmp_path / "ComfyUI"
    (root / "models" / "diffusion_models" / "Minimax-H3").mkdir(parents=True, exist_ok=True)
    (root / "models" / "loras" / "MiniMax-H3").mkdir(parents=True, exist_ok=True)
    (root / "comfy_extras").mkdir(parents=True, exist_ok=True)
    if with_unet:
        unet_path = (
            root / "models" / "diffusion_models" / "Minimax-H3" / "minimax_h3_fl2va_pruned_int8_convrot.safetensors"
        )
        unet_path.write_bytes(b"unet")
    if with_8step:
        lora8 = root / "models" / "loras" / "MiniMax-H3" / "minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors"
        lora8.write_bytes(b"8step")
    if with_4step:
        lora4 = (
            root / "models" / "loras" / "MiniMax-H3" / "minimax_h3_fl2v_turbo_4step_v1.0_768p_comfyui_bf16.safetensors"
        )
        lora4.write_bytes(b"4step")
    if with_node:
        node_py = root / "comfy_extras" / "nodes_minimax_h3.py"
        node_py.write_text("class MiniMaxH3ImageToVideo:\n    pass\n", encoding="utf-8")
    return root


def test_f0_capability_registered_as_optional_and_zero_download_ready(tmp_path, monkeypatch):
    assert CAPABILITY_H3_FL2VA in CAPABILITIES
    assert CAPABILITY_H3_FL2VA in setup_summary.OPTIONAL_CAPABILITIES
    app, factory, settings = make_studio(tmp_path)
    root = _make_fake_comfy_root(tmp_path, with_unet=True, with_8step=True, with_4step=True, with_node=True)
    installation = {"root": str(root), "instance_id": "inst-fl2va", "adopted": True}
    monkeypatch.setattr(setup_summary, "resolve_installation", lambda *a, **kw: {"selected": installation})
    monkeypatch.setattr(setup_summary, "_runtime_instance_id", lambda *a, **kw: "inst-fl2va")
    try:
        with factory() as db:
            readiness = setup_summary.fl2va_machine_readiness(db, settings)
            assert readiness["available"] is True
            assert readiness["status"] == "READY"
            assert readiness["downloaded_bytes"] == 0
            assert readiness["accelerators"]["fl2v-turbo-8step"]["available"] is True
            assert readiness["accelerators"]["fl2v-turbo-4step"]["available"] is True
            assert readiness["accelerators"]["native-50"]["available"] is True

            card = setup_summary.capability_report(
                db, settings, CAPABILITY_H3_FL2VA, installation=installation, project_id=None
            )
            assert card["optional"] is True
            assert card["state"] == "READY"
            assert card["next_step"] is None
            assert card["missing_files"] == []

            opts = strategy_options(db, settings)
            assert opts["fl2va"]["available"] is True
            assert opts["fl2va"]["variant_id"] == FL2VA_VARIANT_ID
            assert opts["fl2va"]["default_accelerator_id"] == FL2VA_DEFAULT_ACCELERATOR_ID
            assert opts["fl2va"]["second_pass_supported"] is False
            assert opts["fl2va"]["upscale_supported"] is True
            assert [a["accelerator_id"] for a in opts["fl2va"]["accelerators"]] == list(FL2VA_ACCELERATORS)
            assert opts["optional_capabilities"]["h3_fl2va"]["status"] == "READY"
    finally:
        app.state.engine.dispose()


def test_f0_missing_fl2va_does_not_block_ref2va_but_blocks_explicit_fl2va(tmp_path, monkeypatch):
    app, factory, settings = make_studio(tmp_path)
    root = _make_fake_comfy_root(tmp_path, with_unet=False, with_8step=False, with_4step=False, with_node=True)
    installation = {"root": str(root), "instance_id": "inst-ref-only", "adopted": True}
    monkeypatch.setattr(setup_summary, "resolve_installation", lambda *a, **kw: {"selected": installation})
    monkeypatch.setattr(setup_summary, "_runtime_instance_id", lambda *a, **kw: "inst-ref-only")
    try:
        with factory() as db:
            # Baseline Ref2VA native20 has zero blockers even without FL2VA files.
            assert strategy_blockers(GenerationStrategy(accelerator_id="native20"), db, settings) == []

            # Missing FL2VA capability card is optional and never blocks machine next_action.
            card = setup_summary.capability_report(
                db, settings, CAPABILITY_H3_FL2VA, installation=installation, project_id=None
            )
            assert card["optional"] is True
            assert card["state"] == "MISSING"
            assert setup_summary._next_action(
                {"choice_required": False}, {CAPABILITY_H3_FL2VA: card}, project_id=None
            ) is None

            # Explicitly choosing I2VA or FL2VA returns STRATEGY_BLOCKED with exact missing filenames.
            for mode in ("I2VA", "FL2VA"):
                st = GenerationStrategy(
                    generation_mode=mode,
                    model_variant_id=FL2VA_VARIANT_ID,
                    accelerator_id="fl2v-turbo-8step",
                )
                blockers = strategy_blockers(st, db, settings)
                assert any(b["code"] == "STRATEGY_BLOCKED" for b in blockers)
                sb = next(b for b in blockers if b["code"] == "STRATEGY_BLOCKED")
                assert "minimax_h3_fl2va_pruned_int8_convrot.safetensors" in sb["missing_weights"]
                assert "minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors" in sb["missing_weights"]
    finally:
        app.state.engine.dispose()


def test_f0_fl2va_second_pass_refused_and_relayvsr_compatible(tmp_path, monkeypatch):
    app, factory, settings = make_studio(tmp_path)
    root = _make_fake_comfy_root(tmp_path, with_unet=True, with_8step=True, with_4step=False, with_node=True)
    installation = {"root": str(root), "instance_id": "inst-fl2va", "adopted": True}
    monkeypatch.setattr(setup_summary, "resolve_installation", lambda *a, **kw: {"selected": installation})
    monkeypatch.setattr(setup_summary, "_runtime_instance_id", lambda *a, **kw: "inst-fl2va")
    monkeypatch.setattr(
        setup_summary,
        "relayvsr_machine_readiness",
        lambda *a, **kw: {"available": True, "status": "AVAILABLE", "blockers": []},
    )
    try:
        with factory() as db:
            # I2VA + fl2v-turbo-8step + RelayVSR upscale -> allowed (0 blockers)
            ok_strategy = GenerationStrategy(
                generation_mode="I2VA",
                model_variant_id=FL2VA_VARIANT_ID,
                accelerator_id="fl2v-turbo-8step",
                upscale=UpscaleConfig(enabled=True),
            )
            assert strategy_blockers(ok_strategy, db, settings) == []

            # Missing 4-step LoRA blocks fl2v-turbo-4step specifically while 8-step & native-50 stay ready
            four_step = GenerationStrategy(
                generation_mode="FL2VA",
                model_variant_id=FL2VA_VARIANT_ID,
                accelerator_id="fl2v-turbo-4step",
            )
            b4 = strategy_blockers(four_step, db, settings)
            assert any(b["code"] == "STRATEGY_BLOCKED" for b in b4)
            assert "minimax_h3_fl2v_turbo_4step_v1.0_768p_comfyui_bf16.safetensors" in b4[0]["missing_weights"]

            native50 = GenerationStrategy(
                generation_mode="FL2VA",
                model_variant_id=FL2VA_VARIANT_ID,
                accelerator_id="native-50",
            )
            assert strategy_blockers(native50, db, settings) == []

            # Second pass (both standard and LMS) is refused in phase 1 for I2VA/FL2VA
            for recipe in (STANDARD_SECOND_PASS_RECIPE, LMS_SECOND_PASS_RECIPE):
                sp_strat = GenerationStrategy(
                    generation_mode="I2VA",
                    model_variant_id=FL2VA_VARIANT_ID,
                    accelerator_id="fl2v-turbo-8step",
                    second_pass=SecondPassConfig(enabled=True, recipe_id=recipe),
                )
                codes = {b["code"] for b in strategy_blockers(sp_strat, db, settings)}
                assert "SECOND_PASS_UNSUPPORTED_FOR_MODE" in codes
    finally:
        app.state.engine.dispose()


def test_f0_historical_ref2va_strategy_digest_preserved():
    assert DEFAULT_STRATEGY.strategy_sha256() == "a21c856921e3a8676c1ba2ac0f5f8a4f3c4e0b28e294e277175204e2fd3c3493"
    assert "fl2va_accelerator_id" not in DEFAULT_STRATEGY.model_dump()


def test_f0_probe_optional_capabilities_detects_fl2va_nodes_and_weights():
    object_info = {name: {} for name in FL2VA_REQUIRED_NODES}
    object_info["UNETLoader"] = {"input": {"required": {"unet_name": [[FL2VA_UNET]]}}}
    object_info["LoraLoaderModelOnly"] = {
        "input": {"required": {"lora_name": [[FL2VA_TURBO_8STEP_LORA, FL2VA_TURBO_4STEP_LORA]]}}
    }
    probed = probe_optional_capabilities(object_info)
    fl2va = probed[CAPABILITY_H3_FL2VA]
    assert fl2va["available"] is True
    assert fl2va["missing_nodes"] == []
    assert fl2va["missing_weights"] == []
    assert fl2va["accelerators"]["fl2v-turbo-8step"]["available"] is True
    assert fl2va["accelerators"]["fl2v-turbo-4step"]["available"] is True
    assert fl2va["accelerators"]["native-50"]["available"] is True

    # Without MiniMaxH3ImageToVideo node -> unavailable
    object_info.pop("MiniMaxH3ImageToVideo")
    probed_missing = probe_optional_capabilities(object_info)
    assert probed_missing[CAPABILITY_H3_FL2VA]["available"] is False
    assert "MiniMaxH3ImageToVideo" in probed_missing[CAPABILITY_H3_FL2VA]["missing_nodes"]
