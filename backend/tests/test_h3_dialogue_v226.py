"""The 2.26 candidate is a projection of a frozen line, never a new source of speech."""

from __future__ import annotations

import hashlib
import json

import pytest

from shine.director.contracts import retime_shot_spec_for_hold
from shine.foundation.h3_audio import read_h3_dialogue, visual_h3_timeline
from shine.h3.compiler import (
    COMPILER_VERSION,
    DIALOGUE_V226_COMPILER_VERSION,
    KNOWN_COMPILER_VERSIONS,
    SKILL_SHA256,
    H3PromptCompiler,
    PromptCompilationError,
)
from shine.h3.rulebook import PACK_ID, H3RulebookRegistry, builtin_manifest, digest, recompile_for_provenance
from shine.h3.spec_review import review_h3_prompt
from shine.manual4.h3.spec_review import review_h3_prompt as review_manual
from shine.models import Job, RulePack, Shot
from shine.schemas import DialogueLine, FrameRole, GenerationMode, ReferenceUse, RenderRequest, ShotSpec, StyleBible
from tests.conftest import create_job, create_project, create_referenced_shot, freeze_style
from tests.test_h3_compiler import item
from tests.test_h3_compiler_v29_immersion import _compile, replay_cases

pytestmark = pytest.mark.unit

V = DIALOGUE_V226_COMPILER_VERSION
STYLE = StyleBible(
    photography_language="Natural observational cinema.",
    shot_blocking="Follow the performers.",
    color_palette="Neutral whites, denim and linen.",
    lighting_tone="Soft window light.",
    lens_texture="A clean cinema lens.",
    editing_rhythm="Respect the staged cuts.",
    sound_performance="Intimate, conversational speech.",
)
REFS = [
    item("<Subject 1>", ReferenceUse.SUBJECT, entity_id="Lin", role="character"),
    item("<Subject 2>", ReferenceUse.SUBJECT, asset_id="ref-2", entity_id="Lu", role="character"),
]
LINE = dict(speaker_id="Lin", text="我一定会回来。", start_s=1.0, end_s=5.0)
CUT = dict(start_s=3.0, visual_description="Reverse angle on the listener.", characters=["Lu"])


def shot(*, lines=None, cuts=None, **updates):
    return ShotSpec.model_validate({
        "story_beat": "Two friends wait in a room near a window.",
        "characters": ["Lin", "Lu"], "duration_target_s": 6.0, "style_version_id": "t",
        "dialogue": lines if lines is not None else [{**LINE, "cut_text_offsets": [3]}],
        "internal_cuts": cuts if cuts is not None else [CUT], **updates,
    })


def compile_shot(s, refs=REFS, version=V, language="Chinese", mode=GenerationMode.REF2VA):
    return H3PromptCompiler().compile(
        spec=s, style=STYLE, manifest=refs, project_language=language, mode_hint=mode, compiler_version=version,
    )


def frozen(s, result):
    config = builtin_manifest()
    pack = RulePack(id=PACK_ID, manifest=config, sha256=digest(config))
    req = RenderRequest(
        idempotency_key="sample", shot_id="s", shot_revision=1, shot_spec=s, style_version_id="t",
        style_snapshot=STYLE, style_hash=digest(STYLE.model_dump(mode="json")), generation_mode=result.mode,
        expected_duration_s=s.duration_target_s, reference_manifest=REFS, compiled_prompt=result.prompt,
        compiled_prompt_sections=result.sections, prompt_sha256=result.prompt_sha256, compiler_version=V,
        rule_version=result.rule_version, prompt_skill_hash=SKILL_SHA256,
        rulepack_id=pack.id, rulepack_hash=pack.sha256,
    )
    return req, pack


