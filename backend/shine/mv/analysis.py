"""Lightweight local FFmpeg-based music waveform, energy, silence/cut-point, and LRC analysis.

Advisory only: never blocks manual segment editing or production, never alters the
master file, and never labels energy dips as confirmed vocal boundaries.
"""

from __future__ import annotations

import array
import math
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_LRC_LINE_RE = re.compile(r"^((?:\[\d{1,2}:\d{2}(?:\.\d{1,3})?\])+)\s*(.*)$")
_LRC_TS_RE = re.compile(r"\[(\d{1,2}):(\d{2})(?:\.(\d{1,3}))?\]")


@dataclass(frozen=True)
class MusicAnalysisResult:
    analyzer_name: str
    analyzer_version: str
    waveform_peaks: list[float]
    energy_curve: list[dict[str, Any]]
    candidate_silences: list[dict[str, Any]]
    candidate_beats: list[dict[str, Any]]
    candidate_sections: list[dict[str, Any]]
    lyrics_cues: list[dict[str, Any]]
    estimated_bpm: float | None


def parse_lrc_lyrics(lyrics_text: str, *, sample_rate: int, decoded_samples: int) -> list[dict[str, Any]]:
    """Parse optional LRC timestamped lyrics into advisory cue items."""
    cues: list[dict[str, Any]] = []
    if not lyrics_text or sample_rate <= 0 or decoded_samples <= 0:
        return cues
    for raw_line in lyrics_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _LRC_LINE_RE.match(line)
        if not match:
            continue
        ts_block, text = match.group(1), match.group(2).strip()
        for ts_m in _LRC_TS_RE.finditer(ts_block):
            mins = int(ts_m.group(1))
            secs = int(ts_m.group(2))
            frac_str = ts_m.group(3) or "0"
            frac = int(frac_str) / (10 ** len(frac_str))
            t_s = mins * 60.0 + secs + frac
            sample_idx = max(0, min(decoded_samples, int(round(t_s * sample_rate))))
            cues.append(
                {
                    "time_s": round(t_s, 3),
                    "sample": sample_idx,
                    "text": text,
                    "source": "lrc_advisory",
                    "confidence": "advisory",
                }
            )
    cues.sort(key=lambda item: item["sample"])
    return cues


