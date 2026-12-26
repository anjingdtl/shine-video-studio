"""MV 分组接续 M1/M2 测试：独立起拍与钉住续接、来源收敛、母带时钟、组首构图参考与幂等。"""

from __future__ import annotations

import wave

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from shine.h3.compiler import H3PromptCompiler
from shine.mv import MV_COMPILER_VERSION, MV_COMPILER_VERSION_COMPOSITION
from shine.mv.api import router as mv_router
from shine.mv.models import MVRenderJob
from shine.mv.timeline import mv_hold_pre_roll_frames, mv_pre_roll_s
from tests.mv_closeout_support import MVStudio

pytestmark = pytest.mark.integration

HEADERS = {"x-shine-local-action": "1"}


def _client(studio: MVStudio) -> TestClient:
    app = FastAPI()
    app.include_router(mv_router)
    app.state.session_factory = studio.factory
    app.state.settings = studio.settings
    return TestClient(app, headers=HEADERS)


def _six_segments(studio: MVStudio) -> list[dict]:
    """Split the 12 s master into six 2 s segments with custom keys seg-01..seg-06."""
    ov = studio.overview()
    master = ov["master"]
    sr = int(master["sample_rate"])
    total_s = int(master["decoded_samples"])
    seg_samples = total_s // 6
    rows = []
    for idx in range(6):
        start = idx * seg_samples
        end = total_s if idx == 5 else (idx + 1) * seg_samples
        rows.append(
            {
                "segment_key": f"seg-{idx + 1:02d}",
                "start_sample": start,
                "end_sample": end,
                "performance_mode": "singing",
                "audio_lock_mode": "latent_mask",
                "continuity_mode": "latent_hold" if idx > 0 else "independent",
                "continuity_source_segment_key": f"seg-{idx:02d}" if idx > 0 else None,
                "prompt_text": f"<Picture 1> sings phrase {idx + 1}.",
                "reference_bindings": studio.binding(),
                "seed": 100 + idx,
                "locked_by_user": False,
            }
        )
    _ = sr
    studio.save(ov, **{})
    with studio.factory.begin() as db:
        from shine.mv.service import save_timeline_segments

        save_timeline_segments(
            db,
            studio.pid,
            expected_revision_no=studio.overview()["timeline"]["revision_no"],
            segments_in=rows,
        )
    return rows


def test_mv_source_key_convergence_and_full_timeline_group_derivation(tmp_path):
    studio = MVStudio(tmp_path)
    _six_segments(studio)
    # Deliberately dirty source keys: non-adjacent, nonexistent, self, and source on independent.
    studio.save(
        **{
            "seg-02": {"continuity_mode": "latent_hold", "continuity_source_segment_key": "seg-05"},
            "seg-03": {"continuity_mode": "latent_hold", "continuity_source_segment_key": "seg-99"},
            "seg-04": {"continuity_mode": "internal_cut", "continuity_source_segment_key": "seg-99"},
            "seg-05": {"continuity_mode": "internal_cut", "continuity_source_segment_key": "seg-05"},
        }
    )
    # Also put independent with a stale non-null source key.
    studio.save(**{"seg-06": {"continuity_mode": "independent", "continuity_source_segment_key": "seg-01"}})
    ov = studio.overview()
    segs = {s["segment_key"]: s for s in ov["timeline"]["segments"]}
    assert segs["seg-02"]["continuity_source_segment_key"] == "seg-01"
    assert segs["seg-03"]["continuity_source_segment_key"] == "seg-02"
    # Explicit prior source seg-99 is missing -> repaired to adjacent seg-03.
    assert segs["seg-04"]["continuity_source_segment_key"] == "seg-03"
    # Self-reference is invalid -> repaired to adjacent seg-04.
    assert segs["seg-05"]["continuity_source_segment_key"] == "seg-04"
    assert segs["seg-06"]["continuity_source_segment_key"] is None
    # internal_cut preserves an explicit valid prior source (seg-01 exists before seg-05).
    studio.save(**{"seg-05": {"continuity_mode": "internal_cut", "continuity_source_segment_key": "seg-01"}})
    segs2 = {s["segment_key"]: s for s in studio.overview()["timeline"]["segments"]}
    assert segs2["seg-05"]["continuity_source_segment_key"] == "seg-01"

    # Clean grouping: 01 indep, 02 hold, 03 indep, 04 hold, 05 hold, 06 indep.
    studio.save(
        **{
            "seg-01": {"continuity_mode": "independent"},
            "seg-02": {"continuity_mode": "latent_hold"},
            "seg-03": {"continuity_mode": "independent"},
            "seg-04": {"continuity_mode": "latent_hold"},
            "seg-05": {"continuity_mode": "latent_hold"},
            "seg-06": {"continuity_mode": "independent"},
        }
    )
    ordered = studio.overview()["timeline"]["segments"]
    groups = [s["continuity_group"] for s in ordered]
    assert [g["group_no"] for g in groups] == [1, 1, 2, 2, 2, 3]
    assert [g["group_index"] for g in groups] == [1, 2, 1, 2, 3, 1]
    assert [g["chain_length"] for g in groups] == [1, 2, 1, 2, 3, 1]
    assert groups[0]["saves_tail"] is True and groups[1]["saves_tail"] is False
    assert groups[1]["reads_tail"] is True and groups[2]["clean_independent"] is True
    # special internal_cut/video_context must never be labelled clean independent.
    studio.save(**{"seg-03": {"continuity_mode": "video_context"}})
    s3g = next(s for s in studio.overview()["timeline"]["segments"] if s["segment_key"] == "seg-03")["continuity_group"]
    assert s3g["is_group_start"] is True and s3g["clean_independent"] is False


