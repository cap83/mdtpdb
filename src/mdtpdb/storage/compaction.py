"""
Parquet compaction: background and on demand.

When users load data in small blocks, the table folder accumulates many small
files: that is bad both for reads (many file opens) and for metadata. The
worker periodically finds such files and merges them into larger ones; the
same operation can be triggered manually (Flight action `compact`).

Read-side atomicity is provided by the `TableMetadata.files` manifest:

1. merged files are written next to the source files (`merged-*.parquet`);
2. the manifest is swapped atomically (old names -> new ones) and published;
3. old files are deleted only afterwards and with a `grace_seconds` delay
   (a query started on the old snapshot still has time to finish).

External tables without a manifest (registered from a ready dataset) are not
compacted: the whole folder is read for them, and swapping a file set would
not be atomic.
"""

import threading
import time
from pathlib import Path
from uuid import uuid4

import duckdb

from mdtpdb.catalog.metadata import DEFAULT_SCHEMA
from mdtpdb.core.config import CompactionConfig
from mdtpdb.core.logger import log
from mdtpdb.storage.s3 import is_s3_uri


def _quote(path: str) -> str:
    return "'" + path.replace("'", "''") + "'"


def _find(mapping: dict, name: str):
    if name in mapping:
        return mapping[name]

    lowered = name.lower()
    for key, value in mapping.items():
        if key.lower() == lowered:
            return value
    return None


