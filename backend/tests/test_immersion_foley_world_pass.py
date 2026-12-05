"""The 2.9.0 immersion pass: epic-scale and ecology rules in the director prompts,
window ``world_reaction`` / ``sfx`` written by the acting pass, and the two
non-blocking sound-and-scale warnings of the one continuity verdict.
"""

from __future__ import annotations

import copy

import pytest

from shine.agents import acting_director as ad
from shine.agents import continuity_engine as engine
from shine.agents.crew_prompts import drama_screenwriter_prompt, series_architect_prompt
from shine.agents.scene_director import DirectedShot, SceneShotBoard, landing_rows, scene_director_prompt
from shine.schemas import TemporalBeat

pytestmark = pytest.mark.unit

TOKENS = [{"token": "{{C1}}", "character": "李嗣业"}, {"token": "{{C2}}", "character": "安守忠"}]
OATH = {"speaker": "李嗣业", "text": "今日之战，不死不休！"}


def _scene(*, with_line: bool = False) -> dict:
    return {
        "location": "香积寺外旷野",
        "time_of_day": "day",
        "weather_atmosphere": "秋风黄尘",
        "entry_bridge": "两军阵前对峙。",
        "exit_state": "李嗣业率唐军列阵迎敌。",
        "beats": [
            {"beat_type": "establishing", "visible_action": "李嗣业与安守忠立于两军阵前。",
             "characters": ["李嗣业", "安守忠"], "spoken_lines": [], "beat_energy": "calm"},
            {"beat_type": "action", "visible_action": "李嗣业将陌刀插进黄土。",
             "characters": ["李嗣业"], "spoken_lines": [OATH] if with_line else [], "beat_energy": "pressure"},
            {"beat_type": "action", "visible_action": "李嗣业拔刀迎敌。",
             "characters": ["李嗣业"], "spoken_lines": [], "beat_energy": "erupt"},
        ],
    }


SLAM = "Li Siye slams the modao blade-tip down into the loess"
DRAW = "Li Siye draws the blade out of the loess and levels it across his shoulder"
HOLD = "Li Siye stands motionless at the head of his line"


def _shot(
    sid: str,
    beat_id: str,
    action: str,
    *,
    duration_s: float = 6.0,
    motivation: str = "match_on_action",
    depth: str = "A dusty plain with the Tang shield wall close behind.",
    dialogue: list[dict] | None = None,
    sound: list[str] | None = None,
    world: list[str] | None = None,
) -> dict:
    sound, world = sound or [], world or []
    windows = []
    for index, (start, end) in enumerate(((0.0, duration_s / 2), (duration_s / 2, duration_s))):
        window = {
            "start_s": start,
            "end_s": end,
            "action": action if index == 0 else "He stares across the field, chest heaving.",
            "expression": "brows draw tight and jaw sets" if index == 0 else "nostrils flare in an unbroken stare",
            "camera": "Slow push in." if index == 0 else "Push in settles.",
        }
        if index < len(sound) and sound[index]:
            window["sfx"] = sound[index]
        if index < len(world) and world[index]:
            window["world_reaction"] = world[index]
        windows.append(window)
    return {
        "id": sid,
        "beat_ids": [beat_id],
        "duration_s": duration_s,
        "visual_description": f"On the open vanguard ground, {action}.",
        "asset_ids": [],
        "location": "香积寺外旷野",
        "dialogue": list(dialogue or []),
        "camera": {
            "composition": "Medium shot across the dusty plain.",
            "shot_size": "MS",
            "angle": "eye-level",
            "lens": "50mm",
            "move": "push_in",
            "motive": "intensify the standoff",
            "movement": "Slow push in toward the vanguard.",
            "lighting": "Overcast autumn daylight.",
            "scene_angle": "front",
            "camera_height": "eye_level",
            "foreground_parallax": "",
        },
        "ambience": "Autumn wind across dry grass and distant banners.",
        "music": "none",
        "blocking": {"axis": "battle_axis", "placements": [
            {"character": "李嗣业", "zone": "center_fg", "facing": "facing_camera",
             "posture": "standing on open vanguard ground", "props": []},
        ]},
        "environment": {
            "depth": depth,
            "light": "Diffused overcast autumn daylight.",
            "micro_motion": "Yellow dust and banners flutter in wind.",
        },
        "timeline": windows,
        "entry_state": f"Li Siye stands on the open vanguard ground, {action.lower()}.",
        "exit_state": "Li Siye holds his ground with the Tang line behind him.",
        "transition_motivation": motivation,
        "handoff_cue": "continuous action across the battlefield",
        "internal_cuts": [],
    }


