"""Regression tests for Manual4 & platform UX fixes round (issues 1-7)."""

from __future__ import annotations

import io
from contextlib import contextmanager
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from shine.asset_center import execution
from shine.asset_center.models import (
    LibraryAsset,
    LibraryMedia,
    LibraryRenderTask,
    LibraryRights,
    LibraryTaskAttempt,
    LibraryVersion,
)
from shine.comfyops.models import AssetRequirement, CandidateAsset, PreProductionPlan
from shine.config import Settings
from shine.db import Base, make_engine, make_session_factory
from shine.foundation.director_styles import compose_material_image_prompt
from shine.main import create_app
from shine.manual4.storyboard.parser import (
    detect_duplicate_material_candidates,
    unify_storyboard_entity_variants,
)
from shine.materialprep.models import (
    MaterialImageAttempt,
    MaterialItem,
    MaterialRun,
)
from shine.models import (
    Job,
    JobAttempt,
    Project,
    Shot,
    StyleVersion,
    utcnow,
)

pytestmark = pytest.mark.integration

HEADERS = {"x-shine-local-action": "1"}


def _png_bytes(color=(40, 120, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color).save(buf, format="PNG")
    return buf.getvalue()


def _make_client(tmp_path) -> tuple[TestClient, object]:
    db_path = tmp_path / "shine.db"
    database_url = f"sqlite:///{db_path.as_posix()}"
    engine = make_engine(database_url)
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)
    settings = Settings(data_dir=tmp_path, database_url=database_url, node_pack_gate="diagnose")
    app = create_app(settings=settings, database_url=database_url, asset_root=tmp_path)
    app.state.engine.dispose()
    app.state.engine = engine
    app.state.session_factory = factory
    return TestClient(app), app


def _create_m4_project(client: TestClient, title: str = "四阶修复回归") -> str:
    res = client.post(
        "/api/v1/platform/manual4-projects",
        headers=HEADERS,
        json={"title": title, "max_shot_seconds": 15.0},
    )
    assert res.status_code == 201, res.text
    return res.json()["id"]


