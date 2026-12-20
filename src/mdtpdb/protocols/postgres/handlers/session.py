# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL connection session/reader lifecycle mixin."""

from __future__ import annotations

import re
import threading
from pathlib import Path

import pyarrow as pa

from mdtpdb.runtime.arrow_align import aligned_reader, aligned_stream_reader
from mdtpdb.runtime.logger import log
from mdtpdb.protocols.postgres.pg_types import (
    normalize_batch_for_pg,
    normalize_for_pg,
    normalize_schema_for_pg,
)
from mdtpdb.protocols.flight.flight_client import MdtpFlightClient
from mdtpdb.protocols.postgres.text import empty_reader, strip_sql_comments


_TRANSACTION_CONTROL = (
    "begin",
    "start transaction",
    "commit",
    "rollback",
    "end",
    "abort",
    "savepoint",
    "release",
)

_PLAIN_DML = re.compile(
    r"^\s*(?:insert|update|delete|merge)\b",
    re.IGNORECASE,
)

_RETURNING = re.compile(r"\breturning\b", re.IGNORECASE)

def _is_transaction_control(sql: str) -> bool:
    statement = sql.strip().lower().rstrip(";")
    return any(
        statement == prefix or statement.startswith(prefix + " ")
        for prefix in _TRANSACTION_CONTROL
    )

def _is_plain_dml(sql: str) -> bool:
    """DML without RETURNING has no result set in PostgreSQL.

    DuckDB exposes an ``INSERT ...`` row count as a one-column Arrow result.
    Sending that through the extended protocol after a Describe with no
    fields makes pgJDBC raise "resultset tuples, but no field structure".
    """
    text = strip_sql_comments(sql)
    return bool(_PLAIN_DML.match(text)) and not _RETURNING.search(text)


class SessionCommandMixin:
    """Connection mixin for Flight session and reader lifecycle."""

    def _cancel_active_reader(self) -> None:
        """Stop a previously opened Flight stream on this session."""
        with self._active_lock:
            old = self._active_reader
            self._active_reader = None
            had_query = self._session_query_active or old is not None
            self._session_query_active = False
        if not had_query:
            log.info("pg: query switch: no previous stream")
            return
        log.info("pg: query switch: stopping previous stream")
        if old is not None:
            log.info("pg: closing previous reader")
            try:
                old.close()
            except Exception:
                pass
            log.info("pg: previous reader closed")
        session_id = self._session_id
        if session_id is not None:
            try:
                log.info("pg: calling cancel_query session=%s", session_id)
                # Call the in-process server directly. Using the same Flight
                # client that still owns the old do_get stream can deadlock the
                # cancel action (seen when DBeaver asks for max_rows=1000).
                self.server.cancel_query(session_id, self.user, notify=False)
                log.info("pg: cancel_query returned session=%s", session_id)
            except Exception:
                log.debug("pg: could not cancel previous query", exc_info=True)

    def _replace_flight_session(self) -> None:
        """Use a fresh Flight session for a repeated scroll query.

        DBeaver's scrollable result re-executes the same SQL with a larger
        max_rows while the previous portal is still suspended. Cancelling the
        old DuckDB query through the same session is timing-dependent; use an
        independent session for the new result and retire the old one
        asynchronously.
        """
        old_client = self._client
        with self._active_lock:
            old_reader = self._active_reader
            self._active_reader = None
            self._session_query_active = False
            self._active_sql = None
            self._active_schema = None
        if old_reader is not None:
            try:
                old_reader.close()
            except Exception:
                pass
        new_client = MdtpFlightClient(
            self.server.flight_client_location,
            tls_root_certs=self.server.flight_tls_root_certs,
        )
        session_id = new_client.login(
            user=self.user,
            password=self.password,
            database=self.database,
            client=self.client_addr,
        )
        with self._lock:
            self._client = new_client
            self._session_id = session_id
        log.info("pg: switched Flight session for scroll: old=%s new=%s", old_client is not None, session_id)
        if old_client is not None:
            def retire():
                try:
                    old_client.logout()
                except Exception:
                    log.debug("pg: could not retire previous Flight session", exc_info=True)
            threading.Thread(target=retire, daemon=True).start()

    def _query_reader(self, sql: str):
        """Stream a Flight result through PG without materialising it."""
        if self._session_query_active and self._active_sql == sql:
            self._replace_flight_session()
        else:
            self._cancel_active_reader()
        with self._lock:
            self._login()
            reader = self._client.query_reader(sql)
        self._active_reader = reader
        self._session_query_active = True
        schema = normalize_schema_for_pg(reader.schema)
        self._active_sql = sql
        self._active_schema = schema

        def stream_batches():
            log.info("pg: stream reader start")
            completed = False
            try:
                for chunk in reader:
                    yield normalize_batch_for_pg(chunk.data)
                completed = True
            finally:
                log.info("pg: stream reader finished completed=%s", completed)
                with self._active_lock:
                    if completed:
                        if self._active_reader is reader:
                            self._active_reader = None
                        self._session_query_active = False
                    # If the portal was replaced mid-stream, keep the reader
                    # reference: the next query must close its Flight stream
                    # before opening a new one, or get_flight_info can block.

        return aligned_stream_reader(schema, stream_batches())

    def _arrow_reader(self, table: pa.Table):
        """Table -> Arrow stream with aligned buffers (see arrow_align)."""
        return aligned_reader(normalize_for_pg(table))

    def _login(self) -> None:
        """Open a Flight session for the connection if there is none yet."""
        if self._client is not None:
            return

        self._client = MdtpFlightClient(
            self.server.flight_client_location,
            tls_root_certs=self.server.flight_tls_root_certs,
        )

        try:
            self._session_id = self._client.login(
                user=self.user,
                password=self.password,
                database=self.database,
                client=self.client_addr,
            )
        except Exception as exc:
            # A failed login must not leave a "half-open"
            # client: the next request will try again.
            self._client = None
            self._session_id = None

            if "too many sessions" in str(exc):
                raise RuntimeError(f"53300: {exc}") from exc
            raise

        log.info(
            "pg: opened flight session %s for user=%s",
            self._session_id,
            self.user,
        )

    @staticmethod
    def _cleanup_promotion(state) -> None:
        if not state or state.get("skip"):
            return

        for key in ("temp_path", "file_path"):
            try:
                Path(state[key]).unlink(missing_ok=True)
            except (OSError, KeyError):
                pass

    def _execute(self, sql: str) -> pa.Table:
        with self._lock:
            self._login()
            return self._client.query(sql)

    def _reader(self, sql: str):
        """
        Result as an Arrow stream for riffq.

        A table coming from Flight carries buffers that arrow-rs inside
        riffq refuses to import ("pointer ... is not aligned"). So the result
        is passed through IPC once: the reader allocates its own aligned
        buffers.
        """
        if _is_transaction_control(sql):
            return empty_reader()

        if _is_plain_dml(sql):
            # Execute for the side effect, but do not expose DuckDB's
            # synthetic row-count result set.
            self._execute(sql)
            return empty_reader()
        return self._query_reader(sql)