def _board(*, with_line: bool = False, sound: dict[str, list[str]] | None = None,
           world: dict[str, list[str]] | None = None, depth: dict[str, str] | None = None) -> dict:
    sound, world, depth = sound or {}, world or {}, depth or {}
    shots = [
        _shot("S1", "B1", HOLD, motivation="establishing_reset",
              depth=depth.get("S1", "Tang and rebel soldiers wait behind their commanders.")),
        # The scene's one spoken line belongs to beat B2, so it is the slam shot that speaks.
        _shot("S2", "B2", SLAM, depth=depth.get("S2", "A dusty plain with the Tang shield wall close behind."),
              dialogue=[{**OATH, "start_s": 1.0, "end_s": 3.6}] if with_line else None,
              sound=sound.get("S2"), world=world.get("S2")),
        _shot("S3", "B3", DRAW, depth=depth.get("S3", "A dusty plain with the Tang shield wall close behind."),
              sound=sound.get("S3"), world=world.get("S3")),
    ]
    return {"schema_version": "1.0", "shots": shots}


def _context() -> dict:
    return {
        "max_shot_seconds": 10.0,
        "continuity_predecessor": False,
        "registered_locations": [{"name": "香积寺外旷野"}],
        "character_tokens": copy.deepcopy(TOKENS),
    }


def _codes(verdict: engine.BoardVerdict, code: str, shot_id: str | None = None) -> list[dict]:
    return [w for w in verdict.warnings if w.get("code") == code and (shot_id is None or w.get("shot_id") == shot_id)]


# --- The director prompts --------------------------------------------------------


def _director_prompt(budget: float | None, episode_progress: dict | None = None) -> str:
    return scene_director_prompt(
        max_shot_seconds=10.0, continuity_predecessor=False, translation_supplied=False,
        narration_allowed=False, scene_budget_seconds=budget, episode_progress=episode_progress,
    )


def _progress(scene_count: int, scene_index: int = 1) -> dict:
    return {"episode_id": "ep-01", "scene_index": scene_index, "scene_count": scene_count,
            "prior_shot_count": 0}


def test_scene_director_prompt_demands_three_plane_epic_scale():
    prompt = _director_prompt(60)
    assert "EPIC SCALE & THREE-PLANE DEPTH" in prompt
    assert "NEVER leave the set as a bare 'soldiers', 'cavalry', 'troops' or 'crowd'" in prompt
    for plane in ("FOREGROUND", "MIDGROUND", "FAR BACKGROUND TO THE HORIZON"):
        assert plane in prompt, plane
    assert ("a dense sea of thousands of armored infantry and cavalry ranks stretching all the way to the distant "
            "horizon") in prompt
    assert "hundreds of fluttering war banners vanishing into towering dust clouds" in prompt
    assert "at least 1–2 shots to a high_angle or overhead crane/wide" in prompt
    # The scale rule names the fields it governs.
    assert "environment.depth and visual_description must give three planes with their magnitude" in prompt


def test_scene_director_prompt_binds_the_whole_set_to_the_action():
    prompt = _director_prompt(60)
    assert "FULL-SCENE ECOLOGY LINKAGE" in prompt
    for answer in ("ranks lock shields or surge", "warhorses stamp", "banners and cloaks whip in the wind",
                   "dust and smoke roll", "firelight flares"):
        assert answer in prompt, answer
    # The split of labour: micro_motion is the place, world_reaction is the answer to one action.
    assert "environment.micro_motion states what is continuously in motion in" in prompt
    assert "timeline window's world_reaction states how that motion answers this window's action" in prompt
    # What the old rule protected is still protected.
    assert "NEVER put one-shot prop or character actions" in prompt


