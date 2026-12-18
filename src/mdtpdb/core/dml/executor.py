"""Permanent DML execution for the coordinator process.

The write-scheduler process owns the durable DML queue/WAL and calls the
coordinator RPC, which invokes this executor; the executor uses the DML worker
pool for the heavy file work.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Callable
from uuid import uuid4

import duckdb
import pyarrow as pa
from sqlglot import exp

from mdtpdb.catalog.metadata import Metadata
from mdtpdb.catalog.metadata_codec import encode_metadata
from mdtpdb.catalog.service import CatalogError
from mdtpdb.core.dml.queue import DmlJob
from mdtpdb.core.logger import log
from mdtpdb.sql.dialect import MdtpDuckDB
from mdtpdb.storage.files import FileStore
from mdtpdb.sql.rewrite import (
    PermissionChecker,
    SessionContext,
    TableResolver,
    rewrite_sql,
)


class DmlExecutor:
    """Execute one permanent-DML job or a consecutive INSERT batch."""

    def __init__(
        self,
        metadata_getter: Callable[[], Metadata],
        catalog,
        insert_worker=None,
    ) -> None:
        self._metadata_getter = metadata_getter
        self.catalog = catalog
        self.insert_worker = insert_worker

    @property
    def metadata(self) -> Metadata:
        return self._metadata_getter()

    def _dml_table(self, parts: list[str]):
        metadata = self.metadata
        db = metadata.databases.get(parts[0])
        if db is None:
            db = next(
                (
                    candidate
                    for candidate in metadata.databases.values()
                    if candidate.name.lower() == parts[0].lower()
                ),
                None,
            )
        if db is None:
            return None
        schema = db.schemas.get(parts[1])
        if schema is None:
            schema = next(
                (
                    candidate
                    for candidate in db.schemas.values()
                    if candidate.name.lower() == parts[1].lower()
                ),
                None,
            )
        if schema is None:
            return None
        return schema.tables.get(parts[2]) or next(
            (
                candidate
                for candidate in schema.tables.values()
                if candidate.name.lower() == parts[2].lower()
            ),
            None,
        )

    @staticmethod
    def _q(name: str) -> str:
        return '"' + name.replace('"', '""') + '"'

    def _insert_rows(self, connection, job: DmlJob, table) -> pa.Table:
        spec = job.spec
        definitions = ", ".join(
            f"{self._q(column.name)} {column.data_type}"
            for column in table.columns
        )
        connection.execute(f"CREATE OR REPLACE TABLE __dmp_insert ({definitions})")
        source = spec.source
        if source is None:
            from mdtpdb.catalog.service import CatalogError

            raise CatalogError("INSERT has no source")
        source_sql = source.sql(dialect=MdtpDuckDB)
        if isinstance(source, exp.Select):
            source_sql = rewrite_sql(
                source_sql,
                self.metadata,
                SessionContext(user=job.user, database=spec.database),
            )
        columns = spec.target_columns or [column.name for column in table.columns]
        column_sql = ", ".join(self._q(name) for name in columns)
        connection.execute(
            f"INSERT INTO __dmp_insert ({column_sql}) {source_sql}"
        )
        return connection.execute(
            "SELECT * FROM __dmp_insert"
        ).fetch_arrow_table()

    def _try_remote_insert(
        self,
        spec,
        jobs: list[DmlJob],
        table,
        *,
        user: str | None,
        operation_id: str,
    ) -> list[int] | None:
        """Run INSERT work in the dedicated worker when it is applicable."""
        if self.insert_worker is None or table.partition_strategy:
            return None
        prepared = self.catalog.prepare_ingest(
            spec.parts,
            column_count=len(table.columns),
            database_hint=spec.database,
            user=user,
            mode="append",
            operation_id=operation_id,
        )
        if prepared.get("partitioned"):
            return None
        payload_jobs = [
            {
                "operation_id": job.operation_id,
                "sql": job.spec.sql,
                "user": job.user,
                "database": job.spec.database,
            }
            for job in jobs
        ]
        rows = self.insert_worker.execute_insert_batch(
            metadata=encode_metadata(self.metadata),
            jobs=payload_jobs,
            file_path=prepared["file_path"],
        )
        self.catalog.commit_ingest(
            prepared,
            rows=sum(rows),
            column_count=len(table.columns),
            user=user,
            mode="append",
            operation_id=operation_id,
        )
        return rows

    def _try_remote_partitioned_insert(
        self,
        spec,
        jobs: list[DmlJob],
        table,
        *,
        user: str | None,
        operation_id: str,
    ) -> list[int] | None:
        if self.insert_worker is None or not table.partition_strategy:
            return None
        token = operation_id or uuid4().hex[:12]
        prepared = self.catalog.prepare_ingest(
            spec.parts,
            column_count=len(table.columns),
            database_hint=spec.database,
            user=user,
            mode="append",
            operation_id=token,
        )
        if not prepared.get("partitioned"):
            return None
        staging = Path(prepared["location"]) / ".ingest-staging" / token
        payload_jobs = [
            {
                "operation_id": job.operation_id,
                "sql": job.spec.sql,
                "user": job.user,
                "database": job.spec.database,
            }
            for job in jobs
        ]
        try:
            result = self.insert_worker.execute_partitioned_insert(
                metadata=encode_metadata(self.metadata),
                database=prepared["database"],
                schema=prepared["schema"],
                table=prepared["table"],
                staging_dir=str(staging),
                operation_id=token,
                jobs=payload_jobs,
            )
            rows = [int(item) for item in result.get("rows") or []]
            groups = result.get("groups") or []
            if groups:
                self.catalog.commit_partitioned_ingest(
                    spec.parts,
                    groups,
                    column_count=len(table.columns),
                    database_hint=spec.database,
                    user=user,
                    mode="append",
                    operation_id=token,
                )
            return rows
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def _try_remote_dml_rewrite(
        self,
        job: DmlJob,
        table,
    ) -> int | None:
        """Run non-partitioned UPDATE/DELETE in the DML worker."""
        spec = job.spec
        if (
            self.insert_worker is None
            or table.partition_strategy
            or spec.kind not in ("update", "delete")
            or not table.files
        ):
            return None
        prefix = f"dml-{job.operation_id}-"
        if any(name.startswith(prefix) for name in table.files):
            return 0
        result = self.insert_worker.execute_dml_rewrite(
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
        staging = Path(str(result["staging"]))
        rows = int(result.get("rows") or 0)
        try:
            self.catalog.replace_table_files(
                spec.parts,
                list(table.files),
                list(result.get("new_files") or []),
                staged,
                database_hint=spec.database,
                user=job.user,
                privilege=spec.kind.upper(),
            )
            return rows
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def _try_remote_partitioned_dml(
        self,
        job: DmlJob,
        table,
    ) -> int | None:
        """Run partitioned UPDATE/DELETE in the DML worker."""
        spec = job.spec
        if (
            self.insert_worker is None
            or not table.partition_strategy
            or spec.kind not in ("update", "delete")
        ):
            return None
        prefix = f"dml-{job.operation_id}-"
        if any(
            name.startswith(prefix)
            for partition in table.partitions
            for name in partition.files
        ):
            return 0
        candidates = self.partitioned_dml_candidates(job, table)
        candidate_names = [p.name for p in candidates if p.files]
        if not candidate_names:
            return 0

        folder = table.location
        if not folder:
            database = self.metadata.databases.get(spec.database)
            if database is None:
                return None
            folder = str(Path(database.location) / spec.schema / spec.table)
        folder_path = Path(folder)

        lease_tokens: list[str] = []
        staging: Path | None = None
        try:
            for name in sorted(candidate_names):
                lease_tokens.append(
                    self.catalog.acquire_partition_lease(
                        spec.database,
                        spec.schema,
                        spec.table,
                        name,
                        owner=f"dml:{job.operation_id}",
                    )
                )
            result = self.insert_worker.execute_partitioned_dml(
                metadata=encode_metadata(self.metadata),
                job={
                    "operation_id": job.operation_id,
                    "sql": spec.sql,
                    "user": job.user,
                    "database": spec.database,
                },
                candidate_names=sorted(candidate_names),
            )
            if result.get("already_applied"):
                return 0
            raw_replacements = result.get("replacements") or []
            replacements: dict[str, dict] = {}
            for item in raw_replacements:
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
            rows = int(result.get("rows") or 0)
            if replacements:
                self.catalog.replace_partition_files(
                    spec.parts,
                    replacements,
                    database_hint=spec.database,
                    user=job.user,
                    privilege=spec.kind.upper(),
                )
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
                            (partition_folder / name).unlink(missing_ok=True)
                        except OSError as exc:
                            log.warning(
                                "pg: cannot remove old partition file %s: %s",
                                partition_folder / name,
                                exc,
                            )
            return rows
        finally:
            for token in lease_tokens:
                self.catalog.release_partition_lease(token)
            if staging is not None:
                shutil.rmtree(staging, ignore_errors=True)

    def _commit_insert_data(
        self,
        spec,
        data,
        *,
        user: str | None,
        operation_id: str,
    ) -> None:
        prepared = self.catalog.prepare_ingest(
            spec.parts,
            column_count=int(data.num_columns),
            database_hint=spec.database,
            user=user,
            mode="append",
            operation_id=operation_id,
        )
        if prepared.get("partitioned"):
            # Partition routing remains a legacy catalog call until the
            # partitioned ingestion job is moved to a data worker.
            self.catalog.ingest(
                spec.parts,
                data,
                database_hint=spec.database,
                user=user,
                mode="append",
                operation_id=operation_id,
            )
            return
        try:
            FileStore.write_parquet_atomic(
                data,
                prepared["file_path"],
            )
        except Exception as exc:
            raise CatalogError(
                f"cannot write parquet '{prepared['file_path']}': {exc}"
            ) from exc
        self.catalog.commit_ingest(
            prepared,
            rows=int(data.num_rows),
            column_count=int(data.num_columns),
            user=user,
            mode="append",
            operation_id=operation_id,
        )

    def execute_insert_batch(self, jobs: list[DmlJob]) -> list[int]:
        """Write consecutive INSERT jobs into one parquet file."""
        if not jobs:
            return []
        spec = jobs[0].spec
        table = self._dml_table(spec.parts)
        if table is None:
            from mdtpdb.catalog.service import CatalogError

            raise CatalogError(
                f"table '{spec.schema}.{spec.table}' does not exist"
            )
        batch_id = jobs[0].operation_id
        expected_file = f"dml-{batch_id}.parquet"
        if expected_file in table.files:
            return [0] * len(jobs)

        if table.partition_strategy:
            remote_rows = self._try_remote_partitioned_insert(
                spec,
                jobs,
                table,
                user=jobs[0].user,
                operation_id=batch_id,
            )
            if remote_rows is not None:
                return remote_rows
        remote_rows = self._try_remote_insert(
            spec,
            jobs,
            table,
            user=jobs[0].user,
            operation_id=batch_id,
        )
        if remote_rows is not None:
            return remote_rows

        connection = duckdb.connect(":memory:")
        try:
            tables = [
                self._insert_rows(connection, job, table) for job in jobs
            ]
            if len(tables) == 1:
                data = tables[0]
            else:
                data = pa.concat_tables(tables)
            self._commit_insert_data(
                spec,
                data,
                user=jobs[0].user,
                operation_id=batch_id,
            )
            return [int(item.num_rows) for item in tables]
        finally:
            connection.close()

    def _rewrite_dml_statement(self, spec, job) -> str:
        """Prepare the per-file DML SQL without table qualifiers.

        The target is replaced with the per-file temporary table.  If the
        original target had no alias, qualified references such as
        ``DELETE FROM public.p WHERE public.p.id = 1`` are unqualified so they
        resolve against ``__dmp_file``; catalog tables in subqueries/USING are
        then rewritten to parquet reads by the normal catalog rewriter.
        """
        modified = spec.expression.copy()
        target = modified.this
        if isinstance(target, exp.Schema):
            target = target.this
        if isinstance(target, exp.Table) and not target.args.get("alias"):
            original_name = target.name
            target_name = (original_name or "").lower()
            target_db = (target.db or "").lower()
            target_catalog = (target.catalog or "").lower()
            # Keep the original table name as a target alias so qualified
            # target columns remain unambiguous in USING/self-subqueries.
            target.set(
                "alias",
                exp.TableAlias(this=exp.to_identifier(original_name)),
            )
            for column in modified.find_all(exp.Column):
                if (column.table or "").lower() != target_name:
                    continue
                if target_db and (column.db or "").lower() != target_db:
                    continue
                if target_catalog and (column.catalog or "").lower() != target_catalog:
                    continue
                column.set("db", None)
                column.set("catalog", None)
        target.set("this", exp.Identifier(this="__dmp_file"))
        target.set("db", None)
        target.set("catalog", None)
        return rewrite_sql(
            modified.sql(dialect=MdtpDuckDB),
            self.metadata,
            SessionContext(user=job.user, database=spec.database),
            temp_tables={"__dmp_file"},
            implicit_alias=True,
        )

    def partitioned_dml_candidates(self, job, table):
        spec = job.spec
        resolver = TableResolver(
            self.metadata,
            SessionContext(user=job.user, database=spec.database),
            PermissionChecker(self.metadata, job.user),
            set(),
        )
        return resolver.selected_partitions_for_dml(table, spec.expression)

    def prepare_partitioned_dml(
        self,
        connection,
        job: DmlJob,
        table,
        folder_path: Path,
        candidates,
    ) -> tuple[int, dict[str, dict], Path]:
        """Rewrite selected partitions into staging files without committing."""
        spec = job.spec
        prefix = f"dml-{job.operation_id}-"
        dml_sql = self._rewrite_dml_statement(spec, job)

        staging = folder_path / ".dml-staging" / job.operation_id
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True, exist_ok=True)
        replacements: dict[str, dict] = {}
        rows_affected = 0
        try:
            for partition in sorted(candidates, key=lambda item: item.name):
                if not partition.files:
                    continue
                partition_folder = folder_path / (
                    partition.directory or f"partitions/{partition.name}"
                )
                expected = list(partition.files)
                new_files: list[str] = []
                staged: dict[str, Path] = {}
                deleted = 0
                changed = False
                for index, name in enumerate(expected):
                    source_path = partition_folder / name
                    connection.execute(
                        "CREATE OR REPLACE TABLE __dmp_file AS "
                        f"SELECT * FROM read_parquet("
                        f"{exp.Literal.string(str(source_path)).sql(dialect=MdtpDuckDB)})"
                    )
                    affected = connection.execute(
                        dml_sql + " RETURNING 1"
                    ).fetchall()
                    if not affected:
                        new_files.append(name)
                        continue
                    changed = True
                    rows_affected += len(affected)
                    if spec.kind == "delete":
                        remaining = connection.execute(
                            "SELECT count(*) FROM __dmp_file"
                        ).fetchone()[0]
                        deleted += len(affected)
                        if remaining == 0:
                            continue
                    data = connection.execute(
                        "SELECT * FROM __dmp_file"
                    ).fetch_arrow_table()
                    new_name = f"{prefix}{partition.name}-{index:06d}.parquet"
                    staged_path = staging / new_name
                    FileStore.write_parquet_atomic(data, staged_path)
                    staged[new_name] = staged_path
                    new_files.append(new_name)

                if not changed:
                    continue
                new_rows = (
                    max(0, partition.rows - deleted)
                    if spec.kind == "delete"
                    else partition.rows
                )
                new_bytes = 0
                for name in new_files:
                    final = staged.get(name) or (partition_folder / name)
                    new_bytes += final.stat().st_size
                replacements[partition.name] = {
                    "expected_files": expected,
                    "new_files": new_files,
                    "staged_files": staged,
                    "rows": new_rows,
                    "file_bytes": new_bytes,
                    "old_files": [
                        name for name in expected if name not in new_files
                    ],
                }
            return rows_affected, replacements, staging
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise

    def _execute_partitioned_dml(self, connection, job: DmlJob, table) -> int:
        """Rewrite touched partitions and commit their manifest atomically."""
        spec = job.spec
        database = self.metadata.databases.get(spec.database)
        if database is None:
            database = next(
                (
                    candidate
                    for candidate in self.metadata.databases.values()
                    if candidate.name.lower() == spec.database.lower()
                ),
                None,
            )
        if database is None:
            raise CatalogError(f"database '{spec.database}' does not exist")

        folder = table.location
        if not folder:
            folder = str(Path(database.location) / spec.schema / spec.table)
        folder_path = Path(folder)

        prefix = f"dml-{job.operation_id}-"
        if any(
            name.startswith(prefix)
            for partition in table.partitions
            for name in partition.files
        ):
            return 0

        candidates = self.partitioned_dml_candidates(job, table)
        lease_tokens: list[str] = []
        staging = None
        try:
            for partition in sorted(candidates, key=lambda item: item.name):
                if partition.files:
                    lease_tokens.append(
                        self.catalog.acquire_partition_lease(
                            spec.database,
                            spec.schema,
                            spec.table,
                            partition.name,
                            owner=f"dml:{job.operation_id}",
                        )
                    )
            rows_affected, replacements, staging = self.prepare_partitioned_dml(
                connection,
                job,
                table,
                folder_path,
                candidates,
            )
            if replacements:
                self.catalog.replace_partition_files(
                    spec.parts,
                    replacements,
                    database_hint=spec.database,
                    user=job.user,
                    privilege=spec.kind.upper(),
                )
                # Old files are no longer referenced. Best-effort cleanup;
                # failure here must not invalidate the committed manifest.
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
                        partition.directory or f"partitions/{partition.name}"
                    )
                    for name in item.get("old_files", []):
                        if name in item.get("new_files", []):
                            continue
                        try:
                            (partition_folder / name).unlink(missing_ok=True)
                        except OSError as exc:
                            log.warning(
                                "pg: cannot remove old partition file %s: %s",
                                partition_folder / name,
                                exc,
                            )
            return rows_affected
        finally:
            for token in lease_tokens:
                self.catalog.release_partition_lease(token)
            if staging is not None:
                shutil.rmtree(staging, ignore_errors=True)

    def prepare_nonpartitioned_dml(
        self,
        connection,
        job: DmlJob,
        table,
        folder_path: Path,
    ) -> tuple[int, list[str], dict[str, Path], Path] | None:
        """Rewrite a non-partitioned table and prepare staged files.

        Returns ``None`` when the operation is already reflected in the table
        manifest. No catalog commit is performed here; the caller validates
        the manifest CAS and commits the returned replacement.
        """
        spec = job.spec
        if not table.files:
            raise CatalogError(
                "permanent DML requires a managed table with a file manifest"
            )
        prefix = f"dml-{job.operation_id}-"
        if any(name.startswith(prefix) for name in table.files):
            return None

        dml_sql = self._rewrite_dml_statement(spec, job)
        staging = folder_path / ".dml-staging" / job.operation_id
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True, exist_ok=True)

        new_files: list[str] = []
        staged: dict[str, Path] = {}
        rows_affected = 0
        try:
            for index, name in enumerate(table.files):
                source_path = folder_path / name
                connection.execute(
                    "CREATE OR REPLACE TABLE __dmp_file AS "
                    f"SELECT * FROM read_parquet("
                    f"{exp.Literal.string(str(source_path)).sql(dialect=MdtpDuckDB)})"
                )
                affected = connection.execute(
                    dml_sql + " RETURNING 1"
                ).fetchall()
                if not affected:
                    new_files.append(name)
                    continue
                rows_affected += len(affected)

                if spec.kind == "delete":
                    remaining = connection.execute(
                        "SELECT count(*) FROM __dmp_file"
                    ).fetchone()[0]
                    if remaining == 0:
                        continue

                data = connection.execute(
                    "SELECT * FROM __dmp_file"
                ).fetch_arrow_table()
                new_name = f"{prefix}{index:06d}.parquet"
                staged_path = staging / new_name
                FileStore.write_parquet_atomic(data, staged_path)
                staged[new_name] = staged_path
                new_files.append(new_name)

            if not new_files:
                definitions = ", ".join(
                    f"{self._q(column.name)} {column.data_type}"
                    for column in table.columns
                )
                connection.execute(
                    f"CREATE OR REPLACE TABLE __dmp_file ({definitions})"
                )
                data = connection.execute(
                    "SELECT * FROM __dmp_file"
                ).fetch_arrow_table()
                new_name = f"{prefix}empty.parquet"
                staged_path = staging / new_name
                FileStore.write_parquet_atomic(data, staged_path)
                staged[new_name] = staged_path
                new_files.append(new_name)
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise

        return rows_affected, new_files, staged, staging

    def execute_job(self, job: DmlJob) -> int:
        spec = job.spec
        table = self._dml_table(spec.parts)
        if table is None:
            from mdtpdb.catalog.service import CatalogError

            raise CatalogError(
                f"table '{spec.schema}.{spec.table}' does not exist"
            )

        connection = duckdb.connect(":memory:")
        try:
            if table.partition_strategy and spec.kind != "insert":
                remote_rows = self._try_remote_partitioned_dml(job, table)
                if remote_rows is not None:
                    return remote_rows
                return self._execute_partitioned_dml(connection, job, table)

            if spec.kind == "insert":
                if table.partition_strategy:
                    remote_rows = self._try_remote_partitioned_insert(
                        spec,
                        [job],
                        table,
                        user=job.user,
                        operation_id=job.operation_id,
                    )
                    if remote_rows is not None:
                        return int(remote_rows[0])
                remote_rows = self._try_remote_insert(
                    spec,
                    [job],
                    table,
                    user=job.user,
                    operation_id=job.operation_id,
                )
                if remote_rows is not None:
                    return int(remote_rows[0])
                rows = self._insert_rows(connection, job, table)
                self._commit_insert_data(
                    spec,
                    rows,
                    user=job.user,
                    operation_id=job.operation_id,
                )
                return int(rows.num_rows)

            remote_rows = self._try_remote_dml_rewrite(job, table)
            if remote_rows is not None:
                return remote_rows

            folder = table.location
            if not folder:
                database = self.metadata.databases[spec.database]
                folder = str(Path(database.location) / spec.schema / spec.table)
            prepared = self.prepare_nonpartitioned_dml(
                connection,
                job,
                table,
                Path(folder),
            )
            if prepared is None:
                return 0
            rows_affected, new_files, staged, staging = prepared
            try:
                self.catalog.replace_table_files(
                    spec.parts,
                    list(table.files),
                    new_files,
                    staged,
                    database_hint=spec.database,
                    user=job.user,
                    privilege=spec.kind.upper(),
                )
                return rows_affected
            finally:
                shutil.rmtree(staging, ignore_errors=True)
        finally:
            connection.close()
