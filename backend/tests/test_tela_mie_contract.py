"""Unit tests for the managed Mie-Tela protocol, not GPU/quality acceptance."""
from pathlib import Path

import pytest

from shine.comfy.client import ComfyWorkflowError
from shine.comfy.graph_compiler import INT8_VARIANT_ID
from shine.foundation.h3 import H3ExecutionError
from shine.mv.driver import prepare_mv_submission
from shine.tela import mie_runtime
from shine.tela.binding import H3_TELA_WEIGHT_SPECS, frozen_h3_runtime, h3_runtime_drift, preferred_frozen_h3_runtime
from shine.tela.mie_graph import MIE_TELA_PROTOCOL, compile_mie_ref2va_graph


@pytest.fixture
def readiness():
    return {
        "binary": {
            "version": mie_runtime.MIE_TELA_BUILD, "binary_sha256": mie_runtime.MIE_TELA_CU134_EXE,
            "abi_version": 5, "text_quant": "nvfp4a8",
        },
        "capabilities": {"continuity": {
            "available": True, "plugin_commit": mie_runtime.MIE_COMMIT,
            "archive_sha256": mie_runtime.MIE_ZIP_SHA256, "library_sha256": mie_runtime.MIE_TELA_CU134_DLL,
        }},
        "reused_weights": {"h3": {item["role"]: dict(item) for item in H3_TELA_WEIGHT_SPECS}},
    }


def test_mie_freezes_separate_protocol_without_changing_original_http_bytes(readiness):
    old = frozen_h3_runtime(readiness)
    assert old["protocol"] == "tela-http-v1"
    assert not {"plugin_commit", "library_sha256", "archive_sha256"}.intersection(old)
    preferred = preferred_frozen_h3_runtime(readiness)
    assert preferred["protocol"] == MIE_TELA_PROTOCOL
    assert not h3_runtime_drift(preferred, preferred.copy())
    assert {"protocol", "plugin_commit", "library_sha256"}.issubset(h3_runtime_drift(old, preferred))
    assert h3_runtime_drift(preferred, {**preferred, "library_sha256": "f" * 64}) == ["library_sha256"]
    readiness["capabilities"]["continuity"]["available"] = False
    assert preferred_frozen_h3_runtime(readiness) == old


def test_cut_producer_and_native_hold_use_different_explicit_graphs(readiness):
    identity = preferred_frozen_h3_runtime(readiness)
    cut = compile_mie_ref2va_graph(identity, image_count=2, render_frames=124, save_tail=True)
    hold = compile_mie_ref2va_graph(identity, image_count=2, audio_count=1, render_frames=175, hold_tail=True)
    assert cut.model_identity["continuity_mode"] == "cut"
    assert "previous" not in cut.graph["30"]["inputs"]
    assert cut.graph["31"]["inputs"] == {"samples": ["30", 0], "dim": "t", "index": -12, "amount": 12}
    assert hold.model_identity["continuity_mode"] == "latent_hold"
    assert hold.graph["30"]["inputs"]["previous"] == ["20", 0]
    assert hold.graph["30"]["inputs"]["history_frames"] == 39
    assert hold.graph["30"]["inputs"]["start_from"] == "empty latent"
    assert "original_audio" not in hold.graph["30"]["inputs"]
    assert hold.graph["30"]["inputs"]["continuation_mode"] == "video_only"
    assert hold.graph["3"]["inputs"]["reference_audio"] == ["120", 0]
    assert hold.recipe_sha256 != cut.recipe_sha256
    assert "tail_latent_prefix" not in hold.parameter_map



def test_mie_opening_image_pin_is_a_distinct_real_input(readiness):
    identity = preferred_frozen_h3_runtime(readiness)
    cut = compile_mie_ref2va_graph(identity, image_count=3, render_frames=124, save_tail=True)
    locked = compile_mie_ref2va_graph(
        identity, image_count=3, render_frames=124, save_tail=True, frame_pin=2,
    )
    assert "lock_first_frame" not in cut.graph["3"]["inputs"]
    assert locked.graph["3"]["inputs"]["lock_first_frame"] == ["101", 0]
    assert locked.graph["3"]["inputs"]["reference_images.ref_image_1"] == ["101", 0]
    assert locked.model_identity["continuity_mode"] == "first_frame"
    assert "previous" not in locked.graph["30"]["inputs"]
    assert locked.recipe_sha256 != cut.recipe_sha256


