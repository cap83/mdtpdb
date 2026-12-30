# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Server bootstrap and run/stop lifecycle."""

from __future__ import annotations

import os
import threading

from mdtpdb.runtime.logger import log
from mdtpdb.runtime.process_job import close_cgroup_root
from mdtpdb.server.components.snapshot import SnapshotReaper
from mdtpdb.session.reaper import SessionReaper


class ServerLifecycleMixin:
    """Server mixin for bootstrap, Flight serving, run and shutdown."""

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
        if self.is_read_only():
            log.info(
                "catalog: read-only mode, skipping environment bootstrap"
            )
            return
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

        self.catalog.bootstrap(
            database_name=db_name,
            database_path=db_path,
            explicit=explicit,
            user_name=user_name,
            password=password,
            must_change_password=must_change_password,
        )

    def _serve_flight_gateway(self) -> None:
        try:
            self.flight_gateway.serve()
        except Exception:
            log.exception("flight gateway: supervisor loop stopped unexpectedly")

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

        idle_timeout = self.config.sessions.idle_timeout_seconds
        interval = max(1, min(30, idle_timeout // 4)) if idle_timeout else 30
        self.reaper = SessionReaper(
            self.session_manager,
            self.sessions_dir,
            idle_timeout,
            interval_seconds=interval,
        )
        self.reaper.start()

        registry = getattr(self, "snapshot_registry", None)
        if registry is not None and not self.is_read_only():
            self.snapshot_reaper = SnapshotReaper(registry)
            self.snapshot_reaper.start()

        self._flight_gateway_thread = threading.Thread(
            target=self._serve_flight_gateway,
            name="mdtpdb-flight-gateway-supervisor",
            daemon=True,
        )
        self._flight_gateway_thread.start()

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

        if hasattr(self, "stop_replication"):
            try:
                self.stop_replication()
            except Exception:
                log.exception("replication: shutdown failed")

        if getattr(self, "admission", None) is not None:
            self.admission.close()

        if getattr(self, "reaper", None) is not None:
            self.reaper.stop()
            self.reaper.join(timeout=5)

        if getattr(self, "snapshot_reaper", None) is not None:
            self.snapshot_reaper.stop()
            self.snapshot_reaper.join(timeout=5)

        try:
            self.pg_server.stop()
        except Exception:
            log.exception("pg: shutdown failed")

        if getattr(self, "flight_gateway", None) is not None:
            try:
                self.flight_gateway.stop()
            except Exception:
                log.exception("flight gateway: shutdown failed")
        thread = getattr(self, "_flight_gateway_thread", None)
        if thread is not None:
            thread.join(timeout=5)
        if getattr(self, "flight_rpc", None) is not None:
            try:
                self.flight_rpc.close()
            except Exception:
                log.exception("flight RPC: shutdown failed")
        if getattr(self, "flight_service", None) is not None:
            try:
                self.flight_service.close()
            except Exception:
                log.exception("flight session service: shutdown failed")

        if getattr(self, "compaction", None) is not None:
            try:
                self.compaction.close()
            except Exception:
                log.exception("compaction service: shutdown failed")

        if getattr(self, "compaction_merge_worker", None) is not None:
            try:
                self.compaction_merge_worker.close()
            except Exception:
                log.exception("compaction merge worker: shutdown failed")

        if getattr(self, "dml_queue", None) is not None:
            self.dml_queue.stop()

        if getattr(self, "dml_worker_pool", None) is not None:
            try:
                self.dml_worker_pool.close()
            except Exception:
                log.exception("dml worker pool: shutdown failed")

        if getattr(self, "dml_rpc", None) is not None:
            try:
                self.dml_rpc.close()
            except Exception:
                log.exception("DML execution RPC: shutdown failed")

        if getattr(self, "gateway_rpc", None) is not None:
            try:
                self.gateway_rpc.close()
            except Exception:
                log.exception("gateway RPC: shutdown failed")

        if getattr(self, "query_log", None) is not None:
            try:
                self.query_log.close()
            except Exception:
                log.exception("query log: shutdown failed")

        if getattr(self, "profile_log", None) is not None:
            try:
                self.profile_log.close()
            except Exception:
                log.exception("query profile log: shutdown failed")

        if getattr(self, "metrics_server", None) is not None:
            self.metrics_server.stop()

        if getattr(self, "ingest_worker", None) is not None:
            try:
                self.ingest_worker.close()
            except Exception:
                log.exception("ingestion worker: shutdown failed")
        if getattr(self, "metadata_service", None) is not None:
            try:
                self.metadata_service.stop()
            except Exception:
                log.exception("metadata service: shutdown failed")

        if getattr(self, "catalog_proxy", None) is not None:
            try:
                self.catalog_proxy.close()
            except Exception:
                log.exception("catalog proxy: shutdown failed")

        if getattr(self, "catalog_service_process", None) is not None:
            try:
                self.catalog_service_process.close()
            except Exception:
                log.exception("catalog service process: shutdown failed")

        close_cgroup_root()
