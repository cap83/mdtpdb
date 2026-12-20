# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""OS-level containment for worker processes.

On Windows each worker is attached to its own Job Object with
``KILL_ON_JOB_CLOSE``. The parent keeps the job handle; an abrupt coordinator
exit closes it and the OS kills the worker tree. An optional per-process memory
limit can be set when a caller supplies one; execution workers receive
``workers.process_memory_mb`` through this API.

Linux uses an opt-in cgroup v2 leaf when ``workers.cgroup_root`` is configured;
without a delegated cgroup workers still use the portable parent-death watchdog.
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from pathlib import Path

from mdtpdb.runtime.cgroup import CgroupV2Job
from mdtpdb.runtime.logger import log

_WINDOWS = sys.platform == "win32"
_LINUX = sys.platform == "linux"
_CGROUP_ROOT: Path | None = None
_CGROUP_PARENT: Path | None = None
_CGROUP_WARNING: str | None = None


def configure_cgroup_root(
    path: str | None,
    memory_limit_mb: int = 0,
) -> None:
    """Set the cgroup attachment root and optional aggregate memory cap."""
    global _CGROUP_ROOT, _CGROUP_PARENT, _CGROUP_WARNING
    _CGROUP_ROOT = Path(path) if path else None
    _CGROUP_PARENT = None
    _CGROUP_WARNING = None
    if not _LINUX or _CGROUP_ROOT is None or int(memory_limit_mb or 0) <= 0:
        return
    try:
        parent = CgroupV2Job.prepare_root(
            _CGROUP_ROOT,
            int(memory_limit_mb),
        )
    except Exception as exc:
        log.warning(
            "cgroup: aggregate memory cap unavailable; using per-process leaves: %s",
            exc,
        )
        return
    _CGROUP_ROOT = parent
    _CGROUP_PARENT = parent


def close_cgroup_root() -> None:
    """Remove the shared parent cgroup after all child processes stopped."""
    global _CGROUP_ROOT, _CGROUP_PARENT, _CGROUP_WARNING
    parent = _CGROUP_PARENT
    _CGROUP_ROOT = None
    _CGROUP_PARENT = None
    _CGROUP_WARNING = None
    if parent is not None:
        CgroupV2Job(parent).close()


class ProcessJob:
    """A Job Object or cgroup leaf attached to one worker process."""

    def __init__(self, handle=None, cgroup=None) -> None:
        self._handle = handle
        self._cgroup = cgroup

    @classmethod
    def attach(
        cls,
        process,
        *,
        memory_limit_mb: int = 0,
        name: str | None = None,
    ) -> "ProcessJob | None":
        pid = getattr(process, "pid", None)
        if not pid:
            return None
        if _WINDOWS:
            return cls._attach_windows(
                int(pid),
                memory_limit_mb=int(memory_limit_mb or 0),
                name=name,
            )
        if not _LINUX or _CGROUP_ROOT is None:
            return None
        return cls._attach_cgroup(
            int(pid),
            memory_limit_mb=int(memory_limit_mb or 0),
            name=name,
        )

    @classmethod
    def _attach_cgroup(
        cls,
        pid: int,
        *,
        memory_limit_mb: int,
        name: str | None,
    ) -> "ProcessJob | None":
        global _CGROUP_WARNING
        try:
            cgroup = CgroupV2Job.attach(
                _CGROUP_ROOT,
                pid,
                memory_limit_mb=memory_limit_mb,
                name=name,
            )
        except Exception as exc:
            message = str(exc)
            if _CGROUP_WARNING != message:
                _CGROUP_WARNING = message
                log.warning(
                    "cgroup: falling back to parent watchdog: %s",
                    message,
                )
            return None
        return cls(cgroup=cgroup)

    @classmethod
    def _attach_windows(
        cls,
        pid: int,
        *,
        memory_limit_mb: int,
        name: str | None,
    ) -> "ProcessJob | None":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
        ]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.AssignProcessToJobObject.argtypes = [
            wintypes.HANDLE,
            wintypes.HANDLE,
        ]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.OpenProcess.argtypes = [
            wintypes.DWORD,
            wintypes.BOOL,
            wintypes.DWORD,
        ]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        class _BasicLimits(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
                ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class _IoCounters(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", wintypes.ULARGE_INTEGER),
                ("WriteOperationCount", wintypes.ULARGE_INTEGER),
                ("OtherOperationCount", wintypes.ULARGE_INTEGER),
                ("ReadTransferCount", wintypes.ULARGE_INTEGER),
                ("WriteTransferCount", wintypes.ULARGE_INTEGER),
                ("OtherTransferCount", wintypes.ULARGE_INTEGER),
            ]

        class _ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BasicLimits),
                ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        job = kernel32.CreateJobObjectW(None, name)
        if not job:
            return None
        info = _ExtendedLimits()
        limit_flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if memory_limit_mb > 0:
            limit_flags |= 0x0100  # JOB_OBJECT_LIMIT_PROCESS_MEMORY
            info.ProcessMemoryLimit = memory_limit_mb * 1024 * 1024
        info.BasicLimitInformation.LimitFlags = limit_flags
        if not kernel32.SetInformationJobObject(
            job,
            9,  # JobObjectExtendedLimitInformation
            ctypes.byref(info),
            ctypes.sizeof(info),
        ):
            kernel32.CloseHandle(job)
            return None

        process_handle = kernel32.OpenProcess(
            0x0100 | 0x0001 | 0x1000,  # SET_QUOTA | TERMINATE | QUERY_LIMITED
            False,
            pid,
        )
        if not process_handle:
            kernel32.CloseHandle(job)
            return None
        try:
            assigned = kernel32.AssignProcessToJobObject(job, process_handle)
        finally:
            kernel32.CloseHandle(process_handle)
        if not assigned:
            kernel32.CloseHandle(job)
            return None
        return cls(handle=job)

    def close(self) -> None:
        handle = self._handle
        self._handle = None
        cgroup = self._cgroup
        self._cgroup = None
        if handle is not None and _WINDOWS:
            try:
                ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(handle)
            except Exception:
                pass
        if cgroup is not None:
            try:
                cgroup.close()
            except Exception:
                pass

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