def test_mie_mv_uses_frozen_driving_audio_for_both_av_mask_and_pcm(readiness):
    identity = preferred_frozen_h3_runtime(readiness)
    compiled = compile_mie_ref2va_graph(identity, image_count=2, render_frames=175,
                                       hold_tail=True, save_tail=True, fixed_audio=True)
    params = dict(
        prompt="Keep two matching fixed references.", render_frames=175, fps=24,
        width=672, height=384, seed=77,
        uploaded_refs={
            "driving_audio": "original.wav", "hold_latent": "proven-tail.latent",
            "tail_latent_prefix": "test/unit", "reference_image_1": "A.png", "reference_image_2": "B.png",
        },
    )
    graph = prepare_mv_submission(compiled, **params).prompt
    assert compiled.variant_id == INT8_VARIANT_ID
    assert graph["10"]["inputs"]["audio"] == "original.wav"
    assert graph["12"]["inputs"]["audio"] == ["10", 0]
    assert graph["14"]["inputs"]["audio_latent"] == ["12", 0]
    assert graph["21"]["inputs"]["previous"] == ["20", 0]
    assert graph["21"]["inputs"]["new_frames"] == 136
    assert graph["21"]["inputs"]["target_av"] == ["14", 0]
    assert graph["30"]["inputs"]["start_from"] == "input latent"
    assert graph["30"]["inputs"]["original_audio"] == ["10", 0]
    assert graph["37"]["inputs"]["audio"] == ["30", 1]
    with pytest.raises(H3ExecutionError, match="缺少必要参数映射值"):
        prepare_mv_submission(compiled, **{**params, "uploaded_refs": {}})


def test_mie_rejects_mislabeled_passthrough_and_unsupported_shapes(readiness):
    identity = preferred_frozen_h3_runtime(readiness)
    with pytest.raises(ComfyWorkflowError) as wrong_protocol:
        compile_mie_ref2va_graph(frozen_h3_runtime(readiness), image_count=1, render_frames=124)
    assert wrong_protocol.value.details["code"] == "TELA_MIE_FROZEN_IDENTITY_REQUIRED"
    with pytest.raises(ComfyWorkflowError) as both_pins:
        compile_mie_ref2va_graph(identity, image_count=1, render_frames=124, hold_tail=True, frame_pin=1)
    assert both_pins.value.details["code"] == "TELA_MIE_INVALID_FRAME_PIN"
    with pytest.raises(ComfyWorkflowError) as drifting_timing:
        compile_mie_ref2va_graph(identity, image_count=1, render_frames=126, fixed_audio=True)
    assert drifting_timing.value.details["code"] == "TELA_MIE_FRAME_GRID_UNSUPPORTED"


def test_optional_package_installs_exact_manifest_and_never_rewrites_it(tmp_path: Path, monkeypatch):
    import hashlib
    import io
    import zipfile

    src = io.BytesIO()
    with zipfile.ZipFile(src, "w") as writer:
        first = f"ComfyUI-Mie-Tela-{mie_runtime.MIE_COMMIT}"
        writer.writestr(f"{first}/__init__.py", "# inert package fixture\n")
        writer.writestr(f"{first}/node.py", "# inert node fixture\n")
    raw = src.getvalue()
    monkeypatch.setattr(mie_runtime, "MIE_ZIP_SHA256", hashlib.sha256(raw).hexdigest())
    cache = tmp_path / "fixture.zip"
    cache.write_bytes(raw + b"unrelated-corruption")
    scope = tmp_path / "profile"
    with pytest.raises(ValueError, match="HASH_MISMATCH"):
        mie_runtime.install_mie_package(scope, offline_archive=cache)
    assert not scope.exists()
    cache.write_bytes(raw)
    path = mie_runtime.install_mie_package(scope, offline_archive=cache)
    assert (path / "node.py").read_text() == "# inert node fixture\n"
    assert mie_runtime.install_mie_package(scope, offline_archive=cache) == path
    (path / "node.py").write_text("# accidental local edit\n")
    with pytest.raises(ValueError, match="installed files differ"):
        mie_runtime.install_mie_package(scope, offline_archive=cache)
    assert (path / "node.py").read_text() == "# accidental local edit\n"


