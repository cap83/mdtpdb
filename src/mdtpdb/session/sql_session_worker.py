# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0


from mdtpdb.session.sql_session import SQLSession
import json
import logging
import multiprocessing as mp
from multiprocessing import shared_memory
import os
import queue
import shutil
import struct
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
import duckdb
import pyarrow as pa
import pyarrow.flight as flight
import zmq
from mdtpdb.catalog.enum_types import EnumTypeRegistrar
from mdtpdb.catalog.metadata.model import DEFAULT_SCHEMA
from mdtpdb.storage.parquet import (
    DEFAULT_PARQUET_COMPRESSION,
    duckdb_compression,
    normalize_parquet_compression,
)
from mdtpdb.runtime.process_job import ProcessJob
from mdtpdb.runtime.worker_limits import configure_duckdb_compatibility
from mdtpdb.runtime.process_watchdog import start_parent_watchdog
from mdtpdb.runtime.rpc_codec import decode_value, encode_value
from mdtpdb.session.slots import (
    SLOTS,
    SLOT_SIZE,
    read_slot_batch,
    read_slot_schema,
)
from mdtpdb.runtime.duckdb_extensions import configure_duckdb_extensions
from mdtpdb.runtime.session_settings import (
    CUSTOM_SESSION_SETTING_DEFAULTS,
    CUSTOM_SESSION_SETTINGS,
    canonical_session_setting,
    parse_pragma_session_setting,
    session_setting_read_sql,
    session_setting_reply_value,
    session_setting_sql,
)
from mdtpdb.runtime.trace import start_trace, trace_stage
from mdtpdb.runtime.proc_stats import process_stats
from mdtpdb.runtime.duckdb_profile import (
    finish_duckdb_profile,
    flatten_plan_nodes,
    profile_resource_fields,
    resource_deltas,
    start_duckdb_profile,
)
from mdtpdb.metadata_service import MetadataServiceClient, MetadataServiceError
from mdtpdb.protocols.postgres.pg_arrays import array_type_for_duckdb
from mdtpdb.protocols.postgres.pg_enums import (
    annotate_enum_batch,
    annotate_enum_schema,
    enum_field_markers,
)
from mdtpdb.catalog.pg_uint_types import uint_field_markers
from mdtpdb.catalog.system_types import (
    extended_array_info,
    flight_extension_name,
    system_type_field_markers,
    system_type_for_duckdb,
)
from mdtpdb.storage.type_codecs import (
    result_array_expression,
    result_text_expression,
    storage_export_sql as _storage_export_sql_v2,
)
from mdtpdb.protocols.postgres.pg_types import (
    annotate_bit_batch,
    annotate_bit_schema,
    annotate_extension_batch,
    annotate_extension_schema,
    annotate_json_batch,
    annotate_json_schema,
    annotate_pg_array_batch,
    annotate_pg_array_schema,
    annotate_timetz_batch,
    annotate_timetz_schema,
    annotate_uuid_batch,
    annotate_uuid_schema,
    materialize_dictionaries,
)


class _SharedCancelFlag:
    """Lock-free cancellation flag for a killable session worker.

    ``multiprocessing.Event`` stores sleeper/wakeup counters in semaphores.
    If the child is killed by the OS while sleeping in ``Event.wait()``, that
    child never takes its wakeup bookkeeping, and a later ``Event.set()`` can
    block forever waiting for the dead sleeper.  A single shared integer has
    no such state and is safe to reuse after a worker is killed and restarted.
    """

    def __init__(self, ctx) -> None:
        self._value = ctx.Value("i", 0, lock=False)

    def set(self) -> None:
        self._value.value = 1

    def clear(self) -> None:
        self._value.value = 0

    def is_set(self) -> bool:
        return bool(self._value.value)

    def wait(self, timeout: float | None = None) -> bool:
        deadline = (
            None
            if timeout is None
            else time.monotonic() + max(0.0, float(timeout))
        )
        while not self.is_set():
            if deadline is not None and time.monotonic() >= deadline:
                return False
            time.sleep(0.01)
        return True


# Queries whose results can be consumed lazily through a DuckDB relation.
_READ_QUERY_WORDS = frozenset({"select", "with", "values"})


def _query_relation(connection, sql: str, first_word: str):
    """Return a streaming-capable relation for read queries.

    In DuckDB 2.0 ``connection.execute(sql).to_arrow_reader()`` first copies the
    complete DB-API result into Arrow, defeating portal batching for DBeaver.
    Relations created with ``connection.sql(sql)`` stream batches lazily.
    """
    if first_word in _READ_QUERY_WORDS:
        return connection.sql(sql)
    return connection.execute(sql)


def _is_duckdb_explain_enabled(connection) -> bool:
    """Read the per-session explain-format option, defaulting to false."""
    try:
        value = connection.execute(
            session_setting_read_sql("is_duckdb_explain")
        ).fetchone()[0]
    except Exception:
        return False
    return session_setting_reply_value("is_duckdb_explain", value) == "true"


# Kill switch for rollout/benchmarking: when disabled, JSON remains text OID 25.
_JSON_OID_ENABLED = os.environ.get(
    "MDTPDB_JSON_OID", "1"
).strip().lower() not in ("0", "false", "no", "off")



def _text_wrapped_sql(
    sql: str, expressions: list[tuple[str, str]]
) -> str:
    """Re-select a read-only result with selected columns replaced."""
    base = sql.strip()
    if base.endswith(";"):
        base = base[:-1].rstrip()
    replacements = ", ".join(
        f'{expression} AS "{name.replace(chr(34), chr(34) * 2)}"'
        for name, expression in expressions
    )
    return (
        f"SELECT * REPLACE ({replacements}) "
        f"FROM ({base}) AS __mdtpdb_text"
    )


def _is_timetz(data_type) -> bool:
    return str(data_type).strip().upper() in (
        "TIMETZ",
        "TIME WITH TIME ZONE",
    )


def _storage_export_sql(sql: str, columns: list[dict]) -> str:
    """Cast parquet-lossy logical types to text for a managed CTAS export."""
    return _storage_export_sql_v2(sql, columns)
from mdtpdb.runtime.proc_io import process_io
from mdtpdb.runtime.proc_stats import process_stats
from mdtpdb.sql.explain import (
    POSTGRES_EXPLAIN_COLUMN,
    parse_explain,
    render_postgres_explain_rows,
)
from mdtpdb.sql.rewrite import RewriteError, SessionContext, rewrite_sql
from mdtpdb.sql.text import quote_string_literal
from mdtpdb.storage.files.store import fsync_directory, fsync_file
from mdtpdb.storage.files.s3 import configure_duckdb_s3

CANCEL_GRACE_SECONDS = 2.0
CANCEL_POLL_SECONDS = 0.05
PROGRESS_POLL_SECONDS = 0.1

log = logging.getLogger(__name__)


class _ZmqCommandInbox:
    """Child-side PULL adapter with the old Queue.get() interface."""

    def __init__(self, socket) -> None:
        self.socket = socket

    def get(self):
        return decode_value(
            json.loads(self.socket.recv().decode("utf-8"))
        )


class _ZmqReplyOutbox:
    """Child-side PUSH adapter with the old Queue.put() interface."""

    def __init__(self, socket) -> None:
        self.socket = socket

    def put(self, value) -> None:
        self.socket.send(json.dumps(encode_value(value)).encode("utf-8"))


def _profile_selection(partition_log: list, *, limit: int = 200) -> tuple[list[str], list[str]]:
    """Return bounded partition names and file paths from rewrite selection logs."""
    partitions: list[str] = []
    files: list[str] = []
    for entry in partition_log or []:
        if not isinstance(entry, dict):
            continue
        table = ".".join(
            str(value)
            for value in (
                entry.get("database"),
                entry.get("schema"),
                entry.get("table"),
            )
            if value
        )
        for name in entry.get("partitions") or []:
            if len(partitions) >= limit:
                break
            partitions.append(f"{table}/{name}" if table else str(name))
        for path in entry.get("files") or []:
            if len(files) >= limit:
                break
            files.append(str(path))
        if len(partitions) >= limit and len(files) >= limit:
            break
    return partitions, files


