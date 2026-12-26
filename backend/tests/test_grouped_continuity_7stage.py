"""七阶「分组接续」专项回归（方案 §8.1 的 T01/T02/T04/T05/T07/T08/T11 在七阶的落点）。

组号由分镜表从边界事实派生；单镜入口与批量入口走同一套规范化；预卷与对白只平移一次；
首帧引导与钉住尾段的互斥按名给出；失效沿真实依赖边传播、在独立组首停住；预览与正式写入同源。
"""

from __future__ import annotations

import pytest
from fastapi import HTTPException
from sqlalchemy import select

import shine.strategy as shine_strategy
from shine.director.contracts import request_shot_spec, shot_holds_tail, shot_pre_roll_seconds
from shine.foundation.h3 import (
    ref2va_guide_slot_blockers,
    requested_guide_asset_ids,
    resolve_ref2va_first_frame_guide_slot,
)
from shine.models import Asset, Job, JobDependency, Project, Shot, ShotAssetBinding
from shine.schemas import (
    ContinuityMode,
    CreateJob,
    ReferenceManifestItem,
    ReferenceUse,
    RenderProvider,
    ShotBindingInput,
    ShotSpec,
)
from shine.services import (
    apply_shot_continuity,
    build_reference_manifest,
    create_render_job,
    make_render_request,
    manifest_from_shot_bindings,
    reference_manifest_identity_sha256,
)
from shine.strategy import DEFAULT_STRATEGY
from tests.conftest import (
    PNG,
    approve_lock,
    create_project,
    create_shot,
    freeze_style,
    register_workflow_profile,
    upload_asset,
)
from tests.test_director_long_form import LOCAL, _plan_and_package, _seed_passed_job, _studio
from tests.test_latent_hold_continuity import _continued_source

EP = "ep-01"
TABLE = "/api/v1/projects/{project}/director/storyboard/episodes/ep-01/shots"
BOUNDARIES = "/api/v1/projects/{project}/director/storyboard/episodes/ep-01/boundaries/{action}"
LINE = {"speaker_id": "林晚", "text": "表修好了吗？", "start_s": 1.0, "end_s": 2.4}


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _board(api, *, shots: int = 6, dialogue: bool = False) -> dict:
    """A confirmed plan over ``shots`` landed shots, without running the text chain."""
    client, _factory, _settings = api
    if not dialogue:
        studio = _studio(client, shots=shots)
    else:
        project_id = create_project(client, "分组接续")
        style = freeze_style(client, project_id)
        subject = upload_asset(client, project_id, content=PNG + b"-subject", filename="角色.png")
        approve_lock(client, subject["id"])
        created = [
            create_shot(
                client, project_id, style["id"], title=f"镜头{index + 1}", beat=f"第{index + 1}个动作",
                asset_ids=[subject["id"]], characters=["林晚"], dialogue=[dict(LINE)],
                bindings=[{"asset_id": subject["id"], "use_as": "subject", "role": "CHAR_A", "ordinal": 0}],
            )
            for index in range(shots)
        ]
        profile = register_workflow_profile(client, mode="Ref2VA")
        studio = {"project": project_id, "style": style, "shots": created, "profile": profile,
                  "subject": subject}
    _plan_and_package(client, studio, target_seconds=60, batch_limit=shots)
    return {"project": studio["project"], "studio": studio, "ids": [s["id"] for s in studio["shots"]]}


def _table(client, project: str) -> dict:
    response = client.get(TABLE.format(project=project))
    assert response.status_code == 200, response.text
    return response.json()


def _rows(client, project: str) -> list[dict]:
    return _table(client, project)["shots"]


def _row(client, project: str, shot_id: str) -> dict:
    return next(r for r in _rows(client, project) if r["shot_id"] == shot_id)


def _patch(client, project: str, shot_id: str, **body):
    response = client.patch(
        f"/api/v1/projects/{project}/director/storyboard/shots/{shot_id}",
        json={"expected_revision": _row(client, project, shot_id)["revision"], **body}, headers=LOCAL,
    )
    return response


def _post(client, project: str, action: str, body: dict):
    response = client.post(BOUNDARIES.format(project=project, action=action), json=body, headers=LOCAL)
    return response


def _pattern(ids: list[str], tokens) -> list[dict]:
    tokens = list(tokens)
    return [{"shot_id": sid, "boundary": tokens[i % len(tokens)]} for i, sid in enumerate(ids)]


def _spec(factory, shot_id: str) -> ShotSpec:
    with factory() as db:
        return ShotSpec.model_validate(db.get(Shot, shot_id).spec)


def _manifest_item(**overrides) -> ReferenceManifestItem:
    return ReferenceManifestItem(**{
        "label": "<Picture 1>", "asset_id": "asset-1", "sha256": "0" * 64,
        "storage_key": "assets/asset-1.png", "content_type": "image/png", "use_as": "picture",
        **overrides,
    })


def _image_slot(factory, shot_id: str, asset_id: str) -> int:
    """The picture's real 1-based slot: subject and pictures in manifest order."""
    with factory() as db:
        manifest = manifest_from_shot_bindings(db, db.get(Shot, shot_id))
    images = [item for item in manifest if item.use_as in {ReferenceUse.SUBJECT, ReferenceUse.PICTURE}]
    return [item.asset_id for item in images].index(asset_id) + 1


def _request_guide_slot(request) -> int | None:
    """The guide the Worker wires for this request: read off the request's own manifest."""
    return resolve_ref2va_first_frame_guide_slot(
        request.reference_manifest, "cut", generation_mode="Ref2VA",
        holds_tail=request.hold_latent is not None,
    )


def _stub_strategy_blockers(monkeypatch) -> None:
    """The machine's installed weights are not what these tests are about."""
    monkeypatch.setattr(shine_strategy, "strategy_blockers", lambda *args, **kwargs: [])


# ---------------------------------------------------------------------------
# T01 — nothing opted in: the old rows, hashes and defaults are unchanged
# ---------------------------------------------------------------------------


def test_t01_old_rows_and_manifest_hashes_keep_their_shape(api):
    client, factory, _settings = api
    board = _board(api)
    table = _table(client, board["project"])
    # A row nobody touched carries no opening placement and derives no guide.
    for row in table["shots"]:
        assert row["opening_placements"] == {}
        assert row["opening_guide_slot"] is None and row["opening_guide_blockers"] == []
        assert row["continuity_group"]["source_kind"] == "none"
        assert row["continuity_group"]["clean_independent"] is True
    # The default board is one independent group per shot; the token is a stable read.
    assert [r["continuity_group"]["group_no"] for r in table["shots"]] == list(range(1, len(board["ids"]) + 1))
    assert table["boundary_revision"] == _table(client, board["project"])["boundary_revision"]

    legacy = _manifest_item()
    guide = _manifest_item(opening_placement="guide_frame_0")
    plain = reference_manifest_identity_sha256([legacy])
    # An empty placement never enters the old hash; only a real guide does.
    assert plain == reference_manifest_identity_sha256([_manifest_item(opening_placement=None)])
    assert plain != reference_manifest_identity_sha256([guide])
    assert "opening_placement" not in legacy.model_dump(mode="json")
    assert "opening_placements" not in _spec(factory, board["ids"][0]).model_dump(mode="json")


