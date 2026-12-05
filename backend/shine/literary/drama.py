"""The drama layer between a novel and the storyboard (V4, Layers 1 and 2).

A novel's prose is not a shooting script.  Psychology, summary and narration
cannot be filmed, and a paragraph of reported speech cannot be spoken inside one
H3 shot.  So a scene is turned into a structured drama scene script BEFORE the
storyboard crew reads it, and the numbers that decide whether a line can be
spoken are the server's, never the model's.

This module is the deterministic half of that layer.  It owns no state, calls no
model and writes nothing: the model writes a ``DramaSceneScript`` or a
``SeriesArchitecture`` proposal through the ordinary crew dispatcher, and
everything here reads a payload as a plain dict.

One fact, one verdict, one executor:

* **speech time** is computed here from the characters of a line at a natural
  pace; a line or a beat that cannot be spoken inside its window is refused by
  name before any shot exists;
* **scene budgets** are the confirmed per-episode seconds shared out by the
  dramatic weight the architecture gave each scene, so the writer aims for a
  length instead of a landing gate cutting the tail of an episode;
* **the creative text** of a scene script is rendered by one function, so the
  storyboard crew and the source-range verifier can never read two versions.
"""

from __future__ import annotations

import copy
import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from shine.h3.narrator import is_narrator_speaker
from shine.materialprep.pacing import FilmProfileSpec, resolve_film_profile

# --- Numbers the server owns ----------------------------------------------------

#: Default Mandarin pace in spoken characters per second for untagged beats.
#: It is the default profile's number; every other profile carries its own.
SPEECH_CHARS_PER_SECOND = 4.2
_FAST_SPEECH_ENERGIES = ("erupt", "pressure")
_SLOW_SPEECH_ENERGIES = ("calm", "aftermath", "turn_pause")
#: The published rates of the default profile.  A profile that speaks at another
#: pace scales them by the same proportion, so the fast/slow contrast survives.
_FAST_SPEECH_RATE = 4.6
_SLOW_SPEECH_RATE = 3.5
#: The shortest a spoken line lasts, however few its characters.
MIN_LINE_SECONDS = 1.2
#: All the lines of one beat together; a beat carries at most this much speech.
#: It is the floor of :func:`max_beat_speech_seconds`, which is the one verdict
#: every stage reads — never this constant on its own.
MAX_BEAT_SPEECH_SECONDS = 8.5
#: The pause between two lines of one beat.  The action a beat shows around its
#: speech, the longest one line and the lowest dialogue density are the film
#: profile's, read through :func:`resolve_film_profile`.
LINE_GAP_SECONDS = 0.4
#: A scene is never asked for less than one render segment.
MIN_SCENE_SECONDS = 4.0

TIME_OF_DAY_LABELS = {
    "dawn": "清晨", "day": "白天", "dusk": "黄昏", "night": "夜晚",
    "late_night": "深夜", "unspecified": "时间未定",
}
TRANSITIONS = (
    "episode_open", "continuous_time", "same_day_later", "time_jump",
    "location_switch", "flashback_in", "flashback_out",
)
_BRIDGE_REQUIRED_TRANSITIONS = frozenset({
    "continuous_time", "same_day_later", "time_jump",
    "location_switch", "flashback_in", "flashback_out",
})
_ORIENTATION_TRANSITIONS = frozenset({
    "episode_open", "time_jump", "location_switch", "flashback_in",
})
_CONFLICT_MODES = frozenset({"dialogue", "action", "hybrid"})

#: Verbs of an inner state.  Nothing here can be photographed: a beat that uses
#: one has not been dramatized, it has been summarised.  Emotions a performer
#: can show (fear, resolve) are deliberately absent: "she steps back, afraid"
#: is filmable, "she is afraid of what she will remember" is not.
_INNER_STATE = re.compile(
    r"心想|暗想|心中想|心里想|内心|心底|心头|想起|回忆起|回忆着|回忆|记得|意识到|明白到|"
    r"知道|感到|觉得|认为|以为|思绪|念头"
)
_SPOKEN_CHARACTERS = re.compile(r"\s")

#: V5.1 L0 deterministic checks: unfilmable on-screen text/calligraphy, static
#: talking-head pingpong, staging privacy/sightline conflicts, and unacknowledged
#: public reveals.
_UNFILMABLE_ON_SCREEN_TEXT = re.compile(
    r"浮现[^\n。！？；]{0,16}字|毛笔字|书法大字|行书大字|楷书大字|金字大书|血字浮现|文字浮现|"
    r"书页上写着|页面上写着|纸上写着|画面上写着|空中浮现[^\n。！？；]{0,12}(?:字|文字|题词|诗句)|"
    r"屏幕[^\n。！？；]{0,12}字幕|打(?:出|上)[^\n。！？；]{0,8}字幕|画面[^\n。！？；]{0,8}字幕|"
    r"片名|题字|字幕打出|大字打出|满屏[^\n。！？；]{0,8}字"
)
_DYNAMIC_BLOCKING_OR_PROP_CHANGE = re.compile(
    r"走进|走出|走向|走近|走过|走来|走去|走开|走回|走下|走上|迈|跨|冲|跑|奔|退|后退|上前|逼近|靠近|"
    r"转身离|离开|起身|站起|坐下|跪|蹲下|扑|推|拉|踹|关|锁|掀|拿|取|递|抛|扔|丢|接|抓|夺|抢|拔|抽|"
    r"收|举|挥|按|拍|摔|砸|倒|点|吹|掏|塞|翻|撕|烧|泼|捡|拾|打开|合上|放下|端|提|背|扶|推门|敲门|"
    r"进门|出门|入内|绕"
)
_OPEN_SIGHTLINE_BREACH = re.compile(
    r"敞开(?:的)?(?:大)?窗(?:口|户)?(?:前|旁|外)?[^\n。！？；]{0,12}(?:密谋|低语|商议|交谈|对视|直视)|"
    r"当着[^\n。！？；]{1,8}(?:的面|面前)|"
    r"在[^\n。！？；]{1,8}(?:眼前|面前|注视下|眼皮底下)(?:密谋|低语|商议|交谈|密谈|露出|亮出|现出|伸出|展开)"
)
_AUDIENCE_ONLY_EXPOSURE = re.compile(
    r"当面|面对面|四目相对|正面(?:对视|直视|面对|目睹|看见)|"
    r"当着[^\n。！？；]{1,8}(?:的面|面前)|举到[^\n。！？；]{1,10}(?:眼前|面前)|"
    r"伸到[^\n。！？；]{1,10}(?:眼前|面前)|亮出[^\n。！？；]{0,12}递给|"
    r"递给[^\n。！？；]{1,8}(?:看|瞧)|递到[^\n。！？；]{1,10}(?:眼前|面前)"
)
_CONCEALMENT_CUE = re.compile(
    r"背对|背过身|转身背|藏在袖|袖中|袖下|桌下|遮挡|屏风后|未(?:看见|察觉|发觉)|没(?:看见|察觉|发觉)|毫无察觉"
)
_DIRECT_WITNESS_VERB = re.compile(r"直视|目睹|看清|盯住")
_WITNESS_REACTION_CUE = re.compile(
    r"一震|猛地|骤然|脸色(?:大变|骤变|一变|惨白|发白|煞白)|瞳孔(?:骤缩|一缩|微缩|放大)|"
    r"倒抽|倒吸|僵住|愣住|怔住|呆住|屏住呼吸|呼吸一滞|手一抖|手抖|抖落|颤抖|"
    r"失手|打翻|摔落|掉落|脱手|后退|踉跄|跌坐|惊呼|惊叫|骇然|惊愕|惊恐|惊慌|"
    r"大惊|错愕|瞪大(?:双)?眼|睁大(?:双)?眼|眼神骤紧|眉头紧锁|捂住(?:嘴|口)|抽身|缩回手|猛然抬头|浑身一僵"
)
_CONCEALED_FRONT_CONFLICT = re.compile(r"当面|面对面|四目相对|正面(?:对视|直视)")