def test_mv_t09_preroll_master_samples_and_frozen_jobs_for_grouping(tmp_path):
    studio = MVStudio(tmp_path, comfy=True)
    # Three 4 s segments for valid latent-hold windows.
    with studio.factory.begin() as db:
        from shine.mv.service import save_timeline_segments

        sr = 48000
        rows = []
        for idx in range(3):
            rows.append(
                {
                    "segment_key": f"seg-{idx + 1:02d}",
                    "start_sample": idx * 4 * sr,
                    "end_sample": (idx + 1) * 4 * sr,
                    "performance_mode": "singing",
                    "audio_lock_mode": "latent_mask",
                    "continuity_mode": "latent_hold" if idx else "independent",
                    "continuity_source_segment_key": f"seg-{idx:02d}" if idx else None,
                    "prompt_text": "<Picture 1> sings a clear phrase.",
                    "reference_bindings": studio.binding(),
                    "seed": 77 + idx,
                    "locked_by_user": False,
                }
            )
        save_timeline_segments(db, studio.pid, expected_revision_no=None, segments_in=rows)
    studio.arrange()

    assert [mv_hold_pre_roll_frames(p) for p in (0, 7, 16)] == [39, 32, 23]
    assert mv_pre_roll_s("independent") == 0.0

    ov0 = studio.overview()
    spans_before = [(s["start_sample"], s["end_sample"]) for s in ov0["timeline"]["segments"]]
    frames_before = ov0["timeline"]["total_frames"]
    master_sha_before = ov0["master"]["sha256"]

    client = _client(studio)
    r = client.post(
        f"/api/v1/mv/projects/{studio.pid}/continuity/boundaries/apply",
        json={
            "expected_revision_no": ov0["timeline"]["revision_no"],
            "changes": [
                {"segment_key": "seg-01", "boundary": "independent"},
                {"segment_key": "seg-02", "boundary": "continue"},
                {"segment_key": "seg-03", "boundary": "independent"},
            ],
        },
    )
    assert r.status_code == 200, r.text
    ov1 = studio.overview()
    spans_after = [(s["start_sample"], s["end_sample"]) for s in ov1["timeline"]["segments"]]
    assert spans_before == spans_after
    assert ov1["timeline"]["total_frames"] == frames_before
    assert ov1["master"]["sha256"] == master_sha_before

    # Freeze a real run (no GPU execution in this test) and verify frozen windows & sources.
    started = studio.start(keys=["seg-01", "seg-02", "seg-03"], idempotency_key="mv-grp-t09-1")
    with studio.factory() as db:
        jobs = (
            db.query(MVRenderJob)
            .filter(MVRenderJob.run_id == started["run_id"])
            .order_by(MVRenderJob.target_frames.desc(), MVRenderJob.start_sample.asc())
            .all()
        )
        jobs = sorted(jobs, key=lambda j: j.start_sample)
        assert [j.continuity_mode for j in jobs] == ["independent", "latent_hold", "independent"]
        assert jobs[0].continuity_source_job_id is None and jobs[0].trim_start_frame == 0
        assert jobs[2].continuity_source_job_id is None and jobs[2].trim_start_frame == 0
        assert jobs[1].continuity_source_job_id == jobs[0].id
        expected_pre2 = mv_hold_pre_roll_frames(int(jobs[0].pad_audio_frames))
        assert jobs[1].trim_start_frame == expected_pre2
        # Independent seg-03 driving wav starts on master sample start_sample at frame 0.
        with wave.open(str(studio.settings.data_dir / jobs[2].driving_audio_path), "rb") as w:
            nframes = w.getnframes()
            sr = w.getframerate()
        expected_samples = (jobs[2].render_frames * sr) // 24
        assert abs(nframes - expected_samples) <= 2


