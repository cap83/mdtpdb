"""Prometheus-compatible metrics for MDTPDB.

The exporter is deliberately small and dependency-free: counters and
histograms are stored in process memory, dynamic gauges are read from the
server when ``/metrics`` is scraped, and the text format is rendered here.

The parent process owns the HTTP endpoint. Query timings are measured around
the PG/Flight handlers, so they include the session process and result
transfer; detailed per-worker metrics can be added later.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import ssl
import sys
import threading
import time
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from mdtpdb import __version__

QUERY_BUCKETS = (
    0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0
)
INGEST_BUCKETS = (
    0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 120.0, 300.0
)


def _escape(value: object) -> str:
    return (
        str(value)
        .replace("\\", "\\\\")
        .replace("\n", "\\n")
        .replace('"', '\\"')
    )


def _labels(names: tuple[str, ...], values: tuple[object, ...]) -> str:
    if not names:
        return ""
    body = ",".join(
        f'{name}="{_escape(value)}"' for name, value in zip(names, values)
    )
    return "{" + body + "}"


class _CounterFamily:
    def __init__(self, name: str, help_text: str, labels: tuple[str, ...]) -> None:
        self.name = name
        self.help = help_text
        self.labels = labels
        self.values: dict[tuple[object, ...], float] = defaultdict(float)

    def inc(self, values: tuple[object, ...], amount: float = 1.0) -> None:
        self.values[tuple(values)] += amount

    def render(self) -> list[str]:
        lines = [f"# HELP {self.name} {self.help}", f"# TYPE {self.name} counter"]
        for values, value in sorted(self.values.items(), key=lambda item: str(item[0])):
            lines.append(f"{self.name}{_labels(self.labels, values)} {value:g}")
        return lines


class _HistogramFamily:
    def __init__(
        self,
        name: str,
        help_text: str,
        labels: tuple[str, ...],
        buckets: tuple[float, ...],
    ) -> None:
        self.name = name
        self.help = help_text
        self.labels = labels
        self.buckets = buckets
        # key -> [bucket counts..., sum, count]
        self.values: dict[tuple[object, ...], list[float]] = {}

    def observe(self, values: tuple[object, ...], value: float) -> None:
        key = tuple(values)
        entry = self.values.setdefault(
            key, [0.0] * len(self.buckets) + [0.0, 0.0]
        )
        for index, upper in enumerate(self.buckets):
            if value <= upper:
                entry[index] += 1
                break
        entry[-2] += value
        entry[-1] += 1

    def render(self) -> list[str]:
        lines = [f"# HELP {self.name} {self.help}", f"# TYPE {self.name} histogram"]
        for values, entry in sorted(self.values.items(), key=lambda item: str(item[0])):
            cumulative = 0.0
            for index, upper in enumerate(self.buckets):
                cumulative += entry[index]
                bucket_labels = self.labels + ("le",)
                bucket_values = tuple(values) + (str(upper),)
                lines.append(
                    f"{self.name}_bucket{_labels(bucket_labels, bucket_values)} "
                    f"{cumulative:g}"
                )
            bucket_labels = self.labels + ("le",)
            bucket_values = tuple(values) + ("+Inf",)
            lines.append(
                f"{self.name}_bucket{_labels(bucket_labels, bucket_values)} "
                f"{entry[-1]:g}"
            )
            lines.append(
                f"{self.name}_sum{_labels(self.labels, values)} {entry[-2]:g}"
            )
            lines.append(
                f"{self.name}_count{_labels(self.labels, values)} {entry[-1]:g}"
            )
        return lines


def _resident_memory_bytes() -> int:
    """Best-effort RSS for Linux/Windows/macOS without extra dependencies."""
    try:
        if sys.platform.startswith("linux"):
            with open("/proc/self/statm", "r", encoding="ascii") as fh:
                pages = int(fh.read().split()[1])
            return pages * os.sysconf("SC_PAGE_SIZE")
        if sys.platform == "win32":
            class _ProcessMemoryCounters(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.c_ulong),
                    ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            counters = _ProcessMemoryCounters()
            counters.cb = ctypes.sizeof(counters)
            process = ctypes.windll.kernel32.GetCurrentProcess()
            get_info = ctypes.windll.psapi.GetProcessMemoryInfo
            if get_info(process, ctypes.byref(counters), counters.cb):
                return int(counters.WorkingSetSize)
    except Exception:
        return 0
    return 0


class Metrics:
    """Thread-safe metric storage plus the server's dynamic gauges."""

    def __init__(self, server) -> None:
        self.server = server
        self._lock = threading.RLock()
        self._started_at = time.time()

        self._queries = _CounterFamily(
            "mdtpdb_queries_total",
            "Queries handled, by protocol and result.",
            ("protocol", "status"),
        )
        self._query_duration = _HistogramFamily(
            "mdtpdb_query_duration_seconds",
            "End-to-end query duration, by protocol.",
            ("protocol",),
            QUERY_BUCKETS,
        )
        self._errors = _CounterFamily(
            "mdtpdb_errors_total",
            "Query errors, by SQLSTATE class.",
            ("code_class",),
        )
        self._auth_failures = _CounterFamily(
            "mdtpdb_auth_failures_total",
            "Authentication failures.",
            ("reason",),
        )
        self._permission_denied = _CounterFamily(
            "mdtpdb_permission_denied_total",
            "Queries rejected by privilege checks.",
            (),
        )
        self._ingest = _CounterFamily(
            "mdtpdb_flight_ingest_total",
            "Arrow Flight do_put requests.",
            ("status",),
        )
        self._ingest_rows = _CounterFamily(
            "mdtpdb_flight_ingest_rows_total",
            "Rows loaded through Arrow Flight.",
            (),
        )
        self._ingest_bytes = _CounterFamily(
            "mdtpdb_flight_ingest_bytes_total",
            "Arrow data bytes loaded through Flight.",
            (),
        )
        self._ingest_duration = _HistogramFamily(
            "mdtpdb_flight_ingest_duration_seconds",
            "Arrow Flight ingestion duration.",
            (),
            INGEST_BUCKETS,
        )
        self._active = {"pg": 0, "flight": 0}

    # --- query instrumentation -------------------------------------------

    def query_started(self, protocol: str) -> None:
        with self._lock:
            self._active[protocol] = self._active.get(protocol, 0) + 1

    def query_finished(
        self,
        protocol: str,
        status: str,
        duration: float,
        code: str | None = None,
    ) -> None:
        with self._lock:
            self._active[protocol] = max(0, self._active.get(protocol, 0) - 1)
            code = (code or "").strip()
            if code == "57014":
                status = "canceled"
            self._queries.inc((protocol, status))
            self._query_duration.observe((protocol,), max(0.0, duration))
            if code:
                self._errors.inc((code[:2] if len(code) >= 2 else "XX",))
                if code == "42501":
                    self._permission_denied.inc(())

    def auth_failure(self, reason: str = "invalid") -> None:
        with self._lock:
            self._auth_failures.inc((reason,))

    # --- Flight ingestion ------------------------------------------------

    def ingest_finished(
        self,
        status: str,
        duration: float,
        rows: int = 0,
        bytes_: int = 0,
    ) -> None:
        with self._lock:
            self._ingest.inc((status,))
            self._ingest_duration.observe((), max(0.0, duration))
            self._ingest_rows.inc((), max(0, rows))
            self._ingest_bytes.inc((), max(0, bytes_))

    # --- rendering -------------------------------------------------------

    def _catalog_counts(self) -> dict[str, int]:
        counts = {"database": 0, "schema": 0, "table": 0, "view": 0}
        metadata = getattr(self.server, "metadata", None)
        if metadata is None:
            return counts

        for database in getattr(metadata, "databases", {}).values():
            counts["database"] += 1
            for schema in getattr(database, "schemas", {}).values():
                counts["schema"] += 1
                counts["table"] += len(getattr(schema, "tables", {}))
                counts["view"] += len(getattr(schema, "views", {}))
        return counts

    def _session_counts(self) -> dict[str, int]:
        counts = {"running": 0, "idle": 0, "suspended": 0}
        try:
            sessions, _ = self.server.sessions_snapshot()
        except Exception:
            return counts

        for session in sessions:
            state = str(session.get("state") or "unknown")
            counts[state] = counts.get(state, 0) + 1
        return counts

    def _disk_free_bytes(self) -> int:
        path = getattr(self.server.config, "default_db_path", ".")
        try:
            return int(shutil.disk_usage(path).free)
        except OSError:
            try:
                return int(shutil.disk_usage(".").free)
            except OSError:
                return 0

    def render(self) -> str:
        sessions = self._session_counts()
        catalog = self._catalog_counts()
        disk_free = self._disk_free_bytes()

        with self._lock:
            active = dict(self._active)
            query_lines = (
                self._queries.render()
                + self._query_duration.render()
                + self._errors.render()
                + self._auth_failures.render()
                + self._permission_denied.render()
                + self._ingest.render()
                + self._ingest_rows.render()
                + self._ingest_bytes.render()
                + self._ingest_duration.render()
            )

        stats = getattr(self.server, "stats", {})
        uptime = max(0.0, time.time() - stats.get("started_at", self._started_at))
        snapshot_version = getattr(
            getattr(self.server, "metadata_store", None), "version", 0
        )

        lines = [
            "# HELP mdtpdb_up Whether the exporter is running.",
            "# TYPE mdtpdb_up gauge",
            "mdtpdb_up 1",
            "# HELP mdtpdb_build_info Build information.",
            "# TYPE mdtpdb_build_info gauge",
            f'mdtpdb_build_info{{version="{_escape(__version__)}"}} 1',
            "# HELP mdtpdb_uptime_seconds Process uptime.",
            "# TYPE mdtpdb_uptime_seconds gauge",
            f"mdtpdb_uptime_seconds {uptime:.3f}",
            "# HELP mdtpdb_sessions Sessions by state.",
            "# TYPE mdtpdb_sessions gauge",
        ]
        for state in ("running", "idle", "suspended"):
            lines.append(
                f'mdtpdb_sessions{{state="{state}"}} {sessions.get(state, 0)}'
            )
        lines += [
            "# HELP mdtpdb_active_queries Queries currently executing.",
            "# TYPE mdtpdb_active_queries gauge",
        ]
        for protocol in ("pg", "flight"):
            lines.append(
                f'mdtpdb_active_queries{{protocol="{protocol}"}} '
                f"{active.get(protocol, 0)}"
            )
        lines += [
            "# HELP mdtpdb_catalog_objects Catalog objects by kind.",
            "# TYPE mdtpdb_catalog_objects gauge",
        ]
        for kind in ("database", "schema", "table", "view"):
            lines.append(
                f'mdtpdb_catalog_objects{{kind="{kind}"}} {catalog.get(kind, 0)}'
            )
        lines += [
            "# HELP mdtpdb_catalog_snapshot_version Current catalog snapshot.",
            "# TYPE mdtpdb_catalog_snapshot_version gauge",
            f"mdtpdb_catalog_snapshot_version {snapshot_version}",
            "# HELP mdtpdb_data_disk_free_bytes Free bytes on the data volume.",
            "# TYPE mdtpdb_data_disk_free_bytes gauge",
            f"mdtpdb_data_disk_free_bytes {disk_free}",
            "# HELP mdtpdb_process_cpu_seconds_total Process CPU time.",
            "# TYPE mdtpdb_process_cpu_seconds_total counter",
            f"mdtpdb_process_cpu_seconds_total {time.process_time():.3f}",
            "# HELP mdtpdb_process_resident_memory_bytes Resident set size.",
            "# TYPE mdtpdb_process_resident_memory_bytes gauge",
            f"mdtpdb_process_resident_memory_bytes {_resident_memory_bytes()}",
        ]
        lines.extend(query_lines)
        return "\n".join(lines) + "\n"


