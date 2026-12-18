"""钉住续写：接拍镜保留上一镜采样得到的尾段潜变量。

镜头规格始终是故事自己的时间线；凡是把这一镜交给模型、或按模型时间线描述它的地方（请求、人工提示词
编辑器、接缝裁剪、字幕），都经 ``director.contracts.request_shot_spec`` 这一个换算，把保留段放在时间线
开头。这里钉住换算本身、执行图与帧数、各条请求路径、人工提示词、接缝与导演包合同。
"""

from __future__ import annotations

import hashlib
import shutil
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select

import shine.strategy as shine_strategy
from shine.comfy.graph_compiler import (
    H3_HARD_MAX_FRAMES,
    compile_ref2va_workflow,
    resolve_frozen_graph_execution_form,
)
from shine.comfy.latent_tail import (
    TAIL_LATENT_FRAMES,
    TAIL_LATENT_ROWS,
    align_frames,
    hold_render_frames,
    needs_context_window,
)
from shine.comfy.vram_guard import video_latent_frames
from shine.director.contracts import planned_seconds, request_shot_spec, shot_holds_tail, shot_pre_roll_seconds
from shine.director.models import ShotPromptRevision
from shine.director.prompt_revisions import manual_status_for, save_shot_prompt, shot_prompt_view
from shine.foundation.h3 import request_tail_inputs
from shine.h3.mode_policy import HELD_TAIL_MODES
from shine.media.continuity import LATENT_TAIL_MODE, prepare_continuity_artifact
from shine.media.seam import analyze_continuity_seam, apply_seam_analysis_to_edl
from shine.models import Job, Project, Shot
from shine.schemas import ContinuityMode, CreateJob, RenderProvider, ShotSpec
from shine.strategy import DEFAULT_STRATEGY, GenerationStrategy
from tests.conftest import make_test_video_bytes, shot_payload
from tests.mv_closeout_support import latent_tail_bytes
from tests.test_director_long_form import _seed_passed_job, _studio

#: The held tail ahead of a continued shot on the model's timeline.
HOLD = TAIL_LATENT_FRAMES / 24


def _plan(**continuity) -> ShotSpec:
    duration = continuity.pop("duration", 7.5)
    return ShotSpec.model_validate(shot_payload(
        "style-v1", characters=["林晚"], duration=duration,
        dialogue=[{"speaker_id": "林晚", "text": "表修好了吗？", "start_s": 1.0, "end_s": 2.4}],
        continuity=continuity,
    )["spec"])


def _stub_strategy_blockers(monkeypatch) -> None:
    """The machine's installed weights are not what these tests are about."""
    # Every caller imports the adjudicator from ``shine.strategy`` inside its own function, so
    # this one attribute is the whole surface.
    monkeypatch.setattr(shine_strategy, "strategy_blockers", lambda *args, **kwargs: [])


def _continued_source(factory, settings, studio) -> tuple[str, str]:
    """A passed take of the first shot that kept its tail, and the derivative made from it.

    ``(job id, latent_tail derivative id)``.
    """
    source_id = _seed_passed_job(factory, settings, studio["project"], studio["shots"][0]["id"], studio["style"]["id"])
    tail = latent_tail_bytes()
    relative = f"continuity-tails/{source_id}/tail.latent"
    target = settings.data_dir / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(tail)
    with factory.begin() as db:
        job = db.get(Job, source_id)
        job.tail_latent_path = relative
        job.tail_latent_sha256 = hashlib.sha256(tail).hexdigest()
    return source_id, prepare_continuity_artifact(
        factory, settings, studio["project"], source_id, LATENT_TAIL_MODE,
    )


# ---------------------------------------------------------------------------
# The converter
# ---------------------------------------------------------------------------