def analyze_music_master(
    master_path: Path,
    *,
    sample_rate: int,
    decoded_samples: int,
    lyrics_text: str = "",
    peak_bins: int = 360,
    ffmpeg_path: str = "ffmpeg",
) -> MusicAnalysisResult:
    """Compute advisory waveform peaks, energy envelope, energy-dip cut points, and BPM estimate."""
    ffmpeg = shutil.which(ffmpeg_path)
    if not ffmpeg or not master_path.is_file():
        return MusicAnalysisResult(
            analyzer_name="ffmpeg_energy_v1",
            analyzer_version="1.0.0",
            waveform_peaks=[],
            energy_curve=[],
            candidate_silences=[],
            candidate_beats=[],
            candidate_sections=[],
            lyrics_cues=parse_lrc_lyrics(lyrics_text, sample_rate=sample_rate, decoded_samples=decoded_samples),
            estimated_bpm=None,
        )

    # Downmix to mono 8000 Hz s16le in memory for fast waveform & RMS analysis (1 min = ~960 KB).
    analysis_sr = 8000
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-i",
        str(master_path),
        "-map",
        "0:a:0",
        "-ac",
        "1",
        "-ar",
        str(analysis_sr),
        "-f",
        "s16le",
        "-acodec",
        "pcm_s16le",
        "pipe:1",
    ]
    proc = subprocess.run(cmd, capture_output=True, timeout=90, check=False)
    if proc.returncode != 0 or not proc.stdout:
        return MusicAnalysisResult(
            analyzer_name="ffmpeg_energy_v1",
            analyzer_version="1.0.0",
            waveform_peaks=[],
            energy_curve=[],
            candidate_silences=[],
            candidate_beats=[],
            candidate_sections=[],
            lyrics_cues=parse_lrc_lyrics(lyrics_text, sample_rate=sample_rate, decoded_samples=decoded_samples),
            estimated_bpm=None,
        )

    samples = array.array("h")
    raw_len = len(proc.stdout) - (len(proc.stdout) % 2)
    samples.frombytes(proc.stdout[:raw_len])
    total_a = len(samples)
    if total_a == 0:
        return MusicAnalysisResult(
            analyzer_name="ffmpeg_energy_v1",
            analyzer_version="1.0.0",
            waveform_peaks=[],
            energy_curve=[],
            candidate_silences=[],
            candidate_beats=[],
            candidate_sections=[],
            lyrics_cues=parse_lrc_lyrics(lyrics_text, sample_rate=sample_rate, decoded_samples=decoded_samples),
            estimated_bpm=None,
        )

    duration_s = decoded_samples / float(sample_rate)
    # 1. Waveform peaks normalized [0, 1]
    bins = max(32, min(int(peak_bins), total_a))
    bin_size = total_a / float(bins)
    peaks: list[float] = []
    for i in range(bins):
        lo = int(i * bin_size)
        hi = max(lo + 1, min(total_a, int((i + 1) * bin_size)))
        peak = max(abs(samples[j]) for j in range(lo, hi)) / 32768.0
        peaks.append(round(min(1.0, peak), 4))

    # 2. 0.1s hop RMS energy curve
    hop = max(1, int(analysis_sr * 0.1))
    energy_curve: list[dict[str, Any]] = []
    rms_vals: list[float] = []
    for start in range(0, total_a, hop):
        end = min(total_a, start + hop)
        if end <= start:
            continue
        sq = sum((samples[j] / 32768.0) ** 2 for j in range(start, end))
        rms = math.sqrt(sq / (end - start))
        t_s = (start / float(total_a)) * duration_s
        rms_vals.append(rms)
        energy_curve.append({"time_s": round(t_s, 3), "rms": round(rms, 5)})

    # 3. Advisory energy-dip candidate cut points (strictly labeled energy_dip, NOT confirmed vocal boundaries)
    candidate_silences: list[dict[str, Any]] = []
    if len(rms_vals) >= 5:
        sorted_rms = sorted(rms_vals)
        low_thresh = sorted_rms[max(0, int(len(sorted_rms) * 0.25))] * 1.15
        last_t = -2.0
        for idx in range(2, len(rms_vals) - 2):
            val = rms_vals[idx]
            if val <= low_thresh and val <= rms_vals[idx - 1] and val <= rms_vals[idx + 1]:
                t_s = energy_curve[idx]["time_s"]
                if t_s - last_t >= 1.5:
                    sample_pos = max(0, min(decoded_samples, int(round(t_s * sample_rate))))
                    candidate_silences.append(
                        {
                            "time_s": t_s,
                            "sample": sample_pos,
                            "kind": "energy_dip_advisory",
                            "rms": energy_curve[idx]["rms"],
                        }
                    )
                    last_t = t_s

    # 4. Lightweight onset/beat suggestions via positive spectral-flux proxy (RMS delta)
    candidate_beats: list[dict[str, Any]] = []
    if len(rms_vals) >= 4:
        deltas = [max(0.0, rms_vals[i] - rms_vals[i - 1]) for i in range(1, len(rms_vals))]
        avg_d = sum(deltas) / max(1, len(deltas))
        thresh = avg_d * 1.8
        last_bt = -0.35
        for i, d in enumerate(deltas, start=1):
            if d > thresh and d >= deltas[max(0, i - 2)]:
                t_s = energy_curve[i]["time_s"]
                if t_s - last_bt >= 0.35:
                    sample_pos = max(0, min(decoded_samples, int(round(t_s * sample_rate))))
                    candidate_beats.append({"time_s": t_s, "sample": sample_pos, "strength": round(d, 5)})
                    last_bt = t_s

    estimated_bpm: float | None = None
    if len(candidate_beats) >= 4:
        intervals = [
            candidate_beats[i]["time_s"] - candidate_beats[i - 1]["time_s"]
            for i in range(1, len(candidate_beats))
            if 0.3 <= (candidate_beats[i]["time_s"] - candidate_beats[i - 1]["time_s"]) <= 1.2
        ]
        if intervals:
            intervals.sort()
            median_iv = intervals[len(intervals) // 2]
            if median_iv > 0:
                bpm = 60.0 / median_iv
                while bpm < 70.0:
                    bpm *= 2.0
                while bpm > 170.0:
                    bpm /= 2.0
                estimated_bpm = round(bpm, 1)

    # 5. Coarse advisory sections (high vs low energy regions)
    candidate_sections: list[dict[str, Any]] = []
    if energy_curve:
        median_rms = sorted(rms_vals)[len(rms_vals) // 2]
        step_s = max(6.0, min(12.0, duration_s / max(1, round(duration_s / 8.0))))
        t = 0.0
        idx_sec = 0
        while t < duration_s - 0.5:
            t_end = min(duration_s, t + step_s)
            win = [e["rms"] for e in energy_curve if t <= e["time_s"] < t_end]
            mean_e = sum(win) / max(1, len(win))
            label = "chorus_or_high_energy" if mean_e >= median_rms * 1.1 else "verse_or_calm"
            candidate_sections.append(
                {
                    "index": idx_sec + 1,
                    "start_s": round(t, 3),
                    "end_s": round(t_end, 3),
                    "label": label,
                    "advisory": True,
                }
            )
            t = t_end
            idx_sec += 1

    lyrics_cues = parse_lrc_lyrics(lyrics_text, sample_rate=sample_rate, decoded_samples=decoded_samples)
    return MusicAnalysisResult(
        analyzer_name="ffmpeg_energy_v1",
        analyzer_version="1.0.0",
        waveform_peaks=peaks,
        energy_curve=energy_curve,
        candidate_silences=candidate_silences,
        candidate_beats=candidate_beats,
        candidate_sections=candidate_sections,
        lyrics_cues=lyrics_cues,
        estimated_bpm=estimated_bpm,
    )
