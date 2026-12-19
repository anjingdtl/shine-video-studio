"""A later series must continue an earlier one with the earlier take's own tail.

Evidence level
---------------
``OFFLINE_VERIFIED``.  The physical ComfyUI process and the H3 inference are
replaced by a fake renderer that returns synthetic test footage and a synthetic
latent tail.  Every other path is the product's own: the resident Worker's
scheduling entry, the series claim, the batch plan, the source resolution, the
ledger record of each take's tail, the request the continuation freezes, the
preproduction gate and the upload of the held tail to the renderer.

A shot that continues the previous one holds that take's own final latent rows.
Nothing is derived from the previous shot's pixels, so no frame of it is bound
as a picture and no reference slot is reserved for it.

Nothing here may be read as a real H3 result: the bytes the renderer returns
are a test pattern, and the tail it saves is a tensor of the right shape only.
"""

from __future__ import annotations

import hashlib
import shutil
from dataclasses import replace
from uuid import uuid4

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
from tests.test_director_long_form import LOCAL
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


def _chained_studio(client, *, shots: int, continuity_specs=None):
    """A project whose shots form one continuity chain."""
    project_id = create_project(client, "跨批次续接")
    style = freeze_style(client, project_id)
    subject = upload_asset(client, project_id, content=PNG + b"-subject", filename="角色.png")
    approve_lock(client, subject["id"])
    created = []
    for index in range(shots):
        if continuity_specs is not None:
            continuity = continuity_specs[index]
        else:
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


def _confirm_plan(client, studio, *, target_seconds: int) -> None:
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


def _strategy_run(factory, studio, settings, *, batch_limit: int, accelerator_id=None) -> dict:
    """The strategy-bound package frozen from the confirmed plan, and the run dispatched from it.

    A continuation is held by the per-shot compiled graph, which is how a film is shot; a
    registered static graph has no node that keeps a tail and cannot continue a shot.
    """
    from shine.director.package import build_package, confirm_package
    from shine.models import Project
    from shine.production.runner import create_run
    from shine.strategy import DEFAULT_STRATEGY

    with factory.begin() as db:
        project = db.get(Project, studio["project"])
        strategy = DEFAULT_STRATEGY if accelerator_id is None else DEFAULT_STRATEGY.model_copy(
            update={"accelerator_id": accelerator_id},
        )
        package = build_package(
            db, project, settings=settings, strategy=strategy.model_dump(mode="json"),
            policy={"batch_shot_limit": batch_limit, "split_continuity": True},
        )
        confirm_package(db, package, actor="local-user")
        run, _created = create_run(db, package, idempotency_key=uuid4().hex, actor="local-user")
        return {"id": run.id, "package_id": package.id}


def _stub_strategy_blockers(monkeypatch) -> None:
    """The machine's installed weights are not what these tests are about."""
    import shine.strategy as shine_strategy

    # Every caller imports the adjudicator from ``shine.strategy`` inside its own function, so
    # this one attribute is the whole surface.  No other module re-exports it.
    monkeypatch.setattr(shine_strategy, "strategy_blockers", lambda *args, **kwargs: [])


