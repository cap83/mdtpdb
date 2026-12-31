# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Server startup wiring: metadata, DML, network and metrics."""

from __future__ import annotations

import threading
import time
from dataclasses import asdict
from pathlib import Path

from mdtpdb.catalog.api.client import CatalogClient
from mdtpdb.catalog.metadata.model import MetadataVersion
from mdtpdb.catalog.metadata.mirror import CatalogMirror
from mdtpdb.catalog.rpc.rpc import CatalogRpcServiceProxy
from mdtpdb.catalog.rpc.service_process import CatalogServiceProcess
from mdtpdb.runtime.admission import AdmissionLimit
from mdtpdb.runtime.config import ServerConfig
from mdtpdb.dml.workers.executor import DmlExecutor
from mdtpdb.dml.workers.insert_worker_pool import DmlWorkerPool
from mdtpdb.dml.scheduler.write_service import DmlQueueClient
from mdtpdb.runtime.worker_supervisor import WorkerProcessSupervisor
from mdtpdb.dml.scheduler.settings import read_dml_runtime_settings
from mdtpdb.runtime.errors import StartupError
from mdtpdb.runtime.host_metrics import HostMetricsSampler
from mdtpdb.runtime.logger import log
from mdtpdb.runtime.metrics import Metrics, MetricsServer
from mdtpdb.runtime.paths import ensure_writable_dir
from mdtpdb.replication.state import ReplicationState, ReplicationStateStore
from mdtpdb.runtime.process_job import configure_cgroup_root
from mdtpdb.runtime.query_log import QueryLogWriter
from mdtpdb.runtime.query_profile import QueryProfileWriter
from mdtpdb.runtime.resources import ResourceManager
from mdtpdb.session.manager import SessionManager
from mdtpdb.session.reaper import cleanup_session_storage
from mdtpdb.metadata_service import MetadataServiceProcess
from mdtpdb.protocols.flight.flight_gateway import FlightGatewayProcess
from mdtpdb.protocols.flight.flight_rpc import FlightRpcServer
from mdtpdb.protocols.flight.flight_session_service import FlightSessionService
from mdtpdb.protocols.control.gateway_rpc import GatewayRpcServer
from mdtpdb.protocols.postgres.gateway import PgGatewayProcess
from mdtpdb.storage.compaction.merge_worker import CompactionMergeWorkerProcess
from mdtpdb.storage.compaction.service import CompactionServiceProcess
from mdtpdb.storage.files.snapshot_registry import FolderSnapshotRegistry
from mdtpdb.storage.ingestion.ingest_worker_pool import IngestionWorkerPool


def start_dml_write_scheduler(server) -> None:
    """Attach and start the catalog-hosted DML scheduler."""
    if getattr(server, "dml_queue", None) is not None:
        return
    scheduler_endpoints = None
    try:
        scheduler_endpoints = server.catalog.attach_write_scheduler(
            asdict(server._dml_settings),
            str(server._dml_wal_path),
            server.dml_rpc.endpoints,
        )
        queue = DmlQueueClient(
            scheduler_endpoints,
            detach=server.catalog.detach_write_scheduler,
        )
        queue.start()
        server.dml_queue = queue
    except Exception as exc:
        if scheduler_endpoints is not None:
            try:
                server.catalog.detach_write_scheduler()
            except Exception:
                pass
        raise StartupError(
            f"Cannot start DML write scheduler: {exc}"
        ) from exc


def start_compaction_service(server) -> None:
    """Start the compaction maintenance service if it is not running."""
    if getattr(server, "compaction", None) is not None:
        return
    try:
        server.compaction = CompactionServiceProcess(
            server.config,
            server.catalog_service_process.endpoint,
            server.gateway_rpc.endpoints,
        )
    except Exception as exc:
        raise StartupError(
            f"Cannot start compaction service: {exc}"
        ) from exc