# ---------------------------------------------------------------------------
# T02 — chain lengths continue, break and restart; pre-roll and dialogue move once
# ---------------------------------------------------------------------------


def test_t02_chain_lengths_continue_break_and_restart(api):
    client, factory, _settings = api
    board = _board(api, shots=6)
    project, ids = board["project"], board["ids"]
    base = _table(client, project)["boundary_revision"]

    pairs = _post(client, project, "apply", {
        "changes": _pattern(ids, ["independent", "continue"]), "idempotency_key": "pairs-1",
    })
    assert pairs.status_code == 200, pairs.text
    rows = pairs.json()["table_after"]["shots"]
    paired_groups = [r["continuity_group"] for r in rows]
    assert [g["group_no"] for g in paired_groups] == [1, 1, 2, 2, 3, 3]
    assert [g["group_index"] for g in paired_groups] == [1, 2, 1, 2, 1, 2]
    assert [g["chain_length"] for g in paired_groups] == [1, 2, 1, 2, 1, 2]
    assert [g["is_group_start"] for g in paired_groups] == [True, False, True, False, True, False]
    assert [g["reads_tail"] for g in paired_groups] == [False, True, False, True, False, True]
    assert paired_groups[1]["input_summary"] == "第 1 组 · 续接 1 · 读取钉住尾段"
    assert paired_groups[2]["input_summary"] == "第 2 组 · 独立起拍"
    # Re-reading gives the same groups and the same token: nothing is stored twice.
    again = _table(client, project)
    assert again["boundary_revision"] == pairs.json()["current_base_revision"] != base
    assert [r["continuity_group"] for r in again["shots"]] == paired_groups

    # Breaking the chain in the middle restarts numbering from the real read edges.
    broken = _post(client, project, "apply", {
        "changes": [{"shot_id": ids[1], "boundary": "independent"}], "idempotency_key": "break-1",
    })
    assert broken.status_code == 200, broken.text
    groups = [r["continuity_group"] for r in broken.json()["table_after"]["shots"]]
    assert [g["group_no"] for g in groups] == [1, 2, 3, 3, 4, 4]
    assert [g["saves_tail"] for g in groups] == [False, False, True, False, True, False]

    # Continuing again restores the same boundaries. The token still moves, because the
    # row's own revision did: it fences a stale draft, it is not a hash of the boundaries.
    restored = _post(client, project, "apply", {
        "changes": [{"shot_id": ids[1], "boundary": "continue"}], "idempotency_key": "restore-1",
    })
    assert restored.status_code == 200, restored.text
    assert [r["continuity_group"] for r in restored.json()["table_after"]["shots"]] == paired_groups
    assert restored.json()["current_base_revision"] != pairs.json()["current_base_revision"]
    assert restored.json()["current_base_revision"] == _table(client, project)["boundary_revision"]
    # continue -> independent -> continue on a row that already read the tail: four revisions.
    assert _row(client, project, ids[1])["revision"] == 4
    assert _row(client, project, ids[0])["revision"] == 1
    assert _row(client, project, ids[2])["revision"] == 1


def test_t02_one_chain_then_one_head(api):
    client, _factory, _settings = api
    board = _board(api, shots=6)
    project, ids = board["project"], board["ids"]
    whole = _post(client, project, "apply", {
        "changes": [{"shot_id": sid, "boundary": "continue"} for sid in ids[1:]],
    })
    assert whole.status_code == 200, whole.text
    groups = [r["continuity_group"] for r in whole.json()["table_after"]["shots"]]
    assert [g["chain_length"] for g in groups] == [1, 2, 3, 4, 5, 6]
    assert [g["saves_tail"] for g in groups] == [True, True, True, True, True, False]


def test_t02_independent_moves_pre_roll_and_dialogue_exactly_once(api):
    client, factory, _settings = api
    board = _board(api, shots=4, dialogue=True)
    project, ids = board["project"], board["ids"]
    target = ids[1]
    total = _table(client, project)["total_editorial_seconds"]

    cut = _post(client, project, "apply", {"changes": [{"shot_id": target, "boundary": "internal_cut"}]})
    assert cut.status_code == 200, cut.text
    row = _row(client, project, target)
    assert (row["continuity_mode"], row["continuity_boundary_kind"]) == ("last_frame", "internal_cut")
    assert row["pre_roll_s"] == 0.5 and row["duration_target_s"] == 6.5 and row["editorial_seconds"] == 6.0
    assert row["previous_shot_id"] == ids[0]
    shifted = _spec(factory, target)
    assert [(line.start_s, line.end_s) for line in shifted.dialogue] == [(1.5, 2.9)]
    assert shot_holds_tail(shifted) is True
    assert _table(client, project)["total_editorial_seconds"] == total

    free = _post(client, project, "apply", {"changes": [{"shot_id": target, "boundary": "independent"}]})
    assert free.status_code == 200, free.text
    row = _row(client, project, target)
    assert (row["continuity_mode"], row["continuity_boundary_kind"]) == ("cut", "independent")
    assert row["pre_roll_s"] == 0.0 and row["duration_target_s"] == 6.0 and row["editorial_seconds"] == 6.0
    assert row["previous_shot_id"] is None
    group = row["continuity_group"]
    assert group["clean_independent"] is True and group["source_kind"] == "none"
    # The story keeps its own clock: the dialogue is back where the plan wrote it, not 0.5 s late.
    released = _spec(factory, target)
    assert [(line.start_s, line.end_s) for line in released.dialogue] == [(1.0, 2.4)]
    assert shot_holds_tail(released) is False and shot_pre_roll_seconds(released) == 0.0
    assert request_shot_spec(released) is released
    with factory() as db:
        manifest = manifest_from_shot_bindings(db, db.get(Shot, target))
    # No scene still, no previous tail, no virtual continuity slot survives the cut.
    assert [item.role for item in manifest if item.role == "continuity_derivative"] == []

    # Back again: the same shift, to the frame, with nothing accumulated.
    back = _post(client, project, "apply", {"changes": [{"shot_id": target, "boundary": "internal_cut"}]})
    assert back.status_code == 200, back.text
    assert _spec(factory, target) == shifted
    assert _table(client, project)["total_editorial_seconds"] == total


# ---------------------------------------------------------------------------
# T04 — dependencies follow the real read edges, never a group number or a subset index
# ---------------------------------------------------------------------------