def _renderer_that_keeps_tails(monkeypatch, fake_comfy) -> bytes:
    """Make the fake renderer answer like one whose graphs save each take's tail.

    It lists the node classes of the compiled graph, reports a saved latent next to every video and
    serves that file; the held tail goes to the input root, where ``LoadLatent`` lists files.
    """
    from shine.comfy.client import ComfyUIClient
    from shine.comfy.graph_compiler import compile_ref2va_workflow
    from shine.comfy.latent_tail import TAIL_LATENT_FRAMES
    from shine.strategy import DEFAULT_STRATEGY
    from tests.mv_closeout_support import latent_tail_bytes
    from tests.test_strategy_worker_submission import _compiled_object_info

    tail = latent_tail_bytes()
    graph = compile_ref2va_workflow(
        image_count=1, accelerator_id=DEFAULT_STRATEGY.accelerator_id, low_vram_attention=True,
        tail_latent=True, hold_latent_frames=TAIL_LATENT_FRAMES, render_frames=192,
    ).graph
    fake_comfy.extra_object_info = _compiled_object_info(graph)
    history_of = fake_comfy._history_record

    def history(prompt_id):
        record = history_of(prompt_id)
        if record is None or not record["outputs"]:
            return record
        # A renderer saves a tail only when the graph it was given asks for one.
        graph = record.get("prompt") or {}
        if any(str(node.get("class_type")) == "SaveLatent" for node in graph.values()):
            record["outputs"]["92"] = {"latents": [{
                "filename": "take_00001_.latent", "subfolder": "shine/h3-tail/take", "type": "output",
            }]}
        return record

    monkeypatch.setattr(fake_comfy, "_history_record", history)
    view, upload = ComfyUIClient.view, ComfyUIClient.upload_file
    served: dict[float, bytes] = {}

    def _asked_seconds() -> float | None:
        """The length the graph that was just submitted asked the renderer for."""
        for body in reversed(fake_comfy.submitted_prompts):
            graph = body.get("prompt") or {}
            for node in graph.values():
                inputs = node.get("inputs") or {}
                if node.get("class_type") == "ComfyMathExpression" and "values.a" in inputs:
                    return float(inputs["values.a"])
                if isinstance(inputs.get("duration"), int | float):
                    return float(inputs["duration"])
        return None

    def view_or_tail(self, filename, **kwargs):
        if filename.endswith(".latent"):
            return tail
        # A take that holds the previous one is rendered that much longer, so the renderer
        # answers with the length it was asked for instead of one fixed clip.
        asked = _asked_seconds()
        if asked is None:
            return view(self, filename, **kwargs)
        if asked not in served:
            served[asked] = make_test_video_bytes(duration_s=asked)
        return served[asked]

    def upload_reference(self, filename, content, **kwargs):
        response = upload(self, filename, content, **kwargs)
        return {**response, "subfolder": ""} if filename.endswith(".latent") else response

    monkeypatch.setattr(ComfyUIClient, "view", view_or_tail)
    monkeypatch.setattr(ComfyUIClient, "upload_file", upload_reference)
    return tail


def _bindings_with(client, project_id: str, shot_id: str, *, pictures: int) -> list[dict]:
    """The shot's own bindings followed by ``pictures`` approved reference pictures."""
    bindings = [{key: row[key] for key in ("asset_id", "use_as", "role", "ordinal")}
                for row in client.get(f"/api/v1/shots/{shot_id}/bindings").json()]
    for ordinal in range(1, pictures + 1):
        asset = upload_asset(client, project_id, content=PNG + bytes([ordinal]), filename=f"ref-{ordinal}.png")
        approve_lock(client, asset["id"])
        bindings.append({"asset_id": asset["id"], "use_as": "picture", "ordinal": ordinal})
    return bindings


def _drive(factory, worker, run, *, real, ticks: int, until: str) -> None:
    for _ in range(ticks):
        worker.run_configured_once(factory, None, "worker-continuity", settings=real)
        with factory() as db:
            if db.get(ProductionRun, run["id"]).status == until:
                break


def _assert_holds_the_preceding_take(db, job: Job, source: Job) -> None:
    """``job`` continues ``source`` by holding that take's own tail and binds no picture of it."""
    manifest = job.request.get("reference_manifest") or []
    assert not [ref for ref in manifest if ref.get("role") == "continuity_derivative"]
    hold = job.request["hold_latent"]
    assert hold["source_job_id"] == source.id
    assert hold["sha256"] == source.tail_latent_sha256
    assert hold["frames"] == 39
    artifact = db.get(MediaArtifact, hold["artifact_id"])
    assert artifact.artifact_kind == "continuity" and artifact.is_mock is False
    assert artifact.content_type == "application/x-safetensors"
    assert artifact.provenance["kind"] == "continuity_derivative_v1"
    assert artifact.provenance["mode"] == "latent_tail"
    assert artifact.provenance["source"]["job_id"] == source.id
    assert artifact.provenance["source"]["shot_id"] == source.shot_id


