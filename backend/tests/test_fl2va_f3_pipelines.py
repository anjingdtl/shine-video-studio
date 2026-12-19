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


def test_f3_manual4_fl2va_bridges_next_first_frame_on_a_cut_shot_end_to_end(studio, monkeypatch):
    """The tail-frame bridge belongs to a shot that starts on a cut.

    A shot that continues the previous one holds that take's own tail in Ref2VA, so a keyframe
    mode on it is refused by name instead of silently dropping the continuation.
    """
    import shutil
    import subprocess

    from shine.manual4.materials.probe import make_mp4_fixture
    from shine.manual4.worker import execute_next_m4_run

    client, plat_factory, tmp_path, settings = studio
    _stub_fl2va_ready(monkeypatch, True)

    p_res = client.post(
        "/api/v1/platform/manual4-projects",
        headers=LOCAL,
        json={"title": "FL2VA 后镜首帧桥接", "max_shot_seconds": 15.0},
    )
    assert p_res.status_code == 201, p_res.text
    pid = p_res.json()["id"]

    sb_text = (
        "第1集：异化转场（目标总时长：15s）\n"
        "第1镜（5s）：演武场青石台上女剑侠收剑凝望。\n人物：女剑侠\n"
        "第2镜（5s）：纯白光波横扫演武场，天地瞬息化为仙界云海。\n人物：女剑侠\n"
        "第3镜（5s）：汉白玉天坛之上女剑侠立于万丈云海间。\n人物：女剑侠\n"
    )
    assert client.post(
        f"/api/v1/manual4/projects/{pid}/storyboard/import",
        headers=LOCAL,
        data={"text": sb_text, "filename": "plan.txt"},
    ).status_code in (200, 201)
    assert client.post(
        f"/api/v1/manual4/projects/{pid}/storyboard/confirm",
        headers=LOCAL,
        json={"acknowledge_duration_mismatch": False},
    ).status_code == 200

    png_header = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
    up = client.post(
        f"/api/v1/manual4/projects/{pid}/assets/upload",
        headers=LOCAL,
        data={"family": "character", "entity_name": "女剑侠"},
        files={"file": ("hero.png", png_header + b"hero", "image/png")},
    )
    assert up.status_code in (200, 201), up.text
    ver_id = up.json()["asset"]["id"]
    prom = client.post(f"/api/v1/manual4/projects/{pid}/assets/{ver_id}/promote", headers=LOCAL, json={})
    assert prom.status_code == 200, prom.text

    st = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
    s1, s2, s3 = st["episodes"][0]["shots"]

    for sh in (s1, s2, s3):
        assert client.put(
            f"/api/v1/manual4/projects/{pid}/shots/{sh['id']}/bindings",
            headers=LOCAL,
            json={"bindings": [{"asset_version_id": ver_id, "use_as": "image", "role_label": "女剑侠"}]},
        ).status_code == 200
        assert client.put(
            f"/api/v1/manual4/projects/{pid}/shots/{sh['id']}/prompt/draft",
            headers=LOCAL,
            json={"prompt_text": f"integrated_multimodal_description: [Shot] <Subject 1> {sh['summary']}"},
        ).status_code == 200
        fr_sh = client.post(f"/api/v1/manual4/projects/{pid}/shots/{sh['id']}/prompt/freeze", headers=LOCAL)
        assert fr_sh.status_code == 200, fr_sh.text

    options = f"/api/v1/manual4/projects/{pid}/shots/{s2['id']}/render-options"

    def _s2(response):
        assert response.status_code == 200, response.text
        return response.json()["state"]["episodes"][0]["shots"][1]

    # A shot that continues the previous one cannot be taken in a keyframe mode, and its tail
    # frame cannot be pinned onto the next shot's first frame.
    held = _s2(client.put(options, headers=LOCAL, json={
        "continuity_mode": "last_frame", "generation_mode_override": "FL2VA",
    }))
    assert held["mode_resolution"]["blocked_code"] == "LATENT_HOLD_REQUIRES_REF2VA"
    pinned = _s2(client.put(options, headers=LOCAL, json={
        "continuity_mode": "last_frame", "generation_mode_override": "auto",
        "tail_continuity_mode": "next_first_frame",
    }))
    assert pinned["mode_resolution"]["blocked_code"] == "TAIL_FRAME_ANCHOR_UNSUPPORTED_WITH_LATENT_HOLD"
    assert pinned["mode_resolution"]["holds_tail_latent"] is True

    # On a shot that starts on a cut, the take only has to end on the next shot's first frame:
    # that is the official last-frame-only configuration, not a first+last pair.
    s2_before = _s2(client.put(options, headers=LOCAL, json={
        "continuity_mode": "cut", "generation_mode_override": "L2VA",
        "tail_continuity_mode": "next_first_frame",
    }))
    assert s2_before["next_first_frame_source"]["has_next_shot"] is True
    assert s2_before["next_first_frame_source"]["available"] is False
    assert s2_before["next_first_frame_source"]["shot_code"] == s3["shot_code"]
    assert s2_before["mode_resolution"]["blocked_code"] == "FL2VA_FRAME_SLOT_MISSING"
    assert s2_before["mode_resolution"]["uses_continuity_first_frame"] is False
    assert s2_before["mode_resolution"]["uses_continuity_last_frame"] is False

    # Re-freeze s2 prompt after continuity_mode change
    assert client.post(
        f"/api/v1/manual4/projects/{pid}/shots/{s2['id']}/prompt/freeze",
        headers=LOCAL,
        json={"prompt_text": f"integrated_multimodal_description: [Shot] {s2['summary']}"},
    ).status_code == 200

    # Produce s1 and s3 first using decodable FFmpeg MP4s (or fixture + stubbed extractor if ffmpeg absent)
    m4_root = client.app.state.m4_root
    m4_factory = client.app.state.m4_session_factory
    run_13 = client.post(
        f"/api/v1/manual4/projects/{pid}/production/runs",
        headers=LOCAL,
        json={"scope_kind": "shot", "scope_target_ids": [s1["id"], s3["id"]], "provider": "mock"},
    )
    assert run_13.status_code == 201, run_13.text
    ffmpeg_bin = shutil.which("ffmpeg")
    if ffmpeg_bin:
        def _make_real_mp4(name: str, color: str) -> bytes:
            out_p = tmp_path / name
            cmd = [
                ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", f"color=c={color}:s=320x180:r=24:d=5",
                "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
                "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                str(out_p),
            ]
            assert subprocess.run(cmd, check=False).returncode == 0
            return out_p.read_bytes()
        s1_bytes = _make_real_mp4("s1.mp4", "navy")
        s3_bytes = _make_real_mp4("s3.mp4", "white")
    else:
        s1_bytes = make_mp4_fixture(duration_s=5.0, width=320, height=180, fps=24)
        s3_bytes = make_mp4_fixture(duration_s=5.0, width=320, height=180, fps=24)
        from shine.manual4 import worker as m4_worker

        def _fake_extract(tag: bytes):
            def _fn(_v, out, **_kw):
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(png_header + tag)
                return out
            return _fn

        monkeypatch.setattr(m4_worker, "extract_first_frame_png", _fake_extract(b"F"))
    mp4_by_code = {s1["shot_code"]: s1_bytes, s3["shot_code"]: s3_bytes}
    res_13 = execute_next_m4_run(
        plat_factory,
        m4_factory,
        settings,
        m4_root,
        worker_id="w-fl2va-test",
        video_stub=lambda *, shot_code, **_kw: {"bytes": mp4_by_code[shot_code], "is_mock": True},
    )
    assert res_13 is not None

    # Now s3 has a current PASSED video, so s2's last frame is s3's first frame.
    st_after = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
    s2_after = st_after["episodes"][0]["shots"][1]
    s3_job_id = st_after["episodes"][0]["shots"][2]["latest_job"]["id"]
    assert s2_after["next_first_frame_source"]["available"] is True
    assert s2_after["next_first_frame_source"]["job_id"] == s3_job_id
    assert s2_after["mode_resolution"]["blocked_code"] is None
    assert s2_after["mode_resolution"]["uses_continuity_first_frame"] is False
    assert s2_after["mode_resolution"]["uses_continuity_last_frame"] is True

    # Manual opt-out ("off") restores FL2VA_FRAME_SLOT_MISSING block
    opt_off = client.put(
        f"/api/v1/manual4/projects/{pid}/shots/{s2['id']}/render-options",
        headers=LOCAL,
        json={"tail_continuity_mode": "off"},
    ).json()["state"]["episodes"][0]["shots"][1]
    assert opt_off["tail_continuity_mode"] == "off"
    assert opt_off["mode_resolution"]["blocked_code"] == "FL2VA_FRAME_SLOT_MISSING"

    # Automatic routing never drops a bound character reference for a keyframe mode: this shot
    # still binds one, so it stays Ref2VA.  The bridge is the explicit choice made above.
    opt_manual = client.put(
        f"/api/v1/manual4/projects/{pid}/shots/{s2['id']}/render-options",
        headers=LOCAL,
        json={"generation_mode_override": "auto", "tail_continuity_mode": "next_first_frame"},
    ).json()["state"]["episodes"][0]["shots"][1]
    assert opt_manual["tail_continuity_mode"] == "next_first_frame"
    assert opt_manual["resolved_generation_mode"] == "Ref2VA"
    assert opt_manual["mode_resolution"]["holds_tail_latent"] is False
    back_to_keyframe = client.put(
        f"/api/v1/manual4/projects/{pid}/shots/{s2['id']}/render-options",
        headers=LOCAL,
        json={"generation_mode_override": "L2VA"},
    ).json()["state"]["episodes"][0]["shots"][1]
    assert back_to_keyframe["resolved_generation_mode"] == "L2VA"
    assert back_to_keyframe["mode_resolution"]["uses_continuity_last_frame"] is True
    # First + last needs both keyframes; this shot has no first frame, so it is refused by name.
    wants_both = client.put(
        f"/api/v1/manual4/projects/{pid}/shots/{s2['id']}/render-options",
        headers=LOCAL,
        json={"generation_mode_override": "FL2VA"},
    ).json()["state"]["episodes"][0]["shots"][1]
    assert wants_both["mode_resolution"]["blocked_code"] == "FL2VA_FRAME_SLOT_MISSING"
    # Back to the configuration this shot really has: it ends on the next shot's first frame.
    assert client.put(
        f"/api/v1/manual4/projects/{pid}/shots/{s2['id']}/render-options",
        headers=LOCAL,
        json={"generation_mode_override": "L2VA"},
    ).status_code == 200

    # Snapshot freezes next_first_frame_job_id and uses_continuity_last_frame
    snap = client.post(
        f"/api/v1/manual4/projects/{pid}/production/snapshot/preview",
        headers=LOCAL,
        json={"scope_kind": "shot", "scope_target_ids": [s2["id"]], "provider": "comfyui"},
    )
    assert snap.status_code == 200, snap.text
    snap_item = snap.json()["items"][0]
    assert snap_item["generation_mode"] == "L2VA"
    assert snap_item["uses_continuity_first_frame"] is False
    assert snap_item["uses_continuity_last_frame"] is True
    assert snap_item.get("tail_latent") is False  # a keyframe-mode take keeps no tail
    assert snap_item["next_first_frame_job_id"] == s3_job_id
    assert snap_item["next_first_frame_shot_code"] == s3["shot_code"]

    # The Worker takes exactly one frame from elsewhere: the next shot's first frame.  Nothing is
    # extracted from the previous shot, so the only other reference is the shot's own picture.
    run_2 = client.post(
        f"/api/v1/manual4/projects/{pid}/production/runs",
        headers=LOCAL,
        json={"scope_kind": "shot", "scope_target_ids": [s2["id"]], "provider": "mock"},
    )
    assert run_2.status_code == 201, run_2.text
    captured_refs: list[tuple[str, str, bytes, str]] = []

    def _capture_s2(*, references, **_kw):
        captured_refs.extend(references)
        return {"bytes": s1_bytes, "is_mock": True}

    res_2 = execute_next_m4_run(
        plat_factory,
        m4_factory,
        settings,
        m4_root,
        worker_id="w-fl2va-test",
        video_stub=_capture_s2,
    )
    assert res_2 is not None
    ref_slots = {slot: raw for slot, _fname, raw, _ct in captured_refs}
    assert "next_first_frame_continuity" in ref_slots
    assert ref_slots["next_first_frame_continuity"].startswith(b"\x89PNG\r\n\x1a\n")
    assert "reference_image_2" not in ref_slots
    assert all(
        raw == png_header + b"hero"
        for slot, raw in ref_slots.items() if slot != "next_first_frame_continuity"
    )