def test_mv_batch_locked_preserve_composition_role_and_remove_guard(tmp_path):
    studio = MVStudio(tmp_path)
    _six_segments(studio)
    studio.arrange(**{"seg-02": {"locked_by_user": True}})
    ov0 = studio.overview()
    rev0 = ov0["timeline"]["revision_no"]
    cm_s2_before = next(s for s in ov0["timeline"]["segments"] if s["segment_key"] == "seg-02")["continuity_mode"]

    client = _client(studio)
    r = client.post(
        f"/api/v1/mv/projects/{studio.pid}/continuity/boundaries/apply",
        json={
            "expected_revision_no": rev0,
            "changes": [
                {"segment_key": "seg-02", "boundary": "independent"},
                {"segment_key": "seg-03", "boundary": "independent"},
            ],
        },
    )
    assert r.status_code == 200, r.text
    ov1 = studio.overview()
    s2 = next(s for s in ov1["timeline"]["segments"] if s["segment_key"] == "seg-02")
    s3 = next(s for s in ov1["timeline"]["segments"] if s["segment_key"] == "seg-03")
    assert s2["continuity_mode"] == cm_s2_before and s2["locked_by_user"] is True
    assert any(lk["segment_key"] == "seg-02" and lk["skipped_locked"] for lk in r.json()["locked_items"])
    assert s3["continuity_mode"] == "independent"

    # Stage image was not previously bound to seg-03 -> bound with role="composition", singer stays subject.
    r_open = client.post(
        f"/api/v1/mv/projects/{studio.pid}/continuity/boundaries/apply",
        json={
            "expected_revision_no": ov1["timeline"]["revision_no"],
            "changes": [
                {
                    "segment_key": "seg-03",
                    "boundary": "independent",
                    "opening": {"asset_version_id": studio.stage["id"], "placement": "reference"},
                }
            ],
        },
    )
    assert r_open.status_code == 200, r_open.text
    s3_after = next(s for s in studio.overview()["timeline"]["segments"] if s["segment_key"] == "seg-03")
    roles = [(b["asset_id"], b["role"]) for b in s3_after["reference_bindings"]]
    assert (studio.singer["id"], "subject") in roles
    assert (studio.stage["id"], "composition") in roles

    # Compiler: 1.6.0 composition branch never steals singer_label; plain references stay 1.3.0.
    compiler = H3PromptCompiler()
    comp = compiler.compile_mv(
        director_prompt="",
        references=[
            {"family": "image", "role": "subject", "asset_id": "a1", "name": "Singer"},
            {"family": "image", "role": "composition", "asset_id": "a2", "name": "Stage angle"},
        ],
        continuity_mode="independent",
    )
    assert comp.compiler_version == MV_COMPILER_VERSION_COMPOSITION
    assert "<Picture 1> sings" in comp.prompt and "<Picture 2> sings" not in comp.prompt
    assert "composition and staging reference" in comp.sections["subject_definitions"]
    assert "<Picture 2> is a composition" in comp.sections["subject_definitions"]
    dance = compiler.compile_mv(
        director_prompt="", use_dance_motion_ref=True, performance_mode="dance",
        references=[
            {"family": "image", "role": "subject", "asset_id": "a1"},
            {"family": "image", "role": "composition", "asset_id": "a2"},
            {"family": "video", "role": "dance_motion", "asset_id": "v1"},
        ],
        continuity_mode="independent",
    )
    assert dance.compiler_version == MV_COMPILER_VERSION_COMPOSITION
    assert "<Video 1>" in dance.prompt and "<Picture 2> is a composition" in dance.prompt
    plain = compiler.compile_mv(
        director_prompt="",
        references=[{"family": "image", "role": "subject", "asset_id": "a1", "name": "Singer"}],
        continuity_mode="independent",
    )
    assert plain.compiler_version == MV_COMPILER_VERSION

    # MV refuses guide_frame_0 explicitly.
    g0 = client.post(
        f"/api/v1/mv/projects/{studio.pid}/continuity/boundaries/apply",
        json={
            "changes": [
                {
                    "segment_key": "seg-03",
                    "opening": {"asset_version_id": studio.stage["id"], "placement": "guide_frame_0"},
                }
            ]
        },
    )
    assert g0.status_code == 422
    assert g0.json()["detail"]["code"] == "MV_OPENING_GUIDE_UNSUPPORTED"

    # Remove composition binding only, never singer subject binding.
    r_rm = client.post(
        f"/api/v1/mv/projects/{studio.pid}/continuity/boundaries/apply",
        json={
            "changes": [
                {
                    "segment_key": "seg-03",
                    "opening": {"asset_version_id": studio.stage["id"], "placement": "remove"},
                }
            ]
        },
    )
    assert r_rm.status_code == 200, r_rm.text
    s3_rm = next(s for s in studio.overview()["timeline"]["segments"] if s["segment_key"] == "seg-03")
    assert [(b["asset_id"], b["role"]) for b in s3_rm["reference_bindings"]] == [(studio.singer["id"], "subject")]


