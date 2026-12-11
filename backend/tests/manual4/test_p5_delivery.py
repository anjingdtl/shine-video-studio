"""P5 acceptance tests: Manual4 EDL assembly, real FFmpeg concat, SHA-bound acceptance & isolation."""

from __future__ import annotations

import shutil
import sqlite3
import struct
import subprocess
import zlib

import pytest
from fastapi.testclient import TestClient

from shine.config import Settings
from shine.db import Base, make_engine, make_session_factory
from shine.main import create_app
from shine.manual4.materials.probe import make_mp4_fixture, probe_file
from shine.manual4.storage.files import sha256_bytes, store_m4_bytes
from shine.manual4.storage.models import M4EpisodePlan, M4Job, M4ProductionRun, M4Shot
from shine.manual4.worker import execute_next_m4_run

pytestmark = pytest.mark.integration

LOCAL_ACTION_HEADERS = {"x-shine-local-action": "1"}


def _minimal_png(width: int = 16, height: int = 16) -> bytes:
    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw = b"".join(b"\x00" + (b"\x10\x40\x90" * width) for _ in range(height))
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b"")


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


def _setup_ready_two_shot_project(client: TestClient) -> tuple[str, str, list[dict]]:
    pid = client.post(
        "/api/v1/platform/manual4-projects",
        headers=LOCAL_ACTION_HEADERS,
        json={"title": "成片装配验收测试", "max_shot_seconds": 15.0},
    ).json()["id"]
    raw_text = (
        "第1集：夜雨（目标总时长：10s）\n"
        "第1镜（5s）：林晚走入窄巷。\n"
        "人物：林晚\n"
        "对白：林晚：「今晚风好大。」\n"
        "第2镜（5s）：林晚撑起油纸伞。\n"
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
    req_id = mat["requirements"][0]["id"]
    up = client.post(
        f"/api/v1/manual4/projects/{pid}/assets/upload",
        headers=LOCAL_ACTION_HEADERS,
        data={"family": "character", "entity_name": "林晚", "requirement_id": req_id},
        files={"file": ("linwan.png", _minimal_png(), "image/png")},
    ).json()["asset"]
    client.post(
        f"/api/v1/manual4/projects/{pid}/assets/{up['id']}/promote",
        headers=LOCAL_ACTION_HEADERS,
        json={},
    )
    prod = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
    ep_id = prod["episodes"][0]["id"]
    shots = prod["episodes"][0]["shots"]
    for idx, sh in enumerate(shots):
        client.post(
            f"/api/v1/manual4/projects/{pid}/shots/{sh['id']}/prompt/freeze",
            headers=LOCAL_ACTION_HEADERS,
            json={"prompt_text": f"detailed_description:\nShot {idx + 1} H3 prompt."},
        )
    return pid, ep_id, shots


def test_p5_offline_delivery_versioning_and_mock_acceptance_refusal(tmp_path):
    app, data_dir = _setup_m4_client(tmp_path)
    app.state.m4_delivery_assembler_stub = lambda *, episode_code, **_kw: {
        "bytes": make_mp4_fixture(duration_s=10.0, width=672, height=384, fps=24),
        "is_mock": True,
    }

    with TestClient(app) as client:
        pid, ep_id, _shots = _setup_ready_two_shot_project(client)
        run = client.post(
            f"/api/v1/manual4/projects/{pid}/production/runs",
            headers=LOCAL_ACTION_HEADERS,
            json={"scope_kind": "project", "provider": "mock", "resolution_scale": 0.5},
        ).json()["run"]
        execute_next_m4_run(
            app.state.session_factory,
            app.state.m4_session_factory,
            app.state.settings,
            app.state.m4_root,
            worker_id="p5-stub-w",
            video_stub=lambda *, shot_code, duration_s, width, height, **_kw: {
                "bytes": make_mp4_fixture(duration_s=duration_s, width=width, height=height, fps=24),
                "filename": f"{shot_code}.mp4",
                "is_mock": True,
            },
        )

        # Assemble v1
        deliv1 = client.post(
            f"/api/v1/manual4/projects/{pid}/episodes/{ep_id}/deliveries/assemble",
            headers=LOCAL_ACTION_HEADERS,
            json={"include_subtitles": True},
        )
        assert deliv1.status_code == 201
        d1 = deliv1.json()["delivery"]
        assert d1["version"] == 1
        assert d1["is_mock"] is True
        assert d1["has_subtitles"] is True
        srt = client.get(d1["subtitle_url"]).text
        assert "今晚风好大" in srt

        # Mock delivery MUST be refused for human acceptance
        refused = client.post(
            f"/api/v1/manual4/projects/{pid}/deliveries/{d1['id']}/accept",
            headers=LOCAL_ACTION_HEADERS,
            json={
                "decision": "accepted",
                "watched": True,
                "evidence": "ok",
                "expected_sha256": d1["sha256"],
            },
        )
        assert refused.status_code == 409
        assert refused.json()["detail"]["code"] == "M4_MOCK_DELIVERY_NOT_ACCEPTABLE"
        assert len(run["jobs"]) == 2

    with sqlite3.connect(data_dir / "shine.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM media_artifacts").fetchone()[0] == 0


def test_p5_real_ffmpeg_assembly_retake_replace_and_sha_bound_acceptance(tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg not installed on PATH")

    app, data_dir = _setup_m4_client(tmp_path)
    with TestClient(app) as client:
        pid, ep_id, shots = _setup_ready_two_shot_project(client)
        run = client.post(
            f"/api/v1/manual4/projects/{pid}/production/runs",
            headers=LOCAL_ACTION_HEADERS,
            json={"scope_kind": "project", "provider": "comfyui", "resolution_scale": 0.5},
        ).json()["run"]

        # Create real FFmpeg-encoded 5s video clips for each shot (matching frozen 5s shot duration)
        for idx, job in enumerate(run["jobs"]):
            clip_tmp = tmp_path / f"real_shot_{idx}.mp4"
            subprocess.run(
                [
                    ffmpeg, "-nostdin", "-y",
                    "-f", "lavfi", "-i", f"color=c={'blue' if idx == 0 else 'green'}:s=672x384:r=24:d=5.0",
                    "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000",
                    "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    str(clip_tmp),
                ],
                check=True,
                capture_output=True,
            )
            raw_mp4 = clip_tmp.read_bytes()
            rel, sha, _ = store_m4_bytes(app.state.m4_root, pid, "renders", f"shot_{idx}.mp4", raw_mp4)
            with app.state.m4_session_factory.begin() as mdb:
                j = mdb.get(M4Job, job["id"])
                j.status = "PASSED"
                j.output_storage_path = rel
                j.output_sha256 = sha
                j.output_bytes = len(raw_mp4)
                j.measured_duration_s = 5.0
                j.measured_width = 672
                j.measured_height = 384
                j.measured_fps = 24.0
                r = mdb.get(M4ProductionRun, run["id"])
                r.status = "COMPLETED"

        # A failed retake of the same frozen shot leaves its prior pass selectable for delivery.
        retake = client.post(
            f"/api/v1/manual4/projects/{pid}/shots/{shots[0]['id']}/retake",
            headers=LOCAL_ACTION_HEADERS,
            json={"provider": "comfyui", "resolution_scale": 0.5, "seed": 78},
        )
        assert retake.status_code == 201, retake.text
        with app.state.m4_session_factory.begin() as mdb:
            retake_run = retake.json()["run"]
            mdb.get(M4Job, retake_run["jobs"][0]["id"]).status = "FAILED"
            mdb.get(M4ProductionRun, retake_run["id"]).status = "FAILED"
        prod_state = client.get(f"/api/v1/manual4/projects/{pid}/production/state").json()
        assert prod_state["readiness"]["can_assemble_delivery"] is True
        assert prod_state["episodes"][0]["shots"][0]["latest_job"]["status"] == "FAILED"

        # Real FFmpeg assemble v1
        res1 = client.post(
            f"/api/v1/manual4/projects/{pid}/episodes/{ep_id}/deliveries/assemble",
            headers=LOCAL_ACTION_HEADERS,
            json={"include_subtitles": True},
        )
        assert res1.status_code == 201
        d1 = res1.json()["delivery"]
        assert d1["is_mock"] is False
        assert d1["version"] == 1
        assert d1["elapsed_seconds"] >= 0
        assert d1["duration_s"] is not None and 9.5 <= d1["duration_s"] <= 10.5
        media_resp = client.get(d1["media_url"])
        assert media_resp.status_code == 200
        assert sha256_bytes(media_resp.content) == d1["sha256"]

        # Watched declaration required for accepted
        no_watch = client.post(
            f"/api/v1/manual4/projects/{pid}/deliveries/{d1['id']}/accept",
            headers=LOCAL_ACTION_HEADERS,
            json={
                "decision": "accepted",
                "watched": False,
                "evidence": "",
                "expected_sha256": d1["sha256"],
            },
        )
        assert no_watch.status_code == 422

        # Wrong SHA-256 refused
        bad_sha = client.post(
            f"/api/v1/manual4/projects/{pid}/deliveries/{d1['id']}/accept",
            headers=LOCAL_ACTION_HEADERS,
            json={
                "decision": "accepted",
                "watched": True,
                "evidence": "checked",
                "expected_sha256": "0" * 64,
            },
        )
        assert bad_sha.status_code == 409

        # Valid acceptance transitions Stage 4 done -> True!
        acc = client.post(
            f"/api/v1/manual4/projects/{pid}/deliveries/{d1['id']}/accept",
            headers=LOCAL_ACTION_HEADERS,
            json={
                "decision": "accepted",
                "watched": True,
                "evidence": "全片核对通过",
                "expected_sha256": d1["sha256"],
                "request_id": "req-acc-1",
            },
        )
        assert acc.status_code == 200
        assert acc.json()["acceptance"]["decision"] == "accepted"
        assert acc.json()["state"]["readiness"]["stages"][3]["done"] is True
        assert d1["delivery_format"] == "lossless_mkv"
        assert d1["file_extension"] == ".mkv"
        deliv_path = app.state.m4_root / "projects" / pid / "deliveries" / d1["sha256"][:2] / f"{d1['sha256']}.mkv"
        info = probe_file(deliv_path)
        assert info.has_video is True
        assert info.video_codec == "h264"
        assert info.audio_codec == "flac"

        # Optional ProRes 422 HQ MOV with burned subtitles -> new version, single ProRes pass
        res_mov = client.post(
            f"/api/v1/manual4/projects/{pid}/episodes/{ep_id}/deliveries/assemble",
            headers=LOCAL_ACTION_HEADERS,
            json={"include_subtitles": True, "burn_subtitles": True, "delivery_format": "prores_mov"},
        )
        assert res_mov.status_code == 201, res_mov.text
        d_mov = res_mov.json()["delivery"]
        assert d_mov["version"] == 2
        assert d_mov["delivery_format"] == "prores_mov"
        assert d_mov["file_extension"] == ".mov"
        mov_path = app.state.m4_root / "projects" / pid / "deliveries" / d_mov["sha256"][:2] / f"{d_mov['sha256']}.mov"
        mov_info = probe_file(mov_path)
        assert mov_info.video_codec == "prores"
        assert mov_info.audio_codec == "pcm_s24le"

        # Another episode's missing references must not take away this episode's delivery.
        with app.state.m4_session_factory.begin() as mdb:
            first_episode = mdb.get(M4EpisodePlan, ep_id)
            further_episode = M4EpisodePlan(
                project_id=pid, storyboard_revision_id=first_episode.storyboard_revision_id,
                episode_no=2, episode_code="ep02", title="下一集", planned_total_seconds=5,
            )
            mdb.add(further_episode)
            mdb.flush()
            mdb.add(M4Shot(
                project_id=pid, storyboard_revision_id=first_episode.storyboard_revision_id,
                episode_id=further_episode.id, shot_no=1, shot_code="ep02-s01", target_seconds=5,
            ))
        delivery_state = client.get(f"/api/v1/manual4/projects/{pid}/delivery/state").json()
        assert delivery_state["readiness"]["stages"][1]["done"] is False
        assert delivery_state["readiness"]["can_assemble_delivery"] is True
        assert [ep["ready_to_assemble"] for ep in delivery_state["episodes"]] == [True, False]

    with sqlite3.connect(data_dir / "shine.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM media_artifacts").fetchone()[0] == 0


def test_p5_subtitle_font_size_validation_and_ass_conversion(tmp_path):
    from shine.manual4.delivery.assembler import srt_to_ass

    ass_small = srt_to_ass("1\n00:00:00,000 --> 00:00:02,500\n林晚：今晚风好大。\n", font_size=24)
    ass_large = srt_to_ass("1\n00:00:00,000 --> 00:00:02,500\n林晚：今晚风好大。\n", font_size=68)
    assert "PlayResX: 1280" in ass_small
    assert "PlayResY: 720" in ass_small
    assert "Style: Default,Arial,24," in ass_small
    assert "Style: Default,Arial,68," in ass_large
    assert "Dialogue: 0,0:00:00.00,0:00:02.50,Default,,0,0,0,,林晚：今晚风好大。" in ass_small

    app, _data_dir = _setup_m4_client(tmp_path)
    seen_font_sizes: list[int] = []

    def _stub_asm(*, episode_code, subtitle_font_size=40, **_kw):
        seen_font_sizes.append(subtitle_font_size)
        return {
            "bytes": make_mp4_fixture(duration_s=10.0, width=672, height=384, fps=24)
            + f"-fs{subtitle_font_size}".encode(),
            "is_mock": True,
        }

    app.state.m4_delivery_assembler_stub = _stub_asm
    with TestClient(app) as client:
        pid, ep_id, _shots = _setup_ready_two_shot_project(client)
        client.post(
            f"/api/v1/manual4/projects/{pid}/production/runs",
            headers=LOCAL_ACTION_HEADERS,
            json={"scope_kind": "project", "provider": "mock", "resolution_scale": 0.5},
        )
        execute_next_m4_run(
            app.state.session_factory,
            app.state.m4_session_factory,
            app.state.settings,
            app.state.m4_root,
            worker_id="p5-font-w",
            video_stub=lambda *, shot_code, duration_s, width, height, **_kw: {
                "bytes": make_mp4_fixture(duration_s=duration_s, width=width, height=height, fps=24),
                "filename": f"{shot_code}.mp4",
                "is_mock": True,
            },
        )

        # Out-of-range font size refused with 422
        bad = client.post(
            f"/api/v1/manual4/projects/{pid}/episodes/{ep_id}/deliveries/assemble",
            headers=LOCAL_ACTION_HEADERS,
            json={"include_subtitles": True, "burn_subtitles": True, "subtitle_font_size": 8},
        )
        assert bad.status_code == 422

        d1 = client.post(
            f"/api/v1/manual4/projects/{pid}/episodes/{ep_id}/deliveries/assemble",
            headers=LOCAL_ACTION_HEADERS,
            json={"include_subtitles": True, "burn_subtitles": True, "subtitle_font_size": 28},
        )
        assert d1.status_code == 201
        assert d1.json()["delivery"]["version"] == 1

        # Changing font size busts shots_digest and produces v2
        d2 = client.post(
            f"/api/v1/manual4/projects/{pid}/episodes/{ep_id}/deliveries/assemble",
            headers=LOCAL_ACTION_HEADERS,
            json={"include_subtitles": True, "burn_subtitles": True, "subtitle_font_size": 64},
        )
        assert d2.status_code == 201
        assert d2.json()["delivery"]["version"] == 2
        assert seen_font_sizes == [28, 64]


def test_p5_default_no_subtitles_and_srt_omits_speaker_prefix(tmp_path):
    """Bugs 2 & 3: default delivery produces no subtitles; explicit SRT emits dialogue text only."""
    from sqlalchemy import select

    from shine.manual4.delivery.assembler import INCLUDE_SUBTITLES_DEFAULT, M4ClipSpec, build_episode_srt
    from shine.manual4.storage.models import M4AuditEvent

    assert INCLUDE_SUBTITLES_DEFAULT is False

    # Direct unit test: speaker name & parenthetical voice annotation never enter SRT text.
    clip = M4ClipSpec(
        job_id="j1",
        shot_id="s1",
        shot_code="ep01-s01",
        storage_path="renders/s1.mp4",
        expected_sha256="a" * 64,
        in_s=0.0,
        out_s=6.0,
        target_width=1344,
        target_height=768,
    )
    unit_srt = build_episode_srt(
        [
            (
                clip,
                [
                    {
                        "speaker": "张传勋（普通话，年轻男声偏圆，语气随意，语速偏快，音量中，得意）",
                        "text": "电教楼旁有条小路，直通宿舍。",
                    },
                    {
                        "speaker": "旁白（男声，沉稳，叙述调，音量中）",
                        "text": "夜风吹过教学楼的走廊。",
                    },
                ],
            )
        ]
    )
    assert "电教楼旁有条小路，直通宿舍。" in unit_srt
    assert "夜风吹过教学楼的走廊。" in unit_srt
    for forbidden in ("张传勋", "旁白", "普通话", "年轻男声", "沉稳", "："):
        assert forbidden not in unit_srt

    app, _data_dir = _setup_m4_client(tmp_path)
    app.state.m4_delivery_assembler_stub = lambda *, episode_code, **_kw: {
        "bytes": make_mp4_fixture(duration_s=10.0, width=672, height=384, fps=24),
        "is_mock": True,
    }
    with TestClient(app) as client:
        pid, ep_id, shots = _setup_ready_two_shot_project(client)
        with app.state.m4_session_factory.begin() as mdb:
            mdb.get(M4Shot, shots[0]["id"]).dialogue = [
                {
                    "speaker": "张传勋（普通话，年轻男声偏圆，语气随意，语速偏快，音量中，得意）",
                    "text": "电教楼旁有条小路，直通宿舍。",
                }
            ]
        client.post(
            f"/api/v1/manual4/projects/{pid}/production/runs",
            headers=LOCAL_ACTION_HEADERS,
            json={"scope_kind": "project", "provider": "mock", "resolution_scale": 0.5},
        )
        execute_next_m4_run(
            app.state.session_factory,
            app.state.m4_session_factory,
            app.state.settings,
            app.state.m4_root,
            worker_id="p5-default-sub-w",
            video_stub=lambda *, shot_code, duration_s, width, height, **_kw: {
                "bytes": make_mp4_fixture(duration_s=duration_s, width=width, height=height, fps=24),
                "filename": f"{shot_code}.mp4",
                "is_mock": True,
            },
        )

        # Delivery state exposes the single default fact.
        state_resp = client.get(f"/api/v1/manual4/projects/{pid}/delivery/state").json()
        assert state_resp["assembly_defaults"]["include_subtitles"] is False

        # Default assembly without include_subtitles produces NO subtitles.
        d_default = client.post(
            f"/api/v1/manual4/projects/{pid}/episodes/{ep_id}/deliveries/assemble",
            headers=LOCAL_ACTION_HEADERS,
            json={},
        )
        assert d_default.status_code == 201, d_default.text
        deliv_default = d_default.json()["delivery"]
        assert deliv_default["has_subtitles"] is False
        assert deliv_default["subtitle_url"] is None

        # Explicit opt-in produces SRT with dialogue text only (no speaker prefix / voice description).
        d_sub = client.post(
            f"/api/v1/manual4/projects/{pid}/episodes/{ep_id}/deliveries/assemble",
            headers=LOCAL_ACTION_HEADERS,
            json={"include_subtitles": True},
        )
        assert d_sub.status_code == 201, d_sub.text
        deliv_sub = d_sub.json()["delivery"]
        assert deliv_sub["has_subtitles"] is True
        assert deliv_sub["subtitle_url"] is not None
        srt_body = client.get(deliv_sub["subtitle_url"]).text
        assert "电教楼旁有条小路，直通宿舍。" in srt_body
        assert "张传勋" not in srt_body
        assert "普通话" not in srt_body
        assert "年轻男声" not in srt_body

        # Audit events truthfully record include_subtitles & has_subtitles for both deliveries.
        with app.state.m4_session_factory() as mdb:
            ev_default = mdb.scalar(
                select(M4AuditEvent).where(
                    M4AuditEvent.event_type == "M4_DELIVERY_ASSEMBLED",
                    M4AuditEvent.entity_id == deliv_default["id"],
                )
            )
            ev_sub = mdb.scalar(
                select(M4AuditEvent).where(
                    M4AuditEvent.event_type == "M4_DELIVERY_ASSEMBLED",
                    M4AuditEvent.entity_id == deliv_sub["id"],
                )
            )
            assert ev_default is not None
            assert ev_default.payload["include_subtitles"] is False
            assert ev_default.payload["has_subtitles"] is False
            assert ev_sub is not None
            assert ev_sub.payload["include_subtitles"] is True
            assert ev_sub.payload["has_subtitles"] is True