@pytest.mark.parametrize(("budget", "hook", "escalation", "climax", "coda"), [
    (60, "8–12s", "20–24s", "18–22s", "6–8s"),
    (30, "4–6s", "10–12s", "9–11s", "3–4s"),
    (None, "8–12s", "20–24s", "18–22s", "6–8s"),
])
def test_a_scene_that_is_the_whole_episode_is_shaped_as_short_drama_rhythm(budget, hook, escalation, climax, coda):
    for episode_progress in (None, _progress(1)):
        prompt = _director_prompt(budget, episode_progress)
        assert "SHORT-DRAMA RHYTHM" in prompt
        assert f"The opening hook takes {hook}" in prompt
        assert f"the escalation {escalation}" in prompt
        assert f"the climax is the longest part, {climax}" in prompt
        assert f"the coda {coda}" in prompt
        assert "2–3s high-energy insert beats inside 6–8s shots through internal_cuts" in prompt
        # Alone in its episode, the scene keeps the whole ten seconds of room.
        if budget is not None:
            assert "with ±10 seconds of natural elasticity" in prompt


def test_a_scene_inside_a_multi_scene_episode_is_told_only_the_contrast():
    """What the first real 2.9.0 run showed: five scenes of one 60s episode landed at 97.9s.

    Every scene was told to be a whole hook-escalation-climax-coda arc in 1–2s
    spans. Inside a multi-scene episode the architect has already shared the
    seconds by dramatic weight, so the director gets the contrast between short
    and long shots, never a second whole arc.
    """
    prompt = _director_prompt(13.5, _progress(8, scene_index=7))
    assert "SHORT-DRAMA RHYTHM" not in prompt
    for arc in ("The opening hook takes", "the escalation", "the climax is the longest part", "the coda"):
        assert arc not in prompt, arc
    assert "SHORT-DRAMA CONTRAST" in prompt
    assert "let tension decide a shot's length instead of a row of even-length stationary shots" in prompt
    assert "use internal_cuts for 2–3s high-energy insert beats" in prompt


def test_the_budget_wording_is_the_earlier_one_for_every_scene():
    """The budget sentences are not tightened for a scene that is one of several.

    Runs A and B of this round showed an episode of several short scenes
    overrunning its seconds (97.9s and 95.4s for a 60s episode). Telling each
    scene its exact share was then measured on the real model and withdrawn:
    the first scene landed on its 4.0s, and the second, which holds a spoken
    line, blocked on the speech and internal-cut contracts three times. An
    overrun is a known limit; a blocked unit is worse, so every scene keeps
    the earlier soft budget.
    """
    for budget, episode_progress in ((4.9, _progress(8, scene_index=3)), (6.1, _progress(8, scene_index=2)),
                                     (11.2, _progress(1)), (11.2, None)):
        prompt = _director_prompt(budget, episode_progress)
        assert (f"Treat production_context.scene_budget_seconds ({budget:g}s) as a SOFT target with ±10 seconds of "
                "natural elasticity (never chop an emotional beat or flatten pre-speech breathing room just to "
                "land on an exact integer second).") in prompt
        assert (f"shots around the soft {budget:g}s ±10s target, protecting complete acting beats and pre-speech "
                "pauses") in prompt
        assert "This scene is one of" not in prompt
        assert "either way" not in prompt


def test_the_architect_shapes_the_episode_as_a_short_drama():
    """The proportions of the episode are decided where its seconds are shared."""
    prompt = series_architect_prompt()
    assert "Shape an episode like a short drama instead of spreading its seconds evenly" in prompt
    for share in ("the scenes that open it take about 15–20% of its running time",
                  "the build-up about 35–40%",
                  "the scenes that hold the climax at full force at least 30% and the heaviest weights",
                  "the scene that closes it about 10%"):
        assert share in prompt, share
    # Weights stay relative and the server still turns them into seconds.
    assert "Weights are relative inside one episode; the server turns them into each scene's seconds." in prompt


