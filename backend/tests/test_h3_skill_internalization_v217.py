"""Compatibility, off-screen speech and Cinema Skill coverage for H3 2.17."""

import hashlib
from dataclasses import replace

import pytest

from shine.agents.cinema_skills import CinemaSkillRegistry, select_skills_for_role
from shine.h3.compiler import LEGACY_2160_VERSIONS, H3PromptCompiler
from shine.h3.spec_review import review_h3_prompt, split_h3_sections
from shine.manual4.h3.spec_review import review_h3_prompt as review_m4_prompt
from shine.schemas import DialogueLine, ShotSpec
from tests.test_h3_compiler_v29_immersion import _compile, replay_cases
from tests.test_unified_world_camera_v210 import STYLE, scene_front, subject_an, subject_li

# SHA-256 of the ordered eleven prompt hashes for each version from a2301792.
_RELEASED_PROFILE_HASHES = (
    "3319f40c5ca86745877ee13186d964314d516f201d0a6983051878bf2b32bb4c",
    "49c2ef84b30447ca6d7c35597661f8e654bbe2f3d6b6fc22589fe6885fa9349c",
    "49c2ef84b30447ca6d7c35597661f8e654bbe2f3d6b6fc22589fe6885fa9349c",
    "c50c769fbd826b4eefc2ff80732f57282a1f5d667629257d4d9911f9179c6c34",
    "b3792ea988d44bc95892ab4e3348645f5c4f53860d13a489dda8950229e0cab7",
    "dcae55ae9c2bb3af36ee3eae2dd69fa6388cdd7672fa3e984782950de64329e3",
    "73d4b6e6699a238b959a2cadc2c6a073063d89f28972f65c5221e0df33ac668c",
    "190442e4c33fd279127eccd1d545b6c7527fb6b0330076e504cc72a86f74035b",
    "60ff02b1c46b79560801f248db53e49c76831001519396ae4cb56087a92486b6",
    "08ab8269decb04060495b751a38c5d1dd4b2bfcd6ae14c9e9ab4995a61582d4e",
    "1f94867c996a6d1fb64c802a634280871eb568f6e31fc3bd24cc3f28420e81be",
    "d012ffac167d0824ffab8dbde2bba515c5d981e8f4b7388f505defbe48664412",
    "0ddae988e97c7f62487b886587cad495c9917805f72ee48509d65d6c4ea867e3",
    "b6f9bc25360417d295cec56c991bfa00c2294929775b9bd94f78dbacdc4e4026",
    "747c74659adc11535415f47ae92e1489c96330ebaed105baf5eb47cbb9a2946e",
    "a0497c3c394af08362b97b0d651bb375b8cffeb40fdfbee6775a26da84b318ad",
    "e8ac5861b600057f38cc7141db61cd3ff8df62e3bd537d819cf8e99a5e435d65",
    "cbd5916c1b53d48c92dd1f1d4b25b7ec4b33e8adb0000060f8402a6f2cd0bb29",
    *("8a4cf960240ae45539bdaca8fe465485dd713d3d785bdb9223ad3db6f3485bd7",) * 6,
)


def test_every_released_version_keeps_its_prompt_bytes():
    observed = []
    for version in LEGACY_2160_VERSIONS:
        cases = replay_cases()
        combined = "".join(_compile(cases[name], version).prompt_sha256 for name in sorted(cases))
        observed.append(hashlib.sha256(combined.encode("ascii")).hexdigest())
    assert tuple(observed) == _RELEASED_PROFILE_HASHES


def test_subject_views_share_one_semantic_label_but_keep_each_picture():
    subject_a = subject_li()
    side_view = subject_a.model_copy(update={
        "label": "<Subject 2>", "asset_id": "same-person-side", "role": "Side angle",
    })
    subject_b = subject_an().model_copy(update={"label": "<Subject 3>"})
    spec = ShotSpec(
        duration_target_s=6, style_version_id="style",
        characters=[subject_a.entity_id, subject_b.entity_id],
        character_tokens={"{{C1}}": subject_a.entity_id, "{{C2}}": subject_b.entity_id},
        story_beat="{{C1}} faces {{C2}}. <Subject 2> stands at screen-left.",
        dialogue=[DialogueLine(speaker_id=subject_a.entity_id, text="等等。", start_s=1.0, end_s=2.0)],
    )
    manifest = [subject_a, side_view, subject_b, scene_front("<Picture 4>")]
    compiled = H3PromptCompiler().compile(spec=spec, style=STYLE, manifest=manifest)
    definitions = compiled.sections["subject_definitions"]
    assert "shown in <Picture 1>, <Picture 2>" in definitions
    assert "<Subject 3> is the identity reference for the second listed performer" in definitions
    assert "<Subject 2>" not in compiled.prompt
    assert "<Subject 1> (S1)" in compiled.sections["detailed_description"]
    assert len(manifest) == 4 and manifest[1].label == "<Subject 2>"
    assert compiled.sections["non_diegetic_music"] == "N/A"