#: Non-blocking L0 antipitfall checks (P0 / v2.14): cross-batch lazy references
#: and overloaded action chains inside short <=5s beats.
_CROSS_BATCH_REFERENCE = re.compile(
    r"承接上一段|承接上一镜|延续上一段|延续上一镜|接着上一段|接着上一镜|接上一段|接上一镜|"
    r"为下一段|为下一镜|如上所述|同上段|同上镜|"
    r"\b(?:previous\s+shot|previous\s+clip|continuing\s+from\s+the\s+previous|"
    r"from\s+the\s+last\s+clip|for\s+the\s+next\s+clip|leave\s+room\s+for\s+the\s+next)\b",
    flags=re.IGNORECASE,
)
_SEQUENTIAL_ACTION_CONNECTOR = re.compile(
    r"(?:先(?![生前后天])|接着|然后|随后|紧接着|随即|而后|最后|再(?=[\u4e00-\u9fff])|又(?=[\u4e00-\u9fff])|"
    r"\b(?:first|then|next|afterwards?|finally)\b)",
    flags=re.IGNORECASE,
)
_ACTION_CLAUSE_SPLIT = re.compile(r"[，,、；;。！？!?]+")
SHORT_BEAT_OVERLOAD_SECONDS = 5.0

_BEAT_SCOPED_REFUSAL_CODES = frozenset({
    "DRAMA_UNFILMABLE_ON_SCREEN_TEXT",
    "DRAMA_STATIC_PINGPONG",
    "DRAMA_STAGING_ISOLATION_CONFLICT",
    "DRAMA_PUBLIC_REVEAL_NO_REACTION",
    "DRAMA_LINE_TOO_LONG",
    "DRAMA_BEAT_SPEECH_TOO_LONG",
    "DRAMA_VISIBLE_CHARACTER_OMITTED",
    "DRAMA_ACTION_MISSING",
    "DRAMA_LINE_EMPTY",
    "DRAMA_NARRATION_FORBIDDEN",
})


def _rate_for(profile: FilmProfileSpec, published_rate: float) -> float:
    """One energy tier's rate under a profile that may speak at another pace."""
    if profile.speech_chars_per_second == SPEECH_CHARS_PER_SECOND:
        return published_rate
    return round(profile.speech_chars_per_second * published_rate / SPEECH_CHARS_PER_SECOND, 3)


def speech_rate_for_energy(
    beat_energy: str | None,
    film_profile: str | FilmProfileSpec | None = None,
) -> float:
    """Natural spoken characters per second for the source beat."""
    profile = resolve_film_profile(film_profile)
    if beat_energy in _FAST_SPEECH_ENERGIES:
        return _rate_for(profile, _FAST_SPEECH_RATE)
    if beat_energy in _SLOW_SPEECH_ENERGIES:
        return _rate_for(profile, _SLOW_SPEECH_RATE)
    return profile.speech_chars_per_second


def max_beat_speech_seconds(film_profile: str | FilmProfileSpec | None = None) -> float:
    """The one verdict on how much speech one beat may carry.

    A beat's ceiling may never be tighter than the longest single line its
    profile allows: a line that already passed ``DRAMA_LINE_TOO_LONG`` must not
    be killed by the beat gate on the very next check.  So the published 8.5s
    stays the floor (the default drama's 6.5s line window is narrower, which is
    why its behaviour is unchanged) and a profile whose line window is longer —
    a documentary's 9.0s — raises the beat ceiling with it.
    """
    return max(MAX_BEAT_SPEECH_SECONDS, resolve_film_profile(film_profile).max_line_seconds)


def speech_pacing_guidance(film_profile: str | FilmProfileSpec | None = None) -> str:
    """Project the same timing facts into the writer and director briefs."""
    profile = resolve_film_profile(film_profile)
    fast = "/".join(_FAST_SPEECH_ENERGIES)
    slow = "/".join(_SLOW_SPEECH_ENERGIES)
    return (
        "The server estimates speech by dividing the line's character count by the beat's rate: "
        f"{fast} at {speech_rate_for_energy(_FAST_SPEECH_ENERGIES[0], profile):g} chars/s, "
        f"{slow} at {speech_rate_for_energy(_SLOW_SPEECH_ENERGIES[0], profile):g} chars/s, "
        f"and other beats at {speech_rate_for_energy(None, profile):g} chars/s. "
        f"Each line takes at least {MIN_LINE_SECONDS:g}s. "
    )


def filmability_iron_rules_guidance() -> str:
    """Single source of truth for the four concise shootability iron rules."""
    return (
        "Shootability iron rules (apply to every beat): "
        "(1) Short-beat action cap: a short beat (<=5s) holds at most 1-2 visible core actions; "
        "split longer chains across adjacent beats. "
        "(2) Self-contained opening: every beat's posture and held props stand on their own; "
        "never write cross-batch lazy references such as '承接上一段', '延续上一镜', '如上', or '为下一段留白'. "
        "(3) Positive physical wording: describe visible states positively (e.g. '空荡石阶', '赤手垂落' "
        "instead of bare negations like '没有行人', '手里没拿东西'), "
        "avoiding metaphorical verbs and exact finger counts. "
        "(4) Named entities: refer to established characters and persistent held props by their exact registered "
        "names in openings and key actions, never degrading them to vague labels like '一道人影' or '某男子'. "
    )


def spoken_seconds(
    text: str,
    *,
    beat_energy: str | None = None,
    film_profile: str | FilmProfileSpec | None = None,
) -> float:
    """Seconds a line lasts at a natural pace: its characters over the rate.

    Punctuation counts: a comma or an ellipsis is a pause the performer takes.
    """
    profile = resolve_film_profile(film_profile)
    return max(MIN_LINE_SECONDS, _spoken_char_count(text) / speech_rate_for_energy(beat_energy, profile))


def beat_speech_seconds(beat: dict[str, Any], *, film_profile: str | FilmProfileSpec | None = None) -> float:
    profile = resolve_film_profile(film_profile)
    energy = beat.get("beat_energy")
    return sum(
        (spoken_seconds(str(line.get("text") or ""), beat_energy=energy, film_profile=profile)
         for line in beat.get("spoken_lines") or [] if isinstance(line, dict)),
        0.0,
    )


def beat_seconds(beat: dict[str, Any], *, film_profile: str | FilmProfileSpec | None = None) -> float:
    """The screen time one beat takes: its action, plus its speech with a breath between lines."""
    profile = resolve_film_profile(film_profile)
    lines = [line for line in (beat.get("spoken_lines") or []) if isinstance(line, dict) and line.get("text")]
    speech = beat_speech_seconds(beat, film_profile=profile) + LINE_GAP_SECONDS * max(0, len(lines) - 1)
    return round(profile.beat_action_seconds + speech, 2)