def test_scene_director_prompt_asks_for_window_sound_and_world_reaction_and_no_music():
    prompt = _director_prompt(60)
    assert ("world_reaction (optional, at most 14 words) is how the wider set answers this window's action "
            "in the same seconds") in prompt
    assert ("sfx (optional, at most 12 words) is the physical sound of this window's own action and setting") in prompt
    assert "written with no voice, speech, singing or shouting" in prompt
    assert "Give both to every window that has a physical action or a living backdrop" in prompt
    assert "A window never contains speech" in prompt
    # The renderer scores no shot, and the suppressive silence sentence is gone.
    assert "music is 'none' on every shot" in prompt
    assert "the soundtrack stays entirely non-vocal" not in prompt
    assert "ambience is the non-vocal sound of the place (wind, dust, hooves, armor, distant battle)" in prompt
    # The model's contract shows both keys and says what music is for.
    # 2026-12-05 (physical continuity, M2): a window may also name who performs
    # it.  ``subjects`` is optional and is left out when a model never writes it.
    schema = SceneShotBoard.model_json_schema()
    window = schema["$defs"]["TemporalBeat"]["properties"]
    assert set(window) == {
        "start_s", "end_s", "action", "expression", "camera", "world_reaction", "sfx", "subjects",
    }
    assert window["world_reaction"]["maxLength"] == 300 and window["sfx"]["maxLength"] == 300
    assert "subjects" not in TemporalBeat.model_validate(
        {"start_s": 0.0, "end_s": 1.0, "action": "a", "expression": "e", "camera": "c"}
    ).model_dump(mode="json")
    assert DirectedShot.model_json_schema()["properties"]["music"]["description"].startswith("Write 'none'")


def test_drama_screenwriter_prompt_weights_beats_and_states_the_real_scale():
    """The proportions of a whole episode are asked of the scene only when it is the whole episode."""
    prompt = drama_screenwriter_prompt(scene_budget_seconds=60, episode_progress=_progress(1))
    assert "Weight the beats like a short drama instead of spreading them evenly" in prompt
    for share in ("about the first 15–20% of the beats open on a hook", "the next 35–40% escalate",
                  "at least 30% are the climax at full force", "about 10% close on the afterimage"):
        assert share in prompt, share
    assert "instead of 'some soldiers'" in prompt
    assert "what the world does in answer to a lead's action (the ranks, the horses, the wind and the dust)" in prompt
    # A context that does not say where the scene sits in its episode asks for no arc of its own.
    unknown = drama_screenwriter_prompt(scene_budget_seconds=60)
    assert "Weight the beats like a short drama" not in unknown
    assert "instead of 'some soldiers'" in unknown


def test_a_scene_inside_a_multi_scene_episode_is_not_told_to_be_a_whole_drama():
    prompt = drama_screenwriter_prompt(scene_budget_seconds=7.5, episode_progress=_progress(5, scene_index=3))
    assert "Weight the beats like a short drama instead of spreading them evenly" not in prompt
    for share in ("15–20% of the beats", "35–40% escalate", "at least 30% are the climax",
                  "10% close on the afterimage"):
        assert share not in prompt, share
    # The scale of what is on screen is asked for in every scene of the episode.
    assert "instead of 'some soldiers'" in prompt


# --- The acting pass writes window sound and world reaction ----------------------


def _at(table: dict[str, list[str]], shot_id: str, index: int) -> str:
    values = table.get(shot_id) or []
    return values[index] if index < len(values) else ""


def _patch_from(payload: dict, *, sfx: dict[str, list[str]] | None = None,
                world: dict[str, list[str]] | None = None) -> dict:
    """An answer with one anatomical window per server slot, as the prompt asks."""
    sfx, world = sfx or {}, world or {}
    shots = []
    for row in payload["shots"]:
        windows = []
        for index, slot in enumerate(row["window_slots"]):
            window = {
                "start_s": slot["start_s"],
                "end_s": slot["end_s"],
                "action": f"{row['shot_id']} window {index + 1}: the inner brows draw together",
                "expression": "upper eyelids tighten, lips press into a line",
            }
            if _at(sfx, row["shot_id"], index):
                window["sfx"] = _at(sfx, row["shot_id"], index)
            if _at(world, row["shot_id"], index):
                window["world_reaction"] = _at(world, row["shot_id"], index)
            windows.append(window)
        shots.append({"shot_id": row["shot_id"], "windows": windows, "deliveries": [], "exit_acting_state": ""})
    return {"shots": shots}