@pytest.mark.parametrize(
    ("family", "expected_steps", "interrupted"),
    [("character", 3, False), ("scene", 4, False), ("scene", 4, True)],
)
def test_manual4_multiview_worker_submits_each_step_and_imports_the_composite(
    tmp_path, monkeypatch, family, expected_steps, interrupted,
):
    from tests.conftest import make_studio
    from tests.test_character_sheet import _fake_object_info, _install_multiple_angles_lora

    app, factory, settings = make_studio(tmp_path)
    client = TestClient(app)
    lora = _install_multiple_angles_lora(factory, settings, tmp_path)
    monkeypatch.setattr("shine.asset_center.character_sheet.MULTIPLE_ANGLES_LORA_SHA256", lora.sha256)
    monkeypatch.setattr("shine.asset_center.scene_sheet.MULTIPLE_ANGLES_LORA_SHA256", lora.sha256)
    monkeypatch.setenv("SHINE_ENABLE_LOCAL_EXECUTION", "1")
    monkeypatch.setattr("shine.foundation.materials.check_capability", lambda *a, **kw: {"status": "ready"})
    monkeypatch.setattr(execution, "_POLL_INTERVAL_S", 0)
    monkeypatch.setattr(execution.image_execution, "_renderer_gone", lambda *a: False)
    monkeypatch.setattr(
        execution.image_execution, "_ensure_renderer",
        lambda *a: {"renderer_owned": True, "renderer_instance_id": "sheet-renderer"},
    )
    object_info = _fake_object_info(lora.filename)
    monkeypatch.setattr(
        execution.image_execution, "resolve_runtime",
        lambda *a, **kw: {
            "base_url": settings.comfyui_base_url, "fingerprint": "sheet-runtime",
            "config": {}, "object_info": object_info,
        },
    )
    monkeypatch.setattr(
        execution.image_execution, "_build_graph",
        lambda _config, prompt, *, seed, width, height: {
            "474": {"class_type": "TextEncodeQwenImage21", "inputs": {
                "prompt": prompt.prompt, "negative_prompt": prompt.negative_prompt,
                "fixture_width": width, "fixture_height": height,
            }},
        },
    )
    lease_events = []
    submitted = []

    @contextmanager
    def resource_slot(*_a, **_kw):
        lease_events.append("acquired")
        yield "sheet-lease"
        lease_events.append("released")

    class FakeComfyClient:
        def __init__(self, base_url, **_kwargs):
            self.base_url = base_url

        def upload_image(self, filename, _content, **_kwargs):
            return {"name": filename}

        def queue_prompt(self, graph, *, extra_data):
            with factory() as db:
                attempt = db.get(LibraryTaskAttempt, extra_data["shine_attempt"])
                assert attempt.status == "SUBMIT_INTENT"
                assert attempt.payload["graph_sha256"] == execution.graph_hash(graph)
                assert db.get(LibraryRenderTask, attempt.task_id).external_prompt_id is None
                size = (attempt.payload["width"], attempt.payload["height"])
                submitted.append(size)
            return {"prompt_id": f"step-{len(submitted)}"}

        def history(self, prompt_id):
            return {prompt_id: {
                "status": {"status_str": "success", "completed": True},
                "outputs": {"461": {"images": [{"filename": f"{prompt_id}.png", "type": "output"}]}},
            }}

        def view(self, filename, **_kwargs):
            idx = int(filename.removeprefix("step-").removesuffix(".png"))
            if interrupted and idx == 2:
                raise RuntimeError("renderer result unavailable after ACK")
            buf = io.BytesIO()
            Image.new("RGB", submitted[idx - 1], (idx, 100, 150)).save(buf, format="PNG")
            return buf.getvalue()

    monkeypatch.setattr(execution, "ComfyUIClient", FakeComfyClient)
    monkeypatch.setattr(execution, "resource_slot", resource_slot)
    monkeypatch.setattr(
        "shine.quality.technical._full_decode_check",
        lambda *_a: SimpleNamespace(status="pass", model_dump=lambda: {"status": "pass"}),
    )

    pid = _create_m4_project(client)
    prefix = f"/api/v1/manual4/projects/{pid}"
    label = "人物" if family == "character" else "场景"
    imported = client.post(
        f"{prefix}/storyboard/import", headers=HEADERS,
        data={"text": f"第1集：雨夜\n第1镜（5s）：微光照亮石桥。\n{label}：石桥", "filename": "plan.txt"},
    )
    assert imported.status_code == 201, imported.text
    confirmed = client.post(f"{prefix}/storyboard/confirm", headers=HEADERS, json={})
    assert confirmed.status_code == 200, confirmed.text
    req = client.get(f"{prefix}/materials/requirements").json()["requirements"][0]
    queued = client.post(
        f"{prefix}/materials/{req['id']}/select-or-generate", headers=HEADERS,
        json={"mode": "generate", f"{family}_sheet_mode": True, "width": 512, "height": 512},
    )
    assert queued.status_code == 200, queued.text
    task_id = queued.json()["task_id"]
    if family == "scene":
        in_use = client.delete(f"/api/v1/loras/{lora.id}", headers=HEADERS)
        assert in_use.status_code == 409, in_use.text
        assert in_use.json()["detail"]["code"] == "LORA_IN_USE"

    execution.run_one_pending_job(factory, settings, "m4-shared-worker")

    assert lease_events == ["acquired", "released"]
    if interrupted:
        with factory() as db:
            task = db.get(LibraryRenderTask, task_id)
            assert task.status == "UNKNOWN"
            assert task.external_prompt_id == "step-2"
        renderer = FakeComfyClient(settings.comfyui_base_url)
        result = execution.reconcile_completed_history(
            factory, settings, task_id, "step-2", renderer.history("step-2")["step-2"], renderer, "step 2",
        )
        assert result["reconciliation"] == "SCENE_SHEET_STEP_RECONCILED_INCOMPLETE"
        assert execution.run_one_pending_job(factory, settings, "m4-shared-worker") == 0
        with factory() as db:
            assert db.get(LibraryRenderTask, task_id).result_version_id is None
        assert len(submitted) == 2
        return

    with factory() as db:
        task = db.get(LibraryRenderTask, task_id)
        assert task.status == "CANDIDATE_READY", task.error_code
        attempts = db.scalars(
            select(LibraryTaskAttempt).where(LibraryTaskAttempt.task_id == task_id)
            .order_by(LibraryTaskAttempt.attempt_no)
        ).all()
        assert len(attempts) == len(submitted) == expected_steps
        assert all(attempt.submit_stage == "STEP_HARVESTED" for attempt in attempts)
        assert [attempt.payload["template_commit"] for attempt in attempts] == [
            execution.qwen_workflow.TEMPLATE_COMMIT, *([execution.QWEN_EDIT_COMMIT] * (expected_steps - 1)),
        ]
    state = client.get(f"{prefix}/materials/requirements").json()
    candidate = next(asset for asset in state["assets"] if asset["requirement_id"] == req["id"])
    assert candidate["sheet_mode"] == f"{family}_sheet"
    assert candidate["status"] == "candidate"
    assert candidate["elapsed_seconds"] >= 0
    assert len(candidate["provenance"][f"{family}_sheet"]["steps"]) == expected_steps