def test_t04_continue_rebinds_the_adjacent_predecessor_and_drops_the_old_job(api):
    client, factory, _settings = api
    board = _board(api, shots=5)
    project, ids = board["project"], board["ids"]
    target = ids[2]
    # A stale relation: an old group's job and a predecessor that is no longer adjacent.
    with factory.begin() as db:
        shot = db.get(Shot, target)
        spec = ShotSpec.model_validate(shot.spec)
        shot.spec = spec.model_copy(update={"continuity": spec.continuity.model_copy(update={
            "mode": ContinuityMode.LAST_FRAME, "boundary_kind": "continuous", "previous_shot_id": ids[0],
            "previous_job_id": "job-of-an-old-take",
        })}).model_dump(mode="json")
    flipped = _patch(client, project, target, continuity_mode="last_frame")
    assert flipped.status_code == 200, flipped.text
    cont = _spec(factory, target).continuity
    assert cont.mode == ContinuityMode.LAST_FRAME and cont.boundary_kind == "continuous"
    assert cont.previous_shot_id == ids[1] and cont.previous_job_id is None
    assert cont.pre_roll_s is None and cont.held_tail_frames is None
    assert shot_holds_tail(_spec(factory, target)) is True

    # A subset that starts mid-episode is not a first shot: it may continue its real predecessor.
    later = _post(client, project, "apply", {"changes": [{"shot_id": ids[4], "boundary": "continue"}]})
    assert later.status_code == 200, later.text
    assert _spec(factory, ids[4]).continuity.previous_shot_id == ids[3]
    # The first shot of the whole episode is refused by name and nothing is written.
    before = _table(client, project)["boundary_revision"]
    refused = _post(client, project, "apply", {"changes": [{"shot_id": ids[0], "boundary": "continue"}]})
    assert refused.status_code == 422, refused.text
    assert [c["code"] for c in refused.json()["detail"]["conflicts"]] == [
        "CONTINUATION_NO_PREVIOUS_SHOT",
    ]
    assert _table(client, project)["boundary_revision"] == before
    # The single-row entry stays as permissive as it always was for that one row.
    lenient = _patch(client, project, ids[0], continuity_mode="last_frame")
    assert lenient.status_code == 200, lenient.text
    assert _spec(factory, ids[0]).continuity.previous_shot_id is None


def test_t04_an_independent_head_stops_invalidation_at_its_real_edge(api, monkeypatch):
    client, factory, settings = api
    _stub_strategy_blockers(monkeypatch)
    board = _board(api, shots=4)
    project, ids = board["project"], board["ids"]
    style_id = board["studio"]["style"]["id"]
    # A passed take of every shot, then a true reader behind shots 1 and 3.
    sources = [_seed_passed_job(factory, settings, project, shot_id, style_id) for shot_id in ids]
    readers: dict[int, str] = {}
    with factory.begin() as db:
        proj = db.get(Project, project)
        for index in (1, 3):
            shot = db.get(Shot, ids[index])
            spec = ShotSpec.model_validate(shot.spec)
            spec = spec.model_copy(update={"continuity": spec.continuity.model_copy(update={
                "mode": ContinuityMode.LAST_FRAME, "previous_shot_id": ids[index - 1],
                "previous_job_id": sources[index - 1],
            })})
            shot.spec = spec.model_dump(mode="json")
            job, _meta = create_render_job(
                db, proj, shot, CreateJob(shot_id=shot.id, strategy=DEFAULT_STRATEGY.model_dump(mode="json")),
                settings=settings, offline=True, spec=spec,
            )
            readers[index] = job.id
    with factory() as db:
        edges = {(d.parent_job_id, d.child_job_id) for d in db.scalars(select(JobDependency))}
    assert edges == {(sources[0], readers[1]), (sources[2], readers[3])}
    groups = [r["continuity_group"] for r in _rows(client, project)]
    assert [g["group_no"] for g in groups] == [1, 1, 2, 2]

    revised = _patch(client, project, ids[0], continuity_note="换句，回到正面机位")
    assert revised.status_code == 200, revised.text
    invalidated = set(revised.json()["invalidated_job_ids"])
    # The true reader of shot 1 goes stale; the independent head and its own reader do not.
    assert readers[1] in invalidated
    assert not invalidated & {sources[2], readers[3], sources[3]}
    with factory() as db:
        states = {job_id: db.get(Job, job_id).stale for job_id in (sources[0], readers[1], sources[2], readers[3])}
    assert states == {sources[0]: True, readers[1]: True, sources[2]: False, readers[3]: False}


def test_t04_apply_shot_continuity_never_leaves_a_pre_roll_its_mode_forbids(api):
    _client, factory, _settings = api
    board = _board(api, shots=3, dialogue=True)
    ids = board["ids"]
    with factory.begin() as db:
        shot = db.get(Shot, ids[1])
        spec = ShotSpec.model_validate(shot.spec)
        shot.spec = spec.model_copy(update={
            "continuity": spec.continuity.model_copy(update={
                "mode": ContinuityMode.LAST_FRAME, "boundary_kind": "internal_cut", "pre_roll_s": 0.5,
                "previous_shot_id": ids[0],
            }),
            "duration_target_s": 6.5,
            "dialogue": [line.model_copy(update={"start_s": 1.5, "end_s": 2.9}) for line in spec.dialogue],
        }).model_dump(mode="json")
    with factory.begin() as db:
        shot = db.get(Shot, ids[1])
        assert apply_shot_continuity(db, shot, "cut", None, None, "", "local-user", predecessor=None) is True
    with factory() as db:
        row = ShotSpec.model_validate(db.get(Shot, ids[1]).spec)  # the old residual used to refuse this read
    assert row.continuity.mode == ContinuityMode.CUT and row.continuity.pre_roll_s is None
    assert row.continuity.boundary_kind == "independent"
    assert row.duration_target_s == 6.0 and row.dialogue[0].start_s == 1.0
    assert shot_pre_roll_seconds(row) == 0.0


# ---------------------------------------------------------------------------
# T05 / T07 — a first-frame guide: its slot, and the combinations that are refused by name
# ---------------------------------------------------------------------------


def _bind_two_pictures(client, board: dict, shot_id: str) -> tuple[str, str]:
    project = board["project"]
    first = upload_asset(client, project, content=PNG + b"-front", filename="正面机位.png")
    second = upload_asset(client, project, content=PNG + b"-side", filename="侧面机位.png")
    approve_lock(client, first["id"])
    approve_lock(client, second["id"])
    subject = board["studio"]["subject"]["id"]
    response = client.put(f"/api/v1/shots/{shot_id}/bindings", headers=LOCAL, json={"bindings": [
        {"asset_id": subject, "use_as": "subject", "role": "CHAR_A", "ordinal": 0},
        {"asset_id": first["id"], "use_as": "picture"},
        {"asset_id": second["id"], "use_as": "picture"},
    ]})
    assert response.status_code == 200, response.text
    return first["id"], second["id"]