def test_the_acting_pass_writes_window_world_reaction_and_sfx_into_the_same_timeline():
    board = _board()
    before = copy.deepcopy(board)
    polished, warnings, meta = ad.polish_scene_board_acting(
        board, _scene(), _context(),
        call_llm=lambda system, payload, label: _patch_from(
            payload,
            sfx={"S2": ["iron blade biting into packed loess, armor clanking", "wind over dry loess"]},
            world={"S2": ["behind him the Tang ranks lock shields as warhorses stamp", "dust rolls across the field"]},
        ),
    )
    assert warnings == [] and meta["fallback_shots"] == 0 and meta["polished_shots"] == 3
    slam, stare = polished["shots"][1]["timeline"]
    assert slam["sfx"] == "iron blade biting into packed loess, armor clanking"
    assert slam["world_reaction"] == "behind him the Tang ranks lock shields as warhorses stamp"
    assert stare["sfx"] == "wind over dry loess" and stare["world_reaction"] == "dust rolls across the field"
    assert list(slam) == ["start_s", "end_s", "action", "expression", "camera", "world_reaction", "sfx"]
    # A window the model gave nothing physical to hear or see carries neither key.
    for window in polished["shots"][0]["timeline"] + polished["shots"][2]["timeline"]:
        assert "sfx" not in window and "world_reaction" not in window
    # The board that went in is not edited in place.
    assert board == before


def test_a_vocal_cue_in_the_model_sound_is_cleaned_and_the_rest_of_the_sound_kept():
    board = _board()
    polished, warnings, meta = ad.polish_scene_board_acting(
        board, _scene(), _context(),
        call_llm=lambda system, payload, label: _patch_from(
            payload,
            sfx={"S2": ["soldiers shouting war cries, steel ringing, horses neighing", "the ranks roar"]},
            world={"S2": ["men yell and the ranks stamp their shields", ""]},
        ),
    )
    assert warnings == [] and meta["polished_shots"] == 3
    slam, stare = polished["shots"][1]["timeline"]
    assert slam["sfx"] == "steel ringing, horses neighing"
    assert slam["world_reaction"] == "the ranks stamp their shields"
    # A window whose whole sound was vocal carries none, and stays polished.
    assert "sfx" not in stare


def test_unusable_model_sound_falls_back_to_what_the_scene_director_wrote():
    board = _board(
        sound={"S2": ["iron blade biting into packed loess", "howling desert wind"]},
        world={"S2": ["the Tang ranks lock shields", "yellow dust rolls past"]},
    )
    polished, warnings, meta = ad.polish_scene_board_acting(
        board, _scene(), _context(),
        call_llm=lambda system, payload, label: _patch_from(
            payload,
            sfx={"S2": ["刀刃入土的闷响", "{{C2}} wheels his stallion through the dust"]},
            world={"S2": ["战马嘶鸣", "{{C2}} raises his saber"]},
        ),
    )
    # Not Chinese, not an off-cast token: the window keeps the director's own text.
    assert warnings == [] and meta["fallback_shots"] == 0 and meta["polished_shots"] == 3
    slam, stare = polished["shots"][1]["timeline"]
    assert slam["sfx"] == "iron blade biting into packed loess"
    assert slam["world_reaction"] == "the Tang ranks lock shields"
    assert stare["sfx"] == "howling desert wind" and stare["world_reaction"] == "yellow dust rolls past"


def test_the_director_sound_follows_its_own_window_never_a_different_one():
    # The speaking slam shot is rebuilt on pre-speech / delivery / aftermath slots,
    # so neither of its new windows has the boundaries the director's sound was written for.
    board = _board(with_line=True, sound={"S2": ["war drums across the plain", "banners snapping"]})
    polished, _warnings, meta = ad.polish_scene_board_acting(
        board, _scene(with_line=True), _context(), call_llm=lambda system, payload, label: _patch_from(payload),
    )
    assert meta["fallback_shots"] == 0
    windows = polished["shots"][1]["timeline"]
    assert [(w["start_s"], w["end_s"]) for w in windows] == [(0.0, 1.0), (1.0, 3.9), (3.9, 6.0)]
    assert all("sfx" not in w for w in windows)
    # The silent shot next to it keeps its windows, so it does keep its sound.
    kept = _board(sound={"S3": ["steel ringing free of the earth"]})
    polished, _warnings, _meta = ad.polish_scene_board_acting(
        kept, _scene(), _context(), call_llm=lambda system, payload, label: _patch_from(payload),
    )
    assert polished["shots"][2]["timeline"][0]["sfx"] == "steel ringing free of the earth"