def test_mv_suggest_preserves_special_and_locked_and_keeps_master_clock(tmp_path):
    studio = MVStudio(tmp_path)
    _six_segments(studio)
    studio.save(
        **{
            "seg-02": {"locked_by_user": True, "continuity_mode": "latent_hold"},
            "seg-04": {"continuity_mode": "video_context"},
            "seg-05": {"continuity_mode": "latent_hold"},
        }
    )
    ov0 = studio.overview()
    spans_before = [(s["start_sample"], s["end_sample"]) for s in ov0["timeline"]["segments"]]
    client = _client(studio)
    sug = client.post(
        f"/api/v1/mv/projects/{studio.pid}/continuity/boundaries/suggest",
        json={"group_size": 2},
    )
    assert sug.status_code == 200, sug.text
    body = sug.json()
    assert any(p["segment_key"] == "seg-04" for p in body["preserved_items"])
    assert any(lk["segment_key"] == "seg-02" for lk in body["locked_items"])
    assert body["preview"]["image_jobs_to_create"] == 0

    applied = client.post(
        f"/api/v1/mv/projects/{studio.pid}/continuity/boundaries/apply",
        json={"changes": body["changes"], "expected_revision_no": ov0["timeline"]["revision_no"]},
    )
    assert applied.status_code == 200, applied.text
    ov1 = studio.overview()
    assert [(s["start_sample"], s["end_sample"]) for s in ov1["timeline"]["segments"]] == spans_before
    segs = {s["segment_key"]: s for s in ov1["timeline"]["segments"]}
    assert segs["seg-04"]["continuity_mode"] == "video_context"
    assert segs["seg-02"]["locked_by_user"] is True
    assert segs["seg-03"]["continuity_group"]["clean_independent"] or segs["seg-03"]["continuity_mode"] in {
        "independent", "latent_hold",
    }


