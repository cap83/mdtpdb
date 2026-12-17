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
from mdtpdb.core.dml_queue import DmlQueue, DmlWal
from mdtpdb.core.session.reaper import cleanup_session_storage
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
from mdtpdb.core.config import DEFAULT_CONFIG_PATH, ServerConfig
from mdtpdb.core.errors import StartupError
from mdtpdb.metadata_service import MetadataServiceProcess
from mdtpdb.core.logger import log
from mdtpdb.core.metrics import Metrics, MetricsServer
from mdtpdb.core.paths import ensure_writable_dir
from mdtpdb.protocols.flight_server import MdtpFlightServer
from mdtpdb.protocols.pg_server import MdtpPostgresServer
from mdtpdb.server_dml import ServerDmlMixin
from mdtpdb.server_lifecycle import ServerLifecycleMixin
from mdtpdb.server_metadata import ServerMetadataMixin
from mdtpdb.server_observability import ServerObservabilityMixin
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


class MdtpServer(ServerUserMixin, ServerSessionMixin, ServerDmlMixin, ServerObservabilityMixin, ServerMetadataMixin, ServerLifecycleMixin):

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



    # --- metadata ---------------------------------------------------------












    # --- state and health ------------------------------------------------





























    # --- startup ----------------------------------------------------------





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
