"""The film profile switch: one fact, read by every stage that judges or briefs a scene.

``StoryOutline.payload_json["pacing"]`` is the only ledger fact.  These tests pin
the four profiles, the historical values that still resolve onto them, and the
difference the profile makes at each stage that used to hard-code a drama's
numbers.
"""

from __future__ import annotations

import typing

import pytest

from shine.agents import acting_director as ad
from shine.agents import scene_director as sd
from shine.literary import drama, qa
from shine.materialprep.pacing import (
    FILM_PROFILE_IDS,
    FILM_PROFILES,
    LEGACY_PACING_ALIASES,
    PACING_PROFILES,
    PACING_WIRE_VALUES,
    normalize_pacing,
    pacing_instruction,
    pacing_label,
    resolve_film_profile,
)

pytestmark = pytest.mark.unit


def _line_scene(text: str) -> dict:
    return {"location": "钟表铺", "beats": [
        {"visible_action": "老周把怀表贴近耳朵。", "spoken_lines": [{"speaker": "老周", "text": text}]},
    ]}


def _static_pingpong_scene() -> dict:
    beats = [
        {"visible_action": "两人对视。", "characters": ["老周", "客人"],
         "spoken_lines": [{"speaker": "老周", "text": "你到底是谁？"}]},
        {"visible_action": "两人对视。", "characters": ["老周", "客人"],
         "spoken_lines": [{"speaker": "客人", "text": "我只是个客人。"}]},
        {"visible_action": "两人对视。", "characters": ["老周", "客人"],
         "spoken_lines": [{"speaker": "老周", "text": "你到底是谁？"}]},
    ]
    return {"location": "钟表铺", "beats": beats}


def test_the_four_profiles_resolve_and_history_maps_onto_them():
    assert FILM_PROFILE_IDS == ("narrative_drama", "art_house", "documentary", "commercial")
    for profile_id in FILM_PROFILE_IDS:
        spec = resolve_film_profile(profile_id)
        assert spec.id == profile_id
        assert spec is FILM_PROFILES[profile_id]
    # The historical three values keep working and mean what they always meant.
    assert resolve_film_profile("compact").id == "narrative_drama"
    assert resolve_film_profile("balanced").id == "narrative_drama"
    assert resolve_film_profile("relaxed").id == "art_house"
    # Nothing, an unknown value and a spec itself never raise.
    assert resolve_film_profile(None).id == "narrative_drama"
    assert resolve_film_profile("").id == "narrative_drama"
    assert resolve_film_profile("turbo").id == "narrative_drama"
    assert resolve_film_profile(FILM_PROFILES["commercial"]).id == "commercial"


def test_the_compatibility_exports_still_answer_through_the_one_table():
    assert set(PACING_PROFILES) == set(FILM_PROFILES)
    assert normalize_pacing("relaxed") == "art_house"
    assert normalize_pacing(None) == "narrative_drama"
    assert pacing_label("relaxed") == FILM_PROFILES["art_house"].label
    assert pacing_instruction("documentary") == FILM_PROFILES["documentary"].outline_instruction


def test_the_request_boundary_accepts_the_profiles_and_their_history_only():
    from shine.api_story import OutlineRequest

    annotation = OutlineRequest.model_fields["pacing"].annotation
    accepted: set[str] = set()
    for arg in typing.get_args(annotation):
        if typing.get_origin(arg) is typing.Literal:
            accepted |= {str(item) for item in typing.get_args(arg)}
    assert accepted == set(PACING_WIRE_VALUES)
    assert set(LEGACY_PACING_ALIASES) <= accepted

    # The copilot declares the same switch, so it can never offer a value the
    # request boundary refuses (or miss one it accepts).
    from shine.copilot.declarations import WRITE_ACTIONS

    action = next(row for row in WRITE_ACTIONS if row.action_id == "story_outline_generate")
    declared = next(spec for spec in action.params if spec.name == "pacing")
    assert set(declared.enum or ()) == set(PACING_WIRE_VALUES)