@pytest.mark.parametrize("accelerator_id", ["pdd8", "pika6"])
@pytest.mark.parametrize("batch_limit", [1, 2])
def test_frozen_implicit_pinned_source_requests_its_tail(api, monkeypatch, accelerator_id, batch_limit):
    """A saved pin without an explicit ID already resolves its source in the confirmed plan."""
    from shine.director.models import DirectorPackageVersion
    from shine.director.package import frozen_package_tail_source_ids, frozen_shot_generation_for_package
    from tests.test_director_long_form import _advance

    client, factory, settings = api
    real = replace(settings, render_provider="comfyui")
    _stub_strategy_blockers(monkeypatch)
    studio = _chained_studio(
        client, shots=3,
        continuity_specs=[{"mode": "cut"}, {"mode": "last_frame"}, {"mode": "cut"}],
    )
    first, second, cut = [row["id"] for row in studio["shots"]]
    _confirm_plan(client, studio, target_seconds=18)
    run = _strategy_run(factory, studio, real, batch_limit=batch_limit, accelerator_id=accelerator_id)
    _advance(factory, real, run["id"])
    with factory() as db:
        assert db.get(Shot, second).spec["continuity"].get("previous_shot_id") is None
        package = db.get(DirectorPackageVersion, run["package_id"])
        downstream, _ = frozen_shot_generation_for_package(db, package, second)
        assert downstream["continuity_source_shot_ids"] == [first]
        assert downstream["mode_resolution"]["holds_tail_latent"] is True
        independent, _ = frozen_shot_generation_for_package(db, package, cut)
        assert independent["continuity_source_shot_ids"] == []
        assert independent["mode_resolution"]["holds_tail_latent"] is False
        assert frozen_package_tail_source_ids(db, package) == {first}
        source = db.scalar(select(Job).where(Job.shot_id == first))
        assert source is not None
        assert source.request["strategy"]["accelerator_id"] == accelerator_id
        assert source.request.get("hold_latent") is None
        assert source.request.get("tail_latent") is True


@pytest.fixture
def fake_comfy():
    server = FakeComfyServer().start()
    try:
        yield server
    finally:
        server.stop()


def test_a_continued_shot_takes_one_reference_slot_for_the_shot_it_continues(api, monkeypatch, fake_comfy):
    """Eight references of its own plus the continuation fill the limit exactly."""
    from shine import worker

    client, factory, settings = api
    if not _has_ffmpeg(settings):
        pytest.skip("FFmpeg/FFprobe is not installed")
    real = replace(settings, render_provider="comfyui")
    fake_comfy.output_bytes = make_test_video_bytes(duration_s=6.0)
    tail = _renderer_that_keeps_tails(monkeypatch, fake_comfy)
    _stub_strategy_blockers(monkeypatch)
    studio = _chained_studio(client, shots=2)
    first, second = [row["id"] for row in studio["shots"]]
    saved = client.put(f"/api/v1/shots/{second}/bindings", headers=LOCAL,
                       json={"bindings": _bindings_with(client, studio["project"], second, pictures=7)})
    assert saved.status_code == 200, saved.text
    _confirm_plan(client, studio, target_seconds=12)
    monkeypatch.setattr("shine.worker._managed_recipe", lambda _s: {"renderer": {"instance_id": "i"}})
    renders: list[str] = []
    _install_render_boundary(monkeypatch, fake_comfy, renders)
    run = _strategy_run(factory, studio, real, batch_limit=1)

    readiness = client.get(f"/api/v1/director-packages/{run['package_id']}/readiness").json()
    assert not any(row["code"] == "H3_REFERENCE_LIMIT" for row in readiness["blockers"]), readiness["blockers"]
    _drive(factory, worker, run, real=real, ticks=100, until="COMPLETED")

    assert client.get(f"/api/v1/production-runs/{run['id']}").json()["status"] == "COMPLETED"
    assert len(renders) == 2
    with factory() as db:
        source = db.scalar(select(Job).where(Job.shot_id == first))
        final = db.scalar(select(Job).where(Job.shot_id == second))
        assert final.status == "PASSED"
        # The continuation occupies one slot of the budget but binds no reference of its own.
        assert len(final.request["reference_manifest"]) == 8
        _assert_holds_the_preceding_take(db, final, source)
        # The first take wrote its own tail because the second shot continues from it.
        assert source.tail_latent_sha256 == hashlib.sha256(tail).hexdigest()
        assert (settings.data_dir / source.tail_latent_path).read_bytes() == tail
    assert sum(upload["filename"].startswith("shine_tail_") for upload in fake_comfy.uploads) == 1


