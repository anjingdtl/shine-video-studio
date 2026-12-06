"""M3: Read-only top-down spatial schematic + H3 Prompt Inspector projection tests.

Verifies:
1. ``derive_shot_inspection`` derives strictly from existing ``ShotSpec`` + ``ReferenceManifest`` +
   ``H3PromptCompiler`` output without creating a second spatial truth or fabricating coordinates.
2. Tri-state visibility (explicit empty frame ``[]``, explicit empty post-cut ``characters=[]``,
   off-screen dialogue speaker) and ``DistanceBand.UNKNOWN`` are projected honestly.
3. Movement arrows come strictly from ``blocking.state_changes``.
4. Both ``GET /api/v1/projects/{id}/director/storyboard/shots/{shot_id}/prompt`` and
   ``POST /api/v1/shots/{shot_id}/compile`` return consistent read-only ``inspection`` payloads
   matching the single compiled ``prompt_sha256`` and ``compiler_version``.
"""

from __future__ import annotations

import pytest

from shine.director.prompt_revisions import derive_shot_inspection
from shine.h3.compiler import COMPILER_VERSION, H3PromptCompiler
from shine.schemas import (
    BodyPosture,
    CharacterPlacement,
    ContactStage,
    DialogueLine,
    DistanceBand,
    Facing,
    FormationGap,
    FrameZone,
    GenerationMode,
    InternalCut,
    PhysicalStateChange,
    ReferenceManifestItem,
    ReferenceUse,
    ShotBlocking,
    ShotSpec,
    ShotWorld,
    StyleBible,
    TemporalBeat,
    WorldActor,
    WorldFormation,
    WorldRegion,
)
from tests.conftest import approve_lock, create_project, freeze_style, shot_payload, upload_asset

pytestmark = pytest.mark.integration

LOCAL = {"X-Shine-Local-Action": "1"}


def _style() -> StyleBible:
    return StyleBible(
        film_type="live_action",
        photography_language="cinematic",
        shot_blocking="balanced",
        color_palette="warm amber and slate",
        lighting_tone="overcast daylight",
        lens_texture="35mm anamorphic",
        editing_rhythm="measured",
        sound_performance="natural",
    )


def _ref_subject(entity_id: str, label: str = "<Subject 1>", asset_id: str = "asset-gen") -> ReferenceManifestItem:
    return ReferenceManifestItem(
        label=label,
        asset_id=asset_id,
        use_as=ReferenceUse.SUBJECT,
        role=entity_id,
        asset_role="character",
        entity_id=entity_id,
        sha256="a" * 64,
        storage_key=f"assets/{asset_id}.png",
        content_type="image/png",
    )


