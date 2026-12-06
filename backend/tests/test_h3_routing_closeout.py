"""Counterexamples for routing entry points and effective strategy identities."""

import pytest
from fastapi import HTTPException

from shine.comfy.graph_compiler import FL2VA_VARIANT_ID, LMS_SECOND_PASS_RECIPE, StyleLoraSpec
from shine.comfyops.production_series import create_series
from shine.director.package import build_package, package_episodes
from shine.models import Project, Shot
from shine.schemas import CreateJob, RenderProvider
from shine.strategy import GenerationStrategy, SecondPassConfig
from tests.test_h3_m1_strategy_projection import _stub_fl2va_ready
from tests.test_h3_m2_director_package_routing import _seed_mixed_four_shot_project, _stub_lms_ready
from tests.test_h3_m3_manual4_and_ui_alignment import _setup_m4_mixed_three_shot_project

pytestmark = pytest.mark.integration
LOCAL = {"X-Shine-Local-Action": "1"}


@pytest.mark.parametrize(("shot_index", "expected_mode"), [(1, "I2VA"), (2, "FL2VA")])
def test_standalone_empty_series_projects_before_checking_unused_lms(studio, monkeypatch, shot_index, expected_mode):
    client, factory, _root, settings = studio
    _stub_fl2va_ready(monkeypatch, ready=True)
    project_id, shot_ids = _seed_mixed_four_shot_project(client, factory)
    template = GenerationStrategy(
        accelerator_id="native20",
        second_pass=SecondPassConfig(enabled=True, recipe_id=LMS_SECOND_PASS_RECIPE),
    )
    monkeypatch.setattr(
        "shine.strategy.second_pass_blockers",
        lambda *a, **kw: [{"code": "LMS_BACKEND_UNAVAILABLE", "message": "LMS is not installed"}],
    )
    with factory.begin() as db:
        shot = db.get(Shot, shot_ids[shot_index])
        series, job = create_series(
            db, db.get(Project, project_id), [shot],
            body=CreateJob(shot_id=shot.id, provider=RenderProvider.COMFYUI,
                           strategy=template.model_dump(mode="json")),
            settings=settings, offline=True,
        )
        assert series.generation_strategy == template.model_dump(mode="json")
        assert job.request["generation_mode"] == expected_mode
        assert job.request["strategy"]["model_variant_id"] == FL2VA_VARIANT_ID
        assert job.request["strategy"]["second_pass"]["enabled"] is False
        assert job.request["excluded_features"][0]["code"] == "SECOND_PASS_UNSUPPORTED_FOR_MODE"
        # Ref2VA still needs its explicitly selected LMS; removing the template
        # check must not allow an actual Ref2VA request to bypass that verdict.
        ref_shot = db.get(Shot, shot_ids[0])
        with pytest.raises(HTTPException) as rejected:
            create_series(
                db, db.get(Project, project_id), [ref_shot],
                body=CreateJob(shot_id=ref_shot.id, provider=RenderProvider.COMFYUI,
                               strategy=template.model_dump(mode="json")),
                settings=settings, offline=True,
            )
        assert rejected.value.detail["code"] == "STRATEGY_BLOCKED"
        assert rejected.value.detail["blockers"][0]["code"] == "LMS_BACKEND_UNAVAILABLE"


def test_prompt_preview_routes_with_the_selected_fl2va_accelerator(studio, monkeypatch):
    client, factory, _root, settings = studio
    _stub_fl2va_ready(monkeypatch, ready=True, four_step_ready=False)
    project_id, shot_ids = _seed_mixed_four_shot_project(client, factory)
    template = GenerationStrategy(accelerator_id="native20", fl2va_accelerator_id="fl2v-turbo-4step")
    with factory.begin() as db:
        package = build_package(db, db.get(Project, project_id), strategy=template, settings=settings)
        route = package_episodes(db, package.id)[0].manifest["shots"][1]["generation"]
        assert route["mode"] == "Ref2VA"
    response = client.get(f"/api/v1/projects/{project_id}/director/storyboard/shots/{shot_ids[1]}/prompt")
    assert response.status_code == 200
    view = response.json()
    assert view["mode"] == route["mode"]
    assert view["mode_resolution"]["reason_code"] == "FL2VA_NOT_READY_KEEP_REF2VA"
    assert view["strategy_projection"]["effective_strategy"] == route["effective_strategy"]


def test_prompt_preview_and_freeze_remain_available_when_lms_is_missing(studio, monkeypatch):
    client, factory, _root, settings = studio
    _stub_fl2va_ready(monkeypatch, ready=True)
    _stub_lms_ready(monkeypatch)
    project_id, shot_ids = _seed_mixed_four_shot_project(client, factory)
    template = GenerationStrategy(
        accelerator_id="native20", second_pass=SecondPassConfig(enabled=True, recipe_id=LMS_SECOND_PASS_RECIPE),
    )
    with factory.begin() as db:
        build_package(db, db.get(Project, project_id), strategy=template, settings=settings)
    monkeypatch.setattr(
        "shine.strategy.second_pass_blockers",
        lambda *a, **kw: [{"code": "LMS_BACKEND_UNAVAILABLE", "message": "LMS is not installed"}],
    )
    url = f"/api/v1/projects/{project_id}/director/storyboard/shots/{shot_ids[0]}/prompt"
    view = client.get(url).json()
    assert "blocked" not in view
    assert view["prompt"]
    assert view["strategy_projection"]["effective_strategy"]["second_pass"]["enabled"] is True
    saved = client.post(url, headers=LOCAL, json={"prompt": view["prompt"], "mode": view["mode"], "freeze": True})
    assert saved.status_code == 201, saved.text


def test_manual4_effective_strategy_hash_includes_resolved_style_loras(studio, monkeypatch):
    client, _factory, _root, _settings = studio
    _stub_fl2va_ready(monkeypatch, ready=True)
    project_id, shot_ids = _setup_m4_mixed_three_shot_project(client)
    monkeypatch.setattr(
        "shine.manual4.production.service.evaluate_style_lora_selection",
        lambda db, settings, selected, **kw: tuple(StyleLoraSpec(**item) for item in selected),
    )
    hashes = []
    for strength in (0.5, 0.8):
        loras = [{"lora_id": "closeout-style", "lora_name": "style.safetensors", "sha256": "b" * 64,
                  "strength_model": strength, "trigger_word": "cinematic"}]
        response = client.post(
            f"/api/v1/manual4/projects/{project_id}/production/snapshot/preview", headers=LOCAL,
            json={"scope_kind": "shot", "scope_target_ids": [shot_ids[0]], "provider": "mock",
                  "accelerator_id": "native20", "style_loras": loras},
        )
        assert response.status_code == 200, response.text
        effective_hash = response.json()["items"][0]["effective_strategy_sha256"]
        expected = GenerationStrategy(accelerator_id="native20", style_loras=loras).strategy_sha256()
        assert effective_hash == expected
        hashes.append(effective_hash)
    assert hashes[0] != hashes[1]
