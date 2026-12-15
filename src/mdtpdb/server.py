"""
MDTPDB server entry point.

The server listens on two ports:

- Postgres wire (`pg_port`) — user connections and queries;
- Arrow Flight (`flight_port`) — data loading, service calls and (in the
  future) exchange between nodes.

The metadata catalog lives in a separate DuckDB database (`metadata_db`) and
is the source of truth. User sessions are separate processes with their own
DuckDB; the parent process only accepts connections and hands out sessions.
"""

import argparse
import os
import shutil
import sys
import threading
from contextlib import contextmanager
import time
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from mdtpdb import __version__
from mdtpdb.catalog.duckdb_repository import DuckDBMetadataRepository
from mdtpdb.catalog.metadata import (
    DEFAULT_SCHEMA,
    DatabaseMetadata,
    Metadata,
    MetadataObject,
    MetadataVersion,
    SchemaMetadata,
    UserMetadata,
)
from mdtpdb.catalog.service import CatalogService
from mdtpdb.core.dml_queue import DmlJob, DmlQueue, DmlWal, parse_dml
from mdtpdb.core.session.reaper import SessionReaper, cleanup_session_storage
from mdtpdb.core.resources import (
    MIN_SESSION_MEMORY,
    ResourceLimitError,
    ResourceManager,
    ResourceRequest,
)
from mdtpdb.core.sessions_view import (
    execute_system_query,
    is_backup_query,
    referenced_system_tables,
)
from mdtpdb.core.host_metrics import HostMetricsSampler
from mdtpdb.core.system_views import (
    default_privilege_rows,
    partition_rows,
    privilege_rows,
    role_rows,
    storage_rows,
)
from mdtpdb.core.compaction_views import (
    error_rows as compaction_error_rows,
    file_rows as compaction_file_rows,
    run_rows as compaction_run_rows,
    status_row as compaction_status_row,
    table_rows as compaction_table_rows,
)
from mdtpdb.sql.rewrite import (
    PermissionChecker,
    RewriteError,
    SessionContext,
    TableResolver,
    rewrite_sql,
)
from mdtpdb.sql.dialect import MdtpDuckDB
from sqlglot import exp
from mdtpdb.storage.s3 import configure_duckdb_s3
from mdtpdb.storage.compaction import CompactionWorker
from mdtpdb.catalog.template import (
    CATALOG_SCHEMA_VERSION,
    ensure_meta_table,
    prepare_catalog,
    read_schema_version,
)
from mdtpdb.core.auth import hash_password, verify_password
from mdtpdb.core.backup import backup_manifest_table, build_backup_manifest
from mdtpdb.core.config import DEFAULT_CONFIG_PATH, ServerConfig
from mdtpdb.core.errors import StartupError
from mdtpdb.metadata_service import MetadataServiceProcess
from mdtpdb.core.logger import log
from mdtpdb.core.metrics import Metrics, MetricsServer
from mdtpdb.core.paths import ensure_writable_dir
from mdtpdb.protocols.flight_server import MdtpFlightServer
from mdtpdb.protocols.pg_server import MdtpPostgresServer


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="mdtpdb server")

    parser.add_argument(
        "--config",
        default=os.environ.get("MDTPDB_CONFIG", DEFAULT_CONFIG_PATH),
        help=(
            "Path to the YAML server config "
            "(env: MDTPDB_CONFIG, default: %(default)s)"
        ),
    )

    return parser.parse_args(argv)