def test_issue1_and_issue3_shot_deletion_prunes_ambiguities_and_dedups_prose_variants(tmp_path):
    # Issue 3a: prose/placeholder variants collapse cleanly, while short distinct costume variants stay distinct
    episodes = [
        {
            "episode_no": 1,
            "episode_code": "ep01",
            "title": "雨夜",
            "shots": [
                {
                    "shot_no": 1,
                    "shot_code": "ep01-s01",
                    "requested_assets": [
                        {
                            "family": "character",
                            "name": "<Subject 1>",
                            "variant": (
                                "plain linen dress, black hair in a low bun, "
                                "holding a folded oil-paper umbrella"
                            ),
                        },
                        {"family": "prop", "name": "oil-paper umbrella", "variant": "folded"},
                        {"family": "character", "name": "苏瑶", "variant": "冲锋衣"},
                    ],
                },
                {
                    "shot_no": 2,
                    "shot_code": "ep01-s02",
                    "requested_assets": [
                        {
                            "family": "character",
                            "name": "<Subject 1>",
                            "variant": (
                                "young woman; plain linen dress; black hair in a low bun; "
                                "holding an open umbrella"
                            ),
                        },
                        {"family": "prop", "name": "oil-paper umbrella", "variant": "open"},
                        {"family": "character", "name": "苏瑶", "variant": "探险装"},
                    ],
                },
            ],
        }
    ]
    unified = unify_storyboard_entity_variants(episodes)
    assert ("character", "<subject 1>") in unified
    assert ("prop", "oil-paper umbrella") in unified
    assert episodes[0]["shots"][0]["requested_assets"][0] == {
        "family": "character",
        "name": "<Subject 1>",
        "variant": "",
    }
    assert episodes[0]["shots"][1]["requested_assets"][0] == {
        "family": "character",
        "name": "<Subject 1>",
        "variant": "",
    }
    # Genuine short character costume variants remain distinct for Stage 1 human review
    assert episodes[0]["shots"][0]["requested_assets"][2]["variant"] == "冲锋衣"
    assert episodes[0]["shots"][1]["requested_assets"][2]["variant"] == "探险装"

    # Issue 3b: suspected duplicate candidates are flagged for Stage 1 review
    dup_notes = detect_duplicate_material_candidates(episodes)
    assert any(
        n["code"] == "M4_AMBIGUITY_DUPLICATE_MATERIAL_CANDIDATES" and "苏瑶" in n["message"]
        for n in dup_notes
    )

    # Issue 1: deleting an extra bad shot via draft PUT prunes its stale ambiguities and allows confirm
    client, _ = _make_client(tmp_path)
    pid = _create_m4_project(client)
    bad_payload = {
        "episodes": [
            {
                "episode_no": 1,
                "episode_code": "ep01",
                "title": "第 1 集",
                "target_total_seconds": None,
                "shots": [
                    {
                        "episode_code": "ep01",
                        "shot_no": 1,
                        "shot_code": "ep01-s01",
                        "target_seconds": 5,
                        "summary": "有效镜头",
                        "dialogue": [],
                        "requested_assets": [{"family": "character", "name": "林晚", "variant": ""}],
                    },
                    {
                        "episode_code": "ep01",
                        "shot_no": 1,
                        "shot_code": "ep01-s01-dup",
                        "target_seconds": None,
                        "summary": "解析错的多余镜头",
                        "dialogue": [],
                        "requested_assets": [],
                    },
                ],
            }
        ],
        "ambiguities": [
            {
                "code": "M4_AMBIGUITY_MISSING_DURATION",
                "shot_code": "ep01-s01-dup",
                "message": "缺少时长",
            }
        ],
        "extractor": "manual",
    }
    save1 = client.put(
        f"/api/v1/manual4/projects/{pid}/storyboard/draft",
        headers=HEADERS,
        json={"payload": bad_payload},
    )
    assert save1.status_code == 200
    assert any(a["shot_code"] == "ep01-s01-dup" for a in save1.json()["draft"]["payload"]["ambiguities"])

    # User deletes the bad shot
    bad_payload["episodes"][0]["shots"] = [bad_payload["episodes"][0]["shots"][0]]
    save2 = client.put(
        f"/api/v1/manual4/projects/{pid}/storyboard/draft",
        headers=HEADERS,
        json={"payload": bad_payload, "expected_revision": save1.json()["draft"]["revision"]},
    )
    assert save2.status_code == 200
    assert not any(a.get("shot_code") == "ep01-s01-dup" for a in save2.json()["draft"]["payload"]["ambiguities"])
    conf = client.post(
        f"/api/v1/manual4/projects/{pid}/storyboard/confirm",
        headers=HEADERS,
        json={"expected_revision": save2.json()["draft"]["revision"]},
    )
    assert conf.status_code == 200, conf.text


