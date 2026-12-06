"""F3 tests: 7-stage & 4-stage FL2VA integration, mode override, FrameRole binding, and isolation."""

from __future__ import annotations

import hashlib

import pytest

from shine.comfy.graph_compiler import FL2VA_DEFAULT_ACCELERATOR_ID, FL2VA_VARIANT_ID
from shine.comfyops import setup_summary
from shine.schemas import CreateJob, GenerationMode, RenderProvider
from shine.services import make_render_request
from tests.conftest import (
    asset_decision,
    create_project,
    create_shot,
    freeze_style,
    upload_asset,
)

pytestmark = pytest.mark.integration

LOCAL = {"X-Shine-Local-Action": "1"}


def _stub_fl2va_ready(monkeypatch, ready: bool):
    monkeypatch.setattr(
        setup_summary,
        "fl2va_machine_readiness",
        lambda *a, **kw: {
            "available": ready,
            "status": "READY" if ready else "OPTIONAL_UNCONFIGURED",
            "downloaded_bytes": 0,
            "unet_present": ready,
            "unet_path": None,
            "node_available": ready,
            "accelerators": {
                "fl2v-turbo-8step": {"available": ready, "missing_weights": [] if ready else ["fl2v_8step"]},
                "fl2v-turbo-4step": {"available": ready, "missing_weights": [] if ready else ["fl2v_4step"]},
                "native-50": {"available": ready, "missing_weights": []},
            },
            "missing_nodes": [] if ready else [],
            "missing_weights": [] if ready else ["minimax_h3_fl2va_pruned_int8_convrot.safetensors"],
            "blockers": [] if ready else [{"code": "FL2VA_WEIGHTS_MISSING", "detail": "missing"}],
        },
    )


def test_f3_seven_stage_empty_scene_auto_routes_to_i2va_and_freezes_fl2va_graph(studio, monkeypatch):
    client, factory, _tmp, settings = studio
    _stub_fl2va_ready(monkeypatch, True)

    project_id = create_project(client, "FL2VA 七阶联调")
    style = freeze_style(client, project_id)
    scene_asset = upload_asset(client, project_id, kind="image", role="scene", filename="ancient_courtyard.png")
    asset_decision(client, scene_asset["id"], "approve")
    asset_decision(client, scene_asset["id"], "lock")
    shot = create_shot(
        client,
        project_id,
        style["id"],
        beat="Empty ancient courtyard with drifting morning mist.",
        characters=[],
    )
    resp_bind = client.put(
        f"/api/v1/shots/{shot['id']}/bindings",
        headers=LOCAL,
        json={"bindings": [{"asset_id": scene_asset["id"], "use_as": "picture", "role": "location", "ordinal": 0}]},
    )
    assert resp_bind.status_code == 200, resp_bind.text

    # 1. Prompt view automatically resolves to I2VA with reason
    preview = client.get(f"/api/v1/projects/{project_id}/director/storyboard/shots/{shot['id']}/prompt")
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["mode"] == "I2VA"
    assert body["generation_mode_override"] == "auto"
    assert body["mode_resolution"]["reason_code"] == "AUTO_EMPTY_SCENE_I2VA"
    assert (
        "preserve the exact framing, architecture, color temperature, and lighting of <Picture 1>"
        in body["prompt"]
    )
    assert "Performers act with closed mouths" not in body["prompt"]

    # 2. make_render_request with strategy freezes FL2VA variant + fl2v-turbo-8step graph
    with factory() as db:
        from shine.models import Shot
        from shine.strategy import DEFAULT_STRATEGY

        shot_row = db.get(Shot, shot["id"])
        req, _assets, meta = make_render_request(
            db,
            shot_row.project,
            shot_row,
            CreateJob(
                shot_id=shot["id"],
                provider=RenderProvider.COMFYUI,
                strategy=DEFAULT_STRATEGY.model_dump(mode="json"),
            ),
            settings=settings,
            require_ref2va=True,
        )
        assert req.generation_mode == GenerationMode.I2VA
        assert req.strategy["generation_mode"] == "I2VA"
        assert req.strategy["model_variant_id"] == FL2VA_VARIANT_ID
        assert req.strategy["accelerator_id"] == FL2VA_DEFAULT_ACCELERATOR_ID
        assert req.workflow_profile_hash
        assert meta["mode_resolution"]["mode"] == "I2VA"

    # 3. Manual override back to Ref2VA via PUT /generation-mode works immediately
    override = client.put(
        f"/api/v1/projects/{project_id}/director/storyboard/shots/{shot['id']}/generation-mode",
        headers=LOCAL,
        json={"generation_mode_override": "Ref2VA"},
    )
    assert override.status_code == 200, override.text
    ov_body = override.json()
    assert ov_body["generation_mode_override"] == "Ref2VA"
    assert ov_body["mode"] == "Ref2VA"
    assert ov_body["mode_resolution"]["reason_code"] == "USER_SELECTED_REF2VA"

    # 4. Manual override to I2VA when local FL2VA is missing -> blocked with STRATEGY_BLOCKED (no silent downgrade)
    _stub_fl2va_ready(monkeypatch, False)
    blocked = client.put(
        f"/api/v1/projects/{project_id}/director/storyboard/shots/{shot['id']}/generation-mode",
        headers=LOCAL,
        json={"generation_mode_override": "I2VA"},
    )
    assert blocked.status_code == 200, blocked.text
    b_body = blocked.json()
    assert b_body["blocked"]["code"] == "STRATEGY_BLOCKED"


