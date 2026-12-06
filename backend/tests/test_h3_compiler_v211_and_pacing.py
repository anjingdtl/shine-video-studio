"""Regression coverage for source-beat pacing and compiler 2.11.0."""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

from shine.agents.acting_director import acting_director_system_prompt, stage_b2_performance_system_prompt
from shine.agents.continuity_engine import FASTEST_SPEECH_RATIO, review_scene_board, scene_beats
from shine.agents.scene_director import populate_shot_dialogue
from shine.foundation.h3_audio import sanitize_positive_performance_text
from shine.h3.compiler import (
    LEGACY_ACTING_V211_COMPILER_VERSION,
    LEGACY_CAMERA_WORLD_V210_COMPILER_VERSION,
)
from shine.h3.rulebook import recompile_for_provenance
from shine.literary.drama import beat_speech_seconds, check_drama_scene, speech_rate_for_energy, spoken_seconds
from shine.schemas import DialogueLine, TemporalBeat
from tests.test_h3_compiler_v29_immersion import STYLE, _compile, replay_cases
from tests.test_unified_world_camera_v210 import _rulebook_violations, scene_front, subject_an, subject_li

pytestmark = pytest.mark.unit

# Captured from git 9e884f6 with its released compiler, before the version bump.
_V210_PROMPT_HASHES = {
    "silent_vanguard_slam": "2519465c077e605719245c608fa63c3571468f2630c72ed35149de770819054f",
    "silent_pullback_last_frame": "bb9810b40325809dd6f8078ba69b4f3326b4470464a243a40ebb130ece1c234c",
    "dialogue_oath_music_low": "405b73bbe26210b2dd8c34637ba04a0366fcb0aa80898e3ad0f30441c4138a42",
    "dialogue_last_frame_internal_cut": "a8e3a579bc4cc82e406bf79326e208eb6dd8a24e3aceb87c56b9cf4edcbc3d2a",
    "silent_crane_establishing_cut": "ccee2644d4bf97a8082a96fd31e1d2d5b8f4422b31a3d6c1d404a01c3e3f736c",
    "narrated_keyframe": "8948cb0e1541b0a902f512594685515707a9f8a41b9afc534a659ca6537e1d16",
    "audio_reference_continuity": "426c9132fc43315156bd3bfccdb84c146d2a76e54a5c2f0f551c5ec5e18b7a03",
    "chinese_facts_scoped_dialogue": "f8b85d2c09dcb9f750da4daffc8b91744c55cd177a47e84859b8ee6aac102f0c",
    "silent_no_sound_no_timeline": "2d48b9ebabafe860998b480099132ec1578107368531bd3c1e23b1bdc916e850",
    "silent_style_priming": "a5f1467cb389a5dd6b72c192c2c1638a72f239409659de65aa4de747890ebd14",
    "silent_chinese_style": "48d16ae3d45b74f3dd8b1334376a23abcfe1f7f89aa07bde364154f76149723a",
}


@pytest.mark.parametrize("name, expected_sha256", _V210_PROMPT_HASHES.items())
def test_v210_replays_the_released_prompt_bytes(name, expected_sha256):
    case = replay_cases()[name]
    version = LEGACY_CAMERA_WORLD_V210_COMPILER_VERSION
    compiled = _compile(case, version)
    assert compiled.compiler_version == version
    assert compiled.prompt_sha256 == expected_sha256
    replay, variant = recompile_for_provenance(SimpleNamespace(
        compiler_version=version, shot_spec=case["spec"], style_snapshot=case.get("style", STYLE),
        reference_manifest=case["manifest"], generation_mode=case["mode"], project_language="Chinese",
        compiled_prompt=compiled.prompt, prompt_sha256=expected_sha256, compiled_prompt_sections=compiled.sections,
    ))
    assert variant is None
    assert replay.prompt.encode("utf-8") == compiled.prompt.encode("utf-8")


@pytest.mark.parametrize(
    "energy, rate",
    [("erupt", 4.6), ("pressure", 4.6), ("calm", 3.5), ("aftermath", 3.5), ("turn_pause", 3.5),
     ("probe", 4.2), (None, 4.2), ("unknown", 4.2)],
)
def test_speech_rate_follows_source_energy_with_legacy_fallback(energy, rate):
    assert speech_rate_for_energy(energy) == rate
    assert spoken_seconds("好" * 23, beat_energy=energy) == pytest.approx(23 / rate)
    assert spoken_seconds("好", beat_energy=energy) == 1.2