def test_t05_the_guide_sits_at_its_real_picture_slot(api):
    client, factory, _settings = api
    board = _board(api, shots=4)
    project, ids = board["project"], board["ids"]
    target = ids[2]
    front, side = _bind_two_pictures(client, board, target)
    plain = _row(client, project, target)
    assert plain["opening_guide_slot"] is None, "an ordinary picture is never a guide by default"

    by_id = {p["asset_id"]: p for p in plain["bound_pictures"]}
    assert by_id[side]["width"] and by_id[side]["height"] and len(by_id[side]["sha256"]) == 64
    # A project-only image is never falsely promoted to a shared generation input.
    assert by_id[side]["library_version_id"] is None
    side_slot = _image_slot(factory, target, side)
    assert side_slot not in {0, _image_slot(factory, target, front)}
    set_guide = _patch(client, project, target, opening_placements={side: "guide_frame_0"})
    assert set_guide.status_code == 200, set_guide.text
    assert set_guide.json()["opening_guide_slot"] == side_slot
    assert set_guide.json()["opening_guide_blockers"] == []
    replay = _patch(client, project, target, opening_placements={side: "guide_frame_0"}).json()
    assert not replay["changed"] and replay["revision"] == set_guide.json()["revision"]
    assert replay["opening_guide_slot"] == side_slot
    row = _row(client, project, target)
    assert row["opening_guide_slot"] == side_slot and row["opening_placements"] == {side: "guide_frame_0"}
    with factory() as db:
        shot = db.get(Shot, target)
        manifest = manifest_from_shot_bindings(db, shot)
        labels = [item.label for item in manifest]
        pictures = [item for item in manifest if item.use_as == ReferenceUse.PICTURE]
    # The picture order and the words are untouched; the second picture is the guide.
    assert labels == ["<Subject 1>", "<Picture 2>", "<Picture 3>"]
    by_asset = {item.asset_id: item for item in pictures}
    assert by_asset[side].opening_placement == "guide_frame_0"
    assert by_asset[front].opening_placement is None
    assert by_asset[side].label == f"<Picture {side_slot}>"

    # Two pictures asking for the same frame is named, never resolved by dropping one.
    both = _patch(client, project, target, opening_placements={front: "guide_frame_0"})
    assert both.status_code == 200, both.text
    assert [b["code"] for b in both.json()["opening_guide_blockers"]] == ["OPENING_GUIDE_MULTIPLE_CANDIDATES"]
    assert both.json()["opening_guide_slot"] is None
    # Putting one back to an ordinary reference leaves exactly one guide again.
    one = _patch(client, project, target, opening_placements={front: "reference"})
    assert one.status_code == 200, one.text
    assert one.json()["opening_guide_slot"] == side_slot and one.json()["opening_guide_blockers"] == []
    assert _row(client, project, target)["opening_placements"] == {side: "guide_frame_0"}
    with factory() as db:
        shot = db.get(Shot, target)
        manifest = manifest_from_shot_bindings(db, shot)
    assert resolve_ref2va_first_frame_guide_slot(
        manifest, "cut", generation_mode="Ref2VA", holds_tail=False,
    ) == side_slot
    assert ref2va_guide_slot_blockers(manifest, generation_mode="Ref2VA", holds_tail=False) == []

    # The table lists the shot's real bound pictures in image-slot order, each with its opening use:
    # the table, the guide and the request all read the one manifest.
    shown = _row(client, project, target)["bound_pictures"]
    subject = board["studio"]["subject"]["id"]
    assert {p["asset_id"]: (p["slot"], p["opening_placement"]) for p in shown} == {
        subject: (1, "reference"),
        front: (_image_slot(factory, target, front), "reference"),
        side: (side_slot, "guide_frame_0"),
    }
    assert [p["slot"] for p in shown] == [1, 2, 3]
    side_shown = next(p for p in shown if p["asset_id"] == side)
    assert side_shown["label"] == f"<Picture {side_slot}>" and side_shown["filename"].endswith("侧面机位.png")
    assert shown[0]["label"] == "<Subject 1>" and shown[0]["role"] == "CHAR_A"
    assert all(
        p["opening_placement"] == "reference" for p in _row(client, project, ids[0])["bound_pictures"]
    )

    # A guide must be a picture the shot really holds: naming an unbound asset is refused by name
    # and writes nothing.
    stray = upload_asset(client, project, content=PNG + b"-stray", filename="未绑定机位.png")
    approve_lock(client, stray["id"])
    before_row = _row(client, project, target)
    refused = _patch(client, project, target, opening_placements={stray["id"]: "guide_frame_0"})
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"]["code"] == "OPENING_ASSET_NOT_BOUND"
    after_row = _row(client, project, target)
    assert after_row["revision"] == before_row["revision"]
    assert after_row["opening_placements"] == {side: "guide_frame_0"}


# ---------------------------------------------------------------------------
# T06 — no guide picture, a guide picture that went missing, and a guide that is never pruned
# ---------------------------------------------------------------------------


def _plain_request(factory, project: str, target: str):
    comfy = CreateJob(shot_id=target, provider=RenderProvider.COMFYUI,
                      strategy=DEFAULT_STRATEGY.model_dump(mode="json"))
    with factory() as db:
        return make_render_request(db, db.get(Project, project), db.get(Shot, target), comfy)


def test_t06_a_group_head_without_a_guide_picture_is_an_ordinary_shot(api, monkeypatch):
    """No opening picture means nothing extra: no blocker, no image job, and the request is built."""
    client, factory, _settings = api
    _stub_strategy_blockers(monkeypatch)
    board = _board(api, shots=3)
    project, ids = board["project"], board["ids"]
    head = _row(client, project, ids[1])
    assert head["opening_guide_slot"] is None and head["opening_guide_blockers"] == []
    previewed = _post(client, project, "preview", {
        "changes": [{"shot_id": ids[1], "boundary": "independent"}],
    })
    assert previewed.status_code == 200, previewed.text
    body = previewed.json()
    assert body["conflicts"] == []
    assert body["image_jobs_to_create"] == 0, "grouping never schedules image jobs on its own"
    request, _assets, _meta = _plain_request(factory, project, ids[1])
    assert request.hold_latent is None and _request_guide_slot(request) is None