def test_f3_manual4_mode_override_frame_roles_and_snapshot_compilation(studio, monkeypatch):
    client, _factory, _tmp, _settings = studio
    _stub_fl2va_ready(monkeypatch, True)

    # Create Manual4 project and import minimal 1-shot storyboard
    p_res = client.post(
        "/api/v1/platform/manual4-projects",
        headers=LOCAL,
        json={"title": "FL2VA 四阶联调", "max_shot_seconds": 15.0},
    )
    assert p_res.status_code == 201, p_res.text
    pid = p_res.json()["id"]

    sb_text = "第1集：空镜实测（目标总时长：5s）\n第1镜（5s）：清晨石阶庭院空镜，薄雾缓慢飘过。\n场景：古庭院\n"
    imp = client.post(
        f"/api/v1/manual4/projects/{pid}/storyboard/import",
        headers=LOCAL,
        data={"text": sb_text, "filename": "plan.txt"},
    )
    assert imp.status_code in (200, 201), imp.text
    conf = client.post(
        f"/api/v1/manual4/projects/{pid}/storyboard/confirm",
        headers=LOCAL,
        json={"acknowledge_duration_mismatch": False},
    )
    assert conf.status_code == 200, conf.text

    # Upload & promote two scene plates (first + last frame)
    png_header = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
    up1 = client.post(
        f"/api/v1/manual4/projects/{pid}/assets/upload",
        headers=LOCAL,
        data={"family": "scene", "entity_name": "古庭院首帧"},
        files={"file": ("first.png", png_header + b"1", "image/png")},
    )
    assert up1.status_code in (200, 201), up1.text
    ver1 = up1.json()["asset"]["id"]
    up2 = client.post(
        f"/api/v1/manual4/projects/{pid}/assets/upload",
        headers=LOCAL,
        data={"family": "scene", "entity_name": "古庭院尾帧"},
        files={"file": ("last.png", png_header + b"2", "image/png")},
    )
    assert up2.status_code in (200, 201), up2.text
    ver2 = up2.json()["asset"]["id"]
    for vid in (ver1, ver2):
        pr = client.post(f"/api/v1/manual4/projects/{pid}/assets/{vid}/promote", headers=LOCAL, json={})
        assert pr.status_code == 200, pr.text

    st = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
    shot_id = st["episodes"][0]["shots"][0]["id"]

    # Bind both images to the shot and tag first_frame / last_frame
    b_res = client.put(
        f"/api/v1/manual4/projects/{pid}/shots/{shot_id}/bindings",
        headers=LOCAL,
        json={
            "bindings": [
                {"asset_version_id": ver1, "use_as": "image", "role_label": "首帧"},
                {"asset_version_id": ver2, "use_as": "image", "role_label": "尾帧"},
            ]
        },
    )
    assert b_res.status_code == 200, b_res.text

    opt_res = client.put(
        f"/api/v1/manual4/projects/{pid}/shots/{shot_id}/render-options",
        headers=LOCAL,
        json={
            "generation_mode_override": "auto",
            "frame_roles": {ver1: "first_frame", ver2: "last_frame"},
        },
    )
    assert opt_res.status_code == 200, opt_res.text
    shot_state = opt_res.json()["state"]["episodes"][0]["shots"][0]
    assert shot_state["resolved_generation_mode"] == "FL2VA"
    assert shot_state["mode_resolution"]["reason_code"] == "AUTO_EXPLICIT_FIRST_LAST_FL2VA"
    assert shot_state["frame_roles"] == {ver1: "first_frame", ver2: "last_frame"}

    # Freeze prompt and preview execution snapshot -> freezes FL2VA variant + fl2v-turbo-8step
    draft_prompt = (
        "How the reference pictures align with the target video — "
        "Picture 1 (from Shot 1) aligns with the 0.00-second mark of the target video; "
        "Picture 2 (from Shot 1) aligns with the 5.00-second mark of the target video.\n\n"
        "integrated_multimodal_description: [Shot 1] Smooth dolly transition from <Picture 1> to <Picture 2>.\n"
        "overall_soundscape: Gentle courtyard wind ambience; no dialogue.\n"
        "non_diegetic_music: N/A"
    )
    dr = client.put(
        f"/api/v1/manual4/projects/{pid}/shots/{shot_id}/prompt/draft",
        headers=LOCAL,
        json={"prompt_text": draft_prompt},
    )
    assert dr.status_code == 200, dr.text
    fr = client.post(f"/api/v1/manual4/projects/{pid}/shots/{shot_id}/prompt/freeze", headers=LOCAL)
    assert fr.status_code == 200, fr.text

    snap = client.post(
        f"/api/v1/manual4/projects/{pid}/production/snapshot/preview",
        headers=LOCAL,
        json={
            "scope_kind": "shot",
            "scope_target_ids": [shot_id],
            "provider": "comfyui",
            "accelerator_id": "native20",
        },
    )
    assert snap.status_code == 200, snap.text
    item = snap.json()["items"][0]
    assert item["generation_mode"] == "FL2VA"
    assert item["variant_id"] == FL2VA_VARIANT_ID
    assert item["accelerator_id"] == FL2VA_DEFAULT_ACCELERATOR_ID
    assert hashlib.sha256(draft_prompt.encode("utf-8")).hexdigest() == item["prompt_sha256"]
