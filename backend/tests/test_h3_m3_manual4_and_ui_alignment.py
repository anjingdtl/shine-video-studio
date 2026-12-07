"""M3 tests: Manual4 mixed-mode strategy projection, LMS non-blocking, LoRA gating, and prompt projection."""

from __future__ import annotations

import pytest

from shine.comfy.graph_compiler import (
    FL2VA_DEFAULT_ACCELERATOR_ID,
    FL2VA_VARIANT_ID,
    INT8_VARIANT_ID,
    LMS_SECOND_PASS_RECIPE,
)
from shine.comfyops import setup_summary
from shine.manual4.storage.models import M4ExecutionSnapshot, M4Job, M4ProductionRun
from shine.manual4.worker import execute_next_m4_run
from tests.conftest import (
    PNG,
    asset_decision,
    create_project,
    create_shot,
    freeze_style,
    make_test_video_bytes,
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
            "missing_nodes": [],
            "missing_weights": [] if ready else ["minimax_h3_fl2va_pruned_int8_convrot.safetensors"],
            "blockers": [] if ready else [{"code": "FL2VA_WEIGHTS_MISSING", "detail": "missing"}],
        },
    )


def _stub_lms_ready(monkeypatch):
    orig = setup_summary.capability_report

    def _patched(db, settings, capability, **kwargs):
        if capability == "h3_lms":
            return {"state": "READY", "summary": "ok", "next_step": None, "advisories": []}
        return orig(db, settings, capability, **kwargs)

    monkeypatch.setattr(setup_summary, "capability_report", _patched)


def _setup_m4_mixed_three_shot_project(client):
    p_res = client.post(
        "/api/v1/platform/manual4-projects",
        headers=LOCAL,
        json={"title": "M3 四阶混合策略", "max_shot_seconds": 15.0},
    )
    assert p_res.status_code == 201, p_res.text
    pid = p_res.json()["id"]

    sb_text = (
        "第1集：混合测试（目标总时长：15s）\n"
        "第1镜（5s）：将军策马立于高坡远望两军阵势。\n"
        "角色：将军\n"
        "场景：古战场\n"
        "第2镜（5s）：清晨薄雾笼罩空荡古庭院。\n"
        "场景：古庭院\n"
        "第3镜（5s）：镜头平滑推过石桥前后构图变化。\n"
        "场景：石桥\n"
    )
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

    png_header = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
    uploads = {}
    for key, family, name, suffix in (
        ("hero", "character", "将军", b"1"),
        ("battle", "scene", "古战场", b"2"),
        ("courtyard", "scene", "古庭院", b"3"),
        ("bridge_a", "scene", "石桥首帧", b"4"),
        ("bridge_b", "scene", "石桥尾帧", b"5"),
    ):
        up = client.post(
            f"/api/v1/manual4/projects/{pid}/assets/upload",
            headers=LOCAL,
            data={"family": family, "entity_name": name},
            files={"file": (f"{key}.png", png_header + suffix, "image/png")},
        )
        assert up.status_code in (200, 201), up.text
        vid = up.json()["asset"]["id"]
        pr = client.post(f"/api/v1/manual4/projects/{pid}/assets/{vid}/promote", headers=LOCAL, json={})
        assert pr.status_code == 200, pr.text
        uploads[key] = vid

    st = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
    s1, s2, s3 = st["episodes"][0]["shots"]

    # Shot 1: character + scene -> Ref2VA
    assert client.put(
        f"/api/v1/manual4/projects/{pid}/shots/{s1['id']}/bindings",
        headers=LOCAL,
        json={"bindings": [
            {"asset_version_id": uploads["hero"], "use_as": "image", "role_label": "角色:将军"},
            {"asset_version_id": uploads["battle"], "use_as": "image", "role_label": "场景:古战场"},
        ]},
    ).status_code == 200

    # Shot 2: empty single scene -> auto I2VA
    assert client.put(
        f"/api/v1/manual4/projects/{pid}/shots/{s2['id']}/bindings",
        headers=LOCAL,
        json={"bindings": [
            {"asset_version_id": uploads["courtyard"], "use_as": "image", "role_label": "场景:古庭院"},
        ]},
    ).status_code == 200

    # Shot 3: explicit first + last frame -> auto FL2VA
    assert client.put(
        f"/api/v1/manual4/projects/{pid}/shots/{s3['id']}/bindings",
        headers=LOCAL,
        json={"bindings": [
            {"asset_version_id": uploads["bridge_a"], "use_as": "image", "role_label": "首帧"},
            {"asset_version_id": uploads["bridge_b"], "use_as": "image", "role_label": "尾帧"},
        ]},
    ).status_code == 200
    assert client.put(
        f"/api/v1/manual4/projects/{pid}/shots/{s3['id']}/render-options",
        headers=LOCAL,
        json={
            "generation_mode_override": "auto",
            "frame_roles": {uploads["bridge_a"]: "first_frame", uploads["bridge_b"]: "last_frame"},
        },
    ).status_code == 200

    # Freeze valid prompts for all 3 shots
    prompts = {
        s1["id"]: (
            "integrated_multimodal_description: [Shot 1] Wide battlefield view "
            "with <Subject 1> on the ridge overlooking <Picture 1>.\n"
            "overall_soundscape: Wind across the plain; no dialogue.\n"
            "non_diegetic_music: N/A"
        ),
        s2["id"]: (
            "How the reference pictures align with the target video — "
            "Picture 1 (from Shot 1) aligns with the 0.00-second mark of the target video.\n\n"
            "integrated_multimodal_description: [Shot 1] Empty misty courtyard of <Picture 1>.\n"
            "overall_soundscape: Quiet dawn wind; no dialogue.\n"
            "non_diegetic_music: N/A"
        ),
        s3["id"]: (
            "How the reference pictures align with the target video — "
            "Picture 1 (from Shot 1) aligns with the 0.00-second mark of the target video; "
            "Picture 2 (from Shot 1) aligns with the 5.00-second mark of the target video.\n\n"
            "integrated_multimodal_description: [Shot 1] Smooth glide from <Picture 1> to <Picture 2>.\n"
            "overall_soundscape: Distant river flow; no dialogue.\n"
            "non_diegetic_music: N/A"
        ),
    }
    for sid, text in prompts.items():
        assert client.put(
            f"/api/v1/manual4/projects/{pid}/shots/{sid}/prompt/draft",
            headers=LOCAL,
            json={"prompt_text": text},
        ).status_code == 200
        assert client.post(
            f"/api/v1/manual4/projects/{pid}/shots/{sid}/prompt/freeze",
            headers=LOCAL,
        ).status_code == 200

    return pid, [s1["id"], s2["id"], s3["id"]]


