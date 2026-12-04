"""P3 acceptance tests: Manual4 materials upload, generate/reuse, promote, decline & Ref2VA bindings."""

from __future__ import annotations

import json
import sqlite3
import struct
import zlib

import pytest
from fastapi.testclient import TestClient

from shine.config import Settings
from shine.db import Base, make_engine, make_session_factory
from shine.main import create_app
from shine.manual4.storage.models import M4ManualPromptRevision, M4MaterialRequirement

pytestmark = pytest.mark.integration

LOCAL_ACTION_HEADERS = {"x-shine-local-action": "1"}


def _minimal_png(width: int = 8, height: int = 8) -> bytes:
    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw_scanlines = b"".join(b"\x00" + (b"\x10\x80\xff" * width) for _ in range(height))
    idat = zlib.compress(raw_scanlines)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _setup_m4_client(tmp_path):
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
    return app, tmp_path


def _confirm_sample_storyboard(client: TestClient, title: str = "素材阶段测试") -> tuple[str, dict]:
    pid = client.post(
        "/api/v1/platform/manual4-projects",
        headers=LOCAL_ACTION_HEADERS,
        json={"title": title, "max_shot_seconds": 15.0},
    ).json()["id"]
    raw_text = (
        "第1集：测试集（目标总时长：12s）\n"
        "第1镜（6s）：雨夜窄巷中林晚撑伞回头。\n"
        "人物：林晚\n"
        "场景：雨夜窄巷\n"
        "道具：油纸伞\n"
        "第2镜（6s）：林晚独自走入窄巷深处。\n"
        "人物：林晚\n"
        "场景：雨夜窄巷\n"
    )
    client.post(
        f"/api/v1/manual4/projects/{pid}/storyboard/import",
        headers=LOCAL_ACTION_HEADERS,
        data={"text": raw_text, "filename": "plan.txt"},
    )
    conf = client.post(
        f"/api/v1/manual4/projects/{pid}/storyboard/confirm",
        headers=LOCAL_ACTION_HEADERS,
        json={"acknowledge_duration_mismatch": False},
    )
    assert conf.status_code == 200
    state = client.get(f"/api/v1/manual4/projects/{pid}/materials/requirements").json()
    return pid, state


def test_m4_deep_prompt_uses_h3_revision_and_reads_saved_prompt_without_llm(tmp_path):
    app, data_dir = _setup_m4_client(tmp_path)
    calls = []
    rendered = []

    def responder(_system, user):
        calls.append(json.loads(user))
        return {
            "appearance_en": "One translucent oil-paper umbrella with bamboo ribs joined to a polished central shaft.",
            "subject_mode": "single",
            "prop_structure_lock": "Bamboo ribs radiate from the top of the polished shaft under the oil-paper canopy.",
            "must_keep_en": ["translucent oil-paper canopy", "radial bamboo ribs", "polished central shaft"],
            "evidence_citations": ["requirement", next(iter(calls[-1]["h3_prompt_excerpts"]))],
        }

    def image_provider(**kwargs):
        rendered.append(kwargs["prompt"])
        return {"bytes": _minimal_png(), "is_mock": True}

    app.state.m4_llm_responder = responder
    app.state.m4_image_provider = image_provider
    with TestClient(app) as client:
        pid, state = _confirm_sample_storyboard(client)
        prop = next(req for req in state["requirements"] if req["family"] == "prop")
        shot = state["shots"][0]
        with app.state.m4_session_factory.begin() as db:
            db.add(M4ManualPromptRevision(
                project_id=pid, shot_id=shot["id"], revision=1, shot_revision=1,
                target_seconds=6, status="DRAFT",
                prompt_text="The bamboo ribs meet at the polished shaft directly below the canopy finial.",
                prompt_sha256="a" * 64,
            ))
        url = f"/api/v1/manual4/projects/{pid}/materials"
        before = (data_dir / "shine.db").read_bytes()
        response = client.post(f"{url}/compile-prompts", headers=LOCAL_ACTION_HEADERS,
                               json={"requirement_ids": [prop["id"]]})
        assert response.status_code == 200, response.text
        assert response.json()["items"][0]["status"] == "compiled", response.text
        assert "below the canopy finial" in str(calls[0]["h3_prompt_excerpts"])
        assert "雨夜窄巷" in str(calls[0]["storyboard_excerpts"])
        saved_row = next(row for row in response.json()["state"]["requirements"] if row["id"] == prop["id"])
        saved = saved_row["compiled_prompt"]
        assert "radial bamboo ribs" in saved["prompt"]
        assert "hands" in saved["negative_prompt"]
        assert (data_dir / "shine.db").read_bytes() == before
        with sqlite3.connect(data_dir / "shine.db") as connection:
            assert connection.execute("select count(*) from asset_requirements").fetchone()[0] == 0
            assert not connection.execute(
                "select name from sqlite_master where name = 'm4_material_requirements'",
            ).fetchall()
        edited = client.put(f"{url}/{prop['id']}/compiled-prompt", headers=LOCAL_ACTION_HEADERS, json={
            "expected_sha256": saved["prompt_sha256"], "prompt": saved["prompt"] + " A darker oiled bamboo finish.",
            "negative_prompt": saved["negative_prompt"],
        })
        assert edited.status_code == 200 and edited.json()["user_edited"], edited.text
        manual = edited.json()["prompt"]
        with app.state.m4_session_factory() as db:
            assert db.get(M4MaterialRequirement, prop["id"]).compiled_prompt_json["prompt"] == manual
        locked = client.post(f"{url}/compile-prompts", headers=LOCAL_ACTION_HEADERS,
                             json={"requirement_ids": [prop["id"]]})
        assert locked.json()["items"][0]["status"] == "manual_locked"
        generated = client.post(f"{url}/{prop['id']}/select-or-generate", headers=LOCAL_ACTION_HEADERS,
                                json={"mode": "generate", "use_llm_prompt": True, "llm_profile_id": "missing"})
        assert generated.status_code == 200, generated.text
        assert rendered == [manual]
        assert len(calls) == 1


