"""Shared stand-ins for the MV Studio close-out tests.

A real SQLite ledger, real FFmpeg clips, a scripted ComfyUI and a managed-renderer stand-in
that takes the real shared GPU lease.  Nothing here talks to a network, a model or the daily
data directory, so the Worker's real scheduling, settlement and lease code runs unchanged.
"""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
import wave
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from shine.comfy.client import ComfySubmissionUncertain
from shine.config import Settings
from shine.db import make_engine, make_session_factory
from shine.models import AuditEvent, Base
from shine.mv.models import MVJobAttempt, MVProductionRun, MVRenderJob
from shine.mv.service import (
    adopt_passed_candidate,
    control_mv_run,
    create_mv_project,
    get_mv_workspace_overview,
    import_music_master,
    save_timeline_segments,
    start_mv_production_run,
    upload_mv_reference_asset,
)
from shine.mv.timeline import VerifiedMasterSource, open_verified_master
from shine.platform_gpu import acquire_mv_gpu_lease, release_mv_gpu_lease

CLIP_COLORS = ["navy", "crimson", "teal", "orange", "purple", "maroon"]


def open_test_master(work_dir: Path, master: Path) -> VerifiedMasterSource:
    """Verify a test master through the production path, then stage it for slicing."""
    return open_verified_master(
        master,
        expected_sha256=hashlib.sha256(master.read_bytes()).hexdigest(),
        expected_byte_size=master.stat().st_size,
        staging_path=work_dir / "staged" / master.name,
    )


def make_wav(path: Path, *, freq: float, duration_s: float = 12.0, sample_rate: int = 48000) -> Path:
    buf = bytearray()
    for index in range(int(round(sample_rate * duration_s))):
        value = int(14000 * math.sin(2.0 * math.pi * freq * index / sample_rate))
        sample = value.to_bytes(2, "little", signed=True)
        buf += sample * 2
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(bytes(buf))
    return path


def make_png(path: Path, color: str) -> Path:
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"color=c={color}:s=128x128:d=0.04", "-frames:v", "1", str(path),
        ],
        check=True,
    )
    return path


def make_clip(path: Path, *, frames: int, color: str) -> Path:
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"color=c={color}:s=160x96:r=24:d={frames / 24:.6f}",
            "-frames:v", str(frames), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", str(path),
        ],
        check=True,
    )
    return path


TAIL_LATENT_ROWS = 12  # what one take saves: as many rows as 39 frames occupy (17*2+5 -> 5*2+2)


def latent_tail_bytes(*, rows: int = TAIL_LATENT_ROWS) -> bytes:
    """A minimal ComfyUI ``.latent`` (safetensors): one ``[1, 4, rows, 2, 2]`` float32 tensor."""
    header = json.dumps(
        {
            "latent_tensor": {"dtype": "F32", "shape": [1, 4, rows, 2, 2], "data_offsets": [0, rows * 16 * 4]},
            "__metadata__": {"prompt": "{}"},
        }
    ).encode("utf-8")
    header += b" " * ((-8 - len(header)) % 8)  # the data must start at a multiple of 8
    return len(header).to_bytes(8, "little") + header + bytes(rows * 16 * 4)


def _ordered_jobs(db: Session, run_id: str) -> list[MVRenderJob]:
    return list(
        db.scalars(select(MVRenderJob).where(MVRenderJob.run_id == run_id).order_by(MVRenderJob.ordinal)).all()
    )


