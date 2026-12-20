# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""
Resource manager: how much memory and how many cores a session gets.

"Conditional division" model:

- all resources are split into `resource_shares` equal shares (5 by default);
- while the number of concurrently executing queries does not exceed the
  number of shares, each session gets one share;
- beyond that, artificial division is disabled: memory stays at the DuckDB
  default (80% of RAM), while cores are divided among all queries
  (`max(1, cpus // active_queries)`) so the total thread pool does not grow;
  actual distribution is left to the OS;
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

from mdtpdb.sql.dialect import MdtpDuckDB

MB = 1024 * 1024
MIN_SESSION_MEMORY = 64 * MB

# DuckDB uses ~80% of memory by default; we give the same in "os" mode.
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
    mode: str  # share | os | requested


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
    max_sessions: int
    max_sessions_per_user: int
    resource_shares: int
    memory_per_share_bytes: int
    threads_per_share: int
    default_memory_bytes: int
    default_threads: int

    def limits_for(
        self,
        active_queries: int,
        requested_memory_bytes: int | None = None,
        requested_threads: int | None = None,
    ) -> ResourceLimits:
        """Session limits given the number of concurrently running queries."""
        oversubscribed = active_queries > self.resource_shares

        memory = (
            self.default_memory_bytes
            if oversubscribed
            else self.memory_per_share_bytes
        )

        if oversubscribed:
            # Do not give every session all cores: the total thread pool must
            # not greatly exceed the core count, otherwise 8 sessions x 12
            # threads compete with themselves.
            threads = max(1, self.total_cpus // max(1, active_queries))
        else:
            threads = self.threads_per_share

        mode = "os" if oversubscribed else "share"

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
            "max_sessions": self.max_sessions,
            "max_sessions_per_user": self.max_sessions_per_user,
            "resource_shares": self.resource_shares,
            "memory_per_share_bytes": self.memory_per_share_bytes,
            "memory_per_share_human": format_bytes(
                self.memory_per_share_bytes
            ),
            "threads_per_share": self.threads_per_share,
            "default_memory_bytes": self.default_memory_bytes,
            "default_memory_human": format_bytes(self.default_memory_bytes),
            "default_threads": self.default_threads,
        }


def plan_resources(
    config,
    total_memory: int | None = None,
    total_cpus: int | None = None,
) -> ResourcePlan:
    """Compute resource shares (a naive equal split)."""
    memory = detect_total_memory() if total_memory is None else total_memory
    cpus = detect_cpu_count() if total_cpus is None else total_cpus

    shares = max(1, int(config.resource_shares))

    if config.memory_per_session_mb > 0:
        share_memory = int(config.memory_per_session_mb) * MB
    elif memory:
        share_memory = int(memory * config.memory_fraction / shares)
        share_memory = max(share_memory, MIN_SESSION_MEMORY)
        share_memory = min(share_memory, memory)
    else:
        share_memory = 0

    if config.threads_per_session > 0:
        share_threads = int(config.threads_per_session)
    else:
        share_threads = max(1, cpus // shares)

    default_memory = (
        int(memory * DEFAULT_MEMORY_HEADROOM) if memory else 0
    )

    return ResourcePlan(
        total_memory_bytes=int(memory or 0),
        total_cpus=int(cpus),
        max_sessions=max(1, int(config.max_sessions)),
        max_sessions_per_user=max(0, int(config.max_sessions_per_user)),
        resource_shares=shares,
        memory_per_share_bytes=share_memory,
        threads_per_share=share_threads,
        default_memory_bytes=default_memory,
        default_threads=int(cpus),
    )


class ResourceManager:
    """Server resource plan, computed once at startup."""

    def __init__(self, sessions_config, total_memory=None, total_cpus=None):
        self.config = sessions_config
        self.plan = plan_resources(sessions_config, total_memory, total_cpus)

    @property
    def max_sessions(self) -> int:
        return self.plan.max_sessions

    def limits_for(self, active_queries, requested_memory=None, requested_threads=None):
        return self.plan.limits_for(
            active_queries, requested_memory, requested_threads
        )

    def snapshot(self) -> dict:
        return self.plan.snapshot()


def parse_resource_setting(sql: str) -> ResourceRequest | None:
    """
    Parse `SET mdp_memory_limit = '2GB'` / `SET mdp_threads = 4`.

    Returns None when this is not a resource command.
    """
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
