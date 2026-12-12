"""Comprehensive P1–P5 behavior tests for Shine MV lyrics alignment & singer binding.

Covers pure timing/alignment/clustering contracts AND real SQLite ledger,
idempotency, local candidate verdict, compiler 1.3.0 vs 1.4.0, Worker
lifecycle/recovery, derived-file ownership, and non-blocking manual fallback.
"""

from __future__ import annotations

import hashlib
import json
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from itertools import product
from pathlib import Path
from threading import Barrier
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from shine.comfyops.models import ResourceLease
from shine.h3.compiler import H3PromptCompiler
from shine.media.output_layout import _referenced_paths
from shine.models import AgentTaskRecord, utcnow
from shine.mv import MV_COMPILER_VERSION, MV_COMPILER_VERSION_PERFORMANCE
from shine.mv.audio_analysis import (
    active_mv_audio_task,
    advance_mv_audio_analysis,
    cancel_mv_audio_analysis,
    queue_mv_audio_analysis,
)
from shine.mv.lyrics_alignment import (
    AudioSampleMapping,
    aggregate_words_to_lines,
    analysis_seconds_to_master_sample,
    assign_lyrics_to_chunks,
    canonicalize_music_performance,
    match_chunk_words_to_tokens,
    merge_chunk_word_alignments,
    normalize_lyrics_for_alignment,
    parse_lrc_document,
    plan_audio_chunks,
    project_master_span_to_render_window,
)
from shine.mv.models import MVMusicAnalysis, MVProject, MVSegment, MVTimelineRevision
from shine.mv.service import (
    get_mv_workspace_overview,
    resolve_mv_performance,
    save_timeline_segments,
    update_mv_settings,
)
from shine.mv.singer_analysis import (
    CAMPPLUS_PREPROCESS_VERSION,
    cluster_singer_embeddings,
    compare_anchor_reference,
    suggest_cast_map_migration,
)
from shine.mv.timeline import mv_hold_pre_roll_frames
from tests.mv_closeout_support import MVStudio as _MV


def _unit_vec(angle_deg: float, dim: int = 16) -> list[float]:
    rad = math.radians(angle_deg)
    v = [0.0] * dim
    v[0] = math.cos(rad)
    v[1] = math.sin(rad)
    return v


class _Studio(_MV):
    """The shared MV project, read through the overview the Web workbench really serves.

    The shared helper omits ``settings``; the lyrics / singer block is only computed for a
    caller that has them, which every MV route does.
    """

    def overview(self) -> dict[str, Any]:
        with self.factory() as db:
            return get_mv_workspace_overview(db, self.pid, settings=self.settings)


# ---------------------------------------------------------------------------
# 1. Pure LRC, normalization, chunking, rational clock & render projection
# ---------------------------------------------------------------------------


def test_lrc_parser_offset_multitag_repeated_chorus_and_no_fabricated_end():
    lrc = "\n".join(
        [
            "[ti:Test Song]",
            "[offset:500]",
            "[00:01.00][00:20.00]夜风轻轻吹过",
            "[00:05.50]第二句歌词",
            "[99:00.00]越界歌词",
            "[bad:tag]异常行",
        ]
    )
    sr = 48000
    total = sr * 30
    doc = parse_lrc_document(lrc, sample_rate=sr, decoded_samples=total)
    assert doc.is_lrc is True
    assert doc.metadata.get("ti") == "Test Song"
    assert doc.offset_ms == 500
    chorus = [c for c in doc.cues if c.text == "夜风轻轻吹过"]
    assert len(chorus) == 2
    assert chorus[0].occurrence_id != chorus[1].occurrence_id
    # Positive offset shifts timestamp earlier (1.0s - 0.5s = 0.5s)
    assert abs(chorus[0].start_sample - int(0.5 * sr)) <= 2
    assert abs(chorus[1].start_sample - int(19.5 * sr)) <= 2
    # Start-only LRC MUST NOT fabricate end_sample
    assert all(c.end_sample is None for c in doc.cues)
    assert any(
        "OUT_OF_BOUNDS" in str(w.get("code", "")).upper() or "out_of_bounds" in str(w).lower()
        for w in doc.warnings
    )


def test_normalization_preserves_original_text_and_mixed_cn_en_offsets():
    raw = "  夜风，轻轻吹过！\nHello, World!  "
    norm = normalize_lyrics_for_alignment(raw, sample_rate=48000, decoded_samples=48000 * 10)
    assert len(norm.lines) == 2
    assert norm.lines[0].text == "夜风，轻轻吹过！"
    assert norm.lines[1].text == "Hello, World!"
    tok_texts = [t.text for t in norm.tokens]
    assert "夜" in tok_texts and "Hello" in tok_texts
    assert all(ln.char_end > ln.char_start for ln in norm.lines)


