"""Server startup wiring: metadata, DML, network and metrics."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import duckdb

from mdtpdb.catalog.client import CatalogClient
from mdtpdb.catalog.duckdb_repository import DuckDBMetadataRepository
from mdtpdb.catalog.errors import CatalogError
from mdtpdb.catalog.metadata import DEFAULT_SCHEMA, MetadataVersion
from mdtpdb.catalog.move_journal import CatalogMoveJournal
from mdtpdb.catalog.service import CatalogService
from mdtpdb.catalog.template import (
    CATALOG_SCHEMA_VERSION,
    ensure_meta_table,
    prepare_catalog,
    read_schema_version,
)
from mdtpdb.core.config import ServerConfig
from mdtpdb.core.dml.executor import DmlExecutor
from mdtpdb.core.dml.insert_worker_pool import DmlWorkerPool
from mdtpdb.core.dml.queue import DmlQueue, DmlWal
from mdtpdb.core.worker_supervisor import WorkerProcessSupervisor
from mdtpdb.core.dml.settings import read_dml_runtime_settings
from mdtpdb.core.errors import StartupError
from mdtpdb.core.host_metrics import HostMetricsSampler
from mdtpdb.core.logger import log
from mdtpdb.core.metrics import Metrics, MetricsServer
from mdtpdb.core.paths import ensure_writable_dir
from mdtpdb.core.resources import ResourceManager
from mdtpdb.core.session.reaper import cleanup_session_storage
from mdtpdb.metadata_service import MetadataServiceProcess
from mdtpdb.protocols.flight_server import MdtpFlightServer
from mdtpdb.protocols.pg import MdtpPostgresServer
from mdtpdb.storage.compaction import CompactionWorker
from mdtpdb.storage.compaction_merge_worker import CompactionMergeWorkerProcess
from mdtpdb.storage.ingest_worker import IngestionWorkerProcess
from mdtpdb.storage.s3 import configure_duckdb_s3


def initialize_server(server, config: ServerConfig) -> None:
    server.config = config

    server.metadata_store = MetadataVersion()
    server.metadata_service = None
    server._metadata_published_version = None
    server._lock = threading.RLock()
    server._pg_connections: dict[tuple[str, int], object] = {}
    server._pg_connections_lock = threading.Lock()

    server.resource_manager = ResourceManager(config.sessions)
    server.host_metrics = HostMetricsSampler()
    resources = server.resource_manager.snapshot()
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
        server.conn = duckdb.connect(config.metadata_db)
    except Exception as e:
        raise StartupError(
            f"Cannot open metadata database '{config.metadata_db}': {e}"
        ) from e

    if config.s3.enabled:
        try:
            configure_duckdb_s3(server.conn, config.s3, install=True)
        except Exception as e:
            raise StartupError(f"Cannot configure S3 access: {e}") from e

    version = read_schema_version(server.conn)
    if version > CATALOG_SCHEMA_VERSION:
        raise StartupError(
            f"Catalog schema version {version} is newer than supported "
            f"{CATALOG_SCHEMA_VERSION}: upgrade mdtpdb"
        )

    # First run (or a new field in the dataclass): bring the catalog
    # schema up to date non-destructively, without touching the data.
    created, altered = DuckDBMetadataRepository.ensure_catalog_db(server.conn)
    ensure_meta_table(server.conn)
    if created:
        log.info("catalog: created tables %s", ", ".join(created))
    if altered:
        log.info("catalog: added columns %s", ", ".join(altered))

    server.repository = DuckDBMetadataRepository(server.conn)
    try:
        recovered_moves = CatalogMoveJournal(server.repository).recover_pending()
    except CatalogError as exc:
        raise StartupError(f"Cannot recover catalog moves: {exc}") from exc
    if recovered_moves:
        log.info("catalog: recovered %d move intent(s)", len(recovered_moves))
    server.load_metadata()
    try:
        server.metadata_service = MetadataServiceProcess()
    except Exception as exc:
        server.conn.close()
        raise StartupError(
            f"Cannot start metadata service: {exc}"
        ) from exc
    server.catalog = CatalogClient(
        CatalogService(
            server.repository,
            server.publish_metadata,
            default_database=config.default_db_name,
            default_schema=DEFAULT_SCHEMA,
        )
    )
    server.bootstrap_from_env()
    server.refresh_metadata()

    dml_settings = read_dml_runtime_settings(server.config.dml)
    try:
        server.dml_worker_pool = DmlWorkerPool(
            dml_settings.max_parallel_workers,
            memory_limit_mb=dml_settings.worker_memory_mb,
            threads=dml_settings.worker_threads,
        )
    except Exception as exc:
        raise StartupError(f"Cannot start DML worker pool: {exc}") from exc
    server.dml_executor = DmlExecutor(
        lambda: server.metadata,
        server.catalog,
        insert_worker=server.dml_worker_pool,
    )

    try:
        server.ingest_worker = WorkerProcessSupervisor(
            IngestionWorkerProcess,
            name="ingestion",
        )
    except Exception as exc:
        raise StartupError(f"Cannot start ingestion worker: {exc}") from exc

    try:
        server.compaction_merge_worker = WorkerProcessSupervisor(
            lambda: CompactionMergeWorkerProcess(
                memory_limit_mb=config.compaction.merge_memory_mb,
                threads=config.compaction.merge_threads,
            ),
            name="compaction merge",
        )
    except Exception as exc:
        raise StartupError(
            f"Cannot start compaction merge worker: {exc}"
        ) from exc
    server.compaction = CompactionWorker(
        server.catalog,
        server.snapshot,
        config.compaction,
        dml_pending=lambda: server._dml_queue_pending(),
        merge_worker=server.compaction_merge_worker,
    )
    wal_path = Path(server.config.metadata_db).parent / "dml.wal"
    server.dml_wal = DmlWal(
        wal_path,
        group_fsync=dml_settings.group_fsync,
        group_fsync_window_ms=dml_settings.group_fsync_window_ms,
        group_fsync_max_records=dml_settings.group_fsync_max_records,
        group_fsync_max_bytes=dml_settings.group_fsync_max_bytes,
    )
    server.dml_queue = DmlQueue(
        server.dml_executor.execute_job,
        batch_execute=server.dml_executor.execute_insert_batch,
        insert_batch_max=dml_settings.insert_batch_jobs,
        insert_batch_wait_ms=dml_settings.insert_batch_wait_ms,
        wal=server.dml_wal,
        maxsize=dml_settings.queue_size,
        max_parallel_workers=dml_settings.max_parallel_workers,
    )
    server.dml_queue.start()
    recovered = server.dml_queue.recover(server._recover_dml_spec)
    if recovered:
        log.info("dml: recovered %d queued job(s) from WAL", recovered)

    server.sessions_dir = Path(config.sessions.storage_dir)
    ensure_writable_dir(server.sessions_dir, "sessions directory")
    removed = cleanup_session_storage(server.sessions_dir)
    if removed:
        log.info("sessions: removed %d stale session dir(s)", removed)

    try:
        server.flight_server = MdtpFlightServer(server, config.flight_location)
    except (OSError, RuntimeError) as e:
        raise StartupError(
            f"Cannot start flight server on {config.flight_location}: {e}"
        ) from e

    try:
        server.pg_server = MdtpPostgresServer(server, config.host, config.pg_port)
    except Exception as e:
        raise StartupError(
            f"Cannot start postgres wire server on "
            f"{config.host}:{config.pg_port}: {e}"
        ) from e

    server._flight_thread = threading.Thread(
        target=server._serve_flight,
        name="mdtpdb-flight",
        daemon=True,
    )
    server._stopped = threading.Event()

    server._stats_lock = threading.Lock()
    server.stats = {"queries": 0, "errors": 0, "started_at": time.time()}

    server.metrics = Metrics(server)
    server.metrics_server = None
    if config.metrics.enabled:
        try:
            server.metrics_server = MetricsServer(
                server.metrics,
                config.metrics.host,
                config.metrics.port,
                token=config.metrics.token,
                cert_file=config.tls.cert_file if config.tls.enabled else None,
                key_file=config.tls.key_file if config.tls.enabled else None,
            )
            server.metrics_server.start()
        except OSError as e:
            raise StartupError(
                f"Cannot start metrics server on "
                f"{config.metrics.host}:{config.metrics.port}: {e}"
            ) from e
        log.info("metrics: listening on %s", server.metrics_server.address)
