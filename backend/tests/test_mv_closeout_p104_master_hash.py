"""P1-04 close-out: a delivery is anchored to the master hash frozen with the master's record.

``mv_deliveries.master_sha256_before/after`` used to prove only that the master file stayed
the same while it was being muxed.  The authority is the hash ``MVMusicMaster.sha256`` froze
at import - the master the candidates' audio<->frame mapping was built for - so the file being
delivered must equal it before anything is written and again afterwards.

Against a real ledger and real FFmpeg output these tests pin that:

- a normal delivery records exactly the frozen hash, and its audio starts on frame 0;
- a master rewritten, replaced by another song, truncated or removed after import is refused
  by name, and no delivery is recorded;
- a master rewritten while the assembly runs is refused;
- the three delivery profiles keep sample rate, channels and duration and add no offset, and
  the lossless ones are verified decoded-sample-for-decoded-sample on a lossless master;
- an audio track that the mux shifted past one frame is refused, never delivered.
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from shine.mv.delivery import DELIVERY_PROFILES, _probe_streams, mux_mv_with_master
from shine.mv.models import MVDelivery, MVMusicMaster, MVProject
from shine.mv.service import assemble_mv_delivery, import_music_master
from shine.mv.timeline import MVTimelineError
from tests.mv_closeout_support import MVStudio, make_wav

pytestmark = pytest.mark.integration

FPS = 24
MASTER_SECONDS = 12
LOSSLESS = {"stream_copy", "lossless_master"}


class _Refused:
    """``with _Refused("CODE", 409): ...`` - the block must raise that named refusal."""

    def __init__(self, code: str, status: int = 409):
        self.code, self.status = code, status
        self.error: HTTPException | None = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        assert exc_type is HTTPException, exc
        assert exc.status_code == self.status, exc.detail  # type: ignore[attr-defined]
        assert exc.detail["code"] == self.code, exc.detail  # type: ignore[attr-defined]
        self.error = exc  # type: ignore[assignment]
        return True


def _master(studio: MVStudio) -> MVMusicMaster:
    with studio.factory() as db:
        return db.get(MVMusicMaster, db.get(MVProject, studio.pid).current_master_id)


def _master_file(studio: MVStudio) -> Path:
    return studio.settings.data_dir / _master(studio).storage_path


def _deliver(studio: MVStudio, profile: str = "stream_copy") -> dict:
    with studio.factory.begin() as db:
        return assemble_mv_delivery(db, studio.settings, studio.pid, delivery_profile=profile)


def _deliveries(studio: MVStudio) -> list[MVDelivery]:
    with studio.factory() as db:
        return list(db.scalars(select(MVDelivery).where(MVDelivery.project_id == studio.pid)).all())


def _final_files(studio: MVStudio) -> list[str]:
    """Delivered cuts on disk (the intermediate video-only track is not a delivery).."""
    root = studio.settings.data_dir / "mv" / studio.pid / "deliveries"
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.rglob("*") if p.is_file() and not p.name.endswith("_video_only.mp4"))


def _produced(tmp_path: Path, *, master_format: str = "wav", max_segment_s: float = 5.5) -> MVStudio:
    """A studio whose segments are all shot against its current master (``wav``/``flac``/``mp3``)."""
    studio = MVStudio(tmp_path, max_segment_s=max_segment_s)
    if master_format != "wav":
        # A second master in another container becomes the current one, with its own timeline.
        converted = tmp_path / f"song.{master_format}"
        subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(tmp_path / "song.wav"),
                *{"flac": ["-c:a", "flac"], "mp3": ["-c:a", "libmp3lame", "-b:a", "320k"]}[master_format],
                str(converted),
            ],
            check=True,
        )
        with studio.factory.begin() as db:
            import_music_master(
                db, studio.settings, studio.pid, filename=f"song.{master_format}",
                raw_bytes=converted.read_bytes(),
            )
    studio.arrange()
    studio.shoot()
    return studio


def test_p104_a_delivery_records_the_hash_frozen_with_the_master_record(tmp_path: Path):
    studio = _produced(tmp_path)
    frozen = _master(studio).sha256
    assert frozen == hashlib.sha256(_master_file(studio).read_bytes()).hexdigest()

    result = _deliver(studio)

    # Before, after and the record all name one master: the one the mapping was built for.
    assert (result["master_sha256_before"], result["master_sha256_after"]) == (frozen, frozen)
    assert result["evidence"]["master_sha256_authoritative"] == frozen
    assert result["master_id"] == _master(studio).id
    # The cut is the whole timeline and the audio is the whole master, starting on frame 0.
    assert result["measured_video_frames"] == result["expected_video_frames"] == MASTER_SECONDS * FPS
    assert float(result["evidence"]["output_audio_start_time_s"]) == 0.0
    assert abs(result["measured_audio_duration_s"] - _master(studio).duration_s) <= 1.0 / 48000
    assert result["pcm_verified"] is True
    assert [item["job_id"] for item in result["selection_snapshot"]] == [
        job["id"] for job in studio.job_rows(studio.overview()["runs"][0]["id"])
    ]


@pytest.mark.parametrize(
    ("damage", "code"),
    [
        ("rewritten", "MV_MASTER_HASH_MISMATCH"),  # same path, same length, other bytes
        ("replaced_by_another_song", "MV_MASTER_HASH_MISMATCH"),  # a valid file of the same length
        ("truncated", "MV_MASTER_HASH_MISMATCH"),
        ("missing", "MV_MASTER_FILE_MISSING"),
    ],
)
def test_p104_a_master_that_is_no_longer_what_was_imported_is_refused_and_nothing_is_delivered(
    tmp_path: Path, damage, code
):
    studio = _produced(tmp_path)
    master_file = _master_file(studio)
    if damage == "rewritten":
        make_wav(master_file, freq=760.0)
    elif damage == "replaced_by_another_song":
        master_file.write_bytes(make_wav(tmp_path / "other_song.wav", freq=110.0).read_bytes())
    elif damage == "truncated":
        raw = master_file.read_bytes()
        master_file.write_bytes(raw[: len(raw) // 3])
    else:
        master_file.unlink()

    with _Refused(code) as refused:
        _deliver(studio)

    assert _deliveries(studio) == []
    assert _final_files(studio) == []
    if code == "MV_MASTER_HASH_MISMATCH":
        details = refused.error.detail["details"]  # type: ignore[union-attr]
        assert details["expected_master_sha256"] == _master(studio).sha256
        assert details["actual_master_sha256"] == hashlib.sha256(master_file.read_bytes()).hexdigest()


def test_p104_a_master_rewritten_while_the_assembly_runs_is_refused(tmp_path: Path, monkeypatch):
    studio = _produced(tmp_path)
    master_file = _master_file(studio)
    real_run = subprocess.run
    rewritten: list[str] = []

    def run_then_rewrite(*args, **kwargs):
        result = real_run(*args, **kwargs)
        if not rewritten and any(Path(str(part)).name.startswith(".mv_v001_") for part in args[0]):
            make_wav(master_file, freq=760.0)
            rewritten.append("after the mux")
        return result

    monkeypatch.setattr("shine.mv.delivery.subprocess.run", run_then_rewrite)

    with _Refused("MV_MASTER_MUTATED"):
        _deliver(studio)
    assert rewritten == ["after the mux"]  # the refusal came from the check after the mux
    assert _deliveries(studio) == []
    assert _final_files(studio) == []


@pytest.mark.parametrize("master_format", ["wav", "flac", "mp3"])
@pytest.mark.parametrize("profile", DELIVERY_PROFILES)
def test_p104_every_profile_keeps_the_master_and_adds_no_offset(
    tmp_path: Path, master_format: str, profile: str
):
    studio = _produced(tmp_path, master_format=master_format, max_segment_s=10.0)
    master = _master(studio)

    result = _deliver(studio, profile)

    assert result["delivery_profile"] == profile
    assert (result["master_sha256_before"], result["master_sha256_after"]) == (master.sha256, master.sha256)
    # No resampling, no remix, no trimming: the master's own rate, channels and length.
    assert (result["audio_sample_rate"], result["audio_channels"]) == (master.sample_rate, master.channels)
    assert result["measured_video_frames"] == result["expected_video_frames"] == MASTER_SECONDS * FPS
    # (A lossy master's container length is reported in its own time base; a lossless one exactly.)
    tolerance = 1.0 / FPS if master_format == "mp3" else 1.0 / master.sample_rate
    assert abs(result["measured_audio_duration_s"] - master.duration_s) <= tolerance
    assert abs(result["duration_delta_s"]) <= tolerance
    # The audio starts on frame 0, whatever start offset the source container reported for it.
    assert float(result["evidence"]["output_audio_start_time_s"]) == 0.0
    if profile == "high_quality_aac":
        # Lossy by declaration: it claims neither sample identity nor losslessness.
        assert result["pcm_verified"] is None
        assert result["evidence"]["is_lossy_delivery"] is True
    elif master_format == "mp3":
        # The encoder padding of a lossy master keeps the decoded lengths from matching across
        # containers; the record says so instead of claiming an exact match.
        assert result["pcm_verified"] is False
    else:
        assert result["pcm_verified"] is True
        pcm = result["evidence"]["pcm"]
        assert pcm["source_pcm_sha256"] == pcm["output_pcm_sha256"]
        assert pcm["source_pcm_bytes"] == pcm["output_pcm_bytes"]
        assert result["evidence"]["is_lossy_delivery"] is False
    assert hashlib.sha256(_master_file(studio).read_bytes()).hexdigest() == master.sha256


def test_p104_an_mp3_master_is_not_mistaken_for_a_shifted_track(tmp_path: Path):
    """An MP3's own start offset is encoder padding, not a moved first sample.

    The mapping is built on the decoded master, whose first sample sits on frame 0; the mux
    drops the container padding and starts at 0.  Comparing with the source's reported start
    would refuse every MP3 master.
    """
    studio = _produced(tmp_path, master_format="mp3", max_segment_s=10.0)
    result = _deliver(studio, "stream_copy")

    assert (result["container"], result["audio_stream_copied"]) == ("mp4", True)
    assert float(result["evidence"]["source_start_time_s"]) > 0.0  # the encoder delay
    assert float(result["evidence"]["output_audio_start_time_s"]) == 0.0


def test_p104_an_audio_track_the_mux_shifted_past_one_frame_is_refused(tmp_path: Path, monkeypatch):
    studio = _produced(tmp_path)

    def probe_with_shifted_audio(media_path: Path, **kwargs):
        payload = _probe_streams(media_path, **kwargs)
        if media_path.name.startswith(".mv_v001_"):  # the muxed cut being verified
            for stream in payload.get("streams") or []:
                if stream.get("codec_type") == "audio":
                    stream["start_time"] = "0.083333"  # two frames late
        return payload

    monkeypatch.setattr("shine.mv.delivery._probe_streams", probe_with_shifted_audio)

    # A verification failure of the assembly itself is reported as such, as every other one is.
    with _Refused("MV_DELIVERY_AUDIO_OFFSET", 500) as refused:
        _deliver(studio)
    assert refused.error.detail["details"] == {  # type: ignore[union-attr]
        "output_audio_start_s": 0.083333, "frame_period_s": pytest.approx(1 / FPS),
    }
    assert _deliveries(studio) == []
    assert _final_files(studio) == []


def test_p104_the_mux_refuses_before_writing_anything_when_the_master_is_not_the_frozen_one(tmp_path: Path):
    studio = _produced(tmp_path)
    _deliver(studio)
    video_only = studio.settings.data_dir / _deliveries(studio)[0].video_only_path
    out_dir = tmp_path / "refused"

    with pytest.raises(MVTimelineError) as refused:
        mux_mv_with_master(
            video_only_path=video_only,
            video_only_sha256="",
            expected_video_frames=MASTER_SECONDS * FPS,
            master_path=_master_file(studio),
            expected_master_sha256="0" * 64,
            output_dir=out_dir,
            output_stem="mv",
        )
    assert refused.value.code == "MV_MASTER_HASH_MISMATCH"
    assert refused.value.details["expected_master_sha256"] == "0" * 64
    assert not out_dir.exists()  # refused before a single byte was written


def test_p104_a_refusal_never_touches_an_earlier_delivery(tmp_path: Path):
    studio = _produced(tmp_path)
    first = _deliver(studio)
    output = studio.settings.data_dir / first["output_path"]
    delivered_sha = hashlib.sha256(output.read_bytes()).hexdigest()
    assert delivered_sha == first["output_sha256"]

    make_wav(_master_file(studio), freq=760.0)
    with _Refused("MV_MASTER_HASH_MISMATCH"):
        _deliver(studio)

    assert [row.version_no for row in _deliveries(studio)] == [1]
    assert hashlib.sha256(output.read_bytes()).hexdigest() == delivered_sha
    assert _final_files(studio) == [output.name]