def test_t06_a_guide_picture_that_went_missing_is_named_never_dropped(api, monkeypatch):
    client, factory, _settings = api
    _stub_strategy_blockers(monkeypatch)
    board = _board(api, shots=4)
    project, ids = board["project"], board["ids"]
    target = ids[2]
    front, side = _bind_two_pictures(client, board, target)
    kept = _patch(client, project, target, opening_placements={side: "guide_frame_0"})
    assert kept.status_code == 200, kept.text
    assert kept.json()["opening_guide_slot"] == _image_slot(factory, target, side)

    # The person unbinds the guide picture afterwards. The intent is still on record.
    subject = board["studio"]["subject"]["id"]
    with factory() as db:
        # The binding itself is gone (a revoked or removed picture takes its binding row with it);
        # the ordinary entry refuses to drop a picture the shot still requires, so the row is removed here.
        gone = db.scalars(select(ShotAssetBinding).where(
            ShotAssetBinding.shot_id == target, ShotAssetBinding.asset_id == side,
        )).all()
        assert len(gone) == 1
        for row in gone:
            db.delete(row)
        db.commit()
    row = _row(client, project, target)
    assert row["opening_guide_slot"] is None
    assert row["opening_placements"] == {side: "guide_frame_0"}
    assert [(b["code"], b.get("asset_ids")) for b in row["opening_guide_blockers"]] == [
        ("OPENING_GUIDE_ASSET_UNBOUND", [side]),
    ]
    with factory() as db:
        shot = db.get(Shot, target)
        manifest = manifest_from_shot_bindings(db, shot)
        requested = requested_guide_asset_ids(shot.spec)
    assert requested == [side]
    assert side not in [item.asset_id for item in manifest]
    # The one verdict, asked three ways: with the intent it is named; without it there is nothing to say.
    named = ref2va_guide_slot_blockers(
        manifest, generation_mode="Ref2VA", holds_tail=False, requested_guide_asset_ids=requested,
    )
    assert [b["code"] for b in named] == ["OPENING_GUIDE_ASSET_UNBOUND"]
    assert set(named[0]["options"]) == {"rebind_guide", "use_reference"}
    assert ref2va_guide_slot_blockers(manifest, generation_mode="Ref2VA", holds_tail=False) == []
    # The request never hands back an unguided take. While the shot still requires that picture, the
    # older "a required picture is missing" rule refuses it first…
    with pytest.raises(HTTPException) as refused:
        _plain_request(factory, project, target)
    assert refused.value.status_code in {409, 422}
    # …and wherever the picture is no longer a required one, the guide intent itself is what refuses.
    with factory() as db:
        shot = db.get(Shot, target)
        not_required = ShotSpec.model_validate(shot.spec).model_copy(
            update={"required_asset_ids": [subject, front]},
        )
    comfy = CreateJob(shot_id=target, provider=RenderProvider.COMFYUI,
                      strategy=DEFAULT_STRATEGY.model_dump(mode="json"))
    with factory() as db, pytest.raises(HTTPException) as named_refusal:
        make_render_request(db, db.get(Project, project), db.get(Shot, target), comfy, spec=not_required)
    assert named_refusal.value.status_code == 409
    assert named_refusal.value.detail["code"] == "STRATEGY_BLOCKED"
    assert named_refusal.value.detail["blockers"][0]["code"] == "OPENING_GUIDE_ASSET_UNBOUND"
    assert named_refusal.value.detail.get("shot_id") == target

    # Re-binding the very picture puts the guide back where it was, with nothing left to say.
    again = client.put(f"/api/v1/shots/{target}/bindings", headers=LOCAL, json={"bindings": [
        {"asset_id": subject, "use_as": "subject", "role": "CHAR_A", "ordinal": 0},
        {"asset_id": front, "use_as": "picture"},
        {"asset_id": side, "use_as": "picture"},
    ]})
    assert again.status_code == 200, again.text
    restored = _row(client, project, target)
    assert restored["opening_guide_blockers"] == []
    assert restored["opening_guide_slot"] == _image_slot(factory, target, side)
    request, _assets, _meta = _plain_request(factory, project, target)
    assert _request_guide_slot(request) == _image_slot(factory, target, side)

    # Giving the intent up is honoured exactly: the same pictures, now an ordinary shot.
    released = _patch(client, project, target, opening_placements={side: "reference"})
    assert released.status_code == 200, released.text
    assert released.json()["opening_guide_blockers"] == []
    request, _assets, _meta = _plain_request(factory, project, target)
    assert _request_guide_slot(request) is None
    with factory() as db:
        assert requested_guide_asset_ids(db.get(Shot, target).spec) == []


def test_t06_a_guide_picture_is_never_pruned_as_a_spare_scene_plate(api):
    """In a same-scene cut a second scene plate is normally dropped for the photographed view;
    the picture the person named as the opening frame is not a spare plate."""
    client, factory, _settings = api
    board = _board(api, shots=4)
    project = board["project"]
    subject = board["studio"]["subject"]["id"]
    front = upload_asset(client, project, content=PNG + b"-front", filename="正面机位.png", role="scene")
    side = upload_asset(client, project, content=PNG + b"-side", filename="侧面机位.png", role="scene")
    approve_lock(client, front["id"])
    approve_lock(client, side["id"])
    with factory() as db:
        wanted = [subject, front["id"], side["id"]]
        assets = {a.id: a for a in db.scalars(select(Asset).where(Asset.id.in_(wanted)))}
    assert all(getattr(assets[a], "role", None) == "scene" for a in wanted[1:])
    bindings = [
        ShotBindingInput(asset_id=subject, use_as=ReferenceUse.SUBJECT, role="CHAR_A", ordinal=0),
        ShotBindingInput(asset_id=front["id"], use_as=ReferenceUse.PICTURE),
        ShotBindingInput(asset_id=side["id"], use_as=ReferenceUse.PICTURE),
    ]
    same_scene = {"continuity": {"mode": "same_scene_cut"}}
    anchored = (ReferenceUse.PICTURE,)

    def build(openings: dict) -> list[str]:
        manifest = build_reference_manifest(
            bindings, assets, shot_spec={**same_scene, "opening_placements": openings},
            pending_references=anchored,
        )
        return [item.asset_id for item in manifest]

    # Both plates are scene assets, so the usual budget keeps one of them beside the photographed view.
    plain = build({})
    assert plain[0] == subject and len(plain) == 2
    kept_plate, dropped_plate = plain[1], (side["id"] if plain[1] == front["id"] else front["id"])
    # Naming the dropped one as the guide keeps it: the guide is the person's opening frame.
    assert dropped_plate in build({dropped_plate: "guide_frame_0"})
    # Naming the kept one changes nothing else: the other plate is still the one the budget drops.
    assert build({kept_plate: "guide_frame_0"}) == [subject, kept_plate]