def scene_seconds(payload: dict[str, Any], *, film_profile: str | FilmProfileSpec | None = None) -> float:
    """The screen time a whole drama scene script asks for."""
    profile = resolve_film_profile(film_profile)
    return round(sum(beat_seconds(beat, film_profile=profile)
                     for beat in payload.get("beats") or [] if isinstance(beat, dict)), 2)


# --- The L0 verdict on one scene ------------------------------------------------


@dataclass
class DramaVerdict:
    """What a drama scene script gets refused for, and what is only reported.

    ``refusals`` are the deterministic gate: any one of them sends the answer
    back to the writer.  ``warnings`` never block; they are stored with the
    scene so a person can see what the server chose not to trust.
    """

    refusals: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)

    @property
    def accepted(self) -> bool:
        return not self.refusals

    def first_code(self) -> str | None:
        return self.refusals[0]["code"] if self.refusals else None


def _spoken_char_count(text: str) -> int:
    return len(_SPOKEN_CHARACTERS.sub("", text or ""))


def check_drama_scene(
    payload: dict[str, Any],
    *,
    cast: tuple[str, ...] | list[str] = (),
    locations: tuple[str, ...] | list[str] = (),
    transition: str | None = None,
    narration_level: str | None = None,
    dialogue_ratio_percent: int | None = None,
    scene_budget_seconds: float | None = None,
    scene_conflict_mode: str = "dialogue",
    film_profile: str | FilmProfileSpec | None = None,
) -> DramaVerdict:
    """The zero-token verdict on one drama scene script.

    Speech that cannot fit its window, forbidden/excessive narration, sparse
    dialogue under non-zero ratio, and missing transition bridges are refused by
    name.  Inner states, unestablished cast, and weak openings are reported as
    non-blocking warnings.

    Every threshold and every switch is read from the film profile, so a
    documentary is not judged by a drama's numbers.  A caller that names
    nothing gets the default profile, which is exactly the behaviour this gate
    had before profiles existed.
    """
    profile = resolve_film_profile(film_profile)
    verdict = DramaVerdict()
    location = str(payload.get("location") or "").strip()
    if not location:
        verdict.refusals.append({"code": "DRAMA_LOCATION_MISSING"})
    elif locations and location not in set(locations):
        verdict.refusals.append({"code": "DRAMA_LOCATION_UNKNOWN", "location": location})
    beats = [beat for beat in payload.get("beats") or [] if isinstance(beat, dict)]
    if not beats:
        verdict.refusals.append({"code": "DRAMA_BEATS_MISSING"})
    if (profile.require_entry_bridge and transition in _BRIDGE_REQUIRED_TRANSITIONS
            and not str(payload.get("entry_bridge") or "").strip()):
        # Any scene joining a previous scene (continuous or non-continuous jump)
        # must state how it bridges or anchors the transition.
        verdict.refusals.append({"code": "DRAMA_ENTRY_BRIDGE_MISSING", "transition": transition})
    known = set(cast)
    effective_narration = (
        narration_level if narration_level in {"none", "low", "high"} else profile.default_narration_level
    )
    effective_ratio = (
        profile.default_dialogue_ratio
        if dialogue_ratio_percent is None or isinstance(dialogue_ratio_percent, bool)
        else int(dialogue_ratio_percent)
    )
    conflict_mode = scene_conflict_mode if scene_conflict_mode in _CONFLICT_MODES else "dialogue"

    narration_lines_count = 0
    narration_chars = 0
    dialogue_char_lengths: list[int] = []
    spoken_beats_count = 0
    forbidden_narration_hits: list[dict[str, Any]] = []
    pingpong_run_beats: list[int] = []
    pingpong_run_chars: set[str] | None = None
    pingpong_run_isolation: str | None = None

    def _flush_pingpong_run() -> None:
        nonlocal pingpong_run_beats, pingpong_run_chars, pingpong_run_isolation
        if len(pingpong_run_beats) >= 3 and pingpong_run_chars:
            verdict.refusals.append({
                "code": "DRAMA_STATIC_PINGPONG",
                "beat": pingpong_run_beats[0],
                "beats": list(pingpong_run_beats),
                "characters": sorted(pingpong_run_chars),
                "run_length": len(pingpong_run_beats),
            })
        pingpong_run_beats = []
        pingpong_run_chars = None
        pingpong_run_isolation = None

    for beat_index, beat in enumerate(beats):
        action_text = str(beat.get("visible_action") or "").strip()
        if not action_text:
            verdict.refusals.append({"code": "DRAMA_ACTION_MISSING", "beat": beat_index})
        else:
            on_screen_text = _UNFILMABLE_ON_SCREEN_TEXT.search(action_text)
            if on_screen_text:
                verdict.refusals.append({
                    "code": "DRAMA_UNFILMABLE_ON_SCREEN_TEXT",
                    "beat": beat_index,
                    "matched": on_screen_text.group(0),
                })
        beat_has_non_empty_line = False
        non_empty_lines: list[tuple[str, int]] = []
        energy = beat.get("beat_energy")
        for line_index, line in enumerate(beat.get("spoken_lines") or []):
            if not isinstance(line, dict):
                continue
            speaker = str(line.get("speaker") or "").strip()
            text = str(line.get("text") or "")
            if not text.strip():
                verdict.refusals.append({"code": "DRAMA_LINE_EMPTY", "beat": beat_index, "line": line_index})
                continue
            beat_has_non_empty_line = True
            char_count = _spoken_char_count(text)
            non_empty_lines.append((speaker, char_count))
            if is_narrator_speaker(speaker):
                narration_lines_count += 1
                narration_chars += char_count
                if effective_narration == "none":
                    forbidden_narration_hits.append({
                        "code": "DRAMA_NARRATION_FORBIDDEN",
                        "beat": beat_index,
                        "line": line_index,
                        "speaker": speaker,
                    })
            else:
                dialogue_char_lengths.append(char_count)
            seconds = spoken_seconds(text, beat_energy=energy, film_profile=profile)
            if seconds > profile.max_line_seconds + 1e-9:
                verdict.refusals.append({
                    "code": "DRAMA_LINE_TOO_LONG", "beat": beat_index, "line": line_index,
                    "characters": char_count,
                    "seconds": round(seconds, 2),
                    "max_characters": int(profile.max_line_seconds * speech_rate_for_energy(energy, profile)),
                })
        if beat_has_non_empty_line:
            spoken_beats_count += 1
        speech_seconds = beat_speech_seconds(beat, film_profile=profile)
        if speech_seconds > max_beat_speech_seconds(profile) + 1e-9:
            verdict.refusals.append({
                "code": "DRAMA_BEAT_SPEECH_TOO_LONG", "beat": beat_index,
                "seconds": round(speech_seconds, 2),
                "max_seconds": max_beat_speech_seconds(profile),
            })
        inner = _INNER_STATE.search(action_text)
        if inner:
            verdict.warnings.append({
                "code": "DRAMA_INNER_STATE_REPORTED", "beat": beat_index, "word": inner.group(0),
            })
        cross_ref = _CROSS_BATCH_REFERENCE.search(action_text)
        if cross_ref:
            verdict.warnings.append({
                "code": "CROSS_BATCH_REFERENCE_DETECTED",
                "beat": beat_index,
                "matched": cross_ref.group(0),
            })
        est_beat_s = beat_seconds(beat, film_profile=profile)
        if action_text and est_beat_s <= SHORT_BEAT_OVERLOAD_SECONDS + 1e-9:
            seq_connectors = _SEQUENTIAL_ACTION_CONNECTOR.findall(action_text)
            action_clauses = [
                clause.strip()
                for clause in _ACTION_CLAUSE_SPLIT.split(action_text)
                if clause.strip() and _DYNAMIC_BLOCKING_OR_PROP_CHANGE.search(clause)
            ]
            if len(seq_connectors) >= 3 or len(action_clauses) >= 4:
                verdict.warnings.append({
                    "code": "BEAT_ACTION_OVERLOAD",
                    "beat": beat_index,
                    "seconds": est_beat_s,
                    "sequential_connectors": len(seq_connectors),
                    "action_clauses": len(action_clauses),
                })
        beat_chars = {
            name.strip()
            for name in beat.get("characters") or []
            if isinstance(name, str) and name.strip()
        }
        non_narrator_beat_chars = {name for name in beat_chars if not is_narrator_speaker(name)}
        for name in beat.get("characters") or []:
            cleaned = name.strip() if isinstance(name, str) else ""
            if cleaned and not is_narrator_speaker(cleaned) and known and cleaned not in known:
                verdict.warnings.append({"code": "DRAMA_CHARACTER_UNESTABLISHED", "beat": beat_index,
                                         "character": cleaned})
        isolation = str(beat.get("staging_isolation") or "shared_space")
        reveal_vis = str(beat.get("reveal_visibility") or "none")

        # Static short-dialogue pingpong detection (consecutive >=3 beats).
        if (
            profile.check_static_pingpong
            and len(non_empty_lines) == 1
            and not is_narrator_speaker(non_empty_lines[0][0])
            and non_empty_lines[0][1] <= 10
            and action_text
            and _DYNAMIC_BLOCKING_OR_PROP_CHANGE.search(action_text) is None
        ):
            participants = non_narrator_beat_chars or (
                {non_empty_lines[0][0]} if non_empty_lines[0][0] else set()
            )
            if participants and participants == pingpong_run_chars and isolation == pingpong_run_isolation:
                pingpong_run_beats.append(beat_index)
            elif participants:
                _flush_pingpong_run()
                pingpong_run_beats = [beat_index]
                pingpong_run_chars = participants
                pingpong_run_isolation = isolation
            else:
                _flush_pingpong_run()
        else:
            _flush_pingpong_run()

        # Staging isolation & audience-only reveal sightline checks.
        isolation_conflict_reason: str | None = None
        isolation_outsider: str | None = None
        if isolation == "separate_subzone":
            if _OPEN_SIGHTLINE_BREACH.search(action_text):
                isolation_conflict_reason = "separate_subzone_sightline_breach"
            else:
                for member in known:
                    if len(member) < 2 or is_narrator_speaker(member) or member in beat_chars:
                        continue
                    if member in action_text:
                        isolation_conflict_reason = f"outsider_in_separate_subzone:{member}"
                        isolation_outsider = member
                        break
        elif isolation == "concealed_observer":
            if _CONCEALED_FRONT_CONFLICT.search(action_text) and _CONCEALMENT_CUE.search(action_text) is None:
                isolation_conflict_reason = "concealed_observer_frontal_exposure"
        if isolation_conflict_reason is None and reveal_vis == "audience_only":
            if _AUDIENCE_ONLY_EXPOSURE.search(action_text):
                isolation_conflict_reason = "audience_only_exposed_to_witness"
            elif (
                len(non_narrator_beat_chars) >= 2
                and _DIRECT_WITNESS_VERB.search(action_text)
                and _CONCEALMENT_CUE.search(action_text) is None
            ):
                isolation_conflict_reason = "audience_only_direct_witness"
        if isolation_conflict_reason is not None:
            verdict.refusals.append({
                "code": "DRAMA_STAGING_ISOLATION_CONFLICT",
                "beat": beat_index,
                "staging_isolation": isolation,
                "reveal_visibility": reveal_vis,
                "reason": isolation_conflict_reason,
                **({"outsider": isolation_outsider} if isolation_outsider else {}),
            })

        # Public reveal with >=2 on-screen characters must elicit a visible reaction
        # within the reveal beat itself or the immediately following beat.
        if (
            beat.get("beat_type") == "reveal"
            and reveal_vis == "public"
            and len(non_narrator_beat_chars) >= 2
        ):
            next_beat = beats[beat_index + 1] if beat_index + 1 < len(beats) else None
            next_action = str(next_beat.get("visible_action") or "") if isinstance(next_beat, dict) else ""
            has_reaction = bool(
                _WITNESS_REACTION_CUE.search(action_text)
                or (isinstance(next_beat, dict) and next_beat.get("beat_type") == "reaction")
                or (next_action and _WITNESS_REACTION_CUE.search(next_action))
            )
            if not has_reaction:
                verdict.refusals.append({
                    "code": "DRAMA_PUBLIC_REVEAL_NO_REACTION",
                    "beat": beat_index,
                    "characters": sorted(non_narrator_beat_chars),
                    **({"next_beat": beat_index + 1} if beat_index + 1 < len(beats) else {}),
                })

        # A known cast member explicitly named in visible_action must be listed
        # in beat.characters; omitting an on-screen bystander caused downstream
        # shots to render a two-person description with only one bound subject.
        # Off-screen narrator names are exempt from beat.characters.
        # (Under separate_subzone an uninvolved outsider is already flagged above
        # as DRAMA_STAGING_ISOLATION_CONFLICT.)
        if isolation != "separate_subzone":
            for member in known:
                if len(member) < 2 or is_narrator_speaker(member) or member in beat_chars:
                    continue
                if member in action_text:
                    verdict.refusals.append({
                        "code": "DRAMA_VISIBLE_CHARACTER_OMITTED",
                        "beat": beat_index,
                        "character": member,
                    })

    _flush_pingpong_run()
    verdict.refusals.extend(forbidden_narration_hits)

    total_spoken_chars = narration_chars + sum(dialogue_char_lengths)
    if effective_narration == "low" and narration_lines_count > 0:
        max_narration_lines = 1 if len(beats) <= 2 else 2
        narration_ratio = (narration_chars / total_spoken_chars) if total_spoken_chars > 0 else 0.0
        ratio_exceeded = effective_ratio != 0 and narration_ratio > profile.max_low_narration_ratio + 1e-9
        if narration_lines_count > max_narration_lines or ratio_exceeded:
            verdict.refusals.append({
                "code": "DRAMA_NARRATION_RATIO_EXCEEDED",
                "narration_lines": narration_lines_count,
                "max_narration_lines": max_narration_lines,
                "narration_chars": narration_chars,
                "total_spoken_chars": total_spoken_chars,
                "narration_ratio_percent": round(narration_ratio * 100, 1),
                "max_ratio_percent": int(profile.max_low_narration_ratio * 100),
            })

    if effective_ratio != 0 and len(beats) >= 3:
        avg_dialogue_chars = (
            round(sum(dialogue_char_lengths) / len(dialogue_char_lengths), 1)
            if dialogue_char_lengths else 0.0
        )
        if conflict_mode == "action":
            min_spoken_beats = max(1, math.ceil(len(beats) * 0.25))
            sparse = spoken_beats_count < min_spoken_beats
            min_avg_chars = 0.0
        else:
            capped_ratio = min(max(effective_ratio, 0), 65)
            min_spoken_beats = max(2, math.ceil(len(beats) * capped_ratio / 100.0))
            min_avg_chars = profile.min_avg_dialogue_chars
            sparse = (spoken_beats_count < min_spoken_beats) or (avg_dialogue_chars < min_avg_chars)
        if sparse:
            verdict.refusals.append({
                "code": "DRAMA_DIALOGUE_TOO_SPARSE",
                "scene_conflict_mode": conflict_mode,
                "beats_total": len(beats),
                "spoken_beats": spoken_beats_count,
                "min_spoken_beats": min_spoken_beats,
                "dialogue_lines": len(dialogue_char_lengths),
                "avg_dialogue_chars": avg_dialogue_chars,
                "min_avg_dialogue_chars": min_avg_chars,
                "target_ratio_percent": effective_ratio,
                **(
                    {"scene_budget_seconds": scene_budget_seconds}
                    if scene_budget_seconds is not None else {}
                ),
            })

    if beats and transition in _ORIENTATION_TRANSITIONS:
        first_lines = [
            line for line in (beats[0].get("spoken_lines") or [])
            if isinstance(line, dict) and str(line.get("text") or "").strip()
        ]
        if not first_lines:
            verdict.warnings.append({
                "code": "DRAMA_ORIENTATION_WEAK",
                "beat": 0,
                "transition": transition,
            })

    return verdict


