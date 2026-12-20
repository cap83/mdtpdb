# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""In-memory read model for session metadata snapshots."""

from __future__ import annotations

from typing import Any

from mdtpdb.catalog.metadata.model import Metadata, MetadataEntity
from mdtpdb.catalog.metadata.codec import (
    build_metadata,
    decode_change_set,
    decode_entities,
)

_KIND_TYPES = {cls.__name__: cls for cls in MetadataEntity.all()}


def _store(entities: list[MetadataEntity]) -> dict[type, dict[int, MetadataEntity]]:
    result: dict[type, dict[int, MetadataEntity]] = {}
    for obj in entities:
        result.setdefault(type(obj), {})[obj.id] = obj
    return result


def _flatten(store: dict[type, dict[int, MetadataEntity]]) -> list[MetadataEntity]:
    return [obj for items in store.values() for obj in items.values()]


class MetadataReadModel:
    """Versioned session-facing catalog snapshot.

    The read model keeps independent entity objects and rebuilds the nested
    query snapshot from them. A change set is applied to a copy first, so an
    invalid change cannot leave the published snapshot partially updated.
    """

    def __init__(self) -> None:
        self._store: dict[type, dict[int, MetadataEntity]] = {}
        self._name = ""
        self._metadata_version = "1.0"
        self._snapshot: Metadata | None = None

    @property
    def snapshot(self) -> Metadata | None:
        return self._snapshot

    def load_snapshot(self, payload: dict[str, Any]) -> Metadata:
        if not isinstance(payload, dict):
            raise TypeError("metadata snapshot must be an object")
        entities = decode_entities(payload.get("entities") or [])
        snapshot = build_metadata(
            entities,
            name=str(payload.get("name") or ""),
            version=str(payload.get("version") or "1.0"),
        )
        self._store = _store(entities)
        self._name = snapshot.name
        self._metadata_version = snapshot.version
        self._snapshot = snapshot
        return snapshot

    def apply_change_set(self, payload: dict[str, Any]) -> Metadata:
        if self._snapshot is None:
            raise RuntimeError("metadata snapshot is not loaded")
        decoded = decode_change_set(payload)
        store = {cls: dict(items) for cls, items in self._store.items()}
        for obj in decoded["entities"]:
            store.setdefault(type(obj), {})[obj.id] = obj
        for record in decoded["deleted"]:
            cls = _KIND_TYPES.get(record["kind"])
            if cls is not None:
                store.setdefault(cls, {}).pop(record["id"], None)
        entities = _flatten(store)
        snapshot = build_metadata(
            entities,
            name=self._name,
            version=self._metadata_version,
        )
        self._store = store
        self._snapshot = snapshot
        return snapshot
