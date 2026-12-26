"""四阶分组接续 M1/M2/M3 纵切测试：独立起拍、钉住续接、组首引导、原子批量与交付防误裁。"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from shine.manual4.production.service import _build_snapshot_payload
from shine.manual4.storage.models import (
    M4AssetVersion,
    M4Job,
    M4ProductionRun,
    M4Project,
    M4Shot,
)
from tests.manual4.test_p4_production import (
    LOCAL_ACTION_HEADERS,
    _minimal_png,
    _setup_m4_client,
)

pytestmark = pytest.mark.integration

M4 = "/api/v1/manual4/projects"


def _make_shots_text(count: int, seconds: int = 7) -> str:
    lines = [f"第1集：分组接续测试（目标总时长：{count * seconds}s）"]
    for i in range(1, count + 1):
        lines.append(f"第{i}镜（{seconds}s）：林晚在书房中讲述第{i}段内容，手部动作自然。")
        lines.append("人物：林晚")
    return "\n".join(lines)


def _prepare_n_shots(client: TestClient, count: int = 6) -> tuple[str, list[dict[str, Any]], str, str]:
    pid = client.post(
        "/api/v1/platform/manual4-projects",
        headers=LOCAL_ACTION_HEADERS,
        json={"title": "四阶分组接续测试", "max_shot_seconds": 15.0},
    ).json()["id"]
    imp = client.post(
        f"{M4}/{pid}/storyboard/import",
        headers=LOCAL_ACTION_HEADERS,
        data={"text": _make_shots_text(count), "filename": "plan.txt"},
    )
    assert imp.status_code in {200, 201}, imp.text
    conf = client.post(
        f"{M4}/{pid}/storyboard/confirm",
        headers=LOCAL_ACTION_HEADERS,
        json={"acknowledge_duration_mismatch": False},
    )
    assert conf.status_code == 200, conf.text
    mat = client.get(f"{M4}/{pid}/materials/requirements").json()
    req_id = mat["requirements"][0]["id"]
    up_char = client.post(
        f"{M4}/{pid}/assets/upload",
        headers=LOCAL_ACTION_HEADERS,
        data={"family": "character", "entity_name": "林晚", "requirement_id": req_id},
        files={"file": ("linwan.png", _minimal_png(32, 32), "image/png")},
    ).json()["asset"]
    prom = client.post(
        f"{M4}/{pid}/assets/{up_char['id']}/promote",
        headers=LOCAL_ACTION_HEADERS,
        json={"requirement_id": req_id},
    )
    assert prom.status_code == 200, prom.text
    shots = _flat_shots(_state(client, pid))
    char_ver = next(
        ref["asset_version_id"]
        for ref in shots[0]["reference_manifest"]
        if ref["use_as"] == "image"
    )
    # Promote a separate scene image without a requirement so it is not auto-bound to any shot.
    up_scene = client.post(
        f"{M4}/{pid}/assets/upload",
        headers=LOCAL_ACTION_HEADERS,
        data={"family": "scene", "entity_name": "书房侧面机位"},
        files={"file": ("study_side.png", _minimal_png(48, 32), "image/png")},
    ).json()["asset"]
    prom_scene = client.post(
        f"{M4}/{pid}/assets/{up_scene['id']}/promote",
        headers=LOCAL_ACTION_HEADERS,
        json={},
    )
    assert prom_scene.status_code == 200, prom_scene.text
    with client.app.state.m4_session_factory() as db:
        srow = db.query(M4AssetVersion).filter_by(project_id=pid, entity_name="书房侧面机位").one()
        scene_ver = srow.id
    assert scene_ver
    return pid, shots, char_ver, scene_ver


def _state(client: TestClient, pid: str) -> dict[str, Any]:
    r = client.get(f"{M4}/{pid}/production/state")
    assert r.status_code == 200, r.text
    return r.json()


def _flat_shots(state: dict[str, Any]) -> list[dict[str, Any]]:
    return [s for ep in state["episodes"] for s in ep["shots"]]


def _preview(client: TestClient, pid: str, changes: list[dict], base_revision: str | None = None):
    return client.post(
        f"{M4}/{pid}/shots/boundary-preview",
        headers=LOCAL_ACTION_HEADERS,
        json={"changes": changes, "base_revision": base_revision},
    )


def _apply(
    client: TestClient,
    pid: str,
    changes: list[dict],
    base_revision: str | None = None,
    idempotency_key: str | None = None,
):
    return client.post(
        f"{M4}/{pid}/shots/boundary-apply",
        headers=LOCAL_ACTION_HEADERS,
        json={"changes": changes, "base_revision": base_revision, "idempotency_key": idempotency_key},
    )


def _freeze_all(client: TestClient, pid: str, shot_ids: list[str]) -> None:
    prompt_text = (
        "[Subject Definitions]\n<Subject 1>=林晚\n[Detailed Description]\n"
        "Lin Wan speaks calmly and gestures gently."
    )
    for sid in shot_ids:
        r = client.post(
            f"{M4}/{pid}/shots/{sid}/prompt/freeze",
            headers=LOCAL_ACTION_HEADERS,
            json={"prompt_text": prompt_text},
        )
        assert r.status_code == 200, r.text


def test_t03_same_scene_to_independent_clears_anchor_and_virtual_refs(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, shots, char_ver, _scene_ver = _prepare_n_shots(client, 4)
        s1_id, s3_id = shots[0]["id"], shots[2]["id"]
        # Put shot 3 into same_scene_cut with anchor pointing to shot 1 and carry_prev_tail True.
        opt = client.put(
            f"{M4}/{pid}/shots/{s3_id}/render-options",
            headers=LOCAL_ACTION_HEADERS,
            json={
                "continuity_mode": "same_scene_cut",
                "anchor_shot_id": s1_id,
                "carry_prev_tail": True,
                "blocking_anchor": "林晚坐在窗边右侧",
            },
        )
        assert opt.status_code == 200, opt.text
        st = _state(client, pid)
        s3 = next(s for s in _flat_shots(st) if s["id"] == s3_id)
        assert s3["continuity_mode"] == "same_scene_cut"
        virt = [m for m in s3["reference_manifest"] if m.get("is_continuity_slot")]
        assert [m.get("role_slot") for m in virt] == ["scene_anchor", "prev_tail"]
        manual_ids_before = sorted(
            m["asset_version_id"] for m in s3["reference_manifest"] if not m.get("is_continuity_slot")
        )
        assert s3["anchor_shot_id"] == s1_id and s3["carry_prev_tail"] is True

        # Also verify single PUT render-options to cut cleans anchor & carry flags.
        single = client.put(
            f"{M4}/{pid}/shots/{s3_id}/render-options",
            headers=LOCAL_ACTION_HEADERS,
            json={"continuity_mode": "cut"},
        )
        assert single.status_code == 200, single.text
        st1 = single.json()["state"]
        s3_single = next(s for s in _flat_shots(st1) if s["id"] == s3_id)
        assert s3_single["continuity_mode"] == "cut"
        assert s3_single["anchor_shot_id"] is None
        assert s3_single["carry_prev_tail"] is False
        assert not any(m.get("is_continuity_slot") for m in s3_single["reference_manifest"])
        assert s3_single["blocking_anchor"] == "林晚坐在窗边右侧"

        # Back to same_scene_cut with carry_prev_tail False (still pulls scene_anchor from prev),
        # then batch independent.
        back = client.put(
            f"{M4}/{pid}/shots/{s3_id}/render-options",
            headers=LOCAL_ACTION_HEADERS,
            json={"continuity_mode": "same_scene_cut", "anchor_shot_id": s1_id, "carry_prev_tail": False},
        )
        assert back.status_code == 200, back.text
        applied = _apply(
            client,
            pid,
            [
                {"shot_id": s1_id, "boundary": "independent"},
                {"shot_id": s3_id, "boundary": "independent", "reason": "换机位重新起拍"},
            ],
        )
        assert applied.status_code == 200, applied.text
        body = applied.json()
        assert body["ok"] is True and body["applied"] is True
        s3_after = next(s for s in _flat_shots(body["state"]) if s["id"] == s3_id)
        assert s3_after["continuity_mode"] == "cut"
        assert s3_after["anchor_shot_id"] is None
        assert s3_after["carry_prev_tail"] is False
        assert s3_after["blocking_anchor"] == "林晚坐在窗边右侧"
        assert not any(m.get("is_continuity_slot") for m in s3_after["reference_manifest"])
        manual_ids_after = sorted(
            m["asset_version_id"] for m in s3_after["reference_manifest"] if not m.get("is_continuity_slot")
        )
        assert manual_ids_after == manual_ids_before
        assert char_ver in manual_ids_after
        g = s3_after["continuity_group"]
        assert g["is_group_start"] is True and g["clean_independent"] is True and g["reads_tail"] is False


def test_t04_first_shot_continue_rejected_atomically_and_subset_uses_full_episode_groups(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, shots, _c, _s = _prepare_n_shots(client, 6)
        ids = [s["id"] for s in shots]
        base = _apply(
            client,
            pid,
            [{"shot_id": ids[i], "boundary": ("independent" if i == 0 else "continue")} for i in range(6)],
        )
        assert base.status_code == 200, base.text
        st = base.json()["state"]
        assert [s["continuity_group"]["group_no"] for s in _flat_shots(st)] == [1, 1, 1, 1, 1, 1]
        suggestion = client.post(
            f"{M4}/{pid}/shots/boundary-suggest", headers=LOCAL_ACTION_HEADERS,
            json={"shot_ids": ids[2:4], "group_size": 2},
        ).json()
        assert [p["boundary"] for p in suggestion["proposals"]] == ["unchanged", "continue"]

        # Subset edit on shots 3 and 4 only: shot 3 starts group 2 (not group 1 of a subset).
        sub = _apply(
            client,
            pid,
            [
                {"shot_id": ids[2], "boundary": "independent"},
                {"shot_id": ids[3], "boundary": "continue"},
            ],
            base_revision=st["boundary_revision"],
        )
        assert sub.status_code == 200, sub.text
        by_id = {s["id"]: s for s in _flat_shots(sub.json()["state"])}
        assert by_id[ids[0]]["continuity_group"]["group_no"] == 1
        assert by_id[ids[1]]["continuity_group"]["group_no"] == 1
        assert by_id[ids[2]]["continuity_group"]["group_no"] == 2
        assert by_id[ids[2]]["continuity_group"]["group_index"] == 1
        assert by_id[ids[3]]["continuity_group"]["group_no"] == 2
        assert by_id[ids[3]]["continuity_group"]["group_index"] == 2
        # Shot 5 still continues from shot 4, so it belongs to group 2 as well (real reference chain).
        assert by_id[ids[4]]["continuity_group"]["group_no"] == 2

        # First shot cannot continue; batch must roll back completely including other valid items.
        cur_rev = sub.json()["state"]["boundary_revision"]
        before_s4 = by_id[ids[3]]["continuity_mode"]
        bad = _apply(
            client,
            pid,
            [
                {"shot_id": ids[0], "boundary": "continue"},
                {"shot_id": ids[3], "boundary": "independent"},
            ],
            base_revision=cur_rev,
        )
        assert bad.status_code in {409, 422}, bad.text
        assert bad.json()["detail"]["code"] == "M4_FIRST_SHOT_CANNOT_CONTINUE"
        after_bad = _state(client, pid)
        assert after_bad["boundary_revision"] == cur_rev
        assert next(s for s in _flat_shots(after_bad) if s["id"] == ids[3])["continuity_mode"] == before_s4

        prev_bad = _preview(client, pid, [{"shot_id": ids[0], "boundary": "continue"}], base_revision=cur_rev)
        assert prev_bad.status_code == 200, prev_bad.text
        assert prev_bad.json()["ok"] is False
        assert prev_bad.json()["conflicts"][0]["code"] == "M4_FIRST_SHOT_CANNOT_CONTINUE"
        assert _state(client, pid)["boundary_revision"] == cur_rev


def test_t08_read_save_matrix_matches_snapshot_jobs_and_compiled_graphs(tmp_path):
    from shine.manual4.comfy.h3_adapter import compile_m4_h3_workflow

    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, shots, _c, _s = _prepare_n_shots(client, 4)
        ids = [s["id"] for s in shots]
        res = _apply(
            client,
            pid,
            [
                {"shot_id": ids[0], "boundary": "independent"},
                {"shot_id": ids[1], "boundary": "continue"},
                {"shot_id": ids[2], "boundary": "independent"},
                {"shot_id": ids[3], "boundary": "continue"},
            ],
        )
        assert res.status_code == 200, res.text
        st = res.json()["state"]
        _freeze_all(client, pid, ids)
        st = _state(client, pid)
        flat = _flat_shots(st)
        # Expected: (reads_tail, saves_tail) = (F, T), (T, F), (F, T), (T, F).
        expected = [(False, True), (True, False), (False, True), (True, False)]
        assert [(s["continuity_group"]["reads_tail"], s["continuity_group"]["saves_tail"]) for s in flat] == expected

        run = client.post(
            f"{M4}/{pid}/production/runs",
            headers=LOCAL_ACTION_HEADERS,
            json={"scope_kind": "project", "provider": "mock", "accelerator_id": "pdd8", "resolution_scale": 1.0},
        )
        assert run.status_code in {200, 201}, run.text
        with app.state.m4_session_factory() as db:
            row = db.get(M4ProductionRun, run.json()["run"]["id"])
            jobs = db.query(M4Job).filter_by(run_id=row.id).order_by(M4Job.ordinal).all()
            jobs = sorted(jobs, key=lambda j: ids.index(j.shot_id))
            assert len(jobs) == 4
            # Mock runs do not save latent tails, so verify real-provider snapshot separately.
            proj = db.get(M4Project, pid)
            _rev, _cfg, real_items, _sha = _build_snapshot_payload(
                db,
                proj,
                scope_kind="project",
                scope_target_ids=None,
                variant_id="h3-ref2va-int8-convrot",
                accelerator_id="pdd8",
                resolution_scale=1.0,
                second_pass=None,
                upscale=None,
                seed=77,
                provider="comfyui",
            )
            for idx, (reads, saves) in enumerate(expected):
                it = real_items[idx]
                jb = jobs[idx]
                assert bool(it["latent_hold_frames"]) is reads
                assert bool(it["tail_latent"]) is saves
                assert jb.hold_overlap_frames == (39 if reads else 0)
                if reads:
                    assert jb.previous_job_id == jobs[idx - 1].id
                else:
                    assert jb.previous_job_id is None
                compiled = compile_m4_h3_workflow(
                    generation_mode="Ref2VA",
                    variant_id=it["variant_id"],
                    accelerator_id=it["accelerator_id"],
                    second_pass=None,
                    image_count=1,
                    first_frame_guide_slot=it.get("first_frame_guide_slot"),
                    hold_latent_frames=(39 if reads else None),
                    render_frames=(it.get("render_frames") if it.get("render_frames") else (209 if reads else 175)),
                    tail_latent=saves,
                )
                classes = [n.get("class_type") for n in compiled.graph.values()]
                assert ("LoadLatent" in classes) is reads
                assert ("ReplaceVideoLatentFrames" in classes) is reads
                assert ("SaveLatent" in classes) is saves
                assert "MiniMaxH3AddGuide" not in classes


def test_t10_double_submit_idempotency_key_and_stale_revision_atomicity(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, shots, _c, _s = _prepare_n_shots(client, 4)
        ids = [s["id"] for s in shots]
        st0 = _state(client, pid)
        rev0 = st0["boundary_revision"]
        changes = [{"shot_id": ids[1], "boundary": "independent"}, {"shot_id": ids[2], "boundary": "continue"}]
        r1 = _apply(client, pid, changes, base_revision=rev0, idempotency_key="batch-key-1")
        assert r1.status_code == 200, r1.text
        rev_after_1 = r1.json()["current_base_revision"]
        shot_revs_1 = {s["id"]: s["revision"] for s in _flat_shots(r1.json()["state"])}

        # Same idempotency key + same payload -> replay, no new writes.
        r2 = _apply(client, pid, changes, base_revision=rev0, idempotency_key="batch-key-1")
        assert r2.status_code == 200, r2.text
        assert r2.json()["idempotent_replay"] is True
        assert {s["id"]: s["revision"] for s in _flat_shots(r2.json()["state"])} == shot_revs_1

        # Same content without key and stale base_revision -> already-satisfied no-op.
        r3 = _apply(client, pid, changes, base_revision=rev0)
        assert r3.status_code == 200, r3.text
        assert r3.json()["already_applied"] is True
        assert {s["id"]: s["revision"] for s in _flat_shots(r3.json()["state"])} == shot_revs_1

        # Intervening external edit changes base_revision.
        ext = client.put(
            f"{M4}/{pid}/shots/{ids[3]}/render-options",
            headers=LOCAL_ACTION_HEADERS,
            json={"continuity_mode": "last_frame"},
        )
        assert ext.status_code == 200
        rev_intervening = _state(client, pid)["boundary_revision"]
        assert rev_intervening not in {rev0, rev_after_1}

        # Stale base_revision with unapplied changes -> 409, nothing applied.
        stale = _apply(
            client,
            pid,
            [{"shot_id": ids[0], "boundary": "continue"}, {"shot_id": ids[3], "boundary": "independent"}],
            base_revision=rev_after_1,
        )
        # Use shot 0 continue would trigger first-shot conflict before revision check; choose non-first unapplied pair.
        assert stale.status_code in {409, 422}
        stale2 = _apply(
            client,
            pid,
            [{"shot_id": ids[1], "boundary": "continue"}, {"shot_id": ids[3], "boundary": "independent"}],
            base_revision=rev_after_1,
        )
        assert stale2.status_code == 409, stale2.text
        assert stale2.json()["detail"]["code"] == "M4_BOUNDARY_REVISION_CONFLICT"
        st_after = _state(client, pid)
        assert st_after["boundary_revision"] == rev_intervening

        # Reusing same idempotency key with different payload -> named conflict.
        reused = _apply(client, pid, [{"shot_id": ids[1], "boundary": "independent"}], idempotency_key="batch-key-1")
        assert reused.status_code == 409
        assert reused.json()["detail"]["code"] == "M4_BOUNDARY_IDEMPOTENCY_KEY_REUSED"


def test_t11_guide_toggle_reuses_text_changes_summary_and_matches_freeze_and_graph(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, shots, _char_ver, scene_ver = _prepare_n_shots(client, 3)
        s1_id = shots[0]["id"]
        # Add opening scene image as ordinary reference via batch command.
        r_ref = _apply(
            client,
            pid,
            [
                {
                    "shot_id": s1_id,
                    "boundary": "independent",
                    "opening": {"asset_version_id": scene_ver, "placement": "reference"},
                },
            ],
        )
        assert r_ref.status_code == 200, r_ref.text
        s1_ref = next(s for s in _flat_shots(r_ref.json()["state"]) if s["id"] == s1_id)
        assert s1_ref["continuity_mode"] == "cut"
        assert s1_ref["first_frame_guide_slot"] is None
        manifest = s1_ref["reference_manifest"]
        scene_item = next(m for m in manifest if m["asset_version_id"] == scene_ver)
        scene_slot = int(scene_item["image_slot"])

        freeze = client.post(
            f"{M4}/{pid}/shots/{s1_id}/prompt/freeze",
            headers=LOCAL_ACTION_HEADERS,
            json={
                "prompt_text": (
                    "[Subject Definitions]\n<Subject 1>=林晚\n"
                    f"[Detailed Description]\n{scene_item['h3_label']} shows the study. "
                    "Lin Wan stands by the window and speaks."
                )
            },
        )
        assert freeze.status_code == 200, freeze.text
        st_frozen = _state(client, pid)
        s1_frozen = next(s for s in _flat_shots(st_frozen) if s["id"] == s1_id)
        frozen_sha = s1_frozen["frozen_prompt"]["prompt_sha256"]
        manifest_sha = s1_frozen["reference_manifest_sha256"]

        prev_off = client.post(
            f"{M4}/{pid}/production/snapshot/preview",
            headers=LOCAL_ACTION_HEADERS,
            json={"scope_kind": "shot", "scope_target_ids": [s1_id], "provider": "mock", "accelerator_id": "pdd8"},
        )
        assert prev_off.status_code in {200, 201}, prev_off.text
        # Extract preview items from response (either items_json or items).
        prev_body = prev_off.json()

        guide_change = {
            "shot_id": s1_id, "boundary": "independent",
            "opening": {"asset_version_id": scene_ver, "placement": "guide_frame_0"},
        }
        p_guide = _preview(
            client,
            pid,
            [guide_change],
            base_revision=s1_frozen["continuity_group"]["shot_key"] and st_frozen["boundary_revision"],
        )
        assert p_guide.status_code == 200, p_guide.text
        pv = p_guide.json()
        assert pv["ok"] is True
        assert pv["items"][0]["after"]["guide_slot"] == scene_slot
        assert pv["items"][0]["needs_refreeze"] is False

        r_guide = _apply(
            client,
            pid,
            [guide_change],
            base_revision=st_frozen["boundary_revision"],
        )
        assert r_guide.status_code == 200, r_guide.text
        s1_guide = next(s for s in _flat_shots(r_guide.json()["state"]) if s["id"] == s1_id)
        assert s1_guide["first_frame_guide_slot"] == scene_slot
        assert s1_guide["opening_guide"]["h3_label"] == scene_item["h3_label"]
        assert s1_guide["prompt_valid_for_run"] is True
        assert s1_guide["frozen_prompt"]["status"] == "FROZEN"
        assert s1_guide["frozen_prompt"]["prompt_sha256"] == frozen_sha
        assert s1_guide["reference_manifest_sha256"] == manifest_sha

        prev_on = client.post(
            f"{M4}/{pid}/production/snapshot/preview",
            headers=LOCAL_ACTION_HEADERS,
            json={"scope_kind": "shot", "scope_target_ids": [s1_id], "provider": "mock", "accelerator_id": "pdd8"},
        )
        assert prev_on.status_code in {200, 201}, prev_on.text
        on_snap = prev_on.json()
        off_snap = prev_body
        assert on_snap["items"][0]["first_frame_guide_slot"] == scene_slot
        assert on_snap["items"][0]["recipe_sha256"] != off_snap["items"][0]["recipe_sha256"]
        assert on_snap["snapshot_sha256"] != off_snap["snapshot_sha256"]
        assert on_snap["items"][0]["prompt_sha256"] == off_snap["items"][0]["prompt_sha256"]

        # Freeze real (non-mock provider graph hash path) production snapshot and verify graph topology.
        with app.state.m4_session_factory() as db:
            proj = db.get(M4Project, pid)
            _rev, _cfg, built_items, _snap_sha = _build_snapshot_payload(
                db,
                proj,
                scope_kind="shot",
                scope_target_ids=[s1_id],
                variant_id="h3-ref2va-int8-convrot",
                accelerator_id="pdd8",
                resolution_scale=1.0,
                second_pass=None,
                upscale=None,
                seed=77,
                provider="comfyui",
            )
            assert built_items[0]["first_frame_guide_slot"] == scene_slot
            graph_item = built_items[0]
            assert graph_item["reference_manifest_sha256"] == manifest_sha

        from shine.manual4.comfy.h3_adapter import compile_m4_h3_workflow

        compiled = compile_m4_h3_workflow(
            generation_mode="Ref2VA",
            variant_id="h3-ref2va-int8-convrot",
            accelerator_id="pdd8",
            second_pass=None,
            image_count=len([m for m in s1_guide["reference_manifest"] if m["use_as"] == "image"]),
            first_frame_guide_slot=graph_item["first_frame_guide_slot"],
            tail_latent=False,
        )
        g = compiled.graph
        guide_nodes = [n for n in g.values() if n.get("class_type") == "MiniMaxH3AddGuide"]
        assert len(guide_nodes) == 1
        expected_load_id = str(40 + scene_slot - 1)
        assert guide_nodes[0]["inputs"]["image"] == [expected_load_id, 0]
        assert guide_nodes[0]["inputs"]["frame_idx"] == 0
        # Same image is also in ref_images, so <Picture>/<Subject> numbering is unchanged.
        ref_node = next(n for n in g.values() if n.get("class_type") == "MiniMaxH3ReferenceToVideo")
        ref_inputs = ref_node["inputs"]
        linked_image_nodes = [
            str(v[0]) for k, v in ref_inputs.items()
            if str(k).startswith("ref_images.") and isinstance(v, list)
        ]
        assert len(linked_image_nodes) == len([m for m in s1_guide["reference_manifest"] if m["use_as"] == "image"])
        assert expected_load_id in linked_image_nodes
        # Only one guider positive source, and it is the AddGuide node, not a second upload.
        guider = next(n for n in g.values() if n.get("class_type") == "BasicGuider")
        add_id = next(k for k, n in g.items() if n.get("class_type") == "MiniMaxH3AddGuide")
        assert guider["inputs"]["conditioning"] == [add_id, 0]

        # Toggle back to reference: same text and manifest digest, guide gone, new recipe summary.
        r_back = _apply(
            client,
            pid,
            [{"shot_id": s1_id, "opening": {"asset_version_id": scene_ver, "placement": "reference"}}],
            base_revision=r_guide.json()["current_base_revision"],
        )
        assert r_back.status_code == 200, r_back.text
        s1_back = next(s for s in _flat_shots(r_back.json()["state"]) if s["id"] == s1_id)
        assert s1_back["first_frame_guide_slot"] is None
        assert s1_back["prompt_valid_for_run"] is True
        assert s1_back["frozen_prompt"]["prompt_sha256"] == frozen_sha
        assert s1_back["reference_manifest_sha256"] == manifest_sha
        assert s1_back["reference_manifest"] == s1_frozen["reference_manifest"]


def test_t07_guide_conflicts_with_tail_hold_and_pika6_rejected_with_shot_code(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, shots, _c, scene_ver = _prepare_n_shots(client, 3)
        ids = [s["id"] for s in shots]
        # Bind scene as ordinary reference on shot 2 first.
        b = _apply(
            client,
            pid,
            [{"shot_id": ids[1], "opening": {"asset_version_id": scene_ver, "placement": "reference"}}],
        )
        assert b.status_code == 200, b.text
        _freeze_all(client, pid, [ids[1]])
        rev_before_conf = _state(client, pid)["boundary_revision"]

        conflict = _apply(
            client,
            pid,
            [
                {"shot_id": ids[2], "boundary": "independent"},
                {
                    "shot_id": ids[1],
                    "boundary": "continue",
                    "opening": {"asset_version_id": scene_ver, "placement": "guide_frame_0"},
                },
            ],
        )
        assert conflict.status_code in {409, 422}, conflict.text
        detail = conflict.json()["detail"]
        assert detail["code"] == "M4_GUIDE_CONFLICTS_WITH_TAIL_HOLD"
        codes = [c["code"] for c in detail["conflicts"]]
        assert "M4_GUIDE_CONFLICTS_WITH_TAIL_HOLD" in codes
        # Atomic: nothing changed at all (including shot 3's separate request).
        st = _state(client, pid)
        assert st["boundary_revision"] == rev_before_conf

        # Put guide on independent shot 1 via valid scene binding.
        ok = _apply(
            client,
            pid,
            [
                {
                    "shot_id": ids[0],
                    "boundary": "independent",
                    "opening": {"asset_version_id": scene_ver, "placement": "guide_frame_0"},
                },
            ],
        )
        assert ok.status_code == 200, ok.text
        _freeze_all(client, pid, [ids[0]])
        pika = client.post(
            f"{M4}/{pid}/production/snapshot/preview",
            headers=LOCAL_ACTION_HEADERS,
            json={
                "scope_kind": "shot",
                "scope_target_ids": [ids[0]],
                "provider": "comfyui",
                "accelerator_id": "pika6",
            },
        )
        assert pika.status_code == 422, pika.text
        assert pika.json()["detail"]["code"] == "PIKA_REF2VA_UNSUPPORTED"
        assert "shot_code" in pika.json()["detail"]


def test_multiple_first_frame_candidates_conflict_and_single_batch_unbind_fixes(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, shots, char_ver, scene_ver = _prepare_n_shots(client, 2)
        s1_id = shots[0]["id"]
        b = _apply(
            client,
            pid,
            [{"shot_id": s1_id, "opening": {"asset_version_id": scene_ver, "placement": "reference"}}],
        )
        assert b.status_code == 200, b.text
        # Deliberately write two first_frame roles via legacy endpoint (bypasses batch dedupe).
        _freeze_all(client, pid, [s1_id])
        opt = client.put(
            f"{M4}/{pid}/shots/{s1_id}/render-options",
            headers=LOCAL_ACTION_HEADERS,
            json={"frame_roles": {char_ver: "first_frame", scene_ver: "first_frame"}},
        )
        assert opt.status_code == 200, opt.text
        st = _state(client, pid)
        s1 = next(s for s in _flat_shots(st) if s["id"] == s1_id)
        assert s1["first_frame_guide_slot"] is None
        assert s1["opening_guide"]["conflict"]["code"] == "M4_GUIDE_MULTIPLE_CANDIDATES"
        prev = client.post(
            f"{M4}/{pid}/production/snapshot/preview",
            headers=LOCAL_ACTION_HEADERS,
            json={"scope_kind": "shot", "scope_target_ids": [s1_id], "provider": "mock", "accelerator_id": "pdd8"},
        )
        assert prev.status_code == 422
        assert prev.json()["detail"]["code"] == "M4_GUIDE_MULTIPLE_CANDIDATES"

        # Explicit opening placement picks one winner and clears the competing first_frame role.
        fixed = _apply(
            client,
            pid,
            [{"shot_id": s1_id, "opening": {"asset_version_id": scene_ver, "placement": "guide_frame_0"}}],
        )
        assert fixed.status_code == 200, fixed.text
        s1_fixed = next(s for s in _flat_shots(fixed.json()["state"]) if s["id"] == s1_id)
        assert s1_fixed["opening_guide"]["conflict"] is None
        assert s1_fixed["frame_roles"] == {scene_ver: "first_frame"}

        # Remove guide only, preserving other bindings.
        removed = _apply(
            client,
            pid,
            [{"shot_id": s1_id, "opening": {"asset_version_id": scene_ver, "placement": "remove"}}],
            base_revision=fixed.json()["current_base_revision"],
        )
        assert removed.status_code == 200, removed.text
        s1_rem = next(s for s in _flat_shots(removed.json()["state"]) if s["id"] == s1_id)
        assert s1_rem["first_frame_guide_slot"] is None
        assert s1_rem["opening_guide"]["requested_placement"] == "reference"
        assert scene_ver in [
            m["asset_version_id"] for m in s1_rem["reference_manifest"] if not m.get("is_continuity_slot")
        ]


def test_delivery_overlap_trim_only_when_actual_source_job_precedes_in_edl(tmp_path):
    from shine.manual4.delivery.service import assemble_episode_delivery

    app, data_dir = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, shots, _c, _s = _prepare_n_shots(client, 3)
        ids = [s["id"] for s in shots]
        # Shot 2 continues from shot 1; shot 3 is independent.
        b = _apply(
            client,
            pid,
            [
                {"shot_id": ids[0], "boundary": "independent"},
                {"shot_id": ids[1], "boundary": "continue"},
                {"shot_id": ids[2], "boundary": "independent"},
            ],
        )
        assert b.status_code == 200, b.text
        _freeze_all(client, pid, ids)
        run = client.post(
            f"{M4}/{pid}/production/runs",
            headers=LOCAL_ACTION_HEADERS,
            json={"scope_kind": "project", "provider": "mock", "accelerator_id": "pdd8"},
        )
        assert run.status_code in {200, 201}, run.text
        with app.state.m4_session_factory() as db:
            proj = db.get(M4Project, pid)
            run_row = db.get(M4ProductionRun, run.json()["run"]["id"])
            ep_id = run_row.episode_id if hasattr(run_row, "episode_id") and run_row.episode_id else None
            jobs = db.query(M4Job).filter_by(run_id=run_row.id).order_by(M4Job.ordinal).all()
            jobs = sorted(jobs, key=lambda j: ids.index(j.shot_id))
            ep_id = jobs[0].episode_id
            for idx, j in enumerate(jobs):
                j.status = "PASSED"
                j.output_storage_path = f"fake/job{idx}.mp4"
                j.output_sha256 = f"{idx + 1}" * 64
                j.measured_duration_s = 7.2917
                j.measured_width = 1344
                j.measured_height = 768
                j.hold_overlap_frames = 39 if idx == 1 else 0
            jobs[1].previous_job_id = jobs[0].id
            db.commit()

            captured: list[Any] = []

            def _stub(episode_code, clips, **_kw):
                captured.append(list(clips))
                return {"bytes": b"delivered-mkv", "is_mock": True}

            # 1. Full chain in order: j2 (index 1) trims its 39-frame held head; independent s3 does not.
            assemble_episode_delivery(
                db, data_dir, proj, ep_id, actor="tester",
                shot_ids=ids, job_overrides={ids[i]: jobs[i].id for i in range(3)},
                assembler_stub=_stub,
            )
            clips1 = captured[-1]
            assert [round(c.in_s, 6) for c in clips1] == [0.0, round(39 / 24.0, 6), 0.0]

            # 2. Subset containing only shot 2 without its source job before it -> must NOT cut its head.
            assemble_episode_delivery(
                db, data_dir, proj, ep_id, actor="tester",
                shot_ids=[ids[1]], job_overrides={ids[1]: jobs[1].id},
                assembler_stub=_stub,
            )
            assert captured[-1][0].in_s == 0.0

            # 3. Reordered so shot 2 is preceded by shot 3 (not its source job) -> must NOT cut its head.
            assemble_episode_delivery(
                db, data_dir, proj, ep_id, actor="tester",
                shot_ids=[ids[2], ids[1], ids[0]],
                job_overrides={ids[i]: jobs[i].id for i in range(3)},
                assembler_stub=_stub,
            )
            clips3 = captured[-1]
            assert clips3[0].in_s == 0.0  # shot 3 independent
            assert clips3[1].in_s == 0.0  # shot 2 not preceded by its source j1


def test_boundary_suggest_is_read_only_and_feeds_the_same_conversion(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, shots, _c, _s = _prepare_n_shots(client, 7)
        ids = [s["id"] for s in shots]
        suggest = lambda body: client.post(  # noqa: E731
            f"{M4}/{pid}/shots/boundary-suggest", headers=LOCAL_ACTION_HEADERS, json=body
        )

        # 整集、每 2 镜一个新组：集首天然是组首，建议只给意向，不写任何状态。
        r = suggest({"group_size": 2})
        assert r.status_code == 200, r.text
        sug = r.json()
        assert [p["boundary"] for p in sug["proposals"]] == [
            "independent", "continue", "independent", "continue", "independent", "continue", "independent",
        ]
        assert [p["shot_id"] for p in sug["proposals"]] == ids
        assert sug["proposals"][0]["is_episode_first"] is True
        assert sug["proposals"][0]["current_mode"] == "cut"
        assert "天然是新组首" in sug["proposals"][0]["reason"]
        assert sug["group_size"] == 2
        st0 = _state(client, pid)
        assert [s["continuity_mode"] for s in _flat_shots(st0)] == ["cut"] * 7
        assert sug["base_revision"] == st0["boundary_revision"]

        # 圈选第 2–7 镜按 3 镜一组：第 2、5 镜起新组，其余留在组内。
        r = suggest({"shot_ids": ids[1:], "group_size": 3})
        assert [p["boundary"] for p in r.json()["proposals"]] == [
            "independent", "continue", "continue", "independent", "continue", "continue",
        ]
        # 圈选之外的镜头不在建议里；超出 1–12 的组大小由请求体校验具名拒绝，不静默改写。
        assert len(suggest({"shot_ids": ids[1:]}).json()["proposals"]) == 6
        assert suggest({"shot_ids": ids[1:], "group_size": 99}).status_code == 422
        assert suggest({"shot_ids": ids[1:], "group_size": 0}).status_code == 422

        # 用户显式选定的同场参考切不被替换，仍占一个镜位。
        opt = client.put(
            f"{M4}/{pid}/shots/{ids[2]}/render-options",
            headers=LOCAL_ACTION_HEADERS,
            json={"continuity_mode": "same_scene_cut", "anchor_shot_id": ids[0]},
        )
        assert opt.status_code == 200, opt.text
        r = suggest({"group_size": 2})
        props = r.json()["proposals"]
        assert props[2]["boundary"] == "unchanged" and props[2]["current_mode"] == "same_scene_cut"
        assert props[3]["boundary"] == "continue"

        # 建议喂给同一套预览：没有冲突；同场参考切不读尾段，自己是一个（非干净的）组首。
        changes = [{"shot_id": p["shot_id"], "boundary": p["boundary"]} for p in props]
        pv = _preview(client, pid, changes, base_revision=r.json()["base_revision"])
        assert pv.status_code == 200, pv.text
        assert pv.json()["conflicts"] == []
        groups = {g["shot_key"]: g for g in pv.json()["groups_after"]}
        assert [groups[i]["group_no"] for i in ids] == [1, 1, 2, 2, 3, 3, 4]
        assert groups[ids[2]]["is_group_start"] is True and groups[ids[2]]["clean_independent"] is False
        assert _state(client, pid)["boundary_revision"] == r.json()["base_revision"]
        ap = _apply(client, pid, changes, base_revision=r.json()["base_revision"])
        assert ap.status_code == 200, ap.text
        body = ap.json()
        # 只有第 2、4、6 镜真的从独立改成续接；本来就是独立起拍的镜头等价不写。
        assert body["applied_count"] == 3
        assert sorted(i["shot_id"] for i in body["items"] if i["changed"]) == sorted(
            [ids[1], ids[3], ids[5]]
        )
        after = {s["id"]: s for s in _flat_shots(body["state"])}
        assert [after[i]["continuity_mode"] for i in ids] == [
            "cut", "last_frame", "same_scene_cut", "last_frame", "cut", "last_frame", "cut",
        ]
        assert [after[i]["continuity_group"]["group_no"] for i in ids] == [1, 1, 2, 2, 3, 3, 4]


def _shot(state: dict[str, Any], shot_id: str) -> dict[str, Any]:
    return next(s for s in _flat_shots(state) if s["id"] == shot_id)


def test_t06_unbinding_a_first_frame_picture_takes_its_role_with_it(tmp_path):
    """A picture that leaves the shot must not keep pointing at a first-frame role: the role goes with it."""
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, shots, char_ver, scene_ver = _prepare_n_shots(client, 3)
        sid = shots[0]["id"]
        guided = _apply(client, pid, [{
            "shot_id": sid, "boundary": "independent",
            "opening": {"asset_version_id": scene_ver, "placement": "guide_frame_0"},
        }])
        assert guided.status_code == 200, guided.text
        shot = _shot(guided.json()["state"], sid)
        assert shot["first_frame_guide_slot"] is not None
        assert shot["opening_guide"]["slot"] is not None and shot["opening_guide"]["conflict"] is None

        unbound = client.put(
            f"{M4}/{pid}/shots/{sid}/bindings",
            headers=LOCAL_ACTION_HEADERS,
            json={"bindings": [{"asset_version_id": char_ver, "use_as": "image", "role_label": "林晚"}]},
        )
        assert unbound.status_code == 200, unbound.text
        shot = _shot(_state(client, pid), sid)
        assert shot["first_frame_guide_slot"] is None
        assert shot["opening_guide"]["conflict"] is None
        assert shot["opening_guide"]["requested_placement"] == "reference"
        with client.app.state.m4_session_factory() as db:
            span = db.query(M4Shot).filter_by(id=sid).one().source_span or {}
        assert not span.get("frame_roles"), span


def test_t06_a_dangling_first_frame_intent_is_named_never_rendered_as_plain(tmp_path):
    """Should the role outlive its picture anyway, the take is refused by name instead of
    quietly coming back without the guide the person asked for."""
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, shots, _char_ver, scene_ver = _prepare_n_shots(client, 3)
        sid = shots[0]["id"]
        _freeze_all(client, pid, [sid])
        with client.app.state.m4_session_factory() as db:
            row = db.query(M4Shot).filter_by(id=sid).one()
            span = dict(row.source_span or {})
            span["frame_roles"] = {scene_ver: "first_frame"}
            row.source_span = span
            db.commit()
        shot = _shot(_state(client, pid), sid)
        assert shot["first_frame_guide_slot"] is None
        conflict = shot["opening_guide"]["conflict"]
        assert conflict["code"] == "M4_GUIDE_ASSET_UNBOUND"
        assert conflict["missing_asset_version_ids"] == [scene_ver]
        preview = client.post(
            f"{M4}/{pid}/production/snapshot/preview",
            headers=LOCAL_ACTION_HEADERS,
            json={"scope_kind": "shot", "scope_target_ids": [sid], "provider": "mock", "accelerator_id": "pdd8"},
        )
        assert preview.status_code == 422, preview.text
        assert preview.json()["detail"]["code"] == "M4_GUIDE_ASSET_UNBOUND"
        assert preview.json()["detail"]["shot_code"] == shot["shot_code"]

        # Binding the very picture back is one way out: the guide is exactly where it would have been.
        back = client.put(
            f"{M4}/{pid}/shots/{sid}/bindings",
            headers=LOCAL_ACTION_HEADERS,
            json={"bindings": [
                {"asset_version_id": _char_ver, "use_as": "image", "role_label": "林晚"},
                {"asset_version_id": scene_ver, "use_as": "image", "role_label": "开场图"},
            ]},
        )
        assert back.status_code == 200, back.text
        shot = _shot(_state(client, pid), sid)
        assert shot["opening_guide"]["conflict"] is None
        assert shot["opening_guide"]["slot"] == shot["first_frame_guide_slot"] == 2
        # Giving the intent up is the other: the same pictures, an ordinary shot.
        released = client.put(
            f"{M4}/{pid}/shots/{sid}/render-options",
            headers=LOCAL_ACTION_HEADERS,
            json={"frame_roles": {scene_ver: None}},
        )
        assert released.status_code == 200, released.text
        shot = _shot(_state(client, pid), sid)
        assert shot["opening_guide"]["conflict"] is None and shot["first_frame_guide_slot"] is None