# --- Scene budgets --------------------------------------------------------------


def scene_budgets(architecture: dict[str, Any] | None, plan: dict[str, Any]) -> dict[str, float]:
    """The writing budget of every scene, in seconds.

    Each episode's confirmed ``target_seconds`` is shared among its scenes by
    the dramatic weight the architecture gave them, so a scene carries the
    episode's goal as a length to write to.  The numbers are the server's: the
    architecture only ranks the scenes, and its weights are normalised here.  A
    scene the architecture did not rank weighs like every other unranked scene;
    with no architecture at all the budget is an even share.
    """
    weights: dict[str, float] = {}
    for slot in (architecture or {}).get("scene_slots") or []:
        if not isinstance(slot, dict):
            continue
        try:
            weight = float(slot.get("weight") or 0)
        except (TypeError, ValueError):
            weight = 0.0
        # Any positive weight ranks as given; only a missing or unusable one
        # falls back to "like every other unranked scene".
        weights[str(slot.get("production_section_id") or "")] = weight if weight > 0 else 1.0
    budgets: dict[str, float] = {}
    for episode in plan.get("episodes") or []:
        section_ids = [str(section_id) for section_id in episode.get("section_ids") or []]
        shares = [weights.get(section_id, 1.0) for section_id in section_ids]
        total = sum(shares) or float(len(section_ids)) or 1.0
        target = float(plan.get("target_seconds") or 0)
        for section_id, share in zip(section_ids, shares, strict=True):
            budgets[section_id] = round(max(MIN_SCENE_SECONDS, target * share / total), 1)
    return budgets


