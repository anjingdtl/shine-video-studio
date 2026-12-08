"""P7 acceptance tests: Manual4 native H3 video references.

Covers clip derivation (trim / mute / keep soundtrack / reuse / failures), video
binding verdicts and labels, soundtrack-aware graph wiring, snapshot identity,
continuity slot isolation, and adopting a real passed shot output as a reference.
"""

from __future__ import annotations

import shutil
import subprocess
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from shine.comfy.client import ComfyUIClient
from shine.comfy.graph_compiler import GraphCompileError, compile_ref2va_workflow
from shine.foundation.h3 import (
    ComfyH3Executor,
    H3ExecutionRequest,
    H3ReferenceInput,
    compile_h3_ref2va_graph,
)
from shine.manual4.materials.video_clip import (
    resolve_video_clip_window,
    verify_video_clip_output,
)
from shine.manual4.prompts.service import build_shot_reference_manifest, label_ordered_m4_bindings
from shine.manual4.status.readiness import evaluate_shot_ref2va_bindings
from shine.manual4.storage.models import M4Job, M4Shot
from shine.security import sha256_bytes
from tests.conftest import make_test_video_bytes
from tests.manual4.test_p4_production import LOCAL_ACTION_HEADERS, _setup_m4_client
from tests.test_comfy_recovery import fake_comfy  # noqa: F401

pytestmark = pytest.mark.integration

FFMPEG_BIN = shutil.which("ffmpeg")
requires_ffmpeg = pytest.mark.skipif(not FFMPEG_BIN, reason="FFmpeg not installed on PATH")

M4 = "/api/v1/manual4/projects"


def _object_info_for(graph: dict) -> dict:
    info: dict = {}
    for node in graph.values():
        required: dict = {}
        for key in node.get("inputs") or {}:
            if "." in key:
                required.setdefault(key.split(".", 1)[0], ["COMFY_AUTOGROW_V3"])
            else:
                required.setdefault(key, [])
        info.setdefault(node["class_type"], {"input": {"required": required, "optional": {}}})
    return info


def _audio_only_mp4_bytes(tmp_path) -> bytes:
    target = tmp_path / "audio-only.mp4"
    command = [
        FFMPEG_BIN, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
        "-vn", str(target),
    ]
    subprocess.run(command, check=True, capture_output=True, timeout=180)
    return target.read_bytes()


def _upload_video(
    client: TestClient,
    pid: str,
    *,
    entity_name: str = "步态参考",
    filename: str = "motion.mp4",
    duration_s: float = 6.0,
    with_audio: bool = True,
) -> dict:
    payload = make_test_video_bytes(duration_s=duration_s, width=256, height=256, with_audio=with_audio)
    res = client.post(
        f"{M4}/{pid}/assets/upload",
        headers=LOCAL_ACTION_HEADERS,
        data={"family": "reference_video", "entity_name": entity_name},
        files={"file": (filename, payload, "video/mp4")},
    )
    assert res.status_code == 200, res.text
    return res.json()["asset"]


def _promote(client: TestClient, pid: str, asset_id: str) -> dict:
    res = client.post(f"{M4}/{pid}/assets/{asset_id}/promote", headers=LOCAL_ACTION_HEADERS, json={})
    assert res.status_code == 200, res.text
    return res.json()["asset"]


def _derive(client: TestClient, pid: str, asset_id: str, **body) -> object:
    return client.post(
        f"{M4}/{pid}/assets/{asset_id}/derive-video",
        headers=LOCAL_ACTION_HEADERS,
        json=body,
    )


def _bind(client: TestClient, pid: str, shot_id: str, bindings: list[dict], **extra):
    return client.put(
        f"{M4}/{pid}/shots/{shot_id}/bindings",
        headers=LOCAL_ACTION_HEADERS,
        json={"bindings": bindings, **extra},
    )


def _shot_row(state: dict, shot_id: str) -> dict:
    return next(row for row in state["shots"] if row["id"] == shot_id)


def _image_binding(state: dict, shot_id: str) -> dict:
    row = _shot_row(state, shot_id)
    return next(b for b in row["bindings"] if b["use_as"] == "image")


def _clip_assets(state: dict) -> list[dict]:
    return [a for a in state["assets"] if a["source_kind"] == "video_clip"]


def _prepare_project(client: TestClient, raw_text: str, title: str = "视频参考专项") -> tuple[str, list[dict]]:
    pid = client.post(
        "/api/v1/platform/manual4-projects",
        headers=LOCAL_ACTION_HEADERS,
        json={"title": title, "max_shot_seconds": 15.0},
    ).json()["id"]
    client.post(
        f"{M4}/{pid}/storyboard/import",
        headers=LOCAL_ACTION_HEADERS,
        data={"text": raw_text, "filename": "plan.txt"},
    )
    conf = client.post(
        f"{M4}/{pid}/storyboard/confirm",
        headers=LOCAL_ACTION_HEADERS,
        json={"acknowledge_duration_mismatch": False},
    )
    assert conf.status_code == 200, conf.text
    state = client.get(f"{M4}/{pid}/materials/requirements").json()
    return pid, state


_TWO_SHOT_TEXT = (
    "第1集：雨夜重逢（目标总时长：12s）\n"
    "第1镜（6s）：雨夜窄巷中林晚撑伞回头。\n"
    "人物：林晚\n"
    "第2镜（6s）：林晚独自走近路灯。\n"
    "人物：林晚\n"
)

_THREE_SHOT_TEXT = (
    "第1集：雨夜重逢（目标总时长：18s）\n"
    "第1镜（6s）：雨夜窄巷中林晚撑伞回头。\n"
    "人物：林晚\n"
    "第2镜（6s）：林晚独自走近路灯。\n"
    "人物：林晚\n"
    "第3镜（6s）：林晚在巷口停下脚步。\n"
    "人物：林晚\n"
)