class MVStudio:
    """One MV project on a 12 s master; ``5.5`` s segments give the chain [5.5, 3.25, 3.25].

    ``comfy=True`` is the configuration under which the Worker really produces: the injected
    ComfyUI stand-in then stands between the real Worker code and the renderer.
    """

    def __init__(self, tmp_path: Path, *, max_segment_s: float = 5.5, comfy: bool = False):
        self.root = tmp_path
        data_dir = tmp_path / "data"
        data_dir.mkdir(parents=True)
        url = f"sqlite:///{(data_dir / 'shine.db').as_posix()}"
        engine = make_engine(url)
        Base.metadata.create_all(engine)
        self.engine = engine
        self.factory = make_session_factory(engine)
        self.settings = Settings(
            data_dir=data_dir,
            database_url=url,
            render_provider="comfyui" if comfy else "mock",
            offline_simulation=not comfy,
        )
        with self.factory.begin() as db:
            self.pid = create_mv_project(
                db, title="Closeout Song", width=640, height=384, max_segment_s=max_segment_s
            )["id"]
            import_music_master(
                db, self.settings, self.pid, filename="song.wav",
                raw_bytes=make_wav(tmp_path / "song.wav", freq=330.0).read_bytes(),
            )
            self.singer = upload_mv_reference_asset(
                db, self.settings, self.pid, filename="singer.png",
                raw_bytes=make_png(tmp_path / "singer.png", "orange").read_bytes(),
                content_type="image/png", role="subject", name="Singer",
            )
            self.stage = upload_mv_reference_asset(
                db, self.settings, self.pid, filename="stage.png",
                raw_bytes=make_png(tmp_path / "stage.png", "blue").read_bytes(),
                content_type="image/png", role="scene", name="Stage",
            )

    def binding(self) -> list[dict[str, Any]]:
        return [{"source": "asset", "asset_id": self.singer["id"], "role": "subject", "name": "Singer"}]

    def overview(self) -> dict[str, Any]:
        with self.factory() as db:
            return get_mv_workspace_overview(db, self.pid)

    def payload(self, ov: dict[str, Any] | None = None, **patches: dict[str, Any]) -> list[dict[str, Any]]:
        ov = ov or self.overview()
        segments = []
        for seg in ov["timeline"]["segments"]:
            segments.append(
                {
                    "segment_key": seg["segment_key"],
                    "start_sample": seg["start_sample"],
                    "end_sample": seg["end_sample"],
                    "performance_mode": seg["performance_mode"],
                    "audio_lock_mode": seg["audio_lock_mode"],
                    "continuity_mode": seg["continuity_mode"],
                    "continuity_source_segment_key": seg["continuity_source_segment_key"],
                    "prompt_text": seg["prompt_text"],
                    "reference_bindings": seg["reference_bindings"],
                    "seed": seg["seed"],
                    "locked_by_user": seg["locked_by_user"],
                }
            )
        for key, patch in patches.items():
            next(item for item in segments if item["segment_key"] == key).update(patch)
        return segments

    def save(self, ov: dict[str, Any] | None = None, **patches: dict[str, Any]) -> int:
        ov = ov or self.overview()
        with self.factory.begin() as db:
            return save_timeline_segments(
                db, self.pid, expected_revision_no=ov["timeline"]["revision_no"],
                segments_in=self.payload(ov, **patches),
            )["revision_no"]

    def arrange(self, **patches: dict[str, Any]) -> dict[str, Any]:
        """Bind the reference, give every segment a prompt, optionally patch, and save."""
        ov = self.overview()
        segments = []
        for seg in self.payload(ov):
            seg["reference_bindings"] = self.binding()
            seg["prompt_text"] = f"<Picture 1> sings on stage, take {seg['segment_key']}."
            patch = patches.get(seg["segment_key"])
            if patch:
                seg.update(patch)
            segments.append(seg)
        with self.factory.begin() as db:
            save_timeline_segments(
                db, self.pid, expected_revision_no=ov["timeline"]["revision_no"], segments_in=segments
            )
        return self.overview()

    def start(self, *, keys: list[str] | None = None, idempotency_key: str | None = None) -> dict[str, Any]:
        """Freeze a run exactly as ``POST …/production-runs`` does."""
        with self.factory.begin() as db:
            return start_mv_production_run(
                db, self.settings, self.pid,
                scope_kind="segments" if keys else "all", segment_keys=keys, idempotency_key=idempotency_key,
            )

    def control(self, action: str, run_id: str) -> dict[str, Any]:
        with self.factory.begin() as db:
            return control_mv_run(db, self.pid, run_id, action)

    def finish_job(self, job: MVRenderJob) -> Path:
        """Record ``job`` as a finished take with a real frame-exact clip, outside the Worker."""
        clip = self.settings.data_dir / "mv" / self.pid / "candidates" / job.id / "clip.mp4"
        clip.parent.mkdir(parents=True, exist_ok=True)
        make_clip(clip, frames=job.target_frames, color=CLIP_COLORS[(job.ordinal - 1) % len(CLIP_COLORS)])
        job.status = "PASSED"
        job.trimmed_video_path = clip.relative_to(self.settings.data_dir).as_posix()
        job.trimmed_video_sha256 = hashlib.sha256(clip.read_bytes()).hexdigest()
        job.measured_frames = job.target_frames
        # The Worker also keeps the take's own final latent rows; a latent_hold continues from them.
        tail = clip.parent / "tail_latent.latent"
        tail.write_bytes(latent_tail_bytes())
        job.tail_latent_path = tail.relative_to(self.settings.data_dir).as_posix()
        job.tail_latent_sha256 = hashlib.sha256(tail.read_bytes()).hexdigest()
        return clip

    def shoot(self, *, keys: list[str] | None = None) -> list[str]:
        """Freeze a run and finish every job the way the Worker does, in timeline order."""
        res = self.start(keys=keys)
        job_ids = res["job_ids"]
        with self.factory.begin() as db:
            for job_id in job_ids:
                self.finish_job(db.get(MVRenderJob, job_id))
            db.flush()
            for job in _ordered_jobs(db, res["run_id"]):
                adopt_passed_candidate(db, job)
            run = db.get(MVProductionRun, res["run_id"])
            run.status = "COMPLETED"
            run.worker_id = None
        return job_ids

    # ---- ledger readers ---------------------------------------------------------------

    def run_row(self, run_id: str) -> dict[str, Any]:
        with self.factory() as db:
            run = db.get(MVProductionRun, run_id)
            return {
                "status": run.status,
                "worker_id": run.worker_id,
                "lease_id": run.lease_id,
                "lease_owner": run.lease_owner,
                "error_code": run.error_code,
            }

    def job_rows(self, run_id: str) -> list[dict[str, Any]]:
        with self.factory() as db:
            return [
                {
                    "id": job.id,
                    "segment_key": job.segment_key,
                    "status": job.status,
                    "failure_code": job.failure_code,
                    "provider_job_id": job.provider_job_id,
                    "prompt_graph_sha256": job.prompt_graph_sha256,
                    "attempt_count": job.attempt_count,
                }
                for job in _ordered_jobs(db, run_id)
            ]

    def attempt_rows(self, job_id: str) -> list[dict[str, Any]]:
        with self.factory() as db:
            return [
                {
                    "status": att.status,
                    "error_code": att.error_code,
                    "prompt_id": att.prompt_id,
                    "prompt_graph_sha256": att.prompt_graph_sha256,
                    "submit_intent_at": att.submit_intent_at,
                }
                for att in db.scalars(
                    select(MVJobAttempt).where(MVJobAttempt.job_id == job_id).order_by(MVJobAttempt.attempt_no)
                ).all()
            ]

    def audit_payloads(self, event_type: str, entity_id: str) -> list[dict[str, Any]]:
        with self.factory() as db:
            rows = db.scalars(
                select(AuditEvent).where(AuditEvent.event_type == event_type, AuditEvent.entity_id == entity_id)
            ).all()
            return [dict(row.payload) for row in rows]

    def leases(self) -> list[dict[str, Any]]:
        from shine.comfyops.models import ResourceLease

        with self.factory() as db:
            return [
                {"owner": row.owner, "status": row.status}
                for row in db.scalars(select(ResourceLease).order_by(ResourceLease.created_at)).all()
            ]