def test_the_model_is_shown_the_set_it_must_hear_and_the_sound_already_written():
    seen: list[dict] = []

    def call_llm(system, payload, label):
        seen.append(payload)
        return _patch_from(payload)

    board = _board(sound={"S2": ["iron blade biting into packed loess", ""]},
                   world={"S2": ["the Tang ranks lock shields", ""]})
    polished, warnings, _meta = ad.polish_scene_board_acting(board, _scene(), _context(), call_llm=call_llm)
    assert warnings == []
    assert len(seen) == 1
    row = seen[0]["shots"][1]
    assert row["ambience"] == "Autumn wind across dry grass and distant banners."
    assert row["set_depth"] == "A dusty plain with the Tang shield wall close behind."
    assert row["micro_motion"] == "Yellow dust and banners flutter in wind."
    assert row["window_slots"][0]["sfx"] == "iron blade biting into packed loess"
    assert row["window_slots"][0]["world_reaction"] == "the Tang ranks lock shields"
    assert "sfx" not in row["window_slots"][1] and "world_reaction" not in row["window_slots"][1]


def test_the_acting_prompt_and_contract_tell_the_model_what_to_write():
    prompt = ad.acting_director_system_prompt()
    assert "10. WORLD REACTION & ACTION FOLEY (compiler 2.9.0)" in prompt
    assert "world_reaction (<= 14 words, pure English, only allowed_tokens)" in prompt
    assert "sfx (<= 12 words, pure English)" in prompt
    assert "sfx is the physical sound of this window's own action and setting" in prompt
    assert "impacts, steel, leather, hooves, wind, drums, rain, physical breath" in prompt
    assert "Anchor each sound to the action of its own window" in prompt
    window = ad.ActingGroupPatch.model_json_schema()["$defs"]["ActingWindowPatch"]["properties"]
    assert window["world_reaction"]["maxLength"] == 300 and window["sfx"]["maxLength"] == 300
    # Both keys are optional: a model that never writes them still validates.
    patch = ad.ActingWindowPatch.model_validate({"start_s": 0.0, "end_s": 1.0, "action": "a", "expression": "e"})
    assert patch.world_reaction == "" and patch.sfx == ""


def test_parsing_reads_the_optional_keys_and_bounds_them():
    raw = {"shots": [{"shot_id": "S2", "windows": [{
        "start_s": 0, "end_s": 3, "action": "a", "expression": "e",
        "world_reaction": "w" * 400, "sfx": 123,
    }], "deliveries": [], "exit_acting_state": ""}]}
    patches, errors, notes = ad.parse_acting_group_patch(raw, ["S2"])
    assert errors == {} and notes == []
    window = patches["S2"].windows[0]
    assert len(window.world_reaction) == 300 and window.sfx == "123"


def test_repolishing_one_landed_shot_writes_the_same_keys():
    shot = _shot("S7", "B2", SLAM)
    spec = {
        "story_beat": shot["visual_description"], "duration_target_s": 6.0, "style_version_id": "style-v1",
        "camera": shot["camera"], "characters": ["李嗣业"], "sound": {"ambience": shot["ambience"]},
        "environment": shot["environment"], "timeline": shot["timeline"],
        "character_tokens": {entry["token"]: entry["character"] for entry in TOKENS},
    }
    merged, warnings, meta = ad.polish_single_shot_spec(
        spec, shot_id="S7",
        call_llm=lambda system, payload, label: _patch_from(
            payload, sfx={"S7": ["iron blade biting into packed loess"]},
        ),
    )
    assert warnings == [] and meta["polished"] is True
    assert merged["timeline"][0]["sfx"] == "iron blade biting into packed loess"
    assert "sfx" not in merged["timeline"][1]
    assert "id" not in merged and "duration_s" not in merged


# --- The one continuity verdict reports, never refuses ---------------------------


def test_the_board_under_test_is_accepted_so_the_warnings_below_are_only_warnings():
    verdict = engine.review_scene_board(_board(), _scene(), _context())
    assert verdict.refusals == [] and verdict.accepted