def initialize_server(server, config: ServerConfig) -> None:
    server.config = config
    server.replication_state_store = ReplicationStateStore(config.metadata_db)
    replication_state = server.replication_state_store.load()
    role = "primary"
    effective_read_only = bool(config.read_only)
    if config.replication.enabled:
        if (
            replication_state is not None
            and replication_state.cluster_id
            and replication_state.cluster_id != config.replication.cluster_id
        ):
            raise StartupError(
                "replication: local state belongs to cluster "
                f"'{replication_state.cluster_id}', configured cluster is "
                f"'{config.replication.cluster_id}'; remove or re-seed "
                f"{server.replication_state_store.path} to change clusters"
            )
        role = config.replication.role
        if (
            replication_state is not None
            and replication_state.promoted
            and role == "replica"
        ):
            role = "primary"
        if replication_state is not None:
            epoch = int(replication_state.epoch or 0)
            if role == "primary" and epoch < 1:
                epoch = 1
        else:
            epoch = 1 if role == "primary" else 0
        server.replication_state = ReplicationState(
            cluster_id=config.replication.cluster_id,
            node_id=config.replication.node_id,
            role=role,
            epoch=epoch,
            promoted=bool(
                replication_state is not None
                and replication_state.promoted
                and role == "primary"
            ),
        )
        effective_read_only = bool(
            config.read_only or role == "replica"
        )
        server.replication_state_store.save(server.replication_state)
    else:
        server.replication_state = ReplicationState(
            cluster_id="",
            node_id=config.replication.node_id,
            role="standalone",
            epoch=0,
            promoted=False,
        )
    if (
        config.replication.enabled
        and role == "replica"
        and not Path(config.metadata_db).exists()
    ):
        raise StartupError(
            "replication: replica requires an existing metadata_db seed at "
            f"'{config.metadata_db}'"
        )
    server.read_only = effective_read_only
    config.read_only = effective_read_only
    server.admission = AdmissionLimit(
        config.sessions.max_active_operations
    )
    configure_cgroup_root(
        config.workers.cgroup_root,
        config.workers.cgroup_memory_mb,
    )

    server.metadata_store = MetadataVersion()
    server.metadata_service = None
    server._metadata_published_version = None
    server._lock = threading.RLock()

    server.resource_manager = ResourceManager(
        config.sessions,
        config.workers,
    )
    server.host_metrics = HostMetricsSampler()
    resources = server.resource_manager.snapshot()
    log.info(
        "resources: %d logical / %d usable physical CPU, %s RAM; "
        "max sessions=%d; worker memory=%s (%s); "
        "%d thread(s) / %s per session",
        resources["usable_logical_cpus"],
        resources["usable_physical_cpus"],
        resources["total_memory_human"],
        resources["max_sessions"],
        resources["available_worker_memory_human"],
        resources["available_worker_memory_source"],
        resources["threads_per_session"],
        resources["memory_per_session_human"],
    )

    server.temp_root = Path(config.temp_root)
    server.snapshot_registry = FolderSnapshotRegistry(
        config.snapshot_registry
    )
    ensure_writable_dir(server.temp_root, "temp root")
    server.sessions_dir = server.temp_root / "sessions"
    server.workers_temp_dir = server.temp_root / "workers"
    ensure_writable_dir(server.sessions_dir, "sessions directory")
    ensure_writable_dir(server.workers_temp_dir, "workers temp directory")
    removed = cleanup_session_storage(server.sessions_dir)
    if removed:
        log.info("sessions: removed %d stale session dir(s)", removed)
    removed_workers = cleanup_session_storage(server.workers_temp_dir)
    if removed_workers:
        log.info("workers: removed %d stale temp entry(ies)", removed_workers)

    if config.query_log.enabled:
        ensure_writable_dir(
            Path(config.query_log.directory),
            "query log directory",
        )
    server.query_log = QueryLogWriter(
        config.query_log,
        protocol="flight",
    )
    server.query_log.start()
    server.profile_log = QueryProfileWriter(config.profiling)
    server.profile_log.start()

    try:
        server.metadata_service = MetadataServiceProcess(
            state_path=str(
                Path(config.metadata_db).parent
                / "metadata_service.state.json"
            ),
        )
    except Exception as exc:
        raise StartupError(
            f"Cannot start metadata service: {exc}"
        ) from exc

    try:
        server.catalog_service_process = CatalogServiceProcess(
            config,
            metadata_control_endpoint=server.metadata_service.control_endpoint,
        )
    except Exception as exc:
        try:
            server.metadata_service.stop()
        except Exception:
            pass
        raise StartupError(f"Cannot start catalog service: {exc}") from exc

    server.catalog_proxy = CatalogRpcServiceProxy(
        server.catalog_service_process.endpoint,
        on_mutation=server.catalog_mutation_applied,
    )
    server.catalog = CatalogClient(server.catalog_proxy)
    server.catalog_mirror = CatalogMirror(
        on_install=server._install_metadata,
    )
    server.load_metadata()
    server.bootstrap_from_env()
    server.refresh_metadata()
    if not server.read_only:
        try:
            orphan_stats = server.catalog.sweep_orphans()
            if orphan_stats.get("files_removed") or orphan_stats.get(
                "directories_removed"
            ):
                log.info(
                    "catalog: swept %d orphan file(s), %d staging dir(s)",
                    orphan_stats.get("files_removed", 0),
                    orphan_stats.get("directories_removed", 0),
                )
        except Exception:
            log.warning("catalog: startup orphan sweep failed", exc_info=True)

    dml_settings = read_dml_runtime_settings(server.config.dml)
    try:
        server.dml_worker_pool = DmlWorkerPool(
            dml_settings.max_parallel_workers,
            memory_limit_mb=dml_settings.worker_memory_mb,
            threads=dml_settings.worker_threads,
            process_memory_mb=config.workers.process_memory_mb,
            timeout_seconds=dml_settings.worker_timeout_seconds,
            parquet_compression=config.parquet.compression,
            temp_root=str(server.temp_root),
        )
    except Exception as exc:
        raise StartupError(f"Cannot start DML worker pool: {exc}") from exc
    dml_profile_sink = (
        server.profile_log.record
        if getattr(server, "profile_log", None) is not None
        and getattr(server.profile_log, "enabled", False)
        else None
    )
    server.dml_executor = DmlExecutor(
        lambda: server.metadata,
        server.catalog,
        insert_worker=server.dml_worker_pool,
        file_prefilter=dml_settings.file_prefilter,
        profile_sink=dml_profile_sink,
    )

    try:
        server.ingest_worker = IngestionWorkerPool(
            config.ingestion.worker_processes,
            process_memory_mb=config.workers.process_memory_mb,
            parquet_compression=config.parquet.compression,
        )
    except Exception as exc:
        raise StartupError(f"Cannot start ingestion worker pool: {exc}") from exc

    try:
        server.compaction_merge_worker = WorkerProcessSupervisor(
            lambda: CompactionMergeWorkerProcess(
                memory_limit_mb=config.compaction.merge_memory_mb,
                threads=config.compaction.merge_threads,
                process_memory_mb=config.workers.process_memory_mb,
                parquet_compression=config.parquet.compression,
                temp_root=str(server.temp_root),
            ),
            name="compaction merge",
        )
    except Exception as exc:
        raise StartupError(
            f"Cannot start compaction merge worker: {exc}"
        ) from exc
    server.session_manager = SessionManager()
    server.flight_service = FlightSessionService(server)
    server._stopped = threading.Event()

    server._stats_lock = threading.Lock()
    server.stats = {"queries": 0, "errors": 0, "started_at": time.time()}

    server.metrics = Metrics(server)
    if getattr(server, "profile_log", None) is not None:
        server.profile_log.metrics = server.metrics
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

    server.flight_rpc = FlightRpcServer(
        server.flight_service,
        endpoint_count=8,
    )
    try:
        server.flight_gateway = FlightGatewayProcess(
            config,
            server.flight_rpc.endpoints,
        )
    except Exception as exc:
        server.flight_rpc.close()
        raise StartupError(
            f"Cannot start flight gateway on "
            f"{config.flight_location}: {exc}"
        ) from exc

    server.gateway_rpc = GatewayRpcServer(server, endpoint_count=8)
    server.dml_rpc = GatewayRpcServer(server, endpoint_count=4)
    wal_path = Path(server.config.metadata_db).parent / "dml.wal"
    server._dml_settings = dml_settings
    server._dml_wal_path = wal_path
    server.dml_queue = None
    server.compaction = None
    server.catalog_service_process.set_restart_callback(
        server.catalog_service_restarted
    )
    if not server.read_only:
        try:
            start_dml_write_scheduler(server)
        except Exception:
            server.dml_rpc.close()
            server.gateway_rpc.close()
            raise
        try:
            # The service must exist even when background runs are disabled:
            # `compaction.enabled=false` controls automatic runs only, while
            # manual flight/SQL compact remains available.
            start_compaction_service(server)
        except Exception:
            server.gateway_rpc.close()
            raise
    try:
        server.pg_server = PgGatewayProcess(
            config,
            server.gateway_rpc.endpoints,
        )
    except Exception as exc:
        server.gateway_rpc.close()
        raise StartupError(
            f"Cannot start postgres wire server on "
            f"{config.host}:{config.pg_port}: {exc}"
        ) from exc
    if config.replication.enabled:
        try:
            if server.replication_state.role == "replica":
                server.start_replica_worker()
            else:
                server.start_primary_replication()
        except Exception as exc:
            server.gateway_rpc.close()
            raise StartupError(
                f"Cannot start replication service: {exc}"
            ) from exc
