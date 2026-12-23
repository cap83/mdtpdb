# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Usable physical-CPU topology for automatic session sizing.

DuckDB threads are logical execution threads, but automatic sizing is based on
physical cores: SMT siblings share the same execution resources. In containers
the usable set is narrowed by CPU affinity, cpuset and a cgroup CPU quota.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from mdtpdb.runtime.logger import log


@dataclass(frozen=True)
class CpuTopology:
    logical_cpus: int
    physical_cpus: int
    usable_logical_cpus: int
    usable_physical_cpus: int
    source: str


def auto_threads_for_physical(physical_cores: int) -> int:
    """Threads per DuckDB session for a physical-core count."""
    cores = max(1, int(physical_cores or 1))
    if cores <= 4:
        return cores
    if cores <= 6:
        return 3
    if cores <= 16:
        return 4
    if cores <= 32:
        return 8
    return 16


def _parse_cpu_list(text: str) -> set[int]:
    result: set[int] = set()
    for part in str(text or "").replace("\n", "").split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            start, _, end = part.partition("-")
            try:
                first, last = int(start), int(end)
            except ValueError:
                continue
            if first <= last:
                result.update(range(first, last + 1))
        else:
            try:
                result.add(int(part))
            except ValueError:
                continue
    return result


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="ascii")
    except OSError:
        return None


def _linux_allowed_cpus(logical: int) -> set[int]:
    allowed: set[int] | None = None
    try:
        getter = getattr(os, "sched_getaffinity", None)
        if getter is not None:
            allowed = set(getter(0))
    except OSError:
        allowed = None

    cpuset_text = _read_text(Path("/sys/fs/cgroup/cpuset.cpus.effective"))
    if cpuset_text:
        cpuset = _parse_cpu_list(cpuset_text)
        if cpuset:
            allowed = cpuset if allowed is None else (allowed & cpuset)

    if allowed is None:
        allowed = set(range(logical))
    return allowed


def _linux_cpu_quota_cores() -> int | None:
    text = _read_text(Path("/sys/fs/cgroup/cpu.max"))
    if not text:
        return None
    parts = text.split()
    if len(parts) != 2 or parts[0] == "max":
        return None
    try:
        quota = int(parts[0])
        period = int(parts[1])
    except ValueError:
        return None
    if quota <= 0 or period <= 0:
        return None
    return max(1, quota // period)


def _linux_core_key(cpu: int) -> tuple[str, str] | None:
    base = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology")
    package = _read_text(base / "physical_package_id")
    core = _read_text(base / "core_id")
    if package is None or core is None:
        return None
    return package.strip(), core.strip()


def _linux_topology() -> CpuTopology | None:
    logical = os.cpu_count() or 1
    allowed = _linux_allowed_cpus(logical)

    all_keys: set[tuple[str, str]] = set()
    allowed_keys: set[tuple[str, str]] = set()
    mapped = 0
    for cpu in range(logical):
        key = _linux_core_key(cpu)
        if key is not None:
            mapped += 1
            all_keys.add(key)
            if cpu in allowed:
                allowed_keys.add(key)

    if mapped != logical:
        return None
    physical_total = len(all_keys)
    physical_allowed = len(allowed_keys)

    quota_cores = _linux_cpu_quota_cores()
    usable_logical = max(1, len(allowed))
    usable_physical = max(1, physical_allowed)
    if quota_cores is not None:
        usable_logical = min(usable_logical, quota_cores)
        usable_physical = min(usable_physical, usable_logical)

    return CpuTopology(
        logical_cpus=max(1, logical),
        physical_cpus=max(1, physical_total),
        usable_logical_cpus=usable_logical,
        usable_physical_cpus=min(usable_physical, usable_logical),
        source="linux",
    )


def _windows_topology() -> CpuTopology | None:
    """Read physical cores and the current process affinity via WinAPI."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    # Process affinity gives the logical CPUs this process may use.
    process_mask = ctypes.c_size_t()
    system_mask = ctypes.c_size_t()
    affinity_ok = bool(
        kernel32.GetProcessAffinityMask(
            kernel32.GetCurrentProcess(),
            ctypes.byref(process_mask),
            ctypes.byref(system_mask),
        )
    )
    usable_logical = max(
        1,
        min(
            os.cpu_count() or 1,
            int(process_mask.value).bit_count() if affinity_ok else (os.cpu_count() or 1),
        ),
    )

    class GROUP_AFFINITY(ctypes.Structure):
        _fields_ = [
            ("Mask", ctypes.c_size_t),
            ("Group", wintypes.WORD),
            ("Reserved", wintypes.WORD * 3),
        ]

    class PROCESSOR_RELATIONSHIP_HEADER(ctypes.Structure):
        _fields_ = [
            ("Flags", ctypes.c_ubyte),
            ("EfficiencyClass", ctypes.c_ubyte),
            ("Reserved", ctypes.c_ubyte * 20),
            ("GroupCount", wintypes.WORD),
            ("GroupMask", GROUP_AFFINITY * 1),
        ]

    relation_processor_core = 0
    needed = wintypes.DWORD(0)
    kernel32.GetLogicalProcessorInformationEx(
        relation_processor_core, None, ctypes.byref(needed)
    )
    if needed.value == 0:
        return None

    buffer = ctypes.create_string_buffer(needed.value)
    if not kernel32.GetLogicalProcessorInformationEx(
        relation_processor_core, buffer, ctypes.byref(needed)
    ):
        return None

    physical_total = 0
    usable_physical = 0
    offset = 0
    raw = bytes(buffer)
    while offset + 8 <= len(raw):
        relationship = int.from_bytes(raw[offset : offset + 4], "little")
        size = int.from_bytes(raw[offset + 4 : offset + 8], "little")
        if size < 8 or offset + size > len(raw):
            break
        if relationship == relation_processor_core:
            physical_total += 1
            # The entry is PROCESSOR_RELATIONSHIP; its group masks start at
            # byte 32 of the entry (8-byte header + 24-byte relationship
            # header, including the first GROUP_AFFINITY).
            entry = buffer[offset : offset + size]
            header = PROCESSOR_RELATIONSHIP_HEADER.from_buffer_copy(entry[8:])
            groups = max(1, int(header.GroupCount))
            usable = not affinity_ok
            for index in range(groups):
                group = header.GroupMask[index]
                if affinity_ok and (int(group.Mask) & int(process_mask.value)):
                    usable = True
                    break
            if usable:
                usable_physical += 1
        offset += size

    if physical_total <= 0:
        return None
    usable_physical = max(1, min(usable_physical, physical_total))
    return CpuTopology(
        logical_cpus=max(1, os.cpu_count() or 1),
        physical_cpus=physical_total,
        usable_logical_cpus=usable_logical,
        usable_physical_cpus=usable_physical,
        source="windows",
    )


def detect_cpu_topology() -> CpuTopology:
    """Return the best-effort physical/logical CPU topology."""
    if sys.platform == "win32":
        try:
            topology = _windows_topology()
        except Exception:
            topology = None
        if topology is not None:
            return topology
    elif sys.platform.startswith("linux"):
        try:
            topology = _linux_topology()
        except Exception:
            topology = None
        if topology is not None:
            return topology

    logical = os.cpu_count() or 1
    log.warning(
        "cpu: cannot detect physical topology; using logical CPU count %d",
        logical,
    )
    return CpuTopology(
        logical_cpus=logical,
        physical_cpus=logical,
        usable_logical_cpus=logical,
        usable_physical_cpus=logical,
        source="fallback",
    )
