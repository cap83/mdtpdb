# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Host CPU, memory, disk and network rates for mdp.system_metrics.

Linux uses /proc; Windows supplies CPU and memory through kernel32. Disk and
network rates are None on platforms where the dependency-free path cannot
obtain them.
"""

from __future__ import annotations

import ctypes
import os
import sys
import time
from datetime import datetime, timezone


def _linux_cpu() -> tuple[int, int] | None:
    try:
        with open("/proc/stat", encoding="ascii") as source:
            fields = [int(value) for value in source.readline().split()[1:]]
        total = sum(fields)
        idle = fields[3] + (fields[4] if len(fields) > 4 else 0)
        return total, idle
    except (OSError, ValueError):
        return None


def _linux_memory() -> tuple[int, int] | None:
    try:
        values = {}
        with open("/proc/meminfo", encoding="ascii") as source:
            for line in source:
                key, _, value = line.partition(":")
                values[key.strip()] = int(value.split()[0]) * 1024
        return values.get("MemTotal"), values.get("MemAvailable")
    except (OSError, ValueError):
        return None


def _linux_disk() -> dict:
    read_ops = write_ops = read_bytes = write_bytes = 0
    read_ms = write_ms = 0
    try:
        with open("/proc/diskstats", encoding="ascii") as source:
            for line in source:
                parts = line.split()
                if len(parts) < 14:
                    continue
                name = parts[2]
                if name.startswith(("loop", "ram", "sr", "fd")):
                    continue
                read_ops += int(parts[3])
                read_bytes += int(parts[5]) * 512
                read_ms += int(parts[6])
                write_ops += int(parts[7])
                write_bytes += int(parts[9]) * 512
                write_ms += int(parts[10])
    except (OSError, ValueError):
        return {}
    return {
        "read_ops": read_ops,
        "write_ops": write_ops,
        "read_bytes": read_bytes,
        "write_bytes": write_bytes,
        "read_ms": read_ms,
        "write_ms": write_ms,
    }


def _linux_network() -> dict:
    rx_bytes = tx_bytes = rx_packets = tx_packets = 0
    try:
        with open("/proc/net/dev", encoding="ascii") as source:
            for line in source:
                if ":" not in line:
                    continue
                name, _, rest = line.partition(":")
                if name.strip() == "lo":
                    continue
                fields = rest.split()
                if len(fields) < 16:
                    continue
                rx_bytes += int(fields[0])
                rx_packets += int(fields[1])
                tx_bytes += int(fields[8])
                tx_packets += int(fields[9])
    except (OSError, ValueError):
        return {}
    return {
        "rx_bytes": rx_bytes,
        "tx_bytes": tx_bytes,
        "rx_packets": rx_packets,
        "tx_packets": tx_packets,
    }


def _windows_cpu() -> tuple[int, int] | None:
    class FileTime(ctypes.Structure):
        _fields_ = [("low", ctypes.c_ulong), ("high", ctypes.c_ulong)]

    kernel32 = ctypes.windll.kernel32
    idle, kernel, user = FileTime(), FileTime(), FileTime()
    if not kernel32.GetSystemTimes(
        ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
    ):
        return None

    def value(item):
        return (item.high << 32) | item.low

    idle_value = value(idle)
    total = value(kernel) + value(user)
    # GetSystemTimes: kernel includes idle time.
    return total, idle_value


def _windows_memory() -> tuple[int, int] | None:
    class MemoryStatus(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    status = MemoryStatus()
    status.dwLength = ctypes.sizeof(status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return None
    return int(status.ullTotalPhys), int(status.ullAvailPhys)


class HostMetricsSampler:
    """Lazily sample host counters and derive per-second rates."""

    def __init__(self) -> None:
        self._previous = None

    def _counters(self) -> dict:
        cpu = _linux_cpu() if sys.platform.startswith("linux") else (
            _windows_cpu() if sys.platform == "win32" else None
        )
        memory = _linux_memory() if sys.platform.startswith("linux") else (
            _windows_memory() if sys.platform == "win32" else None
        )
        disk = _linux_disk() if sys.platform.startswith("linux") else {}
        network = _linux_network() if sys.platform.startswith("linux") else {}
        return {
            "cpu": cpu,
            "memory": memory,
            "disk": disk,
            "network": network,
        }

    def sample(self, active_sessions: int = 0, active_queries: int = 0) -> dict:
        now = time.monotonic()
        counters = self._counters()
        previous = self._previous
        interval = None if previous is None else now - previous["time"]
        rates = {}

        def delta(key: str) -> int | None:
            if previous is None:
                return 0
            return max(0, int(counters["disk"].get(key, 0)) - int(previous["disk"].get(key, 0)))

        def net_delta(key: str) -> int | None:
            if previous is None:
                return 0
            return max(0, int(counters["network"].get(key, 0)) - int(previous["network"].get(key, 0)))

        if interval and interval > 0:
            for key in ("read_ops", "write_ops", "read_bytes", "write_bytes"):
                rates[f"disk_{key}_per_sec"] = delta(key) / interval
            for key in ("rx_bytes", "tx_bytes", "rx_packets", "tx_packets"):
                rates[f"network_{key}_per_sec"] = net_delta(key) / interval
            read_ops = delta("read_ops")
            write_ops = delta("write_ops")
            rates["disk_read_latency_ms"] = (
                delta("read_ms") / read_ops if read_ops else None
            )
            rates["disk_write_latency_ms"] = (
                delta("write_ms") / write_ops if write_ops else None
            )
        else:
            for key in ("read_ops", "write_ops", "read_bytes", "write_bytes"):
                rates[f"disk_{key}_per_sec"] = 0.0
            for key in ("rx_bytes", "tx_bytes", "rx_packets", "tx_packets"):
                rates[f"network_{key}_per_sec"] = 0.0
            rates["disk_read_latency_ms"] = None
            rates["disk_write_latency_ms"] = None

        cpu_percent = None
        if counters["cpu"]:
            total, idle = counters["cpu"]
            prev_total, prev_idle = previous["cpu"] if previous and previous["cpu"] else (None, None)
            if prev_total is not None and total > prev_total:
                cpu_percent = max(
                    0.0,
                    min(100.0, 100.0 * (1 - (idle - prev_idle) / (total - prev_total))),
                )
            else:
                cpu_percent = 0.0

        memory_total = memory_available = None
        if counters["memory"]:
            memory_total, memory_available = counters["memory"]

        row = {
            "sampled_at": datetime.now(timezone.utc),
            "sample_interval_seconds": interval,
            "cpu_percent": cpu_percent,
            "load_avg_1m": os.getloadavg()[0] if hasattr(os, "getloadavg") else None,
            "memory_total_bytes": memory_total,
            "memory_used_bytes": (
                memory_total - memory_available
                if memory_total is not None and memory_available is not None
                else None
            ),
            "memory_available_bytes": memory_available,
            "active_sessions": int(active_sessions),
            "active_queries": int(active_queries),
        }
        row.update(rates)
        self._previous = {"time": now, **counters}
        return row
