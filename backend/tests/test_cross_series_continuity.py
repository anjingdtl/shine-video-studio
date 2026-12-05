"""A later series must continue an earlier one with real derived media.

Evidence level
---------------
``OFFLINE_VERIFIED``.  The physical ComfyUI process and the H3 inference are
replaced by a fake renderer that returns synthetic test footage.  Every other
path is the product's own: the resident Worker's scheduling entry, the series
claim, the batch plan, the source resolution, the FFmpeg derivation of the
preceding shot's final frame, the request manifest, the preproduction gate
and the reference upload to the renderer.

Nothing here may be read as a real H3 result: the bytes the renderer returns
are a test pattern, and the derived frame is a frame of that pattern.
"""

from __future__ import annotations

import hashlib
import shutil
from dataclasses import replace

import pytest
from sqlalchemy import select

from shine.models import Job, MediaArtifact, ProductionSeries, Shot
from shine.production.models import ProductionRun, ProductionRunBatch
from tests.conftest import (
    PNG,
    approve_lock,
    create_project,
    create_shot,
    freeze_style,
    make_test_video_bytes,
    register_workflow_profile,
    upload_asset,
)
from tests.fake_http import FakeComfyServer
from tests.test_director_long_form import LOCAL, _confirm_package
from tests.test_director_worker_integration import _install_render_boundary

GRAPH = {
    "1": {
        "class_type": "H3BaseSampler",
        "inputs": {
            "positive_prompt": "",
            "seed": 0,
            "duration": 6.0,
            "reference_subject_1": "",
            "reference_picture_1": "",
        },
    },
    "2": {"class_type": "SaveVideo", "inputs": {"images": ["1", 0]}},
}

PARAM_MAP = {
    "positive_prompt": "1.inputs.positive_prompt",
    "seed": "1.inputs.seed",
    "duration": "1.inputs.duration",
    "reference_subject_1": "1.inputs.reference_subject_1",
    "reference_picture_1": "1.inputs.reference_picture_1",
}


def _has_ffmpeg(settings) -> bool:
    return bool(shutil.which(settings.ffmpeg_path) and shutil.which(settings.ffprobe_path))


def _chained_studio(client, *, shots: int):
    """A project whose shots form one continuity chain."""
    project_id = create_project(client, "跨批次续接")
    style = freeze_style(client, project_id)
    subject = upload_asset(client, project_id, content=PNG + b"-subject", filename="角色.png")
    approve_lock(client, subject["id"])
    created = []
    for index in range(shots):
        continuity = {} if index == 0 else {"mode": "last_frame", "previous_shot_id": created[-1]["id"]}
        created.append(
            create_shot(
                client, project_id, style["id"],
                title=f"镜头{index + 1}",
                beat=f"第{index + 1}个动作",
                asset_ids=[subject["id"]],
                bindings=[{"asset_id": subject["id"], "use_as": "subject",
                           "role": "CHAR_A", "ordinal": 0}],
                continuity=continuity,
            )
        )
    profile = register_workflow_profile(
        client, mode="Ref2VA", graph=GRAPH, parameter_map=PARAM_MAP,
    )
    return {"project": project_id, "style": style, "shots": created,
            "profile": profile, "subject": subject}


def _plan_and_run(client, studio, *, target_seconds: int, batch_limit: int = 1):
    plan = client.post(
        f"/api/v1/projects/{studio['project']}/episode-plans",
        json={"target_seconds": target_seconds, "tolerance_seconds": 0},
        headers=LOCAL,
    )
    assert plan.status_code == 201, plan.text
    confirmed = client.post(
        f"/api/v1/projects/{studio['project']}/episode-plans/{plan.json()['version']}/confirm",
        json={}, headers=LOCAL,
    )
    assert confirmed.status_code == 200, confirmed.text
    package = client.post(
        f"/api/v1/projects/{studio['project']}/director-packages",
        json={
            "workflow_profile_id": studio["profile"]["id"],
            "generation_mode": "Ref2VA",
            "policy": {"batch_shot_limit": batch_limit, "split_continuity": True},
        },
        headers=LOCAL,
    )
    assert package.status_code == 201, package.text
    _confirm_package(client, package.json()["id"])
    response = client.post(f"/api/v1/projects/{studio['project']}/production-runs",
                            json={"package_id": package.json()["id"]}, headers=LOCAL)
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
def fake_comfy():
    server = FakeComfyServer().start()
    try:
        yield server
    finally:
        server.stop()


