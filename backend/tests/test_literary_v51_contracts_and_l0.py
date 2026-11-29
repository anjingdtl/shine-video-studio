"""V5.1 literary contracts, 4 new L0 refusal gates, registry sync, prompts, and batch planner."""

from __future__ import annotations

import pytest

from shine.agents.crew_prompts import (
    crew_prompt,
    drama_local_repair_prompt,
    script_supervisor_annotation_prompt,
)
from shine.agents.crew_salvage import parse_with_salvage
from shine.agents.execution import SAFE_REJECTIONS, rejection_reason
from shine.agents.film_contracts import (
    BeatAnnotationPatch,
    DramaBeat,
    DramaLocalRepairPatch,
    DramaSceneScript,
    SceneSlot,
    SeriesArchitecture,
)
from shine.director.streamline import _REFUSAL_LABELS, _rejection_reason_label
from shine.literary import drama, qa

pytestmark = pytest.mark.unit


NEW_V51_CODES = (
    "DRAMA_UNFILMABLE_ON_SCREEN_TEXT",
    "DRAMA_STATIC_PINGPONG",
    "DRAMA_STAGING_ISOLATION_CONFLICT",
    "DRAMA_PUBLIC_REVEAL_NO_REACTION",
)


def test_v51_contracts_keep_schema_10_backward_compatibility_and_salvage():
    legacy_arch = SeriesArchitecture.model_validate({
        "locations": [{"name": "兰若寺大殿"}],
        "episodes": [{"episode_id": "ep-01"}],
        "scene_slots": [{
            "production_section_id": "sec-01",
            "location": "兰若寺大殿",
            "transition_from_prev": "episode_open",
        }],
    })
    assert legacy_arch.schema_version == "1.0"
    assert legacy_arch.scene_slots[0].expected_exit_state == ""

    extended_slot = SceneSlot.model_validate({
        "production_section_id": "sec-02",
        "location": "兰若寺厢房",
        "transition_from_prev": "location_switch",
        "expected_exit_state": "宁采臣把金元宝拾回袖中，油灯熄灭，窗外黑影掠过。",
    })
    assert "金元宝" in extended_slot.expected_exit_state

    legacy_script = DramaSceneScript.model_validate({
        "location": "兰若寺大殿",
        "beats": [{"visible_action": "宁采臣推开破旧木门走进大殿。", "characters": ["宁采臣"]}],
    })
    assert legacy_script.schema_version == "1.0"
    beat = legacy_script.beats[0]
    assert beat.staging_isolation == "shared_space"
    assert beat.reveal_visibility == "none"
    assert beat.prop_anchors == {}

    salvaged_beat, notes = parse_with_salvage(
        {
            "beat_type": "reveal",
            "visible_action": "小倩在廊柱阴影下抬起苍白左手。",
            "characters": ["小倩"],
            "staging_isolation": "Separate Subzone",
            "reveal_visibility": "Audience Only",
            "prop_anchors": {"金元宝": "门外石阶地面", "  ": "忽略"},
        },
        DramaBeat,
    )
    assert salvaged_beat.staging_isolation == "separate_subzone"
    assert salvaged_beat.reveal_visibility == "audience_only"
    assert salvaged_beat.prop_anchors == {"金元宝": "门外石阶地面"}
    assert notes

    patch = BeatAnnotationPatch.model_validate({
        "annotations": [{
            "beat_index": 0,
            "staging_isolation": "separate_subzone",
            "reveal_visibility": "audience_only",
            "prop_anchors": {"金元宝": "门外石阶地面"},
        }],
    })
    assert patch.annotations[0].beat_index == 0

    repair_patch = DramaLocalRepairPatch.model_validate({
        "patches": [{
            "start_index": 1,
            "end_index": 2,
            "replacement_beats": [{"visible_action": "宁采臣后退半步。", "characters": ["宁采臣"]}],
        }],
    })
    assert repair_patch.patches[0].start_index == 1


def test_l0_refuses_unfilmable_on_screen_text_in_visible_action():
    bad = {
        "location": "兰若寺大殿",
        "beats": [
            {
                "visible_action": "黑雾散去，空中浮现出“人鬼殊途”四个毛笔字，书页上写着宁采情缘。",
                "characters": ["宁采臣"],
                "spoken_lines": [{"speaker": "旁白", "text": "夜色沉入荒寺。"}],
            },
        ],
    }
    verdict = drama.check_drama_scene(bad, cast=("宁采臣",), locations=("兰若寺大殿",))
    assert verdict.first_code() == "DRAMA_UNFILMABLE_ON_SCREEN_TEXT"

    # Spoken narration mentioning words does NOT trigger the visible_action gate.
    clean = {
        "location": "兰若寺大殿",
        "beats": [
            {
                "visible_action": "宁采臣推开木门，提着灯笼照亮布满蛛网的神案。",
                "characters": ["宁采臣"],
                "spoken_lines": [
                    {"speaker": "旁白", "text": "夜色沉入荒寺。"},
                    {"speaker": "宁采臣", "text": "这古刹荒废已久，今夜我只能先在此处暂且栖身。"},
                ],
            },
        ],
    }
    assert drama.check_drama_scene(clean, cast=("宁采臣",), locations=("兰若寺大殿",)).accepted