@pytest.mark.parametrize("batch_limit", [1, 2])
def test_reference_limit_is_visible_and_the_original_run_can_resume(api, monkeypatch, fake_comfy, batch_limit):
    """Nine own references plus the held continuation exceed the limit, and the run resumes once one goes."""
    from shine import worker
    from shine.comfyops.production_series import mark_series_released

    client, factory, settings = api
    if not _has_ffmpeg(settings):
        pytest.skip("FFmpeg/FFprobe is not installed")
    real = replace(settings, render_provider="comfyui")
    fake_comfy.output_bytes = make_test_video_bytes(duration_s=6.0)
    _renderer_that_keeps_tails(monkeypatch, fake_comfy)
    _stub_strategy_blockers(monkeypatch)
    studio = _chained_studio(client, shots=3)
    first, second = [row["id"] for row in studio["shots"][:2]]
    bindings = _bindings_with(client, studio["project"], second, pictures=8)
    assert len(bindings) == 9
    saved = client.put(f"/api/v1/shots/{second}/bindings", json={"bindings": bindings}, headers=LOCAL)
    assert saved.status_code == 200, saved.text
    _confirm_plan(client, studio, target_seconds=18)

    renders: list[str] = []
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
    # Recreate a run started before the package reserved the continuation's slot: the real request
    # compiler and both worker loops are still in use, only the pre-flight gate is the old one.
    from shine import services

    with monkeypatch.context() as legacy:
        legacy.setattr(services, "validate_shot_reference_capacity", lambda *args, **kwargs: None)
        run = _strategy_run(factory, studio, real, batch_limit=batch_limit)
        url = f"/api/v1/production-runs/{run['id']}"
        _drive(factory, worker, run, real=real, ticks=100, until="NEEDS_REVIEW")
    assert len(renders) == 1
    readiness = client.get(f"/api/v1/director-packages/{run['package_id']}/readiness").json()
    assert not readiness["startable"]
    issue = next(row for row in readiness["blockers"] if row["code"] == "H3_REFERENCE_LIMIT")
    assert issue["shot_id"] == second
    # The continuation occupies one reference slot like any other reference does.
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

    denied = client.post(f"{url}/resume", json={}, headers=LOCAL).json()
    assert denied["status"] == "NEEDS_REVIEW" and denied["blockers"][0] == notice
    assert "10 张参考图" in denied["message"]
    assert client.get(f"{url}/blockers").json()["blockers"][0]["shot_id"] == second
    with factory() as db:
        assert db.get(Shot, second).spec["continuity"]["mode"] == "last_frame"
        assert db.scalar(select(Job.id).where(Job.shot_id == second)) is None

    selection = {"expected_state_version": blocked["state_version"]}
    removed_asset_id = bindings[1]["asset_id"]
    selection["remove_reference"] = {"shot_id": second, "asset_id": removed_asset_id}
    wrong_target = {"remove_reference": {"shot_id": first, "asset_id": removed_asset_id}}
    wrong_type = {"remove_reference": {"shot_id": second, "asset_id": bindings[0]["asset_id"]}}
    assert client.post(f"{url}/resume", json={**selection, **wrong_type}, headers=LOCAL).status_code == 409
    assert len(client.get(f"/api/v1/shots/{second}/bindings").json()) == 9
    wrong_shot = client.post(f"{url}/resume", json={**selection, **wrong_target}, headers=LOCAL)
    assert wrong_shot.status_code == 409
    wrong_version = client.post(f"{url}/resume", json={**selection, "expected_state_version": 0}, headers=LOCAL)
    assert wrong_version.status_code == 409
    resumed = client.post(f"{url}/resume", json=selection, headers=LOCAL)
    assert resumed.status_code == 202, resumed.text
    assert resumed.json()["status"] == "RUNNING"
    assert client.post(f"{url}/resume", json=selection, headers=LOCAL).status_code == 409

    _drive(factory, worker, run, real=real, ticks=100, until="COMPLETED")
    assert client.get(url).json()["status"] == "COMPLETED"
    assert len(renders) == 3
    with factory() as db:
        assert db.get(Job, first_job_id).artifact_id == first_artifact_id
        source = db.get(Job, first_job_id)
        final = db.scalar(select(Job).where(Job.shot_id == second))
        assert final.status == "PASSED"
        manifest = final.request["reference_manifest"]
        # The held tail takes a slot in the budget but is not a reference of its own.
        assert len(manifest) == 8
        assert removed_asset_id not in {ref["asset_id"] for ref in manifest}
        assert removed_asset_id not in db.get(Shot, second).spec["required_asset_ids"]
        assert final.request["shot_spec"]["continuity"]["mode"] == "last_frame"
        _assert_holds_the_preceding_take(db, final, source)


