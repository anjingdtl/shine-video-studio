"""Pure speaker-embedding windowing, clustering, rejection, and cast-map migration algorithms.

Architectural invariants:
- NEVER infers gender from pitch (F0).
- NEVER forces a mixed/overlapping vocal embedding onto a single singer.
- NEVER hard-codes a fixed 2-singer split (solo songs across pitch registers stay 1 cluster).
- NEVER labels similarity scores as calibrated probabilities.
- Pure algorithms only: no DB writes, no HTTP calls, no approval mutations.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from shine.mv.lyrics_alignment import master_sample_to_seconds

CAMPPLUS_PREPROCESS_VERSION = "fbank80_16k_mean_nor_v1"

DEFAULT_EMBED_WINDOW_S = 2.0
DEFAULT_EMBED_HOP_S = 0.75
MIN_VALID_WINDOW_S = 0.85

DEFAULT_CLUSTER_MERGE_COS = 0.62
DEFAULT_ASSIGN_ACCEPT_COS = 0.56
DEFAULT_TOP1_TOP2_MARGIN = 0.08
DEFAULT_OVERLAP_STABILITY_DROP = 0.22


@dataclass(frozen=True)
class EmbeddingWindowSpec:
    window_id: str
    start_sample: int
    end_sample: int
    line_id: str | None = None
    source_kind: str = "vocal_window"

    def duration_s(self, sample_rate: int) -> float:
        return (self.end_sample - self.start_sample) / float(max(1, sample_rate))


def detect_vocal_activity_intervals(
    energy_frames: list[dict[str, Any]],
    *,
    sample_rate: int,
    decoded_samples: int,
    rms_floor: float = 0.012,
    min_active_s: float = 0.25,
    merge_gap_s: float = 0.25,
) -> list[tuple[int, int]]:
    """Derive advisory vocal-activity sample intervals from separated-vocals RMS frames."""
    if not energy_frames or sample_rate <= 0 or decoded_samples <= 0:
        return []
    rms_vals = sorted(float(f.get("rms", 0.0)) for f in energy_frames)
    p90 = rms_vals[int(len(rms_vals) * 0.9)] if rms_vals else 0.0
    threshold = max(rms_floor, p90 * 0.14)

    raw_spans: list[tuple[int, int]] = []
    cur_s: int | None = None
    cur_e: int | None = None
    for frame in energy_frames:
        s = max(0, min(decoded_samples, int(frame["start_sample"])))
        e = max(s, min(decoded_samples, int(frame["end_sample"])))
        if float(frame.get("rms", 0.0)) >= threshold and e > s:
            if cur_s is None:
                cur_s, cur_e = s, e
            else:
                cur_e = max(cur_e or e, e)
        elif cur_s is not None and cur_e is not None:
            raw_spans.append((cur_s, cur_e))
            cur_s = cur_e = None
    if cur_s is not None and cur_e is not None:
        raw_spans.append((cur_s, cur_e))

    merge_gap = int(round(merge_gap_s * sample_rate))
    min_len = int(round(min_active_s * sample_rate))
    merged: list[tuple[int, int]] = []
    for s, e in raw_spans:
        if merged and s - merged[-1][1] <= merge_gap:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return [(s, e) for s, e in merged if (e - s) >= min_len]


def build_embedding_windows(
    *,
    lyric_lines: list[dict[str, Any]],
    vocal_activity_intervals: list[tuple[int, int]],
    sample_rate: int,
    decoded_samples: int,
    window_s: float = DEFAULT_EMBED_WINDOW_S,
    hop_s: float = DEFAULT_EMBED_HOP_S,
) -> list[EmbeddingWindowSpec]:
    """Build short candidate windows covering both aligned lyric lines and unaligned vocal activity."""
    win_samples = max(1, int(round(window_s * sample_rate)))
    hop_samples = max(1, int(round(hop_s * sample_rate)))
    specs: list[EmbeddingWindowSpec] = []
    idx = 0

    covered: list[tuple[int, int]] = []
    for line in lyric_lines:
        s = line.get("start_sample")
        e = line.get("end_sample")
        if s is None or e is None or int(e) <= int(s):
            continue
        si, ei = max(0, int(s)), min(decoded_samples, int(e))
        covered.append((si, ei))
        line_id = str(line.get("line_id") or "")
        if ei - si <= win_samples:
            idx += 1
            specs.append(EmbeddingWindowSpec(f"win-{idx:04d}", si, ei, line_id=line_id, source_kind="lyric_line"))
        else:
            cur = si
            while cur < ei:
                w_end = min(ei, cur + win_samples)
                idx += 1
                specs.append(
                    EmbeddingWindowSpec(f"win-{idx:04d}", cur, w_end, line_id=line_id, source_kind="lyric_subwindow")
                )
                if w_end >= ei:
                    break
                cur += hop_samples

    for va_s, va_e in vocal_activity_intervals:
        pieces = [(va_s, va_e)]
        for c_s, c_e in covered:
            next_pieces: list[tuple[int, int]] = []
            for p_s, p_e in pieces:
                if c_e <= p_s or c_s >= p_e:
                    next_pieces.append((p_s, p_e))
                else:
                    if p_s < c_s:
                        next_pieces.append((p_s, c_s))
                    if c_e < p_e:
                        next_pieces.append((c_e, p_e))
            pieces = next_pieces
        for p_s, p_e in pieces:
            if p_e - p_s < int(sample_rate * 0.25):
                continue
            cur = p_s
            while cur < p_e:
                w_end = min(p_e, cur + win_samples)
                idx += 1
                specs.append(
                    EmbeddingWindowSpec(f"win-{idx:04d}", cur, w_end, line_id=None, source_kind="unaligned_vocal")
                )
                if w_end >= p_e:
                    break
                cur += hop_samples

    specs.sort(key=lambda w: (w.start_sample, w.end_sample, w.window_id))
    return specs


def _l2_normalize(vec: list[float]) -> list[float] | None:
    if not vec:
        return None
    sq = 0.0
    for v in vec:
        fv = float(v)
        if not math.isfinite(fv):
            return None
        sq += fv * fv
    norm = math.sqrt(sq)
    if norm <= 1e-12:
        return None
    return [float(v) / norm for v in vec]


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if len(a) != len(b) or not a:
        return -1.0
    return sum(x * y for x, y in zip(a, b, strict=True))


def _mean_normalized(vectors: list[list[float]]) -> list[float]:
    dim = len(vectors[0])
    acc = [0.0] * dim
    for v in vectors:
        for i in range(dim):
            acc[i] += v[i]
    normed = _l2_normalize(acc)
    return normed if normed is not None else vectors[0]


def _cluster_label(index: int) -> tuple[str, str]:
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    suffix = alphabet[index] if index < len(alphabet) else f"{index + 1}"
    return f"singer-{suffix.lower()}", f"歌手 {suffix}"


def cluster_singer_embeddings(
    window_observations: list[dict[str, Any]],
    *,
    sample_rate: int,
    model_id: str = "campplus-cn-common",
    preprocess_version: str = CAMPPLUS_PREPROCESS_VERSION,
    identity_namespace: str | None = None,
    min_valid_window_s: float = MIN_VALID_WINDOW_S,
    min_rms: float = 0.012,
    max_leakage_ratio: float = 0.78,
    cluster_merge_cos: float = DEFAULT_CLUSTER_MERGE_COS,
    assign_accept_cos: float = DEFAULT_ASSIGN_ACCEPT_COS,
    top1_top2_margin: float = DEFAULT_TOP1_TOP2_MARGIN,
    overlap_stability_drop: float = DEFAULT_OVERLAP_STABILITY_DROP,
) -> dict[str, Any]:
    """Cluster valid singing windows into neutral singer-cluster candidates with explicit rejection."""
    valid_items: list[dict[str, Any]] = []
    rejected_items: list[dict[str, Any]] = []

    for obs in window_observations:
        s = int(obs["start_sample"])
        e = int(obs["end_sample"])
        dur_s = (e - s) / float(max(1, sample_rate))
        rms = float(obs.get("rms", 0.0))
        leak = float(obs.get("leakage_ratio", 0.0))
        obs_model = obs.get("model_id")
        obs_pre = obs.get("preprocess_version")
        reason: str | None = None
        if obs_model and obs_model != model_id:
            reason = "embedding_model_mismatch"
        elif obs_pre and obs_pre != preprocess_version:
            reason = "embedding_preprocess_mismatch"
        elif dur_s < min_valid_window_s:
            reason = "short_adlib_unconfirmed"
        elif rms < min_rms:
            reason = "low_energy"
        elif leak > max_leakage_ratio:
            reason = "severe_accompaniment_leakage"
        else:
            norm_emb = _l2_normalize(obs.get("embedding") or [])
            if norm_emb is None:
                reason = "missing_or_invalid_embedding"
            else:
                valid_items.append({**obs, "_norm": norm_emb, "_dur_s": dur_s})
                continue
        rejected_items.append({**obs, "_reject_reason": reason, "_dur_s": dur_s})

    clusters: list[list[int]] = [[i] for i in range(len(valid_items))]
    if len(clusters) > 1:
        sim_matrix = [
            [cosine_similarity(valid_items[i]["_norm"], valid_items[j]["_norm"]) for j in range(len(valid_items))]
            for i in range(len(valid_items))
        ]
        while len(clusters) > 1:
            best_pair: tuple[int, int] | None = None
            best_sim = -2.0
            for ci in range(len(clusters)):
                for cj in range(ci + 1, len(clusters)):
                    total = 0.0
                    min_pair = 1.0
                    pairs = 0
                    for a in clusters[ci]:
                        for b in clusters[cj]:
                            s_ab = sim_matrix[a][b]
                            total += s_ab
                            if s_ab < min_pair:
                                min_pair = s_ab
                            pairs += 1
                    avg_sim = total / float(max(1, pairs))
                    # Guard against single-link bridging of mixed/overlap windows across distinct singers
                    if min_pair < cluster_merge_cos - 0.12:
                        continue
                    if avg_sim > best_sim:
                        best_sim = avg_sim
                        best_pair = (ci, cj)
            if best_pair is None or best_sim < cluster_merge_cos:
                break
            ci, cj = best_pair
            clusters[ci] = clusters[ci] + clusters[cj]
            clusters.pop(cj)

    clusters.sort(
        key=lambda members: (
            -sum(valid_items[m]["_dur_s"] for m in members),
            min(int(valid_items[m]["start_sample"]) for m in members),
        )
    )

    # Overlapping windows share recorded samples. Two shifted copies of one phrase
    # are not independent support for a singer, especially for a mixed harmony.
    prototype_clusters = []
    for members in clusters:
        first_end = min(int(valid_items[m]["end_sample"]) for m in members)
        last_start = max(int(valid_items[m]["start_sample"]) for m in members)
        if last_start >= first_end:
            prototype_clusters.append(members)

    prototypes: list[dict[str, Any]] = []
    for c_idx, members in enumerate(prototype_clusters):
        singer_id, label = _cluster_label(c_idx)
        cluster_id = f"cluster-{c_idx + 1:02d}"
        if identity_namespace:
            singer_id = f"{singer_id}-{identity_namespace}"
            cluster_id = f"{cluster_id}-{identity_namespace}"
        centroid = _mean_normalized([valid_items[m]["_norm"] for m in members])
        member_scored = sorted(
            members,
            key=lambda m: (
                -cosine_similarity(valid_items[m]["_norm"], centroid),
                -valid_items[m]["_dur_s"],
            ),
        )
        rep_clips = [
            {
                "window_id": valid_items[m]["window_id"],
                "start_sample": int(valid_items[m]["start_sample"]),
                "end_sample": int(valid_items[m]["end_sample"]),
                "start_s": master_sample_to_seconds(int(valid_items[m]["start_sample"]), sample_rate),
                "end_s": master_sample_to_seconds(int(valid_items[m]["end_sample"]), sample_rate),
                "centroid_similarity": round(cosine_similarity(valid_items[m]["_norm"], centroid), 4),
            }
            for m in member_scored[:3]
        ]
        prototypes.append(
            {
                "cluster_id": cluster_id,
                "singer_id": singer_id,
                "label": label,
                "centroid": centroid,
                "_members": members,
                "window_count": len(members),
                "total_duration_s": round(sum(valid_items[m]["_dur_s"] for m in members), 3),
                "representative_clips": rep_clips,
            }
        )

    scored_windows: list[dict[str, Any]] = []
    for item in valid_items:
        sims = []
        for p in prototypes:
            # Score against audio outside this observation. Leaving just this window out
            # would still let an adjacent overlapping window vote for its own recording.
            other_vecs = [
                valid_items[m]["_norm"] for m in p["_members"]
                if valid_items[m]["end_sample"] <= item["start_sample"]
                or valid_items[m]["start_sample"] >= item["end_sample"]
            ]
            if not other_vecs:
                continue
            ref_centroid = _mean_normalized(other_vecs)
            sims.append((p["singer_id"], p["cluster_id"], cosine_similarity(item["_norm"], ref_centroid)))
        sims.sort(key=lambda x: x[2], reverse=True)
        top1_sid, top1_cid, top1_sim = sims[0] if sims else (None, None, -1.0)
        top2_sim = sims[1][2] if len(sims) > 1 else None
        margin = (top1_sim - top2_sim) if top2_sim is not None else None

        uncertainty_reason: str | None = None
        overlap_suspected = False
        assigned_singers: list[str] = []
        vocal_role = "lead"

        if top1_sid is None or top1_sim < assign_accept_cos:
            uncertainty_reason = "below_similarity_threshold"
            vocal_role = "unknown"
            if len(prototypes) >= 2 and top1_sim >= assign_accept_cos - overlap_stability_drop:
                overlap_suspected = True
                uncertainty_reason = "possible_overlap_or_mixed_voice"
        elif margin is not None and margin < top1_top2_margin:
            overlap_suspected = True
            uncertainty_reason = "ambiguous_top1_top2_margin"
            vocal_role = "unknown"
        else:
            assigned_singers = [top1_sid]
            vocal_role = "adlib" if item.get("source_kind") == "unaligned_vocal" else "lead"

        scored_windows.append(
            {
                "window_id": item["window_id"],
                "line_id": item.get("line_id"),
                "source_kind": item.get("source_kind", "vocal_window"),
                "start_sample": int(item["start_sample"]),
                "end_sample": int(item["end_sample"]),
                "singer_ids": assigned_singers,
                "cluster_id": top1_cid if assigned_singers else None,
                "vocal_role": vocal_role,
                "overlap_suspected": overlap_suspected,
                "uncertainty_reason": uncertainty_reason,
                "top1_similarity": round(top1_sim, 4) if top1_sid else None,
                "top2_similarity": round(top2_sim, 4) if top2_sim is not None else None,
                "margin": round(margin, 4) if margin is not None else None,
                "origin": "speaker_clustering",
            }
        )

    for item in rejected_items:
        scored_windows.append(
            {
                "window_id": item["window_id"],
                "line_id": item.get("line_id"),
                "source_kind": item.get("source_kind", "vocal_window"),
                "start_sample": int(item["start_sample"]),
                "end_sample": int(item["end_sample"]),
                "singer_ids": [],
                "cluster_id": None,
                "vocal_role": "adlib" if item["_reject_reason"] == "short_adlib_unconfirmed" else "unknown",
                "overlap_suspected": False,
                "uncertainty_reason": item["_reject_reason"],
                "top1_similarity": None,
                "top2_similarity": None,
                "margin": None,
                "origin": "speaker_clustering_rejected",
            }
        )

    scored_windows.sort(key=lambda w: (w["start_sample"], w["end_sample"], w["window_id"]))

    vocal_spans: list[dict[str, Any]] = []
    for w in scored_windows:
        s, e = w["start_sample"], w["end_sample"]
        if e <= s:
            continue
        if vocal_spans:
            prev = vocal_spans[-1]
            same_identity = (
                prev["singer_ids"] == w["singer_ids"]
                and prev["vocal_role"] == w["vocal_role"]
                and prev["uncertainty_reason"] == w["uncertainty_reason"]
                and prev["overlap_suspected"] == w["overlap_suspected"]
            )
            if same_identity and s <= prev["end_sample"] + int(sample_rate * 0.15):
                prev["end_sample"] = max(prev["end_sample"], e)
                prev["end_s"] = master_sample_to_seconds(prev["end_sample"], sample_rate)
                prev["window_ids"].append(w["window_id"])
                continue
            if s < prev["end_sample"]:
                mid = (s + prev["end_sample"]) // 2
                if mid > prev["start_sample"] and mid < e:
                    prev["end_sample"] = mid
                    prev["end_s"] = master_sample_to_seconds(mid, sample_rate)
                    s = mid
        vocal_spans.append(
            {
                "span_id": f"vocal-{len(vocal_spans) + 1:03d}",
                "start_sample": s,
                "end_sample": e,
                "start_s": master_sample_to_seconds(s, sample_rate),
                "end_s": master_sample_to_seconds(e, sample_rate),
                "singer_ids": list(w["singer_ids"]),
                "cluster_id": w["cluster_id"],
                "vocal_role": w["vocal_role"],
                "overlap_suspected": bool(w["overlap_suspected"]),
                "uncertainty_reason": w["uncertainty_reason"],
                "origin": w["origin"],
                "window_ids": [w["window_id"]],
                "user_overridden": False,
            }
        )

    clusters_public = [
        {
            "cluster_id": p["cluster_id"],
            "singer_id": p["singer_id"],
            "label": p["label"],
            "window_count": p["window_count"],
            "total_duration_s": p["total_duration_s"],
            "representative_clips": p["representative_clips"],
            "embedding_dim": len(p["centroid"]),
        }
        for p in prototypes
    ]

    accepted_s = sum(
        (sp["end_sample"] - sp["start_sample"]) / float(max(1, sample_rate))
        for sp in vocal_spans
        if sp["singer_ids"]
    )
    total_s = sum((sp["end_sample"] - sp["start_sample"]) / float(max(1, sample_rate)) for sp in vocal_spans)

    return {
        "model_id": model_id,
        "preprocess_version": preprocess_version,
        "thresholds": {
            "cluster_merge_cos": cluster_merge_cos,
            "assign_accept_cos": assign_accept_cos,
            "top1_top2_margin": top1_top2_margin,
            "min_valid_window_s": min_valid_window_s,
        },
        "clusters": clusters_public,
        "cluster_centroids": {p["cluster_id"]: p["centroid"] for p in prototypes},
        "windows": scored_windows,
        "vocal_spans": vocal_spans,
        "summary": {
            "cluster_count": len(clusters_public),
            "window_count": len(scored_windows),
            "accepted_window_count": sum(1 for w in scored_windows if w["singer_ids"]),
            "uncertain_window_count": sum(1 for w in scored_windows if not w["singer_ids"]),
            "overlap_suspected_count": sum(1 for w in scored_windows if w["overlap_suspected"]),
            "auto_coverage_ratio": round(accepted_s / total_s, 4) if total_s > 0 else 0.0,
        },
    }


def compare_anchor_reference(
    anchor_embedding: list[float],
    cluster_centroids: dict[str, list[float]],
    *,
    anchor_model_id: str,
    anchor_preprocess_version: str,
    expected_model_id: str = "campplus-cn-common",
    expected_preprocess_version: str = CAMPPLUS_PREPROCESS_VERSION,
) -> dict[str, Any]:
    """Compare a user-chosen anchor audio embedding against cluster centroids."""
    if anchor_model_id != expected_model_id or anchor_preprocess_version != expected_preprocess_version:
        raise ValueError("ANCHOR_EMBEDDING_VERSION_MISMATCH")
    norm = _l2_normalize(anchor_embedding)
    if norm is None:
        raise ValueError("ANCHOR_EMBEDDING_INVALID")
    scores = []
    for cid, centroid in cluster_centroids.items():
        c_norm = _l2_normalize(centroid)
        if c_norm is None or len(c_norm) != len(norm):
            continue
        scores.append({"cluster_id": cid, "cosine_similarity": round(cosine_similarity(norm, c_norm), 4)})
    scores.sort(key=lambda x: x["cosine_similarity"], reverse=True)
    return {
        "model_id": expected_model_id,
        "preprocess_version": expected_preprocess_version,
        "scores": scores,
        "note": "余弦相似度仅作候选参考，不代表概率或真实身份确认。",
    }


def suggest_cast_map_migration(
    *,
    previous_vocal_spans: list[dict[str, Any]],
    previous_cast_map: dict[str, dict[str, Any]],
    new_vocal_spans: list[dict[str, Any]],
    min_overlap_ratio: float = 0.4,
) -> dict[str, dict[str, Any]]:
    """Propose cast-map migration across analysis reruns using time-interval overlap."""
    old_intervals: dict[str, list[tuple[int, int]]] = {}
    for sp in previous_vocal_spans:
        s, e = int(sp.get("start_sample", 0)), int(sp.get("end_sample", 0))
        if e <= s:
            continue
        for sid in sp.get("singer_ids") or []:
            old_intervals.setdefault(str(sid), []).append((s, e))

    new_intervals: dict[str, list[tuple[int, int]]] = {}
    for sp in new_vocal_spans:
        s, e = int(sp.get("start_sample", 0)), int(sp.get("end_sample", 0))
        if e <= s:
            continue
        for sid in sp.get("singer_ids") or []:
            new_intervals.setdefault(str(sid), []).append((s, e))

    def _intersection_total(a_list: list[tuple[int, int]], b_list: list[tuple[int, int]]) -> int:
        total = 0
        for a_s, a_e in a_list:
            for b_s, b_e in b_list:
                lo, hi = max(a_s, b_s), min(a_e, b_e)
                if hi > lo:
                    total += hi - lo
        return total

    suggestions: dict[str, dict[str, Any]] = {}
    for new_sid, n_spans in new_intervals.items():
        new_total = sum(e - s for s, e in n_spans)
        if new_total <= 0:
            continue
        best_old: str | None = None
        best_ratio = 0.0
        for old_sid, o_spans in old_intervals.items():
            if old_sid not in previous_cast_map:
                continue
            inter = _intersection_total(n_spans, o_spans)
            ratio = inter / float(new_total)
            if ratio > best_ratio:
                best_ratio = ratio
                best_old = old_sid
        if best_old is not None and best_ratio >= min_overlap_ratio:
            suggestions[new_sid] = {
                "suggested_from_singer_id": best_old,
                "overlap_ratio": round(best_ratio, 4),
                "cast_entry": previous_cast_map[best_old],
                "advisory": True,
            }
    return suggestions