# --- Architecture coverage ------------------------------------------------------


def architecture_refusals(architecture: dict[str, Any], plan: dict[str, Any]) -> list[dict[str, Any]]:
    """Why an architecture cannot serve the confirmed plan, if it cannot.

    The plan is the person's decision: every episode and every section of it
    must be addressed exactly once, and every scene must stand in a registered
    place.  An answer that invents, drops or repeats one of them is refused.
    """
    refusals: list[dict[str, Any]] = []
    names = [str(entry.get("name") or "").strip() for entry in architecture.get("locations") or []
             if isinstance(entry, dict)]
    registered = {name for name in names if name}
    if not registered:
        refusals.append({"code": "ARCHITECTURE_LOCATIONS_MISSING"})
    elif len(names) != len(registered):
        refusals.append({"code": "ARCHITECTURE_LOCATION_REPEATED"})
    expected_episodes = [str(episode.get("episode_id")) for episode in plan.get("episodes") or []]
    blueprint_ids = [str(entry.get("episode_id") or "") for entry in architecture.get("episodes") or []
                     if isinstance(entry, dict)]
    if sorted(blueprint_ids) != sorted(expected_episodes):
        refusals.append({"code": "ARCHITECTURE_EPISODE_COVERAGE",
                         "missing": sorted(set(expected_episodes) - set(blueprint_ids)),
                         "unknown": sorted(set(blueprint_ids) - set(expected_episodes))})
    expected_sections = [str(section_id) for episode in plan.get("episodes") or []
                         for section_id in episode.get("section_ids") or []]
    slots = [entry for entry in architecture.get("scene_slots") or [] if isinstance(entry, dict)]
    slot_ids = [str(slot.get("production_section_id") or "") for slot in slots]
    if sorted(slot_ids) != sorted(expected_sections):
        refusals.append({"code": "ARCHITECTURE_SCENE_COVERAGE",
                         "missing": sorted(set(expected_sections) - set(slot_ids)),
                         "unknown": sorted(set(slot_ids) - set(expected_sections))})
    unknown_places = sorted({str(slot.get("location") or "") for slot in slots
                             if str(slot.get("location") or "") not in registered})
    if unknown_places:
        refusals.append({"code": "ARCHITECTURE_LOCATION_UNKNOWN", "locations": unknown_places})
    for slot in slots:
        if str(slot.get("transition_from_prev") or "") not in TRANSITIONS:
            refusals.append({"code": "ARCHITECTURE_TRANSITION_UNKNOWN",
                             "production_section_id": slot.get("production_section_id")})
    return refusals


def scene_slot(architecture: dict[str, Any] | None, production_section_id: str) -> dict[str, Any] | None:
    for slot in (architecture or {}).get("scene_slots") or []:
        if isinstance(slot, dict) and str(slot.get("production_section_id")) == str(production_section_id):
            return slot
    return None


def episode_blueprint(architecture: dict[str, Any] | None, episode_id: str) -> dict[str, Any] | None:
    for entry in (architecture or {}).get("episodes") or []:
        if isinstance(entry, dict) and str(entry.get("episode_id")) == str(episode_id):
            return entry
    return None


# --- The creative text of one scene ---------------------------------------------


