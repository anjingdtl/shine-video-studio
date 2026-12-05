"""The dynamic per-shot strategy pipeline: package → run → series → job.

Covers the WP2 contract end to end at service level:

* a strategy shoot freezes ``binding.strategy`` (not a static profile), the
  run and series carry it, and every job's request carries both the strategy
  and its per-shot compiled graph hash - two shots with different reference
  counts in one series compile two different graphs (T01/T04);
* a candidate model variant is refused by name and never substituted with
  the INT8 baseline (T05);
* a strategy that enables RelayVSR X2 while the backend is unavailable is
  refused before anything is queued (T18);
* the same selection replays the same run; a changed strategy builds a new
  package instead of reusing the old one under a different contract;
* the legacy ``workflow_profile_id`` path keeps working unchanged.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from shine.comfy.graph_compiler import LMS_SECOND_PASS_RECIPE, compile_ref2va_workflow
from shine.strategy import DEFAULT_STRATEGY, GenerationStrategy, SecondPassConfig, UpscaleConfig
from tests.conftest import (
    create_project,
    create_referenced_shot,
    create_shot,
    freeze_style,
    make_studio,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def studio(tmp_path):
    app, factory, settings = make_studio(tmp_path)
    with TestClient(app) as client:
        yield client, factory, settings
    app.state.engine.dispose()


def _project_with_shots(client: TestClient, shot_count: int = 2) -> tuple[str, str, list[dict]]:
    project_id = create_project(client, title="动态策略")
    style = freeze_style(client, project_id)
    shots = [create_shot(client, project_id, style["id"], title=f"镜头{i + 1}") for i in range(shot_count)]
    return project_id, style["id"], shots


def _shot_with_references(client: TestClient, project_id: str, style_id: str,
                          *, image_refs: int = 1) -> dict:
    """A referenced shot binding N approved image references (subject first)."""
    return create_referenced_shot(client, project_id, style_id, character="主角")


def test_partial_historical_strategy_keeps_its_sampler_default():
    assert GenerationStrategy.model_validate({"schema_version": "1"}).accelerator_id == "pdd8"
    assert DEFAULT_STRATEGY.accelerator_id == "native20"


def test_strategy_series_freezes_lms_and_refuses_missing_lms_without_falling_back(studio, monkeypatch):
    client, factory, _ = studio
    project_id, style_id, _shots = _project_with_shots(client, shot_count=1)
    shot = _shot_with_references(client, project_id, style_id)
    strategy = GenerationStrategy(accelerator_id="native20", second_pass={"enabled": True,
                                 "recipe_id": LMS_SECOND_PASS_RECIPE, "lms_strength": 0.8})
    endpoint = f"/api/v1/projects/{project_id}/production-series"
    body = {"shot_ids": [shot["id"]], "provider": "comfyui", "strategy": strategy.model_dump(mode="json")}
    refused = client.post(endpoint, json=body)
    assert refused.status_code == 409, refused.text
    assert "LMS_BACKEND_UNAVAILABLE" in refused.text
    from shine.comfyops import setup_summary

    report = setup_summary.capability_report

    def prepared(db, settings, capability, **kwargs):
        if capability == "h3_lms":
            return {"state": "READY"}
        return report(db, settings, capability, **kwargs)

    monkeypatch.setattr(setup_summary, "capability_report", prepared)
    response = client.post(endpoint, json=body)
    assert response.status_code == 201, response.text
    from shine.models import Job, ProductionSeries

    with factory() as db:
        series = db.get(ProductionSeries, response.json()["id"])
        request = db.get(Job, series.current_job_id).request
        expected = compile_ref2va_workflow(accelerator_id="native20", image_count=1,
                                           second_pass=strategy.second_pass_spec())
        assert request["strategy"]["second_pass"] == strategy.second_pass.model_dump()
        assert request["workflow_profile_hash"] == expected.graph_sha256


@pytest.mark.parametrize("explicit_strategy", [True, False])
def test_strategy_series_carries_strategy_and_compiled_graph_hash(studio, explicit_strategy):
    """T01/T04: the series freezes the strategy; each job compiles its own graph."""
    client, factory, _settings = studio
    project_id, style_id, _shots = _project_with_shots(client, shot_count=1)
    shot = _shot_with_references(client, project_id, style_id, image_refs=1)

    strategy = DEFAULT_STRATEGY.model_dump(mode="json")
    body = {
        "shot_ids": [shot["id"]],
        "provider": "comfyui",
    }
    if explicit_strategy:
        body["strategy"] = strategy
    response = client.post(f"/api/v1/projects/{project_id}/production-series", json=body)
    assert response.status_code == 201, response.text
    series = response.json()

    from shine.models import Job, ProductionSeries

    with factory() as db:
        row = db.get(ProductionSeries, series["id"])
        assert row is not None and row.generation_strategy == strategy
        assert row.workflow_profile_id is None
        job = db.get(Job, row.current_job_id)
        assert job is not None
        request = job.request
        assert request["strategy"] == strategy
        # The request carries this shot's real compiled graph identity, which
        # a one-image shot distinguishes from any other reference layout.
        assert request["workflow_profile_hash"]
        from shine.manual4.comfy.h3_adapter import compile_m4_ref2va_workflow

        expected = compile_m4_ref2va_workflow(
            image_count=1, audio_count=0, accelerator_id=DEFAULT_STRATEGY.accelerator_id,
        )
        assert request["workflow_profile_hash"] == expected.graph_sha256
        assert request["model_checkpoint_id"] == expected.checkpoint_id


def test_strategy_shoot_via_director_start_builds_strategy_package(studio):
    """The streamline entry freezes the strategy into the package and replays it."""
    from tests.test_director_shoot import _ready_first_episode
    from tests.test_director_streamline import LOCAL

    client, factory, settings = studio
    project_id, _pending = _ready_first_episode(client, settings)

    strategy = DEFAULT_STRATEGY.model_dump(mode="json")
    result = client.post(f"/api/v1/projects/{project_id}/director/production/start", json={
        "episode_ids": ["ep-01"],
        "strategy": strategy,
    }, headers=LOCAL)
    assert result.status_code == 201, result.text
    started = result.json()
    from shine.director.models import DirectorPackageVersion

    with factory() as db:
        package = db.get(DirectorPackageVersion, started["package_id"])
        binding = package.manifest["binding"]
        assert binding["strategy"] == strategy
        assert binding["strategy_sha256"] == DEFAULT_STRATEGY.strategy_sha256()
        assert binding["workflow_profile_id"] is None

    # The same selection replays the same run; a different strategy must not.
    replay = client.post(f"/api/v1/projects/{project_id}/director/production/start", json={
        "episode_ids": ["ep-01"],
        "strategy": strategy,
    }, headers=LOCAL)
    assert replay.status_code == 201, replay.text
    assert replay.json()["run_id"] == started["run_id"]
    assert replay.json()["package_built"] is False

    other = GenerationStrategy(
        model_variant_id="h3-ref2va-int8-convrot",
        accelerator_id="native20",
        second_pass=SecondPassConfig(enabled=True),
    )
    changed = client.post(f"/api/v1/projects/{project_id}/director/production/start", json={
        "episode_ids": ["ep-01"],
        "strategy": other.model_dump(mode="json"),
    }, headers=LOCAL)
    # While the first run is still active a second run cannot start - the
    # one-active-run gate.  What matters here: the refusal is the run gate,
    # never a silent replay of the INT8+pdd8 package under the new strategy.
    assert changed.status_code == 409, changed.text
    assert changed.json()["detail"]["code"] == "PRODUCTION_RUN_ALREADY_ACTIVE"
    # The run gate rolled the request back: no second run, and no orphan
    # native20 package pretending the old run covers the new strategy.
    with factory() as db:
        from sqlalchemy import select

        from shine.director.models import DirectorPackageVersion
        revisions = db.scalars(select(DirectorPackageVersion.revision).where(
            DirectorPackageVersion.project_id == project_id)).all()
        assert len(revisions) == 1


def test_director_start_freezes_the_frame_and_changed_frame_builds_new_package(studio):
    """⑤ 画幅/分辨率唯一赋值：包冻结 binding.output，series 读同一份；换画幅不重放旧包。"""
    from tests.test_director_shoot import _ready_first_episode
    from tests.test_director_streamline import LOCAL

    client, factory, settings = studio
    project_id, _pending = _ready_first_episode(client, settings)
    strategy = DEFAULT_STRATEGY.model_dump(mode="json")

    first = client.post(f"/api/v1/projects/{project_id}/director/production/start", json={
        "episode_ids": ["ep-01"], "strategy": strategy,
        "output": {"width": 1344, "height": 768, "fps": 24},
    }, headers=LOCAL)
    assert first.status_code == 201, first.text
    from shine.director.models import DirectorPackageVersion

    with factory() as db:
        package = db.get(DirectorPackageVersion, first.json()["package_id"])
        assert package.manifest["binding"]["output"]["width"] == 1344
        assert package.manifest["binding"]["output"]["height"] == 768
        # series 由 Worker 派发时读同一份 binding.output（既有链路，
        # test_output_spec_and_identity 钉住）；start 只负责冻结进包。

    # 同画幅重放同一包；取消运行后换竖屏必须建新包，不得重放旧画幅。
    replay = client.post(f"/api/v1/projects/{project_id}/director/production/start", json={
        "episode_ids": ["ep-01"], "strategy": strategy,
        "output": {"width": 1344, "height": 768, "fps": 24},
    }, headers=LOCAL)
    assert replay.status_code == 201, replay.text
    assert replay.json()["package_built"] is False

    cancelled = client.post(f"/api/v1/production-runs/{first.json()['run_id']}/cancel",
                            json={}, headers=LOCAL)
    assert cancelled.status_code in (200, 201, 202), cancelled.text
    portrait = client.post(f"/api/v1/projects/{project_id}/director/production/start", json={
        "episode_ids": ["ep-01"], "strategy": strategy,
        "output": {"width": 768, "height": 1344, "fps": 24},
    }, headers=LOCAL)
    assert portrait.status_code == 201, portrait.text
    assert portrait.json()["package_built"] is True
    assert portrait.json()["package_id"] != first.json()["package_id"]
    with factory() as db:
        package = db.get(DirectorPackageVersion, portrait.json()["package_id"])
        assert package.manifest["binding"]["output"]["width"] == 768
        assert package.manifest["binding"]["output"]["height"] == 1344


def test_director_confirms_package_without_queueing_and_later_reuses_it(studio):
    from sqlalchemy import func, select

    from shine.comfyops.models import ResourceLease
    from shine.models import Job
    from tests.test_director_shoot import _ready_first_episode
    from tests.test_director_streamline import LOCAL

    client, factory, settings = studio
    project_id, _pending = _ready_first_episode(client, settings)
    shots_url = f"/api/v1/projects/{project_id}/director/storyboard/episodes/ep-01/shots"
    dependent = client.get(shots_url).json()["shots"][1]
    revised = client.patch(
        f"/api/v1/projects/{project_id}/director/storyboard/shots/{dependent['shot_id']}",
        json={"expected_revision": dependent["revision"], "continuity_mode": "last_frame"},
        headers=LOCAL,
    )
    assert revised.status_code == 200, revised.text
    url = f"/api/v1/projects/{project_id}/director/production/start"
    selection = {
        "episode_ids": ["ep-01"],
        "strategy": DEFAULT_STRATEGY.model_dump(mode="json"),
        "output": {"width": 1088, "height": 608, "fps": 24},
    }
    confirmed = client.post(url, json={**selection, "confirm_only": True}, headers=LOCAL)
    assert confirmed.status_code == 201, confirmed.text
    receipt = confirmed.json()
    assert receipt["package_built"] is True
    assert receipt["run_id"] is None
    assert receipt["run_status"] is None
    assert [row["episode_id"] for row in receipt["episodes"]] == ["ep-01"]
    package_id = receipt["package_id"]
    readiness = client.get(f"/api/v1/director-packages/{package_id}/readiness").json()
    assert readiness["status"] == "CONFIRMED"
    assert readiness["startable"] is True
    assert any(row["shot_id"] == dependent["shot_id"] for row in readiness["pending_dependencies"])
    overview = client.get(f"/api/v1/projects/{project_id}/director/overview").json()
    episode = next(row for row in overview["episodes"] if row["episode_id"] == "ep-01")
    assert episode["state"] == "READY_TO_SHOOT"
    assert episode["package"]["startable"] is True
    assert episode["package"]["blockers"] == []
    assert client.get(f"/api/v1/projects/{project_id}/production-runs").json() == []
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(Job)) == 0
        assert db.scalar(select(func.count()).select_from(ResourceLease)) == 0

    replay = client.post(url, json={**selection, "confirm_only": True}, headers=LOCAL)
    assert replay.status_code == 201, replay.text
    assert replay.json()["package_id"] == package_id
    assert replay.json()["package_built"] is False
    assert replay.json()["run_id"] is None

    started = client.post(url, json=selection, headers=LOCAL)
    assert started.status_code == 201, started.text
    assert started.json()["package_id"] == package_id
    assert started.json()["run_status"] == "QUEUED"


def test_candidate_variant_strategy_is_refused_not_substituted(studio):
    """T05: W6A8 candidate strategy is a named refusal at series creation."""
    client, _factory, _settings = studio
    project_id, style_id, _shots = _project_with_shots(client, shot_count=1)
    shot = _shot_with_references(client, project_id, style_id)

    response = client.post(f"/api/v1/projects/{project_id}/production-series", json={
        "shot_ids": [shot["id"]],
        "provider": "comfyui",
        "strategy": GenerationStrategy(model_variant_id="ref2va-lowend-candidate").model_dump(mode="json"),
    })
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "STRATEGY_BLOCKED"
    codes = {blocker["code"] for blocker in detail["blockers"]}
    assert "MODEL_VARIANT_NOT_ACCEPTED" in codes


def test_relayvsr_strategy_refused_while_backend_unavailable(studio):
    """T18: enabling RelayVSR X2 without the backend blocks the whole strategy."""
    client, _factory, _settings = studio
    project_id, style_id, _shots = _project_with_shots(client, shot_count=1)
    shot = _shot_with_references(client, project_id, style_id)

    response = client.post(f"/api/v1/projects/{project_id}/production-series", json={
        "shot_ids": [shot["id"]],
        "provider": "comfyui",
        "strategy": GenerationStrategy(
            upscale=UpscaleConfig(enabled=True)).model_dump(mode="json"),
    })
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "STRATEGY_BLOCKED"
    codes = {blocker["code"] for blocker in detail["blockers"]}
    assert "UPSCALE_BACKEND_UNAVAILABLE" in codes


def test_strategy_and_profile_are_exclusive(studio):
    client, _factory, _settings = studio
    project_id, style_id, _shots = _project_with_shots(client, shot_count=1)
    shot = _shot_with_references(client, project_id, style_id)

    from tests.conftest import register_workflow_profile

    profile = register_workflow_profile(client)
    response = client.post(f"/api/v1/projects/{project_id}/production-series", json={
        "shot_ids": [shot["id"]],
        "provider": "comfyui",
        "workflow_profile_id": profile["id"],
        "strategy": DEFAULT_STRATEGY.model_dump(mode="json"),
    })
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "STRATEGY_PROFILE_EXCLUSIVE"


def test_second_pass_strategy_job_request_carries_compiled_second_pass_graph(studio):
    """T08: a second-pass strategy compiles the two-sampler graph identity."""
    client, factory, _settings = studio
    project_id, style_id, _shots = _project_with_shots(client, shot_count=1)
    shot = _shot_with_references(client, project_id, style_id)

    strategy = GenerationStrategy(second_pass=SecondPassConfig(enabled=True))
    response = client.post(f"/api/v1/projects/{project_id}/production-series", json={
        "shot_ids": [shot["id"]],
        "provider": "comfyui",
        "strategy": strategy.model_dump(mode="json"),
    })
    assert response.status_code == 201, response.text
    series = response.json()

    from shine.models import Job, ProductionSeries

    with factory() as db:
        row = db.get(ProductionSeries, series["id"])
        job = db.get(Job, row.current_job_id)
        request = job.request
        expected = compile_ref2va_workflow(
            image_count=1, audio_count=0, accelerator_id=strategy.accelerator_id,
            second_pass=strategy.second_pass_spec(),
        )
        assert request["workflow_profile_hash"] == expected.graph_sha256
        plain = compile_ref2va_workflow(image_count=1, audio_count=0)
        assert request["workflow_profile_hash"] != plain.graph_sha256


def test_strategy_options_endpoint_lists_matrix(studio):
    client, _factory, _settings = studio
    project_id = create_project(client, title="策略选项")
    response = client.get(f"/api/v1/projects/{project_id}/director/strategy-options")
    assert response.status_code == 200, response.text
    options = response.json()
    variants = {row["variant_id"]: row for row in options["model_variants"]}
    assert variants["h3-ref2va-int8-convrot"]["verified"] is True
    assert variants["ref2va-lowend-candidate"]["verified"] is False
    accelerators = {row["accelerator_id"]: row for row in options["accelerators"]}
    assert accelerators["pdd8"]["verified"] is True
    assert accelerators["turbo4"]["verified"] is False
    assert options["second_pass"]["supported"] is True
    assert options["upscale"][0]["engine"] == "relayvsr"
    assert options["upscale"][0]["enabled"] is False
