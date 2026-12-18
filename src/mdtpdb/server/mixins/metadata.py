"""Server metadata publication, runtime snapshot and request counters."""

from __future__ import annotations

from pathlib import Path

from mdtpdb.core.logger import log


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
        self.metadata = self.repository.load()

    def _published_catalog_version(self) -> int:
        """Use the committed catalog version when the repository exposes it.

        Repositories used by focused unit tests may only provide ``load``;
        those keep the legacy in-memory bump. Production catalogs always expose
        the durable change-log version.
        """
        current_version = getattr(self.repository, "current_version", None)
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
        """Publish the current in-memory snapshot without reloading it."""
        with self._lock:
            version = self._published_catalog_version()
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
            version = self._published_catalog_version()
            if self.metadata_service is not None:
                self.metadata_service.publish(self.metadata, version)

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