def test_long_song_over_5min_chunking_and_global_rational_coordinates():
    # 6 minutes (360s) at 48kHz with +120 sample separation delay
    sr = 48000
    total_samples = sr * 360
    chunks = plan_audio_chunks(total_samples, sr, target_chunk_s=75.0, overlap_s=8.0, max_chunk_s=95.0)
    assert len(chunks) >= 5
    assert chunks[0].start_sample == 0
    assert chunks[-1].end_sample == total_samples
    for ch in chunks:
        assert ch.duration_s(sr) <= 100.0  # strictly < 120s SDK cap

    lines_text = "\n".join([f"副歌第{i % 4 + 1}句歌词" for i in range(20)])
    norm = normalize_lyrics_for_alignment(lines_text, sample_rate=sr, decoded_samples=total_samples)
    assigns, _ = assign_lyrics_to_chunks(norm, chunks, sample_rate=sr)
    assert len(assigns) == len(chunks)

    mapping0 = AudioSampleMapping(
        master_sha256="a" * 64,
        master_sample_rate=sr,
        master_decoded_samples=total_samples,
        analysis_sample_rate=44100,
        analysis_channels=1,
        analysis_samples=int(chunks[0].duration_s(sr) * 44100),
        master_start_sample=chunks[0].start_sample,
        master_end_sample=chunks[0].end_sample,
        measured_delay_samples=120,
        chunk_index=0,
        keep_start_sample=chunks[0].keep_start_sample,
        keep_end_sample=chunks[0].keep_end_sample,
    )
    s_at_10s = analysis_seconds_to_master_sample(10.0, mapping0)
    # Delay 120 samples at 44100 Hz = 120 * 48000 / 44100 ≈ 130.6 master samples
    expected_s = round(10.0 * sr) - round(120 * sr / 44100)
    assert abs(s_at_10s - expected_s) <= 2

    mapping1 = AudioSampleMapping(
        master_sha256="a" * 64,
        master_sample_rate=sr,
        master_decoded_samples=total_samples,
        analysis_sample_rate=44100,
        analysis_channels=1,
        analysis_samples=int(chunks[1].duration_s(sr) * 44100),
        master_start_sample=chunks[1].start_sample,
        master_end_sample=chunks[1].end_sample,
        chunk_index=1,
        keep_start_sample=chunks[1].keep_start_sample,
        keep_end_sample=chunks[1].keep_end_sample,
    )
    m0 = match_chunk_words_to_tokens(
        [{"text": "副", "start_time": 2.0, "end_time": 2.4}, {"text": "歌", "start_time": 2.4, "end_time": 2.9}],
        norm,
        assigns[0],
        mapping0,
    )
    m1 = match_chunk_words_to_tokens(
        [{"text": "副", "start_time": 5.0, "end_time": 5.4}, {"text": "歌", "start_time": 5.4, "end_time": 5.9}],
        norm,
        assigns[1],
        mapping1,
    )
    merged = merge_chunk_word_alignments([m0, m1])
    assert len(merged) >= 2
    assert merged[0]["start_sample"] < merged[-1]["start_sample"]


def test_word_aggregation_flags_anomalies_and_suggests_held_tail():
    sr = 44100
    total = sr * 10
    norm = normalize_lyrics_for_alignment("第一句\n第二句", sample_rate=sr, decoded_samples=total)
    ln0_spec = norm.lines[0]
    aligned_tokens = [
        {
            "token_index": ln0_spec.token_indices[0],
            "line_index": 0,
            "line_id": ln0_spec.line_id,
            "occurrence_id": ln0_spec.occurrence_id,
            "text": "第",
            "char_start": 0,
            "char_end": 1,
            "start_sample": sr * 2,
            "end_sample": sr * 2,  # zero duration
            "chunk_index": 0,
        },
        {
            "token_index": ln0_spec.token_indices[1],
            "line_index": 0,
            "line_id": ln0_spec.line_id,
            "occurrence_id": ln0_spec.occurrence_id,
            "text": "一",
            "char_start": 1,
            "char_end": 2,
            "start_sample": int(sr * 2.2),
            "end_sample": int(sr * 2.6),
            "chunk_index": 0,
        },
        {
            "token_index": ln0_spec.token_indices[2],
            "line_index": 0,
            "line_id": ln0_spec.line_id,
            "occurrence_id": ln0_spec.occurrence_id,
            "text": "句",
            "char_start": 2,
            "char_end": 3,
            "start_sample": int(sr * 2.6),
            "end_sample": int(sr * 3.0),
            "chunk_index": 0,
        },
    ]
    vocal_intervals = [(int(sr * 1.9), int(sr * 3.8))]
    agg = aggregate_words_to_lines(
        norm,
        aligned_tokens,
        sample_rate=sr,
        decoded_samples=total,
        vocal_activity_intervals=vocal_intervals,
    )
    ln0, ln1 = agg["lines"]
    assert ln0["start_sample"] == sr * 2
    assert ln0["held_tail_suggestion_sample"] == int(sr * 3.8)
    assert any("zero_duration" in w for w in ln0["warnings"])
    assert ln1["start_sample"] is None
    assert "unmatched_line" in ln1["warnings"]


