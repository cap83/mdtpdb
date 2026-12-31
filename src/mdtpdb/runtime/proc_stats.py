# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Cross-platform per-process resource counters.

The server has no psutil dependency: Linux reads /proc, Windows uses the
kernel32/psapi process APIs. Unsupported values are returned as None.
"""

from __future__ import annotations

import os
import sys


def _linux(pid: int) -> dict | None:
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii") as source:
            raw = source.read()
        close = raw.rfind(")")
        fields = raw[close + 2 :].split()
        ticks = os.sysconf("SC_CLK_TCK")
        cpu_seconds = (int(fields[11]) + int(fields[12])) / ticks
        with open(f"/proc/{pid}/statm", encoding="ascii") as source:
            rss_pages = int(source.read().split()[1])
        memory_bytes = rss_pages * os.sysconf("SC_PAGE_SIZE")
        peak_memory_bytes = memory_bytes
        try:
            with open(f"/proc/{pid}/status", encoding="ascii") as source:
                for line in source:
                    if line.startswith("VmHWM:"):
                        peak_memory_bytes = int(line.split()[1]) * 1024
                        break
        except (OSError, ValueError, IndexError):
            pass
        io = {}
        try:
            with open(f"/proc/{pid}/io", encoding="ascii") as source:
                for line in source:
                    key, _, value = line.partition(":")
                    io[key.strip()] = int(value.strip())
        except OSError:
            pass
        return {
            "cpu_seconds": cpu_seconds,
            "memory_bytes": memory_bytes,
            "peak_memory_bytes": peak_memory_bytes,
            "read_bytes": io.get("read_bytes"),
            "write_bytes": io.get("write_bytes"),
            "read_ops": io.get("syscr"),
            "write_ops": io.get("syscw"),
        }
    except (OSError, ValueError, IndexError):
        return None


def _windows(pid: int) -> dict | None:
    import ctypes
    from ctypes import wintypes

    class FileTime(ctypes.Structure):
        _fields_ = [
            ("low", wintypes.DWORD),
            ("high", wintypes.DWORD),
        ]

    class MemoryCounters(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    class IoCounters(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    PROCESS_VM_READ = 0x0010
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(FileTime),
        ctypes.POINTER(FileTime),
        ctypes.POINTER(FileTime),
        ctypes.POINTER(FileTime),
    ]
    kernel32.GetProcessIoCounters.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(IoCounters),
    ]
    psapi.GetProcessMemoryInfo.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(MemoryCounters),
        wintypes.DWORD,
    ]

    handle = kernel32.OpenProcess(
        PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ, False, int(pid)
    )
    if not handle:
        return None
    try:
        created, exited, kernel, user = (FileTime() for _ in range(4))
        if not kernel32.GetProcessTimes(
            handle,
            ctypes.byref(created),
            ctypes.byref(exited),
            ctypes.byref(kernel),
            ctypes.byref(user),
        ):
            return None
        cpu_seconds = (
            (kernel.high << 32 | kernel.low)
            + (user.high << 32 | user.low)
        ) / 10_000_000.0
        memory = MemoryCounters()
        memory.cb = ctypes.sizeof(memory)
        memory_bytes = None
        peak_memory_bytes = None
        if psapi.GetProcessMemoryInfo(
            handle, ctypes.byref(memory), memory.cb
        ):
            memory_bytes = int(memory.WorkingSetSize)
            peak_memory_bytes = int(memory.PeakWorkingSetSize)
        io = IoCounters()
        read_bytes = write_bytes = read_ops = write_ops = None
        if kernel32.GetProcessIoCounters(handle, ctypes.byref(io)):
            read_bytes = int(io.ReadTransferCount)
            write_bytes = int(io.WriteTransferCount)
            read_ops = int(io.ReadOperationCount)
            write_ops = int(io.WriteOperationCount)
        return {
            "cpu_seconds": cpu_seconds,
            "memory_bytes": memory_bytes,
            "peak_memory_bytes": peak_memory_bytes,
            "read_bytes": read_bytes,
            "write_bytes": write_bytes,
            "read_ops": read_ops,
            "write_ops": write_ops,
        }
    finally:
        kernel32.CloseHandle(handle)


def process_stats(pid: int | None) -> dict | None:
    """CPU/RSS/I/O counters for a process, or None when unavailable."""
    if not pid:
        return None
    if sys.platform == "win32":
        try:
            return _windows(pid)
        except Exception:
            return None
    if sys.platform.startswith("linux"):
        return _linux(pid)
    return None