def test_derive_shot_inspection_projects_world_visibility_movements_and_omitted_facts():
    """Single-source derivation: non-proportional, honest unknown, offscreen speaker, omitted distant enemy."""
    spec = ShotSpec(
        story_beat="General Lin listens to an off-screen officer while the distant enemy holds the opposite ridge.",
        duration_target_s=8.0,
        style_version_id="style-1",
        characters=["General Lin"],
        camera={
            "shot_size": "medium close",
            "camera_setup": "single_closeup",
            "scene_angle": "side_profile",
            "move": "slow_push_in",
            "focus_subject": "General Lin",
            "axis_rule": "keep left-to-right axis",
        },
        world=ShotWorld(
            scale="open valley battlefield",
            landmarks=["northern ridge", "river crossing"],
            regions=[
                WorldRegion(id="south_slope", description="Southern allied slope"),
                WorldRegion(id="north_ridge", description="Northern enemy ridge"),
            ],
            formations=[
                WorldFormation(
                    id="allied_vanguard",
                    label="Allied Vanguard",
                    region_id="south_slope",
                    facing="facing north",
                    contact=ContactStage.UNENGAGED,
                    gaps=[
                        FormationGap(target="enemy_host", band=DistanceBand.FAR, note="across the wide river"),
                        FormationGap(target="river_crossing", band=DistanceBand.UNKNOWN, note="fog obscures exact gap"),
                    ],
                ),
                WorldFormation(
                    id="enemy_host",
                    label="Enemy Host",
                    region_id="north_ridge",
                    facing="facing south",
                    contact=ContactStage.UNENGAGED,
                    gaps=[],
                ),
            ],
            actors=[
                WorldActor(
                    character="General Lin",
                    region_id="south_slope",
                    formation_id="allied_vanguard",
                    position="command rock",
                    posture="standing",
                    facing="facing north",
                ),
                WorldActor(
                    character="Enemy Commander",
                    region_id="north_ridge",
                    formation_id="enemy_host",
                    position="ridge banner",
                    posture="mounted",
                    facing="facing south",
                ),
            ],
        ),
        blocking=ShotBlocking(
            placements=[
                CharacterPlacement(
                    character="General Lin",
                    zone=FrameZone.LEFT_MG,
                    facing=Facing.FACING_RIGHT,
                    posture="standing",
                ),
            ],
            state_changes=[
                PhysicalStateChange(
                    subject="General Lin",
                    start_s=2.0,
                    end_s=5.0,
                    from_position="command rock",
                    to_position="slope edge",
                    posture=BodyPosture.STANDING,
                    facing="facing north",
                    movement="steps two paces toward the ridge",
                ),
            ],
        ),
        dialogue=[
            DialogueLine(speaker_id="Scout Chen", text="Report from the west flank!", start_s=1.0, end_s=3.0),
        ],
        internal_cuts=[
            InternalCut(start_s=5.5, characters=[], visual_description="Wide shot of the empty misty valley."),
        ],
        timeline=[
            TemporalBeat(start_s=0.0, end_s=5.5, subjects=["General Lin"], action="General Lin steps forward."),
            TemporalBeat(start_s=5.5, end_s=8.0, subjects=[], action="Mist drifts over the empty valley."),
        ],
    )
    manifest = [_ref_subject("General Lin")]
    compiled = H3PromptCompiler().compile(
        spec=spec,
        style=_style(),
        manifest=manifest,
        mode_hint=GenerationMode.REF2VA,
        compiler_version=COMPILER_VERSION,
    )
    inspection = derive_shot_inspection(
        spec,
        manifest,
        compiled_prompt=compiled.prompt,
        sections=compiled.sections,
        prompt_sha256=compiled.prompt_sha256,
        compiler_version=compiled.compiler_version,
    )

    # Spatial schematic must be explicitly non-proportional with no fabricated coordinates.
    spatial = inspection["spatial"]
    assert spatial["non_proportional"] is True
    assert spatial["scale"] == "open valley battlefield"
    assert spatial["landmarks"] == ["northern ridge", "river crossing"]
    assert [r["id"] for r in spatial["regions"]] == ["south_slope", "north_ridge"]
    gaps = spatial["formations"][0]["gaps"]
    assert gaps[0]["band"] == "far"
    assert gaps[1]["band"] == "unknown"

    # Actors preserve both visible and off-screen world actors with honest visibility flags.
    actor_map = {a["character"]: a for a in spatial["actors"]}
    assert actor_map["General Lin"]["visible_in_shot"] is True
    assert actor_map["Enemy Commander"]["visible_in_shot"] is False

    # Sub-shots preserve tri-state explicit empty post-cut [].
    assert spatial["sub_shots"][0]["visible_subjects"] == ["General Lin"]
    assert spatial["sub_shots"][1]["visible_subjects"] == []
    assert spatial["sub_shots"][1]["explicit_empty"] is True
    assert spatial["sub_shots"][1]["inherited_legacy"] is False

    # Movements come strictly from blocking.state_changes.
    assert len(spatial["movements"]) == 1
    assert spatial["movements"][0]["subject"] == "General Lin"
    assert spatial["movements"][0]["from_position"] == "command rock"
    assert spatial["movements"][0]["to_position"] == "slope edge"

    # Visibility separates visible subjects from off-screen dialogue speaker.
    assert inspection["visibility"]["visible_subjects"] == ["General Lin"]
    assert inspection["visibility"]["offscreen_speakers"] == ["Scout Chen"]

    # Prompt Inspector exposes hashes, compiler version, hard/soft/omitted facts and references.
    pi = inspection["prompt_inspector"]
    assert pi["compiler_version"] == COMPILER_VERSION
    assert pi["prompt_sha256"] == compiled.prompt_sha256
    assert pi["manifest_sha256"] is not None
    assert pi["sections"] == compiled.sections
    assert pi["references"][0]["label"] == "<Subject 1>"
    assert "不要求每帧出现" in pi["references"][0]["purpose"]
    omitted_fields = {item["source_field"] for item in pi["omitted_facts"]}
    assert "spec.world.formations" in omitted_fields
    assert "spec.world.actors" in omitted_fields
    assert "spec.camera.axis_rule" in omitted_fields
    soft_fields = {item["source_field"] for item in pi["soft_suggestions"]}
    assert "spec.camera.shot_size" in soft_fields
    assert "spec.camera.move" in soft_fields