def _beat(speaker, text, *, energy="probe"):
    return {
        "visible_action": "林晚抬起手，陈默把怀表放在柜台上。",
        "characters": ["林晚", "陈默"],
        "spoken_lines": [{"speaker": speaker, "text": text}] if speaker else [],
        "beat_energy": energy,
    }


def _shot(index, speaker, duration, *, setup="single_focus"):
    return {
        "id": f"S{index}", "beat_ids": [f"B{index}"], "duration_s": duration, "location": "钟表铺",
        "camera": {"camera_setup": setup, "focus_subject": speaker, "scene_angle": "front"},
        "blocking": {"placements": [{"character": name} for name in ([speaker] if speaker else ["林晚", "陈默"])]},
        "transition_motivation": "establishing_reset",
    }


def _schedule(shot, beats_by_id):
    shot["dialogue"], shot["duration_s"], shot["internal_cuts"] = populate_shot_dialogue(
        shot, beats_by_id, max_shot_seconds=shot["duration_s"],
    )


def test_29_character_erupt_line_uses_the_same_pace_at_all_three_stages():
    text = "当年你把所有真相藏进这块表现在你还想让我装作什么都没有发生"
    assert len(text) == 29
    beat = _beat("林晚", text, energy="erupt")
    scene = {"location": "钟表铺", "beats": [beat]}
    pace = beat_speech_seconds(beat)
    assert pace == pytest.approx(29 / 4.6)
    assert check_drama_scene(scene).accepted

    shot = _shot(1, "林晚", 5.6)
    _schedule(shot, {b["id"]: b for b in scene_beats(scene)})
    (line,) = shot["dialogue"]
    assert set(line) == {"speaker_id", "text", "start_s", "end_s"}
    duration = line["end_s"] - line["start_s"]
    assert pace * FASTEST_SPEECH_RATIO <= duration < spoken_seconds(text) * FASTEST_SPEECH_RATIO
    assert review_scene_board({"shots": [shot]}, scene, {}, stage="skeleton").accepted

    beat["beat_energy"] = "calm"
    literary = check_drama_scene(scene)
    line_refusal = next(r for r in literary.refusals if r["code"] == "DRAMA_LINE_TOO_LONG")
    assert line_refusal["max_characters"] == 22
    assert line_refusal["seconds"] == round(29 / 3.5, 2)
    landing = review_scene_board({"shots": [shot]}, scene, {}, stage="skeleton")
    assert any(r["code"] == "DIALOGUE_TOO_FAST_TO_SPEAK" for r in landing.refusals)


def test_each_line_keeps_its_own_energy_even_across_an_internal_cut():
    text = "你摸摸表盖就知道这些年发生了什么"
    scene = {"location": "钟表铺", "beats": [_beat("林晚", text, energy=e) for e in ("pressure", "turn_pause")]}
    shot = _shot(1, "林晚", 12.0)
    shot["internal_cuts"] = [{"beat_ids": ["B2"], "start_s": 6.0}]
    _schedule(shot, {b["id"]: b for b in scene_beats(scene)})
    for line, energy in zip(shot["dialogue"], ("pressure", "turn_pause"), strict=True):
        assert line["end_s"] - line["start_s"] == pytest.approx(
            round(spoken_seconds(text, beat_energy=energy) + 0.12, 2),
        )
    assert review_scene_board({"shots": [shot]}, scene, {}, stage="skeleton").accepted


@pytest.mark.parametrize(
    "speakers, durations, climax_setup, climax_energy, expected_angle_refusal",
    [
        (("林晚", "陈默", "林晚", "陈默", "林晚"), (4, 4, 4, 4, 12), "single_focus", "erupt", True),
        (("林晚", None, "林晚"), (4, 4, 8), "single_focus", "erupt", False),
        (("林晚", None, "林晚"), (4, 4, 7.99), "single_focus", "erupt", True),
        (("林晚", None, "林晚"), (4, 4, 8), "reverse_focus", "erupt", True),
        (("林晚", None, "林晚"), (4, 4, 8), "single_focus", "pressure", True),
        # Isolate the 75% angle verdict: the two short shots still fail their duration gate.
        (("陈默", None, "林晚"), (2, 2, 12), "single_focus", "erupt", False),
        (("陈默", None, "林晚"), (2, 2, 11.99), "single_focus", "erupt", True),
        (("林晚", "陈默", "林晚"), (2, 2, 12), "single_focus", "erupt", True),
    ],
)
def test_climax_exemption_is_local_to_reverse_angle_verdict(
    speakers, durations, climax_setup, climax_energy, expected_angle_refusal,
):
    beats = [_beat(speaker, "等一下", energy="probe") for speaker in speakers]
    beats[-1]["beat_energy"] = climax_energy
    scene = {"location": "钟表铺", "beats": beats}
    beat_table = {b["id"]: b for b in scene_beats(scene)}
    shots = [
        _shot(i, speaker, duration)
        for i, (speaker, duration) in enumerate(zip(speakers, durations, strict=True), 1)
    ]
    shots[-1]["camera"]["camera_setup"] = climax_setup
    for shot in shots:
        _schedule(shot, beat_table)
    verdict = review_scene_board({"shots": shots}, scene, {}, stage="skeleton")
    angles = [w for w in verdict.warnings if w["code"] == "MISSING_REVERSE_ANGLE_COVERAGE"]
    assert bool(angles) is expected_angle_refusal
    assert all(w["detail"] == "single_scene_angle_only" for w in angles)