def test_m3_manual4_mixed_batch_allows_lms_with_per_shot_exclusions_and_blocks_bad_lora(studio, monkeypatch):
    client, _factory, _tmp, _settings = studio
    _stub_fl2va_ready(monkeypatch, True)
    _stub_lms_ready(monkeypatch)
    pid, shot_ids = _setup_m4_mixed_three_shot_project(client)

    # 1. Production state reports per-shot effective_variant_id / effective_accelerator_id / second_pass_supported
    state = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
    s1, s2, s3 = state["episodes"][0]["shots"]
    assert s1["resolved_generation_mode"] == "Ref2VA"
    assert s1["second_pass_supported"] is True
    assert s2["resolved_generation_mode"] == "I2VA"
    assert s2["effective_variant_id"] == FL2VA_VARIANT_ID
    assert s2["effective_accelerator_id"] == FL2VA_DEFAULT_ACCELERATOR_ID
    assert s2["second_pass_supported"] is False
    assert s3["resolved_generation_mode"] == "FL2VA"
    assert s3["effective_variant_id"] == FL2VA_VARIANT_ID
    assert s3["second_pass_supported"] is False

    # 2. Mixed batch with LMS enabled MUST succeed (no longer blocks whole snapshot)
    preview = client.post(
        f"/api/v1/manual4/projects/{pid}/production/snapshot/preview",
        headers=LOCAL,
        json={
            "scope_kind": "shot",
            "scope_target_ids": shot_ids,
            "provider": "comfyui",
            "accelerator_id": "native20",
            "second_pass": {"enabled": True, "recipe_id": LMS_SECOND_PASS_RECIPE, "lms_strength": 0.8},
        },
    )
    assert preview.status_code == 200, preview.text
    items = preview.json()["items"]
    assert [i["generation_mode"] for i in items] == ["Ref2VA", "I2VA", "FL2VA"]

    # Ref2VA shot keeps LMS
    assert items[0]["variant_id"] == INT8_VARIANT_ID
    assert items[0]["accelerator_id"] == "native20"
    assert items[0]["second_pass_applied"] is True
    assert items[0]["excluded_features"] == []

    # I2VA & FL2VA shots project to FL2VA weights and explicitly record LMS exclusion
    for idx in (1, 2):
        assert items[idx]["variant_id"] == FL2VA_VARIANT_ID
        assert items[idx]["accelerator_id"] == FL2VA_DEFAULT_ACCELERATOR_ID
        assert items[idx]["second_pass_applied"] is False
        assert any(e["code"] == "SECOND_PASS_UNSUPPORTED_FOR_MODE" for e in items[idx]["excluded_features"])
        assert items[idx]["effective_strategy_sha256"]

    # 3. Explicit style LoRA on a mixed batch containing I2VA/FL2VA MUST fail by name (VARIANT_LORA_UNSUPPORTED)
    lora_blocked = client.post(
        f"/api/v1/manual4/projects/{pid}/production/snapshot/preview",
        headers=LOCAL,
        json={
            "scope_kind": "shot",
            "scope_target_ids": [shot_ids[1]],
            "provider": "comfyui",
            "accelerator_id": "native20",
            "style_loras": [{
                "lora_id": "lora-ref2va-only",
                "lora_name": "test.safetensors",
                "sha256": "b" * 64,
                "strength_model": 0.65,
                "trigger_word": "",
            }],
        },
    )
    assert lora_blocked.status_code == 409, lora_blocked.text
    assert lora_blocked.json()["detail"]["code"] == "VARIANT_LORA_UNSUPPORTED"


