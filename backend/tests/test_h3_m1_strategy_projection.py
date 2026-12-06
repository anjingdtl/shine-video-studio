"""M1 unit & integration tests: per-shot strategy projection and make_render_request order."""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from shine.comfy.graph_compiler import (
    BASELINE_ACCELERATOR_ID,
    FL2VA_DEFAULT_ACCELERATOR_ID,
    FL2VA_VARIANT_ID,
    INT8_VARIANT_ID,
    LMS_SECOND_PASS_RECIPE,
    STANDARD_SECOND_PASS_RECIPE,
)
from shine.comfyops import setup_summary
from shine.models import Shot
from shine.schemas import CreateJob, GenerationMode, RenderProvider
from shine.services import make_render_request
from shine.strategy import (
    DEFAULT_STRATEGY,
    GenerationStrategy,
    SecondPassConfig,
    StyleLoraConfig,
    UpscaleConfig,
    project_strategy_for_shot_mode,
    strategy_blockers,
)
from tests.conftest import (
    asset_decision,
    create_project,
    create_shot,
    freeze_style,
    upload_asset,
)

pytestmark = pytest.mark.unit

LOCAL = {"X-Shine-Local-Action": "1"}
FAKE_SHA = "a" * 64


def _stub_fl2va_ready(monkeypatch, *, ready: bool, four_step_ready: bool | None = None):
    four_ready = ready if four_step_ready is None else four_step_ready

    def _fake(db, settings=None, *, accelerator_id=None):
        acc = accelerator_id or FL2VA_DEFAULT_ACCELERATOR_ID
        acc_ready = four_ready if acc == "fl2v-turbo-4step" else ready
        return {
            "available": bool(ready and acc_ready),
            "status": "READY" if (ready and acc_ready) else "OPTIONAL_UNCONFIGURED",
            "downloaded_bytes": 0,
            "unet_present": ready,
            "unet_path": None,
            "node_available": ready,
            "accelerators": {
                "fl2v-turbo-8step": {"available": ready, "missing_weights": [] if ready else ["fl2v_8step"]},
                "fl2v-turbo-4step": {"available": four_ready, "missing_weights": [] if four_ready else ["fl2v_4step"]},
                "native-50": {"available": ready, "missing_weights": []},
            },
            "missing_nodes": [],
            "missing_weights": [] if (ready and acc_ready) else ["missing_fl2va.safetensors"],
            "blockers": [] if (ready and acc_ready) else [{"code": "FL2VA_WEIGHTS_MISSING", "detail": "missing"}],
        }

    monkeypatch.setattr(setup_summary, "fl2va_machine_readiness", _fake)


def test_m1_projection_ref2va_preserves_template_and_historical_hash():
    proj = project_strategy_for_shot_mode(DEFAULT_STRATEGY, "Ref2VA")
    assert proj.mode == "Ref2VA"
    assert proj.effective_strategy == DEFAULT_STRATEGY
    assert proj.variant_id == INT8_VARIANT_ID
    assert proj.accelerator_id == BASELINE_ACCELERATOR_ID
    assert proj.effective_strategy_sha256 == "a21c856921e3a8676c1ba2ac0f5f8a4f3c4e0b28e294e277175204e2fd3c3493"
    assert proj.excluded_features == ()
    assert proj.warnings == ()

    lms_template = GenerationStrategy(
        accelerator_id="native20",
        second_pass=SecondPassConfig(enabled=True, recipe_id=LMS_SECOND_PASS_RECIPE),
        upscale=UpscaleConfig(enabled=True),
        style_loras=[StyleLoraConfig(lora_id="lora-1", sha256=FAKE_SHA)],
    )
    ref_proj = lms_template.project_for_mode("Ref2VA")
    assert ref_proj.effective_strategy.second_pass.enabled is True
    assert ref_proj.effective_strategy.second_pass.recipe_id == LMS_SECOND_PASS_RECIPE
    assert ref_proj.effective_strategy.upscale.enabled is True
    assert len(ref_proj.effective_strategy.style_loras) == 1
    assert ref_proj.excluded_features == ()


@pytest.mark.parametrize("mode", ["I2VA", "FL2VA"])
@pytest.mark.parametrize("recipe_id", [STANDARD_SECOND_PASS_RECIPE, LMS_SECOND_PASS_RECIPE])
def test_m1_projection_fl2va_records_excluded_second_pass_and_motion_lora_and_keeps_loras(mode, recipe_id):
    template = GenerationStrategy(
        accelerator_id="native20",
        fl2va_accelerator_id="fl2v-turbo-4step",
        second_pass=SecondPassConfig(enabled=True, recipe_id=recipe_id),
        upscale=UpscaleConfig(enabled=True),
        style_loras=[StyleLoraConfig(lora_id="lora-1", sha256=FAKE_SHA)],
    )
    proj = project_strategy_for_shot_mode(template, mode, has_motion_lora_intent=True)

    assert proj.mode == mode
    assert proj.variant_id == FL2VA_VARIANT_ID
    assert proj.accelerator_id == "fl2v-turbo-4step"
    assert proj.effective_strategy.generation_mode == mode
    assert proj.effective_strategy.second_pass.enabled is False
    assert proj.effective_strategy.upscale.enabled is True
    # Explicit style LoRAs are preserved so target-variant validation refuses by name instead of silent drop.
    assert len(proj.effective_strategy.style_loras) == 1
    feature_codes = {(item["feature"], item["code"]) for item in proj.excluded_features}
    assert ("second_pass", "SECOND_PASS_UNSUPPORTED_FOR_MODE") in feature_codes
    assert ("motion_loras", "MOTION_LORA_UNSUPPORTED_FOR_MODE") in feature_codes
    assert len(proj.warnings) == 2