def test_t07_guide_and_held_tail_are_refused_together_never_blended(api, monkeypatch):
    client, factory, settings = api
    _stub_strategy_blockers(monkeypatch)
    board = _board(api, shots=4)
    project, ids = board["project"], board["ids"]
    target = ids[1]
    _front, side = _bind_two_pictures(client, board, target)
    guide_change = {
        "shot_id": target, "boundary": "continue",
        "opening": {"asset_id": side, "placement": "guide_frame_0"},
    }

    # A batch that both continues the previous tail and asks for a frame-0 guide writes nothing.
    before = _table(client, project)["boundary_revision"]
    blended = _post(client, project, "apply", {"changes": [guide_change]})
    assert blended.status_code == 422, blended.text
    conflict = blended.json()["detail"]["conflicts"][0]
    assert conflict["code"] == "GUIDE_CONFLICTS_WITH_TAIL_HOLD" and conflict["shot_id"] == target
    assert set(conflict["options"]) == {"independent", "use_reference"}
    assert _table(client, project)["boundary_revision"] == before
    previewed = _post(client, project, "preview", {"changes": [guide_change]})
    assert previewed.status_code == 200 and previewed.json()["applied"] is False
    assert [c["code"] for c in previewed.json()["conflicts"]] == ["GUIDE_CONFLICTS_WITH_TAIL_HOLD"]

    # A real passed take of shot 1 that kept its tail: the request of shot 2 really holds it.
    source_id, derived_id = _continued_source(factory, settings, board["studio"])
    comfy = CreateJob(shot_id=target, provider=RenderProvider.COMFYUI,
                      strategy=DEFAULT_STRATEGY.model_dump(mode="json"))

    def real_request():
        with factory() as db:
            proj = db.get(Project, project)
            shot = db.get(Shot, target)
            plan = ShotSpec.model_validate(shot.spec)
            if plan.continuity.previous_job_id is None and plan.continuity.mode == ContinuityMode.LAST_FRAME:
                plan = plan.model_copy(update={"continuity": plan.continuity.model_copy(
                    update={"previous_job_id": source_id},
                )})
            return make_render_request(
                db, proj, shot, comfy, spec=plan,
                continuity_artifact_id=derived_id if plan.continuity.mode == ContinuityMode.LAST_FRAME else None,
            )

    # The single-row entry records the intent and names the conflict; the request is the gate.
    recorded = _patch(client, project, target, opening_placements={side: "guide_frame_0"})
    assert recorded.status_code == 200, recorded.text
    assert recorded.json()["opening_guide_slot"] == _image_slot(factory, target, side)
    continued = _patch(client, project, target, continuity_mode="last_frame")
    assert continued.status_code == 200, continued.text
    assert [b["code"] for b in continued.json()["opening_guide_blockers"]] == ["GUIDE_CONFLICTS_WITH_TAIL_HOLD"]
    with pytest.raises(HTTPException) as refused:
        real_request()
    assert refused.value.status_code == 409
    assert refused.value.detail["code"] == "STRATEGY_BLOCKED"
    assert refused.value.detail["blockers"][0]["code"] == "GUIDE_CONFLICTS_WITH_TAIL_HOLD"
    assert refused.value.detail.get("shot_id") == target

    # Either way out is honoured exactly as chosen: an ordinary reference keeps the tail…
    settled = _patch(client, project, target, opening_placements={side: "reference"})
    assert settled.status_code == 200, settled.text
    assert settled.json()["opening_guide_blockers"] == [] and settled.json()["opening_guide_slot"] is None
    held, _assets, _meta = real_request()
    assert held.hold_latent is not None and _request_guide_slot(held) is None
    # …and an independent head keeps the guide and reads nothing.
    kept = _patch(client, project, target, opening_placements={side: "guide_frame_0"})
    assert kept.status_code == 200, kept.text
    assert [b["code"] for b in kept.json()["opening_guide_blockers"]] == ["GUIDE_CONFLICTS_WITH_TAIL_HOLD"]
    independent = _patch(client, project, target, continuity_mode="cut")
    assert independent.status_code == 200, independent.text
    assert independent.json()["opening_guide_blockers"] == []
    assert independent.json()["opening_guide_slot"] == _image_slot(factory, target, side)
    free, _assets, _meta = real_request()
    assert _request_guide_slot(free) == independent.json()["opening_guide_slot"]
    assert free.hold_latent is None
    # Nobody continues this shot, so it saves no tail either: a clean independent take.
    assert free.tail_latent is False


def test_t07_guide_outside_ref2va_is_named_for_every_member_of_the_fl_family(api):
    _client, _factory, _settings = api
    guide = _manifest_item(opening_placement="guide_frame_0")
    subject = ReferenceManifestItem(
        label="<Subject 1>", asset_id="asset-2", sha256="0" * 64, storage_key="assets/asset-2.png",
        content_type="image/png", use_as="subject",
    )
    for mode in ("I2VA", "L2VA", "FL2VA"):
        blockers = ref2va_guide_slot_blockers([subject, guide], generation_mode=mode, holds_tail=False)
        assert [b["code"] for b in blockers] == ["GUIDE_REQUIRES_REF2VA"]
        assert resolve_ref2va_first_frame_guide_slot(
            [subject, guide], "cut", generation_mode=mode, holds_tail=False,
        ) is None
    # Pika 6 keeps ordinary references; it only refuses the extra frame-0 guide.
    pika = ref2va_guide_slot_blockers(
        [subject, guide], generation_mode="Ref2VA", holds_tail=False, accelerator_id="pika6",
    )
    assert [b["code"] for b in pika] == ["PIKA_REF2VA_UNSUPPORTED"]
    assert ref2va_guide_slot_blockers(
        [subject], generation_mode="Ref2VA", holds_tail=False, accelerator_id="pika6",
    ) == []
    # Together: tail and guide are mutually exclusive however they are stacked.
    stacked = ref2va_guide_slot_blockers([subject, guide], generation_mode="Ref2VA", holds_tail=True)
    assert [b["code"] for b in stacked] == ["GUIDE_CONFLICTS_WITH_TAIL_HOLD"]
    assert resolve_ref2va_first_frame_guide_slot(
        [subject, guide], "last_frame", generation_mode="Ref2VA", holds_tail=True,
    ) is None


# ---------------------------------------------------------------------------
# T08 — what a shot reads and what it saves are two separate edges
# ---------------------------------------------------------------------------


def test_t08_reads_and_saves_are_separate_edges(api, monkeypatch):
    client, factory, settings = api
    _stub_strategy_blockers(monkeypatch)
    board = _board(api, shots=4)
    project, ids = board["project"], board["ids"]
    applied = _post(client, project, "apply", {
        "changes": _pattern(ids, ["independent", "continue"]),
    })
    assert applied.status_code == 200, applied.text
    rows = applied.json()["table_after"]["shots"]
    # head that saves, reader that also saves, reader that saves nothing, independent that saves nothing
    assert [(r["continuity_group"]["reads_tail"], r["continuity_group"]["saves_tail"]) for r in rows] == [
        (False, True), (True, False), (False, True), (True, False),
    ]
    with factory() as db:
        plans = [ShotSpec.model_validate(db.get(Shot, shot_id).spec) for shot_id in ids]
    assert [shot_holds_tail(plan) for plan in plans] == [False, True, False, True]
    assert [request_shot_spec(plan).continuity.held_tail_frames for plan in plans] == [None, 39, None, 39]
    # The plan itself never carries the tail: only the request built from it does.
    assert [plan.continuity.held_tail_frames for plan in plans] == [None] * 4

    # An independent head still saves its own tail for the reader behind it: the real
    # request says so, and it reads nothing itself.
    with factory() as db:
        proj = db.get(Project, project)
        requests = []
        for index in (0, 2):
            shot = db.get(Shot, ids[index])
            request, _assets, _meta = make_render_request(
                db, proj, shot,
                CreateJob(shot_id=shot.id, provider=RenderProvider.COMFYUI,
                          strategy=DEFAULT_STRATEGY.model_dump(mode="json")),
            )
            requests.append(request)
    assert [(r.tail_latent, r.hold_latent) for r in requests] == [(True, None), (True, None)]


