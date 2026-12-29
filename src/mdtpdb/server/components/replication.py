# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Server-side read-only policy and catalog replication lifecycle."""

from __future__ import annotations

import time
from pathlib import Path

from mdtpdb.replication.client import ReplicationClient
from mdtpdb.replication.protocol import ReplicationService
from mdtpdb.replication.worker import ReplicaWorker
from mdtpdb.runtime.logger import log
from mdtpdb.sql.readonly import read_only_error
from mdtpdb.sql.rewrite import RewriteError


class ServerReplicationMixin:
    """Read-only guard plus primary endpoint / replica worker management."""

    def is_read_only(self) -> bool:
        return bool(getattr(self, "read_only", False))

    def assert_writable(self, action: str = "writes") -> None:
        if self.is_read_only():
            raise read_only_error(action)

    def replication_status(self) -> dict:
        state = getattr(self, "replication_state", None)
        role = getattr(state, "role", None)
        status = {
            "role": role,
            "read_only": self.is_read_only(),
            "cluster_id": getattr(state, "cluster_id", ""),
            "node_id": getattr(state, "node_id", ""),
            "epoch": getattr(state, "epoch", 0),
            "primary_url": (
                self.config.replication.primary_url
                if getattr(self, "config", None) is not None
                else ""
            ),
            "listen": (
                self.config.flight_location
                if (
                    self.config is not None
                    and role == "primary"
                    and getattr(self, "replication_service", None) is not None
                )
                else ""
            ),
        }
        worker = getattr(self, "replica_worker", None)
        if worker is not None:
            try:
                worker_status = worker.status()
                status["replica"] = worker_status
                status["applied_version"] = worker_status.get(
                    "applied_version"
                )
                status["primary_version"] = worker_status.get(
                    "primary_version"
                )
                status["lag_versions"] = worker_status.get("lag_versions")
                status["state"] = worker_status.get("state")
                status["last_error"] = worker_status.get("last_error")
                status["last_apply_at"] = worker_status.get(
                    "last_apply_at"
                )
                status["last_checked_at"] = worker_status.get(
                    "last_checked_at"
                )
            except Exception:
                pass
        else:
            try:
                current = int(self.catalog.current_version())
            except Exception:
                current = None
            status["applied_version"] = current
            status["primary_version"] = current
            status["lag_versions"] = (
                0 if current is not None else None
            )
            status["state"] = (
                "primary" if status["role"] == "primary" else status["role"]
            )
            status["last_error"] = None
            status["last_apply_at"] = None
            status["last_checked_at"] = None
        try:
            status["last_change_at"] = self.catalog.last_change_at()
        except Exception:
            status["last_change_at"] = None
        return status

    def start_primary_replication(self) -> None:
        config = getattr(getattr(self, "config", None), "replication", None)
        state = getattr(self, "replication_state", None)
        if config is None or state is None or not config.enabled:
            return
        if state.role != "primary":
            return
        if getattr(self, "replication_service", None) is not None:
            return
        self.replication_service = ReplicationService(
            token=config.token,
            identity=self._replication_identity,
            current_version=lambda: self.catalog.current_version(),
            change_log_after=lambda after: self.catalog.change_log_after(
                after
            ),
        )
        log.info(
            "replication: primary Flight action enabled on %s "
            "(cluster=%s, epoch=%s)",
            self.config.flight_location,
            state.cluster_id,
            state.epoch,
        )

    def replication_request(self, payload: dict) -> dict:
        config = getattr(getattr(self, "config", None), "replication", None)
        state = getattr(self, "replication_state", None)
        if (
            config is None
            or not config.enabled
            or state is None
            or state.role != "primary"
        ):
            raise PermissionError(
                "replication action is only available on a primary"
            )
        service = getattr(self, "replication_service", None)
        if service is None:
            raise PermissionError("replication action is not enabled")
        return service.request(payload)

    def _replication_identity(self) -> dict:
        state = self.replication_state
        return {
            "cluster_id": state.cluster_id,
            "node_id": state.node_id,
            "epoch": int(state.epoch),
            "current_version": int(self.catalog.current_version()),
            "read_only": self.is_read_only(),
        }

    def start_replica_worker(self) -> None:
        config = getattr(getattr(self, "config", None), "replication", None)
        state = getattr(self, "replication_state", None)
        if config is None or state is None or not config.enabled:
            return
        if state.role != "replica":
            return
        if getattr(self, "replica_worker", None) is not None:
            return
        tls_root_certs = None
        if getattr(getattr(self, "config", None), "tls", None) is not None:
            if self.config.tls.enabled:
                tls_path = (
                    self.config.tls.ca_file or self.config.tls.cert_file
                )
                if tls_path:
                    tls_root_certs = Path(tls_path).read_bytes()
        client = ReplicationClient(
            config.primary_url,
            config.token,
            tls_root_certs=tls_root_certs,
        )
        worker = ReplicaWorker(
            server=self,
            client=client,
            state_store=self.replication_state_store,
            poll_interval_ms=config.poll_interval_ms,
            wait_ms=config.wait_ms,
            batch_size=config.batch_size,
            verify_files=config.verify_files,
        )
        self.replica_worker = worker
        worker.start()
        log.info(
            "replication: replica worker started for %s",
            config.primary_url,
        )

    def stop_replication(self) -> None:
        worker = getattr(self, "replica_worker", None)
        if worker is not None:
            worker.stop()
            worker.join(timeout=5)
        service = getattr(self, "replication_service", None)
        if service is not None:
            service.stop()
        self.replica_worker = None
        self.replication_service = None

    def promote_replica(
        self,
        *,
        force: bool = False,
        user: str | None = None,
    ) -> dict:
        """Promote a read-only replica to a writable primary.

        Fencing the old primary is an operator responsibility: this command
        has no distributed lease and cannot prove that another primary is
        still accepting writes. It increments the local epoch so old change
        streams are distinguishable.
        """
        state = getattr(self, "replication_state", None)
        if state is None:
            raise RewriteError(
                "replication state is not configured",
                "55000",
            )
        if state.role != "replica":
            raise RewriteError(
                "promote_replica requires a replica node",
                "55000",
            )
        worker = getattr(self, "replica_worker", None)
        if worker is not None:
            worker_status = worker.status()
            if (
                not force
                and worker_status.get("last_error")
                and worker_status.get("state")
                in (
                    "retrying",
                    "error",
                    "resync_required",
                    "waiting_files",
                )
            ):
                raise RewriteError(
                    "replica replication is not healthy; stop/fence the "
                    "primary and retry with force=true",
                    "55000",
                )
        self.stop_replication()
        if self.catalog is not None:
            self.catalog.set_read_only(False)
        self.read_only = False
        if getattr(self, "config", None) is not None:
            self.config.read_only = False
        state.role = "primary"
        state.promoted = True
        state.epoch = max(1, int(state.epoch or 0)) + 1
        self.replication_state_store.save(state)
        self._start_writer_services()
        self.start_primary_replication()
        log.warning(
            "replication: node %s promoted to primary at epoch %s",
            state.node_id,
            state.epoch,
        )
        return {
            "promoted": True,
            "role": state.role,
            "epoch": state.epoch,
            "read_only": self.is_read_only(),
            "promoted_at": time.time(),
        }

    def _start_writer_services(self) -> None:
        # Local imports avoid a module cycle between the composition root and
        # the startup helpers.
        from mdtpdb.server.startup import (
            start_compaction_service,
            start_dml_write_scheduler,
        )

        start_dml_write_scheduler(self)
        if getattr(self.config.compaction, "enabled", True):
            start_compaction_service(self)