def test_l0_refuses_three_beat_static_pingpong_and_accepts_blocked_exchange():
    pingpong = {
        "location": "兰若寺门口",
        "beats": [
            {
                "visible_action": "宁采臣站在门口看着赤霞。",
                "characters": ["宁采臣", "燕赤霞"],
                "spoken_lines": [{"speaker": "宁采臣", "text": "敢问借宿？"}],
            },
            {
                "visible_action": "燕赤霞站在门槛旁冷眼看着宁采臣。",
                "characters": ["宁采臣", "燕赤霞"],
                "spoken_lines": [{"speaker": "燕赤霞", "text": "此处不留客。"}],
            },
            {
                "visible_action": "宁采臣依然立在门前望着他。",
                "characters": ["宁采臣", "燕赤霞"],
                "spoken_lines": [{"speaker": "宁采臣", "text": "天已黑透了。"}],
            },
        ],
    }
    refused = drama.check_drama_scene(
        pingpong,
        cast=("宁采臣", "燕赤霞"),
        locations=("兰若寺门口",),
        dialogue_ratio_percent=60,
    )
    assert "DRAMA_STATIC_PINGPONG" in [r["code"] for r in refused.refusals]
    hit = next(r for r in refused.refusals if r["code"] == "DRAMA_STATIC_PINGPONG")
    assert hit["beats"] == [0, 1, 2]
    assert hit["run_length"] == 3

    # Compacted exchange with physical blocking and threshold crossing passes cleanly.
    blocked = {
        "location": "兰若寺门口",
        "beats": [
            {
                "beat_type": "dialogue_exchange",
                "visible_action": "宁采臣迈上石阶抱拳行礼，燕赤霞侧身推开半扇破门。",
                "characters": ["宁采臣", "燕赤霞"],
                "spoken_lines": [
                    {"speaker": "宁采臣", "text": "大雨封山，敢问兄台可否借宿一宵？"},
                    {"speaker": "燕赤霞", "text": "荒寺凶险，只留今夜不留明朝。"},
                ],
            },
            {
                "beat_type": "action",
                "visible_action": "燕赤霞丢下一块旧木牌后转身入内，宁采臣弯腰拾起。",
                "characters": ["宁采臣", "燕赤霞"],
                "spoken_lines": [{"speaker": "宁采臣", "text": "多谢兄台通融，在下绝不乱闯。"}],
            },
        ],
    }
    assert drama.check_drama_scene(
        blocked,
        cast=("宁采臣", "燕赤霞"),
        locations=("兰若寺门口",),
        dialogue_ratio_percent=60,
    ).accepted


def test_l0_refuses_staging_isolation_conflict_and_allows_properly_isolated_beats():
    # Open window conspiracy with outsider or open sightline under separate_subzone fails.
    open_window_breach = {
        "location": "兰若寺厢房",
        "beats": [
            {
                "beat_type": "dialogue_exchange",
                "staging_isolation": "separate_subzone",
                "visible_action": "姥姥与小倩在敞开的大窗前低语密谋，窗外宁采臣正看着她们。",
                "characters": ["姥姥", "小倩"],
                "spoken_lines": [{"speaker": "姥姥", "text": "今晚务必把那书生的元神取回来。"}],
            },
        ],
    }
    verdict = drama.check_drama_scene(
        open_window_breach,
        cast=("姥姥", "小倩", "宁采臣"),
        locations=("兰若寺厢房",),
    )
    assert verdict.first_code() == "DRAMA_STAGING_ISOLATION_CONFLICT"

    # Audience-only reveal exposed face-to-face fails.
    audience_breach = {
        "location": "兰若寺厢房",
        "beats": [
            {
                "beat_type": "reveal",
                "reveal_visibility": "audience_only",
                "visible_action": "小倩把发青的白骨手举到宁采臣眼前递给他。",
                "characters": ["小倩", "宁采臣"],
                "spoken_lines": [],
            },
        ],
    }
    verdict_aud = drama.check_drama_scene(
        audience_breach,
        cast=("小倩", "宁采臣"),
        locations=("兰若寺厢房",),
    )
    assert verdict_aud.first_code() == "DRAMA_STAGING_ISOLATION_CONFLICT"

    # Properly isolated separate_subzone + concealed audience_only reveal pass.
    valid = {
        "location": "兰若寺厢房",
        "beats": [
            {
                "beat_type": "dialogue_exchange",
                "staging_isolation": "separate_subzone",
                "visible_action": "紧闭的偏殿内，姥姥压低嗓音指使小倩，烛影摇曳。",
                "characters": ["姥姥", "小倩"],
                "spoken_lines": [{"speaker": "姥姥", "text": "子时一到，引他踏入偏殿。"}],
            },
            {
                "beat_type": "reveal",
                "reveal_visibility": "audience_only",
                "visible_action": "宁采臣背对桌案添灯油未察觉，小倩袖下指尖骤然褪成森白骨节。",
                "characters": ["小倩", "宁采臣"],
                "spoken_lines": [],
            },
        ],
    }
    assert drama.check_drama_scene(
        valid,
        cast=("姥姥", "小倩", "宁采臣"),
        locations=("兰若寺厢房",),
        dialogue_ratio_percent=0,
    ).accepted


