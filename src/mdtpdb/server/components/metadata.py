# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Server metadata publication, runtime snapshot and request counters."""

from __future__ import annotations

from pathlib import Path

from mdtpdb.runtime.logger import log


class ServerMetadataMixin:
    """Server mixin for metadata snapshots, publication and counters."""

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

    def load_metadata(self) -> None:
        mirror = getattr(self, "catalog_mirror", None)
        if mirror is not None and getattr(self, "repository", None) is None:
            self.metadata = mirror.load(self.catalog)
        else:
            self.metadata = self.repository.load()

    def _install_metadata(self, metadata) -> None:
        self.metadata = metadata

    def catalog_mutation_applied(self) -> None:
        """Refresh the coordinator mirror after a remote catalog write.

        The catalog service publishes the committed change to the metadata
        service itself; the coordinator only keeps its local read-only replica
        current.
        """
        mirror = getattr(self, "catalog_mirror", None)
        if mirror is None:
            return
        with self._lock:
            self.metadata = mirror.sync(self.catalog)
            self._published_catalog_version()

    def _published_catalog_version(self) -> int:
        """Use the committed catalog version when the repository exposes it.

        Repositories used by focused unit tests may only provide ``load``;
        those keep the legacy in-memory bump. Production catalogs always expose
        the durable change-log version.
        """
        catalog = getattr(self, "catalog", None)
        current_version = getattr(catalog, "current_version", None)
        if not callable(current_version):
            current_version = getattr(
                self.repository,
                "current_version",
                None,
            )
        if callable(current_version):
            version = int(current_version())
            sync = getattr(self.metadata_store, "sync", None)
            if callable(sync):
                sync(version)
            else:
                self.metadata_store.version = version
            return version
        return self.metadata_store.bump()

    def publish_metadata(self) -> None:
        """Publish committed changes without reloading the catalog."""
        with self._lock:
            version = self._published_catalog_version()
            service = self.metadata_service
            if service is None:
                self._metadata_published_version = version
            else:
                published = getattr(
                    self,
                    "_metadata_published_version",
                    None,
                )
                if published is None or version < published:
                    service.publish(self.metadata, version)
                    self._metadata_published_version = version
                elif version > published:
                    catalog = getattr(self, "catalog", None)
                    change_log_after = getattr(
                        catalog,
                        "change_log_after",
                        None,
                    )
                    if not callable(change_log_after):
                        change_log_after = getattr(
                            self.repository,
                            "change_log_after",
                            None,
                        )
                    apply_changes = getattr(service, "apply_changes", None)
                    applied = False
                    if callable(change_log_after) and callable(apply_changes):
                        try:
                            changes = change_log_after(published)
                            for change_version, payload in changes:
                                apply_changes(change_version, payload)
                                self._metadata_published_version = change_version
                            applied = bool(changes)
                        except Exception:
                            log.warning(
                                "catalog: incremental metadata publication failed; "
                                "sending a full snapshot",
                                exc_info=True,
                            )
                    if not applied:
                        service.publish(self.metadata, version)
                        self._metadata_published_version = version

        log.info(
            "catalog: %d database(s), snapshot version %d",
            len(self.metadata.databases),
            version,
        )

    def refresh_metadata(self) -> None:
        """Explicit/startup reload and republish; never used by normal DDL."""
        with self._metadata_write_lock():
            mirror = getattr(self, "catalog_mirror", None)
            if mirror is not None and getattr(self, "repository", None) is None:
                self.metadata = mirror.load(self.catalog)
                version = self._published_catalog_version()
                self._metadata_published_version = version
            else:
                self.metadata = self.repository.load()
                version = self._published_catalog_version()
                if self.metadata_service is not None:
                    self.metadata_service.publish(self.metadata, version)
                self._metadata_published_version = version

        log.info(
            "catalog: reloaded %d database(s), snapshot version %d",
            len(self.metadata.databases),
            version,
        )

    def snapshot(self):
        """Current catalog snapshot (read by the PG catalog and health)."""
        return self.metadata

    def record_query(self) -> None:
        with self._stats_lock:
            self.stats["queries"] += 1

    def record_error(self) -> None:
        with self._stats_lock:
            self.stats["errors"] += 1