def test_the_request_timeline_puts_the_held_tail_ahead_of_the_plan():
    assert HELD_TAIL_MODES == {"last_frame", "hard_frame_anchor"}
    assert video_latent_frames(TAIL_LATENT_FRAMES) == TAIL_LATENT_ROWS, "39 frames are exactly 12 rows"

    plan = _plan(mode="last_frame", previous_shot_id="shot-1")
    assert shot_holds_tail(plan) is True
    model = request_shot_spec(plan)
    assert model.continuity.held_tail_frames == TAIL_LATENT_FRAMES
    assert model.continuity.boundary_kind == "continuous"
    assert model.continuity.pre_roll_s == HOLD
    assert model.duration_target_s == round(7.5 + HOLD, 3)
    assert [(line.start_s, line.end_s) for line in model.dialogue] == [(round(1.0 + HOLD, 3), round(2.4 + HOLD, 3))]
    # The story keeps its own length, and the plan itself is never rewritten.
    assert planned_seconds(model) == planned_seconds(plan) == 7.5
    assert shot_pre_roll_seconds(model) == HOLD and shot_pre_roll_seconds(plan) == 0.0
    assert plan.continuity.held_tail_frames is None and plan.duration_target_s == 7.5
    assert plan.dialogue[0].start_s == 1.0
    # Converting a timeline that already carries the tail changes nothing.
    assert request_shot_spec(model) is model

    # An in-shot cut keeps its own pre-roll behind the held tail.
    cut = _plan(duration=8.0, mode="last_frame", previous_shot_id="shot-1",
                boundary_kind="internal_cut", pre_roll_s=0.5)
    cut_model = request_shot_spec(cut)
    assert cut_model.continuity.boundary_kind == "internal_cut"
    assert cut_model.continuity.pre_roll_s == round(0.5 + HOLD, 3)
    assert cut_model.duration_target_s == round(8.0 + HOLD, 3)
    assert cut_model.dialogue[0].start_s == round(1.0 + HOLD, 3)
    assert planned_seconds(cut_model) == planned_seconds(cut) == 7.5

    # A shot that starts on a cut, a same-scene cut, or a continuation with nothing to continue
    # from holds nothing and is returned as it is.
    for spec in (
        _plan(mode="cut"), _plan(mode="cut", previous_shot_id="shot-1"),
        _plan(mode="same_scene_cut", previous_shot_id="shot-1"), _plan(mode="last_frame"),
    ):
        assert shot_holds_tail(spec) is False
        assert request_shot_spec(spec) is spec
    assert shot_holds_tail("hard_frame_anchor") is False  # not a spec at all
    assert shot_holds_tail({"continuity": {"mode": "last_frame", "previous_shot_id": "shot-1"}}) is True
    assert shot_holds_tail({"spec": {"continuity": {"mode": "cut"}}}) is False


def test_the_graph_and_frame_count_of_a_request_that_keeps_a_tail():
    assert request_tail_inputs(tail_latent=False, hold_latent=False, duration_s=8.625) == {}
    keeps = request_tail_inputs(tail_latent=True, hold_latent=False, duration_s=8.625)
    assert keeps == {"tail_latent": True, "hold_latent_frames": None, "render_frames": 209}
    holds = request_tail_inputs(tail_latent=True, hold_latent=True, duration_s=8.625)
    assert holds == {"tail_latent": True, "hold_latent_frames": TAIL_LATENT_FRAMES, "render_frames": 209}
    # 7 s of story (168 frames) with the 39 held frames ahead: 207, aligned to the 17k+5 grid.
    assert hold_render_frames(168) == align_frames(207) == 209
    # Saving a tail and holding one are separate: a take nobody continues from saves nothing.
    assert request_tail_inputs(tail_latent=False, hold_latent=True, duration_s=8.625) == {
        "tail_latent": False, "hold_latent_frames": TAIL_LATENT_FRAMES, "render_frames": 209,
    }

    graph = compile_ref2va_workflow(
        image_count=1, accelerator_id=DEFAULT_STRATEGY.accelerator_id, **holds,
    )
    classes = {node["class_type"] for node in graph.graph.values()}
    assert {
        "LatentCut", "SaveLatent", "LoadLatent", "ReplaceVideoLatentFrames",
        "SetLatentNoiseMask", "LTXVConcatAVLatent",
    } <= classes
    assert graph.parameter_map["hold_latent"] == "94.inputs.latent"
    assert graph.parameter_map["tail_latent_prefix"] == "92.inputs.filename_prefix"
    assert "latent" in graph.media_transfers
    # The form resolver the Worker asks needs the request's own tail facts to find this graph.
    assert resolve_frozen_graph_execution_form(
        graph.graph_sha256, image_count=1, accelerator_id=DEFAULT_STRATEGY.accelerator_id,
    ) is None
    assert resolve_frozen_graph_execution_form(
        graph.graph_sha256, image_count=1, accelerator_id=DEFAULT_STRATEGY.accelerator_id, **holds,
    ) is not None

    # A shot that plans H3's whole 15 s sits at 16.625 s on the model's timeline, past one plain
    # pass: it is still one sampling run, only through overlapping context windows.
    long = request_tail_inputs(tail_latent=True, hold_latent=True, duration_s=16.625)
    assert long["render_frames"] > H3_HARD_MAX_FRAMES and needs_context_window(long["render_frames"])


# ---------------------------------------------------------------------------
# Request paths and the manual-prompt editor
# ---------------------------------------------------------------------------