# ---------------------------------------------------------------------------
# T11 — edits, frozen text and re-use
# ---------------------------------------------------------------------------


def test_t11_no_op_and_note_only_edits_do_not_move_a_boundary(api):
    client, factory, _settings = api
    board = _board(api, shots=4, dialogue=True)
    project, ids = board["project"], board["ids"]
    target = ids[1]
    cut = _post(client, project, "apply", {"changes": [{"shot_id": target, "boundary": "internal_cut"}]})
    assert cut.status_code == 200, cut.text
    row = _row(client, project, target)
    planned = _spec(factory, target)

    same = _patch(client, project, target, duration_target_s=6.5, continuity_mode="last_frame",
                  continuity_boundary_kind="internal_cut")
    assert same.status_code == 200, same.text
    assert same.json()["changed"] is False and same.json()["revision"] == row["revision"]
    assert _spec(factory, target) == planned

    note = _patch(client, project, target, continuity_note="换句，回到正面机位")
    assert note.status_code == 200 and note.json()["changed"] is True
    assert note.json()["revision"] == row["revision"] + 1
    annotated = _spec(factory, target)
    assert annotated.continuity.notes == "换句，回到正面机位"
    assert annotated.continuity.pre_roll_s == planned.continuity.pre_roll_s == 0.5
    assert annotated.dialogue == planned.dialogue
    assert annotated.duration_target_s == planned.duration_target_s
    after = _row(client, project, target)
    assert after["continuity_group"] == row["continuity_group"]
    assert after["continuity_note"] == "换句，回到正面机位"

    # An impossible mode is refused by name, and an out-of-range pre-roll is a readable refusal.
    bad = _patch(client, project, target, continuity_mode="morph")
    assert bad.status_code == 422, bad.text
    assert _row(client, project, target)["revision"] == note.json()["revision"]
    stale = _patch(client, project, target, continuity_mode="cut")
    assert stale.status_code == 200
    again = client.patch(
        f"/api/v1/projects/{project}/director/storyboard/shots/{target}",
        json={"expected_revision": row["revision"], "continuity_mode": "last_frame"}, headers=LOCAL,
    )
    assert again.status_code == 409 and again.json()["detail"]["code"] == "SHOT_REVISION_CHANGED"


def test_t11_changing_a_pictures_purpose_moves_the_production_hash_not_the_text_hash(api):
    client, factory, _settings = api
    board = _board(api, shots=3)
    project, ids = board["project"], board["ids"]
    target = ids[1]
    _front, side = _bind_two_pictures(client, board, target)

    def identities() -> tuple[str, list[str]]:
        with factory() as db:
            shot = db.get(Shot, target)
            manifest = manifest_from_shot_bindings(db, shot)
            return reference_manifest_identity_sha256(manifest), [item.label for item in manifest]

    plain_hash, labels = identities()
    _patch(client, project, target, opening_placements={side: "guide_frame_0"})
    guide_hash, labels_after = identities()
    assert guide_hash != plain_hash, "the production identity must see the guide"
    assert labels_after == labels, "the words name the same pictures in the same order"
    _patch(client, project, target, opening_placements={side: "reference"})
    assert identities() == (plain_hash, labels), "switching back restores the original identity"


# ---------------------------------------------------------------------------
# The batch entry: one conversion for preview and apply, all-or-nothing, idempotent
# ---------------------------------------------------------------------------


def test_preview_and_apply_are_the_same_conversion_and_the_batch_is_atomic(api):
    client, factory, _settings = api
    board = _board(api, shots=5)
    project, ids = board["project"], board["ids"]
    base = _table(client, project)["boundary_revision"]
    good = {"shot_id": ids[1], "boundary": "continue", "reason": "延续手势"}
    preview = _post(client, project, "preview", {"base_revision": base, "changes": [good]})
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["applied"] is False and body["applied_count"] == 1 and body["base_revision_stale"] is False
    assert body["items"][0]["before"]["continuity_mode"] == "cut"
    assert body["items"][0]["after"]["continuity_mode"] == "last_frame"
    assert body["items"][0]["after"]["previous_shot_id"] == ids[0]
    # The preview wrote nothing.
    assert _table(client, project)["boundary_revision"] == base
    assert _row(client, project, ids[1])["revision"] == 1

    # One impossible row refuses the whole batch and names it.
    mixed = _post(client, project, "apply", {
        "base_revision": base,
        "changes": [good, {"shot_id": ids[0], "boundary": "continue"}],
    })
    assert mixed.status_code == 422, mixed.text
    assert [c["code"] for c in mixed.json()["detail"]["conflicts"]] == ["CONTINUATION_NO_PREVIOUS_SHOT"]
    assert _table(client, project)["boundary_revision"] == base
    assert _row(client, project, ids[1])["revision"] == 1
    unknown = _post(client, project, "apply", {"changes": [{"shot_id": "no-such-shot", "boundary": "continue"}]})
    assert unknown.status_code == 422
    assert [c["code"] for c in unknown.json()["detail"]["conflicts"]] == ["SHOT_NOT_IN_EPISODE"]

    applied = _post(client, project, "apply", {
        "base_revision": base, "changes": [good], "idempotency_key": "batch-1",
    })
    assert applied.status_code == 200, applied.text
    result = applied.json()
    assert result["applied"] is True and result["already_applied"] is False
    assert result["current_base_revision"] == body["table_after"]["boundary_revision"]
    assert result["table_after"]["shots"] == body["table_after"]["shots"]
    assert result["items"][0]["after"] == body["items"][0]["after"]
    with factory() as db:
        jobs = db.scalars(select(Job).where(Job.project_id == project)).all()
    assert jobs == [], "a boundary edit never queues a render"

    # A retry of the same key replays the same answer and bumps nothing.
    replay = _post(client, project, "apply", {
        "base_revision": base, "changes": [good], "idempotency_key": "batch-1",
    })
    assert replay.status_code == 200, replay.text
    assert replay.json()["idempotent_replay"] is True and replay.json()["applied"] is False
    assert replay.json()["table_after"]["boundary_revision"] == result["current_base_revision"]
    assert _row(client, project, ids[1])["revision"] == result["items"][0]["revision"]
    reused = _post(client, project, "apply", {
        "changes": [{"shot_id": ids[1], "boundary": "independent"}], "idempotency_key": "batch-1",
    })
    assert reused.status_code == 409 and reused.json()["detail"]["code"] == "BOUNDARY_IDEMPOTENCY_KEY_REUSED"

    # A stale token is refused with the rows it would have touched, and writes nothing.
    stale = _post(client, project, "apply", {
        "base_revision": base, "changes": [{"shot_id": ids[2], "boundary": "continue"}],
    })
    assert stale.status_code == 409, stale.text
    assert stale.json()["detail"]["code"] == "STORYBOARD_BOUNDARY_REVISION_CONFLICT"
    assert _table(client, project)["boundary_revision"] == result["current_base_revision"]