class MetricsServer:
    """Minimal HTTP server exposing ``/metrics`` and ``/healthz``."""

    def __init__(
        self,
        metrics: Metrics,
        host: str,
        port: int,
        token: str = "",
        cert_file: str | None = None,
        key_file: str | None = None,
    ) -> None:
        self.metrics = metrics
        self.token = token

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                expected = (
                    f"Bearer {self.server.metrics_token}"
                    if self.server.metrics_token
                    else None
                )
                if expected is not None:
                    if self.headers.get("Authorization") != expected:
                        self.send_response(401)
                        self.send_header("WWW-Authenticate", "Bearer")
                        self.end_headers()
                        return

                if self.path not in ("/metrics", "/healthz"):
                    self.send_response(404)
                    self.end_headers()
                    return

                if self.path == "/healthz":
                    body = b"ok\n"
                    content_type = "text/plain; charset=utf-8"
                else:
                    body = self.server.metrics.render().encode("utf-8")
                    content_type = "text/plain; version=0.0.4; charset=utf-8"

                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args) -> None:
                return

        self._httpd = ThreadingHTTPServer((host, port), Handler)
        self._httpd.metrics = metrics
        self._httpd.metrics_token = token
        self.scheme = "http"
        if cert_file and key_file:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert_file, key_file)
            self._httpd.socket = context.wrap_socket(
                self._httpd.socket,
                server_side=True,
            )
            self.scheme = "https"
        self.address = f"{host}:{self._httpd.server_address[1]}"
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            name="mdtpdb-metrics",
            daemon=True,
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        try:
            self._httpd.shutdown()
        finally:
            self._httpd.server_close()
        self._thread.join(timeout=5)
