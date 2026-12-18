"""A model stage whose owned process must exit before its result is returned.

The child waits for an explicit start message.  On Windows it is first attached
to a kill-on-close Job Object, so a supervisor crash cannot leave an inference
process running outside the shared resource ledger.
"""

from __future__ import annotations

import hashlib
import json
import multiprocessing
import os
import re
import signal
import tempfile
import time
from pathlib import Path

_NAMED_JOB_RE = re.compile(r"Local\\Shine(?:M4|MV|Tela)?Handoff-[a-f0-9]{32}")


def _posix_job_dir() -> Path:
    base = os.getenv("SHINE_POSIX_JOB_DIR", "").strip()
    root = Path(base) if base else Path(tempfile.gettempdir()) / "shine-posix-jobs"
    root.mkdir(parents=True, exist_ok=True)
    return root


def posix_job_record_path(name: str) -> Path:
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()
    return _posix_job_dir() / f"{digest}.json"


def posix_pgid_live_pids(pgid: int) -> list[int]:
    """Return live non-zombie PIDs currently belonging to POSIX process group ``pgid``."""
    if not isinstance(pgid, int) or pgid <= 0:
        return []
    live: list[int] = []
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return []
    for entry in proc_root.iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            raw = (entry / "stat").read_text(encoding="utf-8")
            fields = raw.rsplit(")", 1)[1].split()
            if len(fields) < 3 or fields[0] in {"Z", "X", "x"}:
                continue
            if int(fields[2]) == pgid:
                live.append(int(entry.name))
        except (OSError, ValueError, IndexError):
            continue
    return live