@pytest.mark.parametrize("prompt", [acting_director_system_prompt(), stage_b2_performance_system_prompt()])
def test_both_performance_paths_share_positive_window_direction(prompt):
    assert "initially dry-eyed, smooth brow, relaxed jaw, steady breath" in prompt
    assert "each facial change during speech to the exact start_s and end_s of its specific indexed line" in prompt
    assert "turn_pause" in prompt and "pauses with lips pressed closed" in prompt
    assert not re.search(r"\b(?:never|not yet|do not|without pausing|in one breath)\b", prompt, re.I)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("{{C1}} holds gaze steady without pausing; lips stay closed, do not speak again.",
         "{{C1}} holds gaze steady; lips stay closed."),
        ("Never speak. Lips stay closed. Don't say anything. Eyelids drop.", "Lips stay closed. Eyelids drop."),
        ("say it in one breath; don’t move; not yet speaking", ""),
        ("Lips press closed, and never speak.", "Lips press closed."),
        ("{{C1}} takes in one breath of cold air, pauses with lips pressed closed.",
         "{{C1}} takes in one breath of cold air, pauses with lips pressed closed."),
        ("The bell speaks for the hour as the wind whistles and her chin lifts.",
         "The bell speaks for the hour as the wind whistles and her chin lifts."),
    ],
)
def test_positive_cleaner_preserves_physical_actions(text, expected):
    assert sanitize_positive_performance_text(text) == expected


def test_v211_cleans_only_performance_and_keeps_spoken_tag_and_reference_contracts():
    case = replay_cases()["dialogue_oath_music_low"]
    spec = case["spec"].model_copy(update={
        "dialogue": [DialogueLine(speaker_id="李嗣业", text="Never speak again.", start_s=1.0, end_s=3.5,
                                  delivery={"volume": "soft", "pace": "measured"})],
        "timeline": [
            TemporalBeat(start_s=0, end_s=1, action="{{C1}} holds gaze steady without pausing",
                         expression="lips stay closed; do not speak again"),
            TemporalBeat(start_s=1, end_s=3.5, action="say it in one breath", expression="never speak",
                         camera="The camera holds steady."),
            TemporalBeat(start_s=3.5, end_s=4.5, action="never speak", expression="don't say anything"),
        ],
    })
    case = {**case, "spec": spec, "manifest": [subject_li(), subject_an(), scene_front("<Picture 3>")]}
    legacy = _compile(case, LEGACY_CAMERA_WORLD_V210_COMPILER_VERSION)
    current = _compile(case, LEGACY_ACTING_V211_COMPILER_VERSION)
    assert "without pausing" in legacy.prompt and "say it in one breath" in legacy.prompt
    assert "At the end of the line, the speaker's lips close." not in legacy.prompt
    detail = current.sections["detailed_description"]
    assert "holds gaze steady; lips stay closed." in detail
    assert "From 1.0s to 3.5s, The camera holds steady." in detail
    assert "From 3.5s to 4.5s" not in detail
    assert "without pausing" not in detail and "do not speak again" not in detail and "in one breath" not in detail
    tagged = "<d>[Chinese] Never speak again.</d>"
    assert f"in a soft, measured voice, speaks: {tagged}" in detail
    assert f"{tagged} while the silent performer keeps mouth firmly closed" in detail
    assert "At the end of the line, the speaker's lips close." in detail
    assert "keep that exact reference appearance, face, hairstyle and outfit throughout" in current.prompt
    assert current.sections["non_diegetic_music"] == "N/A"
    assert _rulebook_violations(current, spec, case["manifest"]) == []