def test_m1_make_render_request_projects_before_validation_for_lms_and_lora(studio, monkeypatch):
    client, factory, _tmp, settings = studio
    _stub_fl2va_ready(monkeypatch, ready=True, four_step_ready=False)

    project_id = create_project(client, "M1 顺序验证")
    style = freeze_style(client, project_id)
    scene_asset = upload_asset(client, project_id, kind="image", role="scene", filename="valley.png")
    asset_decision(client, scene_asset["id"], "approve")
    asset_decision(client, scene_asset["id"], "lock")
    shot = create_shot(
        client,
        project_id,
        style["id"],
        beat="Empty misty mountain valley at sunrise.",
        characters=[],
    )
    res = client.put(
        f"/api/v1/shots/{shot['id']}/bindings",
        headers=LOCAL,
        json={"bindings": [{"asset_id": scene_asset["id"], "use_as": "picture", "role": "location", "ordinal": 0}]},
    )
    assert res.status_code == 200, res.text

    with factory() as db:
        shot_row = db.get(Shot, shot["id"])

        # 1. Project template enables LMS second_pass (unavailable on this test machine).
        # Because mode resolves to I2VA BEFORE strategy_blockers runs, projection disables
        # second_pass per shot with explicit excluded_features and does NOT falsely block on LMS.
        lms_template = GenerationStrategy(
            accelerator_id="native20",
            second_pass=SecondPassConfig(enabled=True, recipe_id=LMS_SECOND_PASS_RECIPE),
        )
        req, _assets, meta = make_render_request(
            db,
            shot_row.project,
            shot_row,
            CreateJob(
                shot_id=shot["id"],
                provider=RenderProvider.COMFYUI,
                strategy=lms_template.model_dump(mode="json"),
            ),
            settings=settings,
            require_ref2va=True,
        )
        assert req.generation_mode == GenerationMode.I2VA
        assert req.strategy["generation_mode"] == "I2VA"
        assert req.strategy["model_variant_id"] == FL2VA_VARIANT_ID
        assert req.strategy["accelerator_id"] == FL2VA_DEFAULT_ACCELERATOR_ID
        assert req.strategy["second_pass"]["enabled"] is False
        assert req.mode_resolution["reason_code"] == "AUTO_EMPTY_SCENE_I2VA"
        assert any(item["code"] == "SECOND_PASS_UNSUPPORTED_FOR_MODE" for item in req.excluded_features)
        assert any(item["code"] == "SECOND_PASS_UNSUPPORTED_FOR_MODE" for item in meta["excluded_features"])
        assert any("LMS" in w for w in meta["warnings"])
        assert strategy_blockers(GenerationStrategy.model_validate(req.strategy), db, settings) == []

        # 2. Explicit style LoRA on a shot routed to I2VA MUST be validated against FL2VA_VARIANT_ID
        # and refused by name (VARIANT_LORA_UNSUPPORTED), never silently dropped.
        lora_template = GenerationStrategy(
            accelerator_id="native20",
            style_loras=[StyleLoraConfig(lora_id="lora-ref2va", sha256=FAKE_SHA)],
        )
        with pytest.raises(HTTPException) as exc_info:
            make_render_request(
                db,
                shot_row.project,
                shot_row,
                CreateJob(
                    shot_id=shot["id"],
                    provider=RenderProvider.COMFYUI,
                    strategy=lora_template.model_dump(mode="json"),
                ),
                settings=settings,
                require_ref2va=True,
            )
        assert exc_info.value.status_code == 409
        assert exc_info.value.detail["code"] == "VARIANT_LORA_UNSUPPORTED"
        assert exc_info.value.detail["details"]["variant_id"] == FL2VA_VARIANT_ID

        # 3. Template requests fl2v-turbo-4step which is NOT ready on this machine:
        # auto-routing stays Ref2VA with FL2VA_NOT_READY_KEEP_REF2VA; explicit I2VA blocks.
        four_step_template = GenerationStrategy(
            accelerator_id="native20",
            fl2va_accelerator_id="fl2v-turbo-4step",
        )
        req_auto, _, _ = make_render_request(
            db,
            shot_row.project,
            shot_row,
            CreateJob(
                shot_id=shot["id"],
                provider=RenderProvider.COMFYUI,
                strategy=four_step_template.model_dump(mode="json"),
            ),
            settings=settings,
            require_ref2va=True,
        )
        assert req_auto.generation_mode == GenerationMode.REF2VA
        assert req_auto.mode_resolution["reason_code"] == "FL2VA_NOT_READY_KEEP_REF2VA"

        with pytest.raises(HTTPException) as explicit_exc:
            make_render_request(
                db,
                shot_row.project,
                shot_row,
                CreateJob(
                    shot_id=shot["id"],
                    provider=RenderProvider.COMFYUI,
                    generation_mode=GenerationMode.I2VA,
                    strategy=four_step_template.model_dump(mode="json"),
                ),
                settings=settings,
                require_ref2va=True,
            )
        assert explicit_exc.value.status_code == 409
        assert explicit_exc.value.detail["code"] == "STRATEGY_BLOCKED"