def posix_terminate_pgid(pgid: int, *, timeout: float) -> dict:
    """Terminate an entire POSIX process group and confirm no live member remains."""
    if not isinstance(pgid, int) or pgid <= 0 or timeout <= 0:
        raise RuntimeError("ISOLATED_GROUP_EXIT_UNCONFIRMED")
    initial = posix_pgid_live_pids(pgid)
    seen = set(initial)
    if not initial:
        return {"active_processes": 0, "total_processes": 0, "members_waited": 0}
    deadline = time.monotonic() + timeout
    sigkill_at = time.monotonic() + min(1.5, timeout / 3.0)
    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    sent_kill = False
    while True:
        alive = posix_pgid_live_pids(pgid)
        seen.update(alive)
        if not alive:
            return {"active_processes": 0, "total_processes": len(seen), "members_waited": len(seen)}
        now = time.monotonic()
        if not sent_kill and now >= sigkill_at:
            try:
                os.killpg(pgid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            sent_kill = True
        if now >= deadline:
            raise RuntimeError("ISOLATED_GROUP_EXIT_UNCONFIRMED")
        time.sleep(0.05)


def _child(connection, target, args):
    try:
        if os.name != "nt" and hasattr(os, "setsid"):
            try:
                os.setsid()
            except OSError:
                pass
        connection.send("READY")
        if connection.recv() != "START":
            return
        try:
            value = target(*args)
        except BaseException as exc:
            detail = type(exc).__name__
            if isinstance(exc, ModuleNotFoundError) and exc.name:
                detail += ":" + exc.name
            connection.send(("ERROR", detail))
        else:
            connection.send(("RESULT", value))
    except (EOFError, BrokenPipeError, OSError):
        pass
    finally:
        connection.close()


class WindowsJob:
    """Bind one owned child to the lifetime of this supervisor process.

    Uses a Win32 kill-on-close Job Object on Windows and a dedicated POSIX
    process group with ``/proc`` membership verification on Linux.
    """

    def __init__(self, name=None):
        self._posix = os.name != "nt"
        self._name = name
        self._pgid: int | None = None
        self._root_pid: int | None = None
        self._record_path: Path | None = None
        self._terminated_posix = False
        if self._posix:
            if name is not None:
                if not isinstance(name, str) or not _NAMED_JOB_RE.fullmatch(name):
                    raise ValueError("NAMED_JOB_ID_INVALID")
                record_path = posix_job_record_path(name)
                if record_path.exists():
                    try:
                        existing = json.loads(record_path.read_text(encoding="utf-8"))
                        if posix_pgid_live_pids(int(existing.get("pgid") or 0)):
                            raise OSError(183, "NAMED_JOB_ALREADY_EXISTS")
                    except OSError as exc:
                        if exc.errno == 183:
                            raise
                    except (ValueError, TypeError):
                        pass
                    record_path.unlink(missing_ok=True)
                fd = os.open(record_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    json.dump({"job_name": name, "pgid": None, "root_pid": None, "root_birth": None}, stream)
                self._record_path = record_path
            self._kernel = None
            self._handle = True
            return
        import ctypes
        from ctypes import wintypes

        class BasicLimits(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class IoCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BasicLimits), ("IoInfo", IoCounters),
                        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        self._kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        k = self._kernel
        k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k.CreateJobObjectW.restype = wintypes.HANDLE
        k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.OpenProcess.restype = wintypes.HANDLE
        k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        if name is not None:
            import re

            if not isinstance(name, str) or not re.fullmatch(r"Local\\Shine(?:M4|MV|Tela)?Handoff-[a-f0-9]{32}", name):
                raise ValueError("NAMED_JOB_ID_INVALID")
        ctypes.set_last_error(0)
        self._handle = k.CreateJobObjectW(None, name)
        if not self._handle:
            raise OSError(ctypes.get_last_error(), "CreateJobObjectW")
        if name is not None and ctypes.get_last_error() == 183:
            self.close()
            raise OSError(183, "NAMED_JOB_ALREADY_EXISTS")
        limits = ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k.SetInformationJobObject(self._handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            error = ctypes.get_last_error()
            self.close()
            raise OSError(error, "SetInformationJobObject")

    def attach(self, pid):
        if self._posix:
            from shine.comfyops.installer import process_identity

            pgid = os.getpgid(int(pid))
            birth = process_identity(int(pid))
            self._pgid = pgid
            self._root_pid = int(pid)
            if self._record_path is not None:
                payload = {"job_name": self._name, "pgid": pgid, "root_pid": int(pid), "root_birth": birth}
                tmp = self._record_path.with_suffix(".tmp")
                tmp.write_text(json.dumps(payload), encoding="utf-8")
                os.replace(tmp, self._record_path)
            return
        import ctypes

        process = self._kernel.OpenProcess(0x0100 | 0x0001, False, pid)  # SET_QUOTA | TERMINATE
        if not process:
            raise OSError(ctypes.get_last_error(), "OpenProcess")
        try:
            if not self._kernel.AssignProcessToJobObject(self._handle, process):
                raise OSError(ctypes.get_last_error(), "AssignProcessToJobObject")
        finally:
            self._kernel.CloseHandle(process)

    def terminate_and_wait(self, *, timeout):
        """Stop remaining owned descendants and prove the Job Object is empty."""
        if self._posix:
            if not self._handle or timeout <= 0:
                raise RuntimeError("ISOLATED_GROUP_EXIT_UNCONFIRMED")
            evidence = (
                posix_terminate_pgid(self._pgid, timeout=timeout)
                if self._pgid
                else {"active_processes": 0, "total_processes": 0, "members_waited": 0}
            )
            self._terminated_posix = True
            if self._record_path is not None:
                self._record_path.unlink(missing_ok=True)
            return evidence
        import ctypes
        from ctypes import wintypes

        class Accounting(ctypes.Structure):
            _fields_ = (
                [(name, ctypes.c_longlong) for name in (
                    "TotalUserTime", "TotalKernelTime", "ThisPeriodTotalUserTime", "ThisPeriodTotalKernelTime")]
                + [(name, wintypes.DWORD) for name in (
                    "TotalPageFaultCount", "TotalProcesses", "ActiveProcesses", "TotalTerminatedProcesses")]
            )

        if not self._handle or timeout <= 0:
            raise RuntimeError("ISOLATED_GROUP_EXIT_UNCONFIRMED")
        kernel = self._kernel
        kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                    wintypes.DWORD, ctypes.c_void_p]
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
        handles = []
        deadline = time.monotonic() + timeout
        try:
            capacity = 64
            while True:
                size = 8 + capacity * ctypes.sizeof(ctypes.c_size_t)
                members = ctypes.create_string_buffer(size)
                if kernel.QueryInformationJobObject(self._handle, 3, members, size, None):
                    break
                if ctypes.get_last_error() != 234 or capacity >= 65536:
                    raise OSError(ctypes.get_last_error(), "QueryInformationJobObjectMembers")
                capacity *= 2
            count = ctypes.c_uint32.from_buffer_copy(members, 4).value
            if count > capacity:
                raise RuntimeError("ISOLATED_GROUP_MEMBERS_UNCONFIRMED")
            for index in range(count):
                pid = ctypes.c_size_t.from_buffer_copy(members, 8 + index * ctypes.sizeof(ctypes.c_size_t)).value
                handle = kernel.OpenProcess(0x101000, False, pid)
                if not handle:
                    if ctypes.get_last_error() == 87:  # Already gone.
                        continue
                    raise OSError(ctypes.get_last_error(), "OpenProcessGroupMember")
                member = wintypes.BOOL()
                if not kernel.IsProcessInJob(handle, self._handle, ctypes.byref(member)):
                    kernel.CloseHandle(handle)
                    raise OSError(ctypes.get_last_error(), "IsProcessInJob")
                if member.value:
                    handles.append(handle)
                else:
                    kernel.CloseHandle(handle)  # PID was reused after the group snapshot.
            if not kernel.TerminateJobObject(self._handle, 0):
                raise OSError(ctypes.get_last_error(), "TerminateJobObject")
            for handle in handles:
                remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
                if kernel.WaitForSingleObject(handle, remaining_ms) != 0:
                    raise RuntimeError("ISOLATED_GROUP_EXIT_UNCONFIRMED")
            while True:
                info = Accounting()
                if not kernel.QueryInformationJobObject(self._handle, 1, ctypes.byref(info), ctypes.sizeof(info), None):
                    raise OSError(ctypes.get_last_error(), "QueryInformationJobObject")
                if info.ActiveProcesses == 0:
                    return {"active_processes": 0, "total_processes": info.TotalProcesses,
                            "members_waited": len(handles)}
                if time.monotonic() >= deadline:
                    raise RuntimeError("ISOLATED_GROUP_EXIT_UNCONFIRMED")
                time.sleep(0.05)
        finally:
            for handle in handles:
                kernel.CloseHandle(handle)

    def active_process_count(self):
        """Return the kernel-reported active member count, or None if unknown."""
        if self._posix:
            if not self._handle:
                return None
            return len(posix_pgid_live_pids(self._pgid)) if self._pgid else 0
        import ctypes
        from ctypes import wintypes

        class Accounting(ctypes.Structure):
            _fields_ = (
                [(name, ctypes.c_longlong) for name in (
                    "TotalUserTime", "TotalKernelTime", "ThisPeriodTotalUserTime", "ThisPeriodTotalKernelTime")]
                + [(name, wintypes.DWORD) for name in (
                    "TotalPageFaultCount", "TotalProcesses", "ActiveProcesses", "TotalTerminatedProcesses")]
            )

        if not self._handle:
            return None
        self._kernel.QueryInformationJobObject.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
        ]
        self._kernel.QueryInformationJobObject.restype = wintypes.BOOL
        info = Accounting()
        if not self._kernel.QueryInformationJobObject(
                self._handle, 1, ctypes.byref(info), ctypes.sizeof(info), None):
            return None
        return int(info.ActiveProcesses)

    def close(self):
        if self._posix:
            if self._handle:
                if self._pgid and not self._terminated_posix:
                    try:
                        os.killpg(self._pgid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                if self._record_path is not None:
                    if not self._pgid or not posix_pgid_live_pids(self._pgid):
                        self._record_path.unlink(missing_ok=True)
                self._handle = None
            return
        if self._handle:
            self._kernel.CloseHandle(self._handle)
            self._handle = None


def run_isolated(target, args=(), *, timeout=300, job_factory=WindowsJob, return_evidence=False):
    """Execute exactly once; unknown/failed outcomes never return as success."""
    if timeout <= 0:
        raise ValueError("ISOLATED_STAGE_TIMEOUT_INVALID")
    context = multiprocessing.get_context("spawn")
    parent, child = context.Pipe(duplex=True)
    process = context.Process(target=_child, args=(child, target, args), daemon=False)
    job = job_factory()
    started = False
    deadline = time.monotonic() + timeout
    try:
        process.start()
        started = True
        child.close()
        if not parent.poll(max(0, deadline - time.monotonic())) or parent.recv() != "READY":
            raise RuntimeError("ISOLATED_STAGE_START_UNCONFIRMED")
        from shine.comfyops.installer import process_identity

        birth = process_identity(process.pid)
        if not birth:
            raise RuntimeError("ISOLATED_STAGE_IDENTITY_UNCONFIRMED")
        job.attach(process.pid)
        parent.send("START")
        if not parent.poll(max(0, deadline - time.monotonic())):
            raise RuntimeError("ISOLATED_STAGE_OUTCOME_UNKNOWN")
        try:
            status, value = parent.recv()
        except (EOFError, OSError) as exc:
            raise RuntimeError("ISOLATED_STAGE_OUTCOME_UNKNOWN") from exc
        process.join(max(0, deadline - time.monotonic()))
        if process.is_alive() or process.exitcode != 0:
            raise RuntimeError("ISOLATED_STAGE_EXIT_UNCONFIRMED")
        group = job.terminate_and_wait(timeout=max(0, deadline - time.monotonic()))
        if type(group.get("active_processes")) is not int or group["active_processes"] != 0:
            raise RuntimeError("ISOLATED_GROUP_EXIT_UNCONFIRMED")
        if status != "RESULT":
            raise RuntimeError("ISOLATED_STAGE_FAILED:" + str(value))
        evidence = {"pid": process.pid, "birth": birth, "exitcode": process.exitcode, "joined": True,
                    "group_active_processes": 0, "group_members_waited": group["members_waited"]}
        return (value, evidence) if return_evidence else value
    finally:
        parent.close()
        child.close()
        job.close()  # closes/kills the owned process even if an exception occurred
        if started:
            process.join(timeout=10)
            if process.is_alive():
                raise RuntimeError("ISOLATED_STAGE_EXIT_UNCONFIRMED")