def test_f3_seven_stage_fl2va_bridges_next_first_frame_on_a_cut_shot(studio, monkeypatch):
    """The tail-frame bridge belongs to a shot that starts on a cut; a continued shot holds its tail."""
    import shutil
    import subprocess
    from uuid import uuid4

    from shine.comfyops.production_series import _create_item_job, create_series
    from shine.media.artifacts import store_artifact
    from shine.media.continuity import prepare_continuity_artifact
    from shine.models import Job, JobAttempt, MediaArtifact, Shot, utcnow
    from shine.schemas import ContinuityMode, ShotSpec

    client, factory, tmp_path, settings = studio
    _stub_fl2va_ready(monkeypatch, True)

    project_id = create_project(client, "FL2VA 七阶后镜首帧桥接")
    style = freeze_style(client, project_id)
    scene_asset = upload_asset(client, project_id, kind="image", role="scene", filename="courtyard.png")
    asset_decision(client, scene_asset["id"], "approve")
    asset_decision(client, scene_asset["id"], "lock")

    s1 = create_shot(client, project_id, style["id"], beat="Wide courtyard dusk.", characters=[])
    s2 = create_shot(client, project_id, style["id"], beat="Reality shift white wave.", characters=[])
    s3 = create_shot(client, project_id, style["id"], beat="Heavenly cloud altar.", characters=[])
    for sh in (s1, s2, s3):
        resp_bind = client.put(
            f"/api/v1/shots/{sh['id']}/bindings",
            headers=LOCAL,
            json={"bindings": [{"asset_id": scene_asset["id"], "use_as": "picture", "role": "location", "ordinal": 0}]},
        )
        assert resp_bind.status_code == 200, resp_bind.text
    options = f"/api/v1/projects/{project_id}/director/storyboard/shots/{s2['id']}/generation-mode"

    # A shot that continues the previous one holds that take's own tail in Ref2VA: a keyframe
    # mode on it is refused by name, and automatic routing answers Ref2VA.
    with factory.begin() as db:
        s2_row = db.get(Shot, s2["id"])
        spec2 = ShotSpec.model_validate(s2_row.spec)
        s2_row.spec = spec2.model_copy(update={
            "continuity": spec2.continuity.model_copy(
                update={"mode": ContinuityMode.LAST_FRAME, "previous_shot_id": s1["id"]}
            ),
        }).model_dump(mode="json")
    refused = client.put(options, headers=LOCAL, json={"generation_mode_override": "FL2VA"}).json()
    assert refused["next_first_frame_source"]["has_next_shot"] is True
    assert refused["blocked"]["code"] == "LATENT_HOLD_REQUIRES_REF2VA"
    held = client.put(options, headers=LOCAL, json={"generation_mode_override": "auto"}).json()
    assert held.get("blocked") is None
    assert held["mode"] == "Ref2VA"
    assert held["mode_resolution"]["holds_tail_latent"] is True

    # On a shot that starts on a cut, FL2VA bridges to the next shot's first frame once it exists.
    with factory.begin() as db:
        s2_row = db.get(Shot, s2["id"])
        spec2 = ShotSpec.model_validate(s2_row.spec)
        s2_row.spec = spec2.model_copy(update={
            "continuity": spec2.continuity.model_copy(
                update={"mode": ContinuityMode.CUT, "previous_shot_id": None}
            ),
        }).model_dump(mode="json")
    before = client.put(options, headers=LOCAL, json={"generation_mode_override": "FL2VA"}).json()
    assert before["next_first_frame_source"]["has_next_shot"] is True
    assert before["next_first_frame_source"]["available"] is False
    assert before["blocked"]["code"] == "FL2VA_FRAME_SLOT_MISSING"

    # Seed a real PASSED video for s3 (FFmpeg is required for real continuity frame extraction)
    ffmpeg_bin = shutil.which("ffmpeg")
    if ffmpeg_bin:
        def _real_mp4(fname: str, color: str) -> bytes:
            out_p = tmp_path / fname
            cmd = [
                ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", f"color=c={color}:s=320x180:r=24:d=5",
                "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
                "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                str(out_p),
            ]
            assert subprocess.run(cmd, check=False).returncode == 0
            return out_p.read_bytes()
        mp4_3 = _real_mp4("s7_3.mp4", "white")
    else:
        pytest.skip("ffmpeg required for 7-stage real continuity frame extraction test")

    def _seed_passed_job(shot_id: str, mp4_bytes: bytes) -> str:
        with factory.begin() as db:
            sh_row = db.get(Shot, shot_id)
            jid = uuid4().hex
            path, digest, size = store_artifact(settings.data_dir, project_id, jid, mp4_bytes, "video/mp4")
            att = JobAttempt(
                id=uuid4().hex, job_id=jid, attempt_no=1, request_fingerprint=f"fp-{jid}",
                lease_owner="test-worker", lease_expires_at=utcnow(),
                status="COMPLETED", output_sha256=digest, output_bytes=size,
            )
            art = MediaArtifact(
                id=uuid4().hex, project_id=project_id, job_id=jid, attempt_id=att.id,
                artifact_kind="video", storage_path=path, sha256=digest, byte_size=size,
                content_type="video/mp4", is_mock=False, provenance={},
            )
            job = Job(
                id=jid, project_id=project_id, shot_id=shot_id, shot_revision=sh_row.revision,
                style_version_id=style["id"], provider="comfyui", status="PASSED",
                stale=False, artifact_id=art.id, idempotency_key=uuid4().hex, request={},
            )
            db.add_all([job, att, art])
            return jid

    j3_id = _seed_passed_job(s3["id"], mp4_3)

    # Now s2's prompt view resolves FL2VA with s3's first frame as its last frame.
    after = client.get(f"/api/v1/projects/{project_id}/director/storyboard/shots/{s2['id']}/prompt").json()
    assert after.get("blocked") is None
    assert after["mode"] == "FL2VA"
    assert after["next_first_frame_source"]["available"] is True
    assert after["next_first_frame_source"]["job_id"] == j3_id
    assert after["mode_resolution"]["uses_continuity_first_frame"] is False
    assert after["mode_resolution"]["uses_continuity_last_frame"] is True

    # Manual toggle to "off" blocks; back to "next_first_frame" under "auto" routes to FL2VA
    off_view = client.put(
        f"/api/v1/projects/{project_id}/director/storyboard/shots/{s2['id']}/generation-mode",
        headers=LOCAL,
        json={"tail_continuity_mode": "off"},
    ).json()
    assert off_view["tail_continuity_mode"] == "off"
    assert off_view["blocked"]["code"] == "FL2VA_FRAME_SLOT_MISSING"

    manual_view = client.put(
        f"/api/v1/projects/{project_id}/director/storyboard/shots/{s2['id']}/generation-mode",
        headers=LOCAL,
        json={"generation_mode_override": "auto", "tail_continuity_mode": "next_first_frame"},
    ).json()
    assert manual_view["mode"] == "FL2VA"
    assert manual_view["mode_resolution"]["uses_continuity_first_frame"] is False
    assert manual_view["mode_resolution"]["uses_continuity_last_frame"] is True

    # Derive the next shot's first frame & create a ProductionSeries item job for s2
    next_art_id = prepare_continuity_artifact(factory, settings, project_id, j3_id, "next_first_frame")

    from shine.comfyops import setup_summary as ss
    from shine.models import ProductionSeriesItem
    from shine.strategy import DEFAULT_STRATEGY

    monkeypatch.setattr(
        ss,
        "strategy_blockers",
        lambda *a, **kw: [],
        raising=False,
    )
    import shine.strategy as shine_strategy
    monkeypatch.setattr(shine_strategy, "strategy_blockers", lambda *a, **kw: [])

    with factory.begin() as db:
        from shine.models import Project

        proj = db.get(Project, project_id)
        s2_obj = db.get(Shot, s2["id"])
        series, immediate_job = create_series(
            db,
            proj,
            [s2_obj],
            body=CreateJob(
                shot_id=s2["id"],
                provider=RenderProvider.COMFYUI,
                strategy=DEFAULT_STRATEGY.model_dump(mode="json"),
            ),
            settings=settings,
            offline=False,
        )
        assert immediate_job is None  # deferred so Worker derives continuity outside HTTP tx
        item = db.query(ProductionSeriesItem).filter_by(series_id=series.id).one()
        series_id, item_id = series.id, item.id

    job2_id = _create_item_job(factory, series_id, item_id, settings=settings, offline=False)
    with factory() as db:
        job2 = db.get(Job, job2_id)
        assert job2 is not None
        req_dict = job2.request
        assert req_dict["generation_mode"] == "FL2VA"
        refs = req_dict["reference_manifest"]
        assert len(refs) == 2
        assert refs[0]["asset_id"] == scene_asset["id"] and refs[0]["asset_id"] != next_art_id
        assert refs[1]["frame_role"] == "last_frame" and refs[1]["asset_id"] == next_art_id
        assert refs[0]["sha256"] != refs[1]["sha256"]
        # A shot that starts on a cut holds nothing, and a keyframe-mode take keeps no tail.
        assert not req_dict.get("hold_latent")
        assert not req_dict.get("tail_latent", False)