def test_compile_and_director_prompt_endpoints_return_consistent_inspection(studio):
    """Both Studio /compile and Director /prompt expose identical read-only inspection without altering hashes."""
    client, _factory, _tmp, _settings = studio
    project_id = create_project(client, "M3 空间示意与检查器")
    style = freeze_style(client, project_id)
    body = shot_payload(
        style["id"],
        beat="General Lin stands on the southern slope while Scout Chen calls from off-screen.",
        characters=["General Lin"],
    )
    body["spec"].update({
        "camera": {"shot_size": "medium close", "move": "static"},
        "blocking": {
            "placements": [
                {"character": "General Lin", "zone": "center_mg", "facing": "facing_right", "posture": "standing"}
            ],
            "state_changes": [],
        },
        "dialogue": [
            {"speaker_id": "Scout Chen", "text": "Hold the line!", "start_s": 0.5, "end_s": 2.0}
        ],
    })
    created = client.post(f"/api/v1/projects/{project_id}/shots", headers=LOCAL, json=body)
    assert created.status_code == 201, created.text
    shot = created.json()
    master = upload_asset(client, project_id, role="character", entity_id="General Lin")
    approve_lock(client, master["id"])
    bound = client.put(
        f"/api/v1/shots/{shot['id']}/bindings",
        headers=LOCAL,
        json={"bindings": [{"asset_id": master["id"], "use_as": "subject", "role": "General Lin", "ordinal": 0}]},
    )
    assert bound.status_code == 200, bound.text

    director_resp = client.get(
        f"/api/v1/projects/{project_id}/director/storyboard/shots/{shot['id']}/prompt"
    )
    assert director_resp.status_code == 200, director_resp.text
    director_body = director_resp.json()

    compile_resp = client.post(f"/api/v1/shots/{shot['id']}/compile", headers=LOCAL)
    assert compile_resp.status_code == 200, compile_resp.text
    compile_body = compile_resp.json()

    assert director_body["prompt_sha256"] == compile_body["prompt_sha256"]
    assert director_body["compiler_version"] == COMPILER_VERSION
    assert compile_body["compiler_version"] == COMPILER_VERSION

    d_insp = director_body["inspection"]
    c_insp = compile_body["inspection"]
    assert d_insp == c_insp
    assert d_insp["spatial"]["non_proportional"] is True
    assert d_insp["visibility"]["visible_subjects"] == ["General Lin"]
    assert d_insp["visibility"]["offscreen_speakers"] == ["Scout Chen"]
    assert d_insp["prompt_inspector"]["prompt_sha256"] == compile_body["prompt_sha256"]
    assert d_insp["prompt_inspector"]["compiler_version"] == COMPILER_VERSION
