"""Strict loopback HTTP client for managed ``tela serve`` (v0.5.23 contract).

Design invariants (plan §5):
- ``trust_env=False`` always; loopback requests never inherit host proxies.
- Zero implicit retries or redirects on ``POST /v1/videos``.
- Any ambiguous transport failure after sending ``POST /v1/videos`` (timeout,
  broken connection, 5xx, 202 missing valid ``id``) raises
  ``TelaSubmissionUncertain`` so the caller persists ``UNKNOWN`` and never
  blindly resubmits.
- Never include Bearer keys, base64 blobs, or local host paths in errors.
"""
from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{1,127}$")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class TelaClientError(RuntimeError):
    """Definite non-uncertain error from Tela HTTP contract."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int | None = None,
        param: str | None = None,
        upstream_code: str | None = None,
        retryable: bool = False,
        retry_after_s: float | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.param = param
        self.upstream_code = upstream_code
        self.retryable = retryable
        self.retry_after_s = retry_after_s


class TelaSubmissionUncertain(RuntimeError):
    """Raised when ``POST /v1/videos`` outcome cannot be proven not-sent."""

    def __init__(self, message: str, *, reason: str = "TELA_SUBMIT_UNCERTAIN", status_code: int | None = None):
        super().__init__(message)
        self.code = reason
        self.status_code = status_code


@dataclass(frozen=True)
class TelaSubmitReceipt:
    video_id: str
    status: str
    model: str | None
    raw: dict[str, Any]


def validate_loopback_base_url(base_url: str) -> str:
    parsed = urlparse(base_url.strip())
    if parsed.scheme != "http" or (parsed.hostname or "").lower() not in _LOOPBACK_HOSTS or not parsed.port:
        raise TelaClientError("TELA_LOOPBACK_REQUIRED", "Tela 服务地址仅允许本机环回 HTTP 端口。")
    return f"http://{parsed.hostname}:{parsed.port}"


def validate_video_id(video_id: str) -> str:
    if not isinstance(video_id, str) or not _VIDEO_ID_RE.fullmatch(video_id):
        raise TelaClientError("TELA_INVALID_VIDEO_ID", "Tela 返回的任务编号格式无效。")
    return video_id


def _parse_error_body(resp: httpx.Response) -> tuple[str, str | None, str | None]:
    try:
        data = resp.json()
    except Exception:
        return f"HTTP {resp.status_code}", None, None
    err = data.get("error") if isinstance(data, dict) else None
    if isinstance(err, dict):
        msg = str(err.get("message") or f"HTTP {resp.status_code}")[:300]
        param = str(err["param"])[:64] if err.get("param") else None
        up_code = str(err["code"])[:64] if err.get("code") else None
        return msg, param, up_code
    return f"HTTP {resp.status_code}", None, None


def _retry_after(resp: httpx.Response) -> float | None:
    raw = resp.headers.get("Retry-After")
    if not raw:
        return None
    try:
        return max(0.0, float(raw.strip()))
    except ValueError:
        return None


class TelaClient:
    """Thin, deterministic HTTP client for a managed loopback ``tela serve``."""

    def __init__(
        self,
        base_url: str,
        *,
        api_key: str | None = None,
        connect_timeout: float = 10.0,
        read_timeout: float = 60.0,
        upload_timeout: float = 300.0,
        transport: httpx.BaseTransport | None = None,
    ):
        self.base_url = validate_loopback_base_url(base_url)
        self._api_key = api_key or ""
        self._connect_timeout = float(connect_timeout)
        self._read_timeout = float(read_timeout)
        self._upload_timeout = float(upload_timeout)
        self._transport = transport

    def _headers(self, *, authenticated: bool = True, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers: dict[str, str] = {}
        if authenticated and self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        if extra:
            headers.update(extra)
        return headers

    def _client(self, *, read_timeout: float | None = None, write_timeout: float | None = None) -> httpx.Client:
        timeout = httpx.Timeout(
            connect=self._connect_timeout,
            read=self._read_timeout if read_timeout is None else read_timeout,
            write=self._read_timeout if write_timeout is None else write_timeout,
            pool=self._connect_timeout,
        )
        kwargs: dict[str, Any] = {
            "base_url": self.base_url,
            "timeout": timeout,
            "follow_redirects": False,
            "trust_env": False,
        }
        if self._transport is not None:
            kwargs["transport"] = self._transport
        return httpx.Client(**kwargs)

    def health(self) -> dict[str, Any]:
        with self._client(read_timeout=5.0) as client:
            resp = client.get("/health", headers=self._headers(authenticated=False))
        if resp.status_code != 200:
            raise TelaClientError(
                "TELA_HEALTH_FAILED", f"Tela /health 返回 {resp.status_code}", status_code=resp.status_code
            )
        data = resp.json()
        if not isinstance(data, dict):
            raise TelaClientError("TELA_HEALTH_INVALID", "Tela /health 响应格式无效。")
        return data

    def readyz(self) -> tuple[bool, dict[str, Any]]:
        with self._client(read_timeout=5.0) as client:
            resp = client.get("/readyz", headers=self._headers(authenticated=False))
        try:
            body = resp.json()
        except Exception:
            body = {}
        return resp.status_code == 200 and bool(isinstance(body, dict) and body.get("ready")), (
            body if isinstance(body, dict) else {}
        )

    def list_models(self) -> list[dict[str, Any]]:
        with self._client(read_timeout=15.0) as client:
            resp = client.get("/v1/models", headers=self._headers())
        if resp.status_code == 401:
            raise TelaClientError("TELA_AUTH_FAILED", "Tela 鉴权失败（401）。", status_code=401)
        if resp.status_code != 200:
            msg, param, up = _parse_error_body(resp)
            raise TelaClientError(
                "TELA_MODELS_FAILED", msg, status_code=resp.status_code, param=param, upstream_code=up
            )
        body = resp.json()
        data = body.get("data") if isinstance(body, dict) else None
        return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []

    def submit_video_json(self, payload: dict[str, Any]) -> TelaSubmitReceipt:
        return self._submit_video(json_body=payload)

    def submit_video_multipart(
        self,
        *,
        fields: list[tuple[str, str]],
        files: list[tuple[str, tuple[str, Any, str]]],
    ) -> TelaSubmitReceipt:
        return self._submit_video(data_fields=fields, files=files)

    def _submit_video(
        self,
        *,
        json_body: dict[str, Any] | None = None,
        data_fields: list[tuple[str, str]] | None = None,
        files: list[tuple[str, tuple[str, Any, str]]] | None = None,
    ) -> TelaSubmitReceipt:
        try:
            with self._client(read_timeout=self._upload_timeout, write_timeout=self._upload_timeout) as client:
                if json_body is not None:
                    resp = client.post("/v1/videos", headers=self._headers(), json=json_body)
                else:
                    form_data: dict[str, Any] = {}
                    for k, v in (data_fields or []):
                        if k in form_data:
                            prev = form_data[k]
                            form_data[k] = [*prev, v] if isinstance(prev, list) else [prev, v]
                        else:
                            form_data[k] = v
                    resp = client.post("/v1/videos", headers=self._headers(), data=form_data, files=files or [])
        except httpx.ConnectError as exc:
            # Connection refused / never reached server -> provably not sent.
            raise TelaClientError("TELA_NOT_SENT_CONNECT", f"无法连接 Tela 服务：{type(exc).__name__}") from exc
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            # Request may have reached the server before drop/timeout -> UNKNOWN.
            raise TelaSubmissionUncertain(
                f"提交 Tela 任务时连接中断或超时，结果未知（{type(exc).__name__}）。",
                reason="TELA_SUBMIT_TRANSPORT_UNKNOWN",
            ) from exc

        if resp.status_code == 202:
            try:
                body = resp.json()
            except Exception as exc:
                raise TelaSubmissionUncertain(
                    "Tela 返回 202 但响应体无法解析，任务状态未知。",
                    reason="TELA_SUBMIT_202_INVALID_JSON",
                    status_code=202,
                ) from exc
            vid = body.get("id") if isinstance(body, dict) else None
            if not isinstance(vid, str) or not _VIDEO_ID_RE.fullmatch(vid):
                raise TelaSubmissionUncertain(
                    "Tela 返回 202 但缺少有效任务 ID，任务状态未知。",
                    reason="TELA_SUBMIT_202_MISSING_ID",
                    status_code=202,
                )
            return TelaSubmitReceipt(
                video_id=vid,
                status=str(body.get("status") or "queued"),
                model=str(body["model"]) if body.get("model") else None,
                raw=body,
            )

        msg, param, up = _parse_error_body(resp)
        if resp.status_code == 401:
            raise TelaClientError("TELA_AUTH_FAILED", f"Tela 鉴权失败：{msg}", status_code=401, upstream_code=up)
        if resp.status_code == 413:
            raise TelaClientError(
                "TELA_PAYLOAD_TOO_LARGE", f"请求体超出 Tela 限制：{msg}", status_code=413, upstream_code=up
            )
        if resp.status_code == 429:
            raise TelaClientError(
                "TELA_RATE_LIMITED",
                f"Tela 限流拒绝：{msg}",
                status_code=429,
                upstream_code=up,
                retryable=True,
                retry_after_s=_retry_after(resp),
            )
        if resp.status_code in (400, 404, 405, 422):
            raise TelaClientError(
                "TELA_BAD_REQUEST",
                f"Tela 拒绝请求参数（{resp.status_code}）：{msg}",
                status_code=resp.status_code,
                param=param,
                upstream_code=up,
            )
        if resp.status_code == 503:
            raise TelaClientError(
                "TELA_SERVICE_UNAVAILABLE",
                f"Tela 暂不可受理（503）：{msg}",
                status_code=503,
                upstream_code=up,
                retryable=True,
                retry_after_s=_retry_after(resp),
            )
        # 5xx or unexpected status on POST -> uncertain outcome, never blindly resubmit.
        raise TelaSubmissionUncertain(
            f"Tela 提交返回异常状态码 {resp.status_code}：{msg}",
            reason=f"TELA_SUBMIT_HTTP_{resp.status_code}",
            status_code=resp.status_code,
        )

    def get_video(self, video_id: str, *, retries: int = 2) -> dict[str, Any]:
        vid = validate_video_id(video_id)
        last_exc: Exception | None = None
        for attempt in range(max(1, retries + 1)):
            try:
                with self._client(read_timeout=15.0) as client:
                    resp = client.get(f"/v1/videos/{vid}", headers=self._headers())
                if resp.status_code == 200:
                    body = resp.json()
                    if isinstance(body, dict):
                        return body
                    raise TelaClientError("TELA_STATUS_INVALID", "Tela 任务查询响应无效。")
                msg, param, up = _parse_error_body(resp)
                if resp.status_code == 404:
                    raise TelaClientError("TELA_JOB_NOT_FOUND", msg, status_code=404, param=param, upstream_code=up)
                if resp.status_code == 401:
                    raise TelaClientError("TELA_AUTH_FAILED", msg, status_code=401, upstream_code=up)
                if resp.status_code >= 500 and attempt < retries:
                    time.sleep(0.5 * (attempt + 1))
                    continue
                raise TelaClientError(
                    "TELA_STATUS_FAILED", msg, status_code=resp.status_code, param=param, upstream_code=up
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc
                if attempt < retries:
                    time.sleep(0.5 * (attempt + 1))
                    continue
                raise TelaClientError("TELA_STATUS_TRANSPORT", f"查询 Tela 任务状态失败：{type(exc).__name__}") from exc
        raise TelaClientError("TELA_STATUS_TRANSPORT", f"查询 Tela 任务状态失败：{last_exc}")

    def download_video(
        self,
        video_id: str,
        dest_path: Path,
        *,
        max_bytes: int = 2 * 1024 * 1024 * 1024,
    ) -> tuple[Path, str, int]:
        """Stream video content into a temporary file, verify completeness, return (path, sha256, bytes)."""
        vid = validate_video_id(video_id)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = dest_path.with_name(dest_path.name + ".part")
        hasher = hashlib.sha256()
        total = 0
        try:
            with self._client(read_timeout=120.0) as client:
                with client.stream("GET", f"/v1/videos/{vid}/content", headers=self._headers()) as resp:
                    if resp.status_code != 200:
                        resp.read()
                        msg, param, up = _parse_error_body(resp)
                        code = (
                            "TELA_CONTENT_NOT_FOUND" if resp.status_code == 404
                            else "TELA_CONTENT_NOT_READY" if resp.status_code == 409
                            else "TELA_CONTENT_FAILED"
                        )
                        raise TelaClientError(code, msg, status_code=resp.status_code, param=param, upstream_code=up)
                    expected_len_raw = resp.headers.get("Content-Length")
                    expected_len = int(expected_len_raw) if expected_len_raw and expected_len_raw.isdigit() else None
                    if expected_len is not None and expected_len > max_bytes:
                        raise TelaClientError("TELA_CONTENT_TOO_LARGE", "Tela 返回视频超出最大允许体积。")
                    with tmp_path.open("wb") as handle:
                        for chunk in resp.iter_bytes(chunk_size=128 * 1024):
                            if not chunk:
                                continue
                            total += len(chunk)
                            if total > max_bytes:
                                raise TelaClientError("TELA_CONTENT_TOO_LARGE", "Tela 下载流超出最大允许体积。")
                            hasher.update(chunk)
                            handle.write(chunk)
                    if expected_len is not None and total != expected_len:
                        raise TelaClientError("TELA_CONTENT_TRUNCATED", "Tela 视频下载不完整，字节数不匹配。")
                    if total <= 0:
                        raise TelaClientError("TELA_CONTENT_EMPTY", "Tela 返回了空视频文件。")
            tmp_path.replace(dest_path)
            return dest_path, hasher.hexdigest(), total
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise

    def delete_video(self, video_id: str) -> tuple[int, dict[str, Any]]:
        vid = validate_video_id(video_id)
        try:
            with self._client(read_timeout=15.0) as client:
                resp = client.delete(f"/v1/videos/{vid}", headers=self._headers())
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise TelaClientError(
                "TELA_DELETE_TRANSPORT", f"清理/取消 Tela 任务通信失败：{type(exc).__name__}"
            ) from exc
        try:
            body = resp.json()
        except Exception:
            body = {}
        return resp.status_code, body if isinstance(body, dict) else {}

    def free_vram(self) -> dict[str, Any]:
        try:
            with self._client(read_timeout=30.0) as client:
                resp = client.post("/free", headers=self._headers())
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise TelaClientError("TELA_FREE_TRANSPORT", f"Tela /free 请求失败：{type(exc).__name__}") from exc
        if resp.status_code != 200:
            msg, _, up = _parse_error_body(resp)
            raise TelaClientError("TELA_FREE_FAILED", msg, status_code=resp.status_code, upstream_code=up)
        body = resp.json()
        return body if isinstance(body, dict) else {"ok": True}