@pytest.mark.parametrize("use_explicit_first", [False, True])
def test_f3_manual4_worker_uses_the_planned_opening_on_a_hard_cut(
    studio, monkeypatch, use_explicit_first,
):
    """A ready frozen I2VA must reach the actual dispatch branch with the intended picture."""
    from contextlib import contextmanager
    from types import SimpleNamespace

    from shine.manual4 import worker as m4_worker

    client, platform_factory, _tmp, settings = studio
    _stub_fl2va_ready(monkeypatch, True)
    project = client.post(
        "/api/v1/platform/manual4-projects", headers=LOCAL, json={"title": "原生四阶空镜首帧"},
    )
    assert project.status_code == 201, project.text
    base = f"/api/v1/manual4/projects/{project.json()['id']}"
    source = "第1集：空镜（目标总时长：5s）\n第1镜（5s）：硬切到无人的练习室，镜头固定。\n场景：练习室\n"
    imported = client.post(
        f"{base}/storyboard/import", headers=LOCAL, data={"text": source, "filename": "scene.txt"},
    )
    assert imported.status_code in (200, 201), imported.text
    confirmed = client.post(
        f"{base}/storyboard/confirm", headers=LOCAL, json={"acknowledge_duration_mismatch": False},
    )
    assert confirmed.status_code == 200, confirmed.text
    shot = client.get(f"{base}/production/state").json()["episodes"][0]["shots"][0]
    shot_base = f"{base}/shots/{shot['id']}"

    def upload_scene(name, marker):
        raw = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64 + marker
        upload = client.post(
            f"{base}/assets/upload", headers=LOCAL, data={"family": "scene", "entity_name": name},
            files={"file": ("fixture.png", raw, "image/png")},
        )
        assert upload.status_code in (200, 201), upload.text
        asset = upload.json()["asset"]["id"]
        promoted = client.post(f"{base}/assets/{asset}/promote", headers=LOCAL, json={})
        assert promoted.status_code == 200, promoted.text
        return asset, raw

    ordinary, ordinary_bytes = upload_scene("练习室", b"ordinary")
    bindings = [{"asset_version_id": ordinary, "use_as": "image", "role_label": "练习室"}]
    selected, selected_bytes = ordinary, ordinary_bytes
    roles = {}
    if use_explicit_first:
        selected, selected_bytes = upload_scene("指定开场图", b"explicit")
        bindings.append({"asset_version_id": selected, "use_as": "image", "role_label": "指定开场图"})
        roles[selected] = "first_frame"
    bound = client.put(f"{shot_base}/bindings", headers=LOCAL, json={"bindings": bindings})
    assert bound.status_code == 200, bound.text
    options = client.put(f"{shot_base}/render-options", headers=LOCAL, json={
        "continuity_mode": "cut", "generation_mode_override": "I2VA" if use_explicit_first else "auto",
        "frame_roles": roles,
    })
    assert options.status_code == 200, options.text
    row = options.json()["state"]["episodes"][0]["shots"][0]
    assert row["mode_resolution"]["blocked_code"] is None
    assert row["mode_resolution"]["first_frame_asset_id"] == selected
    assert row["mode_resolution"]["reason_code"] == (
        "USER_SELECTED_I2VA" if use_explicit_first else "AUTO_EMPTY_SCENE_I2VA"
    )
    prompt = (
        "integrated_multimodal_description: [Shot 1] Fixed camera in the empty practice room. "
        "<Picture 1> aligns with the 0.00-second mark of the target video.\n"
        "overall_soundscape: Quiet room ambience; no dialogue.\nnon_diegetic_music: N/A"
    )
    draft = client.put(f"{shot_base}/prompt/draft", headers=LOCAL, json={"prompt_text": prompt})
    assert draft.status_code == 200, draft.text
    frozen = client.post(f"{shot_base}/prompt/freeze", headers=LOCAL)
    assert frozen.status_code == 200, frozen.text
    config = {"scope_kind": "shot", "scope_target_ids": [shot["id"]], "provider": "comfyui"}
    preview = client.post(f"{base}/production/snapshot/preview", headers=LOCAL, json=config)
    assert preview.status_code == 200, preview.text
    item = preview.json()["items"][0]
    assert item["frame_roles"] == roles  # the automatic choice does not rewrite authored roles
    assert item["generation_mode"] == "I2VA"
    assert item["continuity_mode"] == "cut"
    assert item["latent_hold_frames"] == 0
    assert item["mode_resolution"]["first_frame_asset_id"] == selected

    receipts = []

    @contextmanager
    def _fixture_renderer(*args, **kwargs):
        yield SimpleNamespace(object_info=lambda: {}), None

    def _capture_before_render(self, client, request, **kwargs):
        receipts.append(request)
        # Exercise real request construction without running an external renderer.
        raise m4_worker.H3ExecutionError("TEST_CAPTURED_RENDER_INPUT", "fixture stopped at dispatch")

    monkeypatch.setenv("SHINE_ENABLE_LOCAL_EXECUTION", "1")
    monkeypatch.setattr(m4_worker, "managed_m4_comfyui", _fixture_renderer)
    monkeypatch.setattr(m4_worker.ComfyH3Executor, "execute", _capture_before_render)
    run = client.post(f"{base}/production/runs", headers=LOCAL, json=config)
    assert run.status_code == 201, run.text
    run_payload = run.json()["run"]
    run_id = run_payload["id"]
    saved = m4_worker.execute_next_m4_run(
        platform_factory, client.app.state.m4_session_factory, settings, client.app.state.m4_root,
        worker_id="w-plan-first-frame",
    )
    assert saved == run_id
    with client.app.state.m4_session_factory() as db:
        job = db.get(m4_worker.M4Job, run_payload["jobs"][0]["id"])
        assert job.failure_code == "TEST_CAPTURED_RENDER_INPUT"
    assert len(receipts) == 1
    request = receipts[0]
    assert request.generation_mode == "I2VA"
    assert request.hold_latent is None and request.last_frame_reference is None
    assert [reference.path.read_bytes() for reference in request.references] == [selected_bytes]