def test_the_default_profile_still_speaks_at_the_published_drama_pace():
    # The published numbers of the default profile are unchanged, so every
    # existing verdict and prompt keeps its arithmetic.
    assert drama.speech_rate_for_energy("erupt") == 4.6
    assert drama.speech_rate_for_energy("calm") == 3.5
    assert drama.speech_rate_for_energy(None) == 4.2
    assert round(drama.spoken_seconds("遗" * 24), 2) == 5.71
    assert drama.speech_pacing_guidance() == (
        "The server estimates speech by dividing the line's character count by the beat's rate: "
        "erupt/pressure at 4.6 chars/s, calm/aftermath/turn_pause at 3.5 chars/s, and other beats at "
        "4.2 chars/s. Each line takes at least 1.2s. "
    )


def test_the_line_window_is_the_profiles_not_a_hard_coded_drama_number():
    scene = _line_scene("遗" * 28)
    assert [item["code"] for item in drama.check_drama_scene(scene, film_profile="narrative_drama").refusals] == [
        "DRAMA_LINE_TOO_LONG"]
    # 28 characters at 4.0 chars/s is 7.0s: a documentary line of that length fits.
    assert drama.check_drama_scene(scene, film_profile="documentary").accepted
    # The same line is too long for a commercial's 5.0s window and for the slow
    # art-house pace (28 / 3.4 = 8.24s > 8.0s).
    assert [item["code"] for item in drama.check_drama_scene(scene, film_profile="commercial").refusals] == [
        "DRAMA_LINE_TOO_LONG"]
    assert [item["code"] for item in drama.check_drama_scene(scene, film_profile="art_house").refusals] == [
        "DRAMA_LINE_TOO_LONG"]


def test_the_beat_speech_ceiling_never_contradicts_the_profiles_line_window():
    # One verdict: a beat's speech ceiling is never tighter than the longest
    # line its profile allows, so a line that already passed DRAMA_LINE_TOO_LONG
    # cannot be killed by the beat gate on the very next check.
    assert drama.max_beat_speech_seconds("narrative_drama") == 8.5
    assert drama.max_beat_speech_seconds("documentary") == 9.0
    assert drama.max_beat_speech_seconds() == 8.5

    # 35 characters at 4.0 chars/s is 8.75s: inside a documentary's 9.0s line
    # window, so it must not be refused by the 8.5s beat gate either.
    narration = {"location": "钟表铺", "beats": [
        {"visible_action": "镜头停在摆满旧钟的货架上。",
         "spoken_lines": [{"speaker": "旁白", "text": "遗" * 35}]},
    ]}
    assert round(drama.beat_speech_seconds(narration["beats"][0], film_profile="documentary"), 2) == 8.75
    verdict = drama.check_drama_scene(narration, film_profile="documentary")
    assert "DRAMA_BEAT_SPEECH_TOO_LONG" not in {item["code"] for item in verdict.refusals}
    assert "DRAMA_LINE_TOO_LONG" not in {item["code"] for item in verdict.refusals}

    # Over 9.0s of speech in one beat is still refused, and the refusal carries
    # the same ceiling the gate read.
    overloaded = {"location": "钟表铺", "beats": [
        {"visible_action": "老周把怀表贴近耳朵。",
         "spoken_lines": [{"speaker": "老周", "text": "遗" * 20}, {"speaker": "老周", "text": "遗" * 20}]},
    ]}
    refused = drama.check_drama_scene(overloaded, film_profile="documentary")
    beat_refusals = [item for item in refused.refusals if item["code"] == "DRAMA_BEAT_SPEECH_TOO_LONG"]
    assert len(beat_refusals) == 1
    assert beat_refusals[0]["seconds"] == 10.0
    assert beat_refusals[0]["max_seconds"] == 9.0

    # The default profile's 8.5s boundary is unchanged: 8.57s of speech in one
    # beat is still too much, and the reported ceiling is still 8.5.
    drama_beat = {"location": "钟表铺", "beats": [
        {"visible_action": "两人隔着柜台争了起来。",
         "spoken_lines": [{"speaker": "老周", "text": "遗" * 9}] * 4},
    ]}
    drama_refused = drama.check_drama_scene(drama_beat, film_profile="narrative_drama")
    drama_beat_refusals = [
        item for item in drama_refused.refusals if item["code"] == "DRAMA_BEAT_SPEECH_TOO_LONG"
    ]
    assert len(drama_beat_refusals) == 1
    assert drama_beat_refusals[0]["max_seconds"] == 8.5


