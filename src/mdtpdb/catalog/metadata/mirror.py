# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Read-only catalog mirror for coordinator-side control/parsing paths.

The catalog process owns the DuckDB catalog. The coordinator keeps an
independent snapshot plus the committed change-log tail, so DML parsing,
system views and compaction planning can read current metadata without opening
the catalog database.
"""

from __future__ import annotations

from mdtpdb.catalog.metadata.model import Metadata, MetadataObject
from mdtpdb.runtime.logger import log
from mdtpdb.metadata_service.read_model import MetadataReadModel


class CatalogMirror:
    """Maintain the coordinator's snapshot of the authoritative catalog."""

    def __init__(self, on_install=None) -> None:
        self._model: MetadataReadModel | None = None
        self._snapshot: Metadata | None = None
        self._version = 0
        self._on_install = on_install

    @property
    def version(self) -> int:
        return self._version

    @property
    def snapshot(self) -> Metadata | None:
        return self._snapshot

    def install(self, metadata: Metadata) -> None:
        Metadata._instance = metadata
        # The flat registration catalog belongs to the catalog process. In the
        # coordinator, snapshots carry their own user/role/grant lists; do not
        # leave an older mutable catalog reachable as a fallback.
        MetadataObject.catalog = None
        self._snapshot = metadata
        if self._on_install is not None:
            self._on_install(metadata)

    def load(self, catalog) -> Metadata:
        snapshot = catalog.metadata_snapshot()
        model = MetadataReadModel()
        metadata = model.load_snapshot(snapshot)
        self._model = model
        self._version = int(catalog.current_version())
        self.install(metadata)
        return metadata

    def sync(self, catalog) -> Metadata:
        if self._model is None:
            return self.load(catalog)
        version = int(catalog.current_version())
        if version < self._version:
            return self.load(catalog)
        if version == self._version:
            return self._snapshot
        try:
            changes = catalog.change_log_after(self._version)
            for change_version, payload in changes:
                if change_version <= self._version:
                    continue
                if change_version != self._version + 1:
                    return self.load(catalog)
                self._snapshot = self._model.apply_change_set(payload)
                self._version = change_version
            if self._version < version:
                return self.load(catalog)
        except Exception:
            log.warning(
                "catalog mirror incremental update failed; reloading snapshot",
                exc_info=True,
            )
            return self.load(catalog)
        self.install(self._snapshot)
        return self._snapshot
