"""Launch an owned Windows process tree inside a Job Object before it executes.

This is a process-lifetime primitive, not a ComfyUI handoff controller. Closing
the job on supervisor failure kills its owned tree; the caller must retain the
resource lease and reconcile any interrupted external submission.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path
from uuid import uuid4

from shine.comfyops.isolated_stage import (
    WindowsJob,
    posix_job_record_path,
    posix_pgid_live_pids,
    posix_terminate_pgid,
)

_NAMED_JOB_RE = re.compile(r"Local\\Shine(?:M4|MV|Tela)?Handoff-[a-f0-9]{32}")
# Win32 CREATE_SUSPENDED, which ``subprocess`` does not export: the process is created with
# its main thread suspended and runs only after ``resume_process_threads``.
CREATE_SUSPENDED = 0x00000004


def inspect_named_group(name, pid, birth):
    """Read-only cross-process membership check; never terminates or adopts a process."""
    if (not isinstance(name, str)
            or not _NAMED_JOB_RE.fullmatch(name)
            or type(pid) is not int or pid <= 0 or not isinstance(birth, str) or not birth.isdecimal()):
        raise ValueError("NAMED_JOB_ID_INVALID")
    if os.name != "nt":
        from shine.comfyops.installer import process_identity

        record_path = posix_job_record_path(name)
        if not record_path.is_file():
            return False
        try:
            record = json.loads(record_path.read_text(encoding="utf-8"))
            pgid = int(record.get("pgid") or 0)
        except (OSError, ValueError, TypeError):
            return False
        if pgid <= 0:
            return False
        if process_identity(pid) != birth:
            return False
        try:
            return os.getpgid(pid) == pgid
        except ProcessLookupError:
            return False
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenJobObjectW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.OpenJobObjectW.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.c_void_p] * 4
    kernel.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    job = kernel.OpenJobObjectW(0x0004, False, name)  # JOB_OBJECT_QUERY only.
    if not job:
        if ctypes.get_last_error() == 2:
            return False
        raise OSError(ctypes.get_last_error(), "NAMED_JOB_QUERY_UNAVAILABLE")
    try:
        process = kernel.OpenProcess(0x101000, False, pid)
        if not process:
            if ctypes.get_last_error() == 87:
                return False
            raise OSError(ctypes.get_last_error(), "NAMED_JOB_PROCESS_UNAVAILABLE")
        try:
            state = kernel.WaitForSingleObject(process, 0)
            if state == 0:
                return False
            if state != 258:
                raise OSError(ctypes.get_last_error(), "NAMED_JOB_PROCESS_UNAVAILABLE")
            times = [ctypes.c_ulonglong() for _ in range(4)]
            if not kernel.GetProcessTimes(process, *(ctypes.byref(value) for value in times)):
                raise OSError(ctypes.get_last_error(), "NAMED_JOB_PROCESS_UNAVAILABLE")
            if str(times[0].value) != birth:
                return False
            member = wintypes.BOOL()
            if not kernel.IsProcessInJob(process, job, ctypes.byref(member)):
                raise OSError(ctypes.get_last_error(), "NAMED_JOB_MEMBERSHIP_UNAVAILABLE")
            return bool(member.value)
        finally:
            kernel.CloseHandle(process)
    finally:
        kernel.CloseHandle(job)


def named_group_active_processes(name):
    """How many processes of a named owned group are still alive.

    Read-only: the group is never terminated and never adopted here.  A group
    that no longer exists has no members left, so it reports zero.  Anything
    else raises, because a lease may only be released when the renderer is
    *provably* gone — uncertainty is never death.
    """
    if not isinstance(name, str) or not _NAMED_JOB_RE.fullmatch(name):
        raise ValueError("NAMED_JOB_ID_INVALID")
    if os.name != "nt":
        record_path = posix_job_record_path(name)
        if not record_path.is_file():
            return 0
        try:
            record = json.loads(record_path.read_text(encoding="utf-8"))
            pgid = int(record.get("pgid") or 0)
        except (OSError, ValueError, TypeError) as exc:
            raise OSError(0, "NAMED_JOB_QUERY_UNAVAILABLE") from exc
        if pgid <= 0:
            return 0
        count = len(posix_pgid_live_pids(pgid))
        if count == 0:
            record_path.unlink(missing_ok=True)
        return count
    import ctypes
    from ctypes import wintypes

    class Accounting(ctypes.Structure):
        _fields_ = (
            [(field, ctypes.c_longlong) for field in (
                "TotalUserTime", "TotalKernelTime", "ThisPeriodTotalUserTime", "ThisPeriodTotalKernelTime")]
            + [(field, wintypes.DWORD) for field in (
                "TotalPageFaultCount", "TotalProcesses", "ActiveProcesses", "TotalTerminatedProcesses")]
        )

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenJobObjectW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.OpenJobObjectW.restype = wintypes.HANDLE
    kernel.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                wintypes.DWORD, ctypes.c_void_p]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    job = kernel.OpenJobObjectW(0x0004, False, name)  # JOB_OBJECT_QUERY only.
    if not job:
        error = ctypes.get_last_error()
        if error == 2:
            return 0  # the named group no longer exists, so it has no members
        raise OSError(error, "NAMED_JOB_QUERY_UNAVAILABLE")
    try:
        info = Accounting()
        if not kernel.QueryInformationJobObject(job, 1, ctypes.byref(info), ctypes.sizeof(info), None):
            raise OSError(ctypes.get_last_error(), "QueryInformationJobObject")
        return int(info.ActiveProcesses)
    finally:
        kernel.CloseHandle(job)


def terminate_named_group(name, *, timeout=10):
    """Stop a named owned group after its supervisor is gone.

    Only a group whose name matches the owned pattern may be terminated, and the
    kernel must confirm that no member survives. The caller is responsible for
    proving that the recorded PID and birth identity still belong to this group.
    """
    if not isinstance(name, str) or not _NAMED_JOB_RE.fullmatch(name):
        raise ValueError("NAMED_JOB_ID_INVALID")
    if timeout <= 0:
        raise ValueError("NAMED_JOB_ID_INVALID")
    if os.name != "nt":
        record_path = posix_job_record_path(name)
        if not record_path.is_file():
            raise ValueError("NAMED_JOB_NOT_FOUND")
        try:
            record = json.loads(record_path.read_text(encoding="utf-8"))
            pgid = int(record.get("pgid") or 0)
        except (OSError, ValueError, TypeError) as exc:
            raise OSError(0, "NAMED_JOB_QUERY_UNAVAILABLE") from exc
        try:
            evidence = posix_terminate_pgid(pgid, timeout=timeout) if pgid > 0 else {
                "active_processes": 0, "total_processes": 0, "members_waited": 0,
            }
        except RuntimeError as exc:
            raise RuntimeError("NAMED_JOB_EXIT_UNCONFIRMED") from exc
        record_path.unlink(missing_ok=True)
        return {"job_name": name, "active_processes": 0, "total_processes": evidence["total_processes"]}
    import ctypes
    from ctypes import wintypes

    class Accounting(ctypes.Structure):
        _fields_ = (
            [(name, ctypes.c_longlong) for name in (
                "TotalUserTime", "TotalKernelTime", "ThisPeriodTotalUserTime", "ThisPeriodKernelTime")]
            + [(name, wintypes.DWORD) for name in (
                "TotalPageFaultCount", "TotalProcesses", "ActiveProcesses", "TotalTerminatedProcesses")]
        )

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenJobObjectW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.OpenJobObjectW.restype = wintypes.HANDLE
    kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                wintypes.DWORD, ctypes.c_void_p]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    job = kernel.OpenJobObjectW(0x0008 | 0x0004, False, name)  # TERMINATE | QUERY
    if not job:
        error = ctypes.get_last_error()
        if error == 2:
            raise ValueError("NAMED_JOB_NOT_FOUND")
        raise OSError(error, "NAMED_JOB_QUERY_UNAVAILABLE")
    try:
        if not kernel.TerminateJobObject(job, 0):
            raise OSError(ctypes.get_last_error(), "TerminateJobObject")
        deadline = time.monotonic() + timeout
        while True:
            info = Accounting()
            if not kernel.QueryInformationJobObject(job, 1, ctypes.byref(info), ctypes.sizeof(info), None):
                raise OSError(ctypes.get_last_error(), "QueryInformationJobObject")
            if info.ActiveProcesses == 0:
                return {"job_name": name, "active_processes": 0, "total_processes": info.TotalProcesses}
            if time.monotonic() >= deadline:
                raise RuntimeError("NAMED_JOB_EXIT_UNCONFIRMED")
            time.sleep(0.05)
    finally:
        kernel.CloseHandle(job)


def resume_process_threads(pid):
    """Resume a process that was created suspended, so it runs only from inside its Job Object.

    ``subprocess.Popen(creationflags=CREATE_SUSPENDED)`` closes the main thread handle
    before returning, so the threads of ``pid`` are resumed through a toolhelp snapshot
    instead.  A child that first runs when it is already a job member can never leave a
    grandchild outside the group that stands as the proof of its exit.
    """
    if os.name != "nt" or type(pid) is not int or pid <= 0:
        raise ValueError("NAMED_JOB_ID_INVALID")
    import ctypes
    from ctypes import wintypes

    class ThreadEntry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ThreadID", wintypes.DWORD),
                    ("th32OwnerProcessID", wintypes.DWORD), ("tpBasePri", ctypes.c_long),
                    ("tpDeltaPri", ctypes.c_long), ("dwFlags", wintypes.DWORD)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.Thread32First.argtypes = [wintypes.HANDLE, ctypes.POINTER(ThreadEntry)]
    kernel.Thread32Next.argtypes = [wintypes.HANDLE, ctypes.POINTER(ThreadEntry)]
    kernel.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenThread.restype = wintypes.HANDLE
    kernel.ResumeThread.argtypes = [wintypes.HANDLE]
    kernel.ResumeThread.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    snapshot = kernel.CreateToolhelp32Snapshot(0x00000004, 0)  # TH32CS_SNAPTHREAD
    if not snapshot or snapshot == ctypes.c_void_p(-1).value:
        raise OSError(ctypes.get_last_error(), "THREAD_SNAPSHOT_UNAVAILABLE")
    resumed = 0
    try:
        entry = ThreadEntry()
        entry.dwSize = ctypes.sizeof(entry)
        more = kernel.Thread32First(snapshot, ctypes.byref(entry))
        while more:
            if entry.th32OwnerProcessID == pid:
                thread = kernel.OpenThread(0x0002, False, entry.th32ThreadID)  # THREAD_SUSPEND_RESUME
                if not thread:
                    raise OSError(ctypes.get_last_error(), "SUSPENDED_THREAD_UNAVAILABLE")
                try:
                    if kernel.ResumeThread(thread) == 0xFFFFFFFF:
                        raise OSError(ctypes.get_last_error(), "ResumeThread")
                    resumed += 1
                finally:
                    kernel.CloseHandle(thread)
            more = kernel.Thread32Next(snapshot, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(snapshot)
    if resumed == 0:
        raise RuntimeError("SUSPENDED_PROCESS_THREAD_MISSING")
    return resumed


class OwnedProcessGroup:
    def __init__(self, job, process_handle, pid, recipe, pins, source_handles):
        self._job = job
        self._process = process_handle
        self.pid = pid
        self._recipe = recipe
        self._pins = pins
        self._source_handles = source_handles
        self._terminated = False
        self._relaunch_attempted = False

    @classmethod
    def launch(
        cls, argv, *, cwd, env=None, pinned_files=(), job_name=None, expected_digests=None, _expected_pins=None,
    ):
        if not argv or not Path(argv[0]).is_absolute() or not Path(cwd).is_dir():
            raise ValueError("OWNED_PROCESS_LAUNCH_INVALID")
        pins = {}
        required_digests = {str(Path(name).resolve(strict=True)): digest
                            for name, digest in (expected_digests or {}).items()}
        for source in pinned_files:
            path = Path(source).resolve(strict=True)
            if not path.is_file():
                raise ValueError("OWNED_PROCESS_SOURCE_INVALID")
            if str(path) in required_digests:
                # An already pinned model may be tens of GB. Read it once,
                # after taking the very same handle that prevents replacement.
                pins[str(path)] = required_digests[str(path)]
            else:
                with path.open("rb") as stream:
                    pins[str(path)] = hashlib.file_digest(stream, "sha256").hexdigest()
        if not required_digests.keys() <= pins.keys():
            raise ValueError("OWNED_PROCESS_EXPECTED_SOURCE_NOT_PINNED")
        if pins and str(Path(argv[0]).resolve(strict=True)) not in pins:
            raise ValueError("OWNED_PROCESS_EXECUTABLE_NOT_PINNED")
        if _expected_pins is not None and pins != _expected_pins:
            raise ValueError("OWNED_PROCESS_SOURCE_CHANGED")
        recipe = {"argv": tuple(str(arg) for arg in argv), "cwd": str(Path(cwd).resolve()),
                  "env": dict(os.environ if env is None else env), "job_name": job_name}
        env = recipe["env"]
        if os.name != "nt":
            if any("\x00" in str(k) or "\x00" in str(v) or "=" in str(k) for k, v in env.items()):
                raise ValueError("OWNED_PROCESS_ENV_INVALID")
            job = WindowsJob(name=job_name)
            source_fds: list[int] = []
            proc = None
            try:
                for name, expected in pins.items():
                    fd = os.open(name, os.O_RDONLY)
                    source_fds.append(fd)
                    with Path(name).open("rb") as stream:
                        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                            raise ValueError("OWNED_PROCESS_SOURCE_CHANGED")
                proc = subprocess.Popen(
                    list(recipe["argv"]),
                    cwd=recipe["cwd"],
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                    close_fds=True,
                )
                job.attach(proc.pid)
                if _expected_pins is not None:
                    for name, expected in _expected_pins.items():
                        try:
                            with Path(name).open("rb") as stream:
                                actual = hashlib.file_digest(stream, "sha256").hexdigest()
                        except OSError as exc:
                            raise ValueError("OWNED_PROCESS_SOURCE_CHANGED") from exc
                        if actual != expected:
                            raise ValueError("OWNED_PROCESS_SOURCE_CHANGED")
                return cls(job, proc, proc.pid, recipe, pins, source_fds)
            except BaseException:
                if proc is not None:
                    try:
                        proc.kill()
                        proc.wait(timeout=5)
                    except OSError:
                        pass
                job.close()
                for fd in source_fds:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                raise
        import ctypes
        from ctypes import wintypes

        class StartupInfo(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR),
                        ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
                        ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD), ("dwXSize", wintypes.DWORD),
                        ("dwYSize", wintypes.DWORD), ("dwXCountChars", wintypes.DWORD),
                        ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD),
                        ("dwFlags", wintypes.DWORD), ("wShowWindow", wintypes.WORD),
                        ("cbReserved2", wintypes.WORD), ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
                        ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE),
                        ("hStdError", wintypes.HANDLE)]

        class ProcessInfo(ctypes.Structure):
            _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                        ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateProcessW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p,
                                          wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
                                          ctypes.POINTER(StartupInfo), ctypes.POINTER(ProcessInfo)]
        kernel.CreateProcessW.restype = wintypes.BOOL
        kernel.ResumeThread.argtypes = [wintypes.HANDLE]
        kernel.ResumeThread.restype = wintypes.DWORD
        kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        kernel.CreateFileW.restype = wintypes.HANDLE
        job = WindowsJob(name=job_name)
        startup, info = StartupInfo(), ProcessInfo()
        startup.cb = ctypes.sizeof(startup)
        command = ctypes.create_unicode_buffer(subprocess.list2cmdline([str(arg) for arg in argv]))
        environment = None
        if env is not None:
            if any("\x00" in str(k) or "\x00" in str(v) or "=" in str(k) for k, v in env.items()):
                job.close()
                raise ValueError("OWNED_PROCESS_ENV_INVALID")
            environment = ctypes.create_unicode_buffer(
                "\x00".join(f"{key}={value}" for key, value in sorted(env.items(), key=lambda item: item[0].upper()))
                + "\x00\x00"
            )
        created = False
        source_handles = []
        try:
            for name, expected in pins.items():
                handle = kernel.CreateFileW(name, 0x80000000, 1, None, 3, 0x80, None)
                if handle == ctypes.c_void_p(-1).value:
                    raise OSError(ctypes.get_last_error(), "OWNED_PROCESS_SOURCE_LOCK_FAILED")
                source_handles.append(handle)
                with Path(name).open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                        raise ValueError("OWNED_PROCESS_SOURCE_CHANGED")
            flags = 0x00000004 | 0x08000000 | (0x00000400 if environment is not None else 0)
            if not kernel.CreateProcessW(str(argv[0]), command, None, None, False, flags, environment,
                                         str(cwd), ctypes.byref(startup), ctypes.byref(info)):
                raise OSError(ctypes.get_last_error(), "CreateProcessW")
            created = True
            job.attach(info.dwProcessId)
            if _expected_pins is not None:
                for name, expected in _expected_pins.items():
                    try:
                        with Path(name).open("rb") as stream:
                            actual = hashlib.file_digest(stream, "sha256").hexdigest()
                    except OSError as exc:
                        raise ValueError("OWNED_PROCESS_SOURCE_CHANGED") from exc
                    if actual != expected:
                        raise ValueError("OWNED_PROCESS_SOURCE_CHANGED")
            if kernel.ResumeThread(info.hThread) == 0xFFFFFFFF:
                raise OSError(ctypes.get_last_error(), "ResumeThread")
            return cls(job, info.hProcess, info.dwProcessId, recipe, pins, source_handles)
        except BaseException:
            if created:
                kernel.TerminateProcess(info.hProcess, 1)
                kernel.CloseHandle(info.hProcess)
            job.close()
            for handle in source_handles:
                kernel.CloseHandle(handle)
            raise
        finally:
            if created:
                kernel.CloseHandle(info.hThread)

    def terminate(self, *, timeout=10):
        """Terminate this job and confirm the kernel reports no remaining members."""
        if os.name != "nt":
            if not self._job or not self._job._handle or timeout <= 0:
                raise RuntimeError("OWNED_PROCESS_GROUP_UNAVAILABLE")
            deadline = time.monotonic() + timeout
            evidence = self._job.terminate_and_wait(timeout=timeout)
            if self._process is not None:
                remaining = max(0.1, deadline - time.monotonic())
                try:
                    self._process.wait(timeout=remaining)
                except subprocess.TimeoutExpired as exc:
                    raise RuntimeError("OWNED_PROCESS_GROUP_EXIT_UNCONFIRMED") from exc
            if type(evidence.get("active_processes")) is not int or evidence["active_processes"] != 0:
                raise RuntimeError("OWNED_PROCESS_GROUP_EXIT_UNCONFIRMED")
            self._terminated = True
            self._close_source_handles()
            return {"pid": self.pid, **evidence}
        from ctypes import wintypes

        if not self._job or not self._job._handle or timeout <= 0:
            raise RuntimeError("OWNED_PROCESS_GROUP_UNAVAILABLE")
        kernel = self._job._kernel
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        deadline = time.monotonic() + timeout
        evidence = self._job.terminate_and_wait(timeout=timeout)
        remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
        if (type(evidence.get("active_processes")) is not int or evidence["active_processes"] != 0
                or kernel.WaitForSingleObject(self._process, remaining_ms) != 0):
            raise RuntimeError("OWNED_PROCESS_GROUP_EXIT_UNCONFIRMED")
        self._terminated = True
        self._close_source_handles()
        return {"pid": self.pid, **evidence}

    def exit_code_if_stopped(self):
        """Return the root exit code only after the whole owned group has exited.

        Service readiness polls use this to stop waiting immediately when a
        launched process fails before binding its health endpoint. An exited
        parent with a still-running child is not treated as a failed service.
        """
        if self._terminated or not self._job or not self._job._handle:
            return None
        if os.name != "nt":
            if self._process is None:
                return None
            rc = self._process.poll()
            if rc is None:
                return None
            active = self._job.active_process_count()
            if active is None or active > 0:
                return None
            return int(rc)
        import ctypes
        from ctypes import wintypes

        kernel = self._job._kernel
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        state = kernel.WaitForSingleObject(self._process, 0)
        if state != 0:
            return None
        active = self._job.active_process_count()
        if active is None or active > 0:
            return None
        code = wintypes.DWORD()
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.GetExitCodeProcess.restype = wintypes.BOOL
        if not kernel.GetExitCodeProcess(self._process, ctypes.byref(code)):
            return None
        return int(code.value)

    def _close_source_handles(self):
        if self._source_handles:
            if os.name != "nt":
                for fd in self._source_handles:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                self._source_handles = []
                return
            import ctypes

            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.CloseHandle.argtypes = [ctypes.c_void_p]
            for handle in self._source_handles:
                kernel.CloseHandle(handle)
            self._source_handles = []

    def relaunch(self):
        """Launch the same recorded recipe once, only after confirmed group exit."""
        if not self._terminated:
            raise ValueError("OWNED_PROCESS_EXIT_UNCONFIRMED")
        if self._relaunch_attempted:
            raise ValueError("OWNED_PROCESS_RELAUNCH_ALREADY_ATTEMPTED")
        if not self._pins:
            raise ValueError("OWNED_PROCESS_SOURCES_NOT_PINNED")
        for name, expected in self._pins.items():
            try:
                with Path(name).open("rb") as stream:
                    actual = hashlib.file_digest(stream, "sha256").hexdigest()
            except OSError as exc:
                raise ValueError("OWNED_PROCESS_SOURCE_CHANGED") from exc
            if actual != expected:
                raise ValueError("OWNED_PROCESS_SOURCE_CHANGED")
        self._relaunch_attempted = True  # An uncertain launch is never automatically repeated.
        return type(self).launch(self._recipe["argv"], cwd=self._recipe["cwd"], env=self._recipe["env"],
                                 pinned_files=list(self._pins), _expected_pins=self._pins,
                                 job_name=("Local\\ShineHandoff-" + uuid4().hex
                                           if self._recipe["job_name"] else None))

    @property
    def starts_drained(self):
        return self._recipe["env"].get("SHINE_COMFY_START_DRAINED") == "1"

    @property
    def job_name(self):
        return self._recipe["job_name"]

    def owns(self, pid, birth):
        """Check liveness, birth and job membership using one process handle."""
        if not self._job or not self._job._handle:
            raise RuntimeError("OWNED_PROCESS_GROUP_UNAVAILABLE")
        if type(pid) is not int or pid <= 0 or not isinstance(birth, str) or not birth:
            return False
        if os.name != "nt":
            from shine.comfyops.installer import process_identity

            if process_identity(pid) != birth:
                return False
            pgid = getattr(self._job, "_pgid", None)
            if not pgid:
                return False
            try:
                return os.getpgid(pid) == pgid
            except ProcessLookupError:
                return False
        import ctypes
        from ctypes import wintypes

        kernel = self._job._kernel
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.c_void_p] * 4
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
        handle = kernel.OpenProcess(0x101000, False, pid)
        if not handle:
            if ctypes.get_last_error() == 87:
                return False
            raise OSError(ctypes.get_last_error(), "OWNED_PROCESS_IDENTITY_UNKNOWN")
        try:
            state = kernel.WaitForSingleObject(handle, 0)
            if state == 0:
                return False
            if state != 258:
                raise OSError(ctypes.get_last_error(), "OWNED_PROCESS_LIVENESS_UNKNOWN")
            times = [ctypes.c_ulonglong() for _ in range(4)]
            if not kernel.GetProcessTimes(handle, *(ctypes.byref(value) for value in times)):
                raise OSError(ctypes.get_last_error(), "OWNED_PROCESS_BIRTH_UNKNOWN")
            if str(times[0].value) != birth:
                return False
            member = wintypes.BOOL()
            if not kernel.IsProcessInJob(handle, self._job._handle, ctypes.byref(member)):
                raise OSError(ctypes.get_last_error(), "OWNED_PROCESS_MEMBERSHIP_UNKNOWN")
            return bool(member.value)
        finally:
            kernel.CloseHandle(handle)

    def close(self):
        if self._job:
            self._job.close()
            self._job = None
        if self._process:
            if os.name != "nt":
                try:
                    self._process.poll()
                except OSError:
                    pass
                self._process = None
            else:
                import ctypes

                kernel = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel.CloseHandle.argtypes = [ctypes.c_void_p]
                kernel.CloseHandle(self._process)
                self._process = None
        self._close_source_handles()