@pytest.mark.parametrize(("batch_limit", "remove_picture"), [(1, False), (2, False), (1, True)])
def test_last_frame_reference_limit_is_visible_and_the_original_run_can_resume(
    api, monkeypatch, fake_comfy, batch_limit, remove_picture,
):
    from shine import services, worker
    from shine.comfyops.production_series import mark_series_released

    client, factory, settings = api
    if not _has_ffmpeg(settings):
        pytest.skip("FFmpeg/FFprobe is not installed")
    real = replace(settings, render_provider="comfyui")
    fake_comfy.output_bytes = make_test_video_bytes(duration_s=6.0)
    shot_count = 3 if remove_picture else 2
    studio = _chained_studio(client, shots=shot_count)
    first, second = [row["id"] for row in studio["shots"][:2]]
    bindings = client.get(f"/api/v1/shots/{second}/bindings").json()
    bindings = [{key: row[key] for key in ("asset_id", "use_as", "role", "ordinal")} for row in bindings]
    picture_slots = {f"reference_picture_{index}": "" for index in range(1, 9)}
    for ordinal in range(1, 9):
        asset = upload_asset(client, studio["project"], content=PNG + bytes([ordinal]), filename=f"ref-{ordinal}.png")
        approve_lock(client, asset["id"])
        bindings.append({"asset_id": asset["id"], "use_as": "picture", "ordinal": ordinal})
    saved = client.put(f"/api/v1/shots/{second}/bindings", json={"bindings": bindings}, headers=LOCAL)
    assert saved.status_code == 200, saved.text
    studio["profile"] = register_workflow_profile(client, mode="Ref2VA", graph={
        **GRAPH, "1": {**GRAPH["1"], "inputs": {**GRAPH["1"]["inputs"], **picture_slots}},
    }, parameter_map={**PARAM_MAP, **{key: f"1.inputs.{key}" for key in picture_slots}})

    renders = []
    monkeypatch.setattr("shine.worker._managed_recipe", lambda _s: {"renderer": {"instance_id": "i"}})
    _install_render_boundary(monkeypatch, fake_comfy, renders)
    render = worker._run_managed_loop

    def render_and_record_release(session_factory, worker_id, *, series_id=None, **kwargs):
        shots = render(session_factory, worker_id, series_id=series_id, **kwargs)
        # The fake render boundary releases the scheduler lease before returning.
        # Record the corresponding series receipt that production writes on physical release.
        if series_id and shots:
            with session_factory.begin() as db:
                mark_series_released(db, series_id, worker_id)
        return shots

    monkeypatch.setattr(worker, "_run_managed_loop", render_and_record_release)
    # Recreate a run started before the package reserved the preceding frame.
    # The real request compiler and both worker loops are still in use.
    with monkeypatch.context() as legacy:
        legacy.setattr(services, "validate_shot_reference_capacity", lambda *args, **kwargs: None)
        run = _plan_and_run(client, studio, target_seconds=shot_count * 6, batch_limit=batch_limit)
        url = f"/api/v1/production-runs/{run['id']}"
        for _ in range(100):
            worker.run_configured_once(factory, None, "worker-reference-limit", settings=real)
            with factory() as db:
                if db.get(ProductionRun, run["id"]).status == "NEEDS_REVIEW":
                    break
    assert len(renders) == 1
    readiness = client.get(f"/api/v1/director-packages/{run['package_id']}/readiness").json()
    assert not readiness["startable"]
    issue = next(row for row in readiness["blockers"] if row["code"] == "H3_REFERENCE_LIMIT")
    assert issue["shot_id"] == second
    assert issue["details"] == {"family": "image", "actual": 10, "limit": 9, "reserved": 1}

    blocked = client.get(url).json()
    notice, = blocked["blockers"]
    assert notice["shot_id"] == second and notice["shot_position"] == 2
    assert notice["cut_and_resume"] and "末帧" in notice["message"]
    assert blocked["progress"]["passed_shot_count"] == 1
    with factory.begin() as db:
        series = db.scalar(select(ProductionSeries).where(ProductionSeries.failure_code == "H3_REFERENCE_LIMIT"))
        item = next(row for row in series.items if row.shot_id == second)
        assert item.job_id is None and item.status == "BLOCKED" and item.shot_id == second
        original = db.scalar(select(Job).where(Job.shot_id == first))
        first_job_id, first_artifact_id = original.id, original.artifact_id
        # The reported pre-upgrade run still has a PENDING item and the
        # exception was stringified on the series instead of naming the shot.
        item.status, item.failure_code = "PENDING", None
        item.series.failure_code = "SERIES_ITEM_JOB_BLOCKED:{'code': 'H3_REFERENCE_LIMIT'}"

    denied = client.post(f"{url}/resume", json={}, headers=LOCAL).json()
    assert denied["status"] == "NEEDS_REVIEW" and denied["blockers"][0] == notice
    assert "10 张参考图" in denied["message"]
    assert client.get(f"{url}/blockers").json()["blockers"][0]["shot_id"] == second
    with factory() as db:
        assert db.get(Shot, second).spec["continuity"]["mode"] == "last_frame"
        assert db.scalar(select(Job.id).where(Job.shot_id == second)) is None

    selection = {"expected_state_version": blocked["state_version"]}
    removed_asset_id = bindings[1]["asset_id"]
    if remove_picture:
        selection["remove_reference"] = {"shot_id": second, "asset_id": removed_asset_id}
        wrong_target = {"remove_reference": {"shot_id": first, "asset_id": removed_asset_id}}
        wrong_type = {"remove_reference": {"shot_id": second, "asset_id": bindings[0]["asset_id"]}}
        assert client.post(f"{url}/resume", json={**selection, **wrong_type}, headers=LOCAL).status_code == 409
        assert len(client.get(f"/api/v1/shots/{second}/bindings").json()) == 9
    else:
        selection["cut_shot_id"] = second
        wrong_target = {"cut_shot_id": first}
    wrong_shot = client.post(f"{url}/resume", json={**selection, **wrong_target}, headers=LOCAL)
    assert wrong_shot.status_code == 409
    wrong_version = client.post(f"{url}/resume", json={**selection, "expected_state_version": 0}, headers=LOCAL)
    assert wrong_version.status_code == 409
    resumed = client.post(f"{url}/resume", json=selection, headers=LOCAL)
    assert resumed.status_code == 202, resumed.text
    assert resumed.json()["status"] == "RUNNING"
    assert client.post(f"{url}/resume", json=selection, headers=LOCAL).status_code == 409

    for _ in range(100):
        worker.run_configured_once(factory, None, "worker-reference-limit", settings=real)
        with factory() as db:
            if db.get(ProductionRun, run["id"]).status == "COMPLETED":
                break
    assert client.get(url).json()["status"] == "COMPLETED"
    assert len(renders) == shot_count
    with factory() as db:
        assert db.get(Job, first_job_id).artifact_id == first_artifact_id
        final = db.scalar(select(Job).where(Job.shot_id == second))
        assert final.status == "PASSED"
        manifest = final.request["reference_manifest"]
        assert len(manifest) == 9
        assert final.request["shot_spec"]["continuity"]["mode"] == ("last_frame" if remove_picture else "cut")
        if remove_picture:
            assert removed_asset_id not in {ref["asset_id"] for ref in manifest}
            assert removed_asset_id not in db.get(Shot, second).spec["required_asset_ids"]
            derived, = [ref for ref in manifest if ref.get("role") == "continuity_derivative"]
            assert db.get(MediaArtifact, derived["asset_id"]).provenance["source"]["job_id"] == first_job_id