def test_render_window_projection_handles_latent_hold_preroll_and_internal_cut():
    sr = 48000
    # Segment covers 8.0s..16.0s (192 frames @ 24fps).
    # latent_hold prepends 16 frames (0.667s) of held preroll -> trim_start_frame = 16.
    preroll_span = project_master_span_to_render_window(
        int(7.4 * sr),
        int(7.9 * sr),
        segment_start_sample=8 * sr,
        segment_end_sample=16 * sr,
        sample_rate=sr,
        fps_num=24,
        fps_den=1,
        trim_start_frame=16,
        render_frames=208,
        pad_audio_frames=0,
        continuity_mode="latent_hold",
    )
    assert preroll_span is None or preroll_span["zone"] == "held_preroll"

    active_span = project_master_span_to_render_window(
        int(9.0 * sr),
        int(12.0 * sr),
        segment_start_sample=8 * sr,
        segment_end_sample=16 * sr,
        sample_rate=sr,
        fps_num=24,
        fps_den=1,
        trim_start_frame=16,
        render_frames=208,
        pad_audio_frames=0,
        continuity_mode="latent_hold",
    )
    assert active_span is not None
    assert active_span["zone"] == "active_segment"
    assert abs(active_span["local_start_s"] - (1.0 + 16 / 24.0)) < 0.01

    ic_span = project_master_span_to_render_window(
        8 * sr,
        10 * sr,
        segment_start_sample=8 * sr,
        segment_end_sample=16 * sr,
        sample_rate=sr,
        fps_num=24,
        fps_den=1,
        trim_start_frame=12,
        render_frames=204,
        pad_audio_frames=4,
        continuity_mode="internal_cut",
    )
    assert ic_span is not None
    assert abs(ic_span["local_start_s"] - 0.5) < 0.01
    assert abs(ic_span["local_end_s"] - 2.5) < 0.01


@pytest.mark.parametrize(("sample_rate", "first_live_offset"), [(44100, 14701), (48000, 16000), (96000, 32000)])
def test_latent_hold_skips_the_upstream_padding_that_remains_pinned_after_trim(sample_rate, first_live_offset):
    start = sample_rate * 5
    trim = mv_hold_pre_roll_frames(8)
    span = project_master_span_to_render_window(
        start + 1, start + sample_rate // 2,
        segment_start_sample=start, segment_end_sample=start + 3 * sample_rate,
        sample_rate=sample_rate, fps_num=24, fps_den=1, trim_start_frame=trim,
        render_frames=107, pad_audio_frames=4, continuity_mode="latent_hold",
    )
    assert span is not None and span["zone"] == "active_segment"
    # At 44.1 kHz the held frame boundary lies between two decoded samples.
    assert span["master_start_sample"] == start + first_live_offset
    assert span["local_start_s"] == 39 / 24
    assert span["master_end_sample"] == start + sample_rate // 2


# ---------------------------------------------------------------------------
# 2. Pure singer clustering, overlap/adlib rejection, anchor & migration
# ---------------------------------------------------------------------------


