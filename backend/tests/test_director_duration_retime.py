"""A director edit must leave a readable shot for the very next material binding."""
import pytest

from shine.director.contracts import shorten_visual_timeline
from shine.models import Shot
from shine.schemas import ShotSpec
from tests.conftest import create_project, freeze_style, shot_payload

LOCAL = {"x-shine-local-action": "1"}


@pytest.mark.parametrize("old_edit", [False, True])
def test_shorten_and_resave_keep_visual_clock_readable(api, old_edit):
    client, factory, _settings = api
    project = create_project(client)
    style_id = freeze_style(client, project)["id"]
    body = shot_payload(style_id, duration=8, characters=["林清"])
    body["spec"]["timeline"] = [{"start_s": 0, "end_s": 8, "action": "回望"}]
    created = client.post(f"/api/v1/projects/{project}/shots", json=body)
    assert created.status_code == 201, created.text
    row = created.json()
    shot_id = row["id"]
    if old_edit:
        # Pre-fix the visual window could overrun the saved outer duration.
        with factory() as db:
            shot = db.get(Shot, shot_id)
            shot.spec = {**shot.spec, "duration_target_s": 7}
            db.commit()
    path = f"/api/v1/projects/{project}/director/storyboard/shots/{shot_id}"
    payload = {"expected_revision": row["revision"], "duration_target_s": 7}
    edited = client.patch(path, json=payload, headers=LOCAL)
    assert edited.status_code == 200, edited.text
    assert client.patch(path, json=payload, headers=LOCAL).status_code == 409
    with factory() as db:
        current = ShotSpec.model_validate(db.get(Shot, shot_id).spec)
        assert current.duration_target_s == current.timeline[0].end_s == 7
        assert current.timeline[0].action == "回望"
        assert current.style_version_id == style_id


def test_clock_scales_staging_and_cuts_not_dialogue_or_preroll():
    raw = shot_payload(
        "version-a", duration=8, characters=["林清"],
        continuity={"mode": "last_frame", "boundary_kind": "internal_cut", "pre_roll_s": 0.5},
        dialogue=[{"speaker_id": "林清", "text": "好", "start_s": 1.1, "end_s": 2.4}],
    )["spec"]
    raw["timeline"] = [
        {"start_s": 0.5, "end_s": 4.25, "action": "起身"},
        {"start_s": 4.25, "end_s": 8, "action": "回望"},
    ]
    raw["internal_cuts"] = [{"start_s": 4.25, "visual_description": "转向窗外"}]
    raw["blocking"] = {"state_changes": [
        {"subject": "林清", "start_s": 4.25, "end_s": 8, "to_position": "窗边"},
    ]}
    original = ShotSpec.model_validate(raw)
    patch = {"duration_target_s": 7, **shorten_visual_timeline(original, 7)}
    edited = ShotSpec.model_validate(original.model_copy(update=patch).model_dump(mode="json"))
    assert [(beat.start_s, beat.end_s) for beat in edited.timeline] == [(0.5, 3.75), (3.75, 7)]
    assert edited.internal_cuts[0].start_s == 3.75
    change = edited.blocking.state_changes[0]
    assert (change.start_s, change.end_s) == (3.75, 7)
    assert edited.dialogue == original.dialogue
    assert edited.continuity == original.continuity
    assert original.timeline[-1].end_s == 8
    assert shorten_visual_timeline(original, 8) == shorten_visual_timeline(original, 9) == {}
