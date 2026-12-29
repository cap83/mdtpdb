# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Catalog client facade.

Today the service implementation is still in-process, but all coordinator,
gateway, DML and compaction calls use this facade. DDL commands are encoded and
decoded through the versioned catalog command codec, so the same API can later
be backed by a remote request/reply transport.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

import pyarrow as pa

from .protocol import decode_command, encode_command


class CatalogClient:
    """Client-side facade over the catalog/transaction service."""

    def __init__(self, service) -> None:
        self._service = service

    def users_configured(self) -> bool:
        return self._service.users_configured()

    def is_superuser(self, user: str | None) -> bool:
        return self._service.is_superuser(user)

    def user_must_change_password(self, user: str | None) -> bool:
        return self._service.user_must_change_password(user)

    def create_user(
        self,
        name: str,
        password: str,
        is_superuser: bool = False,
        update: bool = False,
    ) -> dict:
        return self._service.create_user(
            name,
            password,
            is_superuser=is_superuser,
            update=update,
        )

    def change_password(
        self,
        target: str,
        new_password: str,
        requester: str | None,
    ) -> dict:
        return self._service.change_password(
            target,
            new_password,
            requester,
        )

    def authenticate(self, user: str, password: str) -> bool:
        return self._service.authenticate(user, password)

    def attach_write_scheduler(
        self,
        settings: dict,
        wal_path: str,
        coordinator_endpoints: list[str],
    ) -> list[str]:
        return self._service.attach_write_scheduler(
            settings,
            str(wal_path),
            list(coordinator_endpoints),
        )

    def detach_write_scheduler(self) -> bool:
        return self._service.detach_write_scheduler()

    def bootstrap(self, *args, **kwargs) -> dict:
        return self._service.bootstrap(*args, **kwargs)

    def execute(
        self,
        command,
        database_hint: str | None = None,
        user: str | None = None,
    ) -> pa.Table | None:
        # Exercise the process-neutral command contract even while the
        # implementation is local. The remote client will send this payload.
        encoded = encode_command(command)
        decoded = decode_command(encoded)
        return self._service.execute(
            decoded,
            database_hint=database_hint,
            user=user,
        )

    def current_version(self) -> int:
        return self._service.current_version()

    def change_log_after(self, version: int) -> list[tuple[int, dict]]:
        return self._service.change_log_after(version)

    def last_change_at(self):
        return self._service.last_change_at()

    def apply_replication_changeset(
        self,
        version: int,
        payload: dict,
    ) -> dict:
        return self._service.apply_replication_changeset(version, payload)

    def is_read_only(self) -> bool:
        return self._service.is_read_only()

    def set_read_only(self, value: bool) -> bool:
        return self._service.set_read_only(bool(value))

    def metadata_snapshot(self) -> dict:
        return self._service.metadata_snapshot()

    def get_ddl(
        self,
        object_name: str,
        *,
        database_hint: str | None = None,
        schema_hint: str | None = None,
        user: str | None = None,
    ) -> str:
        return self._service.get_ddl(
            object_name,
            database_hint=database_hint,
            schema_hint=schema_hint,
            user=user,
        )

    def sweep_orphans(self) -> dict:
        return self._service.sweep_orphans()

    def lock_snapshot(self) -> dict:
        return self._service.lock_snapshot()

    def acquire_reader_lease(
        self,
        version: int | None = None,
        owner: str | None = None,
    ) -> dict:
        return self._service.acquire_reader_lease(
            version=version,
            owner=owner,
        )

    def release_reader_lease(self, token: str | None) -> bool:
        return self._service.release_reader_lease(token)

    def has_active_readers_below(self, version: int) -> bool:
        return self._service.has_active_readers_below(version)

    def can_delete_data(self) -> bool:
        return self._service.can_delete_data()

    def assert_no_active_readers(self, operation: str) -> None:
        return self._service.assert_no_active_readers(operation)

    def find_request(self, request_id: str | None) -> dict | None:
        return self._service.find_request(request_id)

    def record_request(
        self,
        request_id: str | None,
        kind: str,
        result: dict,
    ) -> None:
        return self._service.record_request(request_id, kind, result)

    def claim_request(
        self,
        request_id: str | None,
        kind: str,
    ) -> dict | None:
        return self._service.claim_request(request_id, kind)

    def release_request(self, request_id: str | None) -> None:
        return self._service.release_request(request_id)

    def write_lock(self):
        return self._service.write_lock()

    def backup_metadata(
        self,
        target,
        metadata_db: str | None = None,
        database: str | None = None,
    ) -> dict:
        return self._service.backup_metadata(
            target,
            metadata_db,
            database=database,
        )

    def import_duckdb(
        self,
        source_path: str,
        name: str | None = None,
        user: str | None = None,
    ) -> dict:
        return self._service.import_duckdb(
            source_path,
            name,
            user=user,
        )

    def table_exists(
        self,
        parts: list[str],
        database_hint: str | None = None,
    ) -> bool:
        return self._service.table_exists(parts, database_hint)

    def check_create_access(
        self,
        parts: list[str],
        database_hint: str | None = None,
        user: str | None = None,
    ) -> None:
        return self._service.check_create_access(
            parts,
            database_hint,
            user=user,
        )

    def create_role(
        self,
        name: str,
        user: str | None = None,
    ) -> dict:
        return self._service.create_role(name, user=user)

    def drop_role(
        self,
        name: str,
        if_exists: bool = False,
        user: str | None = None,
    ) -> dict:
        return self._service.drop_role(
            name,
            if_exists=if_exists,
            user=user,
        )

    def drop_user(
        self,
        name: str,
        if_exists: bool = False,
        user: str | None = None,
    ) -> dict:
        return self._service.drop_user(
            name,
            if_exists=if_exists,
            user=user,
        )

    def grant_role(
        self,
        role_name: str,
        user_name: str,
        user: str | None = None,
    ) -> dict:
        return self._service.grant_role(
            role_name,
            user_name,
            user=user,
        )

    def revoke_role(
        self,
        role_name: str,
        user_name: str,
        user: str | None = None,
    ) -> dict:
        return self._service.revoke_role(
            role_name,
            user_name,
            user=user,
        )

    def begin_promotion(
        self,
        parts: list[str],
        database_hint: str | None = None,
        user: str | None = None,
        replace: bool = False,
        if_not_exists: bool = False,
        operation_id: str | None = None,
    ) -> dict:
        return self._service.begin_promotion(
            parts,
            database_hint,
            user=user,
            replace=replace,
            if_not_exists=if_not_exists,
            operation_id=operation_id,
        )

    def finish_promotion(self, state: dict) -> dict:
        return self._service.finish_promotion(state)

    def ingest(
        self,
        parts: list[str],
        data: pa.Table,
        database_hint: str | None = None,
        user: str | None = None,
        mode: str = "append",
        operation_id: str | None = None,
    ) -> dict:
        return self._service.ingest(
            parts,
            data,
            database_hint=database_hint,
            user=user,
            mode=mode,
            operation_id=operation_id,
        )

    def prepare_ingest(
        self,
        parts: list[str],
        *,
        column_count: int,
        database_hint: str | None = None,
        user: str | None = None,
        mode: str = "append",
        operation_id: str | None = None,
        reject_applied: bool = False,
    ) -> dict:
        return self._service.prepare_ingest(
            parts,
            column_count=column_count,
            database_hint=database_hint,
            user=user,
            mode=mode,
            operation_id=operation_id,
            reject_applied=reject_applied,
        )

    def commit_ingest(
        self,
        prepared: dict,
        *,
        rows: int,
        column_count: int,
        user: str | None = None,
        mode: str | None = None,
        operation_id: str | None = None,
    ) -> dict:
        return self._service.commit_ingest(
            prepared,
            rows=rows,
            column_count=column_count,
            user=user,
            mode=mode,
            operation_id=operation_id,
        )

    def replace_table_files(
        self,
        parts: list[str],
        expected_files: list[str],
        new_files: list[str],
        staged_files: dict[str, Path],
        database_hint: str | None = None,
        user: str | None = None,
        privilege: str = "UPDATE",
    ) -> dict:
        return self._service.replace_table_files(
            parts,
            expected_files,
            new_files,
            staged_files,
            database_hint=database_hint,
            user=user,
            privilege=privilege,
        )

    def commit_partitioned_ingest(
        self,
        parts: list[str],
        groups: list[dict],
        *,
        column_count: int = 0,
        database_hint: str | None = None,
        user: str | None = None,
        mode: str = "append",
        operation_id: str | None = None,
    ) -> dict:
        return self._service.commit_partitioned_ingest(
            parts,
            groups,
            column_count=column_count,
            database_hint=database_hint,
            user=user,
            mode=mode,
            operation_id=operation_id,
        )

    def apply_compaction(
        self,
        database: str,
        schema: str,
        table: str,
        merged_from: list[str],
        merged_to: list[str],
    ) -> bool:
        return self._service.apply_compaction(
            database,
            schema,
            table,
            merged_from,
            merged_to,
        )

    def acquire_partition_lease(
        self,
        database: str,
        schema: str,
        table: str,
        partition: str,
        *,
        owner: str,
        ttl_seconds: float = 3600.0,
    ) -> str:
        return self._service.acquire_partition_lease(
            database,
            schema,
            table,
            partition,
            owner=owner,
            ttl_seconds=ttl_seconds,
        )

    def release_partition_lease(self, token: str | None) -> None:
        return self._service.release_partition_lease(token)

    def partition_lease(
        self,
        database: str,
        schema: str,
        table: str,
        partition: str,
        *,
        owner: str,
        ttl_seconds: float = 3600.0,
    ) -> AbstractContextManager[Any]:
        return self._service.partition_lease(
            database,
            schema,
            table,
            partition,
            owner=owner,
            ttl_seconds=ttl_seconds,
        )

    def replace_partition_files(
        self,
        parts: list[str],
        replacements: dict[str, dict],
        database_hint: str | None = None,
        user: str | None = None,
        privilege: str = "UPDATE",
    ) -> dict:
        return self._service.replace_partition_files(
            parts,
            replacements,
            database_hint=database_hint,
            user=user,
            privilege=privilege,
        )

    def apply_partition_compaction(
        self,
        database: str,
        schema: str,
        table: str,
        partition_name: str,
        merged_from: list[str],
        merged_to: list[str],
    ) -> bool:
        return self._service.apply_partition_compaction(
            database,
            schema,
            table,
            partition_name,
            merged_from,
            merged_to,
        )

    def prune_expired_partitions(self, now=None) -> dict:
        return self._service.prune_expired_partitions(now)