def test_singer_clustering_solo_duet_adlib_overlap_and_migration():
    sr = 44100
    def _obs(wid: str, s: int, e: int, deg: float, rms: float = 0.12) -> dict:
        return {
            "window_id": wid,
            "start_sample": s,
            "end_sample": e,
            "rms": rms,
            "leakage_ratio": 0.1,
            "embedding": _unit_vec(deg),
        }

    # Solo cross-register: vectors within 15 deg -> 1 cluster (no forced K=2!)
    solo_obs = [
        _obs("s1", 0, 2 * sr, 0, 0.1),
        _obs("s2", 3 * sr, 5 * sr, 12, 0.1),
        _obs("s3", 6 * sr, 8 * sr, 6, 0.1),
    ]
    solo_res = cluster_singer_embeddings(solo_obs, sample_rate=sr)
    assert len(solo_res["clusters"]) == 1

    # Alternating duet (0 deg vs 85 deg) + short adlib (0.4s) + overlap midpoint (42 deg)
    duet_obs = [
        _obs("a1", 0, 2 * sr, 0),
        _obs("b1", 2 * sr, 4 * sr, 85),
        _obs("a2", 4 * sr, 6 * sr, 5),
        _obs("b2", 6 * sr, 8 * sr, 82),
        _obs("adlib", 8 * sr, int(8.4 * sr), 0, 0.1),
        _obs("ov", 9 * sr, 11 * sr, 42),
    ]
    duet_res = cluster_singer_embeddings(duet_obs, sample_rate=sr)
    assert len(duet_res["clusters"]) == 2
    adlib_span = next(sp for sp in duet_res["vocal_spans"] if sp["start_sample"] == 8 * sr)
    assert adlib_span["vocal_role"] in {"adlib", "unknown"}
    assert adlib_span["singer_ids"] == []
    assert adlib_span["uncertainty_reason"] == "short_adlib_unconfirmed"
    ov_span = next(sp for sp in duet_res["vocal_spans"] if sp["start_sample"] == 9 * sr)
    assert ov_span["vocal_role"] == "unknown"
    assert ov_span["overlap_suspected"] is True

    # Anchor comparison refuses mismatched model/preprocess version
    with pytest.raises(ValueError, match="ANCHOR_EMBEDDING_VERSION_MISMATCH"):
        compare_anchor_reference(
            _unit_vec(0),
            duet_res["cluster_centroids"],
            anchor_model_id="campplus-cn-common",
            anchor_preprocess_version="old_v0",
        )
    ok_anchor = compare_anchor_reference(
        _unit_vec(0),
        duet_res["cluster_centroids"],
        anchor_model_id="campplus-cn-common",
        anchor_preprocess_version=CAMPPLUS_PREPROCESS_VERSION,
    )
    assert len(ok_anchor["scores"]) == 2
    assert ok_anchor["scores"][0]["cosine_similarity"] > ok_anchor["scores"][1]["cosine_similarity"]

    # Cast migration uses time-interval overlap, NOT label name!
    mig = suggest_cast_map_migration(
        previous_vocal_spans=[{"start_sample": 0, "end_sample": 2 * sr, "singer_ids": ["singer-a"]}],
        previous_cast_map={
            "singer-a": {
                "label": "歌手 A",
                "role_mode": "on_screen",
                "target": {"source": "asset", "asset_id": "uuid-hero"},
            }
        },
        new_vocal_spans=[{"start_sample": 0, "end_sample": 2 * sr, "singer_ids": ["singer-b"]}],
    )
    assert "singer-b" in mig
    assert mig["singer-b"]["cast_entry"]["target"]["asset_id"] == "uuid-hero"


def test_canonicalize_refuses_picture_or_subject_label_as_identity():
    with pytest.raises(ValueError, match="MV_IDENTITY_LABEL_FORBIDDEN"):
        canonicalize_music_performance(
            {
                "master_sha256": "a" * 64,
                "sample_rate": 48000,
                "decoded_samples": 48000 * 10,
                "lyric_lines": [],
                "vocal_spans": [],
                "singer_cast_map": {
                    "singer-a": {
                        "label": "A",
                        "role_mode": "on_screen",
                        "target": {"source": "asset", "asset_id": "<Picture 1>"},
                    }
                },
            },
            master_sha256="a" * 64,
            sample_rate=48000,
            decoded_samples=48000 * 10,
        )


def test_compiler_1_3_0_unchanged_and_1_4_0_explicit_roles():
    compiler = H3PromptCompiler()
    refs = [
        {"source": "asset", "asset_id": "id-a", "role": "subject", "name": "Alice"},
        {"source": "asset", "asset_id": "id-b", "role": "subject", "name": "Bob"},
    ]
    c130 = compiler.compile_mv(
        director_prompt="<Picture 1> and <Picture 2> on neon rooftop.",
        director_intent="Moody rain",
        song_language="Chinese",
        performance_mode="singing",
        audio_lock_mode="latent_mask",
        continuity_mode="independent",
        references=refs,
        duration_s=8.0,
    )
    assert c130.compiler_version == MV_COMPILER_VERSION

    proj = {
        "has_adopted_contract": True,
        "held_preroll_end_s": 0.667,
        "phrases": [
            {
                "local_start_s": 0.667,
                "local_end_s": 4.2,
                "vocal_role": "lead",
                "on_screen_singers": [{"source": "asset", "asset_id": "id-a", "name": "Alice"}],
                "listeners": [{"source": "asset", "asset_id": "id-b", "name": "Bob"}],
                "off_screen_singer_count": 0,
            },
            {
                "local_start_s": 4.2,
                "local_end_s": 8.0,
                "vocal_role": "overlap",
                "on_screen_singers": [
                    {"source": "asset", "asset_id": "id-a", "name": "Alice"},
                    {"source": "asset", "asset_id": "id-b", "name": "Bob"},
                ],
                "listeners": [],
                "off_screen_singer_count": 0,
            },
        ],
    }
    c140 = compiler.compile_mv(
        director_prompt="<Picture 1> and <Picture 2> on neon rooftop.",
        director_intent="Moody rain",
        song_language="Chinese",
        performance_mode="singing",
        audio_lock_mode="latent_mask",
        continuity_mode="latent_hold",
        references=refs,
        duration_s=8.0,
        performance_projection=proj,
    )
    assert c140.compiler_version == MV_COMPILER_VERSION_PERFORMANCE
    assert "<Picture 1> sings" in c140.prompt
    assert "<Picture 2> listen silently with closed lips" in c140.prompt
    assert "<Picture 1> and <Picture 2> sing together" in c140.prompt
    assert "<d>" not in c140.prompt
    assert "<Picture 1> and <Picture 2> on neon rooftop." in c140.prompt