def drama_scene_text(payload: dict[str, Any], section: dict[str, Any] | None = None) -> str:
    """Render one drama scene script as the text the storyboard crew reads.

    The only rendering: the queue and the source-range verifier both call it.
    Spoken lines are written as ``说话方：台词`` on their own line, so a later
    beat breakdown finds every line verbatim and the cast of a beat is read
    from the same text the action is.
    """
    section = section or {}
    order = section.get("order", "?")
    title = section.get("title") or payload.get("title") or ""
    when = TIME_OF_DAY_LABELS.get(str(payload.get("time_of_day") or "unspecified"), "时间未定")
    weather = str(payload.get("weather_atmosphere") or "").strip()
    lines = [f"第{order}场 {title}".rstrip(), f"场景：{payload.get('location') or ''}（{when}）"
             + (f"，{weather}" if weather else "")]
    entry = str(payload.get("entry_bridge") or "").strip()
    if entry:
        lines.append(f"（承接上一场）{entry}")
    for index, beat in enumerate(payload.get("beats") or [], start=1):
        if not isinstance(beat, dict):
            continue
        action = str(beat.get("visible_action") or "").strip()
        lines.append(f"{index}. {action}" if action else f"{index}.")
        for line in beat.get("spoken_lines") or []:
            if not isinstance(line, dict) or not str(line.get("text") or "").strip():
                continue
            emotion = str(line.get("emotion") or "").strip()
            speaker = str(line.get("speaker") or "").strip()
            if emotion:
                lines.append(f"（{speaker}，{emotion}）")
            lines.append(f"{speaker}：{str(line['text']).strip()}")
    exit_state = str(payload.get("exit_state") or "").strip()
    if exit_state:
        lines.append(f"（本场收尾）{exit_state}")
    return "\n".join(lines)