class _Submission:
    __slots__ = ("prompt_id", "graph", "extra_data", "polls", "finished", "short")

    def __init__(self, prompt_id: str, graph: dict[str, Any], extra_data: dict[str, Any] | None):
        self.prompt_id = prompt_id
        self.graph = graph
        self.extra_data = extra_data
        self.polls = 0
        self.finished = False
        self.short = False


class FakeComfy:
    """A scripted ComfyUI: records every accepted prompt and finishes prompts on demand.

    A prompt is finished as soon as it is accepted unless ``finish_on_submit`` is cleared, in
    which case the test finishes it from ``on_poll`` (invoked on every poll of an unfinished
    prompt, i.e. while the Worker is inside that job).  ``ack_lost`` queues the prompt and then
    loses the acknowledgement, as a dropped response would; ``ack_dropped`` accepts nothing and
    still fails the call.  Both leave the Worker holding a persisted submit intent and no
    prompt id.
    """

    def __init__(self, cache_dir: Path, *, ack_lost: bool = False, ack_dropped: bool = False):
        self.base_url = "http://127.0.0.1:9"
        cache_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir = cache_dir
        self.uploads: list[str] = []
        self.submissions: list[_Submission] = []
        self.queue_calls = 0
        self.ack_lost = ack_lost
        self.ack_dropped = ack_dropped
        self.finish_on_submit = True
        self.object_info_error: Exception | None = None
        self.on_poll: Any = None  # callable(prompt_id), invoked on every poll of an unfinished prompt
        self.fail_view_for: set[str] = set()
        self.bad_tail_latent = False  # the renderer saves a tail of the wrong shape
        self._clips: dict[tuple[int, bool], bytes] = {}

    def object_info(self):
        if self.object_info_error is not None:
            raise self.object_info_error
        return None

    def free_models(self, **_kwargs):
        return True

    def upload_file(self, filename, raw, **kwargs):
        self.uploads.append(filename)
        return {"name": filename, "subfolder": kwargs.get("subfolder") or ""}

    def frames_of(self, graph: dict[str, Any]) -> int:
        node = graph["31"]["inputs"]
        assert "length" in node, "the MV graph no longer keeps its frame count at node 31"
        return int(node["length"])

    def queue_prompt(self, prompt, *, extra_data=None):
        self.queue_calls += 1
        if self.ack_dropped:
            raise ComfySubmissionUncertain("The /prompt request failed before any response was received")
        sub = _Submission(f"fake-prompt-{self.queue_calls}", prompt, extra_data)
        self.submissions.append(sub)
        if self.finish_on_submit:
            sub.finished = True
        if self.ack_lost:
            raise ComfySubmissionUncertain("The /prompt request timed out after it may have been accepted")
        return {"prompt_id": sub.prompt_id}

    def finish(self, prompt_id: str, *, short: bool = False) -> None:
        for sub in self.submissions:
            if sub.prompt_id == prompt_id:
                sub.short = short
                sub.finished = True

    def submission(self, prompt_id: str) -> _Submission:
        return next(s for s in self.submissions if s.prompt_id == prompt_id)

    def _record(self, sub: _Submission) -> dict[str, Any]:
        outputs: dict[str, Any] = {
            "57": {"videos": [{"filename": f"{sub.prompt_id}.mp4", "subfolder": "shine", "type": "output"}]}
        }
        # Every MV graph saves the take's final latent rows; the history lists that file too.
        for node_id, node in sub.graph.items():
            if node.get("class_type") == "SaveLatent":
                outputs[node_id] = {
                    "latents": [{
                        "filename": "tail_00001_.latent",
                        "subfolder": str(node["inputs"]["filename_prefix"]).removeprefix("shine/"),
                        "type": "output",
                    }]
                }
        return {
            "status": {"status_str": "success"},
            "prompt": [0, sub.prompt_id, sub.graph, sub.extra_data, []],
            "extra_data": sub.extra_data,
            "outputs": outputs,
        }

    def history(self, prompt_id=None):
        if prompt_id:
            sub = next((s for s in self.submissions if s.prompt_id == prompt_id), None)
            return {prompt_id: self._record(sub)} if sub is not None and sub.finished else {}
        return {s.prompt_id: self._record(s) for s in self.submissions if s.finished}

    def queue(self):
        pending = []
        for sub in self.submissions:
            if sub.finished:
                continue
            sub.polls += 1
            pending.append([0, sub.prompt_id, sub.graph, sub.extra_data, []])
            if self.on_poll is not None:
                self.on_poll(sub.prompt_id)
        return {"queue_running": [], "queue_pending": pending}

    def view(self, filename, *, subfolder="", file_type="output"):
        if filename.endswith(".latent"):
            return latent_tail_bytes(rows=3 if self.bad_tail_latent else TAIL_LATENT_ROWS)
        prompt_id = filename.removesuffix(".mp4")
        sub = self.submission(prompt_id)
        if prompt_id in self.fail_view_for:
            raise RuntimeError(f"simulated download failure for {prompt_id}")
        frames = self.frames_of(sub.graph)
        key = (frames, sub.short)
        if key not in self._clips:
            clip = self.cache_dir / f"render_{frames}_{'short' if sub.short else 'full'}.mp4"
            make_clip(
                clip, frames=frames - 24 if sub.short else frames,
                color=CLIP_COLORS[len(self._clips) % len(CLIP_COLORS)],
            )
            self._clips[key] = clip.read_bytes()
            clip.unlink()
        return self._clips[key]


def install_fake_renderer(
    monkeypatch, client: FakeComfy, *, before_acquire=None, on_exit=None
) -> list[str]:
    """Replace the managed ComfyUI context with: the real GPU lease, the scripted client.

    Returns the list of lease owners the Worker asked for, in order.
    """
    owners: list[str] = []

    @contextmanager
    def _managed(platform_factory, settings, _runtime_root, *, owner, on_lease_acquired=None, **_kwargs):
        owners.append(owner)
        if before_acquire is not None:
            before_acquire()
        lease = acquire_mv_gpu_lease(platform_factory, settings.data_dir, owner=owner, budget_mb=16384)
        try:
            if on_lease_acquired is not None:
                on_lease_acquired(lease["lease_id"], owner)
            yield client, {}, lease["lease_id"]
        finally:
            release_mv_gpu_lease(platform_factory, settings.data_dir, lease_id=lease["lease_id"], owner=owner)
            if on_exit is not None:
                on_exit(owner)

    monkeypatch.setattr("shine.mv.worker.managed_mv_comfyui", _managed)
    return owners
