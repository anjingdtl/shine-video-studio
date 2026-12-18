"""Local agent CLI & Python client for invoking a remote headless Shine (Colab) server.

Authenticates with ``Authorization: Bearer <token>`` (never embedding secrets in
code or logs). Supports health checks, project inspection, and end-to-end
Ref2VA shot production + MP4 download.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any

import httpx


class ShineRemoteClient:
    def __init__(self, base_url: str, token: str, *, timeout: float = 60.0):
        self.base_url = base_url.rstrip("/")
        self.token = token.strip()
        if not self.base_url:
            raise ValueError("SHINE_REMOTE_URL is required")
        if not self.token:
            raise ValueError("SHINE_REMOTE_TOKEN is required")
        self._client = httpx.Client(
            base_url=self.base_url,
            headers={"Authorization": f"Bearer {self.token}"},
            timeout=timeout,
            follow_redirects=False,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> ShineRemoteClient:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def _json(self, resp: httpx.Response) -> Any:
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP {resp.status_code} {resp.request.method} {resp.request.url}: {resp.text[:800]}")
        return resp.json()

    def health(self) -> dict[str, Any]:
        return self._json(self._client.get("/health"))

    def system_status(self) -> dict[str, Any]:
        return self._json(self._client.get("/api/v1/system/status"))

    def tela_status(self) -> dict[str, Any]:
        return self._json(self._client.get("/api/v1/setup/tela"))

    def list_projects(self) -> list[dict[str, Any]]:
        return self._json(self._client.get("/api/v1/projects"))

    def create_project(self, title: str, description: str = "", language: str = "Mandarin Chinese") -> dict[str, Any]:
        return self._json(
            self._client.post(
                "/api/v1/projects",
                json={"title": title, "description": description, "language": language},
            )
        )

    def upload_and_lock_asset(
        self,
        project_id: str,
        file_path: Path,
        *,
        kind: str = "image",
        role: str = "character",
        entity_id: str | None = None,
    ) -> dict[str, Any]:
        content = file_path.read_bytes()
        data = {"asset_kind": kind, "role": role}
        if entity_id:
            data["entity_id"] = entity_id
        asset = self._json(
            self._client.post(
                f"/api/v1/projects/{project_id}/assets",
                data=data,
                files={"file": (file_path.name, content)},
            )
        )
        asset_id = asset["id"]
        for action, suffix in (("asset_approve", "approve"), ("asset_lock", "lock")):
            grant = self._json(
                self._client.post(
                    "/api/v1/preparation/approval-grants",
                    json={"action": action, "target_id": asset_id},
                )
            )
            asset = self._json(
                self._client.post(
                    f"/api/v1/assets/{asset_id}/{suffix}",
                    json={
                        "grant_id": grant["grant_id"],
                        "snapshot": grant["snapshot"],
                        "evidence": "colab-operator",
                    },
                )
            )
        return asset

    def freeze_style(
        self,
        project_id: str,
        *,
        film_type: str = "live_action",
        visual_style: str = "Cinematic natural realism, 35mm lens, natural skin texture, filmic contrast",
    ) -> dict[str, Any]:
        draft = {
            "film_type": film_type,
            "photography_language": visual_style,
            "shot_blocking": "Grounded single-camera blocking with clear spatial continuity",
            "color_palette": "Warm tungsten highlights with cool slate shadows",
            "lighting_tone": "Motivated practical soft key with gentle rim light",
            "lens_texture": "35mm anamorphic cinema lens, organic film grain, shallow depth of field",
            "editing_rhythm": "Measured narrative pacing with clean motivated cuts",
            "sound_performance": "Clean natural room ambience, synced foley, realistic voice presence",
        }
        self._json(self._client.put(f"/api/v1/projects/{project_id}/style/draft", json=draft))
        return self._json(
            self._client.post(
                f"/api/v1/projects/{project_id}/style/freeze",
                json={"approval_note": "remote operator production"},
            )
        )

    def create_and_bind_shot(
        self,
        project_id: str,
        *,
        name: str,
        scene_summary: str,
        duration_s: float,
        bindings: list[dict[str, Any]],
        dialogue: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        shot = self._json(
            self._client.post(
                f"/api/v1/projects/{project_id}/shots",
                json={
                    "name": name,
                    "spec": {
                        "story_beat": scene_summary,
                        "duration_target_s": max(4.0, float(duration_s)),
                        "camera": {"shot_size": "medium shot", "movement": "slow push in"},
                        "dialogue": dialogue or [],
                    },
                    "bindings": bindings,
                },
            )
        )
        return shot

    def create_job(
        self,
        project_id: str,
        shot_id: str,
        *,
        provider: str = "tela",
        width: int = 672,
        height: int = 384,
        fps: int = 24,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "shot_id": shot_id,
            "provider": provider,
            "output": {"width": width, "height": height, "fps": fps},
        }
        if provider == "tela":
            payload["generation_strategy"] = {
                "variant_id": "h3-ref2va-int8-convrot",
                "accelerator_id": "native20",
            }
        return self._json(self._client.post(f"/api/v1/projects/{project_id}/jobs", json=payload))

    def get_job(self, job_id: str) -> dict[str, Any]:
        return self._json(self._client.get(f"/api/v1/jobs/{job_id}"))

    def wait_for_job(self, job_id: str, *, poll_s: float = 3.0, timeout_s: float = 3600.0) -> dict[str, Any]:
        terminal = {"PASSED", "FAILED", "CANCELLED", "NEEDS_REVIEW"}
        deadline = time.monotonic() + timeout_s
        last_status = None
        while time.monotonic() < deadline:
            job = self.get_job(job_id)
            status = job.get("status")
            if status != last_status:
                print(f"[job {job_id}] status={status}", flush=True)
                last_status = status
            if status in terminal:
                return job
            time.sleep(poll_s)
        raise TimeoutError(f"Job {job_id} did not reach terminal state within {timeout_s}s")

    def download_job_media(self, job_id: str, output_path: Path) -> Path:
        with self._client.stream("GET", f"/api/v1/jobs/{job_id}/media") as resp:
            if resp.status_code >= 400:
                body = resp.read().decode("utf-8", errors="replace")
                raise RuntimeError(f"Download failed HTTP {resp.status_code}: {body[:500]}")
            output_path.parent.mkdir(parents=True, exist_ok=True)
            with output_path.open("wb") as handle:
                for chunk in resp.iter_bytes(65536):
                    handle.write(chunk)
        return output_path


def _resolve_auth(args: argparse.Namespace) -> tuple[str, str]:
    url = (args.url or os.getenv("SHINE_REMOTE_URL") or "").strip()
    token = (args.token or os.getenv("SHINE_REMOTE_TOKEN") or "").strip()
    if not url or not token:
        raise SystemExit("Provide --url/--token or set SHINE_REMOTE_URL and SHINE_REMOTE_TOKEN.")
    return url, token


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Remote client for headless Shine Video Studio on Colab")
    parser.add_argument("--url", default="", help="Remote Shine HTTPS URL (or SHINE_REMOTE_URL)")
    parser.add_argument("--token", default="", help="Bearer API token (or SHINE_REMOTE_TOKEN)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("health", help="Check /health and /api/v1/system/status")
    sub.add_parser("projects", help="List remote projects")

    p_status = sub.add_parser("status", help="Inspect a job status")
    p_status.add_argument("job_id")

    p_dl = sub.add_parser("download", help="Download rendered media for a job")
    p_dl.add_argument("job_id")
    p_dl.add_argument("--out", required=True, help="Local output file path")

    p_prod = sub.add_parser("produce", help="Create project, upload reference(s), render one shot, download MP4")
    p_prod.add_argument("--title", default="Colab Remote Production")
    p_prod.add_argument("--prompt", required=True, help="Scene action summary for the shot")
    p_prod.add_argument("--image", action="append", required=True, help="Reference image path (repeat for multiple)")
    p_prod.add_argument("--provider", choices=["tela", "comfyui", "mock"], default="tela")
    p_prod.add_argument("--duration", type=float, default=5.0)
    p_prod.add_argument("--width", type=int, default=672)
    p_prod.add_argument("--height", type=int, default=384)
    p_prod.add_argument("--out", required=True, help="Local path to save the rendered video")

    args = parser.parse_args(argv)
    url, token = _resolve_auth(args)

    with ShineRemoteClient(url, token) as client:
        if args.cmd == "health":
            print(
                json.dumps(
                    {"health": client.health(), "system": client.system_status(), "tela": client.tela_status()},
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        if args.cmd == "projects":
            print(json.dumps(client.list_projects(), ensure_ascii=False, indent=2))
            return 0
        if args.cmd == "status":
            print(json.dumps(client.get_job(args.job_id), ensure_ascii=False, indent=2))
            return 0
        if args.cmd == "download":
            saved = client.download_job_media(args.job_id, Path(args.out))
            print(f"Downloaded {saved} ({saved.stat().st_size} bytes)")
            return 0
        if args.cmd == "produce":
            project = client.create_project(args.title)
            pid = project["id"]
            bindings = []
            for idx, img in enumerate(args.image):
                use_as = "subject" if idx == 0 else "picture"
                role = "character" if idx == 0 else "scene"
                asset = client.upload_and_lock_asset(pid, Path(img), kind="image", role=role)
                bindings.append({"asset_id": asset["id"], "use_as": use_as, "role": role})
            client.freeze_style(pid)
            shot = client.create_and_bind_shot(
                pid,
                name="shot-001",
                scene_summary=args.prompt,
                duration_s=args.duration,
                bindings=bindings,
            )
            job = client.create_job(
                pid,
                shot["id"],
                provider=args.provider,
                width=args.width,
                height=args.height,
            )
            final = client.wait_for_job(job["id"])
            print(json.dumps(final, ensure_ascii=False, indent=2))
            if final.get("status") != "PASSED":
                return 2
            if not final.get("artifact_id"):
                print("Job PASSED in simulated/mock mode (no real video artifact to download).")
                return 0
            saved = client.download_job_media(job["id"], Path(args.out))
            print(f"Saved rendered video to {saved} ({saved.stat().st_size} bytes)")
            return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