class SQLSessionWorker:

    def __init__(
        self,
        metadata_endpoint: str,
        user: str | None = None,
        database: str | None = None,
        schema: str = DEFAULT_SCHEMA,
        client: str | None = None,
        memory_limit_bytes: int = 0,
        threads: int = 0,
        sessions_dir: str | None = None,
        s3_config=None,
        extensions_config=None,
        process_memory_mb: int = 0,
        parquet_compression: str = DEFAULT_PARQUET_COMPRESSION,
        protocol: str = "flight",
        client_ip: str | None = None,
        profile_sink=None,
        profile_settings=None,
    ):
        self.process_memory_mb = int(process_memory_mb or 0)
        self._profile_sink = profile_sink
        self._profile_settings = dict(profile_settings or {})
        self._profile_queue = None
        self._profile_thread = None
        self._profile_stop = None
        self.parquet_compression = normalize_parquet_compression(
            parquet_compression
        )
        self.session = SQLSession(
            user=user,
            database=database,
            schema=schema,
            client=client,
            memory_limit_bytes=memory_limit_bytes,
            threads=threads,
            protocol=protocol,
            client_ip=client_ip,
        )
        self.pending = {}
        self.metadata_endpoint = metadata_endpoint
        self.s3_config = s3_config
        self.extensions_config = extensions_config
        self.ctx = mp.get_context("spawn")
        self._job = None

        # Session process I/O counters (updated by the child process).
        # These shared scalars deliberately use no internal lock: a worker can
        # be SIGKILLed while updating one, and a leaked lock would wedge the
        # parent's status/limit path on the next process generation.
        self.io_read = self.ctx.Value("Q", 0, lock=False)
        self.io_write = self.ctx.Value("Q", 0, lock=False)
        self.io_read_ops = self.ctx.Value("Q", 0, lock=False)
        self.io_write_ops = self.ctx.Value("Q", 0, lock=False)

        # Effective limits (the parent changes them, the child applies them).
        self.limit_memory = self.ctx.Value("Q", 0, lock=False)
        self.limit_threads = self.ctx.Value("I", 0, lock=False)

        # Cancellation: the parent sets the flag, the child interrupts DuckDB.
        self.cancel_event = _SharedCancelFlag(self.ctx)
        self.query_running = self.ctx.Value("i", 0, lock=False)
        # DuckDB reports -1 when it has no progress estimate; 0..100 otherwise.
        self.query_progress = self.ctx.Value("d", -1.0, lock=False)
        # Timestamp while the child is blocked waiting for a free result slot.
        # Used by monitoring to distinguish computation from a suspended
        # result/portal that the client is not consuming.
        self.result_wait_started = self.ctx.Value("d", 0.0, lock=False)

        self._status_lock = threading.Lock()
        self._lifecycle_lock = threading.RLock()
        self.state = "idle"
        self.current_query: str | None = None
        self.last_query: str | None = None
        self.current_query_started_at: float | None = None
        self.queries = 0
        self.last_activity = time.monotonic()
        self._query_cpu_start: float | None = None
        self._query_io_start: dict | None = None

        # Temporary tables live in a per-session DuckDB file, so the child
        # process can be closed and reopened without losing them.
        self.session_dir = (
            Path(sessions_dir or "data/tmp/sessions") / self.session.session_id
        )
        self.session_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = (self.session_dir / "session.duckdb").resolve()

        self.worker = None
        self.shm = None
        self.empty_queue = None

        # Command/reply channels are ZeroMQ PUSH/PULL; the slot queue stays
        # a small multiprocessing queue because it is shared-memory
        # backpressure, not a control channel.
        self._zmq_context = zmq.Context()
        self._command_socket = self._zmq_context.socket(zmq.PUSH)
        self._command_socket.setsockopt(zmq.LINGER, 0)
        self._command_endpoint = (
            f"tcp://127.0.0.1:"
            f"{self._command_socket.bind_to_random_port('tcp://127.0.0.1')}"
        )
        self._reply_socket = self._zmq_context.socket(zmq.PULL)
        self._reply_socket.setsockopt(zmq.LINGER, 0)
        self._reply_endpoint = (
            f"tcp://127.0.0.1:"
            f"{self._reply_socket.bind_to_random_port('tcp://127.0.0.1')}"
        )
        self._command_lock = threading.Lock()
        self._reply_lock = threading.Lock()
        self._fallback_replies = queue.Queue()
        self._start_process()

    # --- process lifecycle ------------------------------------------------

    def _start_process(self) -> None:
        # A crash may leave the previous shared-memory segment, cgroup leaf and
        # queues behind. Clean them before creating a new child with the same
        # name. A dead worker is reaped so its cgroup leaf can be released.
        old_worker = self.worker
        if old_worker is not None:
            try:
                old_worker.join(timeout=0)
            except Exception:
                pass
        if self._job is not None:
            try:
                self._job.close()
            except Exception:
                pass
            self._job = None
        if self.shm is not None:
            try:
                self.shm.close()
                self.shm.unlink()
            except Exception:
                pass
            self.shm = None
        self.empty_queue = None

        # A suspend sets the event to unwind the old child; it must not cancel
        # the first query in the reopened session.
        self.cancel_event.clear()
        self.query_running.value = 0

        self.shm = shared_memory.SharedMemory(
            create=True,
            name=self.session.session_id,
            size=SLOT_SIZE * SLOTS,
        )
        self.empty_queue = self.ctx.Queue()
        for slot in range(SLOTS):
            self.empty_queue.put(slot)

        self._profile_queue = None
        self._profile_thread = None
        self._profile_stop = None
        if self._profile_sink is not None:
            self._profile_queue = self.ctx.Queue(maxsize=2000)
            self._profile_stop = threading.Event()
            self._profile_thread = threading.Thread(
                target=self._drain_profiles,
                name=f"mdtpdb-profile-{self.session.session_id}",
                args=(
                    self._profile_queue,
                    self._profile_stop,
                    self._profile_sink,
                ),
                daemon=True,
            )
            self._profile_thread.start()

        self.worker = self.ctx.Process(
            target=self.in_process_executor,
            args=(
                self.shm.name,
                self._command_endpoint,
                self.empty_queue,
                self._reply_endpoint,
                self.metadata_endpoint,
                self.session.user,
                self.session.current_db,
                self.session.current_schema,
                str(self.db_path),
                self.s3_config,
                self.parquet_compression,
                self.extensions_config,
                dict(self.session.session_settings),
                self._profile_queue,
                self._profile_settings,
            ),
        )

        self.worker.start()
        self._job = ProcessJob.attach(
            self.worker,
            memory_limit_mb=self.process_memory_mb,
        )

    def _stop_process(self) -> None:
        worker = self.worker
        if worker is not None and worker.is_alive():
            # Let a running query unwind before asking the loop to stop.
            self.cancel_event.set()
            try:
                self._send_command(None)
            except Exception:
                pass
            worker.join(timeout=3)

            if worker.is_alive():
                worker.terminate()
                worker.join(timeout=2)

            # DuckDB can finish a C++ query before it observes the Python
            # interrupt. If terminate did not unwind it, kill the child.
            if worker.is_alive():
                worker.kill()
                worker.join(timeout=2)

        # Keep the profile queue alive until the child has fully stopped. A
        # spawned child unpickles that queue at startup; dropping the parent
        # reference first can unlink its POSIX semaphores while the child is
        # still starting, which fails with SemLock FileNotFoundError and can
        # wedge a session that is closed immediately after login.
        self._stop_profile_thread()

        if self._job is not None:
            self._job.close()
            self._job = None
        self.worker = None
        self.pending.clear()

        if self.shm is not None:
            self.shm.close()
            try:
                self.shm.unlink()
            except FileNotFoundError:
                pass

        self.shm = None
        self.empty_queue = None

    @staticmethod
    def _drain_profiles(queue, stop_event, sink) -> None:
        while True:
            try:
                record = queue.get(timeout=0.25)
            except Exception:
                if stop_event.is_set():
                    break
                continue
            if record is None:
                break
            try:
                sink(record)
            except Exception:
                log.exception("profiles: sink failed")
            if stop_event.is_set() and queue.empty():
                break

    def _stop_profile_thread(self) -> None:
        thread = self._profile_thread
        stop_event = self._profile_stop
        if stop_event is not None:
            stop_event.set()
        if thread is not None:
            thread.join(timeout=2.0)
        self._profile_thread = None
        self._profile_stop = None
        self._profile_queue = None

    def _send_command(self, command) -> None:
        with self._command_lock:
            self._command_socket.send(
                json.dumps(encode_value(command)).encode("utf-8")
            )

    def _recv_reply(self):
        try:
            return self._fallback_replies.get_nowait()
        except queue.Empty:
            pass
        with self._reply_lock:
            while True:
                # The child can be killed by the OS/OOM killer while a query
                # is waiting for its first or next batch. Do not block forever
                # on ZMQ: notice the dead process and let the query fail so the
                # PG/Flight executor thread is released instead of wedging.
                if self._reply_socket.poll(100, zmq.POLLIN):
                    payload = self._reply_socket.recv()
                    return decode_value(json.loads(payload.decode("utf-8")))
                worker = self.worker
                if worker is None or not worker.is_alive():
                    code = worker.exitcode if worker is not None else None
                    try:
                        if worker is not None:
                            worker.join(timeout=0)
                            code = worker.exitcode
                    except Exception:
                        pass
                    raise RuntimeError(
                        "session worker exited unexpectedly"
                        + (f" (exit code {code})" if code is not None else "")
                    )

    def ensure_started(self) -> None:
        """Start the child process if it was suspended."""
        with self._lifecycle_lock:
            if self.worker is not None and self.worker.is_alive():
                return
            self._start_process()

    def is_started(self) -> bool:
        return self.worker is not None and self.worker.is_alive()

    def suspend(self) -> bool:
        """Close the child process, keeping the session DuckDB file."""
        with self._lifecycle_lock:
            if not self.is_started():
                return False
            if self.state != "idle":
                return False

            self._stop_process()
            return True

    def close(self) -> None:
        """Stop the session process and remove its temporary database."""
        with self._lifecycle_lock:
            self._stop_process()
            try:
                self._command_socket.close(linger=0)
                self._reply_socket.close(linger=0)
                self._zmq_context.term()
            except Exception:
                pass
            shutil.rmtree(self.session_dir, ignore_errors=True)

    def reconfigure(self, database=None, schema=None) -> None:
        """Change the session database/schema and restart the DuckDB child.

        The session database file (including temporary tables) is preserved;
        only the child's resolution context changes.  An active query or an
        open result stream must finish before reconfiguration.
        """
        with self._lifecycle_lock:
            with self._status_lock:
                if self.state == "running":
                    raise RuntimeError(
                        "cannot change session options while a query is running"
                    )
            if database is not None:
                self.session.set_current_db(str(database))
            if schema is not None:
                self.session.set_current_schema(str(schema))
            self._stop_process()

    # --- session status ---------------------------------------------------

    def cancel(self, notify: bool = True) -> None:
        """Interrupt the current query, killing the DuckDB child if needed.

        DuckDB normally unwinds on ``conn.interrupt()``. A query that is stuck
        in native code can ignore that interrupt and leave the session busy,
        blocking every following query on the same connection. After a short
        grace period, terminate the child process; the session database stays
        on disk and is reopened by the next query.
        """
        self.cancel_event.set()

        deadline = time.monotonic() + CANCEL_GRACE_SECONDS
        while time.monotonic() < deadline:
            with self._status_lock:
                if self.state != "running":
                    # Do not leave a stale cancel event for the next query.
                    self.cancel_event.clear()
                    return
            time.sleep(CANCEL_POLL_SECONDS)

        log.warning(
            "sessions: cancel timed out for %s; force-killing DuckDB child",
            self.session.session_id,
        )

        # Wake a parent waiting for the first result batch with the same
        # cancellation error PostgreSQL clients expect. Internal query
        # replacement sets notify=False so the next query does not consume a
        # stale 57014 from the previous, discarded portal.
        if notify:
            fallback = getattr(self, "_fallback_replies", None)
            if fallback is not None:
                fallback.put(
                    ("error", "57014: canceling statement due to user request")
                )
            elif getattr(self, "ready_queue", None) is not None:
                # Compatibility with older/custom workers.
                self.ready_queue.put(
                    ("error", "57014: canceling statement due to user request")
                )

        with self._lifecycle_lock:
            self._stop_process()
            self.cancel_event.clear()
            with self._status_lock:
                self.last_query = self.current_query
                self.state = "idle"
                self.current_query = None
                self.current_query_started_at = None
                self.last_activity = time.monotonic()

    def abort_query(self) -> None:
        """Discard an active/unconsumed result and reset the worker channel.

        The session DuckDB file (including temporary tables) stays intact; the
        next query starts a fresh child process on the same session file. Used
        when a client abandons a Flight SQL result stream or starts a new query
        after an error.
        """
        with self._lifecycle_lock:
            if self.worker is not None and self.worker.is_alive():
                self._stop_process()
            fallback = getattr(self, "_fallback_replies", None)
            if fallback is not None:
                while True:
                    try:
                        fallback.get_nowait()
                    except queue.Empty:
                        break
            reply_socket = getattr(self, "_reply_socket", None)
            if reply_socket is not None:
                with self._reply_lock:
                    while reply_socket.poll(0, zmq.POLLIN):
                        reply_socket.recv()
            self.cancel_event.clear()
            self.end_query()

    def export_parquet(
        self,
        select_sql: str,
        temp_path: str,
        final_path: str,
        profile_context: dict | None = None,
    ) -> tuple[int, list[dict]]:
        """
        Run `COPY (select) TO parquet` inside the session process.

        The result never passes through the parent: the child writes a
        temporary parquet file and atomically renames it. Returns row count.
        """
        with self._lifecycle_lock:
            if self.worker is None or not self.worker.is_alive():
                self._start_process()
            self.begin_query(select_sql)
            self._send_command(
                ("export", select_sql, temp_path, final_path, profile_context)
            )

        try:
            response = self._recv_reply()

            if isinstance(response, (list, tuple)) and response[0] == "exported":
                return int(response[1]), list(response[2])
            if isinstance(response, (list, tuple)) and response[0] == "error":
                raise RuntimeError(response[1])

            raise RuntimeError("unexpected export response")
        finally:
            self.end_query()

    def begin_query(self, sql: str) -> None:
        with self._status_lock:
            self.state = "running"
            self.current_query = sql
            self.current_query_started_at = time.time()
            self.last_activity = time.monotonic()
            self.queries += 1
            self.query_progress.value = -1.0
            self.result_wait_started.value = 0.0
            stats = process_stats(self.worker.pid if self.worker else None)
            self._query_cpu_start = stats.get("cpu_seconds") if stats else None
            self._query_io_start = stats

    def end_query(self) -> None:
        with self._status_lock:
            self.state = "idle"
            self.last_query = self.current_query
            self.current_query = None
            self.current_query_started_at = None
            self.query_progress.value = -1.0
            self.result_wait_started.value = 0.0
            self.last_activity = time.monotonic()
            self._query_cpu_start = None
            self._query_io_start = None

    def set_effective_resources(
        self,
        memory_bytes: int,
        threads: int,
        mode: str,
    ) -> None:
        """Limits that will be applied to the next query."""
        with self._status_lock:
            self.session.memory_limit_bytes = int(memory_bytes)
            self.session.threads = int(threads)
            self.session.resource_mode = mode

        self.limit_memory.value = int(memory_bytes)
        self.limit_threads.value = int(threads)

    def set_requested_resources(
        self,
        memory_bytes: int | None = None,
        threads: int | None = None,
        clear_memory: bool = False,
        clear_threads: bool = False,
    ) -> None:
        """User request for more resources (or a reset)."""
        with self._status_lock:
            if clear_memory:
                self.session.requested_memory_bytes = None
            elif memory_bytes is not None:
                self.session.requested_memory_bytes = int(memory_bytes)

            if clear_threads:
                self.session.requested_threads = None
            elif threads is not None:
                self.session.requested_threads = int(threads)

    def set_session_setting(self, name: str, value: str) -> dict:
        """Apply one allowlisted DuckDB setting to this session.

        The normalized current value is retained on the session and reapplied
        when the DuckDB child is reopened after suspend/reconfigure/crash.
        """
        canonical = canonical_session_setting(name)
        if not isinstance(value, str):
            raise ValueError("session setting value must be a string")
        with self._lifecycle_lock:
            if self.worker is None or not self.worker.is_alive():
                self._start_process()
            with self._status_lock:
                if self.state == "running":
                    raise RuntimeError(
                        "cannot change session setting while a query is "
                        "running"
                    )
            self.begin_query(session_setting_sql(canonical, value))
            try:
                self._send_command(("set_setting", canonical, value))
                reply = self._recv_reply()
            except Exception:
                self.end_query()
                raise
            if isinstance(reply, (list, tuple)) and reply:
                if reply[0] == "error":
                    self.end_query()
                    raise RuntimeError(reply[1])
                if reply[0] == "setting":
                    previous = reply[2] if len(reply) > 2 else None
                    current = reply[3] if len(reply) > 3 else value
                    self.session.session_settings[canonical] = str(current)
                    self.end_query()
                    return {
                        "name": canonical,
                        "previous": None if previous is None else str(previous),
                        "value": str(current),
                    }
            self.end_query()
            raise RuntimeError("unexpected session setting reply")

    def get_session_setting(self, name: str) -> dict:
        """Read one allowlisted DuckDB setting from this session."""
        canonical = canonical_session_setting(name)
        with self._lifecycle_lock:
            if self.worker is None or not self.worker.is_alive():
                self._start_process()
            with self._status_lock:
                if self.state == "running":
                    raise RuntimeError(
                        "cannot read session setting while a query is "
                        "running"
                    )
            self.begin_query(f"SHOW {canonical}")
            try:
                self._send_command(("get_setting", canonical))
                reply = self._recv_reply()
            except Exception:
                self.end_query()
                raise
            if isinstance(reply, (list, tuple)) and reply:
                if reply[0] == "error":
                    self.end_query()
                    raise RuntimeError(reply[1])
                if reply[0] == "setting_value":
                    value = reply[2] if len(reply) > 2 else None
                    self.end_query()
                    return {
                        "name": canonical,
                        "value": None if value is None else str(value),
                    }
            self.end_query()
            raise RuntimeError("unexpected session setting reply")

    def _io_snapshot(self) -> dict:
        return {
            "read_bytes": int(self.io_read.value),
            "write_bytes": int(self.io_write.value),
            "read_ops": int(self.io_read_ops.value),
            "write_ops": int(self.io_write_ops.value),
        }

    def status(self) -> dict:
        with self._status_lock:
            state = self.state
            current_query = self.current_query
            last_query = self.last_query
            queries = self.queries
            started_at = self.current_query_started_at

        current_stats = process_stats(self.worker.pid if self.worker else None)
        progress = float(self.query_progress.value)
        if progress < 0 or progress != progress:
            progress = None
        else:
            progress = min(100.0, progress)
        wait_started = float(self.result_wait_started.value)
        waiting_for_client = state == "running" and wait_started > 0.0
        waiting_for_client_seconds = (
            max(0.0, time.time() - wait_started)
            if waiting_for_client
            else 0.0
        )
        cpu_seconds = None
        memory_bytes = None
        query_read_bytes = query_write_bytes = None
        query_read_ops = query_write_ops = None
        if current_stats:
            memory_bytes = current_stats.get("memory_bytes")
            if self._query_cpu_start is not None and current_stats.get("cpu_seconds") is not None:
                cpu_seconds = max(0.0, current_stats["cpu_seconds"] - self._query_cpu_start)
            if self._query_io_start:
                for key in ("read_bytes", "write_bytes", "read_ops", "write_ops"):
                    current_value = current_stats.get(key)
                    start_value = self._query_io_start.get(key)
                    if current_value is not None and start_value is not None:
                        if key == "read_bytes": query_read_bytes = max(0, current_value - start_value)
                        elif key == "write_bytes": query_write_bytes = max(0, current_value - start_value)
                        elif key == "read_ops": query_read_ops = max(0, current_value - start_value)
                        else: query_write_ops = max(0, current_value - start_value)

        return {
            "session_id": self.session.session_id,
            "user_name": self.session.user,
            "database_name": self.session.current_db,
            "schema_name": self.session.current_schema,
            "client": self.session.client,
            "client_ip": self.session.client_ip,
            "started_at": self.session.started_at,
            "state": state,
            "current_query": current_query,
            "last_query": last_query,
            "queries": queries,
            "memory_limit_bytes": self.session.memory_limit_bytes,
            "threads": self.session.threads,
            "resource_mode": self.session.resource_mode,
            "requested_memory_bytes": self.session.requested_memory_bytes,
            "requested_threads": self.session.requested_threads,
            "current_query_started_at": (
                datetime.fromtimestamp(started_at) if started_at else None
            ),
            "progress_percent": progress,
            "waiting_for_client": waiting_for_client,
            "waiting_for_client_seconds": waiting_for_client_seconds,
            "pid": self.worker.pid if self.worker else None,
            "cpu_seconds": cpu_seconds,
            "memory_bytes": memory_bytes,
            "query_read_bytes": query_read_bytes,
            "query_write_bytes": query_write_bytes,
            "query_read_ops": query_read_ops,
            "query_write_ops": query_write_ops,
            "io": self._io_snapshot(),
        }

    def get_schema_and_generator_raw(self):
        try:
            first = self._recv_reply()
        except Exception:
            self.end_query()
            raise

        # None — the command produced no result (DDL/SET etc.),
        # a tuple ("error", message) — an execution error.
        if first is None:
            self._discard_pragma_setting()
            self.end_query()
            raise RuntimeError("query returned no result")

        if isinstance(first, (list, tuple)):
            if first[0] == "empty":
                # Command without rows: keep the schema for prepared
                # statements, but return no batches.
                self._remember_pragma_setting()
                schema = first[1] if len(first) > 1 else pa.schema([])
                self.end_query()
                return schema, iter(())

            self._discard_pragma_setting()
            self.end_query()
            raise RuntimeError(first[1])

        self._remember_pragma_setting()
        first_batch = self.read_slot(first)
        schema = first_batch.schema

        def generator():
            try:
                yield first_batch
                self.empty_queue.put(first)

                while True:
                    slot = self._recv_reply()

                    if slot is None:
                        break
                    if isinstance(slot, (list, tuple)):
                        raise RuntimeError(slot[1])

                    batch = self.read_slot(slot)
                    yield batch
                    self.empty_queue.put(slot)
            finally:
                self.end_query()

        return schema, generator()

    def get_schema_and_generator(self):
        schema, generator = self.get_schema_and_generator_raw()
        return schema, flight.GeneratorStream(schema, generator)

    def start_result_slots(self) -> dict:
        """Read the first result reply without consuming the batch payload."""
        try:
            first = self._recv_reply()
        except Exception:
            self.end_query()
            raise
        if first is None:
            self._discard_pragma_setting()
            self.end_query()
            raise RuntimeError("query returned no result")
        if isinstance(first, (list, tuple)):
            if first[0] == "empty":
                self._remember_pragma_setting()
                schema = first[1] if len(first) > 1 else pa.schema([])
                self.end_query()
                return {"kind": "empty", "schema": schema}
            self._discard_pragma_setting()
            self.end_query()
            raise RuntimeError(first[1])
        self._remember_pragma_setting()
        return {
            "kind": "slot",
            "slot": first,
            "schema": self.read_slot_schema(first),
        }

    def next_result_slot(self):
        slot = self._recv_reply()
        if slot is None:
            return None
        if isinstance(slot, (list, tuple)):
            raise RuntimeError(slot[1])
        return slot

    def release_slot(self, slot) -> None:
        self.empty_queue.put(slot)

    def finish_result(self) -> None:
        self.end_query()

    def _remember_pragma_setting(self) -> None:
        pending = getattr(self, "_pending_pragma_setting", None)
        self._pending_pragma_setting = None
        if pending is None:
            return
        name, value = pending
        self.session.session_settings[name] = value

    def _discard_pragma_setting(self) -> None:
        self._pending_pragma_setting = None

    def exec_sql(self, command):
        self._pending_pragma_setting = None
        if isinstance(command, str):
            pragma = parse_pragma_session_setting(command)
            if pragma is not None:
                name, value = pragma
                if name in CUSTOM_SESSION_SETTINGS:
                    command = session_setting_sql(name, value)
                    value = session_setting_reply_value(name, value) or value
                self._pending_pragma_setting = (name, value)
        with self._lifecycle_lock:
            if self.worker is None or not self.worker.is_alive():
                self._start_process()
            self.begin_query(command)
            self._send_command(command)

    def session_temp_tables(self) -> set[str]:
        """Return lowercase names of session-local tables."""
        with self._lifecycle_lock:
            if self.worker is None or not self.worker.is_alive():
                return set()
            self._send_command(("temp_tables",))
            reply = self._recv_reply()
        if reply is None:
            return set()
        if isinstance(reply, (list, tuple)):
            if reply and reply[0] == "temp_tables":
                return {str(name).lower() for name in reply[1]}
            if reply and reply[0] == "error":
                raise RuntimeError(reply[1])
        raise RuntimeError("unexpected session temp-table reply")

    def _publish_io(self) -> None:
        """Update shared I/O counters (called in the child process)."""
        stats = process_io()
        if not stats:
            return

        self.io_read.value = stats["read_bytes"]
        self.io_write.value = stats["write_bytes"]
        self.io_read_ops.value = stats["read_ops"]
        self.io_write_ops.value = stats["write_ops"]

    def __getstate__(self):
        """Locks and the process must not be serialized into the child."""
        state = self.__dict__.copy()
        state.pop("worker", None)
        state.pop("_status_lock", None)
        state.pop("_lifecycle_lock", None)
        # ZMQ sockets/contexts and the local fallback queue belong to the
        # parent process; the child receives only endpoint strings.
        for name in (
            "_zmq_context",
            "_command_socket",
            "_reply_socket",
            "_command_lock",
            "_reply_lock",
            "_fallback_replies",
            "_profile_queue",
            "_profile_thread",
            "_profile_stop",
            "_profile_sink",
            "_profile_settings",
        ):
            state.pop(name, None)
        return state

    def __setstate__(self, state):
        self.__dict__.update(state)
        self._status_lock = threading.Lock()
        self._lifecycle_lock = threading.RLock()

    def _temp_tables(self, conn) -> set[str]:
        """Names of tables in the per-session DuckDB file."""
        try:
            rows = conn.execute(
                "SELECT table_name FROM duckdb_tables() "
                "WHERE database_name = current_database() "
                "AND schema_name = 'main'"
            ).fetchall()
        except Exception:
            return set()

        return {row[0].lower() for row in rows}

    def in_process_executor(
        self,
        shm_name,
        command_endpoint,
        empty_queue,
        reply_endpoint,
        metadata_endpoint,
        user,
        database,
        schema,
        db_path,
        s3_config=None,
        parquet_compression: str = DEFAULT_PARQUET_COMPRESSION,
        extensions_config=None,
        session_settings=None,
        profile_queue=None,
        profile_settings=None,
    ):
        start_parent_watchdog()
        context = SessionContext(user=user, database=database, schema=schema)
        metadata_client = MetadataServiceClient(metadata_endpoint)

        zmq_context = zmq.Context()
        command_socket = zmq_context.socket(zmq.PULL)
        command_socket.setsockopt(zmq.LINGER, 0)
        command_socket.connect(command_endpoint)
        reply_socket = zmq_context.socket(zmq.PUSH)
        reply_socket.setsockopt(zmq.LINGER, 0)
        reply_socket.connect(reply_endpoint)
        command_queue = _ZmqCommandInbox(command_socket)
        ready_queue = _ZmqReplyOutbox(reply_socket)

        shm = shared_memory.SharedMemory(name=shm_name)
        conn = duckdb.connect(database=db_path)
        enum_registrar = EnumTypeRegistrar()

        # Never autoload/autoinstall DuckDB extensions on function use: an
        # unknown name (sqlite_scan, read_xlsx, ...) could otherwise pull in
        # code that reads external files.
        for setting in (
            "autoinstall_known_extensions",
            "autoload_known_extensions",
        ):
            try:
                conn.execute(f"SET {setting}=false")
            except Exception:
                pass

        # DuckDB only maintains query_progress() while its progress reporting
        # is active. Suppress the terminal progress bar itself.
        for setting in (
            "SET enable_progress_bar_print=false",
            "SET enable_progress_bar=true",
            "SET progress_bar_time=0",
        ):
            try:
                conn.execute(setting)
            except Exception:
                pass

        configure_duckdb_compatibility(conn)
        configure_duckdb_extensions(
            conn,
            extensions_config,
            install=False,
            load=True,
        )
        if s3_config is not None and getattr(s3_config, "enabled", False):
            configure_duckdb_s3(conn, s3_config, install=False)
        for setting_name, setting_value in CUSTOM_SESSION_SETTING_DEFAULTS.items():
            conn.execute(session_setting_sql(setting_name, setting_value))
        for setting_name, setting_value in (session_settings or {}).items():
            try:
                conn.execute(session_setting_sql(setting_name, setting_value))
            except Exception as exc:
                raise RuntimeError(
                    f"cannot restore session setting '{setting_name}': {exc}"
                ) from exc

        applied_memory = -1
        applied_threads = -1

        def apply_limits() -> None:
            """Apply limits assigned by the parent (see core/resources)."""
            nonlocal applied_memory, applied_threads

            memory = int(self.limit_memory.value)
            threads = int(self.limit_threads.value)

            if memory > 0 and memory != applied_memory:
                conn.execute(f"SET memory_limit='{memory}B'")
                applied_memory = memory

            if threads > 0 and threads != applied_threads:
                conn.execute(f"SET threads={threads}")
                applied_threads = threads

        apply_limits()

        # A query runs on this thread; the watcher interrupts DuckDB when the
        # parent sets the cancellation event.
        stop_watcher = threading.Event()

        def cancel_watcher() -> None:
            while not stop_watcher.is_set():
                if not self.cancel_event.wait(0.1):
                    continue

                if self.query_running.value:
                    self.cancel_event.clear()
                    try:
                        conn.interrupt()
                    except Exception:
                        pass
                else:
                    # Keep the event set: the pending command is rejected
                    # before it starts (see the check below).
                    time.sleep(0.02)

        watcher = threading.Thread(target=cancel_watcher, daemon=True)
        watcher.start()

        stop_progress = threading.Event()

        def progress_watcher() -> None:
            while not stop_progress.wait(PROGRESS_POLL_SECONDS):
                if not self.query_running.value:
                    self.query_progress.value = -1.0
                    continue
                try:
                    value = float(conn.query_progress())
                except Exception:
                    value = -1.0
                self.query_progress.value = value

        progress_thread = threading.Thread(
            target=progress_watcher, daemon=True
        )
        progress_thread.start()

        # Baseline process counters before the first query.
        self._publish_io()

        while True:
            # Blocks indefinitely until an item is available
            command = command_queue.get()

            if command is None:
                stop_progress.set()
                break

            if (
                isinstance(command, (list, tuple))
                and command[0] == "temp_tables"
            ):
                apply_limits()
                ready_queue.put(
                    ("temp_tables", sorted(self._temp_tables(conn)))
                )
                self._publish_io()
                continue

            if (
                isinstance(command, (list, tuple))
                and command[0] == "set_setting"
            ):
                _, setting_name, setting_value = command
                apply_limits()
                try:
                    read_sql = session_setting_read_sql(setting_name)
                    previous = conn.execute(read_sql).fetchone()[0]
                    conn.execute(session_setting_sql(setting_name, setting_value))
                    current = conn.execute(read_sql).fetchone()[0]
                except Exception as exc:
                    ready_queue.put(("error", f"XX000: {exc}"))
                else:
                    ready_queue.put(
                        (
                            "setting",
                            setting_name,
                            session_setting_reply_value(
                                setting_name, previous
                            ),
                            session_setting_reply_value(
                                setting_name, current
                            ),
                        )
                    )
                self._publish_io()
                continue

            if (
                isinstance(command, (list, tuple))
                and command[0] == "get_setting"
            ):
                _, setting_name = command
                apply_limits()
                try:
                    value = conn.execute(
                        session_setting_read_sql(setting_name)
                    ).fetchone()[0]
                except Exception as exc:
                    ready_queue.put(("error", f"XX000: {exc}"))
                else:
                    ready_queue.put(
                        (
                            "setting_value",
                            setting_name,
                            session_setting_reply_value(setting_name, value),
                        )
                    )
                self._publish_io()
                continue

            # Internal export: write parquet from the session process without
            # streaming the result through the parent.
            if isinstance(command, (list, tuple)) and command[0] == "export":
                _, select_sql, temp_path, final_path, *export_extra = command
                profile_context = export_extra[0] if export_extra else None

                apply_limits()

                if self.cancel_event.is_set():
                    self.cancel_event.clear()
                    ready_queue.put(
                        (
                            "error",
                            "57014: canceling statement due to user request",
                        )
                    )
                    self._publish_io()
                    continue

                ctas_context = dict(profile_context or {})
                ctas_context.setdefault("session_id", self.session.session_id)
                ctas_context.setdefault("client_ip", self.session.client_ip or "")
                ctas_context.setdefault("user_name", context.user)
                ctas_context.setdefault("database_name", context.database)
                ctas_context.setdefault("schema_name", context.schema)
                ctas_context.setdefault(
                    "protocol", getattr(self.session, "protocol", "flight")
                )
                ctas_context.setdefault("statement_class", "CTAS")
                profile_sql = ctas_context.get("profile_sql") or select_sql
                ctas_trace = start_trace(
                    "ctas",
                    protocol=ctas_context["protocol"],
                    sql=select_sql,
                    profile_queue=profile_queue,
                    profile_context=ctas_context,
                    profile_sql=profile_sql,
                    user=context.user,
                    database=context.database,
                    schema=context.schema,
                )
                ctas_plan_mode = str(
                    (profile_settings or {}).get("plan_mode", "slow")
                ).lower()
                ctas_slow_threshold_ms = float(
                    (profile_settings or {}).get("slow_threshold_ms", 500.0)
                )
                ctas_stats_start = (
                    process_stats(os.getpid())
                    if ctas_trace is not None
                    else None
                )
                ctas_profile_path = None
                ctas_profile_data = None
                try:
                    with trace_stage(ctas_trace, "metadata"):
                        metadata = metadata_client.resolve(
                            select_sql,
                            user=context.user,
                            database=context.database,
                            schema=context.schema,
                        )
                    if metadata is None:
                        raise RewriteError("catalog is not ready", "57P03")

                    with trace_stage(ctas_trace, "rewrite"):
                        sql = rewrite_sql(
                            select_sql,
                            metadata,
                            context,
                            temp_tables=self._temp_tables(conn),
                            implicit_alias=True,
                        )
                    target = temp_path.replace("\\", "/").replace("'", "''")

                    # DESCRIBE plans without materializing the result. Keep the
                    # logical DuckDB types for the catalog; parquet stores a
                    # text representation for types it cannot roundtrip.
                    with trace_stage(ctas_trace, "describe"):
                        described = conn.execute(f"DESCRIBE {sql}").fetchall()
                    columns = [
                        {
                            "name": row[0],
                            "data_type": str(row[1]),
                            "nullable": str(row[2] or "").upper() == "YES",
                        }
                        for row in described
                    ]
                    export_sql = _storage_export_sql(sql, columns)

                    self.query_running.value = 1
                    try:
                        if ctas_trace is not None:
                            ctas_profile_path = (
                                Path(db_path).parent
                                / f".ctas-profile-{os.getpid()}-{uuid.uuid4().hex}.json"
                            )
                            if not start_duckdb_profile(conn, ctas_profile_path):
                                ctas_profile_path = None
                        try:
                            with trace_stage(ctas_trace, "copy"):
                                copied = conn.execute(
                                    f"COPY ({export_sql}) TO '{target}' "
                                    "(FORMAT PARQUET, "
                                    f"COMPRESSION {duckdb_compression(parquet_compression)})"
                                ).fetchone()
                        finally:
                            ctas_profile_data = finish_duckdb_profile(
                                conn, ctas_profile_path
                            )
                            ctas_profile_path = None
                        rows = int(copied[0]) if copied else 0
                        with trace_stage(ctas_trace, "fsync"):
                            fsync_file(temp_path)
                            os.replace(temp_path, final_path)
                            fsync_directory(Path(final_path).parent)
                        bytes_written = os.path.getsize(final_path)
                    finally:
                        self.query_running.value = 0

                    if ctas_trace is not None:
                        resource_fields = resource_deltas(
                            ctas_stats_start,
                            process_stats(os.getpid()),
                        )
                        resource_fields.update(
                            profile_resource_fields(ctas_profile_data)
                        )
                        plan_nodes: list = []
                        if ctas_profile_data is not None:
                            duration_ms = (
                                time.perf_counter() - ctas_trace.started
                            ) * 1000.0
                            if ctas_plan_mode == "all" or (
                                ctas_plan_mode == "slow"
                                and duration_ms >= ctas_slow_threshold_ms
                            ):
                                plan_nodes = flatten_plan_nodes(
                                    ctas_profile_data
                                )
                        ctas_trace.finish(
                            rows=rows,
                            bytes_written=bytes_written,
                            plan_nodes=plan_nodes,
                            **resource_fields,
                        )
                    ready_queue.put(("exported", rows, columns))

                except RewriteError as e:
                    if ctas_trace is not None:
                        ctas_trace.finish(
                            status="error",
                            code=e.code,
                            error=str(e),
                        )
                    ready_queue.put(("error", f"{e.code}: {e}"))

                except duckdb.InterruptException:
                    if ctas_trace is not None:
                        ctas_trace.finish(
                            status="canceled",
                            code="57014",
                            error="canceling statement due to user request",
                        )
                    ready_queue.put(
                        (
                            "error",
                            "57014: canceling statement due to user request",
                        )
                    )

                except Exception as e:
                    if "interrupt" in str(e).lower():
                        if ctas_trace is not None:
                            ctas_trace.finish(
                                status="canceled",
                                code="57014",
                                error="canceling statement due to user request",
                            )
                        ready_queue.put(
                            (
                                "error",
                                "57014: canceling statement due to user request",
                            )
                        )
                    else:
                        if ctas_trace is not None:
                            ctas_trace.finish(
                                status="error",
                                code="XX000",
                                error=str(e),
                            )
                        ready_queue.put(("error", f"XX000: {e}"))

                finally:
                    if ctas_profile_path is not None:
                        finish_duckdb_profile(conn, ctas_profile_path)
                        ctas_profile_path = None
                    self.cancel_event.clear()
                    try:
                        os.unlink(temp_path)
                    except OSError:
                        pass
                    self._publish_io()

                continue

            # A cancellation request may have arrived while the session was
            # idle: reject the command instead of starting it.
            if self.cancel_event.is_set():
                self.cancel_event.clear()
                ready_queue.put(
                    ("error", "57014: canceling statement due to user request")
                )
                self._publish_io()
                continue

            # Fetch only the tables/rights needed by this command.
            apply_limits()

            produced = False
            first_word = (
                command.lstrip().split(None, 1)[0].lower().rstrip(";")
                if command.strip()
                else ""
            )
            trace_eligible = first_word in {
                "select",
                "with",
                "explain",
                "describe",
                "show",
            }
            trace = (
                start_trace(
                    "select" if trace_eligible else "query",
                    protocol=getattr(self.session, "protocol", "flight"),
                    sql=command,
                    profile_queue=profile_queue,
                    profile_context={
                        "session_id": self.session.session_id,
                        "client_ip": self.session.client_ip or "",
                        "user_name": context.user,
                        "database_name": context.database,
                        "schema_name": context.schema,
                    },
                    profile_sql=command,
                    user=context.user,
                    database=context.database,
                    schema=context.schema,
                )
                if (profile_queue is not None and bool(first_word)) or trace_eligible
                else None
            )
            profile_plan_mode = str(
                (profile_settings or {}).get("plan_mode", "slow")
            ).lower()
            profile_slow_threshold_ms = float(
                (profile_settings or {}).get("slow_threshold_ms", 500.0)
            )
            profile_query_stats_start = None
            profile_path = None
            partition_log: list = []
            if trace is not None and trace_eligible:
                profile_query_stats_start = process_stats(os.getpid())
                profile_path = (
                    Path(db_path).parent
                    / f".query-profile-{os.getpid()}-{uuid.uuid4().hex}.json"
                )
                if not start_duckdb_profile(conn, profile_path):
                    profile_path = None
            try:
                with trace_stage(trace, "metadata"):
                    metadata = metadata_client.resolve(
                        command,
                        user=context.user,
                        database=context.database,
                        schema=context.schema,
                    )
                if metadata is None:
                    raise RewriteError("catalog is not ready", "57P03")
                if trace is not None:
                    trace.update(
                        metadata_databases=len(metadata.databases),
                        metadata_users=len(metadata.users),
                        metadata_roles=len(metadata.roles),
                        metadata_role_users=len(metadata.role_users),
                        metadata_grants=len(metadata.grants),
                        metadata_default_privileges=len(
                            metadata.default_privileges
                        ),
                        metadata_enum_types=len(metadata.enum_types),
                        metadata_tables=sum(
                            len(schema.tables)
                            for database in metadata.databases.values()
                            for schema in database.schemas.values()
                        ),
                    )

                with trace_stage(trace, "setup"):
                    with trace_stage(trace, "setup_enum"):
                        enum_registrar.ensure(conn, metadata.enum_types)
                    with trace_stage(trace, "setup_temp_tables"):
                        temp_tables = self._temp_tables(conn)
                sql = rewrite_sql(
                    command,
                    metadata,
                    context,
                    temp_tables=temp_tables,
                    partition_log=partition_log,
                    implicit_alias=True,
                    trace=trace,
                )
                explain_spec = parse_explain(sql)
                postgres_explain = False
                if explain_spec is not None and not _is_duckdb_explain_enabled(conn):
                    postgres_explain = True
                    if explain_spec.uses_text_plan:
                        sql = explain_spec.to_json_sql()
                self.query_running.value = 1
                execute_started = (
                    time.perf_counter() if trace is not None else None
                )
                try:
                    relation = _query_relation(conn, sql, first_word)
                    description = relation.description
                    json_indices = set()
                    if _JSON_OID_ENABLED:
                        json_indices = {
                            index
                            for index, (_, data_type, *_rest) in enumerate(
                                description
                            )
                            if str(data_type).strip().upper() == "JSON"
                        }
                    uuid_indices = {
                        index
                        for index, (_, data_type, *_rest) in enumerate(
                            description
                        )
                        if str(data_type).strip().upper() == "UUID"
                    }
                    timetz_indices = {
                        index
                        for index, (_, data_type, *_rest) in enumerate(
                            description
                        )
                        if _is_timetz(data_type)
                    }
                    bit_indices = {
                        index
                        for index, (_, data_type, *_rest) in enumerate(
                            description
                        )
                        if str(data_type).strip().upper() == "BIT"
                    }
                    enum_markers = enum_field_markers(
                        description,
                        metadata.enum_types,
                        database_name=context.database,
                    )
                    uint_markers = uint_field_markers(description)
                    system_markers = system_type_field_markers(description)
                    protocol = getattr(self.session, "protocol", "flight")
                    pg_array_markers = {}
                    array_indices = {
                        index
                        for index, (_, data_type, *_rest) in enumerate(
                            description
                        )
                        if extended_array_info(data_type) is not None
                    }
                    if protocol == "pg":
                        for index, (_, data_type, *_rest) in enumerate(
                            description
                        ):
                            array_type = array_type_for_duckdb(data_type)
                            if array_type is not None:
                                pg_array_markers[index] = array_type.marker
                            elif index in array_indices:
                                pg_array_markers[index] = "text"
                    system_indices = {
                        index
                        for index, (_, data_type, *_rest) in enumerate(
                            description
                        )
                        if system_type_for_duckdb(data_type) is not None
                    }
                    flight_extension_markers = {}
                    if protocol == "pg":
                        text_indices = (
                            timetz_indices | bit_indices | system_indices
                        )
                    else:
                        for index, (_, data_type, *_rest) in enumerate(
                            description
                        ):
                            marker = flight_extension_name(data_type)
                            if marker is not None:
                                flight_extension_markers[index] = marker
                        text_indices = (
                            timetz_indices
                            | bit_indices
                            | set(flight_extension_markers)
                        )
                    expressions = [
                        (
                            description[index][0],
                            result_text_expression(
                                description[index][0],
                                description[index][1],
                            ),
                        )
                        for index in sorted(text_indices)
                    ]
                    expressions.extend(
                        (
                            description[index][0],
                            result_array_expression(
                                description[index][0],
                                description[index][1],
                            ),
                        )
                        for index in sorted(array_indices)
                    )
                    if expressions and sql.lstrip().lower().startswith(
                        ("select", "with")
                    ):
                        # Arrow has no offset for TIMETZ and no exact text for
                        # BIT; PostgreSQL cannot keep nanoseconds. Extended
                        # arrays are rendered as text arrays/list<string>.
                        # Re-select the read-only result so the value survives.
                        try:
                            wrapped_sql = _text_wrapped_sql(sql, expressions)
                            relation = _query_relation(
                                conn, wrapped_sql, first_word
                            )
                        except Exception:
                            # If a query cannot be wrapped, fall back to the
                            # original lossy representation instead of failing.
                            relation = _query_relation(conn, sql, first_word)
                            timetz_indices = set()
                            bit_indices = set()
                            text_indices = set()
                            for index in array_indices:
                                pg_array_markers.pop(index, None)
                            array_indices = set()
                            flight_extension_markers = {}
                    reader = relation.to_arrow_reader(5000)
                    if postgres_explain:
                        table = reader.read_all()
                        rows = table.to_pylist()
                        if explain_spec.uses_text_plan:
                            lines = render_postgres_explain_rows(
                                rows,
                                partition_log=partition_log,
                            )
                        else:
                            lines = [
                                ""
                                if row.get("explain_value") is None
                                else str(row["explain_value"])
                                for row in rows
                            ]
                        table = pa.table(
                            {POSTGRES_EXPLAIN_COLUMN: lines}
                        )
                        reader = pa.RecordBatchReader.from_batches(
                            table.schema, table.to_batches()
                        )
                    if (
                        partition_log
                        and command.lstrip().lower().startswith("explain")
                        and len(reader.schema) == 2
                    ):
                        table = reader.read_all()
                        names = [field.name for field in reader.schema]
                        diagnostic = pa.Table.from_pylist(
                            [
                                {
                                    names[0]: "partition_pruning",
                                    names[1]: json.dumps(
                                        partition_log,
                                        ensure_ascii=False,
                                    ),
                                }
                            ],
                            schema=reader.schema,
                        )
                        table = pa.concat_tables([table, diagnostic])
                        reader = pa.RecordBatchReader.from_batches(
                            table.schema, table.to_batches()
                        )
                    empty_schema = annotate_json_schema(
                        reader.schema, json_indices
                    )
                    empty_schema = annotate_timetz_schema(
                        empty_schema, timetz_indices
                    )
                    empty_schema = annotate_uuid_schema(
                        empty_schema, uuid_indices
                    )
                    empty_schema = annotate_bit_schema(
                        empty_schema, bit_indices
                    )
                    empty_schema = annotate_pg_array_schema(
                        empty_schema, pg_array_markers
                    )
                    empty_schema = annotate_enum_schema(
                        empty_schema, enum_markers
                    )
                    empty_schema = annotate_enum_schema(
                        empty_schema, uint_markers
                    )
                    empty_schema = annotate_enum_schema(
                        empty_schema, system_markers
                    )
                    empty_schema = annotate_extension_schema(
                        empty_schema, flight_extension_markers
                    )
                    if trace is not None:
                        trace.add(
                            "execute",
                            time.perf_counter() - execute_started,
                        )
                    result_started = (
                        time.perf_counter() if trace is not None else None
                    )
                    result_batches = 0
                    result_rows = 0
                    result_bytes = 0
                    client_wait_seconds = 0.0

                    for batch in reader:
                        produced = True
                        result_batches += 1
                        result_rows += batch.num_rows
                        # Mark the window while the child waits for the parent
                        # to free a result slot. Long windows mean a suspended
                        # portal/result stream rather than active execution.
                        self.result_wait_started.value = time.time()
                        wait_started = (
                            time.perf_counter() if trace is not None else None
                        )
                        try:
                            slot = empty_queue.get()
                        finally:
                            self.result_wait_started.value = 0.0
                            if wait_started is not None:
                                client_wait_seconds += (
                                    time.perf_counter() - wait_started
                                )
                        batch = annotate_json_batch(batch, json_indices)
                        batch = annotate_timetz_batch(batch, timetz_indices)
                        batch = annotate_uuid_batch(batch, uuid_indices)
                        batch = annotate_bit_batch(batch, bit_indices)
                        batch = annotate_pg_array_batch(
                            batch, pg_array_markers
                        )
                        batch = annotate_enum_batch(batch, enum_markers)
                        batch = annotate_enum_batch(batch, uint_markers)
                        batch = annotate_enum_batch(batch, system_markers)
                        batch = annotate_extension_batch(
                            batch, flight_extension_markers
                        )
                        self.write_slot(slot, batch)
                        ready_queue.put(slot)
                        result_bytes += int(getattr(batch, "nbytes", 0) or 0)
                    if trace is not None:
                        trace.add(
                            "result_return",
                            time.perf_counter() - result_started,
                        )
                        duckdb_data = finish_duckdb_profile(
                            conn, profile_path
                        )
                        profile_path = None
                        resource_fields = resource_deltas(
                            profile_query_stats_start,
                            process_stats(os.getpid()),
                        )
                        resource_fields.update(
                            profile_resource_fields(duckdb_data)
                        )
                        selected_partitions, selected_files = (
                            _profile_selection(partition_log)
                        )
                        plan_nodes: list = []
                        if duckdb_data is not None:
                            duration_ms = (
                                time.perf_counter() - trace.started
                            ) * 1000.0
                            if profile_plan_mode == "all" or (
                                profile_plan_mode == "slow"
                                and duration_ms >= profile_slow_threshold_ms
                            ):
                                plan_nodes = flatten_plan_nodes(duckdb_data)
                        trace.finish(
                            rows=result_rows,
                            batches=result_batches,
                            bytes=result_bytes,
                            client_wait_seconds=client_wait_seconds,
                            selected_partitions=selected_partitions,
                            selected_files=selected_files,
                            plan_nodes=plan_nodes,
                            **resource_fields,
                        )
                finally:
                    self.query_running.value = 0

            except RewriteError as e:
                # The client receives SQLSTATE and text; the session survives.
                if trace is not None:
                    trace.finish(
                        status="error",
                        code=e.code,
                        error=str(e),
                    )
                ready_queue.put(("error", f"{e.code}: {e}"))

            except MetadataServiceError as e:
                if trace is not None:
                    trace.finish(
                        status="error",
                        code="57P03",
                        error=str(e),
                    )
                ready_queue.put(("error", f"57P03: metadata service unavailable: {e}"))

            except duckdb.InterruptException:
                if trace is not None:
                    trace.finish(
                        status="canceled",
                        code="57014",
                        error="canceling statement due to user request",
                    )
                ready_queue.put(
                    ("error", "57014: canceling statement due to user request")
                )

            except Exception as e:
                if "interrupt" in str(e).lower():
                    if trace is not None:
                        trace.finish(
                            status="canceled",
                            code="57014",
                            error="canceling statement due to user request",
                        )
                    ready_queue.put(
                        ("error", "57014: canceling statement due to user request")
                    )
                else:
                    if trace is not None:
                        trace.finish(
                            status="error",
                            code="XX000",
                            error=str(e),
                        )
                    print(f"Error: {e}")
                    ready_queue.put(("error", f"XX000: {e}"))

            else:
                # Keep the schema for zero-row results: prepared statements
                # need it to send RowDescription.
                ready_queue.put(
                    None if produced else ("empty", empty_schema)
                )

            finally:
                if profile_path is not None:
                    finish_duckdb_profile(conn, profile_path)
                    profile_path = None
                # A cancel that arrived at the very end must not affect the
                # next query in this session.
                self.cancel_event.clear()

                # Session process I/O metrics for mdp.session_metrics.
                self._publish_io()

        stop_watcher.set()
        watcher.join(timeout=1)
        metadata_client.close()
        command_socket.close(linger=0)
        reply_socket.close(linger=0)
        zmq_context.term()
        conn.close()

    def slot_offset(self, slot):
        return slot * SLOT_SIZE


    def serialize_batch(self, batch):

        batch = materialize_dictionaries(batch)
        sink = pa.BufferOutputStream()

        with pa.ipc.new_stream(sink, batch.schema) as writer:
            writer.write_batch(batch)

        return sink.getvalue()


    def write_slot(self, slot, batch):

        ipc = self.serialize_batch(batch)

        size = ipc.size

        if size + 4 > SLOT_SIZE:
            raise RuntimeError(f"Batch {size} bytes > slot {SLOT_SIZE}")

        offset = self.slot_offset(slot)

        # block size
        struct.pack_into("I", self.shm.buf, offset, size)

        dst = self.shm.buf[offset + 4 : offset + 4 + size]

        # important for Python 3.14
        dst[:] = memoryview(ipc).cast("B")


    def read_slot(self, slot):
        return read_slot_batch(self.shm.buf, slot)

    def read_slot_schema(self, slot):
        return read_slot_schema(self.shm.buf, slot)