def test_mv_regrouping_rejoins_former_group_starts_and_keeps_selection_head(tmp_path):
    """「每 N 段一个新组」给出的是这次要的分组：上一轮留下的组首要接回组内，不能只断开不接回。

    真机穿测里从「每 3 段」改成「每 2 段」时，末段因为上一轮是组首而被原样留下，结果变成每段各成一组，
    预演卡里也看不到它为什么不改。显式圈选的第一段则保持当前边界，并且列进「保持不动」。
    """
    studio = MVStudio(tmp_path)
    _six_segments(studio)
    client = _client(studio)

    def suggest_and_apply(group_size: int, segment_keys: list[str] | None = None) -> tuple[dict, dict]:
        body = client.post(
            f"/api/v1/mv/projects/{studio.pid}/continuity/boundaries/suggest",
            json={"group_size": group_size, **({"segment_keys": segment_keys} if segment_keys else {})},
        ).json()
        revision = studio.overview()["timeline"]["revision_no"]
        applied = client.post(
            f"/api/v1/mv/projects/{studio.pid}/continuity/boundaries/apply",
            json={"changes": body["changes"], "expected_revision_no": revision},
        )
        assert applied.status_code == 200, applied.text
        segs = {s["segment_key"]: s for s in studio.overview()["timeline"]["segments"]}
        return body, segs

    body, segs = suggest_and_apply(3)
    assert [segs[f"seg-0{i}"]["continuity_group"]["group_no"] for i in range(1, 7)] == [1, 1, 1, 2, 2, 2]
    assert segs["seg-04"]["continuity_mode"] == "independent"

    body, segs = suggest_and_apply(2)
    assert [segs[f"seg-0{i}"]["continuity_group"]["group_no"] for i in range(1, 7)] == [1, 1, 2, 2, 3, 3]
    assert [segs[f"seg-0{i}"]["continuity_mode"] for i in range(1, 7)] == [
        "independent", "latent_hold", "independent", "latent_hold", "independent", "latent_hold",
    ]
    assert segs["seg-04"]["continuity_source_segment_key"] == "seg-03"
    rejoined = next(c for c in body["changes"] if c["segment_key"] == "seg-04")
    assert rejoined["boundary"] == "continue"
    assert not any(c["segment_key"] == "seg-04" for c in body["preserved_items"] + body["locked_items"])

    # A selection that starts mid-song keeps its head exactly as it is (still linked, or
    # independent) and lists it under "kept as is"; grouping is counted from the selection.
    def suggest_selection() -> dict:
        return client.post(
            f"/api/v1/mv/projects/{studio.pid}/continuity/boundaries/suggest",
            json={"group_size": 3, "segment_keys": ["seg-04", "seg-05", "seg-06"]},
        ).json()

    body = suggest_selection()
    by_key = {c["segment_key"]: c for c in body["changes"]}
    assert by_key["seg-04"]["boundary"] == "continue"  # it already continues seg-03, outside the selection
    assert [by_key[k]["boundary"] for k in ("seg-05", "seg-06")] == ["continue", "continue"]
    kept = next(p for p in body["preserved_items"] if p["segment_key"] == "seg-04")
    assert kept["continuity_mode"] == "latent_hold"

    studio.save(**{"seg-04": {"continuity_mode": "independent"}})
    body = suggest_selection()
    by_key = {c["segment_key"]: c for c in body["changes"]}
    assert by_key["seg-04"]["boundary"] == "unchanged"
    assert [by_key[k]["boundary"] for k in ("seg-05", "seg-06")] == ["continue", "continue"]
    assert any(p["segment_key"] == "seg-04" for p in body["preserved_items"])
    revision = studio.overview()["timeline"]["revision_no"]
    applied = client.post(
        f"/api/v1/mv/projects/{studio.pid}/continuity/boundaries/apply",
        json={"changes": body["changes"], "expected_revision_no": revision},
    )
    assert applied.status_code == 200, applied.text
    segs = {s["segment_key"]: s for s in studio.overview()["timeline"]["segments"]}
    assert segs["seg-04"]["continuity_mode"] == "independent"
    assert segs["seg-05"]["continuity_source_segment_key"] == "seg-04"
    # seg-03 and seg-04 are both group starts here (the selection head was left independent).
    assert [segs[f"seg-0{i}"]["continuity_group"]["group_no"] for i in range(1, 7)] == [1, 1, 2, 3, 3, 3]
    # Master clock is untouched by any of this.
    spans = [(s["start_sample"], s["end_sample"]) for s in studio.overview()["timeline"]["segments"]]
    assert len(spans) == 6 and spans[0][0] == 0 and all(a[1] == b[0] for a, b in zip(spans, spans[1:], strict=False))