def test_p3_upload_generate_reuse_promote_and_zero_seven_stage_writes(tmp_path):
    app, data_dir = _setup_m4_client(tmp_path)
    png_bytes = _minimal_png(16, 16)
    app.state.m4_image_provider = lambda **_kwargs: {
        "bytes": png_bytes,
        "filename": "qwen_cand.png",
        "is_mock": True,
        "provider": "offline-test-qwen",
    }

    with TestClient(app) as client:
        pid, mat_state = _confirm_sample_storyboard(client)
        reqs = {(r["family"], r["entity_name"]): r for r in mat_state["requirements"]}
        assert ("character", "林晚") in reqs
        assert ("scene", "雨夜窄巷") in reqs
        assert ("prop", "油纸伞") in reqs

        # 1. Invalid header upload rejected with 415
        bad_up = client.post(
            f"/api/v1/manual4/projects/{pid}/assets/upload",
            headers=LOCAL_ACTION_HEADERS,
            data={"family": "prop", "entity_name": "油纸伞", "requirement_id": reqs[("prop", "油纸伞")]["id"]},
            files={"file": ("bad.png", b"NOT_A_PNG", "image/png")},
        )
        assert bad_up.status_code == 415

        # 2. Valid upload creates candidate (NOT auto-promoted)
        up = client.post(
            f"/api/v1/manual4/projects/{pid}/assets/upload",
            headers=LOCAL_ACTION_HEADERS,
            data={"family": "character", "entity_name": "林晚", "requirement_id": reqs[("character", "林晚")]["id"]},
            files={"file": ("linwan.png", png_bytes, "image/png")},
        )
        assert up.status_code == 200
        cand = up.json()["asset"]
        assert cand["status"] == "candidate"
        assert cand["width"] == 16 and cand["height"] == 16
        assert cand["is_mock"] is False

        # Candidate cannot be bound directly to a shot before promote
        shot1_id = mat_state["shots"][0]["id"]
        premature = client.put(
            f"/api/v1/manual4/projects/{pid}/shots/{shot1_id}/bindings",
            headers=LOCAL_ACTION_HEADERS,
            json={"bindings": [{"asset_version_id": cand["id"], "use_as": "image", "role_label": "林晚"}]},
        )
        assert premature.status_code == 409
        assert premature.json()["detail"]["code"] == "M4_BINDING_REQUIRES_PROMOTED_ASSET"

        # 3. Promote character candidate -> binds requirement & both shots
        prom = client.post(
            f"/api/v1/manual4/projects/{pid}/assets/{cand['id']}/promote",
            headers=LOCAL_ACTION_HEADERS,
            json={},
        )
        assert prom.status_code == 200
        assert prom.json()["asset"]["status"] == "promoted"
        assert len(prom.json()["bound_shots"]) == 2
        media_resp = client.get(prom.json()["asset"]["media_url"])
        assert media_resp.status_code == 200 and media_resp.content == png_bytes

        # 4. Generate for scene via m4_image_provider -> candidate with is_mock=True -> promote
        gen_scene = client.post(
            f"/api/v1/manual4/projects/{pid}/materials/{reqs[('scene', '雨夜窄巷')]['id']}/select-or-generate",
            headers=LOCAL_ACTION_HEADERS,
            json={"mode": "generate", "prompt": "Rainy dark alley"},
        )
        assert gen_scene.status_code == 200
        scene_cand = gen_scene.json()["asset"]
        assert scene_cand["status"] == "candidate"
        assert scene_cand["is_mock"] is True
        prom_scene = client.post(
            f"/api/v1/manual4/projects/{pid}/assets/{scene_cand['id']}/promote",
            headers=LOCAL_ACTION_HEADERS,
            json={},
        )
        assert prom_scene.status_code == 200

        # 5. Standalone upload + promote + reuse for prop
        stand_up = client.post(
            f"/api/v1/manual4/projects/{pid}/assets/upload",
            headers=LOCAL_ACTION_HEADERS,
            data={"family": "prop", "entity_name": "油纸伞"},
            files={"file": ("umbrella.png", png_bytes, "image/png")},
        )
        umbrella_id = stand_up.json()["asset"]["id"]
        client.post(
            f"/api/v1/manual4/projects/{pid}/assets/{umbrella_id}/promote",
            headers=LOCAL_ACTION_HEADERS,
            json={},
        )
        reused = client.post(
            f"/api/v1/manual4/projects/{pid}/materials/{reqs[('prop', '油纸伞')]['id']}/select-or-generate",
            headers=LOCAL_ACTION_HEADERS,
            json={"mode": "reuse", "asset_version_id": umbrella_id},
        )
        assert reused.status_code == 200
        assert reused.json()["state"]["readiness"]["stages"][1]["done"] is True

    # Zero writes to 7-stage tables in shine.db
    with sqlite3.connect(data_dir / "shine.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM candidate_assets").fetchone()[0] == 0
    with sqlite3.connect(data_dir / "manual4.sqlite") as mconn:
        assert mconn.execute("SELECT COUNT(*) FROM m4_asset_versions WHERE status='promoted'").fetchone()[0] == 3


