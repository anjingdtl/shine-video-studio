"""H3PromptCompiler 2.9.0: diegetic Foley soundscape, no self-generated music,
world-reaction / SFX timeline weaving, and byte-exact replay of every released version.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess

import pytest

from shine.foundation.h3_audio import (
    DIEGETIC_SOUNDSCAPE_CONTRACT,
    enforce_h3_render_audio_contract,
    has_diegetic_soundscape_contract,
    sanitize_foley_sfx_text,
)
from shine.h3.compiler import (
    COMPILER_VERSION,
    LEGACY_ACTING_V25_COMPILER_VERSION,
    LEGACY_CAMERA_WORLD_V210_COMPILER_VERSION,
    LEGACY_CONTINUITY_CLEAN_V26_COMPILER_VERSION,
    LEGACY_CONTINUITY_COLOR_V24_COMPILER_VERSION,
    LEGACY_HANDOFF_V23_COMPILER_VERSION,
    LEGACY_IMMERSION_FOLEY_V29_COMPILER_VERSION,
    LEGACY_NARRATIVE_CONTINUITY_V28_COMPILER_VERSION,
    LEGACY_SCENE_ANGLE_V27_COMPILER_VERSION,
    H3PromptCompiler,
)
from shine.h3.narrator import is_narrator_speaker
from shine.h3.spec_review import review_h3_prompt
from shine.schemas import (
    DialogueLine,
    FrameRole,
    GenerationMode,
    ReferenceManifestItem,
    ReferenceUse,
    ShotSpec,
    StyleBible,
    TemporalBeat,
    VocalDelivery,
)

pytestmark = pytest.mark.unit

STYLE = StyleBible(
    photography_language="Grounded historical epic cinematography with handheld realism",
    shot_blocking="Clear spatial axis between the opposing commanders",
    color_palette="Muted ochre, iron grey and banner crimson",
    lighting_tone="Hazy late-afternoon sun through yellow dust",
    lens_texture="35mm film grain with deep focus",
    editing_rhythm="Deliberate build into rapid intercutting",
    sound_performance="Clear Mandarin dialogue over wind and battle ambience",
)

CN_STYLE = StyleBible(
    photography_language="平视中近景，稳定缓推",
    shot_blocking="对话保持视线轴线",
    color_palette="青灰环境与温暖肤色",
    lighting_tone="单侧主光，保留阴影层次",
    lens_texture="自然浅景深，轻颗粒",
    editing_rhythm="对白停顿后切反应镜头",
    sound_performance="普通话自然语速，环境声克制",
)

LI = "{{C1}}"
AN = "{{C2}}"
TOKENS = {"{{C1}}": "李嗣业", "{{C2}}": "安守忠"}


def ref(
    label: str,
    use_as: ReferenceUse,
    asset_id: str,
    *,
    role: str | None = None,
    entity_id: str | None = None,
    asset_role: str | None = None,
    frame_role: FrameRole | None = None,
    duration_s: float | None = None,
) -> ReferenceManifestItem:
    return ReferenceManifestItem(
        label=label,
        asset_id=asset_id,
        sha256=hashlib.sha256(asset_id.encode()).hexdigest(),
        storage_key=f"assets/{asset_id}",
        content_type={
            ReferenceUse.SUBJECT: "image/png",
            ReferenceUse.PICTURE: "image/png",
            ReferenceUse.VIDEO: "video/mp4",
            ReferenceUse.AUDIO: "audio/wav",
        }[use_as],
        use_as=use_as,
        role=role,
        entity_id=entity_id,
        asset_role=asset_role,
        frame_role=frame_role,
        duration_s=duration_s,
    )


def _beat(start_s: float, end_s: float, action: str, expression: str, camera: str) -> TemporalBeat:
    return TemporalBeat(start_s=start_s, end_s=end_s, action=action, expression=expression, camera=camera)


def _line(
    speaker_id: str, text: str, start_s: float, end_s: float, delivery: VocalDelivery | None = None
) -> DialogueLine:
    return DialogueLine(speaker_id=speaker_id, text=text, start_s=start_s, end_s=end_s, delivery=delivery)


def _delivery(**cues) -> VocalDelivery:
    return VocalDelivery(**cues)


def subject_li() -> ReferenceManifestItem:
    return ref("<Subject 1>", ReferenceUse.SUBJECT, "char-li",
               role="李嗣业", entity_id="李嗣业", asset_role="character")


def subject_an() -> ReferenceManifestItem:
    return ref("<Subject 2>", ReferenceUse.SUBJECT, "char-an",
               role="安守忠", entity_id="安守忠", asset_role="character")


def scene_front(label: str = "<Picture 3>") -> ReferenceManifestItem:
    return ref(label, ReferenceUse.PICTURE, "scene-front", role="scene_angle:front",
               entity_id="香积寺外旷野", asset_role="scene")


def scene_reverse(label: str = "<Picture 3>") -> ReferenceManifestItem:
    return ref(label, ReferenceUse.PICTURE, "scene-reverse", role="scene_angle:reverse",
               entity_id="香积寺外旷野", asset_role="scene")


def modao(label: str = "<Picture 4>") -> ReferenceManifestItem:
    return ref(label, ReferenceUse.PICTURE, "prop-modao", role="modao", entity_id="modao", asset_role="prop")


def final_frame(label: str = "<Picture 2>") -> ReferenceManifestItem:
    return ref(label, ReferenceUse.PICTURE, "prev-final-frame", role="continuity_derivative", asset_role="scene")


LI_PLACEMENT = {
    "character": "李嗣业",
    "zone": "center_fg",
    "facing": "facing_camera",
    "posture": "standing on open vanguard ground gripping the modao",
    "props": ["a long modao broadsword"],
}
BATTLE_ENVIRONMENT = {
    "depth": "Tang shield ranks kneel behind him; rebel heavy cavalry wait far across the field.",
    "light": "Hazy late-afternoon sun from screen left.",
    "micro_motion": "Yellow dust drifting across the lens.",
}


def replay_cases() -> dict[str, dict]:
    """One shot per code path 2.9.0 touches, exactly as a stored <=2.8.0 request holds it.

    None of them carries ``world_reaction`` or ``sfx``: a request frozen before 2.9.0
    never did, so its windows are the old five keys.
    """
    cases: dict[str, dict] = {}

    cases["silent_vanguard_slam"] = {
        "spec": ShotSpec(
            story_beat=f"{LI} drives the modao blade-tip down into the packed loess.",
            duration_target_s=8.0,
            style_version_id="style-v1",
            characters=["李嗣业"],
            character_tokens={"{{C1}}": "李嗣业"},
            camera={
                "composition": "Low-angle medium shot across the open vanguard ground.",
                "shot_size": "MS",
                "movement": "Slow push in toward the planted blade.",
                "move": "push_in",
                "motive": "tighten on the oath",
                "lighting": "Hazy sun through drifting dust.",
                "scene_angle": "front",
                "camera_height": "low_angle",
            },
            sound={"ambience": "Autumn wind and fluttering war banners.", "music": "none"},
            blocking={"axis": "battle_axis", "placements": [LI_PLACEMENT]},
            environment=BATTLE_ENVIRONMENT,
            timeline=[
                _beat(0.0, 3.5, f"{LI} lifts the modao and drives its blade-tip down into the loess.",
                             "Inner brows lock, jaw tightens.", "Slow push in."),
                _beat(3.5, 8.0, f"{LI} presses both hands onto the planted haft and stares across the field.",
                             "Nostrils flare in an unbroken stare.", "Push in settles."),
            ],
            entry_state=f"{LI} stands on open vanguard ground holding the modao upright.",
            exit_state=f"{LI} stands over the modao planted in the earth.",
        ),
        "manifest": [subject_li(), scene_front(), modao()],
        "mode": GenerationMode.REF2VA,
    }

    cases["silent_pullback_last_frame"] = {
        "spec": ShotSpec(
            story_beat=f"{LI} wrenches the planted modao out of the earth and levels it across his shoulder.",
            duration_target_s=6.5,
            style_version_id="style-v1",
            characters=["李嗣业"],
            character_tokens={"{{C1}}": "李嗣业"},
            camera={
                "composition": "Low-angle medium shot opening on the planted blade.",
                "shot_size": "MS",
                "movement": "Slow pull back to a wide of the vanguard.",
                "move": "pull_back",
                "motive": "restore the scale of the army",
                "scene_angle": "front",
                "camera_height": "low_angle",
            },
            continuity={"mode": "last_frame", "previous_shot_id": "S04", "notes": "continuous action"},
            blocking={"axis": "battle_axis", "placements": [LI_PLACEMENT]},
            environment=BATTLE_ENVIRONMENT,
            timeline=[
                _beat(0.0, 2.5, f"{LI} grips the planted haft with both hands.", "Lips press thin.",
                             "Slow pull back begins."),
                _beat(2.5, 6.5, f"{LI} tears the blade out of the loess and sweeps it up across his shoulder.",
                             "Eyes widen, teeth bared.", "Pull back to the wide."),
            ],
            entry_state="The modao stands planted in the loess under his hands.",
            exit_state=f"{LI} stands with the modao leveled across his shoulder.",
        ),
        "manifest": [subject_li(), final_frame(), scene_front()],
        "mode": GenerationMode.REF2VA,
    }

    cases["dialogue_oath_music_low"] = {
        "spec": ShotSpec(
            story_beat=f"{LI} roars his oath over the planted modao while rebel ranks shift behind dust.",
            duration_target_s=9.0,
            style_version_id="style-v1",
            characters=["李嗣业"],
            character_tokens={"{{C1}}": "李嗣业"},
            camera={
                "composition": "Eye-level medium close-up on the vanguard.",
                "shot_size": "MCU",
                "movement": "Slow push in.",
                "move": "push_in",
                "motive": "intensify the oath",
                "scene_angle": "front",
                "camera_height": "eye_level",
            },
            dialogue=[
                _line("李嗣业", "今日之战，不死不休！", 1.0, 3.8,
                             _delivery(volume="raised", pace="measured", voice_quality="strained", pitch="low_flat")),
                _line("李嗣业", "陌刀在前，步随刀进。", 4.6, 7.4, _delivery(volume="shouting", pace="brisk")),
            ],
            sound={"ambience": "Wind over dry loess and creaking leather.", "music_policy": "low_or_none"},
            blocking={"axis": "battle_axis", "placements": [LI_PLACEMENT]},
            environment=BATTLE_ENVIRONMENT,
            timeline=[
                _beat(0.0, 1.0, f"{LI} sets both hands on the planted haft and draws breath.",
                             "Nostrils flare, chin drops a fraction.", "Slow push in."),
                _beat(1.0, 7.4, f"{LI} roars the oath, veins standing out on his neck.",
                             "Jaw snaps on each syllable, brows crushed together.", "Push in settles on the eyes."),
                _beat(7.4, 9.0, f"{LI} closes his mouth and holds the stare across the field.",
                             "Lips seal, breath slows through the nose.", "The camera holds."),
            ],
        ),
        "manifest": [subject_li(), scene_front(), modao()],
        "mode": GenerationMode.REF2VA,
    }

    cases["dialogue_last_frame_internal_cut"] = {
        "spec": ShotSpec(
            story_beat=f"{AN} answers from the saddle as the rebel heavy horse begins to move.",
            duration_target_s=8.0,
            style_version_id="style-v1",
            characters=["安守忠", "李嗣业"],
            character_tokens=dict(TOKENS),
            camera={
                "composition": "Reverse medium two-shot across the vanguard ground.",
                "shot_size": "MS",
                "movement": "Handheld follow.",
                "move": "handheld",
                "motive": "ride the charge",
                "scene_angle": "reverse",
                "camera_height": "low_angle",
            },
            dialogue=[_line("安守忠", "铁骑，随我踏破此阵！", 0.8, 3.6,
                                   _delivery(volume="shouting", pace="brisk", voice_quality="hoarse"))],
            continuity={"mode": "last_frame", "previous_shot_id": "S05"},
            internal_cuts=[{
                "start_s": 5.0,
                "beat_id": "B6",
                "visual_description": f"{AN} wheels the black stallion as rebel heavy cavalry "
                                      f"surge past through the dust.",
            }],
            sound={"ambience": "Wind and jangling harness.", "music": "Low war drums building under the charge."},
            blocking={"axis": "battle_axis", "placements": [
                LI_PLACEMENT,
                {"character": "安守忠", "zone": "right_mg", "facing": "facing_left",
                 "posture": "mounted on the black stallion", "props": ["a curved saber"]},
            ]},
            environment=BATTLE_ENVIRONMENT,
            timeline=[
                _beat(0.0, 5.0, f"{AN} rises in the stirrups and sweeps the saber toward the Tang ranks.",
                             "Chin lifts, eyes narrow to blades.", "Handheld follow."),
                _beat(5.0, 8.0, f"{AN} wheels the stallion into the dust.", "Teeth bared.", "Handheld whip around."),
            ],
        ),
        "manifest": [subject_li(), subject_an(), final_frame("<Picture 3>"), scene_reverse("<Picture 4>"),
                     modao("<Picture 5>")],
        "mode": GenerationMode.REF2VA,
    }

    cases["silent_crane_establishing_cut"] = {
        "spec": ShotSpec(
            story_beat="Two armies face each other across the open ground before the temple walls.",
            duration_target_s=9.0,
            style_version_id="style-v1",
            characters=["李嗣业", "安守忠"],
            character_tokens=dict(TOKENS),
            camera={
                "composition": "High wide of both armies from above the Tang ranks.",
                "shot_size": "EWS",
                "movement": "Slow crane down toward the vanguard.",
                "move": "crane",
                "motive": "establish the scale of both armies",
                "scene_angle": "front",
                "scene_angle_end": "reverse",
                "camera_height": "high_angle",
                "foreground_parallax": "billowing banner edge",
            },
            internal_cuts=[{
                "start_s": 4.5,
                "beat_id": "B2",
                "visual_description": f"Reverse wide: {AN}'s black banners fill the far side of the plain.",
            }],
            blocking={"axis": "battle_axis", "placements": [
                {**LI_PLACEMENT, "zone": "left_fg", "facing": "facing_right"},
                {"character": "安守忠", "zone": "right_fg", "facing": "facing_left",
                 "posture": "mounted on the black stallion", "props": ["a curved saber"]},
            ]},
            environment=BATTLE_ENVIRONMENT,
            timeline=[
                _beat(0.0, 4.5, f"{LI} and {AN} sit motionless at the head of their lines.",
                             "Eyes fixed, jaws set.", "Slow crane down."),
                _beat(4.5, 9.0, "Rebel banners ripple along the horizon.",
                             "Both commanders hold their stare.", "Crane settles."),
            ],
            entry_state="Two armies stand arrayed across the open ground.",
            exit_state="The vanguard commanders wait between their lines.",
        ),
        "manifest": [subject_li(), subject_an(), scene_front(), scene_reverse("<Picture 4>")],
        "mode": GenerationMode.REF2VA,
    }

    cases["narrated_keyframe"] = {
        "spec": ShotSpec(
            story_beat="The plain before the temple fills with two armies.",
            duration_target_s=6.0,
            style_version_id="style-v1",
            characters=["旁白"],
            dialogue=[_line("旁白", "香积寺外，唐军与叛军对峙于旷野。", 0.5, 4.6)],
            sound={},
            camera={"composition": "Wide of the plain.", "movement": "The camera holds still."},
        ),
        "manifest": [ref("<Picture 1>", ReferenceUse.PICTURE, "frame-1", frame_role=FrameRole.KEYFRAME)],
        "mode": None,
    }

    cases["audio_reference_continuity"] = {
        "spec": ShotSpec(
            story_beat="The charge carries on across the dusty plain.",
            duration_target_s=6.0,
            style_version_id="style-v1",
            continuity={"mode": "audio_reference", "previous_shot_id": "S02"},
            sound={"environment": "rolling hooves on packed earth", "music": "none"},
        ),
        "manifest": [
            ref("<Video 1>", ReferenceUse.VIDEO, "motion-ref", duration_s=4.0),
            ref("<Audio 1>", ReferenceUse.AUDIO, "source-audio", duration_s=4.0, role="continuity_derivative"),
        ],
        "mode": None,
    }

    cases["chinese_facts_scoped_dialogue"] = {
        "spec": ShotSpec(
            story_beat=f"{LI} strides into the rain-lashed courtyard.",
            duration_target_s=7.0,
            style_version_id="style-v1",
            characters=["Adrian"],
            character_tokens={"{{C1}}": "Adrian", "{{C2}}": "Morrigan"},
            dialogue=[_line("Adrian", "把门打开。", 1.2, 3.2)],
            sound={"environment": "rain-lashed stone courtyard", "music_policy": "low_or_none"},
            locked_story_facts=[
                "欧洲中世纪西方暗黑奇幻世界观，禁止现代物件",
                "艾德里安：35岁男性骑士，左颧骨旧剑疤，深墨绿斗篷",
                "莫瑞甘：28岁女性守望者，银白色高盘长编发，暗紫色短斗篷",
                "道具：符文长剑（冰蓝魔纹）、黄铜提灯（琥珀圣火）",
                "全片共两场，精准拆分为8个镜头",
            ],
            prompt_story_facts=[
                "European medieval dark-fantasy world; no modern objects.",
                "Adrian: 35-year-old male knight, left-cheekbone scar, dark-green cloak.",
                "Morrigan: 28-year-old female watcher, silver-white braided updo, dark-purple short cloak.",
                "Props: rune sword (ice-blue sigils), brass lantern (amber sacred flame).",
                "Two scenes in total, divided into 8 shots.",
            ],
        ),
        "manifest": [
            ref("<Subject 1>", ReferenceUse.SUBJECT, "char-adrian", role="Adrian", entity_id="Adrian",
                asset_role="character"),
            ref("<Picture 2>", ReferenceUse.PICTURE, "scene-courtyard", entity_id="Castle Courtyard",
                asset_role="scene"),
        ],
        "mode": GenerationMode.REF2VA,
    }

    cases["silent_no_sound_no_timeline"] = {
        "spec": ShotSpec(
            story_beat="CHAR_A waits by the door.",
            duration_target_s=6.0,
            style_version_id="style-v1",
            characters=["CHAR_A"],
            camera={"shot_size": "medium", "movement": "slow push"},
            sound={},
        ),
        "manifest": [ref("<Subject 1>", ReferenceUse.SUBJECT, "char-a", role="character", entity_id="CHAR_A")],
        "mode": GenerationMode.REF2VA,
    }

    cases["silent_style_priming"] = {
        "spec": ShotSpec(
            story_beat="CHAR_A reads the notice by lamplight.",
            duration_target_s=6.0,
            style_version_id="style-v1",
            characters=["CHAR_A"],
            camera={"shot_size": "medium", "movement": "slow push"},
            sound={"environment": "Keep diegetic night ambience restrained beneath the original dialogue.",
                   "music_policy": "low_or_none"},
        ),
        "manifest": [ref("<Subject 1>", ReferenceUse.SUBJECT, "char-a", role="character", entity_id="CHAR_A")],
        "mode": GenerationMode.REF2VA,
    }
    cases["silent_style_priming"]["style"] = StyleBible(
        photography_language="Low-key 50mm interiors with practical lamps",
        shot_blocking="Hold the dialogue axis; natural dialogue breaths between beats",
        color_palette="Amber pools in blue darkness",
        lighting_tone="Single practical key, hard shadows",
        lens_texture="Shallow depth, fine grain",
        editing_rhythm="Cut on the dialogue beat",
        sound_performance="Natural dialogue with restrained ambience",
    )

    cases["silent_chinese_style"] = {
        "spec": ShotSpec(
            story_beat="CHAR_A looks up from the notice.",
            duration_target_s=6.0,
            style_version_id="style-v1",
            characters=["CHAR_A"],
            camera={"shot_size": "medium", "movement": "slow push"},
            sound={"ambience": "Night crickets and a ticking clock."},
        ),
        "manifest": [ref("<Subject 1>", ReferenceUse.SUBJECT, "char-a", role="character", entity_id="CHAR_A")],
        "mode": GenerationMode.REF2VA,
    }
    cases["silent_chinese_style"]["style"] = CN_STYLE
    return cases


#: Every released version whose bytes 2.10.0 must leave untouched.
REPLAY_VERSIONS = (
    LEGACY_HANDOFF_V23_COMPILER_VERSION,
    LEGACY_CONTINUITY_COLOR_V24_COMPILER_VERSION,
    LEGACY_ACTING_V25_COMPILER_VERSION,
    LEGACY_CONTINUITY_CLEAN_V26_COMPILER_VERSION,
    LEGACY_SCENE_ANGLE_V27_COMPILER_VERSION,
    LEGACY_NARRATIVE_CONTINUITY_V28_COMPILER_VERSION,
    LEGACY_IMMERSION_FOLEY_V29_COMPILER_VERSION,
)

#: Prompt SHA-256 of each replay case under each released version, captured with the
#: compiler as it was published.  A stored request pins its version; recompiling
#: it must reproduce exactly these bytes.
REPLAY_BASELINE: dict[str, dict[str, str]] = {
    "silent_vanguard_slam": {
        "shine-h3-compiler/2.3.0": "330f686e5340146bd7fbd46200b71ebb3fc8f93bef54cb836c5096197a1446fa",
        "shine-h3-compiler/2.4.0": "330f686e5340146bd7fbd46200b71ebb3fc8f93bef54cb836c5096197a1446fa",
        "shine-h3-compiler/2.5.0": "a9221d912af092beeefd209a79b193d0ff4ca407337838dcb8317062626d6369",
        "shine-h3-compiler/2.6.0": "34ce311386b452b420fa2388f32a3ef7ae9b46e03266c2edbf682486894e6241",
        "shine-h3-compiler/2.7.0": "34ce311386b452b420fa2388f32a3ef7ae9b46e03266c2edbf682486894e6241",
        "shine-h3-compiler/2.8.0": "bd9f0f59f6b6a6e36cbe0c3c3a5e4704422318fbb3874fd32cef19954b2dedcb",
        "shine-h3-compiler/2.9.0": "439b0fb6115fa10f193ea9df2c4d2d4f92991ef3a928f020f7e0a9b3b328a0bd",
    },
    "silent_pullback_last_frame": {
        "shine-h3-compiler/2.3.0": "cc31fb6dbf1c40f6c364b0df6c29b4c94a7d654afa9a2581c1539cc3c68195ee",
        "shine-h3-compiler/2.4.0": "1633c2aaa7cf4e83f7d7f502de085fd92ff2d7cb108938b4885e06dc67a8c801",
        "shine-h3-compiler/2.5.0": "4e1c5ca30628f64ba08646d27b4d9de3f3e043db6ce158f6e72afaf712910bd6",
        "shine-h3-compiler/2.6.0": "dc08baffdea4d49c962d9b0979fbdc1da5158ae33e505d6eb693bc431c0b6494",
        "shine-h3-compiler/2.7.0": "dc08baffdea4d49c962d9b0979fbdc1da5158ae33e505d6eb693bc431c0b6494",
        "shine-h3-compiler/2.8.0": "a2cee8e2f60931c23c9f33d3f273ac26796324fa5efa73685e227db555626667",
        "shine-h3-compiler/2.9.0": "cda4cd52ce2a2e88380d36e19beffb9f37cd8ee16ff2c47d08ed04603679c03e",
    },
    "dialogue_oath_music_low": {
        "shine-h3-compiler/2.3.0": "8978e7b90c24890a74b14dbd9a3eb92d3d9c954c0cedfcf9e902b0406163536b",
        "shine-h3-compiler/2.4.0": "8978e7b90c24890a74b14dbd9a3eb92d3d9c954c0cedfcf9e902b0406163536b",
        "shine-h3-compiler/2.5.0": "5e5a6ee85b4b655bcb9b71ac9a3f5aee308355c8de947b58d2041a7e9f6cfe2a",
        "shine-h3-compiler/2.6.0": "a297b27744710331cbe91c187665e9d5ce88b92e6de73aa1f6c31f816727fe47",
        "shine-h3-compiler/2.7.0": "a297b27744710331cbe91c187665e9d5ce88b92e6de73aa1f6c31f816727fe47",
        "shine-h3-compiler/2.8.0": "f2d0f4a7bdd0040e63d3eb6b297e21265e3661cabf04bc29113a59e84156fda2",
        "shine-h3-compiler/2.9.0": "2c1a63ad20f100e2426f21cef48cdb2328a7b90f5677b8f2d2aa97129912d467",
    },
    "dialogue_last_frame_internal_cut": {
        "shine-h3-compiler/2.3.0": "af87055c50c17f23ab17b6fd707ee1400be673bea8fd24ef4e487a9a304ed60c",
        "shine-h3-compiler/2.4.0": "0e155d90d3ea8496c8092e82055f8511098abd0ce736b7167adfccbfb4081bde",
        "shine-h3-compiler/2.5.0": "b24a4a57e1d7f2bf40815e97a1ba6b0eea0072a9a40c83e3f39d2955a4bd0876",
        "shine-h3-compiler/2.6.0": "a46078a6aefbdc51f15e4358b040320b9c0dfd9f08b8d227df2ddae1423c52d5",
        "shine-h3-compiler/2.7.0": "b718e0217ee1510773957d1e58ffabd04afe8965dd9280b54dbbb10bcdfa5faa",
        "shine-h3-compiler/2.8.0": "55a151266d28ce3eac7a0f04f28a2e8bed72bcf46c4c05dcab7ab8ce5fdfff5f",
        "shine-h3-compiler/2.9.0": "4d97335a77954bf9245ee9ccbf2787bf64d9120af13688a0fbfe7f76f18a687a",
    },
    "silent_crane_establishing_cut": {
        "shine-h3-compiler/2.3.0": "58567b088b0531755cc46aa2eb153fb53475cbe792f30cb3f1cd9bc16fc6abf7",
        "shine-h3-compiler/2.4.0": "58567b088b0531755cc46aa2eb153fb53475cbe792f30cb3f1cd9bc16fc6abf7",
        "shine-h3-compiler/2.5.0": "1adc1b3bd0d9efd30bc2bcf8ece6808e4f32dddfad91f813e0990f9caf5aa960",
        "shine-h3-compiler/2.6.0": "e192f6ee649892408235824225e7b22f968d00492bb2e6becb81badfdadc122d",
        "shine-h3-compiler/2.7.0": "8f9fa4c3876a9bcef0e1491a2e9f609cf2c10efd65015f4a28407c1b5317ee94",
        "shine-h3-compiler/2.8.0": "5c695b91a499366aeca823bd91b597cb486a5cd34628e73056d41e50b26e2386",
        "shine-h3-compiler/2.9.0": "e75d9c8d95b142e5a8479943c85cc62e17b3844e657a11f993b9dc60814ea1a5",
    },
    "narrated_keyframe": {
        "shine-h3-compiler/2.3.0": "a24697939a454f5200039c4d4cfbbc1653165b1faa120fc2ad71dcaad14ac347",
        "shine-h3-compiler/2.4.0": "a24697939a454f5200039c4d4cfbbc1653165b1faa120fc2ad71dcaad14ac347",
        "shine-h3-compiler/2.5.0": "a24697939a454f5200039c4d4cfbbc1653165b1faa120fc2ad71dcaad14ac347",
        "shine-h3-compiler/2.6.0": "a24697939a454f5200039c4d4cfbbc1653165b1faa120fc2ad71dcaad14ac347",
        "shine-h3-compiler/2.7.0": "a24697939a454f5200039c4d4cfbbc1653165b1faa120fc2ad71dcaad14ac347",
        "shine-h3-compiler/2.8.0": "bbf6ab80f3562405f17f8939156cc0f350e347677f653f2a4ffbb90cc2b8a005",
        "shine-h3-compiler/2.9.0": "bbf6ab80f3562405f17f8939156cc0f350e347677f653f2a4ffbb90cc2b8a005",
    },
    "audio_reference_continuity": {
        "shine-h3-compiler/2.3.0": "d35e8f3c39506d41daa3c22fec4aa936ac94f6f1ece2376cc34ea9436619b171",
        "shine-h3-compiler/2.4.0": "d35e8f3c39506d41daa3c22fec4aa936ac94f6f1ece2376cc34ea9436619b171",
        "shine-h3-compiler/2.5.0": "d35e8f3c39506d41daa3c22fec4aa936ac94f6f1ece2376cc34ea9436619b171",
        "shine-h3-compiler/2.6.0": "d35e8f3c39506d41daa3c22fec4aa936ac94f6f1ece2376cc34ea9436619b171",
        "shine-h3-compiler/2.7.0": "d35e8f3c39506d41daa3c22fec4aa936ac94f6f1ece2376cc34ea9436619b171",
        "shine-h3-compiler/2.8.0": "d35e8f3c39506d41daa3c22fec4aa936ac94f6f1ece2376cc34ea9436619b171",
        "shine-h3-compiler/2.9.0": "426c9132fc43315156bd3bfccdb84c146d2a76e54a5c2f0f551c5ec5e18b7a03",
    },
    "chinese_facts_scoped_dialogue": {
        "shine-h3-compiler/2.3.0": "795c23067e411a3c72a7dd1c30a5b67d5dd0892e3ebd79965c43e6935d084597",
        "shine-h3-compiler/2.4.0": "795c23067e411a3c72a7dd1c30a5b67d5dd0892e3ebd79965c43e6935d084597",
        "shine-h3-compiler/2.5.0": "795c23067e411a3c72a7dd1c30a5b67d5dd0892e3ebd79965c43e6935d084597",
        "shine-h3-compiler/2.6.0": "795c23067e411a3c72a7dd1c30a5b67d5dd0892e3ebd79965c43e6935d084597",
        "shine-h3-compiler/2.7.0": "795c23067e411a3c72a7dd1c30a5b67d5dd0892e3ebd79965c43e6935d084597",
        "shine-h3-compiler/2.8.0": "234eb29252f53dcb57d213d2b714dcb22754b199da69bc8e6b196a174fc56131",
        "shine-h3-compiler/2.9.0": "f8b85d2c09dcb9f750da4daffc8b91744c55cd177a47e84859b8ee6aac102f0c",
    },
    "silent_no_sound_no_timeline": {
        "shine-h3-compiler/2.3.0": "778ba177e64c8b3728415dc12f3ede2900ffbb48c11fef5d7c003da4e4e62096",
        "shine-h3-compiler/2.4.0": "778ba177e64c8b3728415dc12f3ede2900ffbb48c11fef5d7c003da4e4e62096",
        "shine-h3-compiler/2.5.0": "778ba177e64c8b3728415dc12f3ede2900ffbb48c11fef5d7c003da4e4e62096",
        "shine-h3-compiler/2.6.0": "778ba177e64c8b3728415dc12f3ede2900ffbb48c11fef5d7c003da4e4e62096",
        "shine-h3-compiler/2.7.0": "778ba177e64c8b3728415dc12f3ede2900ffbb48c11fef5d7c003da4e4e62096",
        "shine-h3-compiler/2.8.0": "778ba177e64c8b3728415dc12f3ede2900ffbb48c11fef5d7c003da4e4e62096",
        "shine-h3-compiler/2.9.0": "91170fc198e3d47e387ff2bd0b4e655b0a20dc0ba71464b1240f195620f52465",
    },
    "silent_style_priming": {
        "shine-h3-compiler/2.3.0": "e0ebba7cb9b5e5f3ad72c21853dc111e8f50e3ca7fe0b504d9853d73c76ff71a",
        "shine-h3-compiler/2.4.0": "e0ebba7cb9b5e5f3ad72c21853dc111e8f50e3ca7fe0b504d9853d73c76ff71a",
        "shine-h3-compiler/2.5.0": "e0ebba7cb9b5e5f3ad72c21853dc111e8f50e3ca7fe0b504d9853d73c76ff71a",
        "shine-h3-compiler/2.6.0": "e0ebba7cb9b5e5f3ad72c21853dc111e8f50e3ca7fe0b504d9853d73c76ff71a",
        "shine-h3-compiler/2.7.0": "e0ebba7cb9b5e5f3ad72c21853dc111e8f50e3ca7fe0b504d9853d73c76ff71a",
        "shine-h3-compiler/2.8.0": "e0ebba7cb9b5e5f3ad72c21853dc111e8f50e3ca7fe0b504d9853d73c76ff71a",
        "shine-h3-compiler/2.9.0": "229108a5a81e483a07bebdc4267cf119f8412c8f9cd0c5552414326eafb12c26",
    },
    "silent_chinese_style": {
        "shine-h3-compiler/2.3.0": "8831c382ea9a93d9d63eca0658e89c014382798a6239aa5d646692fbc3c2e08c",
        "shine-h3-compiler/2.4.0": "8831c382ea9a93d9d63eca0658e89c014382798a6239aa5d646692fbc3c2e08c",
        "shine-h3-compiler/2.5.0": "8831c382ea9a93d9d63eca0658e89c014382798a6239aa5d646692fbc3c2e08c",
        "shine-h3-compiler/2.6.0": "8831c382ea9a93d9d63eca0658e89c014382798a6239aa5d646692fbc3c2e08c",
        "shine-h3-compiler/2.7.0": "8831c382ea9a93d9d63eca0658e89c014382798a6239aa5d646692fbc3c2e08c",
        "shine-h3-compiler/2.8.0": "8831c382ea9a93d9d63eca0658e89c014382798a6239aa5d646692fbc3c2e08c",
        "shine-h3-compiler/2.9.0": "7b9008d4e2a6ff4555539f7ce5b492c9ce9940757e5a168f3ac3ea56bc25b12a",
    },
}


def _compile(case: dict, version: str):
    return H3PromptCompiler().compile(
        spec=case["spec"],
        style=case.get("style", STYLE),
        manifest=case["manifest"],
        project_language="Chinese",
        mode_hint=case["mode"],
        compiler_version=version,
    )


def _compile_current(spec: ShotSpec, manifest: list[ReferenceManifestItem], *, style: StyleBible = STYLE,
                     mode: GenerationMode | None = GenerationMode.REF2VA, language: str = "Chinese"):
    return H3PromptCompiler().compile(
        spec=spec, style=style, manifest=manifest, project_language=language, mode_hint=mode,
    )


def _shot_text(compiled) -> str:
    """The section that carries the performance, whichever official order the mode uses."""
    return compiled.sections.get("detailed_description") or compiled.sections["integrated_multimodal_description"]


def _review(compiled, spec: ShotSpec) -> list[dict]:
    labels = set(compiled.labels)
    labels |= {f"<Picture {index}>" for index in range(1, len(labels) + 1)}
    return review_h3_prompt(
        compiled.prompt, compiled.sections, mode=compiled.mode.value, dialogue=spec.dialogue,
        duration_s=spec.duration_target_s, defined_labels=labels,
    )


def _with_window_sound(case_name: str = "silent_vanguard_slam") -> tuple[ShotSpec, list, StyleBible]:
    """A released replay case whose windows now carry a world reaction and a sound.

    The two keys are the only difference from the stored case, so the same spec
    also shows what an older compiler does with keys it never knew.
    """
    case = replay_cases()[case_name]
    payload = case["spec"].model_dump(mode="json")
    payload["timeline"][0]["world_reaction"] = (
        "behind {{C1}} thousands of shield-bearers crouch and lock ranks while warhorses stamp"
    )
    payload["timeline"][0]["sfx"] = (
        "heavy iron blade slamming into hard earth with a deep thud, clanking armor, horses snorting"
    )
    payload["timeline"][1]["sfx"] = "howling desert wind and creaking leather"
    return ShotSpec.model_validate(payload), list(case["manifest"]), case.get("style", STYLE)


SPEC_SNAPSHOT_SHA256 = "0f7826a43031cfa3d94f2ed38f3acd325a16d34c22fc7e322c83ce1346a61d3b"


# --- Every released version replays byte-exactly ---------------------------------


def test_every_released_version_keeps_its_exact_prompt_bytes():
    assert REPLAY_BASELINE, "the replay baseline was never captured"
    assert set(REPLAY_BASELINE) == set(replay_cases())
    assert LEGACY_NARRATIVE_CONTINUITY_V28_COMPILER_VERSION == "shine-h3-compiler/2.8.0"
    assert LEGACY_IMMERSION_FOLEY_V29_COMPILER_VERSION == "shine-h3-compiler/2.9.0"
    assert COMPILER_VERSION == "shine-h3-compiler/2.21.0"
    for name, case in replay_cases().items():
        for version in REPLAY_VERSIONS:
            compiled = _compile(case, version)
            assert compiled.compiler_version == version, (name, version)
            assert compiled.prompt_sha256 == REPLAY_BASELINE[name][version], (name, version)
        current = _compile(case, COMPILER_VERSION)
        assert current.compiler_version == COMPILER_VERSION


def test_the_window_keys_a_290_request_adds_are_invisible_to_an_older_compiler():
    spec, manifest, style = _with_window_sound()
    for version in REPLAY_VERSIONS:
        if version == LEGACY_IMMERSION_FOLEY_V29_COMPILER_VERSION:
            continue
        older = H3PromptCompiler().compile(
            spec=spec, style=style, manifest=manifest, project_language="Chinese",
            mode_hint=GenerationMode.REF2VA, compiler_version=version,
        )
        assert older.prompt_sha256 == REPLAY_BASELINE["silent_vanguard_slam"][version], version


def test_stored_spec_snapshot_is_byte_identical_for_a_shot_without_the_new_window_keys():
    shot = replay_cases()["silent_vanguard_slam"]["spec"]
    dumped = shot.model_dump(mode="json")
    for window in dumped["timeline"]:
        assert list(window) == ["start_s", "end_s", "action", "expression", "camera"]
    assert hashlib.sha256(json.dumps(dumped, ensure_ascii=False).encode()).hexdigest() == SPEC_SNAPSHOT_SHA256
    # The stored JSON form is the same snapshot in pydantic's own serialisation.
    assert shot.model_dump_json() == json.dumps(dumped, ensure_ascii=False, separators=(",", ":"))
    for case in replay_cases().values():
        for window in case["spec"].model_dump(mode="json").get("timeline") or []:
            assert "world_reaction" not in window and "sfx" not in window


def test_a_window_with_the_new_keys_serialises_them_after_the_old_five_and_round_trips():
    spec, _manifest, _style = _with_window_sound()
    first, second = spec.model_dump(mode="json")["timeline"]
    assert list(first) == ["start_s", "end_s", "action", "expression", "camera", "world_reaction", "sfx"]
    assert list(second) == ["start_s", "end_s", "action", "expression", "camera", "sfx"]
    again = ShotSpec.model_validate_json(spec.model_dump_json())
    assert again.model_dump(mode="json") == spec.model_dump(mode="json")
    assert TemporalBeat(start_s=0.0, end_s=1.0, action="x", world_reaction=" ", sfx="").model_dump() == {
        "start_s": 0.0, "end_s": 1.0, "action": "x", "expression": "", "camera": "", "world_reaction": " ",
    }
    with pytest.raises(ValueError):
        TemporalBeat(start_s=0.0, end_s=1.0, action="x", sfx="s" * 301)
    with pytest.raises(ValueError):
        TemporalBeat(start_s=0.0, end_s=1.0, action="x", world_reactions="a typo is still refused")


# --- 2.9.0: the diegetic soundscape of a dialogue-free shot -----------------------


def test_a_dialogue_free_shot_asks_for_a_full_diegetic_soundscape_and_states_its_voice_contract_once():
    case = replay_cases()["silent_vanguard_slam"]
    v29 = _compile(case, LEGACY_IMMERSION_FOLEY_V29_COMPILER_VERSION)
    current = _compile(case, COMPILER_VERSION)
    released = _compile(case, LEGACY_NARRATIVE_CONTINUITY_V28_COMPILER_VERSION)
    description = v29.sections["detailed_description"]
    soundscape = current.sections["overall_soundscape"]

    assert soundscape.startswith(f"{DIEGETIC_SOUNDSCAPE_CONTRACT}: vivid physical Foley, impact acoustics, "
                                 "environmental wind and movement sounds synced to every action.")
    assert "Autumn wind and fluttering war banners." in soundscape
    assert "The scene takes place in a Chinese-language world; this shot has no dialogue." in soundscape
    assert soundscape.count("has no dialogue") == 1
    # 2.8.0 said "non-vocal" three times here and four times when a shot had no ambience,
    # and never said what the track holds.
    assert released.prompt.count("non-vocal") == 3 and "non-vocal" not in current.prompt
    assert _compile(replay_cases()["silent_pullback_last_frame"],
                    LEGACY_NARRATIVE_CONTINUITY_V28_COMPILER_VERSION).prompt.count("non-vocal") == 4
    for suppressive in ("wordless", "without dialogue", "silent context", "stays non-vocal"):
        assert suppressive in released.prompt and suppressive not in current.prompt, suppressive
    assert "Performance and sound:" not in current.sections["detailed_description"]
    assert (
        "Performers act with closed mouths, expressing reactions through gaze, gestures and movement"
        in current.sections["detailed_description"]
    )
    # Everything that is not the soundscape or the style clause in 2.9.0 is the 2.8.0 text.
    assert description.replace(
        "Performers act with closed mouths, expressing reactions through gaze, gestures and movement; every "
        "physical action lands with its full weight and speed, and the world around the performers keeps moving "
        "in step with it.", "",
    ) == released.sections["detailed_description"].replace(
        "Performance and sound: this shot is performed without dialogue; its soundtrack is entirely non-vocal. "
        "Performers act with closed mouths, expressing reactions through gaze, gestures and movement; the "
        "soundtrack stays non-vocal.", "",
    )
    assert has_diegetic_soundscape_contract(current.prompt)
    assert not has_diegetic_soundscape_contract(released.prompt)
    assert _review(current, case["spec"]) == []


def test_the_dialogue_free_soundscape_covers_the_bare_shot_and_keeps_the_language_anchor():
    bare = replay_cases()["silent_no_sound_no_timeline"]
    compiled = _compile(bare, COMPILER_VERSION)
    assert compiled.sections["overall_soundscape"] == (
        f"{DIEGETIC_SOUNDSCAPE_CONTRACT}: vivid physical Foley, impact acoustics, environmental wind and "
        "movement sounds synced to every action. The scene takes place in a Chinese-language world; this shot "
        "has no dialogue."
    )
    priming = replay_cases()["silent_style_priming"]
    compiled = _compile(priming, COMPILER_VERSION)
    # An ambience that assumed dialogue is still cleaned away, and so are the style's priming words.
    assert "original dialogue" not in compiled.prompt and "dialogue breaths" not in compiled.prompt
    assert "Keep diegetic night ambience restrained." in compiled.sections["overall_soundscape"]
    assert "non-vocal" not in compiled.sections["overall_soundscape"]


# --- 2.9.0: world reaction and sound woven into their own seconds ----------------


def test_window_world_reaction_and_sfx_are_woven_into_their_own_seconds():
    spec, manifest, style = _with_window_sound()
    compiled = _compile_current(spec, manifest, style=style)
    description = compiled.sections["detailed_description"]
    released = H3PromptCompiler().compile(
        spec=spec, style=style, manifest=manifest, project_language="Chinese",
        mode_hint=GenerationMode.REF2VA, compiler_version=LEGACY_NARRATIVE_CONTINUITY_V28_COMPILER_VERSION,
    )
    first, second = description.split("From ")[1:]
    assert first.rstrip() == (
        "0.0s to 3.5s, <Subject 1> lifts the modao and drives its blade-tip down into the loess; behind "
        "<Subject 1> thousands of shield-bearers crouch and lock ranks while warhorses stamp; Inner brows lock, "
        "jaw tightens. Sound: heavy iron blade slamming into hard earth with a deep thud, clanking armor, horses "
        "snorting. Slow push in."
    )
    assert second.rstrip() == (
        "3.5s to 8.0s, <Subject 1> presses both hands onto the planted haft and stares across the field; "
        "Nostrils flare in an unbroken stare. Sound: howling desert wind and creaking leather. Push in settles. "
        "The shot settles on <Subject 1> stands over the modao planted in the earth."
    )
    assert "{{C" not in compiled.prompt
    assert "Sound:" not in released.prompt
    # The shot's sounds are repeated once, as a list, in the soundscape.
    assert compiled.sections["overall_soundscape"] == (
        f"{DIEGETIC_SOUNDSCAPE_CONTRACT}: vivid physical Foley, impact acoustics, environmental wind and "
        "movement sounds synced to every action; the sounds of this shot are heavy iron blade slamming into hard "
        "earth with a deep thud, clanking armor, horses snorting, howling desert wind and creaking leather. "
        "Autumn wind and fluttering war banners. The scene takes place in a Chinese-language world; this shot "
        "has no dialogue."
    )
    assert _review(compiled, spec) == []


def _window_prose(description: str) -> list[str]:
    """Every ``From a to b`` performance window of a shot, exactly as written."""
    return ["From " + part for part in description.split("From ")[1:] if part[:1].isdigit()]


def test_a_window_without_world_reaction_or_sfx_reads_exactly_as_released():
    for name, case in replay_cases().items():
        v29 = _shot_text(_compile(case, LEGACY_IMMERSION_FOLEY_V29_COMPILER_VERSION))
        v210 = _shot_text(_compile(case, LEGACY_CAMERA_WORLD_V210_COMPILER_VERSION))
        released = _shot_text(_compile(case, LEGACY_NARRATIVE_CONTINUITY_V28_COMPILER_VERSION))
        if case["spec"].timeline:
            assert _window_prose(v29), name
            assert _window_prose(v210), name
        assert _window_prose(v29) == _window_prose(released), name
        if name != "dialogue_last_frame_internal_cut":
            assert _window_prose(v210) == _window_prose(released), name


def test_vocal_cues_in_window_sound_and_world_reaction_never_reach_the_prompt():
    spec, manifest, style = _with_window_sound()
    payload = spec.model_dump(mode="json")
    payload["timeline"][0]["sfx"] = "soldiers shouting war cries, steel ringing, narrator voice-over, horses neighing"
    payload["timeline"][1]["sfx"] = "a narrator describing the charge, war drums"
    payload["timeline"][0]["world_reaction"] = "men roar and the ranks stamp their shields"
    compiled = _compile_current(ShotSpec.model_validate(payload), manifest, style=style)
    prompt = compiled.prompt.lower()
    for vocal in ("shouting", "war cries", "narrator", "voice-over", "describing", "roar"):
        assert vocal not in prompt, vocal
    assert "sound: steel ringing, horses neighing. slow push in." in prompt
    assert "; the ranks stamp their shields; inner brows lock" in prompt
    assert "sound: war drums. push in settles." in prompt
    assert "the sounds of this shot are steel ringing, horses neighing and war drums." in prompt
    assert _review(compiled, spec) == []


#: The vocabulary the 1.3.0 round found to prime unscripted narration.  The audio
#: contract is a positive description (AGENTS.md): no compiled prompt names a vocal
#: act, and the single voice contract of a dialogue-free 2.9.0 shot says only that
#: the shot has no dialogue.  A shot the user gave a narrator keeps its narrator
#: sentence, so ``narration`` is checked everywhere but there.
PRIMING_VOCABULARY = (
    "voice-over", "whispering", "mumbling", "singing", "humming", "background chatter", "vocals", "lyrics",
    "speech",
)


def test_no_290_prompt_names_a_vocal_act():
    sound_spec, sound_manifest, sound_style = _with_window_sound()
    sounded = {"spec": sound_spec, "manifest": sound_manifest, "style": sound_style, "mode": GenerationMode.REF2VA}
    for name, case in [*replay_cases().items(), ("with_window_sound", sounded)]:
        prompt = _compile(case, COMPILER_VERSION).prompt.lower()
        narrated = any(is_narrator_speaker(line.speaker_id) for line in case["spec"].dialogue)
        for token in (*PRIMING_VOCABULARY, *(() if narrated else ("narration",))):
            assert token not in prompt, (name, token)


def test_window_sound_repeats_each_sound_once_and_stays_a_summary():
    spec, manifest, style = _with_window_sound()
    payload = spec.model_dump(mode="json")
    payload["timeline"] = [
        {"start_s": 0.0, "end_s": 1.0, "action": "a", "expression": "e",
         "sfx": "clanking armor, howling desert wind, war drums, steel ringing, creaking leather, hooves on loess, "
                "distant horns, snapping banners, rolling dust"},
        {"start_s": 1.0, "end_s": 8.0, "action": "b", "expression": "e", "sfx": "clanking armor, war drums"},
    ]
    compiled = _compile_current(ShotSpec.model_validate(payload), manifest, style=style)
    soundscape = compiled.sections["overall_soundscape"]
    assert soundscape.count("clanking armor") == 1 and soundscape.count("war drums") == 1
    listed = soundscape.split("the sounds of this shot are ")[1].split(".")[0]
    assert listed == ("clanking armor, howling desert wind, war drums, steel ringing, creaking leather and "
                      "hooves on loess")
    assert "distant horns" not in soundscape and "distant horns" in compiled.sections["detailed_description"]


def _rulebook_verdict(compiled, spec: ShotSpec, manifest, style: StyleBible) -> list[str]:
    """What the pinned official rule pack says about one compiled prompt (the gate a job runs)."""
    from types import SimpleNamespace

    from shine.h3.compiler import SKILL_SHA256
    from shine.h3.rulebook import (
        PACK_ID,
        H3RulebookRegistry,
        RulePack,
        builtin_manifest,
        digest,
    )

    pack = RulePack(id=PACK_ID, manifest=builtin_manifest(), sha256=digest(builtin_manifest()))
    request = SimpleNamespace(
        compiler_version=compiled.compiler_version, shot_spec=spec, style_snapshot=style,
        reference_manifest=manifest, generation_mode=compiled.mode, project_language="Chinese",
        compiled_prompt=compiled.prompt, prompt_sha256=compiled.prompt_sha256,
        compiled_prompt_sections=compiled.sections, manual_prompt=False, rulepack_id=PACK_ID,
        rulepack_hash=pack.sha256, rule_version=compiled.rule_version, prompt_skill_hash=SKILL_SHA256,
        style_version_id=spec.style_version_id, style_hash=digest(style.model_dump(mode="json")),
        expected_duration_s=spec.duration_target_s,
    )
    report = H3RulebookRegistry().validate(request, pack)
    return [] if report.passed else [str(violation) for violation in report.violations]


def test_the_official_rule_pack_judges_290_exactly_as_it_judged_280():
    """The rule pack is the gate every job runs.  2.9.0 must not newly trip it.

    One replay case (``silent_chinese_style``) hands the compiler a Chinese frozen
    style with no English rendering; the official pack refuses that as CJK outside
    dialogue under every version alike, which is the upstream translation gate's
    job, so the case is held to parity rather than to a clear verdict.
    """
    sound_spec, sound_manifest, sound_style = _with_window_sound()
    sounded = {"spec": sound_spec, "manifest": sound_manifest, "style": sound_style, "mode": GenerationMode.REF2VA}
    for name, case in [*replay_cases().items(), ("with_window_sound", sounded)]:
        style = case.get("style", STYLE)
        now = _rulebook_verdict(_compile(case, COMPILER_VERSION), case["spec"], case["manifest"], style)
        before = _rulebook_verdict(
            _compile(case, LEGACY_NARRATIVE_CONTINUITY_V28_COMPILER_VERSION), case["spec"], case["manifest"], style
        )
        assert now == before, name
        if name != "silent_chinese_style":
            assert now == [], (name, now)
    assert _rulebook_verdict(
        _compile(sounded, LEGACY_NARRATIVE_CONTINUITY_V28_COMPILER_VERSION), sound_spec, sound_manifest, sound_style
    ) == []


def test_a_dialogue_shot_keeps_its_speech_contract_and_gains_foley_under_the_dialogue():
    case = replay_cases()["dialogue_oath_music_low"]
    payload = case["spec"].model_dump(mode="json")
    payload["timeline"][1]["sfx"] = "a fist slamming the modao haft, armor clanking"
    payload["timeline"][1]["world_reaction"] = "rebel ranks shift behind the dust"
    spec = ShotSpec.model_validate(payload)
    compiled = _compile_current(spec, list(case["manifest"]))
    soundscape = compiled.sections["overall_soundscape"]
    assert soundscape == (
        "Foley synced to the on-screen action: a fist slamming the modao haft and armor clanking. Wind over dry "
        "loess and creaking leather. Every voice in this shot speaks Chinese. The only words heard are the "
        "explicitly tagged dialogue lines of this shot, delivered exactly as written at their timed positions; "
        "all other sound stays non-vocal. Any voice or reading described in the story facts or visual "
        "description refers only to these exact lines."
    )
    assert compiled.prompt.count("<d>[Chinese]") == 2
    # The window keeps its own sound as written; the soundscape repeats it once as a list.
    assert "Sound: a fist slamming the modao haft, armor clanking. Push in settles on the eyes." in compiled.prompt
    assert "; rebel ranks shift behind the dust; Jaw snaps on each syllable" in compiled.prompt
    assert _review(compiled, spec) == []
    # Without window sound a dialogue shot's soundscape is the released text.
    assert _compile(case, COMPILER_VERSION).sections["overall_soundscape"] == _compile(
        case, LEGACY_NARRATIVE_CONTINUITY_V28_COMPILER_VERSION
    ).sections["overall_soundscape"]


# --- 2.9.0: the renderer scores no shot ------------------------------------------


@pytest.mark.parametrize("cue", [
    {"music_policy": "low_or_none"}, {"music": "low"}, {"music": "Low war drums building under the charge"},
    {"music": "none"}, {"music": "n/a"}, {},
])
def test_the_renderers_own_music_is_off_whatever_cue_a_shot_carries(cue):
    case = replay_cases()["dialogue_oath_music_low"]
    payload = case["spec"].model_dump(mode="json")
    payload["sound"] = {"ambience": "Wind over dry loess and creaking leather.", **cue}
    spec = ShotSpec.model_validate(payload)
    compiled = _compile_current(spec, list(case["manifest"]))
    assert compiled.sections["non_diegetic_music"] == "N/A"
    assert _compile(case, COMPILER_VERSION).sections["non_diegetic_music"] == "N/A"
    assert "Instrumental only" not in compiled.prompt


@pytest.mark.parametrize("opt_in", ["true", "True", "TRUE"])
def test_an_explicit_opt_in_passes_the_cue_through(opt_in):
    case = replay_cases()["dialogue_oath_music_low"]
    payload = case["spec"].model_dump(mode="json")
    payload["sound"] = {"ambience": "Wind over dry loess.", "music": "Low war drums building under the charge",
                        "music_opt_in": opt_in}
    compiled = _compile_current(ShotSpec.model_validate(payload), list(case["manifest"]))
    assert compiled.sections["non_diegetic_music"] == "Low war drums building under the charge. Instrumental only."


@pytest.mark.parametrize("opt_in", ["false", "1", "yes", " ", ""])
def test_anything_short_of_an_explicit_true_keeps_the_music_off(opt_in):
    case = replay_cases()["dialogue_oath_music_low"]
    payload = case["spec"].model_dump(mode="json")
    payload["sound"] = {"music": "Low war drums building under the charge", "music_opt_in": opt_in}
    assert _compile_current(ShotSpec.model_validate(payload), list(case["manifest"])).sections[
        "non_diegetic_music"] == "N/A"


def test_released_versions_still_expand_their_music_cue():
    case = replay_cases()["dialogue_oath_music_low"]
    released = _compile(case, LEGACY_NARRATIVE_CONTINUITY_V28_COMPILER_VERSION)
    assert released.sections["non_diegetic_music"] == (
        "Sparse low strings at a slow tempo, kept well below the dialogue and fading out before the final frame. "
        "Instrumental only."
    )


# --- 2.9.0: one dense last_frame opening -----------------------------------------


def test_the_last_frame_opening_is_one_dense_anchor_that_keeps_what_matters():
    case = replay_cases()["silent_pullback_last_frame"]
    compiled_v29 = _compile(case, LEGACY_IMMERSION_FOLEY_V29_COMPILER_VERSION)
    compiled_current = _compile(case, COMPILER_VERSION)
    compiled_released = _compile(case, LEGACY_NARRATIVE_CONTINUITY_V28_COMPILER_VERSION)
    v29_desc = compiled_v29.sections["detailed_description"]
    current = compiled_current.sections["detailed_description"]
    released = compiled_released.sections["detailed_description"]
    sentence = "At 0.0s, " + v29_desc.split("At 0.0s, ")[1].split(". In frame:")[0]
    expected_anchor = (
        "At 0.0s, continue directly from <Picture 2> (the preceding shot's final frame): the same color grading, "
        "exposure, framing, posture, gaze and held props, with each performer on the same side of fixed set "
        "landmarks; time moves strictly forward with no rewind, replayed motion, reset lighting or prop appearing "
        "without a visible continuous motion"
    )
    assert sentence == expected_anchor
    # 2.10.0 keeps the exact same dense 0.0s anchor followed by camera-first framing before In frame:.
    assert expected_anchor in current
    assert (
        current.index(expected_anchor)
        < current.index("Low-angle medium shot opening on the planted blade")
        < current.index("In frame:")
    )
    released_sentence = "At 0.0s, " + released.split("At 0.0s, ")[1].split(". In frame:")[0]
    assert len(sentence.split()) < 60 < len(released_sentence.split())
    for anchor in ("0.0s", "<Picture 2>", "color grading", "exposure", "framing", "posture", "gaze", "held props",
                   "same side of fixed set landmarks", "strictly forward", "rewind", "replayed motion",
                   "reset lighting", "prop appearing without a visible continuous motion"):
        assert anchor in sentence, anchor
    # The reference sections keep their wording in 2.9.0; 2.21.0 updated subject/retention to "when visible".
    for section in ("subject_definitions", "summary", "retention_analysis"):
        assert compiled_v29.sections[section] == compiled_released.sections[section], section
    assert compiled_current.sections["summary"] == compiled_released.sections["summary"]
    assert "identity reference for the first listed performer" in compiled_current.sections["subject_definitions"]
    assert v29_desc.split(". In frame:")[1] == released.split(". In frame:")[1]


def test_a_shot_naming_its_predecessor_by_id_gets_the_same_dense_anchor():
    case = replay_cases()["silent_pullback_last_frame"]
    payload = case["spec"].model_dump(mode="json")
    compiled = _compile_current(ShotSpec.model_validate(payload), [case["manifest"][0], case["manifest"][2]])
    assert ("At 0.0s, continue directly from the approved final frame of shot S04: the same color grading, exposure, "
            "framing, posture, gaze and held props") in compiled.sections["detailed_description"]
    assert _review(compiled, case["spec"]) == []


# --- The post-render audio boundary reads the contract from the frozen prompt -----


def _tone_mp4(path) -> bytes | None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    subprocess.run(
        [ffmpeg, "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", "testsrc=size=128x128:rate=24:duration=2",
         "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ac", "2", "-ar", "48000", str(path)],
        check=True,
    )
    return path.read_bytes()


def _peak_volume_db(ffmpeg: str, data: bytes, path) -> float:
    path.write_bytes(data)
    probe = subprocess.run(
        [ffmpeg, "-hide_banner", "-nostdin", "-i", str(path), "-af", "volumedetect", "-f", "null", "-"],
        capture_output=True, text=True, check=False,
    )
    match = re.search(r"max_volume:\s*(-?[\d.]+)\s*dB", probe.stderr)
    assert match is not None, probe.stderr[-400:]
    return float(match.group(1))


def test_the_audio_boundary_keeps_a_diegetic_render_and_still_mutes_every_other_dialogue_free_render(tmp_path):
    case = replay_cases()["silent_vanguard_slam"]
    current = _compile(case, COMPILER_VERSION)
    released = _compile(case, LEGACY_NARRATIVE_CONTINUITY_V28_COMPILER_VERSION)
    raw = _tone_mp4(tmp_path / "tone.mp4")
    if raw is None:
        pytest.skip("ffmpeg is not installed")
    ffmpeg = shutil.which("ffmpeg")
    # The same render, judged by what its frozen prompt asked for.
    kept = enforce_h3_render_audio_contract(raw, prompt_text=current.prompt, dialogue=(), ffmpeg_path=ffmpeg)
    muted = enforce_h3_render_audio_contract(raw, prompt_text=released.prompt, dialogue=(), ffmpeg_path=ffmpeg)
    unknown = enforce_h3_render_audio_contract(raw, prompt_text="", dialogue=(), ffmpeg_path=ffmpeg)
    assert kept == raw
    assert _peak_volume_db(ffmpeg, muted, tmp_path / "muted.mp4") <= -60.0
    assert _peak_volume_db(ffmpeg, unknown, tmp_path / "unknown.mp4") <= -60.0
    assert _peak_volume_db(ffmpeg, raw, tmp_path / "raw.mp4") > -40.0
    # Speech still wins wherever it is authorized.
    spoken = replay_cases()["dialogue_oath_music_low"]
    spoken_prompt = _compile(spoken, LEGACY_NARRATIVE_CONTINUITY_V28_COMPILER_VERSION).prompt
    assert enforce_h3_render_audio_contract(raw, prompt_text=spoken_prompt, ffmpeg_path=ffmpeg) == raw
    assert enforce_h3_render_audio_contract(
        raw, prompt_text="", dialogue=[{"text": "今日之战"}], ffmpeg_path=ffmpeg
    ) == raw


def test_seven_stage_poll_reads_the_contract_from_the_prompt_that_actually_ran(tmp_path):
    from types import SimpleNamespace

    from shine.comfy.provider import ComfyUIRenderService

    raw = _tone_mp4(tmp_path / "tone.mp4")
    if raw is None:
        pytest.skip("ffmpeg is not installed")
    ffmpeg = shutil.which("ffmpeg")
    case = replay_cases()["silent_vanguard_slam"]

    def poll(prompt: str, *, speech_allowed: bool | None = None) -> bytes:
        """Poll one finished render whose graph carried ``prompt``.

        ``speech_allowed`` is the verdict ``submit_prepared`` cached at submit time;
        ``None`` leaves it uncached so poll() recovers the verdict from the history record.
        """
        client = SimpleNamespace(
            history=lambda pid: {
                pid: {
                    "prompt": [0, pid, {"31": {"inputs": {"prompt": prompt}}}, {}, []],
                    "outputs": {"9": {"videos": [{"filename": "out.mp4", "subfolder": "", "type": "output"}]}},
                }
            },
            view=lambda *_a, **_kw: raw,
        )
        service = ComfyUIRenderService(client, tmp_path, ffmpeg_path=ffmpeg)
        if speech_allowed is not None:
            service._speech_allowed_by_prompt_id["pid-1"] = speech_allowed
        result = service.poll("pid-1")
        assert result.status == "completed" and result.content is not None
        return result.content

    current = _compile(case, COMPILER_VERSION).prompt
    released = _compile(case, LEGACY_NARRATIVE_CONTINUITY_V28_COMPILER_VERSION).prompt
    # A 2.9.0 render is kept whether the verdict was cached or recovered from history.
    assert poll(current, speech_allowed=False) == raw
    assert poll(current) == raw
    assert _peak_volume_db(ffmpeg, poll(released, speech_allowed=False), tmp_path / "released.mp4") <= -60.0
    # A history record with no readable prompt text proves nothing: the track is muted.
    bare = SimpleNamespace(
        history=lambda pid: {pid: {"outputs": {"9": {"videos": [{"filename": "out.mp4", "subfolder": "",
                                                                 "type": "output"}]}}}},
        view=lambda *_a, **_kw: raw,
    )
    service = ComfyUIRenderService(bare, tmp_path, ffmpeg_path=ffmpeg)
    service._speech_allowed_by_prompt_id["pid-1"] = False
    muted = service.poll("pid-1").content
    assert _peak_volume_db(ffmpeg, muted, tmp_path / "bare.mp4") <= -60.0


# --- The Foley sanitizer ---------------------------------------------------------


@pytest.mark.parametrize("note", [
    "Heavy iron blade slamming into hard earth with a deep thud, clanking armor, howling desert wind, "
    "and horses snorting.",
    "horses neighing, snorting, thunderous hooves, steel ringing, blade slamming into earth, war drums, "
    "billowing dust rush",
    "the roar of ten thousand hooves, war drums",
    "wind screams, timbers groan, armor clanking",
    "battle horns, snapping banners, rolling dust, fire crackling",
])
def test_physical_and_animal_sound_passes_through_unchanged(note):
    assert sanitize_foley_sfx_text(note) == note


@pytest.mark.parametrize(("note", "expected"), [
    ("heavy iron blade slamming into earth, soldiers shouting war cries, howling desert wind",
     "heavy iron blade slamming into earth, howling desert wind"),
    ("A soldier shouts as the blade rings free", "the blade rings free"),
    ("Steel rings and men roar while dust rolls past", "Steel rings, dust rolls past"),
    ("narrator voice-over describing the charge", ""),
    ("the roar of the crowd, drums", "drums"),
    ("howling desert wind and singing steel with singing soldiers", "howling desert wind and singing steel"),
    ("The soldiers' roar mixes with howling wind", "howling wind"),
    ("chanting and the roar of hooves. Drums.  Men yell.", "the roar of hooves. Drums"),
    ("screaming eagles, cry of hawks, battle cries", "screaming eagles, cry of hawks"),
    ("babbling brook, babbling crowd", "babbling brook"),
    ("deep grunts, groaning leather, gasping breath", "groaning leather, gasping breath"),
    ('soldiers yell "Charge!" and shields clash', "shields clash"),
    ("soldiers cheering under the voice-over; drums", "drums"),
    ("Mandarin dialogue under wind", "wind"),
    ("  spaced   out   text  ", "spaced out text"),
    ("", ""),
    (None, ""),
])
def test_a_vocal_cue_drops_only_its_own_clause(note, expected):
    assert sanitize_foley_sfx_text(note) == expected


def test_the_contract_is_read_from_the_prompt_text_and_nothing_else():
    assert has_diegetic_soundscape_contract(f"x {DIEGETIC_SOUNDSCAPE_CONTRACT}: y")
    assert not has_diegetic_soundscape_contract("Full, dynamic diegetic soundscape")
    assert not has_diegetic_soundscape_contract(DIEGETIC_SOUNDSCAPE_CONTRACT.lower())
    assert not has_diegetic_soundscape_contract(None)
