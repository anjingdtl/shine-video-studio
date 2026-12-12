"""The remaining plan §16.2 counter-examples for the MV lyrics / singer binding.

``test_mv_lyrics_singer_binding.py`` owns the pure contracts and the adoption
transaction; ``test_mv_audio_analysis_lifecycle.py`` owns the Worker, the managed
process and the ownership of the analysis.  What was still missing is the matrix of the
performance modes against the casting kinds (on screen, off screen, harmony, a singer
change inside one shot, an unconfirmed span), the real dependency between a shot and
the shot that continues from it, and the file ownership of a work that really produced
media.

Nothing here is a claim about how well a model aligned a real song: every input is a
synthetic interval, and the assertions are about the contract, not about singing.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select

from shine.h3.compiler import H3PromptCompiler
from shine.media.output_layout import _referenced_paths
from shine.mv import MV_COMPILER_VERSION, MV_COMPILER_VERSION_PERFORMANCE
from shine.mv.models import MVMusicMaster, MVProject, MVRenderJob, MVSegment, MVTimelineRevision
from shine.mv.service import (
    create_mv_project,
    import_music_master,
    mv_performance_advice,
    resolve_mv_performance,
    save_timeline_segments,
    select_segment_candidate,
)
from shine.project_deletion import delete_project
from tests.mv_closeout_support import MVStudio as _MV
from tests.mv_closeout_support import make_wav

SR = 48000
MODES = ("singing", "narrative", "dance", "plate")

ALICE = {"source": "asset", "asset_id": "asset-alice", "role": "subject", "name": "Alice"}
BOB = {"source": "asset", "asset_id": "asset-bob", "role": "subject", "name": "Bob"}
REFS = [ALICE, BOB]


class _Studio(_MV):
    def overview(self) -> dict[str, Any]:
        from shine.mv.service import get_mv_workspace_overview

        with self.factory() as db:
            return get_mv_workspace_overview(db, self.pid, settings=self.settings)


def _cast(*, a: str = "on_screen", b: str = "on_screen") -> dict[str, Any]:
    return {
        "singer-a": {"label": "主唱A", "role_mode": a, "target": ALICE},
        "singer-b": {"label": "主唱B", "role_mode": b, "target": BOB},
    }


def _span(start_s: float, end_s: float, singers: list[str], role: str = "lead") -> dict[str, Any]:
    return {
        "span_id": f"vocal-{start_s}-{end_s}",
        "start_sample": int(start_s * SR),
        "end_sample": int(end_s * SR),
        "singer_ids": singers,
        "vocal_role": role,
        "origin": "user_corrected",
        "user_overridden": True,
    }


def _projection(
    mode: str,
    *,
    spans: list[dict[str, Any]],
    cast: dict[str, Any],
    plan: dict[str, Any] | None = None,
    continuity_mode: str = "independent",
    trim_start_frame: int = 0,
    render_frames: int = 145,
):
    seg = MVSegment(
        segment_key="seg",
        start_sample=0,
        end_sample=6 * SR,
        performance_mode=mode,
        audio_lock_mode="latent_mask",
        continuity_mode=continuity_mode,
        reference_bindings_json=REFS,
        performance_plan_json=plan,
    )
    timeline = MVTimelineRevision(
        fps_num=24,
        fps_den=1,
        music_performance_json={"singer_cast_map": cast, "vocal_spans": spans},
    )
    project = MVProject(fps_num=24, fps_den=1)
    return resolve_mv_performance(
        project,
        timeline,
        seg,
        sample_rate=SR,
        trim_start_frame=trim_start_frame,
        render_frames=render_frames,
    )


def _compile(mode: str, projection: dict[str, Any], *, continuity_mode: str = "independent"):
    return H3PromptCompiler().compile_mv(
        director_prompt="<Picture 1> and <Picture 2> on a small stage.",
        references=REFS,
        performance_mode=mode,
        audio_lock_mode="latent_mask",
        continuity_mode=continuity_mode,
        duration_s=6.0,
        performance_projection=projection,
    )


def test_an_on_screen_lead_sings_and_the_other_performer_only_listens():
    projection = _projection(
        "singing",
        spans=[_span(0.0, 6.0, ["singer-a"])],
        cast=_cast(),
    )
    assert projection["has_adopted_contract"] is True
    phrase = projection["phrases"][0]
    assert phrase["on_screen_singers"] == [ALICE]
    assert phrase["listeners"] == [BOB]
    assert phrase["off_screen_singer_count"] == 0

    compiled = _compile("singing", projection)
    assert compiled.compiler_version == MV_COMPILER_VERSION_PERFORMANCE
    assert "<Picture 1> sings naturally in Chinese synchronized to the locked input audio" in compiled.prompt
    assert "<Picture 2> listen silently with closed lips and do not lip-sync" in compiled.prompt


def test_a_cast_off_screen_voice_is_a_voice_on_the_soundtrack_not_a_lip_sync_order():
    projection = _projection(
        "singing",
        spans=[_span(0.0, 6.0, ["singer-a", "singer-b"])],
        cast=_cast(b="off_screen"),
        plan={"on_screen_refs": [ALICE]},
    )
    phrase = projection["phrases"][0]
    assert phrase["on_screen_singers"] == [ALICE]
    assert phrase["off_screen_singer_count"] == 1
    assert projection["off_screen_singers"] == ["主唱B"]

    compiled = _compile("singing", projection)
    # The off-screen performer is bound in the work, but never gets a picture order.
    assert "<Picture 2> sings" not in compiled.prompt
    assert "<Picture 2> listen silently" not in compiled.prompt
    assert "an additional off-screen voice is present in the soundtrack" in compiled.prompt


def test_a_shot_with_only_an_off_screen_voice_orders_no_lip_sync_at_all():
    projection = _projection(
        "singing",
        spans=[_span(0.0, 6.0, ["singer-b"])],
        cast=_cast(b="off_screen"),
        plan={"on_screen_refs": [ALICE]},
    )
    phrase = projection["phrases"][0]
    assert phrase["on_screen_singers"] == []
    assert phrase["off_screen_singer_count"] == 1
    assert phrase["listeners"] == [ALICE]

    compiled = _compile("singing", projection)
    assert "an off-screen vocalist sings on the soundtrack" in compiled.prompt
    assert "<Picture 1> remain non-singing with closed lips" in compiled.prompt
    assert "<Picture 1> sings" not in compiled.prompt


def test_two_singers_on_one_interval_are_a_harmony_not_two_leads():
    projection = _projection(
        "singing",
        spans=[_span(0.0, 6.0, ["singer-a", "singer-b"], role="overlap")],
        cast=_cast(),
    )
    phrase = projection["phrases"][0]
    assert phrase["vocal_role"] == "overlap"
    assert phrase["on_screen_singers"] == [ALICE, BOB]

    compiled = _compile("singing", projection)
    assert "<Picture 1> and <Picture 2> sing together in unison/harmony" in compiled.prompt


@pytest.mark.parametrize("second", ["singer-a", "singer-b"])
def test_a_pause_does_not_recast_the_lead_or_request_a_reset(second):
    projection = _projection(
        "singing",
        spans=[
            _span(0, 2, ["singer-a"]),
            _span(2, 3, [], role="instrumental"),
            _span(3, 6, [second]),
        ],
        cast=_cast(),
    )
    advice = mv_performance_advice(MVProject(), None, MVSegment(performance_mode="singing"), projection)
    switches = [item for item in advice if item["code"] == "INTRA_SEGMENT_SINGER_SWITCH"]
    assert projection["phrases"][1]["listeners"] == [ALICE, BOB]
    assert "keep lips closed" in _compile("singing", projection).prompt
    if second == "singer-a":
        assert projection["summary_text"] == "Alice唱；Bob听"
        assert not switches
    else:
        assert projection["summary_text"] == "Alice、Bob唱"
        assert len(switches) == 1 and "3.0 秒" in switches[0]["message"]
        assert "建议在换人处切成独立镜头" not in switches[0]["message"]


def test_a_singer_change_inside_one_shot_switches_only_inside_its_interval():
    projection = _projection(
        "singing",
        spans=[_span(0.0, 3.0, ["singer-a"]), _span(3.0, 6.0, ["singer-b"])],
        cast=_cast(),
    )
    assert len(projection["phrases"]) == 2
    first, second = projection["phrases"]
    assert first["on_screen_singers"] == [ALICE]
    assert second["on_screen_singers"] == [BOB]
    assert first["listeners"] == [BOB]
    assert second["listeners"] == [ALICE]
    assert abs(first["local_start_s"] - 0.0) < 0.05
    assert abs(first["local_end_s"] - 3.0) < 0.05
    assert abs(second["local_start_s"] - 3.0) < 0.05
    assert abs(second["local_end_s"] - 6.0) < 0.05

    compiled = _compile("singing", projection)
    assert "<Picture 1> sings naturally" in compiled.prompt
    assert "<Picture 2> sings naturally" in compiled.prompt
    # Each interval keeps its own time tag: the switch is local, not a whole-shot recast.
    assert f"From {first['local_start_s']:.2f}s to {first['local_end_s']:.2f}s" in compiled.prompt
    assert f"From {second['local_start_s']:.2f}s to {second['local_end_s']:.2f}s" in compiled.prompt


def test_an_unconfirmed_span_keeps_the_director_prompt_instead_of_casting_somebody():
    projection = _projection(
        "singing",
        spans=[
            {
                "span_id": "vocal-unknown",
                "start_sample": 0,
                "end_sample": int(6 * SR),
                "singer_ids": [],
                "vocal_role": "unknown",
                "uncertainty_reason": "speaker_clustering_rejected",
                "origin": "speaker_clustering_rejected",
            }
        ],
        cast=_cast(),
    )
    assert projection["has_adopted_contract"] is False
    assert projection["unconfirmed_span_count"] == 1
    assert projection["summary_text"] == "声部归属未确认（沿用导演提示词）"

    compiled = _compile("singing", projection)
    assert compiled.compiler_version == MV_COMPILER_VERSION
    assert "The performer sings naturally in Chinese" in compiled.prompt


_BASE_CLAUSE = {
    "narrative": (
        "Natural cinematic acting and expression aligned with the song emotion, "
        "without singing unless directed."
    ),
    "dance": (
        "Natural rhythmic dance movement aligned to the musical beat; "
        "natural closed or relaxed expression without scripted dialogue."
    ),
}


@pytest.mark.parametrize("mode", ["narrative", "dance"])
def test_a_non_singing_shot_keeps_its_own_clause_and_only_lip_syncs_where_the_plan_casts_it(mode):
    projection = _projection(
        mode,
        spans=[_span(0.0, 6.0, ["singer-a"])],
        cast=_cast(),
        plan={
            "on_screen_refs": [ALICE, BOB],
            "singing_assignments": [
                {
                    "start_sample": int(1.0 * SR),
                    "end_sample": int(3.0 * SR),
                    "singer_id": "singer-a",
                    "target": ALICE,
                    "vocal_role": "lead",
                }
            ],
        },
    )
    assert projection["has_adopted_contract"] is True
    assert projection["voices_in_non_singing_mode"] is True
    cast_phrase = next(p for p in projection["phrases"] if p["on_screen_singers"])
    assert cast_phrase["on_screen_singers"] == [ALICE]

    compiled = _compile(mode, projection)
    assert compiled.compiler_version == MV_COMPILER_VERSION_PERFORMANCE
    # The shot keeps its own performance wording; only the cast interval lip-syncs.
    assert _BASE_CLAUSE[mode] in compiled.prompt
    assert (
        f"Inside this shot, From {cast_phrase['local_start_s']:.2f}s to "
        f"{cast_phrase['local_end_s']:.2f}s, <Picture 1> sings naturally" in compiled.prompt
    )
    assert "Outside those intervals no on-screen performer lip-syncs" in compiled.prompt


def test_an_empty_plate_never_lip_syncs_even_with_an_explicit_cast():
    projection = _projection(
        "plate",
        spans=[_span(0.0, 6.0, ["singer-a"])],
        cast=_cast(),
        plan={
            "on_screen_refs": [ALICE, BOB],
            "singing_assignments": [
                {
                    "start_sample": int(1.0 * SR),
                    "end_sample": int(3.0 * SR),
                    "singer_id": "singer-a",
                    "target": ALICE,
                    "vocal_role": "lead",
                }
            ],
        },
    )
    assert projection["has_adopted_contract"] is False
    compiled = _compile("plate", projection)
    assert compiled.compiler_version == MV_COMPILER_VERSION
    assert "Pure atmospheric environment and lighting motion; no singing or dialogue." in compiled.prompt
    assert "sings naturally" not in compiled.prompt


def test_a_continuation_keeps_the_held_opening_free_of_a_singer_switch():
    projection = _projection(
        "singing",
        spans=[_span(2.0, 6.0, ["singer-a"])],
        cast=_cast(),
        continuity_mode="latent_hold",
        trim_start_frame=39,
        render_frames=175,
    )
    assert projection["has_adopted_contract"] is True
    assert projection["held_preroll_end_s"] > 0.0

    compiled = _compile("singing", projection, continuity_mode="latent_hold")
    assert compiled.compiler_version == MV_COMPILER_VERSION_PERFORMANCE
    assert "The held latent opening from 0.00s to" in compiled.prompt
    assert "no singer switch inside the held region" in compiled.prompt


# ---------------------------------------------------------------------------
# 3. Integration: what a correction reaches, what it must not reach
# ---------------------------------------------------------------------------


def _adopted_performance(studio: _Studio, ov: dict[str, Any], segment: dict[str, Any]) -> dict[str, Any]:
    sr = ov["master"]["sample_rate"]
    return {
        "schema_version": "mv.music-performance/1",
        "master_sha256": ov["master"]["sha256"],
        "sample_rate": sr,
        "decoded_samples": ov["master"]["decoded_samples"],
        "lyric_lines": [],
        "vocal_spans": [
            {
                "span_id": "vs-1",
                "start_sample": segment["start_sample"] + sr // 4,
                "end_sample": segment["end_sample"] - sr // 4,
                "singer_ids": ["singer-a"],
                "vocal_role": "lead",
                "origin": "user_corrected",
            }
        ],
        "singer_cast_map": {
            "singer-a": {
                "label": "主唱A",
                "role_mode": "on_screen",
                "target": {"source": "asset", "asset_id": studio.singer["id"], "name": "Singer"},
            }
        },
    }


@pytest.mark.integration
def test_a_correction_in_one_shot_leaves_the_other_shots_current(tmp_path: Path):
    studio = _Studio(tmp_path)
    studio.arrange()
    studio.shoot()

    ov = studio.overview()
    segs = ov["timeline"]["segments"]
    assert len(segs) >= 3
    assert all(s["selection"]["status"] == "current" for s in segs)

    target = segs[-1]
    with studio.factory.begin() as db:
        save_timeline_segments(
            db,
            studio.pid,
            expected_revision_no=ov["timeline"]["revision_no"],
            expected_master_sha256=ov["master"]["sha256"],
            segments_in=studio.payload(ov),
            music_performance=_adopted_performance(studio, ov, target),
            source_kind="lyrics_performance_adoption",
        )

    after = {s["segment_key"]: s for s in studio.overview()["timeline"]["segments"]}
    assert after[target["segment_key"]]["selection"]["status"] == "superseded"
    assert "演唱与声部分工" in after[target["segment_key"]]["selection"]["changed_facts"]
    for key, segment in after.items():
        if key != target["segment_key"]:
            # A correction somewhere else never expires a take that did not use it.
            assert segment["selection"]["status"] == "current", key


@pytest.mark.integration
def test_replacing_the_take_a_continuation_built_on_breaks_that_continuation(tmp_path: Path):
    studio = _Studio(tmp_path)
    studio.arrange()
    # The default timeline chains its shots.  One shot is made independent so the test can
    # tell "the chain broke" from "the whole work was invalidated".
    segs = studio.overview()["timeline"]["segments"]
    free_key = segs[-1]["segment_key"]
    studio.save(**{free_key: {"continuity_mode": "independent", "continuity_source_segment_key": None}})
    studio.shoot()

    ov = studio.overview()
    segs = ov["timeline"]["segments"]
    continued = next(
        (s for s in segs if s["continuity_mode"] != "independent" and s["continuity_source_segment_key"]),
        None,
    )
    assert continued is not None, "the MV timeline chains its shots"
    upstream_key = continued["continuity_source_segment_key"]
    downstream_key = continued["segment_key"]
    independent_key = next(
        s["segment_key"] for s in segs if s["segment_key"] not in {upstream_key, downstream_key}
    )

    res = studio.start(keys=[upstream_key])
    with studio.factory.begin() as db:
        job = db.get(MVRenderJob, res["job_ids"][0])
        studio.finish_job(job)
        db.flush()
        outcome = select_segment_candidate(db, studio.pid, segment_key=upstream_key, job_id=job.id)
    assert outcome["active_candidate_job_id"] == job.id

    after = {s["segment_key"]: s for s in studio.overview()["timeline"]["segments"]}
    assert after[downstream_key]["selection"]["status"] == "invalid"
    assert after[downstream_key]["selection"]["dependency_broken"] is True
    # A shot that never continued from the replaced take is untouched.
    assert after[independent_key]["selection"]["status"] == "current"


@pytest.mark.integration
def test_a_work_owns_the_media_it_produced_and_its_deletion_spares_another_work(tmp_path: Path):
    studio = _Studio(tmp_path)
    studio.arrange()
    studio.shoot()

    with studio.factory.begin() as db:
        other_id = create_mv_project(
            db, title="Other Song", width=640, height=384, max_segment_s=5.5
        )["id"]
        import_music_master(
            db,
            studio.settings,
            other_id,
            filename="other.wav",
            raw_bytes=make_wav(studio.root / "other.wav", freq=220.0).read_bytes(),
        )

    with studio.factory() as db:
        clip = db.scalars(
            select(MVRenderJob).where(MVRenderJob.project_id == studio.pid).limit(1)
        ).first().trimmed_video_path
        master = db.scalars(
            select(MVMusicMaster).where(MVMusicMaster.project_id == studio.pid).limit(1)
        ).first().storage_path
        referenced = _referenced_paths(db, studio.pid)
    # The ledger names every file the work produced, so a machine-wide sweep cannot
    # take a live work's media away.
    assert clip in referenced
    assert master in referenced
    assert (studio.settings.data_dir / clip).exists()

    out_root = studio.root / "output"
    out_root.mkdir(parents=True, exist_ok=True)
    result = delete_project(
        studio.factory,
        studio.pid,
        actor="local-user",
        root=out_root,
        data_dir=studio.settings.data_dir,
    )
    assert result["deleted"] is True
    assert not (studio.settings.data_dir / "mv" / studio.pid).exists()
    # Another work in the same data directory is untouched.
    assert (studio.settings.data_dir / "mv" / other_id).exists()
    with studio.factory() as db:
        assert db.scalar(
            select(func.count()).select_from(MVRenderJob).where(MVRenderJob.project_id == studio.pid)
        ) == 0