def test_reviewed_material_variants_survive_freeze_and_stage_reads(tmp_path):
    client, _ = _make_client(tmp_path)
    prefix = f"/api/v1/manual4/projects/{_create_m4_project(client)}"
    assets = [
        {"family": "prop", "name": "油纸伞", "variant": variant}
        for variant in ("展开", "折叠")
    ]
    shots = [
        {"shot_no": idx, "target_seconds": 5, "requested_assets": [asset]}
        for idx, asset in enumerate(assets, 1)
    ]
    saved = client.put(
        f"{prefix}/storyboard/draft", headers=HEADERS,
        json={"payload": {"episodes": [{"episode_no": 1, "shots": shots}]}},
    )
    assert saved.status_code == 200, saved.text
    draft = saved.json()["draft"]
    candidate_group, = draft["payload"]["ambiguities"]
    assert candidate_group["materials"] == assets
    assert candidate_group["same_base"] is True

    confirmed = client.post(
        f"{prefix}/storyboard/confirm", headers=HEADERS,
        json={"expected_revision": draft["revision"]},
    )
    assert confirmed.status_code == 200, confirmed.text
    for path in ("production/state", "materials/requirements"):
        assert client.get(f"{prefix}/{path}").status_code == 200
    materials = client.get(f"{prefix}/materials/requirements").json()["requirements"]
    assert {row["variant_name"] for row in materials} == {"展开", "折叠"}
    confirmed_shots = client.get(f"{prefix}/storyboard/draft").json()["confirmed_shots"]
    assert [shot["requested_assets"] for shot in confirmed_shots] == [[asset] for asset in assets]