def test_p3_decline_preserved_across_storyboard_reconfirm_and_slot_limit_enforced(tmp_path):
    app, _data_dir = _setup_m4_client(tmp_path)
    png_bytes = _minimal_png(16, 16)

    with TestClient(app) as client:
        pid, mat_state = _confirm_sample_storyboard(client, "放弃与槽位上限测试")
        reqs = {(r["family"], r["entity_name"]): r for r in mat_state["requirements"]}

        # Decline prop requirement explicitly
        dec = client.post(
            f"/api/v1/manual4/projects/{pid}/materials/{reqs[('prop', '油纸伞')]['id']}/decline",
            headers=LOCAL_ACTION_HEADERS,
            json={"reason": "不需要独立道具参考图"},
        )
        assert dec.status_code == 200
        assert dec.json()["user_declined"] is True
        declined_req = next(
            r for r in dec.json()["state"]["requirements"] if r["entity_name"] == "油纸伞"
        )
        assert declined_req["user_declined"] is True
        assert declined_req["status"] == "declined"

        # Upload & promote only character -> stage 2 still blocked because scene isn't handled
        up_char = client.post(
            f"/api/v1/manual4/projects/{pid}/assets/upload",
            headers=LOCAL_ACTION_HEADERS,
            data={"family": "character", "entity_name": "林晚", "requirement_id": reqs[("character", "林晚")]["id"]},
            files={"file": ("linwan.png", png_bytes, "image/png")},
        ).json()["asset"]
        client.post(
            f"/api/v1/manual4/projects/{pid}/assets/{up_char['id']}/promote",
            headers=LOCAL_ACTION_HEADERS,
            json={},
        )

        # Decline scene too -> both shots still have "林晚" bound, so Ref2VA ready on both shots & Stage 2 passes!
        client.post(
            f"/api/v1/manual4/projects/{pid}/materials/{reqs[('scene', '雨夜窄巷')]['id']}/decline",
            headers=LOCAL_ACTION_HEADERS,
            json={"reason": "按人物单图驱动"},
        )
        after = client.get(f"/api/v1/manual4/projects/{pid}/materials/requirements").json()
        assert after["readiness"]["stages"][1]["done"] is True

        # Re-confirm storyboard revision: declined state MUST survive and NOT be wiped
        draft = client.get(f"/api/v1/manual4/projects/{pid}/storyboard/draft").json()["draft"]
        client.put(
            f"/api/v1/manual4/projects/{pid}/storyboard/draft",
            headers=LOCAL_ACTION_HEADERS,
            json={"expected_revision": draft["revision"], "payload": draft["payload"]},
        )
        client.post(
            f"/api/v1/manual4/projects/{pid}/storyboard/confirm",
            headers=LOCAL_ACTION_HEADERS,
            json={"acknowledge_duration_mismatch": False},
        )
        after_reconfirm = client.get(f"/api/v1/manual4/projects/{pid}/materials/requirements").json()
        for r in after_reconfirm["requirements"]:
            if r["entity_name"] in {"油纸伞", "雨夜窄巷"}:
                assert r["user_declined"] is True
                assert r["status"] == "declined"

        # Unbind shot1 only -> only shot1 blocked by M4_SHOT_REQUIRES_REF2VA_REFERENCE, shot2 stays ref2va_ready
        shot1_id = after_reconfirm["shots"][0]["id"]
        unbind = client.put(
            f"/api/v1/manual4/projects/{pid}/shots/{shot1_id}/bindings",
            headers=LOCAL_ACTION_HEADERS,
            json={"bindings": []},
        )
        assert unbind.status_code == 200
        blockers = unbind.json()["state"]["readiness"]["stages"][1]["blockers"]
        ref_blockers = [b for b in blockers if b["code"] == "M4_SHOT_REQUIRES_REF2VA_REFERENCE"]
        assert len(ref_blockers) == 1 and ref_blockers[0]["shot_id"] == shot1_id
        assert unbind.json()["state"]["shots"][1]["ref2va_ready"] is True

        # Enforce H3 MAX_IMAGE_SLOTS = 9 (allow 9, reject 10)
        promoted_ids = []
        for idx in range(10):
            p = client.post(
                f"/api/v1/manual4/projects/{pid}/assets/upload",
                headers=LOCAL_ACTION_HEADERS,
                data={"family": "prop", "entity_name": f"extra-{idx}"},
                files={"file": (f"e{idx}.png", png_bytes, "image/png")},
            ).json()["asset"]
            client.post(
                f"/api/v1/manual4/projects/{pid}/assets/{p['id']}/promote",
                headers=LOCAL_ACTION_HEADERS,
                json={},
            )
            promoted_ids.append(p["id"])
        nine_ok = client.put(
            f"/api/v1/manual4/projects/{pid}/shots/{shot1_id}/bindings",
            headers=LOCAL_ACTION_HEADERS,
            json={
                "bindings": [
                    {"asset_version_id": aid, "use_as": "image", "role_label": f"r{i}"}
                    for i, aid in enumerate(promoted_ids[:9])
                ]
            },
        )
        assert nine_ok.status_code == 200, nine_ok.text
        assert nine_ok.json()["state"]["slot_limits"] == {"image": 9, "audio": 3, "video": 3, "total": 12}

        too_many = client.put(
            f"/api/v1/manual4/projects/{pid}/shots/{shot1_id}/bindings",
            headers=LOCAL_ACTION_HEADERS,
            json={
                "bindings": [
                    {"asset_version_id": aid, "use_as": "image", "role_label": f"r{i}"}
                    for i, aid in enumerate(promoted_ids)
                ]
            },
        )
        assert too_many.status_code == 422
        assert too_many.json()["detail"]["code"] == "M4_REF2VA_SLOT_LIMIT_EXCEEDED"