def test_the_bridge_pingpong_and_narration_switches_follow_the_profile():
    scene = _static_pingpong_scene()
    codes = {item["code"] for item in drama.check_drama_scene(scene, film_profile="narrative_drama").refusals}
    assert "DRAMA_STATIC_PINGPONG" in codes
    # An art-house scene may sit in stillness; the same board is not refused.
    assert drama.check_drama_scene(scene, film_profile="art_house").accepted

    unbridged = {"location": "码头", "beats": [
        {"visible_action": "雨落在甲板上。", "spoken_lines": [{"speaker": "老周", "text": "船开了。"}]},
    ]}
    assert "DRAMA_ENTRY_BRIDGE_MISSING" in {
        item["code"] for item in drama.check_drama_scene(
            unbridged, transition="time_jump", film_profile="narrative_drama").refusals}
    assert "DRAMA_ENTRY_BRIDGE_MISSING" not in {
        item["code"] for item in drama.check_drama_scene(
            unbridged, transition="time_jump", film_profile="documentary").refusals}


def test_the_narration_ceiling_of_a_low_narration_scene_is_the_profiles():
    # One narrator line of 8 characters against one dialogue line of 12: 40%.
    scene = {"location": "钟表铺", "beats": [
        {"visible_action": "老周推门进来。",
         "spoken_lines": [{"speaker": "旁白", "text": "遗" * 8}, {"speaker": "老周", "text": "遗" * 12}]},
    ]}
    refused = drama.check_drama_scene(scene, narration_level="low", film_profile="narrative_drama")
    assert "DRAMA_NARRATION_RATIO_EXCEEDED" in {item["code"] for item in refused.refusals}
    allowed = drama.check_drama_scene(scene, narration_level="low", film_profile="art_house")
    assert "DRAMA_NARRATION_RATIO_EXCEEDED" not in {item["code"] for item in allowed.refusals}


def test_the_secret_marker_check_is_switched_by_the_profile():
    text = "其实是他把怀表藏了起来。"
    payload = {"text": text, "characters": ["老周"], "continuity_out": "老周离开柜台。"}
    section = {"section_id": "s1"}
    report = qa.check_scene_script(
        payload, unit_id="scene:v1:s1", section=section, source_text=text,
        secret_statements=("其实是他把怀表藏了起来。",), film_profile="narrative_drama")
    assert "SCENE_SECRET_LEAK_RISK" in {check.code for check in report.checks}
    documentary = qa.check_scene_script(
        payload, unit_id="scene:v1:s1", section=section, source_text=text,
        secret_statements=("其实是他把怀表藏了起来。",), film_profile="documentary")
    assert "SCENE_SECRET_LEAK_RISK" not in {check.code for check in documentary.checks}


def test_the_scene_verdict_reads_the_profile_the_verified_context_carries():
    scene = {"location": "钟表铺", "beats": [
        {"visible_action": "老周把怀表贴近耳朵。", "characters": ["老周"],
         "spoken_lines": [{"speaker": "老周", "text": "遗" * 28}]},
    ]}
    context = {"production_context": {
        "characters": [{"name": "老周"}], "locations": [{"name": "钟表铺"}],
        "scene_slot": {}, "film_profile": "documentary"}}
    assert drama.scene_verdict(scene, context).accepted
    # The same scene without a profile in the context is judged as a drama.
    plain = {"production_context": {"characters": [{"name": "老周"}],
                                    "locations": [{"name": "钟表铺"}], "scene_slot": {}}}
    assert [item["code"] for item in drama.scene_verdict(scene, plain).refusals] == ["DRAMA_LINE_TOO_LONG"]