def test_a_later_series_binds_the_earlier_series_real_media(api, monkeypatch, fake_comfy):
    """Four chained shots, one shot per batch: three of them cross a series."""
    from shine import worker

    client, factory, settings = api
    if not _has_ffmpeg(settings):
        pytest.skip("FFmpeg/FFprobe is not installed")
    real = replace(settings, render_provider="comfyui")
    fake_comfy.output_bytes = make_test_video_bytes(duration_s=6.0)

    studio = _chained_studio(client, shots=4)
    run = _plan_and_run(client, studio, target_seconds=24)

    monkeypatch.setattr("shine.worker._managed_recipe", lambda _s: {"renderer": {"instance_id": "i"}})
    render_calls: list[str] = []
    _install_render_boundary(monkeypatch, fake_comfy, render_calls)

    for _ in range(300):
        worker.run_configured_once(factory, None, "worker-continuity", settings=real)
        with factory() as db:
            if db.get(ProductionRun, run["id"]).status == "COMPLETED":
                break

    with factory() as db:
        state = db.get(ProductionRun, run["id"])
        batches = list(db.scalars(
            select(ProductionRunBatch).where(ProductionRunBatch.run_id == run["id"])
            .order_by(ProductionRunBatch.position)
        ).all())
        series = list(db.scalars(
            select(ProductionSeries).where(ProductionSeries.project_id == studio["project"])
        ).all())
        jobs = {job.shot_id: job for job in db.scalars(
            select(Job).where(Job.project_id == studio["project"])
        ).all()}
        derivatives = list(db.scalars(
            select(MediaArtifact).where(
                MediaArtifact.project_id == studio["project"],
                MediaArtifact.artifact_kind == "continuity",
            )
        ).all())

    assert state.status == "COMPLETED", state.status
    assert len(batches) == 4, "the chain must be split into one batch per shot"
    assert len(series) == 4, "every batch owns its own production series"
    assert len(render_calls) == 4, "the renderer was asked for one shot per batch"

    shot_ids = [shot["id"] for shot in studio["shots"]]
    for index, shot_id in enumerate(shot_ids):
        job = jobs[shot_id]
        assert job.status == "PASSED", (shot_id, job.status, job.failure_code)
        manifest = job.request.get("reference_manifest") or []
        refs = [ref for ref in manifest if ref.get("role") == "continuity_derivative"]
        if index == 0:
            assert refs == [], "the first shot of the film continues nothing"
            continue
        assert len(refs) == 1, "a continuation carries exactly one derived reference"
        derived = refs[0]
        assert derived["content_type"] == "image/png"
        # The derived reference points at the job that really produced the
        # preceding shot, never at an unrelated or newer take.
        source_job = jobs[shot_ids[index - 1]]
        artifact = next(a for a in derivatives if a.id == derived["asset_id"])
        assert artifact.provenance["source"]["job_id"] == source_job.id
        assert artifact.provenance["source"]["shot_id"] == shot_ids[index - 1]
        assert artifact.provenance["mode"] == "last_frame"
        assert artifact.is_mock is False
        assert derived["label"] in job.request["compiled_prompt"], (
            "the compiled prompt must name the derived reference"
        )

    # The derived bytes are real decoded frames, not the master's image.
    assert len(derivatives) == 3
    for artifact in derivatives:
        payload = (settings.data_dir / artifact.storage_path).read_bytes()
        assert payload.startswith(b"\x89PNG\r\n\x1a\n"), "the derivative must be a real PNG frame"
        assert hashlib.sha256(payload).hexdigest() == artifact.sha256

    # The renderer really received the derived reference bytes.
    uploaded = {upload["filename"] for upload in fake_comfy.uploads}
    for artifact in derivatives:
        assert f"shine_{artifact.id}.png" in uploaded, (
            "the derived reference was never uploaded to the renderer"
        )