def architecture_brief(outline: dict[str, Any], plan: dict[str, Any], document_text: str,
                       *, brief_limit: int = 20_000) -> str:
    """What the architect reads besides the plan: an excerpt of every scene.

    The plan itself (episodes, section ids, titles) reaches the architect once,
    as ``production_context.plan``; the brief adds only what the plan cannot
    hold — the prose of each section, shortened to fit the request.  Ids are
    never shortened, so an excerpt can always be told apart from its neighbour.
    """
    sections = {str(row.get("production_section_id")): row for row in outline.get("production_sections") or []}
    wanted = [str(section_id) for episode in plan.get("episodes") or []
              for section_id in episode.get("section_ids") or []]
    head = ("【各场原文摘录】每条以 production_section_id 开头，后接该场原文的开头部分；"
            "集与场次的归属、顺序和标题见 production_context.plan。\n")
    room = max(0, brief_limit - len(head) - 40 * len(wanted))
    per_section = max(80, room // max(1, len(wanted)))
    excerpts = []
    for section_id in wanted:
        row = sections.get(section_id) or {}
        start, end = int(row.get("start_offset") or 0), int(row.get("end_offset") or 0)
        text = document_text[start:end].replace("\n", " ")
        excerpts.append(f"{section_id}：{text[:per_section]}")
    return (head + "\n".join(excerpts))[:brief_limit]


# --- The server's verdict on what the model wrote --------------------------------


def _film_profile_of(context: dict[str, Any] | None) -> str | None:
    """The film profile a verified context carries, when it names one.

    The context is rebuilt from the confirmed outline by
    ``story.verified_production_context``, so this reads the one fact and never
    a second copy of it.
    """
    if not isinstance(context, dict):
        return None
    value = context.get("film_profile")
    if not value:
        production = context.get("production_context")
        value = production.get("film_profile") if isinstance(production, dict) else None
    return value if isinstance(value, str) and value.strip() else None


def scene_verdict(
    payload: dict[str, Any],
    context: dict[str, Any],
    *,
    film_profile: str | FilmProfileSpec | None = None,
) -> DramaVerdict:
    """``check_drama_scene`` against the verified context of one scene.

    The cast and the registered places are read from the same verified
    production context the writer read, so the verdict and the prompt can
    never disagree about who and what exists.  The film profile is the
    context's own fact unless a caller names one explicitly.
    """
    production = context.get("production_context") or {}
    cast = [name.strip() for character in production.get("characters") or [] if isinstance(character, dict)
            for name in (character.get("name"), character.get("entity_id"))
            if isinstance(name, str) and name.strip()]
    locations = [str(entry.get("name")) for entry in production.get("locations") or []
                 if isinstance(entry, dict) and entry.get("name")]
    slot = production.get("scene_slot") or {}
    raw_narration = context.get("narration_level")
    narration_level = raw_narration if raw_narration in {"none", "low", "high"} else None
    raw_ratio = context.get("dialogue_ratio_percent")
    dialogue_ratio = (
        int(raw_ratio) if isinstance(raw_ratio, int) and not isinstance(raw_ratio, bool) else None
    )
    raw_mode = slot.get("scene_conflict_mode")
    conflict_mode = raw_mode if raw_mode in _CONFLICT_MODES else "dialogue"
    return check_drama_scene(
        payload,
        cast=cast,
        locations=locations,
        transition=slot.get("transition_from_prev"),
        narration_level=narration_level,
        dialogue_ratio_percent=dialogue_ratio,
        scene_budget_seconds=production.get("scene_budget_seconds"),
        scene_conflict_mode=conflict_mode,
        film_profile=film_profile if film_profile is not None else _film_profile_of(context),
    )


def architecture_verdict(payload: dict[str, Any], context: dict[str, Any]) -> list[dict[str, Any]]:
    """``architecture_refusals`` against the confirmed plan the architect was given."""
    return architecture_refusals(payload, (context.get("production_context") or {}).get("plan") or {})


def drama_server_fields(payload: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """What the server writes into a scene the model wrote.

    The model writes the scene; where it came from, which architecture ranks
    it, how long it is and the one rendering of it the storyboard crew will
    read are the server's.  Nothing here changes a word of the scene.
    """
    production = context.get("production_context") or {}
    span = production.get("source_offsets") or {}
    slot = production.get("scene_slot") or {}
    seconds = scene_seconds(payload, film_profile=_film_profile_of(context))
    budget = production.get("scene_budget_seconds")
    warnings = list(scene_verdict(payload, context).warnings)
    if budget:
        if seconds > budget * 1.25:
            warnings.append({"code": "DRAMA_SCENE_OVER_BUDGET", "seconds": seconds, "budget_seconds": budget})
        elif seconds < budget * 0.75:
            warnings.append({"code": "DRAMA_SCENE_UNDER_BUDGET", "seconds": seconds, "budget_seconds": budget})
    return {
        "production_section_id": production.get("production_section_id"),
        "episode_id": production.get("episode_id"),
        "source_offsets": {"start_offset": span.get("start_offset"), "end_offset": span.get("end_offset"),
                           "merged_section_ids": sorted(span.get("merged_section_ids") or [])},
        "outline_sha256": production.get("outline_sha256"),
        "plan_sha256": production.get("plan_sha256"),
        "architecture_artifact_id": production.get("architecture_artifact_id"),
        "architecture_sha256": production.get("architecture_sha256"),
        "scene_slot": slot,
        "scene_budget_seconds": budget,
        "scene_seconds": seconds,
        "warnings": warnings,
        "text": drama_scene_text(payload, production.get("section")),
    }


# --- V5.1 Decoupled Step 1B (Script Supervisor), Local Repair, Concurrency & Memory ---


def build_drama_narrative_spine(context: dict[str, Any]) -> dict[str, Any]:
    """Compact read-only narrative spine shared with Step 1B supervisor & local repair."""
    production = context.get("production_context") or {}
    ep_bp = production.get("episode_blueprint") if isinstance(production.get("episode_blueprint"), dict) else {}
    slot = production.get("scene_slot") if isinstance(production.get("scene_slot"), dict) else {}
    prev_scene = production.get("previous_scene") if isinstance(production.get("previous_scene"), dict) else {}
    prev_exit = (
        str(prev_scene.get("exit_state") or "").strip()
        or str(production.get("previous_scene_expected_exit_state") or "").strip()
    )
    cast = [
        str(ch.get("name") or ch.get("entity_id") or "").strip()
        for ch in (production.get("characters") or [])
        if isinstance(ch, dict) and str(ch.get("name") or ch.get("entity_id") or "").strip()
    ][:12]
    memory = context.get("memory") if isinstance(context.get("memory"), dict) else {}
    return {
        "episode_blueprint": {
            "opening_hook": ep_bp.get("opening_hook") or "",
            "climax_beat": ep_bp.get("climax_beat") or "",
            "cliffhanger": ep_bp.get("cliffhanger") or "",
        },
        "scene_slot": {
            "production_section_id": slot.get("production_section_id") or "",
            "location": slot.get("location") or "",
            "dramatic_goal": slot.get("dramatic_goal") or "",
            "transition_from_prev": slot.get("transition_from_prev") or "",
            "viewer_must_know": list(slot.get("viewer_must_know") or []),
            "expected_exit_state": slot.get("expected_exit_state") or "",
        },
        "previous_scene_exit_state": prev_exit,
        "cast": cast,
        "active_memory_facts": str(memory.get("facts") or ""),
    }


def apply_beat_annotation_patch(
    payload: dict[str, Any],
    patch: Any,
) -> tuple[dict[str, Any], list[str]]:
    """Merge Step 1B Script Supervisor annotations onto a writer draft without rewriting prose."""
    from shine.agents.crew_salvage import parse_with_salvage
    from shine.agents.film_contracts import BeatAnnotationPatch

    if isinstance(patch, BeatAnnotationPatch):
        parsed, notes = patch, []
    else:
        parsed, notes = parse_with_salvage(patch, BeatAnnotationPatch)
    working = copy.deepcopy(payload)
    beats = working.get("beats") or []
    for item in parsed.annotations:
        if not (0 <= item.beat_index < len(beats)) or not isinstance(beats[item.beat_index], dict):
            continue
        beat = beats[item.beat_index]
        if item.staging_isolation is not None:
            beat["staging_isolation"] = item.staging_isolation
        if item.reveal_visibility is not None:
            beat["reveal_visibility"] = item.reveal_visibility
        if item.prop_anchors is not None:
            beat["prop_anchors"] = dict(item.prop_anchors)
    return working, notes


def flagged_repair_windows(
    verdict: DramaVerdict,
    beat_count: int,
) -> list[tuple[int, int, list[dict[str, Any]]]] | None:
    """Return merged [start, end] beat windows when every refusal is beat-scoped and partial."""
    if not verdict.refusals or beat_count <= 1:
        return None
    spans: list[tuple[int, int, dict[str, Any]]] = []
    for refusal in verdict.refusals:
        code = str(refusal.get("code") or "")
        if code not in _BEAT_SCOPED_REFUSAL_CODES:
            return None
        raw_beats = refusal.get("beats")
        if isinstance(raw_beats, list) and raw_beats:
            indices = [int(i) for i in raw_beats if isinstance(i, int) and 0 <= i < beat_count]
        elif isinstance(refusal.get("beat"), int) and 0 <= refusal["beat"] < beat_count:
            indices = [int(refusal["beat"])]
        else:
            return None
        if not indices:
            return None
        spans.append((min(indices), max(indices), refusal))
    if not spans:
        return None
    spans.sort(key=lambda item: (item[0], item[1]))
    merged: list[tuple[int, int, list[dict[str, Any]]]] = []
    cur_s, cur_e, first_ref = spans[0]
    cur_refs = [first_ref]
    for s, e, ref in spans[1:]:
        if s <= cur_e + 1:
            cur_e = max(cur_e, e)
            cur_refs.append(ref)
        else:
            merged.append((cur_s, cur_e, cur_refs))
            cur_s, cur_e, cur_refs = s, e, [ref]
    merged.append((cur_s, cur_e, cur_refs))
    covered = sum(e - s + 1 for s, e, _ in merged)
    if covered >= beat_count:
        return None
    return merged


def build_local_repair_payload(
    payload: dict[str, Any],
    windows: list[tuple[int, int, list[dict[str, Any]]]],
    context: dict[str, Any],
) -> dict[str, Any]:
    """Build targeted repair context containing only offending beat slices +-1 context beat."""
    beats = payload.get("beats") or []
    window_items = []
    for start, end, refusals in windows:
        window_items.append({
            "start_index": start,
            "end_index": end,
            "before_context": copy.deepcopy(beats[start - 1]) if start > 0 else None,
            "target_beats": copy.deepcopy(beats[start : end + 1]),
            "after_context": copy.deepcopy(beats[end + 1]) if end + 1 < len(beats) else None,
            "refusals": refusals,
        })
    return {
        "location": payload.get("location") or "",
        "time_of_day": payload.get("time_of_day") or "unspecified",
        "narrative_spine": build_drama_narrative_spine(context),
        "windows": window_items,
    }


def apply_local_repair_patch(
    payload: dict[str, Any],
    patch: Any,
    allowed_windows: list[tuple[int, int, list[dict[str, Any]]]],
) -> dict[str, Any]:
    """Apply DramaLocalRepairPatch strictly inside allowed_windows; untouched beats stay byte-identical."""
    from shine.agents.crew_salvage import parse_with_salvage
    from shine.agents.film_contracts import DramaLocalRepairPatch

    if isinstance(patch, DramaLocalRepairPatch):
        parsed = patch
    else:
        parsed, _ = parse_with_salvage(patch, DramaLocalRepairPatch)
    allowed_set = {(s, e) for s, e, _ in allowed_windows}
    seen: set[tuple[int, int]] = set()
    ordered = sorted(parsed.patches, key=lambda item: (item.start_index, item.end_index))
    prev_end = -1
    for item in ordered:
        key = (item.start_index, item.end_index)
        if key not in allowed_set or key in seen or item.start_index <= prev_end:
            raise ValueError("LOCAL_REPAIR_OUT_OF_SCOPE")
        seen.add(key)
        prev_end = item.end_index
    working = copy.deepcopy(payload)
    beats = list(working.get("beats") or [])
    for item in sorted(parsed.patches, key=lambda p: p.start_index, reverse=True):
        replacements = [b.model_dump(mode="json") for b in item.replacement_beats]
        beats[item.start_index : item.end_index + 1] = replacements
    working["beats"] = beats
    return working


def run_drama_supervisor_and_local_repair(
    payload: dict[str, Any],
    context: dict[str, Any],
    *,
    call_supervisor: Callable[[str, dict[str, Any], dict[str, Any]], Any] | None = None,
    call_local_repair: Callable[[str, dict[str, Any], dict[str, Any]], Any] | None = None,
) -> tuple[dict[str, Any], DramaVerdict, dict[str, Any]]:
    """Step 1B Script Supervisor patch + L0 verdict + targeted beat-window repair.

    Supervisor errors never block a writer draft; local repair only adopts a patch
    when every repaired window stays in scope and the re-checked verdict passes.
    """
    from shine.agents.crew_prompts import (
        drama_local_repair_prompt,
        script_supervisor_annotation_prompt,
    )
    from shine.agents.film_contracts import BeatAnnotationPatch, DramaLocalRepairPatch

    working = copy.deepcopy(payload)
    meta: dict[str, Any] = {
        "supervisor_status": "skipped",
        "local_repair_status": "not_needed",
        "salvage_notes": [],
    }
    if call_supervisor is not None:
        supervisor_payload = {
            "narrative_spine": build_drama_narrative_spine(context),
            "draft": {
                "location": working.get("location") or "",
                "time_of_day": working.get("time_of_day") or "unspecified",
                "beats": [
                    {
                        "beat_index": idx,
                        "beat_type": beat.get("beat_type") or "action",
                        "visible_action": beat.get("visible_action") or "",
                        "characters": list(beat.get("characters") or []),
                        "spoken_lines": list(beat.get("spoken_lines") or []),
                    }
                    for idx, beat in enumerate(working.get("beats") or [])
                    if isinstance(beat, dict)
                ],
            },
        }
        try:
            raw_patch = call_supervisor(
                script_supervisor_annotation_prompt(),
                supervisor_payload,
                BeatAnnotationPatch.model_json_schema(),
            )
            working, sup_notes = apply_beat_annotation_patch(working, raw_patch)
            meta["supervisor_status"] = "applied"
            if sup_notes:
                meta["salvage_notes"].extend(sup_notes)
        except Exception as exc:  # noqa: BLE001 - non-blocking Step 1B fallback
            meta["supervisor_status"] = "fallback"
            meta["supervisor_error"] = str(exc)[:160]

    verdict = scene_verdict(working, context)
    if verdict.accepted or call_local_repair is None:
        return working, verdict, meta

    windows = flagged_repair_windows(verdict, len(working.get("beats") or []))
    if not windows:
        meta["local_repair_status"] = "ineligible"
        return working, verdict, meta

    meta["repair_windows"] = [{"start": s, "end": e} for s, e, _ in windows]
    repair_payload = build_local_repair_payload(working, windows, context)
    try:
        raw_repair = call_local_repair(
            drama_local_repair_prompt(_film_profile_of(context)),
            repair_payload,
            DramaLocalRepairPatch.model_json_schema(),
        )
        candidate = apply_local_repair_patch(working, raw_repair, windows)
        rechecked = scene_verdict(candidate, context)
        if rechecked.accepted:
            meta["local_repair_status"] = "repaired"
            return candidate, rechecked, meta
        meta["local_repair_status"] = "fallback"
        meta["local_repair_refusal"] = rechecked.first_code()
    except Exception as exc:  # noqa: BLE001 - fall back to authoritative L0 refusal
        meta["local_repair_status"] = "fallback"
        meta["local_repair_error"] = str(exc)[:160]
    return working, verdict, meta


def plan_episode_drama_batches(
    scene_slots: list[dict[str, Any]],
    episode_section_ids: list[str],
) -> list[list[str]]:
    """Partition an episode's scenes into concurrent waves using expected_exit_state boundaries.

    Scene 0 starts Wave 0. Scene k >= 1 joins Wave 0 iff its transition is not
    ``continuous_time`` AND scene k-1 carries a non-empty ``expected_exit_state``;
    otherwise it waits in a serial wave after scene k-1.
    """
    if not episode_section_ids:
        return []
    slots_by_id = {
        str(slot.get("production_section_id")): slot
        for slot in scene_slots
        if isinstance(slot, dict) and slot.get("production_section_id")
    }
    waves: list[list[str]] = [[episode_section_ids[0]]]
    prev_wave = 0
    for idx in range(1, len(episode_section_ids)):
        sid = episode_section_ids[idx]
        prev_sid = episode_section_ids[idx - 1]
        cur_slot = slots_by_id.get(sid) or {}
        prev_slot = slots_by_id.get(prev_sid) or {}
        can_join_wave0 = (
            cur_slot.get("transition_from_prev") != "continuous_time"
            and bool(str(prev_slot.get("expected_exit_state") or "").strip())
        )
        target_wave = 0 if can_join_wave0 else prev_wave + 1
        while len(waves) <= target_wave:
            waves.append([])
        waves[target_wave].append(sid)
        prev_wave = target_wave
    return [wave for wave in waves if wave]


def extract_drama_scene_observations(
    payload: dict[str, Any],
    context: dict[str, Any],
) -> list[Any]:
    """Deterministically extract up to 8 candidate StoryMemory observations from a finalized scene."""
    from shine.literary.memory import Observation

    location = str(payload.get("location") or "").strip()
    observations: list[Observation] = []
    seen: set[tuple[str, str]] = set()
    scene_chars: list[str] = []

    def _add(obs: Observation) -> None:
        if len(observations) >= 8:
            return
        key = (obs.kind, obs.statement)
        if key in seen or not obs.statement.strip():
            return
        seen.add(key)
        observations.append(obs)

    for beat in payload.get("beats") or []:
        if not isinstance(beat, dict):
            continue
        beat_chars = [
            str(c).strip()
            for c in (beat.get("characters") or [])
            if isinstance(c, str) and c.strip() and not is_narrator_speaker(c.strip())
        ]
        for c in beat_chars:
            if c not in scene_chars:
                scene_chars.append(c)
        action = str(beat.get("visible_action") or "").strip()
        prop_anchors = beat.get("prop_anchors") if isinstance(beat.get("prop_anchors"), dict) else {}
        for prop, spot in prop_anchors.items():
            prop_name = str(prop).strip()
            spot_name = str(spot).strip()
            if not prop_name or not spot_name:
                continue
            subjects = list(dict.fromkeys([s for s in [prop_name, location, *beat_chars[:2]] if s]))[:8]
            _add(Observation(
                kind="clue",
                subjects=subjects,
                statement=f"道具锚点：{prop_name}位于{spot_name}" + (f"（{location}）" if location else ""),
                visibility={"scope": "audience_known"},
                dimensions=["clue"],
            ))
        isolation = str(beat.get("staging_isolation") or "shared_space")
        reveal_vis = str(beat.get("reveal_visibility") or "none")
        if isolation == "separate_subzone" or reveal_vis == "audience_only":
            subjects = (beat_chars[:4] or ([location] if location else []))[:8]
            _add(Observation(
                kind="foreshadow",
                subjects=subjects,
                statement=f"知情边界：{action[:120]}",
                visibility={"scope": "characters_known", "holders": beat_chars[:6]},
                dimensions=["foreshadow"],
            ))
        if beat.get("beat_type") == "reveal" and reveal_vis == "public":
            subjects = (beat_chars[:4] or ([location] if location else []))[:8]
            _add(Observation(
                kind="clue",
                subjects=subjects,
                statement=f"公开揭示：{action[:120]}",
                visibility={"scope": "audience_known"},
                dimensions=["clue", "mainline"],
            ))

    exit_state = str(payload.get("exit_state") or "").strip()
    if exit_state:
        subjects = list(dict.fromkeys([s for s in [location, *scene_chars[:4]] if s]))[:8]
        _add(Observation(
            kind="clue",
            subjects=subjects,
            statement=(f"场末状态（{location}）：" if location else "场末状态：") + exit_state[:160],
            visibility={"scope": "audience_known"},
            dimensions=["clue"],
        ))
    return observations
