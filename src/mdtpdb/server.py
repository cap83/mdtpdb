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
import sys
import threading
import time
from pathlib import Path

import duckdb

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
from mdtpdb.core.dml_executor import DmlExecutor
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
from mdtpdb.storage.s3 import configure_duckdb_s3
from mdtpdb.storage.compaction import CompactionWorker
from mdtpdb.catalog.template import (
    CATALOG_SCHEMA_VERSION,
    ensure_meta_table,
    prepare_catalog,
    read_schema_version,
)
from mdtpdb.core.auth import hash_password
from mdtpdb.core.backup import backup_manifest_table, build_backup_manifest
from mdtpdb.core.config import DEFAULT_CONFIG_PATH, ServerConfig
from mdtpdb.core.errors import StartupError
from mdtpdb.metadata_service import MetadataServiceProcess
from mdtpdb.core.logger import log
from mdtpdb.core.metrics import Metrics, MetricsServer
from mdtpdb.core.paths import ensure_writable_dir
from mdtpdb.protocols.flight_server import MdtpFlightServer
from mdtpdb.protocols.pg_server import MdtpPostgresServer
from mdtpdb.server_sessions import ServerSessionMixin
from mdtpdb.server_users import ServerUserMixin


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


class MdtpServer(ServerUserMixin, ServerSessionMixin):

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
        self.dml_executor = DmlExecutor(lambda: self.metadata, self.catalog)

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
            self.dml_executor.execute_job,
            batch_execute=self.dml_executor.execute_insert_batch,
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


    def _dml_queue_pending(self) -> bool:
        queue = getattr(self, "dml_queue", None)
        return bool(queue is not None and queue.has_pending())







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