def test_mie_readiness_does_not_install_or_fall_back(tmp_path: Path, monkeypatch):
    binary = tmp_path / "tela.exe"
    binary.write_bytes(b"benign executable name, never launched")
    profile = tmp_path / "profile"
    binding = {
        "version": mie_runtime.MIE_TELA_BUILD, "abi_version": 5,
        "binary_sha256": mie_runtime.MIE_TELA_CU134_EXE, "executable_path": str(binary),
    }
    monkeypatch.setattr(mie_runtime, "verified_file_sha", lambda path: {
        "tela.exe": mie_runtime.MIE_TELA_CU134_EXE,
        "tela.dll": mie_runtime.MIE_TELA_CU134_DLL,
    }[path.name])
    assert mie_runtime.mie_capability(profile, binding)["blockers"][0]["code"] == "TELA_MIE_PACKAGE_REQUIRED"
    assert not profile.exists()
    assert mie_runtime.mie_capability(profile, {**binding, "abi_version": 4})["available"] is False


def test_explicit_ref2va_cannot_erase_a_real_pinned_tail():
    from shine.h3.mode_policy import resolve_shot_generation_mode

    for explicit in (None, "Ref2VA"):
        assert resolve_shot_generation_mode(
            explicit_mode=explicit, continuity_mode="last_frame", has_continuity_source=True,
        ).holds_tail_latent
        assert not resolve_shot_generation_mode(
            explicit_mode=explicit, continuity_mode="cut", has_continuity_source=True,
        ).holds_tail_latent
        assert not resolve_shot_generation_mode(
            explicit_mode=explicit, continuity_mode="last_frame", has_continuity_source=False,
        ).holds_tail_latent


def test_storyboard_import_defaults_only_a_declared_continuation():
    from shine.manual4.storyboard.parser import extract_storyboard_from_text

    text = (
        "第1集：排练。\n"
        "第1镜（5s）：接续上一镜的构图，但本集未有前镜。\n人物：林清\n"
        "第2镜（5s）：接续上一镜，保持固定机位。\n人物：林清\n"
        "第3镜（5s）：硬切到门口。\n镜间衔接：独立镜头\n人物：林清\n"
        "第4镜（5s）：她说：‘接续上一镜’。\n人物：林清\n"
        "第5镜（5s）：明确钉住续写，保持眼神方向。\n人物：林清\n"
    )
    result = extract_storyboard_from_text(text, document_id="synthetic", source_sha256="a" * 64)
    assert [shot["continuity_mode"] for shot in result["episodes"][0]["shots"]] == [
        "cut", "last_frame", "cut", "cut", "last_frame",
    ]


def test_all_lines_and_both_transports_share_the_actual_pinned_video_contract(readiness):
    from shine.comfy.graph_compiler import compile_mv_ref2va_workflow, compile_ref2va_workflow
    from shine.comfy.latent_tail import PINNED_CONTINUATION_WORKFLOW

    kwargs = {"hold_latent_frames": 39, "render_frames": 175,
              "accelerator_id": "native20", "image_count": 2}
    drama = compile_ref2va_workflow(**kwargs)
    mv = compile_mv_ref2va_workflow(audio_lock_mode="latent_mask", **kwargs)
    identity = preferred_frozen_h3_runtime(readiness)
    mie_drama = compile_mie_ref2va_graph(identity, image_count=2, render_frames=175, hold_tail=True)
    mie_mv = compile_mie_ref2va_graph(identity, image_count=2, render_frames=175, hold_tail=True, fixed_audio=True)
    expected = {
        "workflow_family": PINNED_CONTINUATION_WORKFLOW, "held_video_frames": 39,
        "retained_video_rows": 12, "total_video_rows": 52, "retained_video_mask": 0, "new_video_mask": 1,
    }
    for compiled, mode in ((drama, "generate"), (mv, "locked_pcm"), (mie_drama, "generate"), (mie_mv, "locked_pcm")):
        assert compiled.model_identity["pinned_continuation"] == {**expected, "audio_policy": mode}
    for original in (drama, mv):
        classes = {node["class_type"] for node in original.graph.values()}
        assert {"LoadLatent", "ReplaceVideoLatentFrames", "SetLatentNoiseMask"}.issubset(classes)


def test_draft_structured_cut_is_not_overruled_by_description():
    from shine.manual4.storyboard.parser import set_imported_handoffs

    rows = [
        {"shot_no": 1, "summary": "接续上一镜", "continuity_mode": "last_frame"},
        {"shot_no": 2, "summary": "接续上一镜", "continuity_mode": "cut"},
        {"shot_no": 3, "summary": "硬切至另一地", "continuity_mode": "last_frame"},
        {"shot_no": 4, "summary": "接续上一镜"},
    ]
    set_imported_handoffs([{"shots": rows}])
    assert [shot["continuity_mode"] for shot in rows] == ["cut", "cut", "last_frame", "last_frame"]