class MdtpServer:

    def __init__(self, config: ServerConfig) -> None:
        self.config = config

        self.metadata_store = MetadataVersion()
        self.metadata_service = None
        self._lock = threading.RLock()
        self._pg_connections: dict[tuple[str, int], object] = {}
        self._pg_connections_lock = threading.Lock()
        self._auth_open_warned = False

        self.resource_manager = ResourceManager(config.sessions)
        self.host_metrics = HostMetricsSampler()
        resources = self.resource_manager.snapshot()
        log.info(
            "resources: %d CPU, %s RAM, max sessions=%d, shares=%d "
            "(%s / %d thread(s) each)",
            resources["total_cpus"],
            resources["total_memory_human"],
            resources["max_sessions"],
            resources["resource_shares"],
            resources["memory_per_share_human"],
            resources["threads_per_share"],
        )

        metadata_path = Path(config.metadata_db)
        ensure_writable_dir(
            metadata_path.parent or Path("."),
            "metadata database directory",
        )

        # Starting from scratch: an empty catalog is copied from the template.
        if prepare_catalog(config.metadata_db, config.metadata_template):
            log.info(
                "catalog: created '%s' from template '%s'",
                config.metadata_db,
                config.metadata_template,
            )
        elif not metadata_path.exists():
            log.warning(
                "catalog: template '%s' not found, creating empty catalog at '%s'",
                config.metadata_template,
                config.metadata_db,
            )

        try:
            self.conn = duckdb.connect(config.metadata_db)
        except Exception as e:
            raise StartupError(
                f"Cannot open metadata database '{config.metadata_db}': {e}"
            ) from e

        if config.s3.enabled:
            try:
                configure_duckdb_s3(self.conn, config.s3, install=True)
            except Exception as e:
                raise StartupError(f"Cannot configure S3 access: {e}") from e

        # First run (or a new field in the dataclass): bring the catalog
        # schema up to date non-destructively, without touching the data.
        created, altered = DuckDBMetadataRepository.ensure_catalog_db(self.conn)
        ensure_meta_table(self.conn)
        if created:
            log.info("catalog: created tables %s", ", ".join(created))
        if altered:
            log.info("catalog: added columns %s", ", ".join(altered))

        version = read_schema_version(self.conn)
        if version > CATALOG_SCHEMA_VERSION:
            raise StartupError(
                f"Catalog schema version {version} is newer than supported "
                f"{CATALOG_SCHEMA_VERSION}: upgrade mdtpdb"
            )

        self.repository = DuckDBMetadataRepository(self.conn)
        self.load_metadata()
        try:
            self.metadata_service = MetadataServiceProcess()
        except Exception as exc:
            self.conn.close()
            raise StartupError(
                f"Cannot start metadata service: {exc}"
            ) from exc
        self.bootstrap_from_env()
        self.refresh_metadata()

        self.catalog = CatalogService(
            self.repository,
            self.publish_metadata,
            default_database=config.default_db_name,
            default_schema=DEFAULT_SCHEMA,
        )

        self.compaction = CompactionWorker(
            self.catalog,
            self.snapshot,
            config.compaction,
            dml_pending=lambda: self._dml_queue_pending(),
        )
        dml_config = self.config.dml
        raw_queue_limit = os.environ.get(
            "MDTPDB_DML_QUEUE_SIZE", str(dml_config.queue_size)
        )
        try:
            queue_limit = max(1, int(raw_queue_limit))
        except ValueError:
            queue_limit = dml_config.queue_size
        raw_group_fsync = os.environ.get(
            "MDTPDB_DML_GROUP_FSYNC",
            "1" if dml_config.group_fsync else "0",
        )
        group_fsync = raw_group_fsync.strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )
        try:
            group_fsync_window_ms = max(
                0.0,
                float(
                    os.environ.get(
                        "MDTPDB_DML_GROUP_FSYNC_WINDOW_MS",
                        str(dml_config.group_fsync_window_ms),
                    )
                ),
            )
        except ValueError:
            group_fsync_window_ms = dml_config.group_fsync_window_ms
        try:
            group_fsync_max_records = max(
                1,
                int(
                    os.environ.get(
                        "MDTPDB_DML_GROUP_FSYNC_MAX_RECORDS",
                        str(dml_config.group_fsync_max_records),
                    )
                ),
            )
        except ValueError:
            group_fsync_max_records = dml_config.group_fsync_max_records
        try:
            group_fsync_max_bytes = max(
                1,
                int(
                    os.environ.get(
                        "MDTPDB_DML_GROUP_FSYNC_MAX_BYTES",
                        str(dml_config.group_fsync_max_bytes),
                    )
                ),
            )
        except ValueError:
            group_fsync_max_bytes = dml_config.group_fsync_max_bytes
        wal_path = Path(self.config.metadata_db).parent / "dml.wal"
        self.dml_wal = DmlWal(
            wal_path,
            group_fsync=group_fsync,
            group_fsync_window_ms=group_fsync_window_ms,
            group_fsync_max_records=group_fsync_max_records,
            group_fsync_max_bytes=group_fsync_max_bytes,
        )
        raw_batch_limit = os.environ.get(
            "MDTPDB_DML_INSERT_BATCH_JOBS",
            str(dml_config.insert_batch_jobs),
        )
        try:
            batch_limit = max(1, int(raw_batch_limit))
        except ValueError:
            batch_limit = dml_config.insert_batch_jobs
        raw_batch_wait = os.environ.get(
            "MDTPDB_DML_INSERT_BATCH_WAIT_MS",
            str(dml_config.insert_batch_wait_ms),
        )
        try:
            batch_wait_ms = max(0.0, float(raw_batch_wait))
        except ValueError:
            batch_wait_ms = dml_config.insert_batch_wait_ms
        raw_workers = os.environ.get(
            "MDTPDB_DML_MAX_PARALLEL_WORKERS",
            str(dml_config.max_parallel_workers),
        )
        try:
            max_parallel_workers = max(1, int(raw_workers))
        except ValueError:
            max_parallel_workers = dml_config.max_parallel_workers
        self.dml_queue = DmlQueue(
            self._execute_dml_job,
            batch_execute=self._execute_insert_batch,
            insert_batch_max=batch_limit,
            insert_batch_wait_ms=batch_wait_ms,
            wal=self.dml_wal,
            maxsize=queue_limit,
            max_parallel_workers=max_parallel_workers,
        )
        self.dml_queue.start()
        recovered = self.dml_queue.recover(self._recover_dml_spec)
        if recovered:
            log.info("dml: recovered %d queued job(s) from WAL", recovered)

        self.sessions_dir = Path(config.sessions.storage_dir)
        ensure_writable_dir(self.sessions_dir, "sessions directory")
        removed = cleanup_session_storage(self.sessions_dir)
        if removed:
            log.info("sessions: removed %d stale session dir(s)", removed)

        try:
            self.flight_server = MdtpFlightServer(self, config.flight_location)
        except (OSError, RuntimeError) as e:
            raise StartupError(
                f"Cannot start flight server on {config.flight_location}: {e}"
            ) from e

        try:
            self.pg_server = MdtpPostgresServer(self, config.host, config.pg_port)
        except Exception as e:
            raise StartupError(
                f"Cannot start postgres wire server on "
                f"{config.host}:{config.pg_port}: {e}"
            ) from e

        self._flight_thread = threading.Thread(
            target=self._serve_flight,
            name="mdtpdb-flight",
            daemon=True,
        )
        self._stopped = threading.Event()

        self._stats_lock = threading.Lock()
        self.stats = {"queries": 0, "errors": 0, "started_at": time.time()}

        self.metrics = Metrics(self)
        self.metrics_server = None
        if config.metrics.enabled:
            try:
                self.metrics_server = MetricsServer(
                    self.metrics,
                    config.metrics.host,
                    config.metrics.port,
                    token=config.metrics.token,
                    cert_file=config.tls.cert_file if config.tls.enabled else None,
                    key_file=config.tls.key_file if config.tls.enabled else None,
                )
                self.metrics_server.start()
            except OSError as e:
                raise StartupError(
                    f"Cannot start metrics server on "
                    f"{config.metrics.host}:{config.metrics.port}: {e}"
                ) from e
            log.info("metrics: listening on %s", self.metrics_server.address)

    # --- properties -------------------------------------------------------

    @property
    def flight_client_location(self) -> str:
        """Address that the PG frontend uses to reach its own Flight server."""
        scheme = "grpc+tls" if self.config.tls.enabled else "grpc"
        return f"{scheme}://127.0.0.1:{self.config.flight_port}"

    @property
    def flight_tls_root_certs(self) -> bytes | None:
        if not self.config.tls.enabled:
            return None
        path = self.config.tls.ca_file or self.config.tls.cert_file
        return Path(path).read_bytes()

    # --- metadata ---------------------------------------------------------

    def load_metadata(self) -> None:
        self.metadata = self.repository.load()

    def publish_metadata(self) -> None:
        """Publish the current in-memory snapshot without reloading it."""
        with self._lock:
            version = self.metadata_store.bump()
            if self.metadata_service is not None:
                self.metadata_service.publish(self.metadata, version)

        log.info(
            "catalog: %d database(s), snapshot version %d",
            len(self.metadata.databases),
            version,
        )

    def refresh_metadata(self) -> None:
        """Explicit/startup reload and republish; never used by normal DDL."""
        with self._metadata_write_lock():
            self.metadata = self.repository.load()
            version = self.metadata_store.bump()
            if self.metadata_service is not None:
                self.metadata_service.publish(self.metadata, version)

        log.info(
            "catalog: reloaded %d database(s), snapshot version %d",
            len(self.metadata.databases),
            version,
        )

    def users_configured(self) -> bool:
        with self._lock:
            return bool(self.metadata.users) if self.metadata else False

    def _dml_queue_pending(self) -> bool:
        queue = getattr(self, "dml_queue", None)
        return bool(queue is not None and queue.has_pending())

    def is_superuser(self, user: str | None) -> bool:
        if not user or not self.metadata:
            return False

        with self._lock:
            return any(
                candidate.is_superuser
                and candidate.name.lower() == user.lower()
                for candidate in self.metadata.users
            )

    @contextmanager
    def _metadata_write_lock(self):
        """All metadata writers take catalog lock first, then server lock."""
        catalog = getattr(self, "catalog", None)
        catalog_lock = getattr(catalog, "_lock", None)
        if catalog_lock is None:
            with self._lock:
                yield
        else:
            with catalog_lock:
                with self._lock:
                    yield

    def create_user(
        self,
        name: str,
        password: str,
        is_superuser: bool = False,
        update: bool = False,
    ) -> dict:
        """Create (or update) a catalog user with a PBKDF2 password hash."""
        name = (name or "").strip()
        if not name or len(name) > 64:
            raise ValueError("user name must be 1..64 characters")
        if not all(ch.isalnum() or ch in "_.-" for ch in name):
            raise ValueError(
                "user name may contain letters, digits, '_', '.' and '-'"
            )
        if len(password or "") < 8:
            raise ValueError("password must be at least 8 characters")

        with self._metadata_write_lock():
            catalog = MetadataObject.catalog
            if catalog is None:
                raise RuntimeError("catalog is not initialized")

            existing = next(
                (
                    user
                    for user in catalog.get_all(UserMetadata)
                    if user.name == name
                ),
                None,
            )
            if existing is not None and not update:
                raise ValueError(
                    f"user '{name}' already exists; use update=True"
                )

            if existing is None:
                existing = UserMetadata(
                    name=name,
                    password_hash=hash_password(password),
                    is_superuser=bool(is_superuser),
                    must_change_password=True,
                )
                created = True
                updated = False
            else:
                existing.password_hash = hash_password(password)
                existing.is_superuser = bool(is_superuser)
                existing.must_change_password = True
                created = False
                updated = True

            self.repository.save_changes()
            self.metadata.users = catalog.get_all(UserMetadata)
            self.publish_metadata()

        log.info(
            "catalog: %s user '%s' (superuser=%s)",
            "created" if created else "updated",
            name,
            bool(is_superuser),
        )
        return {
            "user": name,
            "created": created,
            "updated": updated,
            "superuser": bool(is_superuser),
            "must_change_password": True,
        }

    def user_must_change_password(self, user: str | None) -> bool:
        if not user:
            return False
        with self._lock:
            return any(
                candidate.name == user and candidate.must_change_password
                for candidate in (self.metadata.users if self.metadata else [])
            )

    def change_password(
        self,
        target: str,
        new_password: str,
        requester: str | None,
    ) -> dict:
        """Change a password; a regular user may change only their own."""
        if not new_password or len(new_password) < 8:
            raise ValueError("password must be at least 8 characters")
        target = (target or "").strip()
        if not target:
            raise ValueError("user name is required")

        with self._metadata_write_lock():
            catalog = MetadataObject.catalog
            if catalog is None:
                raise RuntimeError("catalog is not initialized")
            user = next(
                (
                    candidate
                    for candidate in catalog.get_all(UserMetadata)
                    if candidate.name == target
                ),
                None,
            )
            if user is None:
                raise LookupError(f"user '{target}' does not exist")
            if not self.is_superuser(requester):
                if not requester or requester.lower() != target.lower():
                    raise RewriteError(
                        "permission denied to change another user's password",
                        "42501",
                    )

            user.password_hash = hash_password(new_password)
            user.must_change_password = False
            self.repository.save_changes()
            self.publish_metadata()

        log.info("catalog: changed password for user '%s'", target)
        return {
            "user": target,
            "password_changed": True,
            "must_change_password": False,
        }

    def authenticate(self, user: str, password: str) -> bool:
        """
        Check login/password against the user catalog.

        While the catalog has no users, login is open: otherwise a fresh
        server could not be connected to at all. Once a user is
        created (for example via MDTPDB_USER), password verification turns on.
        """
        with self._lock:
            # Use the published snapshot, not the global catalog that is
            # temporarily reset by repository.load(). This avoids a transient
            # authentication failure while GRANT/CREATE USER is refreshing.
            users = list(self.metadata.users) if self.metadata else []
            if not users:
                if not self._auth_open_warned:
                    log.warning(
                        "catalog: no users configured — authentication is open; "
                        "set MDTPDB_USER/MDTPDB_PASSWORD to enable passwords"
                    )
                    self._auth_open_warned = True
                return True

            for candidate in users:
                if candidate.name != user:
                    continue
                if candidate.password_hash is None:
                    return True
                return verify_password(password or "", candidate.password_hash)

        return False

    # --- state and health ------------------------------------------------

    def snapshot(self):
        """Current catalog snapshot (read by the PG catalog and health)."""
        return self.metadata

    def record_query(self) -> None:
        with self._stats_lock:
            self.stats["queries"] += 1

    def record_error(self) -> None:
        with self._stats_lock:
            self.stats["errors"] += 1

    def health(self) -> dict:
        with self._stats_lock:
            started_at = self.stats["started_at"]
            queries = self.stats["queries"]
            errors = self.stats["errors"]

        sessions = (
            len(self.flight_server.workers)
            if getattr(self, "flight_server", None) is not None
            else 0
        )

        compaction = (
            self.compaction.stats_snapshot()
            if getattr(self, "compaction", None) is not None
            else {}
        )

        return {
            "status": "ok",
            "version": __version__,
            "uptime_seconds": round(time.time() - started_at, 3),
            "sessions": sessions,
            "catalog_snapshot": self.metadata_store.version,
            "databases": len(self.metadata.databases) if self.metadata else 0,
            "queries": queries,
            "errors": errors,
            "compaction": compaction,
            "resources": self.resources_snapshot(),
        }

    def metadata_lock_snapshot(self) -> dict:
        catalog = getattr(self, "catalog", None)
        snapshot = getattr(catalog, "lock_snapshot", None)
        if snapshot is None:
            return {"owner": None, "waiters": []}
        return snapshot()

    def sessions_snapshot(self, user: str | None = None):
        """
        Snapshot of sessions and their I/O metrics.

        A regular user sees only their own sessions, a superuser sees all.
        """
        flight_server = getattr(self, "flight_server", None)
        if flight_server is None:
            return [], []

        with flight_server.lock:
            workers = list(flight_server.workers.values())

        sessions = []
        metrics = []
        lock = self.metadata_lock_snapshot()
        owner = lock.get("owner") or {}
        waiters = lock.get("waiters") or []
        owner_session = owner.get("session_id")
        owner_name = owner.get("session_id") or owner.get("user")

        def wait_matches(status) -> bool:
            session_id = status.get("session_id")
            user_name = status.get("user_name")
            for waiter in waiters:
                waiter_session = waiter.get("session_id")
                if waiter_session and session_id:
                    if waiter_session == session_id:
                        return True
                elif (
                    not waiter_session
                    and user_name
                    and (waiter.get("user") or "").lower() == user_name.lower()
                ):
                    return True
            return False

        for worker in workers:
            status = worker.status()

            if user and not self.is_superuser(user):
                if (status["user_name"] or "").lower() != user.lower():
                    continue

            sessions.append(
                {
                    "session_id": status["session_id"],
                    "user_name": status["user_name"],
                    "database_name": status["database_name"],
                    "schema_name": status["schema_name"],
                    "client": status["client"],
                    "started_at": status["started_at"],
                    "state": status["state"],
                    "current_query": status["current_query"],
                    "last_query": status["last_query"],
                    "queries": status["queries"],
                    "memory_limit_bytes": status["memory_limit_bytes"],
                    "threads": status["threads"],
                    "resource_mode": status["resource_mode"],
                    "requested_memory_bytes": status["requested_memory_bytes"],
                    "requested_threads": status["requested_threads"],
                    "current_query_started_at": status["current_query_started_at"],
                    "progress_percent": status.get("progress_percent"),
                    "pid": status.get("pid"),
                    "cpu_seconds": status.get("cpu_seconds"),
                    "memory_bytes": status.get("memory_bytes"),
                    "query_read_bytes": status.get("query_read_bytes"),
                    "query_write_bytes": status.get("query_write_bytes"),
                    "query_read_ops": status.get("query_read_ops"),
                    "query_write_ops": status.get("query_write_ops"),
                    "locked_by": owner_name,
                    "blocked_by": owner_name if wait_matches(status) else None,
                    "lock_state": (
                        "holding"
                        if owner_session
                        and owner_session == status["session_id"]
                        else "waiting"
                        if wait_matches(status)
                        else None
                    ),
                }
            )
            metrics.append(
                {"session_id": status["session_id"], **status["io"]}
            )

        return sessions, metrics

    def active_queries_snapshot(self, user: str | None = None) -> list[dict]:
        """Rows for mdp.active_queries (running queries only)."""
        sessions, _ = self.sessions_snapshot(user)
        now = time.time()
        rows = []
        for session in sessions:
            if session.get("state") != "running":
                continue
            started = session.get("current_query_started_at")
            duration = (
                max(0.0, now - started.timestamp())
                if hasattr(started, "timestamp")
                else None
            )
            cpu_seconds = session.get("cpu_seconds")
            cpu_percent = (
                (100.0 * cpu_seconds / duration)
                if cpu_seconds is not None and duration and duration > 0
                else None
            )
            rows.append(
                {
                    "session_id": session["session_id"],
                    "user_name": session.get("user_name"),
                    "database_name": session.get("database_name"),
                    "schema_name": session.get("schema_name"),
                    "client": session.get("client"),
                    "query": session.get("current_query"),
                    "started_at": started,
                    "duration_seconds": duration,
                    "progress_percent": session.get("progress_percent"),
                    "cpu_seconds": cpu_seconds,
                    "cpu_percent": cpu_percent,
                    "memory_bytes": session.get("memory_bytes"),
                    "read_bytes": session.get("query_read_bytes"),
                    "write_bytes": session.get("query_write_bytes"),
                    "read_ops": session.get("query_read_ops"),
                    "write_ops": session.get("query_write_ops"),
                    "threads": session.get("threads"),
                    "memory_limit_bytes": session.get("memory_limit_bytes"),
                    "pid": session.get("pid"),
                    "state": session.get("state"),
                    "locked_by": session.get("locked_by"),
                    "blocked_by": session.get("blocked_by"),
                    "lock_state": session.get("lock_state"),
                }
            )
        return rows

    def system_metrics_snapshot(self) -> dict:
        resources = self.resources_snapshot()
        return self.host_metrics.sample(
            resources.get("active_sessions", 0),
            resources.get("active_queries", 0),
        )

    def resources_snapshot(self) -> dict:
        """Resource plan plus current load (for mdp.resources and health)."""
        snapshot = dict(self.resource_manager.snapshot())

        flight_server = getattr(self, "flight_server", None)
        active_sessions = 0
        active_queries = 0

        if flight_server is not None:
            with flight_server.lock:
                workers = list(flight_server.workers.values())

            active_sessions = len(workers)
            active_queries = sum(
                1 for worker in workers if worker.status()["state"] == "running"
            )

        snapshot["active_sessions"] = active_sessions
        snapshot["active_queries"] = active_queries
        return snapshot

    def assign_session_resources(self, worker) -> dict:
        """Assign limits before a query (share / OS / user request)."""
        flight_server = getattr(self, "flight_server", None)
        if flight_server is None:
            return {}

        with flight_server.lock:
            workers = list(flight_server.workers.values())

        active = 1
        for other in workers:
            if other is worker:
                continue
            if other.status()["state"] == "running":
                active += 1

        limits = self.resource_manager.limits_for(
            active,
            worker.session.requested_memory_bytes,
            worker.session.requested_threads,
        )

        worker.set_effective_resources(
            limits.memory_bytes,
            limits.threads,
            limits.mode,
        )

        return {
            "memory_limit_bytes": limits.memory_bytes,
            "threads": limits.threads,
            "resource_mode": limits.mode,
            "active_queries": active,
        }

    def apply_session_resources(
        self,
        session_id: str,
        user: str | None,
        request: ResourceRequest,
    ) -> dict:
        """Give a session more resources (RESOURCE privilege or superuser)."""
        flight_server = getattr(self, "flight_server", None)
        worker = None

        if flight_server is not None:
            with flight_server.lock:
                worker = flight_server.workers.get(session_id)

        if worker is None:
            raise RuntimeError("session not found")

        database_name = worker.session.current_db or self.config.default_db_name
        metadata = Metadata.get()
        database = metadata.get_database(database_name)

        if database is None:
            raise RewriteError(f"database '{database_name}' not found", "3D000")

        # Permission to request resources is CONNECT on the database (or ALL/superuser).
        checker = PermissionChecker(metadata, user)
        checker.check(("CONNECT",), database)

        plan = self.resource_manager.plan

        if request.memory_bytes is not None:
            if request.memory_bytes < MIN_SESSION_MEMORY:
                raise ResourceLimitError(
                    f"memory must be at least "
                    f"{MIN_SESSION_MEMORY // (1024 * 1024)} MiB"
                )
            if (
                plan.total_memory_bytes
                and request.memory_bytes > plan.total_memory_bytes
            ):
                raise ResourceLimitError(
                    "memory request exceeds total server memory"
                )

        if request.threads is not None:
            if not 1 <= request.threads <= plan.total_cpus:
                raise ResourceLimitError(
                    f"threads must be in 1..{plan.total_cpus}"
                )

        worker.set_requested_resources(
            request.memory_bytes,
            request.threads,
            clear_memory=request.clear_memory,
            clear_threads=request.clear_threads,
        )

        self.assign_session_resources(worker)
        status = worker.status()

        return {
            "memory_limit_bytes": status["memory_limit_bytes"],
            "threads": status["threads"],
            "resource_mode": status["resource_mode"],
            "requested_memory_bytes": status["requested_memory_bytes"],
            "requested_threads": status["requested_threads"],
        }

    def export_session_parquet(
        self,
        session_id: str,
        select_sql: str,
        temp_path: str,
        final_path: str,
    ) -> tuple[int, list[dict]]:
        """Run COPY ... TO parquet inside a session process."""
        flight_server = getattr(self, "flight_server", None)
        worker = None

        if flight_server is not None:
            with flight_server.lock:
                worker = flight_server.workers.get(session_id)

        if worker is None:
            raise RuntimeError("session not found")

        return worker.export_parquet(select_sql, temp_path, final_path)

    def register_pg_connection(self, ip: str, port: int, connection) -> None:
        with self._pg_connections_lock:
            self._pg_connections[(str(ip), int(port))] = connection

    def unregister_pg_connection(self, ip: str, port: int) -> None:
        with self._pg_connections_lock:
            self._pg_connections.pop((str(ip), int(port)), None)

    def cancel_pg_connection(self, ip: str, port: int) -> bool:
        """Cancel the active query of a PG connection by its internal peer."""
        with self._pg_connections_lock:
            connection = self._pg_connections.get((str(ip), int(port)))
        if connection is None:
            return False
        session_id = getattr(connection, "_session_id", None)
        if not session_id:
            return False
        try:
            self.cancel_query(session_id, getattr(connection, "user", None))
            return True
        except Exception:
            log.exception("pg: cancel by peer failed")
            return False

    def cancel_query(
        self,
        session_id: str,
        requester: str | None = None,
        notify: bool = True,
    ) -> dict:
        """Cancel the query running in a session (own query or superuser)."""
        flight_server = getattr(self, "flight_server", None)
        worker = None

        if flight_server is not None:
            with flight_server.lock:
                worker = flight_server.workers.get(session_id)

        if worker is None:
            raise LookupError(f"session '{session_id}' not found")

        if self.users_configured():
            if not requester:
                raise RewriteError(
                    "permission denied to cancel this query", "42501"
                )
            if not self.is_superuser(requester):
                if (worker.session.user or "").lower() != requester.lower():
                    raise RewriteError(
                        "permission denied to cancel this query", "42501"
                    )

        status = worker.status()
        if status["state"] != "running":
            return {
                "session_id": session_id,
                "user_name": worker.session.user,
                "cancelled": False,
                "reason": "session is idle",
            }

        worker.cancel(notify=notify)

        return {
            "session_id": session_id,
            "user_name": worker.session.user,
            "cancelled": True,
        }

    def kill_session(
        self,
        session_id: str,
        requester: str | None = None,
        caller_session_id: str | None = None,
    ) -> dict:
        """Forcibly terminate a session and its DuckDB child.

        The catalog and other sessions are untouched. Killing the session that
        is executing this command is refused: its response could not be
        delivered and the connection would be torn down mid-command.
        """
        if caller_session_id and caller_session_id == session_id:
            raise RewriteError("cannot kill the current session", "55000")

        flight_server = getattr(self, "flight_server", None)
        worker = None
        if flight_server is not None:
            with flight_server.lock:
                worker = flight_server.workers.get(session_id)

        if worker is None:
            raise LookupError(f"session '{session_id}' not found")

        if self.users_configured():
            if not requester:
                raise RewriteError(
                    "permission denied to kill this session", "42501"
                )
            if not self.is_superuser(requester):
                if (worker.session.user or "").lower() != requester.lower():
                    raise RewriteError(
                        "permission denied to kill this session", "42501"
                    )

        if flight_server is not None:
            with flight_server.lock:
                flight_server.workers.pop(session_id, None)
                flight_server.session_tokens.pop(session_id, None)

        worker.close()
        return {
            "session_id": session_id,
            "user_name": worker.session.user,
            "killed": True,
        }

    def backup_manifest_rows(self) -> list[dict]:
        with self._lock:
            metadata = self.metadata
            version = self.metadata_store.version

        return build_backup_manifest(
            self.config.metadata_db,
            metadata,
            version,
        )

    def backup_manifest(self):
        """Files needed for a file-level backup of the catalog and tables."""
        return backup_manifest_table(self.backup_manifest_rows())

    def backup_metadata(self, path: str, user: str | None = None) -> dict:
        """Create a standalone metadata-only DuckDB catalog backup.

        The catalog is copied while holding the catalog lock, so users,
        roles, grants and table metadata are consistent. Parquet data and
        external objects are not included.
        """
        if self.users_configured() and not self.is_superuser(user):
            raise PermissionError("backup_metadata requires a superuser")

        target = str(path or "").strip()
        if not target:
            raise ValueError("backup_metadata: 'path' is required")

        result = self.catalog.backup_metadata(
            target,
            metadata_db=self.config.metadata_db,
        )
        result["snapshot_version"] = self.metadata_store.version
        return result

    def system_query(self, sql: str, user: str | None = None):
        """Query against the mdp.* system tables."""
        backup_rows = []
        if is_backup_query(sql):
            if not self.is_superuser(user):
                raise RewriteError(
                    "backup manifest requires superuser", "42501"
                )
            backup_rows = self.backup_manifest_rows()

        referenced = referenced_system_tables(sql)
        privileged = referenced & {
            "database_sizes",
            "table_sizes",
            "system_metrics",
            "privileges",
            "default_privileges",
            "roles",
            "compaction_status",
            "compaction_tables",
            "compaction_runs",
            "compaction_errors",
            "compaction_files",
            "dml_queue",
            "table_partitions",
        }
        if privileged and not self.is_superuser(user):
            raise RewriteError(
                "system storage and privilege views require superuser", "42501"
            )

        sessions, metrics = self.sessions_snapshot(user)
        active_rows = (
            self.active_queries_snapshot(user)
            if "active_queries" in referenced
            else []
        )
        storage_database_rows = []
        storage_table_rows = []
        if referenced & {"database_sizes", "table_sizes"}:
            storage_database_rows, storage_table_rows = storage_rows(
                self.metadata, self.metadata_store.version
            )
        compaction_status_rows = (
            [compaction_status_row(self.compaction)]
            if "compaction_status" in referenced and self.compaction
            else []
        )
        compaction_tables_data = (
            compaction_table_rows(self.metadata, self.compaction)
            if "compaction_tables" in referenced and self.compaction
            else []
        )
        compaction_runs_data = (
            compaction_run_rows(self.compaction)
            if "compaction_runs" in referenced and self.compaction
            else []
        )
        compaction_errors_data = (
            compaction_error_rows(self.compaction)
            if "compaction_errors" in referenced and self.compaction
            else []
        )
        compaction_files_data = (
            compaction_file_rows(self.metadata, self.compaction)
            if "compaction_files" in referenced and self.compaction
            else []
        )
        dml_queue_data = (
            self.dml_queue.snapshot()
            if "dml_queue" in referenced and getattr(self, "dml_queue", None)
            else []
        )
        table_partition_data = (
            partition_rows(self.metadata)
            if "table_partitions" in referenced
            else []
        )
        return execute_system_query(
            sql,
            sessions,
            metrics,
            [self.resources_snapshot()],
            backup_rows,
            active_query_rows=active_rows,
            database_size_rows=storage_database_rows,
            table_size_rows=storage_table_rows,
            system_metric_rows=[self.system_metrics_snapshot()]
            if "system_metrics" in referenced
            else [],
            privilege_rows=(
                privilege_rows(self.metadata) if "privileges" in referenced else []
            ),
            default_privilege_rows=(
                default_privilege_rows(self.metadata)
                if "default_privileges" in referenced
                else []
            ),
            role_rows=(
                role_rows(self.metadata) if "roles" in referenced else []
            ),
            compaction_status_rows=compaction_status_rows,
            compaction_table_rows=compaction_tables_data,
            compaction_run_rows=compaction_runs_data,
            compaction_error_rows=compaction_errors_data,
            compaction_file_rows=compaction_files_data,
            dml_queue_rows=dml_queue_data,
            table_partition_rows=table_partition_data,
        )

    def _recover_dml_spec(self, record: dict):
        spec = parse_dml(
            record["sql"],
            self.metadata,
            record.get("user"),
            record.get("database"),
        )
        if spec is None:
            raise RuntimeError("recovered DML target is no longer available")
        return spec

    def reset_dml_wal(self, user: str | None = None) -> dict:
        """Superuser-only emergency reset of the DML queue/WAL."""
        if not self.is_superuser(user):
            raise PermissionError("DML WAL reset requires superuser")
        return self.dml_queue.reset_wal()

    def submit_dml(
        self,
        sql: str,
        user: str | None = None,
        database: str | None = None,
        temp_tables=None,
    ) -> DmlJob | None:
        """Validate and enqueue permanent-table DML.

        Returns ``None`` for non-DML or temp-table statements so the PG
        frontend can use the normal session path.  A job with ``WAIT`` blocks
        here until its queue turn and completion.
        """
        try:
            spec = parse_dml(
                sql, self.metadata, user, database, temp_tables=temp_tables
            )
        except RewriteError:
            raise
        if spec is None:
            return None

        job = self.dml_queue.submit(spec, user)
        if spec.wait:
            if not job.wait(spec.wait_timeout):
                raise RewriteError(
                    f"DML wait timeout after {spec.wait_timeout:g}s",
                    "57014",
                )
            if job.status != "succeeded":
                raise RewriteError(
                    job.error or "DML job failed",
                    job.error_code or "XX000",
                )
        return job

    def _dml_table(self, parts: list[str]):
        metadata = self.metadata
        db = metadata.databases.get(parts[0])
        if db is None:
            db = next(
                (
                    candidate
                    for candidate in metadata.databases.values()
                    if candidate.name.lower() == parts[0].lower()
                ),
                None,
            )
        if db is None:
            return None
        schema = db.schemas.get(parts[1])
        if schema is None:
            schema = next(
                (
                    candidate
                    for candidate in db.schemas.values()
                    if candidate.name.lower() == parts[1].lower()
                ),
                None,
            )
        if schema is None:
            return None
        return schema.tables.get(parts[2]) or next(
            (
                candidate
                for candidate in schema.tables.values()
                if candidate.name.lower() == parts[2].lower()
            ),
            None,
        )

    @staticmethod
    def _q(name: str) -> str:
        return '"' + name.replace('"', '""') + '"'

    def _insert_rows(self, connection, job: DmlJob, table) -> pa.Table:
        spec = job.spec
        definitions = ", ".join(
            f"{self._q(column.name)} {column.data_type}"
            for column in table.columns
        )
        connection.execute(f"CREATE OR REPLACE TABLE __dmp_insert ({definitions})")
        source = spec.source
        if source is None:
            from mdtpdb.catalog.service import CatalogError

            raise CatalogError("INSERT has no source")
        source_sql = source.sql(dialect=MdtpDuckDB)
        if isinstance(source, exp.Select):
            source_sql = rewrite_sql(
                source_sql,
                self.metadata,
                SessionContext(user=job.user, database=spec.database),
            )
        columns = spec.target_columns or [column.name for column in table.columns]
        column_sql = ", ".join(self._q(name) for name in columns)
        connection.execute(
            f"INSERT INTO __dmp_insert ({column_sql}) {source_sql}"
        )
        return connection.execute(
            "SELECT * FROM __dmp_insert"
        ).fetch_arrow_table()

    def _execute_insert_batch(self, jobs: list[DmlJob]) -> list[int]:
        """Write consecutive INSERT jobs into one parquet file."""
        if not jobs:
            return []
        spec = jobs[0].spec
        table = self._dml_table(spec.parts)
        if table is None:
            from mdtpdb.catalog.service import CatalogError

            raise CatalogError(
                f"table '{spec.schema}.{spec.table}' does not exist"
            )
        batch_id = jobs[0].operation_id
        expected_file = f"dml-{batch_id}.parquet"
        if expected_file in table.files:
            return [0] * len(jobs)

        connection = duckdb.connect(":memory:")
        try:
            tables = [
                self._insert_rows(connection, job, table) for job in jobs
            ]
            if len(tables) == 1:
                data = tables[0]
            else:
                data = pa.concat_tables(tables)
            self.catalog.ingest(
                spec.parts,
                data,
                database_hint=spec.database,
                user=jobs[0].user,
                mode="append",
                operation_id=batch_id,
            )
            return [int(item.num_rows) for item in tables]
        finally:
            connection.close()

    def _rewrite_dml_statement(self, spec, job) -> str:
        """Prepare the per-file DML SQL without table qualifiers.

        The target is replaced with the per-file temporary table.  If the
        original target had no alias, qualified references such as
        ``DELETE FROM public.p WHERE public.p.id = 1`` are unqualified so they
        resolve against ``__dmp_file``; catalog tables in subqueries/USING are
        then rewritten to parquet reads by the normal catalog rewriter.
        """
        modified = spec.expression.copy()
        target = modified.this
        if isinstance(target, exp.Schema):
            target = target.this
        if isinstance(target, exp.Table) and not target.args.get("alias"):
            original_name = target.name
            target_name = (original_name or "").lower()
            target_db = (target.db or "").lower()
            target_catalog = (target.catalog or "").lower()
            # Keep the original table name as a target alias so qualified
            # target columns remain unambiguous in USING/self-subqueries.
            target.set(
                "alias",
                exp.TableAlias(this=exp.to_identifier(original_name)),
            )
            for column in modified.find_all(exp.Column):
                if (column.table or "").lower() != target_name:
                    continue
                if target_db and (column.db or "").lower() != target_db:
                    continue
                if target_catalog and (column.catalog or "").lower() != target_catalog:
                    continue
                column.set("db", None)
                column.set("catalog", None)
        target.set("this", exp.Identifier(this="__dmp_file"))
        target.set("db", None)
        target.set("catalog", None)
        return rewrite_sql(
            modified.sql(dialect=MdtpDuckDB),
            self.metadata,
            SessionContext(user=job.user, database=spec.database),
            temp_tables={"__dmp_file"},
            implicit_alias=True,
        )

    def _execute_partitioned_dml(self, connection, job: DmlJob, table) -> int:
        """Rewrite the touched partitions for an UPDATE or DELETE.

        Partition-key updates are rejected in ``parse_dml``; therefore rows
        stay in their partition and each touched partition can be rewritten
        independently.  All new files are staged first and one catalog call
        swaps every affected partition manifest atomically.
        """
        spec = job.spec
        database = self.metadata.databases.get(spec.database)
        if database is None:
            database = next(
                (
                    candidate
                    for candidate in self.metadata.databases.values()
                    if candidate.name.lower() == spec.database.lower()
                ),
                None,
            )
        if database is None:
            from mdtpdb.catalog.service import CatalogError

            raise CatalogError(f"database '{spec.database}' does not exist")

        folder = table.location
        if not folder:
            folder = str(Path(database.location) / spec.schema / spec.table)
        folder_path = Path(folder)

        prefix = f"dml-{job.operation_id}-"
        # DML WAL replay is possible after a crash.  If any output file of
        # this operation is already in a manifest, it was committed.
        if any(
            name.startswith(prefix)
            for partition in table.partitions
            for name in partition.files
        ):
            return 0

        resolver = TableResolver(
            self.metadata,
            SessionContext(user=job.user, database=spec.database),
            PermissionChecker(self.metadata, job.user),
            set(),
        )
        candidates = resolver.selected_partitions_for_dml(table, spec.expression)

        dml_sql = self._rewrite_dml_statement(spec, job)

        staging = folder_path / ".dml-staging" / job.operation_id
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True, exist_ok=True)
        replacements: dict[str, dict] = {}
        rows_affected = 0
        lease_tokens: list[str] = []
        try:
            for partition in sorted(candidates, key=lambda item: item.name):
                if partition.files:
                    lease_tokens.append(
                        self.catalog.acquire_partition_lease(
                            spec.database,
                            spec.schema,
                            spec.table,
                            partition.name,
                            owner=f"dml:{job.operation_id}",
                        )
                    )
            for partition in candidates:
                if not partition.files:
                    continue
                partition_folder = folder_path / (
                    partition.directory or f"partitions/{partition.name}"
                )
                expected = list(partition.files)
                new_files: list[str] = []
                staged: dict[str, Path] = {}
                deleted = 0
                changed = False
                for index, name in enumerate(expected):
                    source_path = partition_folder / name
                    connection.execute(
                        "CREATE OR REPLACE TABLE __dmp_file AS "
                        f"SELECT * FROM read_parquet("
                        f"{exp.Literal.string(str(source_path)).sql(dialect=MdtpDuckDB)})"
                    )
                    affected = connection.execute(
                        dml_sql + " RETURNING 1"
                    ).fetchall()
                    if not affected:
                        new_files.append(name)
                        continue
                    changed = True
                    rows_affected += len(affected)
                    if spec.kind == "delete":
                        remaining = connection.execute(
                            "SELECT count(*) FROM __dmp_file"
                        ).fetchone()[0]
                        deleted += len(affected)
                        if remaining == 0:
                            continue
                    data = connection.execute(
                        "SELECT * FROM __dmp_file"
                    ).fetch_arrow_table()
                    new_name = f"{prefix}{partition.name}-{index:06d}.parquet"
                    temporary = staging / (new_name + ".tmp")
                    staged_path = staging / new_name
                    pq.write_table(data, temporary)
                    os.replace(temporary, staged_path)
                    staged[new_name] = staged_path
                    new_files.append(new_name)

                if not changed:
                    continue
                new_rows = max(0, partition.rows - deleted) if spec.kind == "delete" else partition.rows
                new_bytes = 0
                for name in new_files:
                    final = staged.get(name) or (partition_folder / name)
                    new_bytes += final.stat().st_size
                replacements[partition.name] = {
                    "expected_files": expected,
                    "new_files": new_files,
                    "staged_files": staged,
                    "rows": new_rows,
                    "file_bytes": new_bytes,
                    "old_files": [name for name in expected if name not in new_files],
                }

            if replacements:
                self.catalog.replace_partition_files(
                    spec.parts,
                    replacements,
                    database_hint=spec.database,
                    user=job.user,
                    privilege=spec.kind.upper(),
                )
                # Old files are no longer referenced.  Best-effort cleanup;
                # an open reader can keep a file alive on Windows and failure
                # here must not invalidate the already committed manifest.
                for partition_name, item in replacements.items():
                    partition = next(
                        (
                            candidate
                            for candidate in table.partitions
                            if candidate.name == partition_name
                        ),
                        None,
                    )
                    if partition is None:
                        continue
                    partition_folder = folder_path / (
                        partition.directory or f"partitions/{partition.name}"
                    )
                    for name in item.get("old_files", []):
                        if name in item.get("new_files", []):
                            continue
                        try:
                            (partition_folder / name).unlink(missing_ok=True)
                        except OSError as exc:
                            log.warning(
                                "pg: cannot remove old partition file %s: %s",
                                partition_folder / name,
                                exc,
                            )
            return rows_affected
        finally:
            for token in lease_tokens:
                self.catalog.release_partition_lease(token)
            shutil.rmtree(staging, ignore_errors=True)

    def _execute_dml_job(self, job: DmlJob) -> int:
        spec = job.spec
        table = self._dml_table(spec.parts)
        if table is None:
            from mdtpdb.catalog.service import CatalogError

            raise CatalogError(
                f"table '{spec.schema}.{spec.table}' does not exist"
            )

        connection = duckdb.connect(":memory:")
        try:
            if table.partition_strategy and spec.kind != "insert":
                return self._execute_partitioned_dml(connection, job, table)

            if spec.kind == "insert":
                rows = self._insert_rows(connection, job, table)
                self.catalog.ingest(
                    spec.parts,
                    rows,
                    database_hint=spec.database,
                    user=job.user,
                    mode="append",
                    operation_id=job.operation_id,
                )
                return int(rows.num_rows)

            if not table.files:
                from mdtpdb.catalog.service import CatalogError

                raise CatalogError(
                    "permanent DML requires a managed table with a file manifest"
                )
            folder = table.location
            if not folder:
                database = self.metadata.databases[spec.database]
                folder = str(Path(database.location) / spec.schema / spec.table)
            folder_path = Path(folder)
            prefix = f"dml-{job.operation_id}-"
            if any(name.startswith(prefix) for name in table.files):
                return 0

            dml_sql = self._rewrite_dml_statement(spec, job)

            staging = folder_path / ".dml-staging" / job.operation_id
            shutil.rmtree(staging, ignore_errors=True)
            staging.mkdir(parents=True, exist_ok=True)

            new_files: list[str] = []
            staged: dict[str, Path] = {}
            rows_affected = 0
            try:
                for index, name in enumerate(table.files):
                    source_path = folder_path / name
                    connection.execute(
                        "CREATE OR REPLACE TABLE __dmp_file AS "
                        f"SELECT * FROM read_parquet({exp.Literal.string(str(source_path)).sql(dialect=MdtpDuckDB)})"
                    )
                    affected = connection.execute(
                        dml_sql + " RETURNING 1"
                    ).fetchall()
                    if not affected:
                        new_files.append(name)
                        continue
                    rows_affected += len(affected)

                    if spec.kind == "delete":
                        remaining = connection.execute(
                            "SELECT count(*) FROM __dmp_file"
                        ).fetchone()[0]
                        if remaining == 0:
                            continue

                    data = connection.execute(
                        "SELECT * FROM __dmp_file"
                    ).fetch_arrow_table()
                    new_name = f"{prefix}{index:06d}.parquet"
                    temp = staging / (new_name + ".tmp")
                    staged_path = staging / new_name
                    pq.write_table(data, temp)
                    os.replace(temp, staged_path)
                    staged[new_name] = staged_path
                    new_files.append(new_name)

                if not new_files:
                    definitions = ", ".join(
                        f"{self._q(column.name)} {column.data_type}"
                        for column in table.columns
                    )
                    connection.execute(
                        f"CREATE OR REPLACE TABLE __dmp_file ({definitions})"
                    )
                    data = connection.execute(
                        "SELECT * FROM __dmp_file"
                    ).fetch_arrow_table()
                    new_name = f"{prefix}empty.parquet"
                    temp = staging / (new_name + ".tmp")
                    staged_path = staging / new_name
                    pq.write_table(data, temp)
                    os.replace(temp, staged_path)
                    staged[new_name] = staged_path
                    new_files.append(new_name)

                self.catalog.replace_table_files(
                    spec.parts,
                    list(table.files),
                    new_files,
                    staged,
                    database_hint=spec.database,
                    user=job.user,
                    privilege=spec.kind.upper(),
                )
                return rows_affected
            finally:
                shutil.rmtree(staging, ignore_errors=True)
        finally:
            connection.close()

    def ingest_table(self, payload: dict, data, user: str | None = None) -> dict:
        """Load a table via Flight: parquet + registration in the catalog."""
        name = (payload.get("table") or "").strip()
        if not name:
            raise ValueError("do_put: 'table' is required")

        mode = (payload.get("mode") or "append").lower()
        if mode not in ("append", "overwrite"):
            raise ValueError("do_put: mode must be 'append' or 'overwrite'")

        database = payload.get("database") or None
        schema = payload.get("schema") or None

        if database and schema:
            parts = [database, schema, name]
        elif schema:
            parts = [schema, name]
        else:
            parts = [name]

        return self.catalog.ingest(
            parts,
            data,
            database_hint=database,
            user=user,
            mode=mode,
        )

    def compact(self, payload: dict) -> dict:
        """Manual compaction run (Flight action `compact`)."""
        return self.compaction.compact(
            database=payload.get("database") or None,
            schema=payload.get("schema") or None,
            table=payload.get("table") or None,
            force=bool(payload.get("force", True)),
        )

    def bootstrap_from_env(self) -> None:
        """
        One-time bootstrap from environment variables (not from YAML — this is
        the POSTGRES_* role in the official image):

        MDTPDB_DB_PATH / MDTPDB_DB_NAME
            Together they create a new database in the catalog: the path on disk
            and the name. If the database already exists, it does nothing.
            If they are not set, an empty catalog gets the default database
            from the config (default_db_name / default_db_path).

        MDTPDB_USER / MDTPDB_PASSWORD
            Create the bootstrap catalog user on first start. If the user
            already exists, the bootstrap password is ignored; use ALTER USER
            to change it deliberately.

        The user provisioned by MDTPDB_USER is always a superuser. Create
        regular users afterwards with CREATE USER and grant them only the
        privileges they need.
        """
        env_path = os.environ.get("MDTPDB_DB_PATH")
        env_name = os.environ.get("MDTPDB_DB_NAME")
        user_name = os.environ.get("MDTPDB_USER")
        password = os.environ.get("MDTPDB_PASSWORD")

        # Non-interactive containers (CI, compose) cannot complete a
        # first-login password change. Keep the forced change opt-in for
        # 0.2.x; it will become the default closer to 1.0.
        raw_must_change = os.environ.get(
            "MDTPDB_BOOTSTRAP_PASSWORD_MUST_CHANGE"
        )
        must_change_password = False
        if raw_must_change is not None:
            must_change_password = raw_must_change.strip().lower() not in (
                "0", "false", "no", "off"
            )

        if bool(env_name) != bool(env_path):
            log.warning(
                "MDTPDB_DB_NAME and MDTPDB_DB_PATH must be set together; "
                "falling back to configured defaults"
            )

        explicit = bool(env_name and env_path)
        db_name = env_name or self.config.default_db_name
        db_path = env_path or self.config.default_db_path

        md = Metadata.get()
        catalog = MetadataObject.catalog
        changed = False
        created_db = None

        # The database is created if the catalog is empty (first run) or if it
        # was explicitly requested via env. Otherwise the catalog is untouched.
        if md.get_database(db_name) is None and (explicit or not md.databases):
            ensure_writable_dir(
                db_path, f"data directory for database '{db_name}'"
            )
            db = md.add_database(DatabaseMetadata(name=db_name, location=db_path))
            db.add_schema(SchemaMetadata(database_id=0, name=DEFAULT_SCHEMA))
            created_db = db
            log.info("catalog: bootstrapped database '%s' at '%s'", db_name, db_path)
            changed = True

        if user_name:
            user = next(
                (
                    u
                    for u in catalog.get_all(UserMetadata)
                    if u.name == user_name
                ),
                None,
            )

            if user is None:
                if not password:
                    log.warning(
                        "MDTPDB_USER is set but MDTPDB_PASSWORD is not; "
                        "skipping user creation"
                    )
                else:
                    UserMetadata(
                        name=user_name,
                        password_hash=hash_password(password),
                        is_superuser=True,
                        must_change_password=must_change_password,
                    )
                    log.info("catalog: bootstrapped user '%s'", user_name)
                    changed = True
            else:
                # Match the official PostgreSQL/MySQL images: *_PASSWORD is an
                # initialization variable, not a way to reset a live account.
                # Ignore it on every restart of an existing catalog.
                log.warning(
                    "catalog: user '%s' already exists; bootstrap password "
                    "ignored (use ALTER USER to change it)",
                    user_name,
                )
                if not user.is_superuser:
                    # The environment-provisioned bootstrap account is the
                    # administrator. Promote an existing account so volumes
                    # created before this rule also behave correctly. This does
                    # not touch its password.
                    user.is_superuser = True
                    log.info("catalog: promoted bootstrap user '%s' to superuser", user_name)
                    changed = True

        if user_name:
            owner = next(
                (
                    u
                    for u in catalog.get_all(UserMetadata)
                    if u.name.lower() == user_name.lower()
                ),
                None,
            )
            target_db = created_db or md.get_database(db_name)
            if owner is not None and target_db is not None:
                # Fill ownership on old volumes that predate owner tracking.
                # Never steal an object that already has a different owner.
                if target_db.owner_oid == 0:
                    target_db.owner_oid = owner.oid
                    changed = True
                for schema in target_db.schemas.values():
                    if (
                        schema.name == DEFAULT_SCHEMA
                        and schema.owner_oid == 0
                    ):
                        schema.owner_oid = owner.oid
                        changed = True

        if changed:
            self.repository.save(md)

    # --- startup ----------------------------------------------------------

    def _serve_flight(self) -> None:
        try:
            self.flight_server.serve()
        except Exception:
            log.exception("flight: server loop stopped unexpectedly")

    def run(self) -> None:
        log.info(
            "mdtpdb: catalog=%s, postgres=%s:%d, flight=%s:%d",
            self.config.metadata_db,
            self.config.host,
            self.config.pg_port,
            self.config.host,
            self.config.flight_port,
        )
        if self.metrics_server is not None:
            log.info("mdtpdb: metrics=%s", self.metrics_server.address)

        if self.config.compaction.enabled:
            self.compaction.start()

        idle_timeout = self.config.sessions.idle_timeout_seconds
        interval = max(1, min(30, idle_timeout // 4)) if idle_timeout else 30
        self.reaper = SessionReaper(
            self.flight_server,
            self.sessions_dir,
            idle_timeout,
            interval_seconds=interval,
        )
        self.reaper.start()

        self._flight_thread.start()

        try:
            self.pg_server.serve()
        except KeyboardInterrupt:
            log.info("mdtpdb: interrupted")
        finally:
            self.stop()

    def stop(self) -> None:
        if self._stopped.is_set():
            return
        self._stopped.set()

        log.info("mdtpdb: shutting down")

        if getattr(self, "reaper", None) is not None:
            self.reaper.stop()
            self.reaper.join(timeout=5)

        if getattr(self, "dml_queue", None) is not None:
            self.dml_queue.stop()

        self.compaction.stop()
        self.compaction.join(timeout=5)

        if getattr(self, "metrics_server", None) is not None:
            self.metrics_server.stop()

        try:
            self.pg_server.stop()
        except Exception:
            log.exception("pg: shutdown failed")

        try:
            self.flight_server.shutdown()
        except Exception:
            log.exception("flight: shutdown failed")

        self._flight_thread.join(timeout=5)
        if getattr(self, "metadata_service", None) is not None:
            try:
                self.metadata_service.stop()
            except Exception:
                log.exception("metadata service: shutdown failed")

        try:
            self.conn.close()
        except Exception:
            pass


def main(argv=None) -> int:
    args = parse_args(argv)

    try:
        config = ServerConfig.load(args.config)
        server = MdtpServer(config)
    except StartupError as e:
        log.error("Startup failed: %s", e)
        return 1
    except OSError as e:
        # Any file error not wrapped in StartupError is also reported without a
        # traceback, but with a return code.
        log.error("Startup failed: %s", e)
        return 1

    server.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