@pytest.mark.parametrize("implicit", [False, True])
def test_a_later_series_binds_the_earlier_series_real_tail(api, monkeypatch, fake_comfy, implicit):
    """Four chained shots, one shot per batch: three of them cross a series."""
    from shine import worker

    client, factory, settings = api
    if not _has_ffmpeg(settings):
        pytest.skip("FFmpeg/FFprobe is not installed")
    real = replace(settings, render_provider="comfyui")
    fake_comfy.output_bytes = make_test_video_bytes(duration_s=6.0)
    tail = _renderer_that_keeps_tails(monkeypatch, fake_comfy)
    _stub_strategy_blockers(monkeypatch)
    continuity_specs = [{"mode": "cut"}] + [{"mode": "last_frame"}] * 3 if implicit else None
    studio = _chained_studio(client, shots=4, continuity_specs=continuity_specs)
    _confirm_plan(client, studio, target_seconds=24)
    run = _strategy_run(factory, studio, real, batch_limit=1)

    monkeypatch.setattr("shine.worker._managed_recipe", lambda _s: {"renderer": {"instance_id": "i"}})
    render_calls: list[str] = []
    _install_render_boundary(monkeypatch, fake_comfy, render_calls)
    _drive(factory, worker, run, real=real, ticks=300, until="COMPLETED")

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
            # A take writes its own tail exactly when a later shot continues from it, and the
            # bytes are the ones the renderer saved.
            if index < len(shot_ids) - 1:
                assert job.request["tail_latent"] is True
                assert job.tail_latent_sha256 == hashlib.sha256(tail).hexdigest()
                assert (settings.data_dir / job.tail_latent_path).read_bytes() == tail
            else:
                # The last shot of the film is continued by nobody: it renders the graph it
                # always rendered.
                assert not job.request.get("tail_latent", False)
                assert job.tail_latent_path is None
                continue
            if index == 0:
                # The first shot of the film continues nothing, so it holds no tail.
                assert not job.request.get("hold_latent")
                continue
            # The held tail is the job that really produced the preceding shot, never an
            # unrelated or a newer take.
            _assert_holds_the_preceding_take(db, job, jobs[shot_ids[index - 1]])

        assert len(derivatives) == 3
        for artifact in derivatives:
            payload = (settings.data_dir / artifact.storage_path).read_bytes()
            assert hashlib.sha256(payload).hexdigest() == artifact.sha256

    # The renderer really received each held tail.
    assert sum(upload["filename"].startswith("shine_tail_") for upload in fake_comfy.uploads) == 3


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