def test_pre_edit_33_versions_11_frozen_cases_and_default():
    # Object digest captured from main 25b93068 BEFORE this change, not a self-comparison.
    assert len(KNOWN_COMPILER_VERSIONS) == 33 and COMPILER_VERSION == "shine-h3-compiler/2.25.0"
    outputs = {
        v: {k: _compile(case, v).model_dump(mode="json") for k, case in replay_cases().items()}
        for v in KNOWN_COMPILER_VERSIONS
    }
    full = hashlib.sha256(json.dumps(outputs, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    assert full == "2c9c1925a924a4f8944587e49c189c86c7d3c70545b01b19e6fdc4b2df467946"
    assert compile_shot(shot(), version=COMPILER_VERSION) == compile_shot(shot(lines=[LINE]), version=COMPILER_VERSION)
    assert DialogueLine(**LINE).model_dump_json() == DialogueLine(
        **LINE, cut_text_offsets=[], truncated_at_video_end=False,
    ).model_dump_json() == DialogueLine(**LINE, cut_text_offsets=None, truncated_at_video_end=None).model_dump_json()


def test_explicit_offsets_across_multiple_story_cuts_reassemble_and_replay():
    s = shot(lines=[{**LINE, "cut_text_offsets": [3, 4]}], cuts=[
        {**CUT, "start_s": 2.0}, {**CUT, "start_s": 3.5, "characters": ["Lin"]},
    ])
    before = s.model_dump_json()
    result = compile_shot(s)
    parts = result.sections["detailed_description"].split("[Shot ")[1:]
    assert len(parts) == 3
    assert "(S1) says: <d>[Chinese] 我一定<scenetrans></d>" in parts[0]
    assert "(S1) says in an off-screen voiceover: <d>[Chinese] <scenetrans>会<scenetrans></d>" in parts[1]
    assert "(S1) says: <d>[Chinese] <scenetrans>回来。</d>" in parts[2]
    assert "<Subject 1>" not in parts[1] and parts[1].count("At 00:02.000") == 2
    assert result.prompt.count("continues seamlessly across the cut") == 2
    assert s.model_dump_json() == before
    assert read_h3_dialogue(result.prompt)[0].text == LINE["text"]
    request, pack = frozen(s, result)
    report = H3RulebookRegistry().validate(request, pack)
    assert report.passed, report.violations
    replay, variant = recompile_for_provenance(RenderRequest.model_validate_json(request.model_dump_json()))
    assert not variant and replay == result
    assert visual_h3_timeline(result.prompt).count("At 00:02.000") == 1
    rows = s.model_dump(mode="json")["dialogue"]
    for warnings in (
        review_h3_prompt(result.prompt, result.sections, mode="Ref2VA", dialogue=s.dialogue, duration_s=6),
        review_manual(result.prompt, dialogue=rows, duration_s=6),
    ):
        assert not {"H3_DIALOGUE", "H3_TIMING", "H3_ENGLISH"} & {w["code"] for w in warnings}


@pytest.mark.parametrize(("old", "new"), [
    ("我一定", "我一"), ("我一定", "我一定一定"), ("<scenetrans>会", "会"), ("(S1)", "(S2)"),
    ("[Chinese]", "[English]"), ("</d>", ""), ("</d>", "</d></d>"), ("回来。", "回来。<cutoff>"),
    ("</d>", "</d> <scenetrans>"), ("</d>", "</d><cutoff>"),
])
def test_candidate_integrity_does_not_exempt_broken_tags_speakers_or_missing_text(old, new):
    s = shot()
    result = compile_shot(s)
    req, pack = frozen(s, result)
    assert old in result.prompt
    req.compiled_prompt = result.prompt.replace(old, new, 1)
    req.prompt_sha256 = hashlib.sha256(req.compiled_prompt.encode()).hexdigest()
    report = H3RulebookRegistry().validate(req, pack)
    assert not report.passed
    assert {"SHINE_PROVENANCE", "H3_DIALOGUE"} <= {v.rule_id for v in report.violations}


@pytest.mark.parametrize("offsets", [None, [], [0], [7], [12], [2, 3], [2, 2], [3, 1], [-1], ["3"], [True], [2.5]])
def test_missing_or_uncertain_boundaries_never_invent_a_split(offsets):
    s = shot(lines=[{**LINE, "cut_text_offsets": offsets}])
    result = compile_shot(s)
    assert result.prompt.count(LINE["text"]) == 1
    assert "<scenetrans>" not in result.prompt
    if s.dialogue[0].cut_text_offsets:
        assert any("cut offsets" in w for w in result.warnings)


def test_same_timestamp_is_not_a_crossing_and_separate_lines_stay_separate():
    s = shot(lines=[
        {**LINE, "end_s": 3.0, "cut_text_offsets": [2], "truncated_at_video_end": True},
        {**LINE, "start_s": 3.0, "speaker_id": "Lu", "text": "好……", "end_s": 6},
    ])
    prompt = compile_shot(s).prompt
    assert "<scenetrans>" not in prompt and "<cutoff>" not in prompt
    assert [(row.speaker, row.text) for row in read_h3_dialogue(prompt)] == [("S1", LINE["text"]), ("S2", "好")]


def test_joint_ids_follow_first_vocalization_not_asset_order_and_utf8_offsets_are_not_bytes():
    s = shot(cuts=[], lines=[
        {**LINE, "speaker_id": "Lu", "text": "好！", "end_s": 2},
        {**LINE, "speaker_id": "Lu、Lin", "text": "出发！", "start_s": 2, "end_s": 6,
         "truncated_at_video_end": True},
    ])
    prompt = compile_shot(s).prompt
    assert "(S1,S2) say together: <d>[Chinese] 出发！<cutoff></d>" in prompt
    assert prompt.count("出发！") == 1 and prompt.count("<d>") == 2 and "(S3)" not in prompt
    s = shot(lines=[{**LINE, "text": "“𠮷……明天见！”", "cut_text_offsets": [2]}])
    assert read_h3_dialogue(compile_shot(s).prompt)[0].parts == ("𠮷，", "明天见！")
    s = shot(lines=[{**LINE, "text": "Hello world!", "cut_text_offsets": [5]}])
    row = read_h3_dialogue(compile_shot(s, language="English").prompt)[0]
    assert row.language == "English" and row.text == "Hello world!"


@pytest.mark.parametrize("hint", [None, False, 1, "true", "yes", [], {}])
def test_only_an_explicit_boolean_marks_truncation(hint):
    s = shot(cuts=[], lines=[{**LINE, "end_s": 6.0, "truncated_at_video_end": hint}])
    assert "<cutoff>" not in compile_shot(s).prompt
    assert "truncated_at_video_end" not in s.model_dump_json()


def test_visible_text_is_not_an_orphan_speech_marker():
    assert read_h3_dialogue('The sign reads “<scenetrans>”.') == []
    assert read_h3_dialogue("A stray <scenetrans>") is None
    assert read_h3_dialogue("A stray <cutoff>", strict=True) is None


def test_timing_exclusion_preserves_cut_and_quoted_text_and_invalid_handwritten_syntax_is_only_advisory():
    text = (
        'A sign reads “At 00:03.000, 请进”. [Shot 1] At 00:00.000, both (S1,S2) say together: '
        '<d>[Chinese] 我一定<scenetrans></d> [Shot 2] At 00:03.000, hard cut. '
        'At 00:03.000, both (S1,S2) say together: <d>[Chinese] <scenetrans>会回来。</d>'
    )
    assert visual_h3_timeline(text).count("At 00:03.000") == 1
    for review in (lambda t: review_h3_prompt(t, None, mode="Ref2VA", dialogue=[LINE], duration_s=6),
                   lambda t: review_manual(t, dialogue=[LINE], duration_s=6)):
        assert not any(v["code"] in {"H3_TIMING", "H3_ENGLISH", "H3_DIALOGUE"} for v in review(text))
        bad = review(text.replace("<scenetrans>会", "会"))
        assert any(v["code"] == "H3_DIALOGUE" and v["severity"] == "warning" for v in bad)


def test_held_time_is_shifted_once_and_story_cut_alone_divides_the_line():
    s = shot(continuity={"mode": "last_frame", "boundary_kind": "internal_cut", "previous_shot_id": "other"})
    shifted = retime_shot_spec_for_hold(s, 1.625)
    assert retime_shot_spec_for_hold(shifted, 1.625) == shifted
    before = shifted.model_dump_json()
    out = compile_shot(shifted)
    parts = out.sections["detailed_description"].split("[Shot ")[1:]
    assert len(parts) == 3 and "<d>" not in parts[0] and "<scenetrans>" not in parts[0]
    assert "At 00:02.625," in parts[1] and parts[2].count("At 00:04.625,") == 2
    assert before == shifted.model_dump_json() and out.prompt.count("<scenetrans>") == 2


@pytest.mark.parametrize("boundary", ["internal_cut", "continuous"])
def test_held_visual_windows_share_the_frozen_clock_with_dialogue_and_cuts(boundary):
    s = shot(
        continuity={"mode": "last_frame", "boundary_kind": boundary, "previous_shot_id": "other"},
        timeline=[
            {"start_s": 0, "end_s": 3, "action": "Lin looks up."},
            {"start_s": 3, "end_s": 6, "action": "Lu replies with a nod."},
        ],
    )
    shifted = retime_shot_spec_for_hold(s, 1.625)
    before = shifted.model_dump_json()
    old = compile_shot(shifted, version=COMPILER_VERSION).sections["detailed_description"]
    new = compile_shot(shifted).sections["detailed_description"]
    assert "From 1.6s to 4.6s" in old and "From 4.6s to 7.6s" in old
    assert "From 1.625s to 4.625s" in new and "From 4.625s to 7.625s" in new
    assert "At 00:04.625," in new and "At 00:02.625," in new
    if boundary == "internal_cut":
        assert "From 0.00s to 1.62s," in old and "From 0.00s to 1.625s," in new
    assert before == shifted.model_dump_json()


def test_sound_environment_is_not_repeated_as_a_spoken_scene_direction():
    air = "Soft air moves in a quiet rehearsal hall."
    s = shot(sound={"environment": air, "ambience": air})
    result = compile_shot(s)
    assert result.prompt.count(air) == 1
    assert air in result.sections["overall_soundscape"]
    assert "The scene is set in " + air in compile_shot(s, version=COMPILER_VERSION).prompt


def test_non_ref_modes_do_not_acquire_dialogue_projection_or_unbound_markers():
    refs = [item("<Picture 1>", ReferenceUse.PICTURE, frame_role=FrameRole.FIRST)]
    s = shot()
    new = compile_shot(s, refs=refs, mode=GenerationMode.I2VA)
    old = compile_shot(s, refs=refs, mode=GenerationMode.I2VA, version=COMPILER_VERSION)
    assert old.prompt == new.prompt and "<scenetrans>" not in new.prompt


@pytest.mark.parametrize("version", [V, COMPILER_VERSION])
def test_untrusted_visual_dialogue_blocks_cannot_emit_speech(version):
    with pytest.raises(PromptCompilationError) as caught:
        compile_shot(shot(story_beat="A sign. <d>[Chinese] 无关</d>"), version=version)
    assert caught.value.code == "H3_DIALOGUE_TAGS"


@pytest.mark.integration
def test_api_and_db_keep_source_annotation_and_legacy_default(api):
    client, factory, _ = api
    contract = client.get("/openapi.json").json()["components"]["schemas"]["DialogueLine"]
    assert {"cut_text_offsets", "truncated_at_video_end"} <= contract["properties"].keys()
    assert set(contract["required"]) == {"speaker_id", "text", "start_s", "end_s"}
    pid = create_project(client)
    style = freeze_style(client, pid)
    created = create_referenced_shot(client, pid, style["id"], character="Lin", beat="A woman waits.")
    data = created["spec"]
    data["dialogue"] = [{**LINE, "end_s": 6.0, "cut_text_offsets": [3], "truncated_at_video_end": True}]
    data["internal_cuts"] = [{**CUT, "characters": ["Lin"]}]
    revised = client.post(f"/api/v1/shots/{created['id']}/revise", json=data)
    assert revised.status_code == 200, revised.text
    job = create_job(client, pid, created["id"], provider="comfyui", output={"width": 672, "height": 384, "fps": 24})
    with factory() as db:
        assert db.get(Shot, created["id"]).spec["dialogue"] == data["dialogue"]
        req = RenderRequest.model_validate(db.get(Job, job["id"]).request)
        assert req.compiler_version == COMPILER_VERSION
        assert req.shot_spec.model_dump(mode="json")["dialogue"] == data["dialogue"]
        assert "<scenetrans>" not in req.compiled_prompt and "<cutoff>" not in req.compiled_prompt


@pytest.mark.integration
@pytest.mark.parametrize("empty", [
    {}, {"cut_text_offsets": None, "truncated_at_video_end": None},
    {"cut_text_offsets": [], "truncated_at_video_end": False},
])
def test_legacy_empty_annotations_stay_absent_in_api_database_and_frozen_bytes(api, empty):
    client, factory, _ = api
    pid = create_project(client)
    style = freeze_style(client, pid)
    created = create_referenced_shot(client, pid, style["id"], character="Lin", beat="A woman waits.")
    row = {**LINE, **empty}
    rev = client.post(f"/api/v1/shots/{created['id']}/revise", json={**created["spec"], "dialogue": [row]})
    assert rev.status_code == 200, rev.text
    assert rev.json()["spec"]["dialogue"] == [LINE]
    job = create_job(client, pid, created["id"], provider="comfyui", output={"width": 672, "height": 384, "fps": 24})
    with factory() as db:
        assert db.get(Shot, created["id"]).spec["dialogue"] == [LINE]
        raw = db.get(Job, job["id"]).request
        assert raw["shot_spec"]["dialogue"] == [LINE]
        assert "<scenetrans>" not in raw["compiled_prompt"] and "<cutoff>" not in raw["compiled_prompt"]


def test_native_direction_preserves_timed_listening_and_frozen_voice_once():
    s = shot(cuts=[], lines=[
        {**LINE, "end_s": 2.0},
        {**LINE, "speaker_id": "Lu", "start_s": 2, "text": "别再骗我了。"},
    ])
    a, b = compile_shot(s, version=COMPILER_VERSION), compile_shot(s)
    assert "firmly closed" in a.prompt and "At the end of the line" in a.prompt
    assert "firmly closed" not in b.prompt and "At the end of the line" not in b.prompt
    assert "calm closed-mouth beat" not in b.prompt and "Listeners react naturally" in b.prompt
    assert "<Subject 2> (S2) says:" in b.prompt and "At 00:02.000" in b.prompt
    assert b.prompt.count(STYLE.sound_performance) == b.prompt.count("Every voice in this shot speaks Chinese") == 1
    assert a.sections["subject_definitions"] == b.sections["subject_definitions"]
    assert a.sections["retention_analysis"] == b.sections["retention_analysis"]
    assert a.sections["non_diegetic_music"] == b.sections["non_diegetic_music"] == "N/A"


def test_voiceover_is_local_and_frozen_music_explicit():
    s = shot(cuts=[], lines=[
        {**LINE, "end_s": 2.0, "speaker_id": "旁白", "text": "又是一个夏天。"},
        {**LINE, "start_s": 2},
    ], characters=["Lin"], sound={
        "environment": "A distant clock.", "ambience": "A distant clock", "music": "low", "music_opt_in": "true",
    })
    b, a = compile_shot(s, refs=REFS[:1]), compile_shot(s, refs=REFS[:1], version=COMPILER_VERSION)
    assert b.prompt.count("narration lines are spoken by an off-screen narrator") == 1
    assert "During narration-only lines" not in b.prompt and "firmly closed" not in b.prompt
    before, after = b.sections["detailed_description"].split("At 00:02.000", 1)
    assert "says in an off-screen voiceover" in before and "lips naturally closed" in before
    assert "lips" not in after and "<Subject 1> (S2) says:" in after
    assert b.sections["overall_soundscape"].count("A distant clock") == 1
    assert b.sections["non_diegetic_music"] == a.sections["non_diegetic_music"] != "N/A"


def test_empty_plate_and_silent_performance_keep_their_original_protection():
    refs = [item("<Picture 1>", ReferenceUse.PICTURE, role="scene").model_copy(update={"asset_role": "scene"})]
    empty = shot(lines=[], cuts=[], characters=[], blocking={"placements": []}, story_beat="Rain on a bare roof.")
    empty_new = compile_shot(empty, refs=refs)
    assert empty_new.prompt == compile_shot(empty, refs=refs, version=COMPILER_VERSION).prompt
    assert "<Subject" not in empty_new.prompt and "(S1)" not in empty_new.prompt
    s = shot(lines=[], cuts=[])
    assert compile_shot(s).prompt == compile_shot(s, version=COMPILER_VERSION).prompt
    assert "this shot has no dialogue" in compile_shot(s).sections["overall_soundscape"]


def moving_shot(*, objects=("linen scarf",), **change):
    return shot(
        lines=[], cuts=[], character_tokens={"{{C1}}": "Lin"},
        blocking={"placements": [
            dict(character="Lin", zone="left_fg", facing="facing_right",
                 posture="standing", props=list(objects), prop_state="held"),
            dict(character="Lu", zone="right_fg", facing="facing_left", posture="seated"),
        ], "state_changes": [dict(subject="{{C1}}", start_s=1, end_s=4, **change)]},
        story_beat="{{C1}} lowers a linen scarf to the table.",
    )


SCARF = item("<Picture 1>", ReferenceUse.PICTURE, entity_id="linen scarf", role="prop", asset_id="scarf").model_copy(
    update={"asset_role": "prop"},
)


def test_appearance_kept_while_discernible_state_follows_the_action():
    s = moving_shot(prop_state="planted_or_placed", posture="seated", movement="sits down")
    a = compile_shot(s, refs=[*REFS, SCARF], version=COMPILER_VERSION)
    b = compile_shot(s, refs=[*REFS, SCARF])
    before, now = (o.sections["retention_analysis"].splitlines() for o in (a, b))
    assert len(before) == len(now) == 3
    assert "same identity, face, hair, build and outfit" in now[0] and "pose and placement follow" in now[0]
    assert before[1] == now[1]
    assert "handling and location follow" in now[2] and "reference appearance" in now[2]
    assert all(line.count("fully_preserved") == 1 for line in now)
    assert [name for name in b.sections if a.sections[name] != b.sections[name]] == ["retention_analysis"]


@pytest.mark.parametrize("change", [
    {}, {"from_position": "desk", "to_position": "desk"}, {"posture": "standing", "prop_state": "held"},
])
def test_no_op_changes_are_not_new_direction(change):
    s = moving_shot(**change)
    refs = [*REFS, SCARF]
    assert compile_shot(s, refs=refs).prompt == compile_shot(s, refs=refs, version=COMPILER_VERSION).prompt


@pytest.mark.parametrize("objects", [(), ("linen scarf", "letter"), ("scarf",)])
def test_no_ambiguous_or_partial_matching_for_a_core_prop(objects):
    s = moving_shot(prop_state="planted_or_placed", objects=objects)
    assert "handling and location" not in compile_shot(s, refs=[*REFS, SCARF]).prompt
