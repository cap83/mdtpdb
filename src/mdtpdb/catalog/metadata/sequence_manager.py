# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

from threading import Lock


class SequenceManager:
    """
    Thread-safe sequence generator.
    """

    _lock = Lock()

    _oid = 1
    _ids: dict[type, int] = {}

    @classmethod
    def reset(cls) -> int:
        with cls._lock:
            cls._oid = 1
            cls._ids: dict[type, int] = {}

    @classmethod
    def next_oid(cls) -> int:
        with cls._lock:
            value = cls._oid
            cls._oid += 1
            return value

    @classmethod
    def sync_oid(cls, value: int):
        with cls._lock:
            if value >= cls._oid:
                cls._oid = value + 1

    @classmethod
    def next_id(cls, entity_type: type) -> int:
        with cls._lock:

            current = cls._ids.get(entity_type, 1)

            cls._ids[entity_type] = current + 1

            return current

    @classmethod
    def sync_id(cls, entity_type: type, value: int):
        with cls._lock:

            current = cls._ids.get(entity_type, 1)

            if value >= current:
                cls._ids[entity_type] = value + 1