def test_l0_refuses_public_reveal_without_witness_reaction():
    no_reaction = {
        "location": "兰若寺厢房",
        "beats": [
            {
                "beat_type": "reveal",
                "reveal_visibility": "public",
                "visible_action": "小倩抬起右臂，露出森白白骨手递向宁采臣。",
                "characters": ["小倩", "宁采臣"],
                "spoken_lines": [],
            },
            {
                "beat_type": "dialogue_exchange",
                "visible_action": "宁采臣平静地拿起桌上的茶杯。",
                "characters": ["宁采臣", "小倩"],
                "spoken_lines": [{"speaker": "宁采臣", "text": "夜深了，姑娘早些歇息吧。"}],
            },
        ],
    }
    verdict = drama.check_drama_scene(
        no_reaction,
        cast=("小倩", "宁采臣"),
        locations=("兰若寺厢房",),
        dialogue_ratio_percent=0,
    )
    assert verdict.first_code() == "DRAMA_PUBLIC_REVEAL_NO_REACTION"

    with_next_reaction = {
        **no_reaction,
        "beats": [
            no_reaction["beats"][0],
            {
                "beat_type": "reaction",
                "visible_action": "宁采臣瞳孔骤缩，失手打翻油灯踉跄后退撞翻木凳。",
                "characters": ["宁采臣", "小倩"],
                "spoken_lines": [{"speaker": "宁采臣", "text": "你的手……怎么会是白骨！"}],
            },
        ],
    }
    assert drama.check_drama_scene(
        with_next_reaction,
        cast=("小倩", "宁采臣"),
        locations=("兰若寺厢房",),
        dialogue_ratio_percent=0,
    ).accepted


def test_new_refusal_codes_synced_across_all_three_registries():
    for code in NEW_V51_CODES:
        assert code in SAFE_REJECTIONS
        assert rejection_reason(ValueError(code)) == code
        assert code in _REFUSAL_LABELS and _REFUSAL_LABELS[code]
        label = _rejection_reason_label({"code": code})
        assert code in label and label != code


def test_v51_prompts_and_blind_viewer_include_new_constraints():
    arch = crew_prompt("scriptwriter", tool="series_architecture")
    assert "expected_exit_state" in arch
    assert "In Medias Res" in arch

    writer = crew_prompt("scriptwriter", tool="drama_scene")
    assert "staging_isolation" in writer
    assert "reveal_visibility" in writer
    assert "prop_anchors" in writer
    assert "anti-pingpong" in writer
    assert "previous_scene_expected_exit_state" in writer

    sup = script_supervisor_annotation_prompt()
    assert "BeatAnnotationPatch" in sup
    assert "separate_subzone" in sup
    assert "audience_only" in sup

    repair = drama_local_repair_prompt()
    assert "DramaLocalRepairPatch" in repair

    for code in (
        "VIEWER_PREMISE_UNCLEAR",
        "VIEWER_CAUSAL_JUMP",
        "VIEWER_DIALOGUE_FRAGMENTED",
        "HOOK_SPOILER_OR_ABSTRACT",
        "STAGING_PRIVACY_VIOLATION",
        "DIALOGUE_STATIC_PINGPONG",
    ):
        assert code in qa.BLIND_VIEWER_FINDING_CODES
        assert code in qa.BLIND_VIEWER_SYSTEM_PROMPT


def test_plan_episode_drama_batches_splits_concurrent_and_continuous_waves():
    slots = [
        {
            "production_section_id": "s1",
            "transition_from_prev": "episode_open",
            "expected_exit_state": "宁采臣留在偏殿桌旁，金元宝落在门外石阶地面。",
        },
        {
            "production_section_id": "s2",
            "transition_from_prev": "location_switch",
            "expected_exit_state": "姥姥命小倩子时前往东厢房。",
        },
        {
            "production_section_id": "s3",
            "transition_from_prev": "continuous_time",
            "expected_exit_state": "小倩推门进入东厢房。",
        },
        {
            "production_section_id": "s4",
            "transition_from_prev": "same_day_later",
            "expected_exit_state": "",
        },
        {
            "production_section_id": "s5",
            "transition_from_prev": "time_jump",
            "expected_exit_state": "天明。",
        },
    ]
    waves = drama.plan_episode_drama_batches(slots, ["s1", "s2", "s3", "s4", "s5"])
    # s1, s2, s4 all have non-continuous transitions and non-empty predecessor expected_exit_state -> Wave 0.
    # s3 is continuous_time after s2 (Wave 0) -> Wave 1.
    # s5 follows s4 whose expected_exit_state is empty -> Wave 1.
    assert waves == [["s1", "s2", "s4"], ["s3", "s5"]]