def test_p3_autonomous_stage2_allows_unprepared_requirements_when_every_shot_has_ref2va(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    png_bytes = _minimal_png(16, 16)

    with TestClient(app) as client:
        pid, mat_state = _confirm_sample_storyboard(client, "自主制片按镜放行测试")
        reqs = {(r["family"], r["entity_name"]): r for r in mat_state["requirements"]}

        # Only prepare & promote character 林晚 (which covers both shot 1 and shot 2).
        # Leave scene 雨夜窄巷 and prop 油纸伞 completely unprepared and NOT declined.
        up_char = client.post(
            f"/api/v1/manual4/projects/{pid}/assets/upload",
            headers=LOCAL_ACTION_HEADERS,
            data={"family": "character", "entity_name": "林晚", "requirement_id": reqs[("character", "林晚")]["id"]},
            files={"file": ("linwan.png", png_bytes, "image/png")},
        ).json()["asset"]
        prom = client.post(
            f"/api/v1/manual4/projects/{pid}/assets/{up_char['id']}/promote",
            headers=LOCAL_ACTION_HEADERS,
            json={},
        )
        assert prom.status_code == 200
        state = prom.json()["state"]
        stage2 = state["readiness"]["stages"][1]
        assert stage2["done"] is True
        assert stage2["blockers"] == []
        assert state["readiness"]["next_stage"] == "production"
        assert stage2["facts"]["shots_ready"] == 2
        assert stage2["facts"]["shots_total"] == 2

        # Unbind shot 1 -> Stage 2 MUST block on shot 1 missing Ref2VA (not on missing requirements)
        shot1_id = state["shots"][0]["id"]
        unbind = client.put(
            f"/api/v1/manual4/projects/{pid}/shots/{shot1_id}/bindings",
            headers=LOCAL_ACTION_HEADERS,
            json={"bindings": []},
        ).json()["state"]
        assert unbind["readiness"]["stages"][1]["done"] is False
        codes = [b["code"] for b in unbind["readiness"]["stages"][1]["blockers"]]
        assert codes == ["M4_SHOT_REQUIRES_REF2VA_REFERENCE"]


def test_p3_batch_operations_generate_promote_and_decline(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    png_bytes = _minimal_png(16, 16)
    app.state.m4_image_provider = lambda **_kwargs: {
        "bytes": png_bytes,
        "filename": "batch_cand.png",
        "is_mock": True,
        "provider": "offline-test-qwen",
    }

    with TestClient(app) as client:
        pid, mat_state = _confirm_sample_storyboard(client, "批量操作测试")
        req_ids = [r["id"] for r in mat_state["requirements"]]
        char_req = next(r for r in mat_state["requirements"] if r["entity_name"] == "林晚")
        scene_req = next(r for r in mat_state["requirements"] if r["entity_name"] == "雨夜窄巷")
        prop_req = next(r for r in mat_state["requirements"] if r["entity_name"] == "油纸伞")

        # 1. Batch generate for character + scene
        gen_resp = client.post(
            f"/api/v1/manual4/projects/{pid}/materials/batch",
            headers=LOCAL_ACTION_HEADERS,
            json={
                "action": "generate",
                "requirement_ids": [char_req["id"], scene_req["id"]],
                "prompts_by_req": {char_req["id"]: "Lin Wan portrait"},
            },
        )
        assert gen_resp.status_code == 200
        assert set(gen_resp.json()["applied_ids"]) == {char_req["id"], scene_req["id"]}
        assert gen_resp.json()["errors"] == []

        # 2. Batch promote latest candidates for all 3 (prop has no candidate -> skipped)
        prom_resp = client.post(
            f"/api/v1/manual4/projects/{pid}/materials/batch",
            headers=LOCAL_ACTION_HEADERS,
            json={"action": "promote_latest", "requirement_ids": req_ids},
        )
        assert prom_resp.status_code == 200
        assert set(prom_resp.json()["applied_ids"]) == {char_req["id"], scene_req["id"]}
        assert len(prom_resp.json()["skipped"]) == 1
        assert prom_resp.json()["skipped"][0]["requirement_id"] == prop_req["id"]
        assert prom_resp.json()["state"]["readiness"]["stages"][1]["done"] is True

        # 3. Batch decline prop
        dec_resp = client.post(
            f"/api/v1/manual4/projects/{pid}/materials/batch",
            headers=LOCAL_ACTION_HEADERS,
            json={"action": "decline", "requirement_ids": [prop_req["id"]]},
        )
        assert dec_resp.status_code == 200
        assert dec_resp.json()["applied_ids"] == [prop_req["id"]]
        prop_after = next(r for r in dec_resp.json()["state"]["requirements"] if r["id"] == prop_req["id"])
        assert prop_after["user_declined"] is True


def test_p3_canonical_reference_manifest_orders_subjects_by_cast_before_scenes(tmp_path):
    from shine.manual4.comfy.h3_adapter import compile_m4_ref2va_workflow
    from shine.manual4.storage.models import M4ExecutionSnapshot, M4ProductionRun
    from shine.manual4.worker import _claim_next_run, _execute_single_job

    app, _ = _setup_m4_client(tmp_path)
    linwan_png = _minimal_png(16, 16)
    guyan_png = _minimal_png(24, 24)
    alley_png = _minimal_png(32, 32)
    linwan_v2_png = _minimal_png(20, 20)

    with TestClient(app) as client:
        pid = client.post(
            "/api/v1/platform/manual4-projects",
            headers=LOCAL_ACTION_HEADERS,
            json={"title": "第一镜角色顺序与素材衔接测试", "max_shot_seconds": 15.0},
        ).json()["id"]
        raw_text = (
            "第1集：试映（目标总时长：10s）\n"
            "第1镜（5s）：林晚与顾言在雨夜窄巷对峙。\n"
            "人物：林晚、顾言\n"
            "场景：雨夜窄巷\n"
            "第2镜（5s）：林晚独自离开。\n"
            "人物：林晚\n"
        )
        client.post(
            f"/api/v1/manual4/projects/{pid}/storyboard/import",
            headers=LOCAL_ACTION_HEADERS,
            data={"text": raw_text, "filename": "plan.txt"},
        )
        client.post(
            f"/api/v1/manual4/projects/{pid}/storyboard/confirm",
            headers=LOCAL_ACTION_HEADERS,
            json={"acknowledge_duration_mismatch": False},
        )
        mat = client.get(f"/api/v1/manual4/projects/{pid}/materials/requirements").json()
        reqs = {(r["family"], r["entity_name"]): r for r in mat["requirements"]}

        # Deliberately promote in reverse order: scene -> char2 (顾言) -> char1 (林晚)
        for fam, name, fname, data in [
            ("scene", "雨夜窄巷", "alley.png", alley_png),
            ("character", "顾言", "guyan.png", guyan_png),
            ("character", "林晚", "linwan.png", linwan_png),
        ]:
            up = client.post(
                f"/api/v1/manual4/projects/{pid}/assets/upload",
                headers=LOCAL_ACTION_HEADERS,
                data={"family": fam, "entity_name": name, "requirement_id": reqs[(fam, name)]["id"]},
                files={"file": (fname, data, "image/png")},
            )
            assert up.status_code == 200
            prom = client.post(
                f"/api/v1/manual4/projects/{pid}/assets/{up.json()['asset']['id']}/promote",
                headers=LOCAL_ACTION_HEADERS,
                json={},
            )
            assert prom.status_code == 200

        # Replace 林晚 with a new version -> must STILL stay <Subject 1>!
        up2 = client.post(
            f"/api/v1/manual4/projects/{pid}/assets/upload",
            headers=LOCAL_ACTION_HEADERS,
            data={"family": "character", "entity_name": "林晚", "requirement_id": reqs[("character", "林晚")]["id"]},
            files={"file": ("linwan_v2.png", linwan_v2_png, "image/png")},
        )
        client.post(
            f"/api/v1/manual4/projects/{pid}/assets/{up2.json()['asset']['id']}/promote",
            headers=LOCAL_ACTION_HEADERS,
            json={},
        )

        # Stage 2 bindings and Stage 3 reference_manifest must agree on cast-first order
        mat2 = client.get(f"/api/v1/manual4/projects/{pid}/materials/requirements").json()
        s1_bindings = mat2["shots"][0]["bindings"]
        assert [(b["h3_label"], b["role_label"]) for b in s1_bindings] == [
            ("<Subject 1>", "林晚"),
            ("<Subject 2>", "顾言"),
            ("<Picture 3>", "雨夜窄巷"),
        ]

        prod = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
        s1_manifest = prod["episodes"][0]["shots"][0]["reference_manifest"]
        assert [(m["h3_label"], m["role_label"]) for m in s1_manifest] == [
            ("<Subject 1>", "林晚"),
            ("<Subject 2>", "顾言"),
            ("<Picture 3>", "雨夜窄巷"),
        ]

        # Freeze both shots and verify ComfyUI upload order for Shot 1 matches [林晚, 顾言, 雨夜窄巷]
        for sh in prod["episodes"][0]["shots"]:
            fr = client.post(
                f"/api/v1/manual4/projects/{pid}/shots/{sh['id']}/prompt/freeze",
                headers=LOCAL_ACTION_HEADERS,
                json={
                    "prompt_text": (
                        "subject_definitions:\n<Subject 1> is 林晚, shown in <Picture 1>.\n"
                        "detailed_description:\n<Subject 1> stands in the alley."
                    )
                },
            )
            assert fr.status_code == 200
            if sh["shot_no"] == 1:
                # <Picture 1> referenced in subject_definitions should NOT trigger false unresolved warning
                assert not any(w["code"] == "H3_LABELS" for w in fr.json()["prompt"]["warnings"])

        run = client.post(
            f"/api/v1/manual4/projects/{pid}/production/runs",
            headers=LOCAL_ACTION_HEADERS,
            json={"scope_kind": "project", "provider": "comfyui"},
        ).json()["run"]

        class _OrderSpyComfy:
            def __init__(self):
                self.uploads: list[tuple[str, bytes]] = []
                self.submitted: list[dict] = []

            def object_info(self):
                cw = compile_m4_ref2va_workflow(image_count=3)
                info = {}
                for node in cw.graph.values():
                    ct = str(node["class_type"])
                    req = info.setdefault(ct, {"input": {"required": {}, "optional": {}}})["input"]["required"]
                    for k in (node.get("inputs") or {}):
                        req.setdefault(k, ["STRING"])
                        req.setdefault(k.split(".", 1)[0], ["STRING"])
                return info

            def upload_file(self, filename: str, content: bytes, **_kw):
                self.uploads.append((filename, content))
                return {"name": filename, "subfolder": "shine"}

            def queue_prompt(self, prompt: dict, **_kw):
                self.submitted.append(prompt)
                return {"prompt_id": "pid-order-1"}

            def history(self, prompt_id=None):
                return {
                    "pid-order-1": {
                        "status": {"status_str": "success", "completed": True},
                        "outputs": {"57": {"videos": [{"filename": "out.mp4", "subfolder": "", "type": "output"}]}},
                    }
                }

            def queue(self):
                return {"queue_running": [], "queue_pending": []}

            def view(self, *_args, **_kw):
                return b"\x00\x00\x00\x18ftypmp42fake"

        spy = _OrderSpyComfy()
        assert _claim_next_run(app.state.m4_session_factory, "w-order") == run["id"]
        with app.state.m4_session_factory() as m4_db:
            r_row = m4_db.get(M4ProductionRun, run["id"])
            snap = m4_db.get(M4ExecutionSnapshot, r_row.execution_snapshot_id)
            s1_item = snap.items_json[0]
            run_info = {
                "id": r_row.id,
                "project_id": pid,
                "provider": "comfyui",
                "execution_generation": 2,
                "config": snap.config_json,
            }
        _execute_single_job(
            app.state.m4_session_factory,
            app.state.m4_root,
            run_info,
            run["jobs"][0]["id"],
            s1_item,
            worker_id="w-order",
            comfy_client=spy,
            platform_factory=app.state.session_factory,
            settings=app.state.settings,
        )
        assert [content for _name, content in spy.uploads] == [linwan_v2_png, guyan_png, alley_png]
        assert all(name.startswith("shine_m4_") and name.isascii() for name, _ in spy.uploads)
        # LoadImage nodes 40, 41, 42 correspond to ref_images.ref_image_0, 1, 2
        graph = spy.submitted[0]
        assert graph["40"]["inputs"]["image"] == f"shine/{spy.uploads[0][0]}"
        assert graph["41"]["inputs"]["image"] == f"shine/{spy.uploads[1][0]}"
        assert graph["42"]["inputs"]["image"] == f"shine/{spy.uploads[2][0]}"


def test_p3_material_source_choice_persists_and_recovers_from_declined(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    png_bytes = _minimal_png(16, 16)
    app.state.m4_image_provider = lambda **_kw: {"bytes": png_bytes, "is_mock": True, "provider": "stub"}

    with TestClient(app) as client:
        pid, mat_state = _confirm_sample_storyboard(client, "素材来源持久化测试")
        assert mat_state["slot_limits"] == {"image": 9, "audio": 3, "video": 3, "total": 12}
        reqs = {(r["family"], r["entity_name"]): r for r in mat_state["requirements"]}
        linwan_id = reqs[("character", "林晚")]["id"]
        alley_id = reqs[("scene", "雨夜窄巷")]["id"]

        # 1. Set source_choice = generate persists across reloads without falling back
        set_gen = client.post(
            f"/api/v1/manual4/projects/{pid}/materials/{linwan_id}/select-or-generate",
            headers=LOCAL_ACTION_HEADERS,
            json={"mode": "set_source", "source_choice": "generate"},
        )
        assert set_gen.status_code == 200, set_gen.text
        reloaded = client.get(f"/api/v1/manual4/projects/{pid}/materials/requirements").json()
        linwan_after = next(r for r in reloaded["requirements"] if r["id"] == linwan_id)
        assert linwan_after["source_choice"] == "generate"
        assert linwan_after["user_declined"] is False

        # 2. Decline records source_choice = decline; switching back to generate restores active state
        dec = client.post(
            f"/api/v1/manual4/projects/{pid}/materials/{alley_id}/decline",
            headers=LOCAL_ACTION_HEADERS,
            json={"reason": "暂不需要"},
        )
        assert dec.status_code == 200
        alley_dec = next(r for r in dec.json()["state"]["requirements"] if r["id"] == alley_id)
        assert alley_dec["user_declined"] is True
        assert alley_dec["source_choice"] == "decline"

        restore = client.post(
            f"/api/v1/manual4/projects/{pid}/materials/{alley_id}/select-or-generate",
            headers=LOCAL_ACTION_HEADERS,
            json={"mode": "set_source", "source_choice": "generate"},
        )
        assert restore.status_code == 200, restore.text
        alley_restored = next(r for r in restore.json()["state"]["requirements"] if r["id"] == alley_id)
        assert alley_restored["user_declined"] is False
        assert alley_restored["status"] == "missing"
        assert alley_restored["source_choice"] == "generate"

        # 3. Batch generate all requirements planned as generate succeeds through single batch executor
        batch = client.post(
            f"/api/v1/manual4/projects/{pid}/materials/batch",
            headers=LOCAL_ACTION_HEADERS,
            json={"action": "generate", "requirement_ids": [linwan_id, alley_id]},
        )
        assert batch.status_code == 200, batch.text
        assert set(batch.json()["applied_ids"]) == {linwan_id, alley_id}
        for rid in (linwan_id, alley_id):
            row = next(r for r in batch.json()["state"]["requirements"] if r["id"] == rid)
            assert row["source_choice"] == "generate"
            assert len(row["candidates"]) == 1


def test_p3_material_retry_preserves_pending_unknown_across_prompt_changes(tmp_path, monkeypatch):
    from sqlalchemy import select

    from shine.asset_center.models import LibraryRenderTask

    monkeypatch.setenv("SHINE_ENABLE_LOCAL_EXECUTION", "1")
    monkeypatch.setattr("shine.foundation.materials.check_capability", lambda *args, **kwargs: {"status": "ready"})
    app, _ = _setup_m4_client(tmp_path)

    with TestClient(app) as client:
        pid, state = _confirm_sample_storyboard(client)
        req = next(row for row in state["requirements"] if row["family"] == "prop")
        endpoint = f"/api/v1/manual4/projects/{pid}/materials/{req['id']}/select-or-generate"
        body = {"mode": "generate", "prompt": "油纸伞，雨后水珠"}

        original = client.post(endpoint, headers=LOCAL_ACTION_HEADERS, json=body)
        assert original.status_code == 200, original.text
        first_id = original.json()["task_id"]
        with app.state.session_factory.begin() as db:
            first_task = db.get(LibraryRenderTask, first_id)
            assert first_task.external_outcome == "NOT_SENT"
            base_key = first_task.idempotency_key
            first_task.status = "FAILED"

        retry = client.post(endpoint, headers=LOCAL_ACTION_HEADERS, json=body)
        assert retry.status_code == 200, retry.text
        retry_id = retry.json()["task_id"]
        assert retry_id != first_id
        repeated = client.post(endpoint, headers=LOCAL_ACTION_HEADERS, json=body)
        assert repeated.status_code == 200, repeated.text
        assert repeated.json()["task_id"] == retry_id

        with app.state.session_factory.begin() as db:
            task = db.get(LibraryRenderTask, retry_id)
            assert task.idempotency_key == f"{base_key}-r2"
            task.status = "FAILED"

        batch_endpoint = f"/api/v1/manual4/projects/{pid}/materials/batch"
        batch_body = {
            "action": "generate",
            "requirement_ids": [req["id"]],
            "prompts_by_req": {req["id"]: body["prompt"]},
        }
        batch = client.post(batch_endpoint, headers=LOCAL_ACTION_HEADERS, json=batch_body)
        assert batch.status_code == 200, batch.text
        assert batch.json()["applied_ids"] == [req["id"]]
        updated = next(row for row in batch.json()["state"]["requirements"] if row["id"] == req["id"])
        batch_id = updated["pending_task_id"]
        with app.state.session_factory.begin() as db:
            task = db.get(LibraryRenderTask, batch_id)
            assert task.idempotency_key == f"{base_key}-r3"
            task.status = "UNKNOWN"
            task.external_outcome = "UNKNOWN"

        for prompt in (body["prompt"], "换成深色伞面"):
            blocked = client.post(endpoint, headers=LOCAL_ACTION_HEADERS, json={**body, "prompt": prompt})
            assert blocked.status_code == 409, blocked.text
            assert blocked.json()["detail"]["code"] == "M4_MATERIAL_TASK_UNKNOWN_RECONCILE_REQUIRED"

        blocked_batch = client.post(batch_endpoint, headers=LOCAL_ACTION_HEADERS, json=batch_body)
        assert blocked_batch.status_code == 200, blocked_batch.text
        assert blocked_batch.json()["applied_ids"] == []
        assert blocked_batch.json()["errors"][0]["code"] == "M4_MATERIAL_TASK_UNKNOWN_RECONCILE_REQUIRED"
        state = client.get(f"/api/v1/manual4/projects/{pid}/materials/requirements").json()
        pending = next(row for row in state["requirements"] if row["id"] == req["id"])["pending_task"]
        assert (pending["task_id"], pending["status"]) == (batch_id, "UNKNOWN")
        with app.state.session_factory() as db:
            assert set(db.scalars(select(LibraryRenderTask.id))) == {first_id, retry_id, batch_id}


def test_p3_manual4_reuses_shared_director_style_in_material_generation(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    png_bytes = _minimal_png(16, 16)
    seen_prompts: list[tuple[str, str]] = []

    def spy_provider(**kw):
        seen_prompts.append((kw["requirement"].family, kw["prompt"]))
        return {"bytes": png_bytes, "is_mock": True, "provider": "stub"}

    app.state.m4_image_provider = spy_provider

    with TestClient(app) as client:
        styles = client.get("/api/v1/manual4/director-styles")
        assert styles.status_code == 200, styles.text
        style_ids = {s["id"] for s in styles.json()}
        assert "wong-kar-wai" in style_ids

        pid, mat_state = _confirm_sample_storyboard(client, "四阶复用导演风格测试")
        assert mat_state["director_style"] is None
        assert any(s["id"] == "wong-kar-wai" for s in mat_state["available_director_styles"])

        applied = client.put(
            f"/api/v1/manual4/projects/{pid}/director-style",
            headers=LOCAL_ACTION_HEADERS,
            json={"profile_id": "wong-kar-wai", "strength": "balanced"},
        )
        assert applied.status_code == 200, applied.text
        assert applied.json()["director_style"]["profile_id"] == "wong-kar-wai"
        assert applied.json()["state"]["director_style"]["profile_id"] == "wong-kar-wai"

        reqs = {(r["family"], r["entity_name"]): r for r in applied.json()["state"]["requirements"]}
        char_id = reqs[("character", "林晚")]["id"]
        scene_id = reqs[("scene", "雨夜窄巷")]["id"]

        for rid in (char_id, scene_id):
            gen = client.post(
                f"/api/v1/manual4/projects/{pid}/materials/{rid}/select-or-generate",
                headers=LOCAL_ACTION_HEADERS,
                json={"mode": "generate"},
            )
            assert gen.status_code == 200, gen.text
            assert gen.json()["asset"]["provenance"]["director_style"]["profile_id"] == "wong-kar-wai"

        char_prompt = next(p for fam, p in seen_prompts if fam == "character")
        scene_prompt = next(p for fam, p in seen_prompts if fam == "scene")
        # Scene gets lighting + no-people framing; character keeps neutral light.
        assert "warm practical source" in scene_prompt.lower()
        assert "warm practical source" not in char_prompt.lower()
        assert "no people, figures or silhouettes" in scene_prompt.lower()
        assert "portrait" not in scene_prompt.lower()
        assert "facial" not in scene_prompt.lower()
        assert "skin" not in scene_prompt.lower()
        assert "wong-kar-wai" not in char_prompt  # uses English technique instructions, not raw profile id

        cleared = client.put(
            f"/api/v1/manual4/projects/{pid}/director-style",
            headers=LOCAL_ACTION_HEADERS,
            json={"profile_id": None},
        )
        assert cleared.status_code == 200
        assert cleared.json()["director_style"] is None


def test_p3_prop_and_scene_prompts_never_inject_portrait_or_human_terms(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    png_bytes = _minimal_png(16, 16)
    app.state.m4_image_provider = lambda **_kw: {"bytes": png_bytes, "is_mock": True, "provider": "stub"}

    with TestClient(app) as client:
        pid = client.post(
            "/api/v1/platform/manual4-projects",
            headers=LOCAL_ACTION_HEADERS,
            json={"title": "道具场景防串类测试"},
        ).json()["id"]
        imp = client.post(
            f"/api/v1/manual4/projects/{pid}/storyboard/import",
            headers=LOCAL_ACTION_HEADERS,
            data={"text": "第1集：测试\n第1镜（5s）：江南雨夜。\n"},
        ).json()["draft"]
        payload = imp["payload"]
        payload["episodes"][0]["shots"][0]["requested_assets"] = [
            {"family": "prop", "name": "纸灯笼", "variant": "暗红色"},
            {"family": "scene", "name": "石拱桥", "variant": "雨中湿灰石阶"},
        ]
        saved = client.put(
            f"/api/v1/manual4/projects/{pid}/storyboard/draft",
            headers=LOCAL_ACTION_HEADERS,
            json={"payload": payload, "expected_revision": imp["revision"]},
        ).json()["draft"]
        client.post(
            f"/api/v1/manual4/projects/{pid}/storyboard/confirm",
            headers=LOCAL_ACTION_HEADERS,
            json={"expected_revision": saved["revision"]},
        )
        client.put(
            f"/api/v1/manual4/projects/{pid}/director-style",
            headers=LOCAL_ACTION_HEADERS,
            json={"profile_id": "wong-kar-wai", "strength": "balanced"},
        )
        mat = client.get(f"/api/v1/manual4/projects/{pid}/materials/requirements").json()
        by_fam = {r["family"]: r["id"] for r in mat["requirements"]}

        prop_gen = client.post(
            f"/api/v1/manual4/projects/{pid}/materials/{by_fam['prop']}/select-or-generate",
            headers=LOCAL_ACTION_HEADERS,
            json={"mode": "generate"},
        )
        assert prop_gen.status_code == 200, prop_gen.text
        prop_prov = prop_gen.json()["asset"]["provenance"]
        assert "one complete object" in prop_prov["prompt"].lower()
        assert "portrait" not in prop_prov["prompt"].lower()
        assert "skin" not in prop_prov["prompt"].lower()
        assert "facial" not in prop_prov["prompt"].lower()
        assert "person" in prop_prov["negative_prompt"].lower()
        assert "portrait" in prop_prov["negative_prompt"].lower()

        scene_gen = client.post(
            f"/api/v1/manual4/projects/{pid}/materials/{by_fam['scene']}/select-or-generate",
            headers=LOCAL_ACTION_HEADERS,
            json={"mode": "generate"},
        )
        assert scene_gen.status_code == 200, scene_gen.text
        scene_prov = scene_gen.json()["asset"]["provenance"]
        assert "no people, figures or silhouettes" in scene_prov["prompt"].lower()
        assert "portrait" not in scene_prov["prompt"].lower()
        assert "skin" not in scene_prov["prompt"].lower()
        assert "facial" not in scene_prov["prompt"].lower()
        assert "people" in scene_prov["negative_prompt"].lower()
        assert "human figure" in scene_prov["negative_prompt"].lower()


def test_p3_promote_parenthesized_entity_name_never_500s_on_reconcile(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    png_bytes = _minimal_png(16, 16)
    app.state.m4_image_provider = lambda **_kw: {"bytes": png_bytes, "is_mock": True, "provider": "stub"}

    with TestClient(app) as client:
        pid = client.post(
            "/api/v1/platform/manual4-projects",
            headers=LOCAL_ACTION_HEADERS,
            json={"title": "带括号实体晋升回归"},
        ).json()["id"]
        raw_text = "第1集：括号实体\n第1镜（5s）：人物站在石桥上。\n"
        imp = client.post(
            f"/api/v1/manual4/projects/{pid}/storyboard/import",
            headers=LOCAL_ACTION_HEADERS,
            data={"text": raw_text},
        ).json()["draft"]
        payload = imp["payload"]
        payload["episodes"][0]["shots"][0]["requested_assets"] = [
            {"family": "character", "name": "年轻东亚女性(浅灰)亚麻连衣裙", "variant": ""}
        ]
        saved = client.put(
            f"/api/v1/manual4/projects/{pid}/storyboard/draft",
            headers=LOCAL_ACTION_HEADERS,
            json={"payload": payload, "expected_revision": imp["revision"]},
        ).json()["draft"]
        client.post(
            f"/api/v1/manual4/projects/{pid}/storyboard/confirm",
            headers=LOCAL_ACTION_HEADERS,
            json={"expected_revision": saved["revision"]},
        )
        mat0 = client.get(f"/api/v1/manual4/projects/{pid}/materials/requirements").json()
        req_id = mat0["requirements"][0]["id"]
        gen = client.post(
            f"/api/v1/manual4/projects/{pid}/materials/{req_id}/select-or-generate",
            headers=LOCAL_ACTION_HEADERS,
            json={"mode": "generate"},
        )
        assert gen.status_code == 200, gen.text
        batch = client.post(
            f"/api/v1/manual4/projects/{pid}/materials/batch",
            headers=LOCAL_ACTION_HEADERS,
            json={"action": "promote_latest", "requirement_ids": [req_id]},
        )
        assert batch.status_code == 200, batch.text
        assert batch.json()["applied_ids"] == [req_id]
        reloaded = client.get(f"/api/v1/manual4/projects/{pid}/materials/requirements")
        assert reloaded.status_code == 200, reloaded.text
        assert reloaded.json()["shots"][0]["ref2va_ready"] is True