def _prepare_two_shots_with_image(client: TestClient) -> tuple[str, dict, list[dict]]:
    """Confirm a two-shot storyboard and promote one character image bound to both shots."""
    from tests.manual4.test_p4_production import _minimal_png

    pid, state = _prepare_project(client, _TWO_SHOT_TEXT)
    req_id = state["requirements"][0]["id"]
    up = client.post(
        f"{M4}/{pid}/assets/upload",
        headers=LOCAL_ACTION_HEADERS,
        data={"family": "character", "entity_name": "林晚", "requirement_id": req_id},
        files={"file": ("linwan.png", _minimal_png(), "image/png")},
    )
    assert up.status_code == 200, up.text
    promoted = client.post(
        f"{M4}/{pid}/assets/{up.json()['asset']['id']}/promote",
        headers=LOCAL_ACTION_HEADERS,
        json={},
    )
    assert promoted.status_code == 200, promoted.text
    return pid, promoted.json()["state"], promoted.json()["state"]["shots"]


# --------------------------------------------------------------------------------------
# M1 — video asset facts and immutable clip derivation
# --------------------------------------------------------------------------------------


@requires_ffmpeg
def test_upload_records_audio_state_and_refuses_file_without_picture_track(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, _state, _shots = _prepare_two_shots_with_image(client)

        with_sound = _upload_video(client, pid, entity_name="带原声", filename="a.mp4", with_audio=True)
        assert with_sound["provenance"]["has_audio"] is True
        assert 5.0 <= float(with_sound["duration_s"]) <= 6.6

        silent = _upload_video(client, pid, entity_name="无声", filename="b.mp4", with_audio=False)
        assert silent["provenance"]["has_audio"] is False

        refused = client.post(
            f"{M4}/{pid}/assets/upload",
            headers=LOCAL_ACTION_HEADERS,
            data={"family": "reference_video", "entity_name": "只有音轨"},
            files={"file": ("voice.mp4", _audio_only_mp4_bytes(tmp_path), "video/mp4")},
        )
        assert refused.status_code == 422, refused.text
        assert refused.json()["detail"]["code"] == "M4_VIDEO_STREAM_MISSING"
        state = client.get(f"{M4}/{pid}/materials/requirements").json()
        assert not any(a["entity_name"] == "只有音轨" for a in state["assets"])


@requires_ffmpeg
def test_derive_clip_trims_and_mutes_without_touching_the_source(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, _state, _shots = _prepare_two_shots_with_image(client)
        src = _upload_video(client, pid, entity_name="运镜参考", duration_s=6.0)

        res = _derive(client, pid, src["id"], start_s=1.0, end_s=4.0, keep_audio=False)
        assert res.status_code == 200, res.text
        body = res.json()
        clip = body["asset"]
        assert body["reused_source"] is False and body["reused_existing"] is False
        assert clip["source_kind"] == "video_clip"
        assert clip["status"] == "candidate"
        assert clip["id"] != src["id"] and clip["sha256"] != src["sha256"]
        assert "静音" in clip["variant_name"]
        assert 2.4 <= float(clip["duration_s"]) <= 3.6
        assert clip["provenance"]["has_audio"] is False

        clip_facts = clip["provenance"]["video_clip"]
        assert clip_facts["tool"] == "m4-ffmpeg-video-clip-v1"
        assert clip_facts["trimmed"] is True
        assert clip_facts["keep_audio"] is False
        assert clip_facts["source_asset_version_id"] == src["id"]
        assert clip_facts["source_sha256"] == src["sha256"]

        # The source version is untouched and still carries its own audio track.
        src_row = next(a for a in body["state"]["assets"] if a["id"] == src["id"])
        assert src_row["sha256"] == src["sha256"]
        assert src_row["provenance"]["has_audio"] is True


@requires_ffmpeg
def test_derive_clip_keeps_soundtrack_only_when_the_operator_chooses(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, _state, _shots = _prepare_two_shots_with_image(client)
        src = _upload_video(client, pid, entity_name="环境声参考", duration_s=6.0)

        res = _derive(client, pid, src["id"], start_s=0.0, end_s=5.0, keep_audio=True)
        assert res.status_code == 200, res.text
        clip = res.json()["asset"]
        assert clip["provenance"]["has_audio"] is True
        assert clip["provenance"]["video_clip"]["keep_audio"] is True
        assert "保留原声" in clip["variant_name"]

        # A muted derivation of the same window stays a distinct immutable version.
        muted = _derive(client, pid, src["id"], start_s=0.0, end_s=5.0, keep_audio=False)
        assert muted.status_code == 200, muted.text
        assert muted.json()["asset"]["id"] != clip["id"]
        assert muted.json()["asset"]["provenance"]["has_audio"] is False


@requires_ffmpeg
def test_derive_reuses_a_silent_whole_source_without_copying_bytes(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, _state, _shots = _prepare_two_shots_with_image(client)
        src = _upload_video(client, pid, entity_name="无声素材", duration_s=4.0, with_audio=False)

        res = _derive(client, pid, src["id"], keep_audio=True)
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["reused_source"] is True
        assert body["reused_existing"] is False
        assert body["asset"]["id"] == src["id"]
        assert _clip_assets(body["state"]) == []


@requires_ffmpeg
def test_derive_reuses_an_identical_earlier_clip(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, _state, _shots = _prepare_two_shots_with_image(client)
        src = _upload_video(client, pid, entity_name="步态参考", duration_s=6.0)

        first = _derive(client, pid, src["id"], start_s=1.0, end_s=4.0, keep_audio=False)
        assert first.status_code == 200, first.text
        second = _derive(client, pid, src["id"], start_s=1.0, end_s=4.0, keep_audio=False)
        assert second.status_code == 200, second.text

        assert second.json()["reused_existing"] is True
        assert second.json()["asset"]["id"] == first.json()["asset"]["id"]
        assert len(_clip_assets(second.json()["state"])) == 1


def test_clip_window_rules_are_enforced_before_any_bytes():
    with pytest.raises(HTTPException) as too_short:
        resolve_video_clip_window(6.0, 0.0, 1.0)
    assert too_short.value.detail["code"] == "M4_VIDEO_CLIP_TOO_SHORT"

    with pytest.raises(HTTPException) as out_of_range:
        resolve_video_clip_window(6.0, 2.0, 9.0)
    assert out_of_range.value.detail["code"] == "M4_VIDEO_CLIP_RANGE_INVALID"

    with pytest.raises(HTTPException) as too_long:
        resolve_video_clip_window(30.0, 0.0, 20.0)
    assert too_long.value.detail["code"] == "M4_VIDEO_CLIP_TOO_LONG"

    with pytest.raises(HTTPException) as unprobed:
        resolve_video_clip_window(None, None, None)
    assert unprobed.value.detail["code"] == "M4_VIDEO_CLIP_SOURCE_UNPROBED"

    window = resolve_video_clip_window(6.0, 1.0, 4.0)
    assert (window.start_s, window.end_s) == (1.0, 4.0)
    assert window.duration_s == pytest.approx(3.0)


def test_clip_output_verification_refuses_unexpected_audio_state_and_duration():
    window = resolve_video_clip_window(6.0, 1.0, 4.0)

    with pytest.raises(HTTPException) as audio_state:
        verify_video_clip_output(
            window=window, expect_audio=False, measured_duration_s=3.0, measured_has_audio=True,
        )
    assert audio_state.value.detail["code"] == "M4_VIDEO_CLIP_AUDIO_STATE_UNEXPECTED"

    with pytest.raises(HTTPException) as duration:
        verify_video_clip_output(
            window=window, expect_audio=False, measured_duration_s=9.0, measured_has_audio=False,
        )
    assert duration.value.detail["code"] == "M4_VIDEO_CLIP_DURATION_UNEXPECTED"

    # The expected result passes.
    verify_video_clip_output(
        window=window, expect_audio=False, measured_duration_s=3.02, measured_has_audio=False,
    )


@requires_ffmpeg
def test_derive_refuses_out_of_range_window_and_leaves_no_version(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, state, shots = _prepare_two_shots_with_image(client)
        src = _upload_video(client, pid, entity_name="步态参考", duration_s=6.0)

        res = _derive(client, pid, src["id"], start_s=0.0, end_s=99.0)
        assert res.status_code == 422, res.text
        assert res.json()["detail"]["code"] == "M4_VIDEO_CLIP_RANGE_INVALID"

        not_video = _derive(client, pid, _image_binding(state, shots[0]["id"])["asset_version_id"])
        assert not_video.status_code == 422, not_video.text
        assert not_video.json()["detail"]["code"] == "M4_VIDEO_CLIP_SOURCE_INVALID"

        missing = _derive(client, pid, "00000000-0000-0000-0000-000000000000")
        assert missing.status_code == 404, missing.text
        assert missing.json()["detail"]["code"] == "M4_ASSET_NOT_FOUND"

        state = client.get(f"{M4}/{pid}/materials/requirements").json()
        assert _clip_assets(state) == []


@requires_ffmpeg
def test_derive_failure_leaves_no_partial_bytes(tmp_path, monkeypatch):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, _state, _shots = _prepare_two_shots_with_image(client)
        src = _upload_video(client, pid, entity_name="步态参考", duration_s=6.0)

        def _boom(**_kwargs):
            raise HTTPException(
                422,
                {"code": "M4_VIDEO_CLIP_FFMPEG_FAILED", "message": "视频片段处理失败，源视频可能无法解码。"},
            )

        monkeypatch.setattr("shine.manual4.materials.service.run_video_clip_derivation", _boom)
        res = _derive(client, pid, src["id"], start_s=1.0, end_s=4.0)
        assert res.status_code == 422, res.text
        assert res.json()["detail"]["code"] == "M4_VIDEO_CLIP_FFMPEG_FAILED"

        state = client.get(f"{M4}/{pid}/materials/requirements").json()
        assert _clip_assets(state) == []
        leftovers = list(app.state.m4_root.glob("m4-video-clip-*"))
        assert leftovers == []


# --------------------------------------------------------------------------------------
# M2 — per-shot binding verdict, labels and manifest identity
# --------------------------------------------------------------------------------------


def _link(asset_id: str, use_as: str, role_label: str = ""):
    return SimpleNamespace(asset_version_id=asset_id, use_as=use_as, role_label=role_label, ordinal=0)


def _asset(asset_id: str, *, family: str = "reference_video", duration_s: float | None = 4.0,
           provenance: dict | None = None, status: str = "promoted"):
    return SimpleNamespace(
        id=asset_id,
        family=family,
        entity_name=f"素材{asset_id}",
        status=status,
        rights_status="APPROVED",
        duration_s=duration_s,
        provenance=provenance or {},
    )


@pytest.mark.parametrize("video_count", [0, 1, 2, 3])
def test_binding_verdict_accepts_up_to_three_videos(video_count):
    links = [_link("img", "image")]
    assets = {"img": _asset("img", family="character")}
    for idx in range(video_count):
        links.append(_link(f"vid{idx}", "video"))
        assets[f"vid{idx}"] = _asset(f"vid{idx}")

    ok, code, message = evaluate_shot_ref2va_bindings(links, assets)
    assert ok is True, (code, message)
    assert code is None and message == ""


def test_binding_verdict_refuses_four_videos_and_audio_only_while_allowing_video_only():
    links = [_link("img", "image")] + [_link(f"vid{idx}", "video") for idx in range(4)]
    assets = {"img": _asset("img", family="character")}
    assets.update({f"vid{idx}": _asset(f"vid{idx}") for idx in range(4)})
    ok, code, _message = evaluate_shot_ref2va_bindings(links, assets)
    assert ok is False and code == "M4_SHOT_REF2VA_SLOT_LIMIT_EXCEEDED"

    # Video-only (0 images + 1 valid video) is allowed after real RTX 5080 Ref2VA verification.
    ok, code, _message = evaluate_shot_ref2va_bindings(
        [_link("vid0", "video")], {"vid0": _asset("vid0")}
    )
    assert ok is True and code is None

    # Pure audio-only (0 images + 0 videos) remains strictly refused.
    ok, code, _message = evaluate_shot_ref2va_bindings(
        [_link("aud0", "audio")], {"aud0": _asset("aud0", family="voice")}
    )
    assert ok is False and code == "PROJECT_REQUIRES_REF2VA"

    # Compiler builds a pure video-only graph with zero LoadImage / ref_images slots.
    compiled = compile_ref2va_workflow(accelerator_id="pdd8", image_count=0, video_count=1)
    assert "40" not in compiled.graph
    assert "LoadImage" not in compiled.required_nodes
    assert "image" not in compiled.media_transfers
    assert compiled.graph["31"]["inputs"]["ref_videos.ref_video_0"] == ["26", 0]
    assert not any(k.startswith("ref_images.") for k in compiled.graph["31"]["inputs"])


def test_binding_verdict_reports_reference_duration_problems_in_chinese():
    links = [_link("img", "image"), _link("vid", "video")]
    assets = {
        "img": _asset("img", family="character"),
        "vid": _asset("vid", duration_s=20.0),
    }
    ok, code, message = evaluate_shot_ref2va_bindings(links, assets)
    assert ok is False
    assert code == "M4_SHOT_REFERENCE_DURATION_INVALID"
    assert "视频参考" in message and "20.0" in message

    # Two legal-length videos still exceed the per-family total.
    total_links = [_link("img", "image"), _link("vid1", "video"), _link("vid2", "video")]
    total_assets = {
        "img": _asset("img", family="character"),
        "vid1": _asset("vid1", duration_s=9.0),
        "vid2": _asset("vid2", duration_s=9.0),
    }
    ok, code, message = evaluate_shot_ref2va_bindings(total_links, total_assets)
    assert ok is False and code == "M4_SHOT_REFERENCE_DURATION_INVALID"
    assert "总时长" in message


def test_binding_verdict_counts_a_kept_soundtrack_as_audio_time():
    links = [_link("img", "image"), _link("vid", "video")]
    assets = {
        "img": _asset("img", family="character"),
        "vid": _asset(
            "vid",
            duration_s=9.0,
            provenance={"video_clip": {"keep_audio": True}, "has_audio": True},
        ),
        "aud": _asset("aud", family="voice", duration_s=9.0),
    }
    links.append(_link("aud", "audio"))
    ok, code, message = evaluate_shot_ref2va_bindings(links, assets)
    assert ok is False and code == "M4_SHOT_REFERENCE_DURATION_INVALID"
    assert "音频参考" in message


def test_labels_number_videos_and_shift_standalone_audio_after_a_kept_soundtrack():
    links = [
        _link("img", "image", "林晚"),
        _link("vid1", "video", "步态"),
        _link("vid2", "video", "运镜"),
        _link("aud", "audio", "音色"),
    ]
    assets = {
        "img": _asset("img", family="character"),
        "vid1": _asset("vid1", provenance={"video_clip": {"keep_audio": True}, "has_audio": True}),
        "vid2": _asset("vid2", provenance={"has_audio": True}),
        "aud": _asset("aud", family="voice"),
    }

    labeled = label_ordered_m4_bindings(links, assets)
    assert [(h3_label, audio_label) for _l, _a, h3_label, _slot, audio_label in labeled] == [
        ("<Subject 1>", None),
        ("<Video 1>", "<Audio 1>"),
        ("<Video 2>", None),
        ("<Audio 2>", None),
    ]

    # An uploaded video that was never derived with "keep sound" feeds no audio label.
    assets["vid1"] = _asset("vid1", provenance={"has_audio": True})
    relabeled = label_ordered_m4_bindings(links, assets)
    assert [(h3_label, audio_label) for _l, _a, h3_label, _slot, audio_label in relabeled] == [
        ("<Subject 1>", None),
        ("<Video 1>", None),
        ("<Video 2>", None),
        ("<Audio 1>", None),
    ]


@requires_ffmpeg
def test_shot_binding_exposes_video_label_digest_and_refuses_stale_writes(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, state, shots = _prepare_two_shots_with_image(client)
        shot_id = shots[0]["id"]
        before = _shot_row(state, shot_id)
        image = _image_binding(state, shot_id)

        vid = _upload_video(client, pid, entity_name="步态参考", duration_s=5.0, with_audio=False)
        _promote(client, pid, vid["id"])

        bindings = [
            {"asset_version_id": image["asset_version_id"], "use_as": "image", "role_label": "林晚"},
            {"asset_version_id": vid["id"], "use_as": "video", "role_label": "步态参考"},
        ]
        put = _bind(client, pid, shot_id, bindings)
        assert put.status_code == 200, put.text
        after = _shot_row(put.json()["state"], shot_id)
        assert after["reference_manifest_sha256"] != before["reference_manifest_sha256"]
        assert after["ref2va_ready"] is True
        video_link = next(b for b in after["bindings"] if b["use_as"] == "video")
        assert video_link["h3_label"] == "<Video 1>"

        stale = _bind(client, pid, shot_id, bindings, expected_manifest_sha256=before["reference_manifest_sha256"])
        assert stale.status_code == 409, stale.text
        assert stale.json()["detail"]["code"] == "M4_BINDINGS_CONFLICT"
        assert stale.json()["detail"]["current_manifest_sha256"] == after["reference_manifest_sha256"]

        fresh = _bind(
            client, pid, shot_id, bindings,
            expected_manifest_sha256=after["reference_manifest_sha256"],
        )
        assert fresh.status_code == 200, fresh.text


@requires_ffmpeg
def test_shot_binding_refuses_more_than_three_videos(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, state, shots = _prepare_two_shots_with_image(client)
        shot_id = shots[0]["id"]
        image = _image_binding(state, shot_id)

        videos = []
        for idx in range(4):
            vid = _upload_video(
                client, pid, entity_name=f"视频{idx + 1}", filename=f"v{idx}.mp4",
                duration_s=3.0, with_audio=False,
            )
            _promote(client, pid, vid["id"])
            videos.append(vid)

        res = _bind(
            client, pid, shot_id,
            [{"asset_version_id": image["asset_version_id"], "use_as": "image"}]
            + [{"asset_version_id": v["id"], "use_as": "video"} for v in videos],
        )
        assert res.status_code == 422, res.text
        assert res.json()["detail"]["code"] == "M4_REF2VA_SLOT_LIMIT_EXCEEDED"


@requires_ffmpeg
def test_user_videos_never_collide_with_the_continuity_video_slot(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, state = _prepare_project(client, _THREE_SHOT_TEXT)
        req_id = state["requirements"][0]["id"]
        from tests.manual4.test_p4_production import _minimal_png

        up = client.post(
            f"{M4}/{pid}/assets/upload",
            headers=LOCAL_ACTION_HEADERS,
            data={"family": "character", "entity_name": "林晚", "requirement_id": req_id},
            files={"file": ("linwan.png", _minimal_png(), "image/png")},
        )
        assert up.status_code == 200, up.text
        state = client.post(
            f"{M4}/{pid}/assets/{up.json()['asset']['id']}/promote",
            headers=LOCAL_ACTION_HEADERS,
            json={},
        ).json()["state"]
        shot1, shot2, shot3 = state["shots"]
        image = _image_binding(state, shot3["id"])

        options = client.put(
            f"{M4}/{pid}/shots/{shot3['id']}/render-options",
            headers=LOCAL_ACTION_HEADERS,
            json={
                "continuity_mode": "same_scene_cut",
                "anchor_shot_id": shot1["id"],
                "carry_prev_tail": True,
            },
        )
        assert options.status_code == 200, options.text

        videos = []
        for idx in range(2):
            vid = _upload_video(
                client, pid, entity_name=f"视频{idx + 1}", filename=f"c{idx}.mp4",
                duration_s=3.0, with_audio=False,
            )
            _promote(client, pid, vid["id"])
            videos.append(vid)

        bound = _bind(
            client, pid, shot3["id"],
            [{"asset_version_id": image["asset_version_id"], "use_as": "image"}]
            + [{"asset_version_id": v["id"], "use_as": "video"} for v in videos],
        )
        assert bound.status_code == 200, bound.text

        with app.state.m4_session_factory() as db:
            manifest = build_shot_reference_manifest(db, db.get(M4Shot, shot3["id"]))
        video_entries = [item for item in manifest if item["use_as"] == "video"]
        assert [item["h3_label"] for item in video_entries] == ["<Video 1>", "<Video 2>", "<Video 3>"]
        assert [item.get("is_continuity_slot", False) for item in video_entries] == [False, False, True]
        assert video_entries[-1]["role_slot"] == "prev_tail"
        assert video_entries[-1]["source_shot_id"] == shot2["id"]
        # The continuity slot must never carry a soundtrack flag.
        assert "soundtrack" not in video_entries[-1]


@requires_ffmpeg
def test_storyboard_confirm_reports_video_labels_already_written(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid = client.post(
            "/api/v1/platform/manual4-projects",
            headers=LOCAL_ACTION_HEADERS,
            json={"title": "分镜标签提示", "max_shot_seconds": 15.0},
        ).json()["id"]
        text = (
            "第1集：雨夜重逢（目标总时长：12s）\n"
            "第1镜（6s）：林晚撑伞回头，参考 <Video 1> 的步态与 <Video 2> 的运镜。\n"
            "人物：林晚\n"
            "第2镜（6s）：林晚独自走近路灯。\n"
            "人物：林晚\n"
        )
        client.post(
            f"{M4}/{pid}/storyboard/import",
            headers=LOCAL_ACTION_HEADERS,
            data={"text": text, "filename": "plan.txt"},
        )
        conf = client.post(
            f"{M4}/{pid}/storyboard/confirm",
            headers=LOCAL_ACTION_HEADERS,
            json={"acknowledge_duration_mismatch": False},
        )
        assert conf.status_code == 200, conf.text
        hints = conf.json()["video_reference_hints"]
        assert len(hints) == 1
        assert hints[0]["labels"] == ["<Video 1>", "<Video 2>"]
        assert hints[0]["shot_code"] == "ep01-s01"

        state = client.get(f"{M4}/{pid}/storyboard/draft").json()
        assert state["video_reference_hints"] == hints


# --------------------------------------------------------------------------------------
# M3 — real graph wiring, snapshot identity and adopting generated shots
# --------------------------------------------------------------------------------------


def test_graph_wires_only_the_chosen_soundtrack_and_keeps_recipe_identity():
    plain = compile_ref2va_workflow(accelerator_id="pdd8", image_count=1, video_count=2)
    node_inputs = plain.graph["31"]["inputs"]
    assert not any(key.startswith("ref_video_audios.") for key in node_inputs)
    assert "video_soundtracks" not in plain.model_identity

    kept = compile_ref2va_workflow(
        accelerator_id="pdd8", image_count=1, video_count=2, video_soundtracks=(1,),
    )
    kept_inputs = kept.graph["31"]["inputs"]
    assert kept_inputs["ref_videos.ref_video_0"] == ["26", 0]
    assert kept_inputs["ref_videos.ref_video_1"] == ["27", 0]
    assert kept_inputs["ref_video_audios.ref_video_audio_1"] == ["27", 2]
    assert "ref_video_audios.ref_video_audio_0" not in kept_inputs
    assert kept.model_identity["video_soundtracks"] == [1]
    assert kept.recipe_sha256 != plain.recipe_sha256

    # An explicitly empty soundtrack list is byte-identical to the historical recipe.
    explicit_empty = compile_ref2va_workflow(
        accelerator_id="pdd8", image_count=1, video_count=2, video_soundtracks=(),
    )
    assert explicit_empty.recipe_sha256 == plain.recipe_sha256


def test_graph_refuses_a_soundtrack_slot_without_a_video():
    with pytest.raises(GraphCompileError) as refused:
        compile_ref2va_workflow(accelerator_id="pdd8", image_count=1, video_count=1, video_soundtracks=(1,))
    assert refused.value.code == "VIDEO_SOUNDTRACK_SLOT_INVALID"


def test_executor_wires_the_kept_soundtrack_into_the_native_audio_slot(tmp_path, fake_comfy):  # noqa: F811
    img_bytes = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x08\x00\x00\x00\x08\x08\x02\x00\x00\x00\x4b\x6d\x29\xdc"
        b"\x00\x00\x00\x12IDATx\x9cc`\x18\x05\xa3`\x14\x8c\x82Q0\x0a\x00\x00\x02\x08\x00\x01\xe2!\xbc3"
        b"\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    img_path = tmp_path / "ref.png"
    img_path.write_bytes(img_bytes)

    kept_bytes = make_test_video_bytes(duration_s=4, width=256, height=256, with_audio=True)
    plain_bytes = make_test_video_bytes(duration_s=3, width=256, height=256, with_audio=True)
    kept_path = tmp_path / "kept.mp4"
    plain_path = tmp_path / "plain.mp4"
    kept_path.write_bytes(kept_bytes)
    plain_path.write_bytes(plain_bytes)
    fake_comfy.output_bytes = kept_bytes

    prompt_text = "test prompt"
    request = H3ExecutionRequest(
        prompt_text=prompt_text,
        prompt_sha256=sha256_bytes(prompt_text.encode()),
        duration_s=5.0,
        width=672,
        height=384,
        seed=42,
        accelerator_id="native20",
        references=[
            H3ReferenceInput(
                family="image", path=img_path, filename="ref.png",
                content_type="image/png", sha256=sha256_bytes(img_bytes),
            ),
            H3ReferenceInput(
                family="video", path=kept_path, filename="kept.mp4", content_type="video/mp4",
                sha256=sha256_bytes(kept_bytes), duration_s=4.0, soundtrack=True,
            ),
            H3ReferenceInput(
                family="video", path=plain_path, filename="plain.mp4", content_type="video/mp4",
                sha256=sha256_bytes(plain_bytes), duration_s=3.0,
            ),
        ],
    )
    compiled = compile_h3_ref2va_graph(
        accelerator_id="native20", image_count=1, video_count=2, video_soundtracks=(0,),
    )
    client = ComfyUIClient(fake_comfy.base_url, timeout_s=2)
    receipt = ComfyH3Executor().execute(client, request, object_info=_object_info_for(compiled.graph))
    assert receipt.status == "completed"

    submitted = fake_comfy.prompts[list(fake_comfy.prompts)[0]]["prompt"]
    node_inputs = submitted["31"]["inputs"]
    assert node_inputs["ref_videos.ref_video_0"] == ["26", 0]
    assert node_inputs["ref_videos.ref_video_1"] == ["27", 0]
    assert node_inputs["ref_video_audios.ref_video_audio_0"] == ["26", 2]
    assert "ref_video_audios.ref_video_audio_1" not in node_inputs


@requires_ffmpeg
def test_snapshot_preview_freezes_soundtrack_labels_and_recipe_identity(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, state, shots = _prepare_two_shots_with_image(client)
        shot_id = shots[0]["id"]
        image = _image_binding(state, shot_id)

        src = _upload_video(client, pid, entity_name="环境声参考", duration_s=6.0)
        kept = _derive(client, pid, src["id"], start_s=0.0, end_s=5.0, keep_audio=True).json()["asset"]
        muted = _derive(client, pid, src["id"], start_s=0.0, end_s=5.0, keep_audio=False).json()["asset"]

        def _preview_with(video_asset_id: str) -> dict:
            _promote(client, pid, video_asset_id)
            bound = _bind(
                client, pid, shot_id,
                [
                    {"asset_version_id": image["asset_version_id"], "use_as": "image", "role_label": "林晚"},
                    {"asset_version_id": video_asset_id, "use_as": "video", "role_label": "环境声参考"},
                ],
            )
            assert bound.status_code == 200, bound.text
            frozen = client.post(
                f"{M4}/{pid}/shots/{shot_id}/prompt/freeze",
                headers=LOCAL_ACTION_HEADERS,
                json={"prompt_text": "detailed_description:\n林晚在雨夜撑伞回头。"},
            )
            assert frozen.status_code == 200, frozen.text
            preview = client.post(
                f"{M4}/{pid}/production/snapshot/preview",
                headers=LOCAL_ACTION_HEADERS,
                json={
                    "scope_kind": "shot",
                    "scope_target_ids": [shot_id],
                    "provider": "mock",
                    "resolution_scale": 0.5,
                },
            )
            assert preview.status_code == 200, preview.text
            return preview.json()["items"][0]

        kept_item = _preview_with(kept["id"])
        kept_video = next(m for m in kept_item["reference_manifest"] if m["use_as"] == "video")
        assert kept_video["soundtrack"] is True
        assert kept_video["audio_label"] == "<Audio 1>"
        assert kept_video["has_audio"] is True
        assert kept_video["video_clip"]["keep_audio"] is True

        muted_item = _preview_with(muted["id"])
        muted_video = next(m for m in muted_item["reference_manifest"] if m["use_as"] == "video")
        assert "soundtrack" not in muted_video
        assert "audio_label" not in muted_video
        assert muted_video["has_audio"] is False

        # Keeping the soundtrack is a different execution identity, not a cosmetic flag.
        assert kept_item["recipe_sha256"] != muted_item["recipe_sha256"]


@requires_ffmpeg
def test_job_output_adoption_guards_and_is_idempotent(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, state, shots = _prepare_two_shots_with_image(client)
        shot1, shot2 = shots[0]["id"], shots[1]["id"]

        for shot_id in (shot1, shot2):
            frozen = client.post(
                f"{M4}/{pid}/shots/{shot_id}/prompt/freeze",
                headers=LOCAL_ACTION_HEADERS,
                json={"prompt_text": f"detailed_description:\n镜头 {shot_id[:6]} 的画面。"},
            )
            assert frozen.status_code == 200, frozen.text

        run = client.post(
            f"{M4}/{pid}/production/runs",
            headers=LOCAL_ACTION_HEADERS,
            json={"scope_kind": "project", "provider": "mock", "resolution_scale": 0.5},
        )
        assert run.status_code == 201, run.text
        jobs = {job["shot_id"]: job["id"] for job in run.json()["run"]["jobs"]}

        payload = make_test_video_bytes(duration_s=4, width=256, height=256, with_audio=False)
        digest = sha256_bytes(payload)
        out_rel = f"projects/{pid}/outputs/ep01-s01.mp4"
        out_path = app.state.m4_root / out_rel
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(payload)

        with app.state.m4_session_factory.begin() as db:
            passed = db.get(M4Job, jobs[shot1])
            passed.status = "PASSED"
            passed.provider = "comfyui"
            passed.output_storage_path = out_rel
            passed.output_sha256 = digest
            passed.output_bytes = len(payload)

        adopted = client.post(
            f"{M4}/{pid}/jobs/{jobs[shot1]}/adopt-as-video-reference",
            headers=LOCAL_ACTION_HEADERS,
        )
        assert adopted.status_code == 200, adopted.text
        body = adopted.json()
        assert body["reused_existing"] is False
        asset = body["asset"]
        assert asset["source_kind"] == "job_output_reuse"
        assert asset["status"] == "promoted"
        assert asset["sha256"] == digest
        assert asset["provenance"]["reused_job_id"] == jobs[shot1]
        assert asset["provenance"]["reused_output_sha256"] == digest

        again = client.post(
            f"{M4}/{pid}/jobs/{jobs[shot1]}/adopt-as-video-reference",
            headers=LOCAL_ACTION_HEADERS,
        )
        assert again.status_code == 200, again.text
        assert again.json()["reused_existing"] is True
        assert again.json()["asset"]["id"] == asset["id"]

        # A job that has not passed cannot be adopted.
        not_passed = client.post(
            f"{M4}/{pid}/jobs/{jobs[shot2]}/adopt-as-video-reference",
            headers=LOCAL_ACTION_HEADERS,
        )
        assert not_passed.status_code == 409, not_passed.text
        assert not_passed.json()["detail"]["code"] == "M4_JOB_OUTPUT_NOT_PASSED"

        with app.state.m4_session_factory.begin() as db:
            mock_job = db.get(M4Job, jobs[shot2])
            mock_job.status = "PASSED"
            mock_job.provider = "mock"
            mock_job.output_storage_path = out_rel
            mock_job.output_sha256 = digest
            mock_job.output_bytes = len(payload)

        mock_refused = client.post(
            f"{M4}/{pid}/jobs/{jobs[shot2]}/adopt-as-video-reference",
            headers=LOCAL_ACTION_HEADERS,
        )
        assert mock_refused.status_code == 409, mock_refused.text
        assert mock_refused.json()["detail"]["code"] == "M4_JOB_OUTPUT_MOCK_FORBIDDEN"

        with app.state.m4_session_factory.begin() as db:
            tampered = db.get(M4Job, jobs[shot2])
            tampered.provider = "comfyui"
            tampered.output_sha256 = "0" * 64

        sha_refused = client.post(
            f"{M4}/{pid}/jobs/{jobs[shot2]}/adopt-as-video-reference",
            headers=LOCAL_ACTION_HEADERS,
        )
        assert sha_refused.status_code == 409, sha_refused.text
        assert sha_refused.json()["detail"]["code"] == "M4_JOB_OUTPUT_SHA_MISMATCH"

        out_path.unlink()
        with app.state.m4_session_factory.begin() as db:
            missing = db.get(M4Job, jobs[shot2])
            missing.output_sha256 = digest

        missing_refused = client.post(
            f"{M4}/{pid}/jobs/{jobs[shot2]}/adopt-as-video-reference",
            headers=LOCAL_ACTION_HEADERS,
        )
        assert missing_refused.status_code == 409, missing_refused.text
        assert missing_refused.json()["detail"]["code"] == "M4_JOB_OUTPUT_FILE_MISSING"


@requires_ffmpeg
def test_same_scene_cut_continuity_slot_is_counted_in_binding_capacity(tmp_path):
    """2 user videos + same_scene_cut prev_tail = 3/3 ok; 3 user videos + prev_tail = 4/3 refused."""
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, state = _prepare_project(client, _THREE_SHOT_TEXT)
        req_id = state["requirements"][0]["id"]
        from tests.manual4.test_p4_production import _minimal_png

        up = client.post(
            f"{M4}/{pid}/assets/upload",
            headers=LOCAL_ACTION_HEADERS,
            data={"family": "character", "entity_name": "林晚", "requirement_id": req_id},
            files={"file": ("linwan.png", _minimal_png(), "image/png")},
        )
        state = client.post(
            f"{M4}/{pid}/assets/{up.json()['asset']['id']}/promote",
            headers=LOCAL_ACTION_HEADERS,
            json={},
        ).json()["state"]
        shot1, _shot2, shot3 = state["shots"]
        image = _image_binding(state, shot3["id"])

        opt = client.put(
            f"{M4}/{pid}/shots/{shot3['id']}/render-options",
            headers=LOCAL_ACTION_HEADERS,
            json={
                "continuity_mode": "same_scene_cut",
                "anchor_shot_id": shot1["id"],
                "carry_prev_tail": True,
            },
        )
        assert opt.status_code == 200, opt.text

        videos = []
        for idx in range(3):
            vid = _upload_video(
                client, pid, entity_name=f"视频{idx + 1}", filename=f"sc{idx}.mp4",
                duration_s=3.0, with_audio=False,
            )
            _promote(client, pid, vid["id"])
            videos.append(vid)

        overflow = _bind(
            client, pid, shot3["id"],
            [{"asset_version_id": image["asset_version_id"], "use_as": "image"}]
            + [{"asset_version_id": v["id"], "use_as": "video"} for v in videos],
        )
        assert overflow.status_code == 422, overflow.text
        assert overflow.json()["detail"]["code"] == "M4_REF2VA_SLOT_LIMIT_EXCEEDED"
        assert "同场景连续性" in overflow.json()["detail"]["message"]


@requires_ffmpeg
def test_reordering_videos_updates_labels_invalidates_only_that_shot(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, state, shots = _prepare_two_shots_with_image(client)
        shot1, shot2 = shots[0]["id"], shots[1]["id"]
        img1 = _image_binding(state, shot1)

        v1_up = _upload_video(
            client, pid, entity_name="动作A", filename="a.mp4", duration_s=3.0, with_audio=False,
        )
        v2_up = _upload_video(
            client, pid, entity_name="运镜B", filename="b.mp4", duration_s=3.0, with_audio=False,
        )
        v1 = _promote(client, pid, v1_up["id"])
        v2 = _promote(client, pid, v2_up["id"])

        b1 = _bind(
            client, pid, shot1,
            [
                {"asset_version_id": img1["asset_version_id"], "use_as": "image", "role_label": "林晚"},
                {"asset_version_id": v1["id"], "use_as": "video", "role_label": "动作A"},
                {"asset_version_id": v2["id"], "use_as": "video", "role_label": "运镜B"},
            ],
        )
        assert b1.status_code == 200, b1.text
        sha_before = _shot_row(b1.json()["state"], shot1)["reference_manifest_sha256"]

        for sid in (shot1, shot2):
            frz = client.post(
                f"{M4}/{pid}/shots/{sid}/prompt/freeze",
                headers=LOCAL_ACTION_HEADERS,
                json={"prompt_text": f"detailed_description:\n镜头 {sid[:6]} 参考 <Video 1> 与 <Video 2>。"},
            )
            assert frz.status_code == 200, frz.text

        # Swap v1 and v2 on shot1 only
        b2 = _bind(
            client, pid, shot1,
            [
                {"asset_version_id": img1["asset_version_id"], "use_as": "image", "role_label": "林晚"},
                {"asset_version_id": v2["id"], "use_as": "video", "role_label": "运镜B"},
                {"asset_version_id": v1["id"], "use_as": "video", "role_label": "动作A"},
            ],
            expected_manifest_sha256=sha_before,
        )
        assert b2.status_code == 200, b2.text
        row1 = _shot_row(b2.json()["state"], shot1)
        assert row1["reference_manifest_sha256"] != sha_before
        vid_labels = [(b["asset_version_id"], b["h3_label"]) for b in row1["bindings"] if b["use_as"] == "video"]
        assert vid_labels == [(v2["id"], "<Video 1>"), (v1["id"], "<Video 2>")]

        prod = client.get(f"{M4}/{pid}/production/state").json()
        p_shots = {s["id"]: s for ep in prod["episodes"] for s in ep["shots"]}
        assert p_shots[shot1]["prompt_valid_for_run"] is False
        assert p_shots[shot2]["prompt_valid_for_run"] is True


@requires_ffmpeg
def test_cross_project_library_video_adoption_preserves_audio_fact_and_clips(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid1, _state1, _shots1 = _prepare_two_shots_with_image(client)
        src = _upload_video(
            client, pid1, entity_name="跨项目运镜", filename="shared.mp4", duration_s=6.0, with_audio=True,
        )
        promoted = _promote(client, pid1, src["id"])
        assert promoted["library_version_id"]

        pid2, _state2, shots2 = _prepare_two_shots_with_image(client)
        adopted = client.post(
            f"{M4}/{pid2}/materials/library/adopt",
            headers=LOCAL_ACTION_HEADERS,
            json={
                "version_id": promoted["library_version_id"],
                "family": "reference_video",
                "shot_ids": [shots2[0]["id"]],
            },
        )
        assert adopted.status_code == 200, adopted.text
        adopted_asset = adopted.json()["asset"]
        assert adopted_asset["provenance"].get("has_audio") is True

        clipped = _derive(client, pid2, adopted_asset["id"], start_s=1.0, end_s=4.0, keep_audio=False)
        assert clipped.status_code == 200, clipped.text
        assert clipped.json()["asset"]["provenance"]["has_audio"] is False


@requires_ffmpeg
def test_auto_mode_keeps_ref2va_with_video_and_explicit_fl2va_warns(tmp_path):
    from shine.h3.mode_policy import resolve_shot_generation_mode
    from shine.schemas import GenerationMode

    # Auto on empty scene with video must stay Ref2VA (never silently route to I2VA/FL2VA)
    auto_res = resolve_shot_generation_mode(
        explicit_mode="auto",
        fl2va_ready=True,
        visible_subjects=[],
        explicitly_empty=True,
        has_video_reference=True,
        scene_picture_count=1,
        picture_count=1,
    )
    assert auto_res.mode == GenerationMode.REF2VA

    # Explicit FL2VA with video warns clearly that the video reference will be ignored
    forced = resolve_shot_generation_mode(
        explicit_mode="FL2VA",
        fl2va_ready=True,
        has_video_reference=True,
        first_frame_bound=True,
        last_frame_bound=True,
        first_frame_asset_id="a1",
        last_frame_asset_id="a2",
    )
    assert forced.mode == GenerationMode.FL2VA
    assert forced.ignores_subject_references is True
    assert forced.warning and "视频参考" in forced.warning


@requires_ffmpeg
def test_freeze_prompt_reuses_single_verdict_and_allows_video_only_shot(tmp_path):
    app, _ = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, _state, shots = _prepare_two_shots_with_image(client)
        shot_id = shots[0]["id"]
        vid_up = _upload_video(
            client, pid, entity_name="纯视频运镜", filename="vo.mp4", duration_s=4.0, with_audio=False,
        )
        vid = _promote(client, pid, vid_up["id"])
        # Bind ONLY the video (0 images)
        bound = _bind(client, pid, shot_id, [{"asset_version_id": vid["id"], "use_as": "video", "role_label": "运镜"}])
        assert bound.status_code == 200, bound.text
        assert _shot_row(bound.json()["state"], shot_id)["ref2va_ready"] is True

        frozen = client.post(
            f"{M4}/{pid}/shots/{shot_id}/prompt/freeze",
            headers=LOCAL_ACTION_HEADERS,
            json={"prompt_text": "detailed_description:\n参考 <Video 1> 的横向运镜。"},
        )
        assert frozen.status_code == 200, frozen.text

        preview = client.post(
            f"{M4}/{pid}/production/snapshot/preview",
            headers=LOCAL_ACTION_HEADERS,
            json={
                "scope_kind": "shot",
                "scope_target_ids": [shot_id],
                "provider": "mock",
                "resolution_scale": 0.5,
            },
        )
        assert preview.status_code == 200, preview.text
        item = preview.json()["items"][0]
        assert item["generation_mode"] == "Ref2VA"
        assert [m["h3_label"] for m in item["reference_manifest"]] == ["<Video 1>"]