def test_issue2_film_type_with_and_without_director_style(tmp_path):
    client, _ = _make_client(tmp_path)
    pid = _create_m4_project(client)

    # Neutral director style + animation film_type
    res = client.put(
        f"/api/v1/manual4/projects/{pid}/director-style",
        headers=HEADERS,
        json={"profile_id": None, "strength": "balanced", "film_type": "animation"},
    )
    assert res.status_code == 200, res.text
    ds = res.json()["director_style"]
    assert ds is not None
    assert ds["profile_id"] == ""
    assert ds["film_type"] == "animation"

    # Prompt composer injects animation film type even when neutral
    composed = compose_material_image_prompt(
        "character",
        subject="林晚",
        binding={
            "schema_version": "director-style-neutral-film-type/1",
            "profile_id": "",
            "style_bible_snapshot": {"film_type": "animation"},
        },
    )
    prompt_lower = composed["prompt"].lower()
    assert "2d" in prompt_lower or "animation" in prompt_lower or "anime" in prompt_lower

    # Switch to live_action with a concrete director style
    styles = client.get("/api/v1/manual4/director-styles").json()
    assert styles
    res2 = client.put(
        f"/api/v1/manual4/projects/{pid}/director-style",
        headers=HEADERS,
        json={"profile_id": styles[0]["id"], "strength": "strong", "film_type": "live_action"},
    )
    assert res2.status_code == 200, res2.text
    assert res2.json()["director_style"]["film_type"] == "live_action"
    assert res2.json()["director_style"]["profile_id"] == styles[0]["id"]


