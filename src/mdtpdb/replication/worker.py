# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Replica-side pull loop that applies primary catalog change sets."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from mdtpdb.catalog.metadata.codec import decode_change_set
from mdtpdb.catalog.metadata.model import (
    MetadataObject,
    PartitionMetadata,
    TableMetadata,
)
from mdtpdb.runtime.logger import log
from mdtpdb.storage.files.s3 import is_s3_uri

from .client import ReplicationClient, ReplicationClientError


class _ResyncRequired(RuntimeError):
    pass


class ReplicaWorker(threading.Thread):
    """Continuously pull and apply committed catalog changes from a primary."""

    def __init__(
        self,
        *,
        server,
        client: ReplicationClient,
        state_store,
        poll_interval_ms: int,
        wait_ms: int,
        batch_size: int,
        verify_files: bool = True,
    ) -> None:
        super().__init__(name="mdtpdb-replica-worker", daemon=True)
        self.server = server
        self.client = client
        self.state_store = state_store
        self.poll_interval = max(0.01, int(poll_interval_ms) / 1000.0)
        self.wait_ms = max(0, int(wait_ms))
        self.batch_size = max(1, int(batch_size))
        self.verify_files = bool(verify_files)
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._state = "starting"
        self._last_error: str | None = None
        self._last_apply_at: float | None = None
        self._last_checked_at: float | None = None
        self._primary_version: int | None = None
        self._started_at = time.time()

    @property
    def stop_event(self) -> threading.Event:
        return self._stop_event

    def stop(self) -> None:
        self._stop_event.set()

    def join(self, timeout: float | None = None) -> None:
        super().join(timeout=timeout)

    def status(self) -> dict:
        state = getattr(self.server, "replication_state", None)
        with self._lock:
            last_error = self._last_error
            state_name = self._state
            last_apply_at = self._last_apply_at
            last_checked_at = self._last_checked_at
            primary_version = self._primary_version
        try:
            applied_version = int(self.server.catalog.current_version())
        except Exception:
            applied_version = None
        lag_versions = None
        if applied_version is not None and primary_version is not None:
            lag_versions = max(0, int(primary_version) - applied_version)
        return {
            "role": getattr(state, "role", "replica"),
            "read_only": bool(getattr(self.server, "read_only", False)),
            "cluster_id": getattr(state, "cluster_id", ""),
            "node_id": getattr(state, "node_id", ""),
            "epoch": getattr(state, "epoch", 0),
            "applied_version": applied_version,
            "state": state_name,
            "last_error": last_error,
            "last_apply_at": last_apply_at,
            "last_checked_at": last_checked_at,
            "primary_version": primary_version,
            "lag_versions": lag_versions,
        }

    def _set_state(self, state: str, error: str | None = None) -> None:
        with self._lock:
            self._state = state
            if error is not None:
                self._last_error = error
            elif state in ("idle", "applying"):
                self._last_error = None

    def _persist_epoch(self, epoch: int) -> None:
        state = getattr(self.server, "replication_state", None)
        if state is None:
            return
        if int(state.epoch) == int(epoch):
            return
        state.epoch = int(epoch)
        try:
            self.state_store.save(state)
        except OSError:
            log.exception("replication: cannot persist replica epoch")

    def _validate_identity(self, identity: dict, local_version: int) -> None:
        state = getattr(self.server, "replication_state", None)
        if state is None:
            raise _ResyncRequired("replication state is not initialized")
        if str(identity.get("cluster_id") or "") != str(state.cluster_id):
            raise _ResyncRequired(
                "replication cluster mismatch: "
                f"local {state.cluster_id!r}, primary "
                f"{identity.get('cluster_id')!r}"
            )
        epoch = int(identity.get("epoch") or 0)
        if epoch < 1:
            raise _ResyncRequired("primary returned an invalid replication epoch")
        if int(state.epoch or 0) == 0:
            self._persist_epoch(epoch)
        elif int(state.epoch) != epoch:
            raise _ResyncRequired(
                "replication epoch mismatch: "
                f"local {state.epoch}, primary {epoch}; re-seed required"
            )
        current = int(identity.get("current_version") or 0)
        if current < local_version:
            raise _ResyncRequired(
                "primary catalog version is behind this replica: "
                f"primary {current}, local {local_version}; re-seed required"
            )

    def _current_tables(self) -> dict[int, TableMetadata]:
        tables: dict[int, TableMetadata] = {}
        metadata = getattr(self.server, "metadata", None)
        for database in (getattr(metadata, "databases", {}) or {}).values():
            for schema in (getattr(database, "schemas", {}) or {}).values():
                for table in (getattr(schema, "tables", {}) or {}).values():
                    if isinstance(table, TableMetadata):
                        tables[int(table.id)] = table
        return tables

    def _missing_referenced_files(self, payload: dict) -> list[str]:
        catalog = MetadataObject.catalog
        MetadataObject.catalog = None
        try:
            decoded = decode_change_set(payload)
        finally:
            MetadataObject.catalog = catalog

        tables = self._current_tables()
        changed_tables = [
            obj
            for obj in decoded["entities"]
            if isinstance(obj, TableMetadata)
        ]
        for table in changed_tables:
            tables[int(table.id)] = table
        partitions = [
            obj
            for obj in decoded["entities"]
            if isinstance(obj, PartitionMetadata)
        ]
        missing: list[str] = []
        for table in changed_tables:
            location = getattr(table, "location", None)
            if not location or is_s3_uri(str(location)):
                continue
            base = Path(str(location))
            for name in table.files or []:
                if name and not (base / name).exists():
                    missing.append(str(base / name))
        for partition in partitions:
            table = tables.get(int(partition.table_id))
            location = getattr(table, "location", None) if table else None
            if not location or is_s3_uri(str(location)):
                continue
            base = Path(str(location))
            folder = base / (
                partition.directory or f"partitions/{partition.name}"
            )
            for name in partition.files or []:
                if name and not (folder / name).exists():
                    missing.append(str(folder / name))
        return sorted(set(missing))

    def _run(self) -> None:
        local_version = int(self.server.catalog.current_version())
        backoff = self.poll_interval
        while not self._stop_event.is_set():
            try:
                identity = self.client.identity()
                self._validate_identity(identity, local_version)
                with self._lock:
                    self._primary_version = int(
                        identity.get("current_version") or 0
                    )
                    self._last_checked_at = time.time()
                response = self.client.changes(
                    after=local_version,
                    limit=self.batch_size,
                    wait_ms=self.wait_ms,
                )
                self._validate_identity(response, local_version)
                with self._lock:
                    self._primary_version = int(
                        response.get("current_version") or 0
                    )
                    self._last_checked_at = time.time()
                changes = response.get("changes") or []
                if not changes:
                    self._set_state("idle")
                    backoff = self.poll_interval
                    if self.wait_ms <= 0:
                        self._stop_event.wait(self.poll_interval)
                    continue

                self._set_state("applying")
                for item in changes:
                    version = int(item.get("version") or 0)
                    payload = item.get("payload")
                    if not isinstance(payload, dict):
                        raise _ResyncRequired(
                            f"change set {version} has no payload object"
                        )
                    if version <= local_version:
                        continue
                    if version != local_version + 1:
                        raise _ResyncRequired(
                            "replication version gap: "
                            f"expected {local_version + 1}, got {version}"
                        )
                    if self.verify_files:
                        missing = self._missing_referenced_files(payload)
                        while missing and not self._stop_event.is_set():
                            self._set_state(
                                "waiting_files",
                                "missing replicated file(s): "
                                + ", ".join(missing[:5]),
                            )
                            self._stop_event.wait(self.poll_interval)
                            missing = self._missing_referenced_files(payload)
                        if self._stop_event.is_set():
                            break
                    self.server.catalog.apply_replication_changeset(
                        version,
                        payload,
                    )
                    local_version = version
                    with self._lock:
                        self._last_apply_at = time.time()
                    backoff = self.poll_interval
                self._set_state("idle")
            except _ResyncRequired as exc:
                self._set_state("resync_required", str(exc))
                log.error("replication: %s", exc)
                break
            except (ReplicationClientError, OSError, ValueError) as exc:
                self._set_state("retrying", str(exc))
                if self._stop_event.is_set():
                    break
                self._stop_event.wait(backoff)
                backoff = min(max(backoff * 2, self.poll_interval), 5.0)
            except Exception as exc:
                self._set_state("error", str(exc))
                log.exception("replication: unexpected replica error")
                if self._stop_event.is_set():
                    break
                self._stop_event.wait(backoff)
                backoff = min(max(backoff * 2, self.poll_interval), 5.0)
        if self._stop_event.is_set():
            self._set_state("stopped")

    def run(self) -> None:
        try:
            self._run()
        except Exception:
            self._set_state("error", "replica worker crashed")
            log.exception("replication: replica worker crashed")