def test_the_narrative_policy_falls_back_to_the_profile_when_the_style_says_nothing():
    from shine.agents.film import _effective_narrative_policy

    assert _effective_narrative_policy(None) == ("low", 60)
    assert _effective_narrative_policy(None, "art_house") == ("low", 30)
    assert _effective_narrative_policy(None, "documentary") == ("high", 20)
    assert _effective_narrative_policy(None, "commercial") == ("high", 20)
    # An explicit frozen style value is never rewritten by the profile.
    assert _effective_narrative_policy(
        {"narration_level": "none", "dialogue_ratio_percent": 0}, "documentary") == ("none", 0)
    assert _effective_narrative_policy(
        {"narration_level": "high", "dialogue_ratio_percent": 75}, "art_house") == ("high", 75)


def test_the_scene_director_is_told_the_rhythm_of_the_profile():
    common = dict(max_shot_seconds=10.0, continuity_predecessor=False, translation_supplied=True,
                  narration_allowed=True, scene_budget_seconds=60.0)
    whole_episode = {"episode_index": 1, "scene_index": 1, "scene_count": 1, "prior_shot_count": 0}
    drama_prompt = sd.scene_director_prompt(**common, episode_progress=whole_episode)
    assert "SHORT-DRAMA RHYTHM" in drama_prompt
    assert "4.2 chars/s" in drama_prompt

    documentary_prompt = sd.scene_director_prompt(
        **common, episode_progress=whole_episode, film_profile="documentary")
    assert "DOCUMENTARY RHYTHM" in documentary_prompt
    assert "SHORT-DRAMA RHYTHM" not in documentary_prompt
    assert "4 chars/s" in documentary_prompt

    commercial_prompt = sd.scene_director_prompt(
        **common, episode_progress=whole_episode, film_profile="commercial")
    assert "COMMERCIAL RHYTHM" in commercial_prompt
    assert "5 chars/s" in commercial_prompt

    # A drama scene inside a multi-scene episode still gets the contrast text.
    several = {"episode_index": 1, "scene_index": 2, "scene_count": 3, "prior_shot_count": 4}
    assert "SHORT-DRAMA CONTRAST" in sd.scene_director_prompt(**common, episode_progress=several)


def _close_up_shot(duration_s: float = 7.0) -> dict:
    return {
        "id": "S1", "duration_s": duration_s, "beat_ids": ["B1"],
        "transition_motivation": "match_on_action",
        "camera": {"shot_size": "CU"},
        "dialogue": [{"speaker_id": "老周", "text": "你来了。", "start_s": 0.2, "end_s": 2.2}],
        "timeline": [],
    }


def test_the_pre_speech_pause_scales_with_the_profile_inside_the_same_safety_bounds():
    shot = _close_up_shot()
    drama_plan = ad.compute_pre_speech_budget(shot, ["turn_pause"])
    assert drama_plan.target_pause_s == 1.0
    assert drama_plan.applied_pause_s == 1.0

    art_house = ad.compute_pre_speech_budget(shot, ["turn_pause"], film_profile="art_house")
    assert art_house.target_pause_s == 1.5
    assert art_house.applied_pause_s == pytest.approx(1.5)
    assert art_house.adjusted_dialogue[0]["end_s"] <= shot["duration_s"] - ad._SHOT_END_TAIL_S + 1e-6

    commercial = ad.compute_pre_speech_budget(shot, ["turn_pause"], film_profile="commercial")
    assert commercial.target_pause_s == 0.6
    assert commercial.applied_pause_s == pytest.approx(0.6)

    # A profile never buys a pause the shot cannot hold: a tight window still
    # stops at the safety tail and the pre-speech floor stays the same.
    tight = dict(_close_up_shot(duration_s=3.2))
    tight["dialogue"] = [{"speaker_id": "老周", "text": "你来了。", "start_s": 0.2, "end_s": 2.4}]
    tight_plan = ad.compute_pre_speech_budget(tight, ["turn_pause"], film_profile="art_house")
    assert tight_plan.adjusted_dialogue[0]["end_s"] <= 3.2 - ad._SHOT_END_TAIL_S + 1e-6
    assert tight_plan.applied_pause_s >= ad._MIN_PRE_SPEECH_WINDOW_S - 1e-6