def test_issue4_issue6_and_issue7_multiview_stage3_bindings_and_elapsed_time(tmp_path):
    client, app = _make_client(tmp_path)
    pid = _create_m4_project(client)

    # Inject mock image provider with explicit elapsed_seconds
    def fake_provider(**kwargs):
        return {"bytes": _png_bytes(), "is_mock": True, "provider": "unit-mock", "elapsed_seconds": 42}

    app.state.m4_image_provider = fake_provider

    payload = {
        "episodes": [
            {
                "episode_no": 1,
                "episode_code": "ep01",
                "title": "第 1 集",
                "shots": [
                    {
                        "episode_code": "ep01",
                        "shot_no": 1,
                        "shot_code": "ep01-s01",
                        "target_seconds": 5,
                        "summary": "雨夜镜头",
                        "dialogue": [],
                        "requested_assets": [
                            {"family": "character", "name": "林晚", "variant": ""},
                            {"family": "scene", "name": "雨夜石桥", "variant": ""},
                        ],
                    },
                    {
                        "episode_code": "ep01",
                        "shot_no": 2,
                        "shot_code": "ep01-s02",
                        "target_seconds": 5,
                        "summary": "缺素材镜头",
                        "dialogue": [],
                        "requested_assets": [],
                    },
                ],
            }
        ],
        "ambiguities": [],
        "extractor": "manual",
    }
    saved = client.put(f"/api/v1/manual4/projects/{pid}/storyboard/draft", headers=HEADERS, json={"payload": payload})
    assert saved.status_code == 200
    conf = client.post(
        f"/api/v1/manual4/projects/{pid}/storyboard/confirm",
        headers=HEADERS,
        json={"expected_revision": saved.json()["draft"]["revision"]},
    )
    assert conf.status_code == 200

    mats = client.get(f"/api/v1/manual4/projects/{pid}/materials/requirements").json()
    char_req = next(r for r in mats["requirements"] if r["family"] == "character")
    scene_req = next(r for r in mats["requirements"] if r["family"] == "scene")

    # Issue 4 & 7: generate character with character_sheet_mode=True and verify elapsed_seconds + sheet_mode
    gen_char = client.post(
        f"/api/v1/manual4/projects/{pid}/materials/{char_req['id']}/select-or-generate",
        headers=HEADERS,
        json={"mode": "generate", "character_sheet_mode": True},
    )
    assert gen_char.status_code == 200, gen_char.text
    char_asset = gen_char.json()["asset"]
    assert char_asset["elapsed_seconds"] == 42
    assert char_asset["sheet_mode"] == "character_sheet"

    gen_scene = client.post(
        f"/api/v1/manual4/projects/{pid}/materials/{scene_req['id']}/select-or-generate",
        headers=HEADERS,
        json={"mode": "generate", "scene_sheet_mode": True},
    )
    assert gen_scene.status_code == 200, gen_scene.text
    assert gen_scene.json()["asset"]["sheet_mode"] == "scene_sheet"

    # Promote character asset
    prom = client.post(
        f"/api/v1/manual4/projects/{pid}/assets/{char_asset['id']}/promote",
        headers=HEADERS,
        json={"requirement_id": char_req["id"]},
    )
    assert prom.status_code == 200

    # Issue 6: Stage 3 production state exposes promoted_assets & shot 2 starts with empty reference_manifest
    prod = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
    assert len(prod["promoted_assets"]) == 1
    shot2 = next(s for s in prod["episodes"][0]["shots"] if s["shot_code"] == "ep01-s02")
    assert shot2["reference_manifest"] == []

    # Bind promoted asset to shot 2 directly (as Stage 3 does) and freeze prompt cleanly
    bind = client.put(
        f"/api/v1/manual4/projects/{pid}/shots/{shot2['id']}/bindings",
        headers=HEADERS,
        json={"bindings": [{"asset_version_id": char_asset["id"]}]},
    )
    assert bind.status_code == 200
    freeze = client.post(
        f"/api/v1/manual4/projects/{pid}/shots/{shot2['id']}/prompt/freeze",
        headers=HEADERS,
        json={"prompt_text": "detailed_description:\n<Subject 1> walks across the bridge."},
    )
    assert freeze.status_code == 200, freeze.text


