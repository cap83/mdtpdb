# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""
Resource manager: how much memory and how many cores a session gets.

Automatic sizing is intentionally simple:

- threads come from the usable physical-core table;
- memory is a proportional share of the worker memory budget:
  budget * threads / usable physical cores;
- the worker budget is `workers.process_memory_mb` when set, otherwise
  `workers.cgroup_memory_mb`, otherwise 80% of physical RAM (20% is left for
  the control plane);
- memory is a limit, not a reservation; concurrent sessions may overcommit and
  the first one to allocate wins;
- a user with the `CONNECT` privilege on the database (or a superuser) may
  request more resources for their session via `SET mdp_memory_limit` /
  `SET mdp_threads`.

Settings live in the `sessions` block of YAML (see SessionsConfig).
"""

import os
import sys
from dataclasses import dataclass

import sqlglot
from sqlglot import exp

from mdtpdb.runtime.config import WorkersConfig
from mdtpdb.runtime.cpu_topology import (
    CpuTopology,
    auto_threads_for_physical,
    detect_cpu_topology,
)
from mdtpdb.sql.dialect import MdtpDuckDB

MB = 1024 * 1024
MIN_SESSION_MEMORY = 64 * MB

# Fallback when no OS worker limit is configured: leave 20% for control plane.
DEFAULT_MEMORY_HEADROOM = 0.8

RESOURCE_MEMORY_SETTING = "mdp_memory_limit"
RESOURCE_THREADS_SETTING = "mdp_threads"


class ResourceLimitError(ValueError):
    """Invalid resource request."""


def detect_total_memory() -> int | None:
    """Physical server memory in bytes, or None."""
    if sys.platform == "win32":
        return _windows_memory()

    return _linux_memory()


def _windows_memory() -> int | None:
    import ctypes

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
    status.dwLength = ctypes.sizeof(MemoryStatus)
    kernel32 = ctypes.windll.kernel32

    if not kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return None

    return int(status.ullTotalPhys)


def _linux_memory() -> int | None:
    try:
        with open("/proc/meminfo", encoding="ascii") as source:
            for line in source:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        return None

    return None


def detect_cpu_count() -> int:
    return os.cpu_count() or 1


def format_bytes(value: int) -> str:
    if value <= 0:
        return "unknown"

    units = ("B", "KiB", "MiB", "GiB", "TiB")
    size = float(value)
    index = 0

    while size >= 1024 and index < len(units) - 1:
        size /= 1024
        index += 1

    if index == 0:
        return f"{int(size)} B"

    return f"{size:.1f} {units[index]}"


_SIZE_UNITS = (
    ("tib", 1024**4),
    ("gib", 1024**3),
    ("mib", 1024**2),
    ("kib", 1024),
    ("tb", 1000**4),
    ("gb", 1000**3),
    ("mb", 1000**2),
    ("kb", 1000),
    ("b", 1),
)


def parse_size(text: str) -> int:
    """
    Size in bytes: `2GB`, `512MB`, `1GiB`, `1048576B`.

    A suffix-less number is treated as mebibytes (`512` -> 512 MiB).
    """
    value = str(text).strip().lower().replace(" ", "")

    if not value:
        raise ResourceLimitError("empty size value")

    try:
        for suffix, multiplier in _SIZE_UNITS:
            if value.endswith(suffix):
                number = value[: -len(suffix)]
                if not number:
                    raise ResourceLimitError(f"invalid size '{text}'")
                return int(float(number) * multiplier)
    except ValueError as exc:
        raise ResourceLimitError(f"invalid size '{text}'") from exc

    try:
        number = int(value)
    except ValueError as exc:
        raise ResourceLimitError(f"invalid size '{text}'") from exc

    if number <= 0:
        raise ResourceLimitError(f"size must be positive: '{text}'")

    return number * MB


@dataclass(frozen=True)
class ResourceLimits:
    memory_bytes: int
    threads: int
    mode: str  # auto | requested


@dataclass(frozen=True)
class ResourceRequest:
    """Parsed SET mdp_* command (what exactly to change)."""

    memory_bytes: int | None = None
    threads: int | None = None
    clear_memory: bool = False
    clear_threads: bool = False


@dataclass(frozen=True)
class ResourcePlan:
    total_memory_bytes: int
    total_cpus: int
    logical_cpus: int
    physical_cpus: int
    usable_logical_cpus: int
    usable_physical_cpus: int
    available_worker_memory_bytes: int
    available_worker_memory_source: str
    max_sessions: int
    max_sessions_per_user: int
    threads_per_session: int
    threads_source: str
    memory_per_session_bytes: int
    memory_source: str

    def limits_for(
        self,
        active_queries: int = 0,
        requested_memory_bytes: int | None = None,
        requested_threads: int | None = None,
    ) -> ResourceLimits:
        """Session limits; `active_queries` is kept for API compatibility.

        Memory is an upper limit, not a reservation, so the number of active
        queries does not change the per-session limit.
        """
        memory = self.memory_per_session_bytes
        threads = self.threads_per_session
        mode = "auto"

        if requested_memory_bytes is not None:
            memory = requested_memory_bytes
            mode = "requested"
        if requested_threads is not None:
            threads = requested_threads
            mode = "requested"

        return ResourceLimits(int(memory), int(threads), mode)

    def snapshot(self) -> dict:
        return {
            "total_memory_bytes": self.total_memory_bytes,
            "total_memory_human": format_bytes(self.total_memory_bytes),
            "total_cpus": self.total_cpus,
            "logical_cpus": self.logical_cpus,
            "physical_cpus": self.physical_cpus,
            "usable_logical_cpus": self.usable_logical_cpus,
            "usable_physical_cpus": self.usable_physical_cpus,
            "available_worker_memory_bytes": self.available_worker_memory_bytes,
            "available_worker_memory_human": format_bytes(
                self.available_worker_memory_bytes
            ),
            "available_worker_memory_source": self.available_worker_memory_source,
            "max_sessions": self.max_sessions,
            "max_sessions_per_user": self.max_sessions_per_user,
            "threads_per_session": self.threads_per_session,
            "threads_source": self.threads_source,
            "memory_per_session_bytes": self.memory_per_session_bytes,
            "memory_per_session_human": format_bytes(
                self.memory_per_session_bytes
            ),
            "memory_source": self.memory_source,
        }


def plan_resources(
    config,
    workers=None,
    total_memory: int | None = None,
    topology: CpuTopology | None = None,
) -> ResourcePlan:
    """Compute the automatic CPU and memory limits for one session."""
    memory = detect_total_memory() if total_memory is None else total_memory
    topology = topology or detect_cpu_topology()
    workers = workers or WorkersConfig()

    logical = max(1, int(topology.logical_cpus))
    physical = max(1, int(topology.physical_cpus))
    usable_logical = max(1, int(topology.usable_logical_cpus))
    usable_physical = max(1, int(topology.usable_physical_cpus))

    if workers.process_memory_mb > 0:
        available = int(workers.process_memory_mb) * MB
        available_source = "process"
    elif workers.cgroup_memory_mb > 0:
        available = int(workers.cgroup_memory_mb) * MB
        available_source = "cgroup"
    elif memory:
        available = int(memory * DEFAULT_MEMORY_HEADROOM)
        available_source = "host"
    else:
        available = 0
        available_source = "none"

    if config.threads_per_session > 0:
        threads = int(config.threads_per_session)
        threads_source = "manual"
    else:
        threads = auto_threads_for_physical(usable_physical)
        threads_source = "auto"

    if config.memory_per_session_mb > 0:
        session_memory = int(config.memory_per_session_mb) * MB
        memory_source = "manual"
    elif available > 0:
        session_memory = int(available * threads / usable_physical)
        session_memory = min(session_memory, available)
        memory_source = "auto"
    else:
        session_memory = 0
        memory_source = "none"

    return ResourcePlan(
        total_memory_bytes=int(memory or 0),
        total_cpus=logical,
        logical_cpus=logical,
        physical_cpus=physical,
        usable_logical_cpus=usable_logical,
        usable_physical_cpus=usable_physical,
        available_worker_memory_bytes=available,
        available_worker_memory_source=available_source,
        max_sessions=max(1, int(config.max_sessions)),
        max_sessions_per_user=max(0, int(config.max_sessions_per_user)),
        threads_per_session=int(threads),
        threads_source=threads_source,
        memory_per_session_bytes=int(session_memory),
        memory_source=memory_source,
    )


class ResourceManager:
    """Server resource plan, computed once at startup."""

    def __init__(
        self,
        sessions_config,
        workers_config=None,
        total_memory=None,
        topology=None,
    ):
        self.config = sessions_config
        self.plan = plan_resources(
            sessions_config,
            workers_config,
            total_memory=total_memory,
            topology=topology,
        )

    @property
    def max_sessions(self) -> int:
        return self.plan.max_sessions

    def limits_for(self, active_queries=0, requested_memory=None, requested_threads=None):
        return self.plan.limits_for(
            active_queries, requested_memory, requested_threads
        )

    def snapshot(self) -> dict:
        return self.plan.snapshot()


def parse_resource_setting(
    sql: str,
    *,
    expression=None,
) -> ResourceRequest | None:
    """
    Parse `SET mdp_memory_limit = '2GB'` / `SET mdp_threads = 4`.

    Returns None when this is not a resource command.
    """
    if expression is None:
        try:
            expression = sqlglot.parse_one(sql, read=MdtpDuckDB)
        except Exception:
            return None

    if not isinstance(expression, exp.Set):
        return None

    request = ResourceRequest()
    found = False

    for item in expression.args.get("expressions") or []:
        assignment = item.this

        if not isinstance(assignment, exp.EQ):
            continue
        if not isinstance(assignment.this, exp.Column):
            continue

        name = assignment.this.name.lower()
        raw = assignment.expression
        text = raw.this if isinstance(raw, exp.Literal) else str(raw)

        if name == RESOURCE_MEMORY_SETTING:
            found = True
            lowered = str(text).strip().lower()

            if lowered in ("auto", "default", "reset"):
                request = ResourceRequest(
                    memory_bytes=request.memory_bytes,
                    threads=request.threads,
                    clear_memory=True,
                    clear_threads=request.clear_threads,
                )
            else:
                request = ResourceRequest(
                    memory_bytes=parse_size(lowered),
                    threads=request.threads,
                    clear_memory=False,
                    clear_threads=request.clear_threads,
                )

        elif name == RESOURCE_THREADS_SETTING:
            found = True

            try:
                number = int(str(text).strip())
            except ValueError as exc:
                raise ResourceLimitError(
                    "mdp_threads must be an integer"
                ) from exc

            if number < 0:
                raise ResourceLimitError("mdp_threads must be >= 0")

            if number == 0:
                request = ResourceRequest(
                    memory_bytes=request.memory_bytes,
                    threads=request.threads,
                    clear_memory=request.clear_memory,
                    clear_threads=True,
                )
            else:
                request = ResourceRequest(
                    memory_bytes=request.memory_bytes,
                    threads=number,
                    clear_memory=request.clear_memory,
                    clear_threads=False,
                )

    return request if found else None
