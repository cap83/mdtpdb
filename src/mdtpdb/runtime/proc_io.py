# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""
I/O counters of the current process.

The session process uses them for the "bytes read / bytes written" metrics.
Windows: `GetProcessIoCounters` (real kernel counters), Linux: `/proc/self/io`.
Returns None when the platform is not supported.
"""

import sys


def _windows() -> dict | None:
    import ctypes

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.GetProcessIoCounters.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(IO_COUNTERS),
    ]
    kernel32.GetProcessIoCounters.restype = ctypes.c_int

    counters = IO_COUNTERS()
    process = kernel32.GetCurrentProcess()

    if not kernel32.GetProcessIoCounters(process, ctypes.byref(counters)):
        return None

    return {
        "read_bytes": int(counters.ReadTransferCount),
        "write_bytes": int(counters.WriteTransferCount),
        "read_ops": int(counters.ReadOperationCount),
        "write_ops": int(counters.WriteOperationCount),
    }


def _linux() -> dict | None:
    try:
        with open("/proc/self/io", encoding="ascii") as source:
            values = {}
            for line in source:
                key, _, value = line.partition(":")
                values[key.strip()] = int(value.strip())
    except (OSError, ValueError):
        return None

    return {
        "read_bytes": values.get("read_bytes", 0),
        "write_bytes": values.get("write_bytes", 0),
        "read_ops": values.get("syscr", 0),
        "write_ops": values.get("syscw", 0),
    }


def process_io() -> dict | None:
    """Current process I/O counters, or None if unsupported."""
    if sys.platform == "win32":
        try:
            return _windows()
        except OSError:
            return None

    try:
        return _linux()
    except OSError:
        return None