def test_issue7_seven_stage_and_asset_center_elapsed_seconds(tmp_path):
    client, app = _make_client(tmp_path)
    now = utcnow()
    with app.state.session_factory.begin() as db:
        proj = Project(title="七阶耗时验证")
        db.add(proj)
        db.flush()
        style_v = StyleVersion(
            project_id=proj.id,
            version=1,
            snapshot={},
            sha256="s" * 64,
            approved_by="local-user",
        )
        db.add(style_v)
        db.flush()
        shot = Shot(project_id=proj.id, name="镜1", spec={"duration_target_s": 5.0})
        db.add(shot)
        db.flush()
        job = Job(
            project_id=proj.id,
            shot_id=shot.id,
            shot_revision=1,
            style_version_id=style_v.id,
            request={"idempotency_key": "k-elapsed-1", "shot_id": shot.id},
            status="PASSED",
            provider="mock",
            idempotency_key="k-elapsed-1",
            created_at=now - timedelta(seconds=95),
            updated_at=now,
        )
        db.add(job)
        db.flush()
        db.add(
            JobAttempt(
                job_id=job.id,
                attempt_no=1,
                status="PASSED",
                request_fingerprint="f" * 64,
                submit_intent_at=now - timedelta(seconds=80),
                lease_owner="worker-test",
                lease_expires_at=now + timedelta(seconds=60),
            )
        )

        # Material preparation item + candidate
        plan = PreProductionPlan(
            project_id=proj.id,
            status="CONFIRMED",
            payload={},
            sha256="p" * 64,
        )
        db.add(plan)
        db.flush()
        req = AssetRequirement(
            project_id=proj.id,
            plan_id=plan.id,
            status="CONFIRMED",
            payload={"family": "character", "entity_id": "林晚"},
            sha256="a" * 64,
        )
        db.add(req)
        db.flush()
        run = MaterialRun(
            project_id=proj.id,
            plan_id=plan.id,
            confirmation_id="c1",
            confirmation_hash="h" * 64,
            idempotency_key="mr-elapsed-1",
            request_hash="r" * 64,
            mode="auto",
            status="COMPLETED",
            payload={"kind": "production"},
            sha256="m" * 64,
        )
        db.add(run)
        db.flush()
        item = MaterialItem(
            run_id=run.id,
            project_id=proj.id,
            requirement_id=req.id,
            status="CANDIDATE_READY",
            sha256="i" * 64,
            created_at=now - timedelta(seconds=55),
            updated_at=now,
        )
        db.add(item)
        db.flush()
        cand = CandidateAsset(
            project_id=proj.id,
            status="READY_FOR_REVIEW",
            payload={"content_sha256": "b" * 64, "provenance": {"elapsed_seconds": 33}},
            sha256="b" * 64,
            created_at=now,
        )
        db.add(cand)
        db.flush()
        db.add(
            MaterialImageAttempt(
                item_id=item.id,
                run_id=run.id,
                project_id=proj.id,
                attempt_no=1,
                status="SUCCEEDED",
                candidate_id=cand.id,
                sha256="t" * 64,
                submit_intent_at=now - timedelta(seconds=33),
                created_at=now - timedelta(seconds=40),
            )
        )

        # Asset center task + version
        rights = LibraryRights(
            source_type="qwen_derived_output",
            license_kind="QWEN_RESEARCH_WITH_SOURCE_RESTRICTIONS",
            scope="asset",
            statement="test",
            subject="test",
            status="APPROVED",
            recorded_actor="local-user",
        )
        db.add(rights)
        db.flush()
        media = LibraryMedia(
            kind="image",
            purpose="generated",
            filename="gen.png",
            content_type="image/png",
            sha256="c" * 64,
            storage_path="library/gen.png",
            byte_size=100,
            rights_id=rights.id,
            created_by="shine-worker",
        )
        db.add(media)
        db.flush()
        la = LibraryAsset(title="测试角色", kind="image", category="character", created_by="shine-worker")
        db.add(la)
        db.flush()
        lv = LibraryVersion(
            library_asset_id=la.id,
            ordinal=1,
            filename="gen.png",
            kind="image",
            content_type="image/png",
            content_sha256="c" * 64,
            storage_path="library/gen.png",
            byte_size=100,
            source_mode="T2I",
            rights_id=rights.id,
            provenance={"elapsed_seconds": 27},
            status="CANDIDATE",
            created_by="shine-worker",
        )
        db.add(lv)
        db.flush()
        task = LibraryRenderTask(
            idempotency_key="ac-elapsed-1",
            request_hash="d" * 64,
            kind="image",
            mode="T2I",
            payload={"mode": "T2I"},
            status="CANDIDATE_READY",
            result_version_id=lv.id,
            submit_intent_at=now - timedelta(seconds=27),
            created_at=now - timedelta(seconds=30),
            updated_at=now,
        )
        db.add(task)
        db.flush()
        proj_id, task_id = proj.id, task.id

    jobs = client.get(f"/api/v1/projects/{proj_id}/jobs").json()
    assert jobs[0]["elapsed_seconds"] == 80

    mp = client.get(f"/api/v1/projects/{proj_id}/material-preparation/generation-progress").json()
    assert mp["runs"][0]["items"][0]["elapsed_seconds"] == 33
    assert mp["runs"][0]["items"][0]["candidates"][0]["elapsed_seconds"] == 33

    ac_task = client.get(f"/api/v1/asset-center/image-jobs/{task_id}").json()
    assert ac_task["elapsed_seconds"] == 27