def test_m3_manual4_worker_executes_mixed_and_legacy_snapshot_without_rerouting(studio, monkeypatch):
    client, factory, _tmp, settings = studio
    _stub_fl2va_ready(monkeypatch, True)
    _stub_lms_ready(monkeypatch)
    pid, shot_ids = _setup_m4_mixed_three_shot_project(client)

    run_res = client.post(
        f"/api/v1/manual4/projects/{pid}/production/runs",
        headers=LOCAL,
        json={
            "scope_kind": "shot",
            "scope_target_ids": shot_ids,
            "provider": "mock",
            "accelerator_id": "native20",
            "second_pass": {"enabled": True, "recipe_id": LMS_SECOND_PASS_RECIPE, "lms_strength": 0.8},
        },
    )
    assert run_res.status_code in (200, 201), run_res.text
    run_id = run_res.json()["run"]["id"]

    # UI 的本次执行身份必须逐镜读取冻结快照，不能被全局 Ref2VA 表单覆盖。
    frozen_state = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
    execution_rows = [job["execution"] for job in frozen_state["runs"][0]["jobs"]]
    assert [row["generation_mode"] for row in execution_rows] == ["Ref2VA", "I2VA", "FL2VA"]
    assert [row["variant_id"] for row in execution_rows] == [INT8_VARIANT_ID, FL2VA_VARIANT_ID, FL2VA_VARIANT_ID]
    for shot, frozen in zip(frozen_state["episodes"][0]["shots"], execution_rows, strict=True):
        assert shot["latest_job"]["execution"] == frozen

    # Forbid any mode routing during Manual4 Worker execution
    monkeypatch.setattr(
        "shine.h3.mode_policy.resolve_shot_generation_mode",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Manual4 worker must not re-route modes")),
    )

    from shine.manual4.storage.db import manual4_data_root

    m4_factory = client.app.state.m4_session_factory
    processed = execute_next_m4_run(
        factory,
        m4_factory,
        settings,
        manual4_data_root(settings.data_dir),
        worker_id="m3-m4-worker",
        video_stub=lambda **kw: make_test_video_bytes(duration_s=5),
    )
    assert processed == run_id

    with m4_factory() as db:
        run_row = db.get(M4ProductionRun, run_id)
        assert run_row.status == "COMPLETED"
        jobs = db.query(M4Job).filter_by(run_id=run_id).order_by(M4Job.ordinal).all()
        assert len(jobs) == 3
        assert all(j.status == "PASSED" for j in jobs)

        # Also verify legacy snapshot item (without second_pass_applied/excluded_features) replays cleanly
        snap = db.get(M4ExecutionSnapshot, run_row.execution_snapshot_id)
        assert len(snap.items_json) == 3
        assert snap.items_json[0]["second_pass_applied"] is True
        assert snap.items_json[1]["second_pass_applied"] is False


def test_m3_seven_stage_prompt_view_exposes_strategy_projection_and_allows_freezing_i2va(studio, monkeypatch):
    client, _factory, _tmp, _settings = studio
    _stub_fl2va_ready(monkeypatch, True)

    project_id = create_project(client, "M3 七阶提示词策略投影")
    style = freeze_style(client, project_id)
    scene_asset = upload_asset(
        client, project_id, content=PNG + b"m3scene", kind="image", role="scene", filename="hall.png",
    )
    asset_decision(client, scene_asset["id"], "approve")
    asset_decision(client, scene_asset["id"], "lock")
    shot = create_shot(
        client,
        project_id,
        style["id"],
        beat="Empty grand hall with shafts of light.",
        characters=[],
    )
    assert client.put(
        f"/api/v1/shots/{shot['id']}/bindings",
        headers=LOCAL,
        json={"bindings": [{"asset_id": scene_asset["id"], "use_as": "picture", "role": "location", "ordinal": 0}]},
    ).status_code == 200

    view = client.get(f"/api/v1/projects/{project_id}/director/storyboard/shots/{shot['id']}/prompt")
    assert view.status_code == 200, view.text
    body = view.json()
    assert body["mode"] == "I2VA"
    assert body["strategy_projection"]["mode"] == "I2VA"
    assert body["strategy_projection"]["variant_id"] == FL2VA_VARIANT_ID
    assert body["strategy_projection"]["accelerator_id"] == FL2VA_DEFAULT_ACCELERATOR_ID
    assert body["inspection"] is not None  # ShotSpatialPromptInspector payload preserved

    # Saving & freezing an I2VA manual prompt must now succeed (no legacy Ref2VA-only refusal)
    save_res = client.post(
        f"/api/v1/projects/{project_id}/director/storyboard/shots/{shot['id']}/prompt",
        headers=LOCAL,
        json={
            "prompt": body["prompt"],
            "mode": "I2VA",
            "freeze": True,
            "expected_revision": body["shot_revision"],
        },
    )
    assert save_res.status_code in (200, 201), save_res.text
    assert save_res.json()["status"] == "FROZEN"
