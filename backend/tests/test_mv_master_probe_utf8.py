"""Regression: a master whose metadata is UTF-8 (e.g. a Japanese song title) must probe.

On Windows with a GBK console, ``subprocess.run(..., text=True)`` decoded ffprobe's UTF-8
JSON with the locale codec; the reader thread died and the empty output was misreported as
``MV_MASTER_NO_AUDIO_STREAM``.  The MV probe/mux chain now decodes process text as UTF-8.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from shine.config import Settings
from shine.db import make_engine, make_session_factory
from shine.models import Base
from shine.mv.models import MVMusicMaster
from shine.mv.service import create_mv_project, get_mv_workspace_overview, import_music_master
from shine.mv.timeline import probe_music_master

pytestmark = pytest.mark.integration


def _make_mp3_with_japanese_metadata(path: Path) -> Path:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg is unavailable")
    subprocess.run(
        [
            ffmpeg, "-v", "error", "-y",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-ac", "2",
            "-metadata", "title=小野リサ - Fly Me to the Moon",
            "-metadata", "artist=小野リサ",
            "-c:a", "libmp3lame", "-b:a", "192k", str(path),
        ],
        capture_output=True, check=True,
    )
    return path


def test_probe_reads_utf8_metadata(tmp_path: Path) -> None:
    mp3 = _make_mp3_with_japanese_metadata(tmp_path / "fly.mp3")
    probed = probe_music_master(mp3)
    assert probed.sample_rate == 44100
    assert probed.channels == 2
    assert probed.duration_s > 1.9
    assert probed.decoded_samples > 0


def test_import_master_with_utf8_metadata_builds_timeline(tmp_path: Path) -> None:
    mp3 = _make_mp3_with_japanese_metadata(tmp_path / "fly.mp3")
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    url = f"sqlite:///{(data_dir / 'shine.db').as_posix()}"
    engine = make_engine(url)
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)
    settings = Settings(data_dir=data_dir, database_url=url, render_provider="mock", offline_simulation=True)
    with factory.begin() as db:
        pid = create_mv_project(db, title="UTF-8 master", width=640, height=384)["id"]
        res = import_music_master(
            db, settings, pid,
            filename="fly_me_60s.mp3", raw_bytes=mp3.read_bytes(), content_type="audio/mpeg",
        )
        master = db.get(MVMusicMaster, res["master_id"])
        overview = get_mv_workspace_overview(db, pid)
    assert master is not None and master.sample_rate == 44100
    assert overview["master"]["decoded_samples"] > 0
    assert overview["timeline"]["segments"], "initial full-coverage timeline must exist"
