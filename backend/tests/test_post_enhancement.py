"""Post-delivery contract tests. Only the neural step is substituted here, never in GPU acceptance."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from shine import api_post_enhancement as post
from shine.comfy.client import ComfySubmissionUncertain
from shine.comfyops import relay_stage as stage
from shine.comfyops.relayvsr import source_digest
from shine.foundation import h3
from shine.manual4.storage.models import M4Delivery, M4DeliveryAcceptance
from shine.media.post_media import PostError, geometry, probe, run
from shine.models import MediaArtifact, PostEnhancementOrder, RelayUpscaleItem, utcnow
from tests.conftest import create_project
from tests.test_delivery_acceptance import LOCAL, _decide

pytestmark = pytest.mark.full


def base(pid):
    return f"/api/v1/platform/projects/{pid}/post-enhancement-orders"


def write_reel(path, settings, audio):
    path.parent.mkdir(exist_ok=True, parents=True)
    args = []
    for hz in audio:
        args.extend(["-f", "lavfi", "-i", f"sine=sample_rate=44100:frequency={hz}:duration=1"])
    run(
        settings.ffmpeg_path,
        "-nostdin",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=s=160x96:r=24:d=1",
        *args,
        *[arg for i in range(1 + len(audio)) for arg in ("-map", str(i))],
        "-c:v",
        "libx264",
        "-c:a",
        "pcm_s16le" if path.suffix == ".mov" else "flac",
        path,
    )
    return source_digest(path)


def seed(api, monkeypatch, audio=(350,), accepted=True, ext=".mkv"):
    client, factory, settings = api
    monkeypatch.setattr(post, "relayvsr_machine_readiness", lambda *_: {"available": True})
    pid = create_project(client)
    rel = f"artifacts/{pid}/delivery/source{ext}"
    path = settings.data_dir / rel
    sha = write_reel(path, settings, audio)
    with factory.begin() as db:
        a = MediaArtifact(
            project_id=pid,
            artifact_kind="delivery",
            storage_path=rel,
            sha256=sha,
            content_type="video/x-matroska",
            byte_size=path.stat().st_size,
            provenance={"segment_frames": [11, 13]},
        )
        db.add(a)
        db.flush()
        did = a.id
    if accepted:
        assert _decide(client, did, sha).status_code == 200
    req = {"source_delivery_id": did, "expected_source_sha256": sha, "target_profile": "x2"}
    return base(pid), req, path


def process(api, limit=1):
    _, factory, settings = api
    return stage.run_pending_relay_items(
        factory, settings=settings, worker_id="unit", comfy_client=object(), limit=limit
    )


def submission(client, url, body):
    r = client.post(url, json=body, headers=LOCAL)
    assert r.status_code == 202, r.text
    return r.json()


def fake_step(calls):
    def step(_client, source, *, work_dir, on_before_submit, on_submitted, video_only, **kwargs):
        assert video_only
        calls.append(True)
        on_before_submit({"intent_sha256": "d" * 64})
        on_submitted("test-" + str(len(calls)))
        path = work_dir / "fixture.mp4"
        run("ffmpeg", "-nostdin", "-v", "error", "-i", work_dir / "input.mp4", "-vf", "scale=iw*2:ih*2", "-an", path)
        return path.read_bytes(), {}

    return step


@pytest.mark.parametrize(
    ("w", "h", "target"),
    [(1344, 768, (2520, 1440)), (928, 544, (2456, 1440)), (960, 540, (2560, 1440)), (540, 960, (1440, 2560))],
)
def test_qhd_is_a_fit_not_a_crop(w, h, target):
    g = geometry(w, h, "qhd_fit")
    assert (g["delivery_width"], g["delivery_height"]) == target
    assert g["native_model_width"] == w * 2
    with pytest.raises(PostError):
        geometry(2560, 1440, "qhd_fit")


def test_source_version_approval_and_no_side_effects(api, monkeypatch):
    client, factory, _ = api
    url, body, path = seed(api, monkeypatch, accepted=False)
    assert client.post(url, json=body).status_code == 403
    assert client.post(url, json=body, headers=LOCAL).json()["detail"]["code"] == "POST_SOURCE_NOT_ACCEPTED"
    assert _decide(client, body["source_delivery_id"], body["expected_source_sha256"]).status_code == 200
    assert client.post(url, json={**body, "expected_source_sha256": "0" * 64}, headers=LOCAL).status_code == 409
    assert client.post(url, json={**body, "source_path": "outside.mkv"}, headers=LOCAL).status_code == 422
    assert client.post(url, json={**body, "engine": "h3_ic"}, headers=LOCAL).status_code == 422
    monkeypatch.setattr(post, "relayvsr_machine_readiness", lambda *_: {"available": False})
    assert client.post(url, json=body, headers=LOCAL).json()["detail"]["code"] == "POST_ENGINE_UNAVAILABLE"
    path.write_bytes(b"changed")
    assert client.post(url, json=body, headers=LOCAL).json()["detail"]["code"] == "POST_SOURCE_CHANGED"
    with factory() as db:
        assert not db.scalar(select(PostEnhancementOrder))


def test_concurrent_submit_cancel_and_refresh(api, monkeypatch):
    client, factory, _ = api
    url, body, _ = seed(api, monkeypatch)
    with ThreadPoolExecutor(2) as pool:
        assert len({f["id"] for f in pool.map(lambda _: submission(client, url, body), range(2))}) == 1
    first = submission(client, url, body)
    detail = url + "/" + first["id"]
    assert client.post(detail + "/cancel", headers=LOCAL).json()["status"] == "CANCELLED"
    assert process(api) == 0
    assert client.post(detail + "/retry", headers=LOCAL).json()["status"] == "PENDING"
    assert client.post(detail + "/retry", headers=LOCAL).status_code == 409
    assert submission(client, url, {**body, "target_profile": "qhd_fit"})["id"] != first["id"]
    assert len(client.get(url, params={"source_delivery_id": body["source_delivery_id"]}).json()["orders"]) == 2
    with factory() as db:
        assert [r.status for r in post.items_for(db, first["id"])] == ["PENDING", "WAITING"]


@pytest.mark.parametrize(("audio", "ext"), [((), ".mkv"), ((350, 450), ".mkv"), ((440,), ".mov")])
def test_render_failure_resume_no_resubmit_or_original_mutation(api, monkeypatch, audio, ext):
    client, factory, settings = api
    url, body, path = seed(api, monkeypatch, audio=audio, ext=ext)
    order = submission(client, url, body)
    detail = url + "/" + order["id"]
    calls = []
    monkeypatch.setattr(h3, "run_relayvsr_x2_upscale", fake_step(calls))
    assert process(api) == 1
    assert client.get(detail).json()["completed"] == 1

    def disk_full(*a, **kw):
        raise OSError(28, "disk full")

    with monkeypatch.context() as mp:
        mp.setattr("shine.media.post_media.finish", disk_full)
        assert process(api) == 1
    assert client.get(detail).json()["status"] == "FAILED"
    assert client.get(detail + "/media").status_code == 404
    assert source_digest(path) == body["expected_source_sha256"]
    assert client.post(detail + "/retry", headers=LOCAL).status_code == 200
    assert process(api) == 1
    result = client.get(detail).json()
    with factory() as db:
        rows = post.items_for(db, order["id"])
        assert [r.prompt_id for r in rows] == ["test-1", "test-2"]
        assert all(r.job_id is None for r in rows)
        assert db.get(MediaArtifact, body["source_delivery_id"]).sha256 == source_digest(path)
    assert result["status"] == "DELIVERED", result
    assert len(calls) == 2
    media = result["receipt"]["media"]
    assert (media["frames"], media["fps"], media["width"], media["height"]) == (24, [24, 1], 320, 192)
    assert media["tracks"] == probe(path, settings)["tracks"]
    assert client.get(detail + "/media", headers={"Range": "bytes=0-19"}).status_code == 206
    assert "attachment" in client.get(detail + "/media?download=true").headers["Content-Disposition"]
    assert submission(client, url, body)["receipt"] == result["receipt"]
    assert client.post(detail + "/cancel", headers=LOCAL).json()["status"] == "DELIVERED"


def test_lease_loss_and_unknown_submission_are_not_blindly_replayed(api, monkeypatch):
    client, factory, _ = api
    url, body, path = seed(api, monkeypatch)
    order = submission(client, url, body)
    detail = url + "/" + order["id"]
    with factory.begin() as db:
        old = stage.claim_relay_item(db, "stale")
        token = old.lease_owner
        key = old.id
        old.lease_expires_at = utcnow() - timedelta(seconds=1)
    calls = []

    def uncertain(*a, on_before_submit, **kw):
        calls.append(True)
        on_before_submit({"intent_sha256": "a" * 64})
        raise ComfySubmissionUncertain("unknown")

    monkeypatch.setattr(h3, "run_relayvsr_x2_upscale", uncertain)
    process(api)
    assert client.get(detail).json()["status"] == "NEEDS_REVIEW"
    assert client.post(detail + "/retry", headers=LOCAL).status_code == 409
    with factory.begin() as db:
        with pytest.raises(stage._ClaimLost):
            stage._owned(db, key, token)
        assert db.get(RelayUpscaleItem, key).external_outcome == "UNKNOWN"
    assert process(api) == 0 and len(calls) == 1
    assert source_digest(path) == body["expected_source_sha256"]


def test_manual4_accepted_version_stays_in_own_database(api, monkeypatch):
    client, factory, settings = api
    monkeypatch.setattr(post, "relayvsr_machine_readiness", lambda *_: {"available": True})

    def m4():
        return client.post("/api/v1/platform/manual4-projects", headers=LOCAL, json={"title": uuid4().hex}).json()["id"]

    pid = m4()
    other = m4()
    rel = f"projects/{pid}/deliveries/edit.mkv"
    sha = write_reel(settings.data_dir / "manual4" / rel, settings, [440])
    with client.app.state.m4_session_factory.begin() as db:
        row = M4Delivery(
            project_id=pid,
            run_id="test",
            episode_id="ep1",
            version=1,
            idempotency_key="test",
            edl_json=[{"rendered_frames": 9}, {"rendered_frames": 15}],
            shots_digest="c" * 64,
            status="DELIVERED",
            storage_path=rel,
            sha256=sha,
        )
        db.add(row)
        db.flush()
        did = row.id
        db.add(
            M4DeliveryAcceptance(
                project_id=pid,
                delivery_id=did,
                decision="accepted",
                watched=True,
                delivery_sha256=sha,
                request_id=uuid4().hex,
            )
        )
    body = {"expected_source_sha256": sha, "source_delivery_id": did}
    assert client.post(base(other), headers=LOCAL, json=body).status_code == 404
    order = submission(client, base(pid), body)
    assert client.get(base(other) + "/" + order["id"]).status_code == 404
    with factory() as db:
        assert db.get(PostEnhancementOrder, order["id"]).plan["segments"] == [[0, 9], [9, 24]]
        assert all(row.job_id is None for row in post.items_for(db, order["id"]))
        assert not db.get(MediaArtifact, did)


def test_mv_freezes_accepted_delivery_not_the_current_timeline(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from shine.main import create_app
    from shine.mv.service import import_music_master
    from tests.mv_closeout_support import make_wav
    from tests.test_mv_closeout_p104_master_hash import _deliver, _deliveries, _master_file, _produced

    monkeypatch.setattr(post, "relayvsr_machine_readiness", lambda *_: {"available": True})
    studio = _produced(tmp_path)
    master = _master_file(studio)
    _deliver(studio, "lossless_mkv")
    original = _deliveries(studio)[0]
    url = base(studio.pid)
    request = {"source_delivery_id": original.id, "expected_source_sha256": original.output_sha256}
    with TestClient(create_app(settings=studio.settings)) as client:
        refused = client.post(url, headers=LOCAL, json=request)
        assert refused.json()["detail"]["code"] == "POST_SOURCE_NOT_ACCEPTED", refused.text
        with studio.factory.begin() as db:
            import_music_master(
                db,
                studio.settings,
                studio.pid,
                filename="new.wav",
                raw_bytes=make_wav(tmp_path / "new.wav", freq=677).read_bytes(),
            )
        request["accept_mv"] = True
        order = submission(client, url, request)
        with studio.factory() as db:
            plan = db.get(PostEnhancementOrder, order["id"]).plan
            assert plan["source"]["master_id"] == original.master_id
            assert plan["source"]["timeline_revision_id"] == original.timeline_revision_id
            assert plan["segments"] == [[s["start_frame"], s["end_frame"]] for s in original.selection_snapshot_json]
        master.write_bytes(b"replaced")
        request["target_profile"] = "x2"
        refused = client.post(url, headers=LOCAL, json=request)
        assert refused.json()["detail"]["code"] == "POST_SOURCE_CHANGED"
        assert source_digest(studio.settings.data_dir / original.output_path) == original.output_sha256
        assert len(_deliveries(studio)) == 1


def test_busy_slot_keeps_one_pending_order_and_no_intent(api, monkeypatch):
    from contextlib import contextmanager

    @contextmanager
    def busy(*a, **kw):
        raise RuntimeError("GPU_BUSY")
        yield

    client, factory, _ = api
    url, body, _ = seed(api, monkeypatch)
    order = submission(client, url, body)
    monkeypatch.setattr(stage, "resource_slot", busy)
    assert process(api) == 0
    assert submission(client, url, body)["status"] == "PENDING"
    with factory() as db:
        a, b = post.items_for(db, order["id"])
        assert not a.intent_sha256 and a.lease_owner is None and b.status == "WAITING"
        assert a.payload["last_requeue"] == "GPU_BUSY"


def test_historical_aac_and_soft_subtitle_are_not_reencoded_or_shifted(tmp_path):
    from types import SimpleNamespace

    from shine.comfyops.relayvsr import mux_source_audio
    from shine.media.post_media import audio_hash

    settings = SimpleNamespace(ffmpeg_path="ffmpeg", ffprobe_path="ffprobe")
    src, upgraded, out = [tmp_path / n for n in ("source.mkv", "frames.mkv", "out.mkv")]
    sub = tmp_path / "words.srt"
    sub.write_text("1\n00:00:00,060 --> 00:00:00,760\nShine.\n", encoding="utf-8")
    run(
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=s=160x96:r=24:d=1",
        "-itsoffset",
        "0.125",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=315:duration=1",
        "-i",
        sub,
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-map",
        "2:s:0",
        "-c:v",
        "libx264",
        "-c:a",
        "aac",
        "-c:s",
        "srt",
        "-metadata:s:a:0",
        "language=zho",
        src,
    )
    run("ffmpeg", "-nostdin", "-v", "error", "-i", src, "-vf", "scale=320:192", "-an", "-sn", upgraded)
    assert mux_source_audio(upgraded, src, out) == []
    before = probe(src, settings)
    after = probe(out, settings)
    assert before["tracks"] == after["tracks"]
    assert [x[0] for x in before["tracks"]] == ["audio", "subtitle"]
    assert audio_hash(src, settings, before["tracks"]) == audio_hash(out, settings, after["tracks"])


def test_retry_abandoned_ack_reconciles_instead_of_submitting_again(api, monkeypatch):
    client, factory, _ = api
    url, body, path = seed(api, monkeypatch)
    order = submission(client, url, body)
    with factory.begin() as db:
        item = stage.claim_relay_item(db, "lost")
        stage._persist_intent(db, item, "d" * 64)
        stage._record_prompt_id(db, item, "previous")
        item.lease_expires_at = utcnow() - timedelta(seconds=1)
    looked_up = []

    def lookup(client, *, prompt_id, **kwargs):
        looked_up.append(prompt_id)
        return prompt_id, "not_found", None

    monkeypatch.setattr("shine.comfy.provider.reconcile_submission", lookup)
    monkeypatch.setattr(h3, "run_relayvsr_x2_upscale", lambda *a, **kw: pytest.fail("must not resubmit"))
    assert process(api) == 1
    assert looked_up == ["previous"]
    detail = url + "/" + order["id"]
    assert client.get(detail).json()["status"] == "NEEDS_REVIEW"
    assert client.post(detail + "/retry", headers=LOCAL).status_code == 409
    assert source_digest(path) == body["expected_source_sha256"]