class CompactionWorker(threading.Thread):
    """Background compaction thread plus manual trigger."""

    def __init__(self, catalog, snapshot, config: CompactionConfig) -> None:
        super().__init__(name="mdtpdb-compaction", daemon=True)

        self.catalog = catalog
        self.snapshot = snapshot
        self.config = config

        self._stop = threading.Event()
        self._run_lock = threading.Lock()
        self._stats_lock = threading.Lock()
        self.stats = {
            "runs": 0,
            "tables_compacted": 0,
            "files_removed": 0,
            "files_added": 0,
            "last_run": None,
            "last_error": None,
        }

    # --- lifecycle --------------------------------------------------------

    def run(self) -> None:
        log.info(
            "compaction: worker started (interval=%ss, min_files=%s, "
            "small<%sMB, target=%sMB)",
            self.config.interval_seconds,
            self.config.min_files,
            self.config.min_file_size_mb,
            self.config.target_file_size_mb,
        )

        while not self._stop.wait(self.config.interval_seconds):
            try:
                self.run_once()
            except Exception:
                log.exception("compaction: run failed")

        log.info("compaction: worker stopped")

    def stop(self) -> None:
        self._stop.set()

    def stats_snapshot(self) -> dict:
        with self._stats_lock:
            return dict(self.stats)

    # --- one pass over all tables -----------------------------------------

    def run_once(self) -> dict:
        with self._run_lock:
            metadata = self.snapshot()
            if metadata is None:
                return self.stats_snapshot()

            connection = duckdb.connect(":memory:")

            try:
                for database in list(metadata.databases.values()):
                    for schema in list(database.schemas.values()):
                        for table in list(schema.tables.values()):
                            if not table.files:
                                continue

                            try:
                                self._compact_table(
                                    database, schema, table, connection
                                )
                            except Exception:
                                log.exception(
                                    "compaction: failed for %s.%s.%s",
                                    database.name,
                                    schema.name,
                                    table.name,
                                )
            finally:
                connection.close()

            with self._stats_lock:
                self.stats["runs"] += 1
                self.stats["last_run"] = time.time()

        return self.stats_snapshot()

    # --- manual trigger ---------------------------------------------------

    def compact(
        self,
        database: str | None = None,
        schema: str | None = None,
        table: str | None = None,
        force: bool = True,
    ) -> dict:
        """
        Compact one table or the whole database.

        `force=True` (the default for a manual run) ignores the `min_files`
        threshold: two small files are enough.
        """
        with self._run_lock:
            metadata = self.snapshot()
            if metadata is None:
                raise ValueError("catalog is not ready")

            db = self._resolve_database(metadata, database)

            if table:
                schema_obj = _find(db.schemas, schema or DEFAULT_SCHEMA)
                if schema_obj is None:
                    raise ValueError(
                        f"schema '{schema}' not found in database '{db.name}'"
                    )

                table_obj = _find(schema_obj.tables, table)
                if table_obj is None:
                    raise ValueError(
                        f"table '{table}' not found in {db.name}.{schema_obj.name}"
                    )

                targets = [(db, schema_obj, table_obj)]
            else:
                targets = [
                    (db, schema_obj, table_obj)
                    for schema_obj in db.schemas.values()
                    for table_obj in schema_obj.tables.values()
                ]

            connection = duckdb.connect(":memory:")
            results = []

            try:
                for db_obj, schema_obj, table_obj in targets:
                    if not table_obj.files:
                        continue

                    try:
                        results.append(
                            self._compact_table(
                                db_obj,
                                schema_obj,
                                table_obj,
                                connection,
                                force=force,
                            )
                        )
                    except Exception as exc:
                        log.exception(
                            "compaction: manual run failed for %s.%s.%s",
                            db_obj.name,
                            schema_obj.name,
                            table_obj.name,
                        )
                        results.append(
                            {
                                "database": db_obj.name,
                                "schema": schema_obj.name,
                                "table": table_obj.name,
                                "compacted": False,
                                "error": str(exc),
                            }
                        )
            finally:
                connection.close()

        compacted = [item for item in results if item.get("compacted")]

        return {
            "database": db.name,
            "compacted": len(compacted),
            "tables": results,
        }

    @staticmethod
    def _resolve_database(metadata, name: str | None):
        if name:
            database = _find(metadata.databases, name)
            if database is None:
                raise ValueError(f"database '{name}' not found")
            return database

        if len(metadata.databases) == 1:
            return next(iter(metadata.databases.values()))

        if not metadata.databases:
            raise ValueError("no databases registered")

        raise ValueError(
            "database is required when several databases exist: "
            + ", ".join(sorted(metadata.databases))
        )

    # --- details ----------------------------------------------------------

    def _compact_table(
        self,
        database,
        schema,
        table,
        connection,
        force: bool = False,
    ) -> dict:
        outcome = {
            "database": database.name,
            "schema": schema.name,
            "table": table.name,
            "compacted": False,
            "files": len(table.files),
            "merged_from": 0,
            "merged_to": 0,
            "bytes_before": 0,
            "bytes_after": 0,
        }

        if is_s3_uri(table.location):
            # External S3 tables are read-only and are not compacted here.
            return outcome

        folder = Path(
            table.location
            or f"{database.location}/{schema.name}/{table.name}"
        )

        if not folder.is_dir():
            return outcome

        files = [
            name for name in table.files if (folder / name).is_file()
        ]
        outcome["files"] = len(files)

        if not files:
            return outcome

        sizes = {name: (folder / name).stat().st_size for name in files}

        # Clean up files dropped from the manifest by earlier merges
        # (respecting grace: a query on the old snapshot can still finish).
        self._gc(folder, set(table.files))

        if force:
            candidates = [
                name
                for name in files
                if sizes[name] < self.config.target_file_size_bytes
            ]
            minimum = 2
        else:
            candidates = [
                name
                for name in files
                if sizes[name] < self.config.min_file_size_bytes
            ]
            minimum = self.config.min_files

        if len(candidates) < minimum:
            return outcome

        batches = self._batches(candidates, sizes)
        merged_from: list[str] = []
        merged_to: list[str] = []

        for batch in batches:
            if len(batch) < 2:
                continue

            out_name = f"merged-{uuid4().hex[:12]}.parquet"
            out_path = folder / out_name

            try:
                connection.execute(
                    "COPY (SELECT * FROM read_parquet([{}])) "
                    "TO {} (FORMAT parquet)".format(
                        ", ".join(
                            _quote(str(folder / name)) for name in batch
                        ),
                        _quote(str(out_path)),
                    )
                )
            except Exception as exc:
                log.warning("compaction: merge failed for %s: %s", folder, exc)
                out_path.unlink(missing_ok=True)
                continue

            merged_from.extend(batch)
            merged_to.append(out_name)

        if not merged_to:
            return outcome

        applied = self.catalog.apply_compaction(
            database.name,
            schema.name,
            table.name,
            merged_from,
            merged_to,
        )

        if not applied:
            for name in merged_to:
                (folder / name).unlink(missing_ok=True)
            log.info(
                "compaction: %s.%s.%s changed during merge, skipped",
                database.name,
                schema.name,
                table.name,
            )
            return outcome

        referenced = set(merged_to) | {
            name for name in table.files if name not in set(merged_from)
        }
        removed = self._gc(folder, referenced)

        outcome.update(
            compacted=True,
            merged_from=len(merged_from),
            merged_to=len(merged_to),
            bytes_before=sum(sizes[name] for name in merged_from),
            bytes_after=sum(
                (folder / name).stat().st_size for name in merged_to
            ),
        )

        with self._stats_lock:
            self.stats["files_removed"] += len(merged_from)
            self.stats["files_added"] += len(merged_to)
            self.stats["tables_compacted"] += 1

        log.info(
            "compaction: %s.%s.%s merged %d file(s) into %d, removed %d old",
            database.name,
            schema.name,
            table.name,
            len(merged_from),
            len(merged_to),
            removed,
        )

        return outcome

    def _batches(self, small: list[str], sizes: dict[str, int]) -> list[list[str]]:
        """Group small files so the result is approximately target size."""
        target = self.config.target_file_size_bytes

        batches: list[list[str]] = []
        current: list[str] = []
        total = 0

        for name in sorted(small, key=lambda item: sizes[item], reverse=True):
            size = sizes[name]

            if current and total + size > target:
                batches.append(current)
                current = []
                total = 0

            current.append(name)
            total += size

        if current:
            batches.append(current)

        return batches

    def _gc(self, folder: Path, referenced: set[str]) -> int:
        """Delete files not in the manifest that are older than grace."""
        removed = 0
        deadline = time.time() - self.config.grace_seconds

        for path in folder.glob("*.parquet"):
            if path.name in referenced:
                continue

            try:
                if path.stat().st_mtime > deadline:
                    continue
                path.unlink()
                removed += 1
            except OSError as exc:
                log.warning("compaction: cannot remove %s: %s", path, exc)

        return removed