def test_the_prompt_editor_and_every_request_read_one_timeline(api, monkeypatch):
    client, factory, settings = api
    studio = _studio(client, shots=2)
    first, second = studio["shots"]
    with factory.begin() as db:
        shot = db.get(Shot, second["id"])
        spec = ShotSpec.model_validate(shot.spec)
        shot.spec = spec.model_copy(update={"continuity": spec.continuity.model_copy(update={
            "mode": "last_frame", "previous_shot_id": first["id"],
        })}).model_dump(mode="json")
    with factory() as db:
        project = db.get(Project, studio["project"])
        shot = db.get(Shot, second["id"])
        plan = ShotSpec.model_validate(shot.spec)
        # The editor shows the compiler's preview on the timeline the render speaks on.
        view = shot_prompt_view(db, project, shot)
        assert "blocked" not in view
        assert view["mode"] == "Ref2VA"
        assert view["duration_target_s"] == round(plan.duration_target_s + HOLD, 3)
        saved = save_shot_prompt(
            db, project, shot, prompt=view["prompt"], mode=view["mode"], freeze=True,
            expected_revision=shot.revision,
        )
        assert saved["status"] == "FROZEN"
        db.commit()

    with factory() as db:
        project = db.get(Project, studio["project"])
        shot = db.get(Shot, second["id"])
        plan = ShotSpec.model_validate(shot.spec)
        row = db.scalar(select(ShotPromptRevision).where(
            ShotPromptRevision.shot_id == shot.id, ShotPromptRevision.status == "FROZEN"))
        # The table and the request answer the same question about the same frozen text.
        assert manual_status_for(db, shot, row) is None
        body = CreateJob(shot_id=shot.id, strategy=DEFAULT_STRATEGY.model_dump(mode="json"))
        preview, _assets, meta = make_request(db, project, shot, body)
        assert meta["source"] == "manual" and preview.manual_prompt is True
        assert preview.expected_duration_s == round(plan.duration_target_s + HOLD, 3)
        expected = request_shot_spec(plan)
        assert preview.shot_spec.model_copy(update={"prompt_style": expected.prompt_style}) == expected
        # A mock request holds nothing, but keeps the same timeline as the text written for it.
        assert preview.hold_latent is None and preview.tail_latent is False
        assert preview.mode_resolution["holds_tail_latent"] is True
        # An isolated simulation holds nothing and keeps the plan's own timeline.
        offline, _assets, offline_meta = make_request(db, project, shot, body, offline=True)
        assert offline.expected_duration_s == plan.duration_target_s
        assert offline.shot_spec.continuity.held_tail_frames is None


def make_request(db, project, shot, body, **kwargs):
    from shine.services import make_render_request

    return make_render_request(db, project, shot, body, **kwargs)


def test_a_package_frozen_for_the_retired_route_is_not_executed(api, monkeypatch):
    client, factory, settings = api
    _stub_strategy_blockers(monkeypatch)
    studio = _studio(client, shots=2)
    source_id, derived_id = _continued_source(factory, settings, studio)
    with factory() as db:
        project = db.get(Project, studio["project"])
        shot = db.get(Shot, studio["shots"][1]["id"])
        plan = ShotSpec.model_validate(shot.spec)
        plan.continuity.mode = ContinuityMode.LAST_FRAME
        plan.continuity.previous_shot_id = db.get(Job, source_id).shot_id
        plan.continuity.previous_job_id = source_id
        body = CreateJob(shot_id=shot.id, provider=RenderProvider.COMFYUI,
                         strategy=DEFAULT_STRATEGY.model_dump(mode="json"))

        request, _assets, _meta = make_request(
            db, project, shot, body, spec=plan, continuity_artifact_id=derived_id,
        )
        frozen = {
            "mode": "Ref2VA",
            "mode_resolution": dict(request.mode_resolution),
            "effective_strategy": request.strategy,
            "effective_strategy_sha256": GenerationStrategy.model_validate(request.strategy).strategy_sha256(),
        }
        # A package frozen for the held tail executes exactly that.
        again, _assets, _meta = make_request(
            db, project, shot, body, spec=plan, continuity_artifact_id=derived_id, frozen_generation=frozen,
        )
        assert again.hold_latent == request.hold_latent
        assert again.workflow_profile_hash == request.workflow_profile_hash
        # The contract an earlier package froze (the previous shot's final frame as a first-frame
        # picture) names a route that no longer exists: it is refused, never re-routed.
        retired = {
            **frozen,
            "mode_resolution": {
                key: value for key, value in request.mode_resolution.items() if key != "holds_tail_latent"
            },
        }
        with pytest.raises(HTTPException) as refused:
            make_request(db, project, shot, body, spec=plan, continuity_artifact_id=derived_id,
                         frozen_generation=retired)
        assert refused.value.detail["code"] == "CONTINUITY_ROUTE_RETIRED"
        assert "重新生成导演包" in refused.value.detail["message"]


