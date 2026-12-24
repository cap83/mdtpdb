# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Coordinator-side orchestration for ``ALTER TABLE ... REORDER BY``.

The DML worker performs the DuckDB sort/COPY. This helper owns leases,
manifest CAS, staging cleanup and old-file retention, keeping the generic
``DmlExecutor`` facade small.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Callable

from mdtpdb.catalog.metadata.codec import encode_metadata
from mdtpdb.dml.scheduler.queue import DmlJob
from mdtpdb.runtime.logger import log


class ReorderExecutor:
    """Execute one REORDER job through the DML worker and catalog CAS."""

    def __init__(
        self,
        metadata_getter: Callable,
        catalog,
        insert_worker=None,
        *,
        can_delete_data: Callable[[], bool] | None = None,
        folder_resolver: Callable | None = None,
    ) -> None:
        self._metadata_getter = metadata_getter
        self.catalog = catalog
        self.insert_worker = insert_worker
        self._can_delete_data = can_delete_data or (lambda: True)
        self._folder_resolver = folder_resolver

    @property
    def metadata(self):
        return self._metadata_getter()

    def _folder(self, spec, table) -> Path | None:
        if self._folder_resolver is not None:
            return self._folder_resolver(spec, table)
        folder = table.location
        if folder:
            return Path(folder)
        database = self.metadata.databases.get(spec.database)
        if database is None:
            return None
        return Path(database.location) / spec.schema / spec.table

    def _can_delete(self) -> bool:
        try:
            return bool(self._can_delete_data())
        except Exception:
            log.warning(
                "dml: cannot verify reader leases; retaining old files",
                exc_info=True,
            )
            return False

    def _remove_old_files(
        self,
        folder: Path | None,
        old_files: list[str],
        new_files: list[str],
        label: str,
    ) -> None:
        if folder is None:
            return
        if not self._can_delete():
            log.info("dml: active readers retain old files for %s", label)
            return
        for name in old_files:
            if name in new_files:
                continue
            try:
                (folder / name).unlink(missing_ok=True)
            except OSError as exc:
                log.warning(
                    "dml: cannot remove old file %s: %s",
                    folder / name,
                    exc,
                )

    def execute(self, job: DmlJob, table) -> int | None:
        if self.insert_worker is None or job.spec.kind != "reorder":
            return None
        if table.partition_strategy:
            return self._execute_partitioned(job, table)
        return self._execute_nonpartitioned(job, table)

    def _execute_nonpartitioned(self, job: DmlJob, table) -> int:
        spec = job.spec
        if not table.files:
            return 0
        new_name = f"reorder-{job.operation_id}.parquet"
        if new_name in table.files:
            return 0
        folder = self._folder(spec, table)
        staging = (
            folder / ".reorder-staging" / job.operation_id
            if folder is not None
            else None
        )
        try:
            result = self.insert_worker.execute_reorder(
                metadata=encode_metadata(self.metadata),
                job={
                    "operation_id": job.operation_id,
                    "sql": spec.sql,
                    "user": job.user,
                    "database": spec.database,
                },
            )
            if result.get("already_applied"):
                return 0
            staged = {
                str(item["name"]): Path(str(item["path"]))
                for item in result.get("staged", [])
            }
            if result.get("staging"):
                staging = Path(str(result["staging"]))
            new_files = list(result.get("new_files") or [])
            rows = int(result.get("rows") or 0)
            self.catalog.replace_table_files(
                spec.parts,
                list(table.files),
                new_files,
                staged,
                database_hint=spec.database,
                user=job.user,
                privilege="UPDATE",
            )
            self._remove_old_files(
                folder,
                list(table.files),
                new_files,
                f"{spec.database}.{spec.schema}.{spec.table}",
            )
            return rows
        finally:
            if staging is not None:
                shutil.rmtree(staging, ignore_errors=True)

    def _execute_partitioned(self, job: DmlJob, table) -> int:
        spec = job.spec
        candidates = [
            partition
            for partition in table.partitions
            if getattr(partition, "state", "active") == "active"
            and partition.files
        ]
        if not candidates:
            return 0
        prefix = f"reorder-{job.operation_id}-"
        if all(
            any(name.startswith(prefix) for name in partition.files)
            for partition in candidates
        ):
            return 0
        folder_path = self._folder(spec, table)
        if folder_path is None:
            return 0

        lease_tokens: list[str] = []
        staging = folder_path / ".reorder-staging" / job.operation_id
        try:
            for partition in sorted(candidates, key=lambda item: item.name):
                lease_tokens.append(
                    self.catalog.acquire_partition_lease(
                        spec.database,
                        spec.schema,
                        spec.table,
                        partition.name,
                        owner=f"reorder:{job.operation_id}",
                    )
                )
            result = self.insert_worker.execute_partitioned_reorder(
                metadata=encode_metadata(self.metadata),
                job={
                    "operation_id": job.operation_id,
                    "sql": spec.sql,
                    "user": job.user,
                    "database": spec.database,
                },
                candidate_names=sorted(
                    partition.name for partition in candidates
                ),
            )
            if result.get("already_applied"):
                return 0
            replacements: dict[str, dict] = {}
            for item in result.get("replacements") or []:
                staged = {
                    str(part["name"]): Path(str(part["path"]))
                    for part in item.get("staged_files") or []
                }
                replacements[str(item["partition"])] = {
                    "expected_files": list(item.get("expected_files") or []),
                    "new_files": list(item.get("new_files") or []),
                    "staged_files": staged,
                    "rows": int(item.get("rows") or 0),
                    "file_bytes": int(item.get("file_bytes") or 0),
                    "old_files": list(item.get("old_files") or []),
                }
            if result.get("staging"):
                staging = Path(str(result["staging"]))
            if replacements:
                self.catalog.replace_partition_files(
                    spec.parts,
                    replacements,
                    database_hint=spec.database,
                    user=job.user,
                    privilege="UPDATE",
                )
                if self._can_delete():
                    for partition_name, item in replacements.items():
                        partition = next(
                            (
                                candidate
                                for candidate in table.partitions
                                if candidate.name == partition_name
                            ),
                            None,
                        )
                        if partition is None:
                            continue
                        partition_folder = folder_path / (
                            partition.directory
                            or f"partitions/{partition.name}"
                        )
                        for name in item.get("old_files", []):
                            if name in item.get("new_files", []):
                                continue
                            try:
                                (partition_folder / name).unlink(
                                    missing_ok=True
                                )
                            except OSError as exc:
                                log.warning(
                                    "dml: cannot remove old partition file "
                                    "%s: %s",
                                    partition_folder / name,
                                    exc,
                                )
                else:
                    log.info(
                        "dml: active readers retain old partition files "
                        "for %s",
                        spec.table,
                    )
            return int(result.get("rows") or 0)
        finally:
            for token in lease_tokens:
                self.catalog.release_partition_lease(token)
            if staging is not None:
                shutil.rmtree(staging, ignore_errors=True)