def test_a_silent_physical_action_without_any_window_sound_is_reported():
    verdict = engine.review_scene_board(_board(), _scene(), _context())
    reported = _codes(verdict, "MISSING_ACTION_FOLEY")
    assert [(w["shot_id"], w["cue"]) for w in reported] == [("S2", "slams"), ("S3", "draws")]
    # The still shot has nothing physical to hear and is not reported.
    assert not _codes(verdict, "MISSING_ACTION_FOLEY", "S1")
    assert verdict.accepted


def test_one_window_of_sound_is_enough_and_a_spoken_action_is_not_reported():
    verdict = engine.review_scene_board(_board(sound={"S2": ["iron blade biting into packed loess"]}),
                                        _scene(), _context())
    assert [w["shot_id"] for w in _codes(verdict, "MISSING_ACTION_FOLEY")] == ["S3"]
    # A shot that speaks is not asked for Foley: its track already carries the line.
    spoken = engine.review_scene_board(_board(with_line=True), _scene(with_line=True), _context())
    assert [w["shot_id"] for w in _codes(spoken, "MISSING_ACTION_FOLEY")] == ["S3"]


@pytest.mark.parametrize("depth", [
    "Tang and rebel soldiers wait behind their commanders.",
    "Cavalry wait far across the field.",
    "The army stands in silence.",
    "Rebel troops hold the far side.",
])
def test_an_army_named_without_its_scale_is_reported(depth):
    verdict = engine.review_scene_board(_board(depth={"S1": depth}), _scene(), _context())
    reported = _codes(verdict, "EPIC_SCALE_UNDERSTATED", "S1")
    assert len(reported) == 1 and verdict.accepted
    assert reported[0]["cue"] in depth.lower()


@pytest.mark.parametrize("depth", [
    "Thousands of soldiers in ordered ranks.",
    "Soldiers standing in closed ranks.",
    "A sea of soldiers behind the commanders.",
    "Soldiers stretching to the horizon.",
    "Massed soldiers on the far side.",
    "Soldiers stretching across the plain.",
    "Endless soldiers beyond counting.",
    "Dense soldiers packed shoulder to shoulder.",
])
def test_one_word_of_scale_is_enough(depth):
    verdict = engine.review_scene_board(_board(depth={"S1": depth}), _scene(), _context())
    assert _codes(verdict, "EPIC_SCALE_UNDERSTATED") == [] and verdict.accepted


def test_a_set_without_an_army_is_never_asked_for_its_scale():
    verdict = engine.review_scene_board(
        _board(depth={"S1": "A wooden counter with a brass lantern.", "S2": "A wooden counter.",
                      "S3": "Rain streaks the window glass."}),
        _scene(), _context(),
    )
    assert _codes(verdict, "EPIC_SCALE_UNDERSTATED") == []


def test_window_sound_and_world_reaction_are_in_the_one_english_prose_list():
    board = _board(sound={"S2": ["iron blade biting into packed loess"]}, world={"S2": ["the Tang ranks lock shields"]})
    fields = dict(engine.english_prose_fields(board))
    assert fields["shots[1].timeline[0].sfx"] == "iron blade biting into packed loess"
    assert fields["shots[1].timeline[0].world_reaction"] == "the Tang ranks lock shields"
    # A board written before the keys existed still has the fields, empty.
    bare = dict(engine.english_prose_fields(_board()))
    assert bare["shots[1].timeline[0].sfx"] == "" and bare["shots[1].timeline[0].world_reaction"] == ""


def test_the_warnings_travel_with_a_landing_and_the_window_sound_lands_with_the_shot():
    board = _board(sound={"S2": ["iron blade biting into packed loess"]}, world={"S2": ["the Tang ranks lock shields"]})
    rows, verdict = landing_rows(board, _scene(), _context())
    assert verdict.accepted
    assert rows[1]["timeline"][0]["sfx"] == "iron blade biting into packed loess"
    assert rows[1]["timeline"][0]["world_reaction"] == "the Tang ranks lock shields"
    codes = {w["code"] for w in verdict.warnings}
    assert {"EPIC_SCALE_UNDERSTATED", "MISSING_ACTION_FOLEY"} <= codes