# ---------------------------------------------------------------------------
# The seam
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_the_seam_cuts_the_held_head_at_its_known_length(tmp_path):
    previous, current = tmp_path / "previous.mp4", tmp_path / "current.mp4"
    previous.write_bytes(make_test_video_bytes(duration_s=4.0, width=64, height=64))
    current.write_bytes(make_test_video_bytes(duration_s=6.0, width=64, height=64))

    held = analyze_continuity_seam(
        previous, current, continuity_mode="last_frame", boundary_kind="continuous",
        planned_pre_roll_s=HOLD, held_tail_frames=TAIL_LATENT_FRAMES, curr_duration_s=6.0,
    )
    assert held.status == "measured"
    assert held.recommended_in_s == HOLD and held.trimmed_frames == TAIL_LATENT_FRAMES
    assert held.trim_reason == "trim_held_tail" and held.preroll_status == "held_tail_trimmed"
    assert held.as_dict()["held_tail_frames"] == TAIL_LATENT_FRAMES
    # A person who locked the cut keeps the raw clip.
    locked = analyze_continuity_seam(
        previous, current, continuity_mode="last_frame", boundary_kind="continuous",
        planned_pre_roll_s=HOLD, held_tail_frames=TAIL_LATENT_FRAMES, curr_duration_s=6.0,
        user_locked_cut=True,
    )
    assert locked.recommended_in_s == 0.0 and locked.trim_reason is None
    # A request frozen before tails were held is measured as it always was.
    legacy = analyze_continuity_seam(previous, current, continuity_mode="last_frame", curr_duration_s=6.0)
    assert legacy.held_tail_frames == 0 and "held_tail_frames" not in legacy.as_dict()

    spec = {"continuity": {
        "mode": "last_frame", "boundary_kind": "continuous", "pre_roll_s": HOLD,
        "held_tail_frames": TAIL_LATENT_FRAMES,
    }, "dialogue": []}
    real = SimpleNamespace(request={"shot_spec": spec}, provider="comfyui", shot_id="shot-2")
    mock = SimpleNamespace(request={"shot_spec": spec}, provider="mock", shot_id="shot-2")
    first = SimpleNamespace(shot_id="shot-1")

    def clips():
        return [
            {"job_id": "job-1", "artifact_id": "art-1", "shot_id": "shot-1", "in_s": 0.0, "out_s": 4.0},
            {"job_id": "job-2", "artifact_id": "art-2", "shot_id": "shot-2", "in_s": 0.0, "out_s": 6.0},
        ]

    paths = {"art-1": previous, "art-2": current}
    taken = clips()
    apply_seam_analysis_to_edl(taken, jobs_by_id={"job-1": first, "job-2": real}, paths_by_artifact_id=paths)
    assert taken[1]["in_s"] == HOLD
    # How much of the cut head sat ahead of the shot's own timeline: the subtitles read it.
    assert taken[1]["held_tail_s"] == HOLD
    assert "钉住续写" in taken[1]["reason"]
    # A mock or simulated clip has no such head and is not cut for it.
    simulated = clips()
    apply_seam_analysis_to_edl(simulated, jobs_by_id={"job-1": first, "job-2": mock}, paths_by_artifact_id=paths)
    assert simulated[1]["in_s"] < HOLD and "held_tail_s" not in simulated[1]

    # The same raw head contract also applies to true Mie-Tela, including its
    # subtitle origin. A protocol label alone cannot turn pixels into a held tail.
    from shine.tela.mie_graph import MIE_TELA_PROTOCOL, TELA_HTTP_PROTOCOL

    first.tail_latent_sha256 = "b" * 64
    proof = {"source_job_id": "job-1", "sha256": first.tail_latent_sha256, "frames": TAIL_LATENT_FRAMES}
    for protocol, hold, expected in [
        (MIE_TELA_PROTOCOL, proof, True),
        (TELA_HTTP_PROTOCOL, proof, False),
        (MIE_TELA_PROTOCOL, {**proof, "sha256": "c" * 64}, False),
    ]:
        timeline = clips()
        job = SimpleNamespace(
            request={"shot_spec": spec, "tela_runtime": {"protocol": protocol}, "hold_latent": hold},
            provider="tela", shot_id="shot-2",
        )
        report = apply_seam_analysis_to_edl(
            timeline, jobs_by_id={"job-1": first, "job-2": job}, paths_by_artifact_id=paths,
        )
        if expected:
            assert timeline[1]["in_s"] == timeline[1]["held_tail_s"] == HOLD
            assert report[0]["trimmed_frames"] == TAIL_LATENT_FRAMES
        else:
            assert timeline[1]["in_s"] < HOLD and "held_tail_s" not in timeline[1]