def test_offscreen_anchor_applies_only_to_visible_cast_during_narration():
    actor = subject_li()
    line = DialogueLine(speaker_id="旁白", text="门终于开了。", start_s=1.0, end_s=2.0)
    dialogue = DialogueLine(speaker_id=actor.entity_id, text="请进。", start_s=3.0, end_s=4.0)
    spec = ShotSpec(
        duration_target_s=6, style_version_id="style", story_beat="The door opens and {{C1}} steps inside.",
        characters=[actor.entity_id], character_tokens={"{{C1}}": actor.entity_id}, dialogue=[line, dialogue],
    )
    compiler = H3PromptCompiler()
    latest = compiler.compile(spec=spec, style=STYLE, manifest=[actor])
    legacy = compiler.compile(spec=spec, style=STYLE, manifest=[actor], compiler_version=LEGACY_2160_VERSIONS[-1])
    assert "while keeping lips closed" in latest.prompt and "while keeping lips closed" not in legacy.prompt
    assert "<d>[Chinese] 门终于开了。</d>. The visible performers" in latest.prompt
    assert "<d>[Chinese] 请进。</d>. At the end of the line" in latest.prompt
    findings = review_h3_prompt(latest.prompt, latest.sections, mode="Ref2VA")
    assert "H3_VOICEOVER_LIPS" not in {row["code"] for row in findings}
    empty = spec.model_copy(update={
        "characters": [], "dialogue": [line], "character_tokens": {}, "story_beat": "The empty doorway opens.",
    })
    assert "while keeping lips closed" not in compiler.compile(
        spec=empty, style=STYLE, manifest=[scene_front("<Picture 1>")],
    ).prompt


def _review_director_prompt(text, *, mode):
    return review_h3_prompt(text, split_h3_sections(text, mode), mode=mode)


@pytest.mark.parametrize("review", [_review_director_prompt, review_m4_prompt])
def test_both_reviewers_share_all_six_advisories(review):
    text = (
        "subject_definitions:\n<Subject 1> is the lead from final version v2.\n"
        "detailed_description:\n**From the previous shot**, the camera does not move.\n"
        "An off-screen voiceover reads a line. The lead's mouth stays open."
    )
    result = {row["code"]: row["severity"] for row in review(text, mode="Ref2VA")}
    for code in ("FORMATTING", "SELF_CONTAINED", "NEGATION", "SUBJECT_BACKREF", "INTERNAL_TOKEN", "VOICEOVER_LIPS"):
        assert result[f"H3_{code}"] == "warning"
    safe = "An off-screen narrator speaks. The actor keeps their mouth closed."
    assert "H3_VOICEOVER_LIPS" not in {row["code"] for row in review(safe, mode="Ref2VA")}
    quoted = "The card reads \"off-screen narrator\". The actor says <d>旁白</d>."
    assert "H3_VOICEOVER_LIPS" not in {row["code"] for row in review(quoted, mode="Ref2VA")}


def test_specialty_sections_use_the_existing_skill_selector_with_zero_plain_dialogue_delta():
    reg = CinemaSkillRegistry()
    version, skills, errors = reg.load_all(strict=True)
    assert not errors

    class BaseReferences:
        def load_all(self, *, strict=False):
            return version, [replace(skill, references=tuple(
                replace(ref, body=ref.body.split("\n\n<!-- requires:", 1)[0]) for ref in skill.references
            )) for skill in skills], []

    cast = [{"role": "character", "entity_id": name} for name in ("Lin", "Chen")]
    plain = {"assets": cast, "brief": 'A quiet meeting. Lin asks, "Are you here?"', "enabled": True}
    for role in ("scriptwriter", "cinematographer"):
        current = select_skills_for_role(role, **plain)
        base = select_skills_for_role(role, **plain, registry=BaseReferences())
        assert current.prompt_block == base.prompt_block
        assert current.estimated_tokens == base.estimated_tokens

    combat = {**plain, "brief": "A staged two-person sword duel with an orbital camera."}
    scriptwriter = select_skills_for_role("scriptwriter", **combat)
    camera = select_skills_for_role("cinematographer", **combat)
    assert "Two-Performer Staging and Prop Continuity" in scriptwriter.prompt_block
    assert "Two-Performer Coverage" in camera.prompt_block
    assert "Two-Performer Staging and Prop Continuity" not in select_skills_for_role(
        "scriptwriter", **{**combat, "assets": cast[:1]},
    ).prompt_block
    voiceover = select_skills_for_role("cinematographer", **plain, inputs=[{
        "kind": "ScriptBreakdown", "payload": {"beats": [{"dialogue": [{"speaker_id": "旁白"}]}]},
    }])
    assert "Off-Screen Speech" in voiceover.prompt_block