def test_mv_compiler_1_3_0_prompt_matrix_matches_the_approved_bytes():
    references = [
        [
            {"source": "asset", "asset_id": "id-a", "role": "subject", "name": "Alice"},
            {"source": "asset", "asset_id": "id-s", "role": "scene", "name": "Rooftop"},
            {"source": "library", "library_version_id": "lib-1", "role": "subject", "name": "Bob"},
        ],
        [
            {"source": "asset", "asset_id": "id-c", "role": "continuity", "name": "Prev"},
            {"source": "asset", "asset_id": "id-a", "role": "subject", "name": "Alice"},
        ],
    ]
    inputs = product(
        ("singing", "dance", "narrative", "plate"), ("latent_mask", "add_guide", "none"),
        ("independent", "latent_hold", "internal_cut"), (0.0, 0.5), (0, 1),
        ("", "<Picture 1> sings on stage, take one.", "[Shot 1] At 00:00.000: <Picture 1> walks in the rain."),
        ("", "Moody rain"), ("Chinese", "English"),
    )
    compiler = H3PromptCompiler()
    rows = []
    for perf, lock, cont, pre, refs_i, prompt, intent, lang in inputs:
        if (cont == "internal_cut") != (pre > 0):
            continue
        out = compiler.compile_mv(
            director_prompt=prompt, director_intent=intent, song_language=lang,
            performance_mode=perf, audio_lock_mode=lock, continuity_mode=cont,
            pre_roll_s=pre, references=references[refs_i], duration_s=8.0,
        )
        assert out.compiler_version == "shine-h3-mv-compiler/1.3.0"
        rows.append({
            "in": [perf, lock, cont, pre, refs_i, prompt, intent, lang],
            "version": out.compiler_version, "prompt": out.prompt,
            "summary": getattr(out, "summary", None), "retention": getattr(out, "retention", None),
        })
    assert len(rows) == 864
    digest = hashlib.sha256(json.dumps(rows, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()
    assert digest == "9f48ccafd7b48b2e1e94470428dea054c5f9d56e5785f8417e66cacc1bcb01e5"


@pytest.mark.parametrize("mode", ["singing", "narrative", "dance", "plate"])
def test_projection_applies_a_phrase_override_without_recasting_the_rest_of_the_shot(mode):
    sr = 48000
    refs = [
        {"source": "asset", "asset_id": "a", "role": "subject", "name": "A"},
        {"source": "library", "library_version_id": "b", "role": "subject", "name": "B"},
    ]
    cast = {"a": {"role_mode": "on_screen", "target": refs[0]}, "b": {"role_mode": "on_screen", "target": refs[1]}}
    row = MVSegment(
        segment_key="seg", start_sample=0, end_sample=6 * sr, performance_mode=mode,
        continuity_mode="internal_cut", reference_bindings_json=refs,
        performance_plan_json={"singing_assignments": [
            {"start_sample": 3 * sr, "end_sample": 4 * sr, "target": refs[1], "singer_id": "b", "vocal_role": "adlib"},
        ]},
    )
    timeline = MVTimelineRevision(fps_num=24, fps_den=1, music_performance_json={
        "singer_cast_map": cast, "vocal_spans": [
            {"start_sample": 0, "end_sample": 3 * sr, "singer_ids": ["a"], "vocal_role": "lead"},
            {"start_sample": 3 * sr, "end_sample": 6 * sr, "vocal_role": "unknown"},
            {"start_sample": 4 * sr, "end_sample": 5 * sr, "singer_ids": ["a", "b"],
             "vocal_role": "overlap", "user_overridden": True},
        ],
    })
    project = MVProject(fps_num=24, fps_den=1)
    projection = resolve_mv_performance(project, timeline, row, sample_rate=sr, trim_start_frame=12, render_frames=175)
    first, override, harmony, unknown = projection["phrases"]
    assert first["local_start_s"] == 0.5
    assert override["local_start_s"] == 3.5 and override["local_end_s"] == 4.5
    assert unknown["on_screen_singers"] == [] and unknown["vocal_role"] == "unknown"
    compiled = H3PromptCompiler().compile_mv(
        director_prompt="A steady close shot.", references=refs, performance_mode=mode, duration_s=7.3,
        continuity_mode="internal_cut", pre_roll_s=0.5, performance_projection=projection,
    )
    assert "A steady close shot." in compiled.prompt and "<d>" not in compiled.prompt
    if mode == "plate":
        assert compiled.compiler_version == MV_COMPILER_VERSION
        assert not any(p["on_screen_singers"] for p in projection["phrases"])
    else:
        assert compiled.compiler_version == MV_COMPILER_VERSION_PERFORMANCE
        assert override["on_screen_singers"] == [refs[1]] and override["vocal_role"] == "adlib"
        assert "From 3.50s to 4.50s, <Picture 2> deliver" in compiled.prompt
        assert first["on_screen_singers"] == ([refs[0]] if mode == "singing" else [])
        assert harmony["on_screen_singers"] == (refs if mode == "singing" else [])
        if mode in {"narrative", "dance"}:
            assert "Outside those intervals no on-screen performer lip-syncs" in compiled.prompt


def test_overlapping_copies_of_one_vocal_window_cannot_create_a_singer():
    result = cluster_singer_embeddings([
        {"window_id": str(start), "start_sample": start, "end_sample": start + 32000,
         "rms": 0.2, "leakage_ratio": 0.1, "embedding": _unit_vec(0)}
        for start in (0, 12000, 24000)
    ], sample_rate=16000)
    assert result["clusters"] == []
    assert all(not span["singer_ids"] for span in result["vocal_spans"])


# ---------------------------------------------------------------------------
# 3. Integration: adoption, local candidate verdict, idempotency & lifecycle
# ---------------------------------------------------------------------------


@pytest.fixture
def analysis_ready(monkeypatch):
    """The optional models are not installed in an isolated test data dir; the queue itself is under test."""
    monkeypatch.setattr(
        "shine.mv.audio_analysis.mv_audio_analysis_readiness",
        lambda settings: {"status": "READY", "missing": []},
    )


@pytest.mark.integration
def test_adoption_protects_locked_segments_and_local_verdict_supersedes_only_affected(tmp_path: Path):
    studio = _Studio(tmp_path)
    studio.arrange()
    studio.shoot()

    ov0 = studio.overview()
    sr = ov0["master"]["sample_rate"]
    master_sha = ov0["master"]["sha256"]
    decoded = ov0["master"]["decoded_samples"]
    segs = ov0["timeline"]["segments"]
    assert all(s["selection"]["status"] == "current" for s in segs)

    seg_payloads = [
        {
            "segment_key": s["segment_key"],
            "start_sample": s["start_sample"],
            "end_sample": s["end_sample"],
            "performance_mode": s["performance_mode"],
            "audio_lock_mode": s["audio_lock_mode"],
            "continuity_mode": s["continuity_mode"],
            "continuity_source_segment_key": s["continuity_source_segment_key"],
            "prompt_text": s["prompt_text"],
            "reference_bindings": s["reference_bindings"],
            "seed": s["seed"],
            "locked_by_user": s["segment_key"] == "seg-01",
        }
        for s in segs
    ]

    # Adopt performance span ONLY inside seg-02 (no span in seg-01 or seg-03)
    s2 = segs[1]
    perf = {
        "schema_version": "mv.music-performance/1",
        "master_sha256": master_sha,
        "sample_rate": sr,
        "decoded_samples": decoded,
        "lyric_lines": [
            {
                "line_id": "line-1",
                "text": "夜风轻轻吹过",
                "start_sample": s2["start_sample"] + sr // 2,
                "end_sample": s2["end_sample"] - sr // 2,
                "origin": "user_corrected",
            }
        ],
        "vocal_spans": [
            {
                "span_id": "vs-1",
                "start_sample": s2["start_sample"] + sr // 2,
                "end_sample": s2["end_sample"] - sr // 2,
                "singer_ids": ["singer-a"],
                "vocal_role": "lead",
                "origin": "user_corrected",
            }
        ],
        "singer_cast_map": {
            "singer-a": {
                "label": "主唱A",
                "role_mode": "on_screen",
                "target": {"source": "asset", "asset_id": studio.singer["id"], "name": "Singer"},
            }
        },
    }

    # Wrong master sha must be refused (409)
    with pytest.raises(HTTPException) as exc_info:
        with studio.factory.begin() as db:
            save_timeline_segments(
                db,
                studio.pid,
                expected_revision_no=ov0["timeline"]["revision_no"],
                expected_master_sha256="0" * 64,
                segments_in=seg_payloads,
                music_performance=perf,
            )
    assert exc_info.value.status_code == 409

    with studio.factory.begin() as db:
        save_timeline_segments(
            db,
            studio.pid,
            expected_revision_no=ov0["timeline"]["revision_no"],
            expected_master_sha256=master_sha,
            segments_in=seg_payloads,
            music_performance=perf,
            source_kind="lyrics_performance_adoption",
        )

    ov1 = studio.overview()
    by_key = {s["segment_key"]: s for s in ov1["timeline"]["segments"]}
    # Local change ONLY supersedes seg-02! seg-01 & seg-03 remain current!
    assert by_key["seg-02"]["selection"]["status"] == "superseded"
    assert by_key["seg-02"]["selection"]["changed_facts"] == ["演唱与声部分工"]
    assert by_key["seg-01"]["selection"]["status"] == "current"
    assert by_key["seg-03"]["selection"]["status"] == "current"
    assert by_key["seg-02"]["performance_projection"]["has_adopted_contract"] is True
    assert by_key["seg-01"]["performance_projection"]["has_adopted_contract"] is False

    # Legacy client save omitting music_performance MUST preserve adopted music_performance
    with studio.factory.begin() as db:
        save_timeline_segments(
            db,
            studio.pid,
            expected_revision_no=ov1["timeline"]["revision_no"],
            segments_in=seg_payloads,
            source_kind="manual_edit",
        )
    ov2 = studio.overview()
    assert ov2["timeline"]["music_performance"] is not None
    assert len(ov2["timeline"]["music_performance"]["vocal_spans"]) == 1

    # Explicit clear removes it
    with studio.factory.begin() as db:
        save_timeline_segments(
            db,
            studio.pid,
            expected_revision_no=ov2["timeline"]["revision_no"],
            segments_in=seg_payloads,
            clear_music_performance=True,
        )
    ov3 = studio.overview()
    assert ov3["timeline"]["music_performance"] is None
    assert {s["selection"]["status"] for s in ov3["timeline"]["segments"]} == {"current"}


@pytest.mark.integration
def test_two_timeline_adoptions_share_one_revision_and_preserve_locked_content(tmp_path):
    studio = _Studio(tmp_path)
    studio.arrange()
    studio.save(**{"seg-01": {"locked_by_user": True, "prompt_text": "原样保留这条镜头正文"}})
    before = studio.overview()
    rev = before["timeline"]["revision_no"]
    master = before["master"]
    payload = studio.payload(before, **{"seg-01": {
        "locked_by_user": False, "prompt_text": "过期的标签页误改正文", "reference_bindings": [],
    }})
    start = Barrier(2)

    def adopt(text: str):
        start.wait(timeout=8)
        try:
            with studio.factory.begin() as db:
                result = save_timeline_segments(
                    db, studio.pid, expected_revision_no=rev, expected_master_sha256=master["sha256"],
                    segments_in=payload, source_kind="lyrics_performance_adoption",
                    music_performance={"lyrics_source_text": text, "master_sha256": master["sha256"]},
                )
            return (text, result)
        except HTTPException as error:
            return (error.status_code, error.detail["code"])

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(adopt, ["第一页歌词", "第二页歌词"]))
    assert (409, "MV_TIMELINE_REVISION_CONFLICT") in results
    winner, response = next(result for result in results if isinstance(result[0], str))
    assert response["revision_no"] == rev + 1
    assert response["adoption_impact"] == {"affected_segments": [], "locked_count": 1}
    after = studio.overview()
    assert after["timeline"]["music_performance"]["lyrics_source_text"] == winner
    with studio.factory() as db:
        assert db.scalar(select(func.count()).select_from(MVTimelineRevision)) == rev + 1
    previous, current = before["timeline"]["segments"][0], after["timeline"]["segments"][0]
    for field in (
        "start_sample", "end_sample", "performance_plan", "prompt_text", "reference_bindings", "locked_by_user",
    ):
        assert current[field] == previous[field]


@pytest.mark.integration
def test_queue_idempotency_busy_gpu_queueing_cache_recovery_and_file_ownership(
    tmp_path: Path, analysis_ready
):
    studio = _Studio(tmp_path)
    studio.arrange()

    # With the capability READY, importing the master already queues one analysis of the bare
    # master (lyrics to be recognised).  It is queued in the background, never waited for.
    with studio.factory() as db:
        draft_task = active_mv_audio_task(db, studio.pid)
    assert draft_task is not None and draft_task.status == "QUEUED"
    assert (draft_task.trace or {}).get("lyrics_origin") == "asr_draft"

    with studio.factory.begin() as db:
        update_mv_settings(db, studio.pid, lyrics_text="夜风轻轻吹过\n星光落在肩头")
        r1 = queue_mv_audio_analysis(db, studio.settings, studio.pid, idempotency_key="tab-1")
        r2 = queue_mv_audio_analysis(db, studio.settings, studio.pid, idempotency_key="tab-2")
    assert r1["task_id"] == r2["task_id"]
    assert r2["reused"] is True
    task_id = r1["task_id"]
    assert task_id != draft_task.id

    # Active GPU ResourceLease leaves task QUEUED (no preemption / no false failure)
    with studio.factory.begin() as db:
        db.add(
            ResourceLease(
                id="lease-gpu-busy",
                owner="other-h3-job",
                gpu="gpu-0",
                budget_mb=12000,
                exclusive=True,
                priority=100,
                status="ACTIVE",
                heartbeat_at=utcnow(),
                expires_at=utcnow() + timedelta(seconds=120),
            )
        )
    # The draft queued at import is for lyrics that no longer exist: retired by name, without
    # spending a local model stage on it.
    acted = advance_mv_audio_analysis(studio.factory, studio.settings, "worker-test")
    assert acted == f"mv-audio-analysis:superseded:{draft_task.id}"
    acted = advance_mv_audio_analysis(studio.factory, studio.settings, "worker-test")
    assert acted is None
    with studio.factory() as db:
        task = db.get(AgentTaskRecord, task_id)
        assert task is not None and task.status == "QUEUED"

    # Release busy lease and execute bounded stages with deterministic fake stage executor
    with studio.factory.begin() as db:
        lease = db.get(ResourceLease, "lease-gpu-busy")
        assert lease is not None
        lease.status = "RELEASED"

    ov_before = studio.overview()
    sr = ov_before["master"]["sample_rate"]

    def fake_stage_executor(*, stage, db, settings, master_abs, work_dir, trace, on_child_started):
        if stage == "separate":
            raise RuntimeError("SIMULATED_SEP_OOM")
        if stage.startswith("align_chunk:"):
            c_idx = int(stage.split(":")[1])
            return {
                "chunk_index": c_idx,
                "status": "completed",
                "audio_source": "master_fallback",
                "words": [
                    {"text": "夜", "start_time": 1.0, "end_time": 1.5},
                    {"text": "风", "start_time": 1.5, "end_time": 2.0},
                    {"text": "轻", "start_time": 2.0, "end_time": 2.5},
                    {"text": "轻", "start_time": 2.5, "end_time": 3.0},
                ],
            }
        if stage == "embed":
            return {
                "status": "completed",
                "audio_source": "master_fallback",
                "observations": [
                    {
                        "window_id": "w0",
                        "start_sample": sr * 1,
                        "end_sample": sr * 3,
                        "rms": 0.1,
                        "leakage_ratio": 0.1,
                        "embedding": _unit_vec(0),
                    }
                ],
            }
        raise AssertionError(f"unexpected stage {stage}")

    for _ in range(8):
        progressed = advance_mv_audio_analysis(
            studio.factory, studio.settings, "worker-test", stage_executor=fake_stage_executor
        )
        if not progressed:
            break

    with studio.factory() as db:
        task = db.get(AgentTaskRecord, task_id)
        assert task is not None and task.status == "COMPLETED"
        analysis_id = (task.trace or {}).get("analysis_id")
        assert analysis_id
        analysis = db.get(MVMusicAnalysis, analysis_id)
        assert analysis is not None
        assert analysis.status == "READY"
        assert analysis.report_json["audio_source"] == "master_fallback"
        refs = _referenced_paths(db, studio.pid)
        final_report_rel = str(analysis.derived_artifacts_json["final_report_path"])
        assert (studio.settings.data_dir / final_report_rel).is_file()
        assert final_report_rel in refs

    # Editing lyrics invalidates current_input_sha256; old analysis MUST NOT show as current_analysis
    with studio.factory.begin() as db:
        update_mv_settings(db, studio.pid, lyrics_text="全新修改的歌词内容")
    ov_after_edit = studio.overview()
    assert ov_after_edit["audio_analysis"]["current_analysis"] is None

    # Cancel queued task cleanly
    with studio.factory.begin() as db:
        q_new = queue_mv_audio_analysis(db, studio.settings, studio.pid, idempotency_key="cancel-me")
        cancel_mv_audio_analysis(db, studio.settings, studio.pid)
        t_new = db.get(AgentTaskRecord, q_new["task_id"])
        assert t_new is not None and t_new.status == "CANCELLED"