def test_a_continuation_without_a_passed_source_never_renders(api, monkeypatch, fake_comfy):
    """A shot whose source never passed is refused, not silently cut."""
    from shine import worker

    client, factory, settings = api
    if not _has_ffmpeg(settings):
        pytest.skip("FFmpeg/FFprobe is not installed")
    real = replace(settings, render_provider="comfyui")
    fake_comfy.output_bytes = make_test_video_bytes(duration_s=6.0)

    studio = _chained_studio(client, shots=2)
    # The first shot never produced anything, so the second shot has no source.
    response = client.post(
        f"/api/v1/projects/{studio['project']}/production-series",
        json={"shot_ids": [studio["shots"][1]["id"]], "provider": "comfyui",
              "workflow_profile_id": studio["profile"]["id"], "generation_mode": "Ref2VA"},
        headers=LOCAL,
    )
    assert response.status_code == 201, response.text
    series_id = response.json()["id"]

    monkeypatch.setattr("shine.worker._managed_recipe", lambda _s: {"renderer": {"instance_id": "i"}})
    render_calls: list[str] = []
    _install_render_boundary(monkeypatch, fake_comfy, render_calls)

    for _ in range(10):
        worker.run_configured_once(factory, None, "worker-continuity", settings=real)

    with factory() as db:
        series = db.get(ProductionSeries, series_id)
        jobs = list(db.scalars(
            select(Job).where(Job.project_id == studio["project"])
        ).all())
    assert render_calls == [], "the renderer must never be asked for an unsourced shot"
    assert jobs == [], "no job may exist for a shot whose source never passed"
    assert series.status in {"NEEDS_REVIEW", "QUEUED", "RUNNING"}, series.status
    if series.status == "NEEDS_REVIEW":
        assert "SOURCE" in (series.failure_code or ""), series.failure_code