def test_manual_episode_without_a_storyboard_task_uses_the_confirmed_table(api):
    client, _, _ = api
    board = _board(api, shots=3)
    project = board["project"]
    state = client.get(f"/api/v1/projects/{project}/director/storyboard/state").json()
    assert state["task_id"] is None and state["status"] is None
    episode, = state["episodes"]
    assert episode["units"] == [] and episode["status"] == "APPLIED"
    assert episode["shot_ids"] == [row["shot_id"] for row in _rows(client, project)] == board["ids"]


def test_a_suggestion_groups_evenly_and_leaves_what_the_person_chose(api):
    client, _factory, _settings = api
    board = _board(api, shots=7)
    project, ids = board["project"], board["ids"]
    # The person's own relations: a continued pair and a note on one boundary.
    assert _post(client, project, "apply", {"changes": [
        {"shot_id": ids[4], "boundary": "continue"},
    ]}).status_code == 200
    noted = _patch(client, project, ids[6], continuity_note="保留这一条的连续行走")
    assert noted.status_code == 200, noted.text
    base = _table(client, project)["boundary_revision"]

    suggested = _post(client, project, "suggest", {"group_size": 2})
    assert suggested.status_code == 200, suggested.text
    proposals = {p["shot_id"]: p for p in suggested.json()["proposals"]}
    assert suggested.json()["base_revision"] == base
    # Groups are counted by episode position: {1,2}, {3,4}, {5,6}, {7}; the first shot is never
    # left as a group of its own. The same rule as the four-stage suggestion.
    assert proposals[ids[0]]["boundary"] == "unchanged"
    assert proposals[ids[1]]["boundary"] == "continue" and proposals[ids[1]]["reason"] == "组内续接前镜尾段"
    assert proposals[ids[2]]["boundary"] == "independent" and "每 2 镜一组" in proposals[ids[2]]["reason"]
    assert proposals[ids[3]]["boundary"] == "continue"
    assert proposals[ids[4]]["boundary"] == "independent"
    assert proposals[ids[5]]["boundary"] == "continue"
    assert proposals[ids[6]]["boundary"] == "unchanged" and proposals[ids[6]]["reason"] == "保留已注明理由的衔接"
    assert suggested.json()["groups_preview"][0]["is_group_start"] is True
    assert [g["is_group_start"] for g in suggested.json()["groups_preview"]] == [
        True, False, True, False, True, False, True,
    ]
    # A suggestion writes nothing.
    assert _table(client, project)["boundary_revision"] == base

    taken = _post(client, project, "apply", {
        "base_revision": base,
        "changes": [
            {"shot_id": sid, "boundary": p["boundary"]} for sid, p in proposals.items()
            if p["boundary"] != "unchanged"
        ],
    })
    assert taken.status_code == 200, taken.text
    groups = [r["continuity_group"] for r in taken.json()["table_after"]["shots"]]
    assert [(g["group_no"], g["is_group_start"]) for g in groups] == [
        (1, True), (1, False), (2, True), (2, False), (3, True), (3, False), (4, True),
    ]
    assert _row(client, project, ids[6])["continuity_note"] == "保留这一条的连续行走"


def test_single_angle_preview_reads_exact_declared_plate_not_quad_sheet(api):
    client, factory, _settings = api
    project = create_project(client)
    quad = upload_asset(client, project, PNG + b"quad", "scene.png")
    plate = upload_asset(client, project, PNG + b"reverse", "reverse.png")
    with factory() as db:
        scene, angle = db.get(Asset, quad["id"]), db.get(Asset, plate["id"])
        scene.provenance = {"scene_sheet": {"views": {"reverse": {
            "storage_path": angle.storage_path, "sha256": angle.sha256, "width": 1344, "height": 768,
        }}}}
        sha = angle.sha256
        db.commit()
    endpoint = f"/api/v1/assets/{quad['id']}/media"
    assert client.get(endpoint).content == PNG + b"quad"
    assert client.get(endpoint, params={"view_sha256": sha}).content == PNG + b"reverse"
    assert client.get(endpoint, params={"view_sha256": "unknown"}).status_code == 404
    assert client.get(f"/api/v1/assets/{plate['id']}/media", params={"view_sha256": sha}).status_code == 404


def test_opening_workshop_carries_only_stated_opening_facts_not_the_next_cut():
    from shine.director.streamline import _opening_workshop_facts

    assert _opening_workshop_facts({}) == []
    facts = _opening_workshop_facts({
        "world": {"actors": [{"character": "甲", "position": "窗边"}, {"character": "乙", "position": "门外"}],
                  "landmarks": ["书桌"]},
        "camera": {"shot_size": "中近景"}, "environment": {"light": "窗光"},
        "blocking": {"placements": [{"character": "甲", "zone": "左", "gaze_target": "书页", "props": ["蓝书"]}],
                     "state_changes": [{"character": "乙", "to_position": "门边"}]},
        "timeline": [{"action": "停住"}, {"action": "走出门"}],
    })
    text = "；".join(facts)
    for fact in ("窗边", "书桌", "中近景", "窗光", "蓝书", "书页", "停住"):
        assert fact in text
    for future_or_offscreen in ("门外", "走出门", "门边"):
        assert future_or_offscreen not in text


def test_board_respects_locked_boundaries_before_grouping_and_only_counts_real_links():
    from shine.agents import continuity_engine as engine

    for policy in (engine.CONTINUITY_POLICY_LEGACY, engine.CONTINUITY_POLICY_CONTINUOUS_INTERNAL_CUT):
        shots = [
            {"location": "书房", "transition_motivation": "match_on_action", "boundary_intent": "continue"}
            for _ in range(8)
        ]
        shots[2]["boundary_intent"] = "internal_cut"
        shots[3].update(boundary_locked=True, continuity_mode="cut")
        shots[7]["location"] = "花园"
        views = [engine.ShotView(i, str(i), 6.0, [], [], []) for i in range(len(shots))]
        verdict = engine.BoardVerdict()
        engine._decide_boundaries(verdict, views, shots, False, policy=policy)
        assert [b["mode"] for b in verdict.boundaries] == [
            "cut", "last_frame", "last_frame", "cut", "last_frame", "last_frame", "last_frame", "cut",
        ]
        assert views[2].boundary_kind == "internal_cut" and views[2].pre_roll_s > 0
        assert views[3].boundary_kind == "independent" and views[3].pre_roll_s == 0
        assert [w["shot_id"] for w in verdict.warnings if w["code"] == "CONTINUATION_CHAIN_LONG"] == ["6"]
        assert sum(w["code"] == "CONTINUATION_IGNORED_WITHOUT_PREDECESSOR" for w in verdict.warnings) == 1