def test_selection_head_keeps_link_even_at_a_performance_change(tmp_path):
    studio = MVStudio(tmp_path)
    _six_segments(studio)
    studio.save(**{"seg-04": {"performance_mode": "narrative", "continuity_mode": "latent_hold"}})
    response = _client(studio).post(
        f"/api/v1/mv/projects/{studio.pid}/continuity/boundaries/suggest",
        json={"group_size": 2, "segment_keys": ["seg-04", "seg-05"]},
    )
    assert response.status_code == 200, response.text
    assert [c["boundary"] for c in response.json()["changes"]] == ["continue", "independent"]


def test_mv_idempotency_and_stale_revision_and_atomic_conflict(tmp_path):
    studio = MVStudio(tmp_path)
    _six_segments(studio)
    ov0 = studio.overview()
    rev0 = ov0["timeline"]["revision_no"]
    client = _client(studio)
    changes = [
        {"segment_key": "seg-01", "boundary": "independent"},
        {"segment_key": "seg-03", "boundary": "independent"},
        {"segment_key": "seg-04", "boundary": "continue"},
    ]
    r1 = client.post(
        f"/api/v1/mv/projects/{studio.pid}/continuity/boundaries/apply",
        json={"changes": changes, "expected_revision_no": rev0, "idempotency_key": "mv-grp-idem-1"},
    )
    assert r1.status_code == 200, r1.text
    rev1 = r1.json()["revision_no"]

    # Replay with same idempotency key -> returns prior result without new timeline revision.
    r2 = client.post(
        f"/api/v1/mv/projects/{studio.pid}/continuity/boundaries/apply",
        json={"changes": changes, "expected_revision_no": rev0, "idempotency_key": "mv-grp-idem-1"},
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["idempotent_replay"] is True
    assert studio.overview()["timeline"]["revision_no"] == rev1

    # Same content without key and stale expected_revision_no -> already-applied no-op.
    r3 = client.post(
        f"/api/v1/mv/projects/{studio.pid}/continuity/boundaries/apply",
        json={"changes": changes, "expected_revision_no": rev0},
    )
    assert r3.status_code == 200, r3.text
    assert r3.json()["already_applied"] is True
    assert studio.overview()["timeline"]["revision_no"] == rev1

    # Conflict on first segment continue + a valid change -> whole batch rejected, nothing applied.
    bad = client.post(
        f"/api/v1/mv/projects/{studio.pid}/continuity/boundaries/apply",
        json={
            "expected_revision_no": rev1,
            "changes": [
                {"segment_key": "seg-01", "boundary": "continue"},
                {"segment_key": "seg-05", "boundary": "independent"},
            ],
        },
    )
    assert bad.status_code == 422, bad.text
    assert bad.json()["detail"]["code"] == "MV_FIRST_SEGMENT_CANNOT_CONTINUE"
    assert studio.overview()["timeline"]["revision_no"] == rev1
    s5 = next(s for s in studio.overview()["timeline"]["segments"] if s["segment_key"] == "seg-05")
    assert s5["continuity_mode"] == "latent_hold"

    # Stale revision with new content -> 409 conflict carrying current revision.
    stale = client.post(
        f"/api/v1/mv/projects/{studio.pid}/continuity/boundaries/apply",
        json={"changes": [{"segment_key": "seg-05", "boundary": "independent"}], "expected_revision_no": rev0},
    )
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "MV_TIMELINE_REVISION_CONFLICT"
