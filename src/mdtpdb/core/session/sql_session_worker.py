
from mdtpdb.core.session.sql_session import SQLSession
import multiprocessing as mp
from multiprocessing import shared_memory
import os
import struct
import threading
import time
from datetime import datetime
import duckdb
import pyarrow as pa
import pyarrow.flight as flight
from mdtpdb.catalog.metadata import DEFAULT_SCHEMA, MetadataCache
from mdtpdb.core.proc_io import process_io
from mdtpdb.sql.rewrite import RewriteError, SessionContext, rewrite_sql

SLOT_SIZE = 8 * 1024 * 1024
SLOTS = 4

class SQLSessionWorker:

    def __init__(
        self,
        store,
        user: str | None = None,
        database: str | None = None,
        schema: str = DEFAULT_SCHEMA,
        client: str | None = None,
        memory_limit_bytes: int = 0,
        threads: int = 0,
    ):
        self.session = SQLSession(
            user=user,
            database=database,
            schema=schema,
            client=client,
            memory_limit_bytes=memory_limit_bytes,
            threads=threads,
        )
        self.pending = {}
        self.ctx = mp.get_context("spawn")
        self.shm = shared_memory.SharedMemory(create=True, name=self.session.session_id, size=SLOT_SIZE * SLOTS)
        self.empty_queue = self.ctx.Queue()
        self.ready_queue = self.ctx.Queue()
        self.command_queue = self.ctx.Queue()

        # Session process I/O counters (updated by the child process).
        self.io_read = self.ctx.Value("Q", 0)
        self.io_write = self.ctx.Value("Q", 0)
        self.io_read_ops = self.ctx.Value("Q", 0)
        self.io_write_ops = self.ctx.Value("Q", 0)

        # Effective limits (the parent changes them, the child applies them).
        self.limit_memory = self.ctx.Value("Q", 0)
        self.limit_threads = self.ctx.Value("I", 0)

        # Cancellation: the parent sets the event, the child interrupts DuckDB.
        self.cancel_event = self.ctx.Event()
        self.query_running = self.ctx.Value("i", 0)

        self._status_lock = threading.Lock()
        self.state = "idle"
        self.current_query: str | None = None
        self.last_query: str | None = None
        self.current_query_started_at: float | None = None
        self.queries = 0

        for i in range(SLOTS):
            self.empty_queue.put(i)

        self.worker = self.ctx.Process(
            target=self.in_process_executor,
            args=(
                self.shm.name,
                self.command_queue,
                self.empty_queue,
                self.ready_queue,
                store,
                self.session.user,
                self.session.current_db,
                self.session.current_schema,
            ),
        )

        self.worker.start()

    def close(self) -> None:
        """Stop the session process and release shared memory."""
        try:
            if self.worker.is_alive():
                # Let a running query unwind before asking the loop to stop.
                self.cancel_event.set()
                self.command_queue.put(None)
                self.worker.join(timeout=2)
        finally:
            if self.worker.is_alive():
                self.worker.terminate()
                self.worker.join(timeout=2)

            self.shm.close()
            try:
                self.shm.unlink()
            except FileNotFoundError:
                pass

    # --- session status ---------------------------------------------------

    def cancel(self) -> None:
        """Ask the session process to interrupt its current query."""
        self.cancel_event.set()

    def export_parquet(
        self,
        select_sql: str,
        temp_path: str,
        final_path: str,
    ) -> int:
        """
        Run `COPY (select) TO parquet` inside the session process.

        The result never passes through the parent: the child writes a
        temporary parquet file and atomically renames it. Returns row count.
        """
        self.begin_query(select_sql)
        try:
            self.command_queue.put(
                ("export", select_sql, temp_path, final_path)
            )
            response = self.ready_queue.get()

            if isinstance(response, tuple) and response[0] == "exported":
                return int(response[1])
            if isinstance(response, tuple) and response[0] == "error":
                raise RuntimeError(response[1])

            raise RuntimeError("unexpected export response")
        finally:
            self.end_query()

    def begin_query(self, sql: str) -> None:
        with self._status_lock:
            self.state = "running"
            self.current_query = sql
            self.current_query_started_at = time.time()
            self.queries += 1

    def end_query(self) -> None:
        with self._status_lock:
            self.state = "idle"
            self.last_query = self.current_query
            self.current_query = None
            self.current_query_started_at = None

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

        return {
            "session_id": self.session.session_id,
            "user_name": self.session.user,
            "database_name": self.session.current_db,
            "schema_name": self.session.current_schema,
            "client": self.session.client,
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
            "io": self._io_snapshot(),
        }

    def get_schema_and_generator(self):

        try:
            first = self.ready_queue.get()
        except Exception:
            self.end_query()
            raise

        # None — the command produced no result (DDL/SET etc.),
        # a tuple ("error", message) — an execution error.
        if first is None:
            self.end_query()
            raise RuntimeError("query returned no result")

        if isinstance(first, tuple):
            if first[0] == "empty":
                # Command without a result (DROP/SET/DDL): empty schema.
                self.end_query()
                return pa.schema([]), flight.GeneratorStream(pa.schema([]), iter(()))

            self.end_query()
            raise RuntimeError(first[1])

        first_batch = self.read_slot(first)
        schema = first_batch.schema

        def generator():
            try:
                yield first_batch
                self.empty_queue.put(first)

                while True:
                    slot = self.ready_queue.get()

                    if slot is None:
                        break
                    if isinstance(slot, tuple):
                        raise RuntimeError(slot[1])

                    batch = self.read_slot(slot)
                    yield batch
                    self.empty_queue.put(slot)
            finally:
                self.end_query()

        return schema, flight.GeneratorStream(schema, generator())

    def exec_sql(self, command):
        self.begin_query(command)
        self.command_queue.put(command)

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
        """The process and the lock must not be serialized into the child."""
        state = self.__dict__.copy()
        state.pop("worker", None)
        state.pop("_status_lock", None)
        return state

    def __setstate__(self, state):
        self.__dict__.update(state)
        self._status_lock = threading.Lock()

    def _temp_tables(self, conn) -> set[str]:
        """Names of this session's temporary tables."""
        try:
            rows = conn.execute(
                "SELECT table_name FROM duckdb_tables() "
                "WHERE database_name = 'temp'"
            ).fetchall()
        except Exception:
            return set()

        return {row[0].lower() for row in rows}

    def in_process_executor(
        self,
        shm_name,
        command_queue,
        empty_queue,
        ready_queue,
        store,
        user,
        database,
        schema,
    ):
        context = SessionContext(user=user, database=database, schema=schema)
        mc = MetadataCache(store)

        shm = shared_memory.SharedMemory(name=shm_name)
        conn = duckdb.connect(database=':memory:')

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

        # Baseline process counters before the first query.
        self._publish_io()

        while True:
            # Blocks indefinitely until an item is available
            command = command_queue.get()

            if command is None:
                break

            # Internal export: write parquet from the session process without
            # streaming the result through the parent.
            if isinstance(command, tuple) and command[0] == "export":
                _, select_sql, temp_path, final_path = command

                mc.refresh()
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

                try:
                    if mc.metadata is None:
                        raise RewriteError("catalog is not ready", "57P03")

                    sql = rewrite_sql(
                        select_sql,
                        mc.metadata,
                        context,
                        temp_tables=self._temp_tables(conn),
                    )
                    target = temp_path.replace("\\", "/").replace("'", "''")

                    self.query_running.value = 1
                    try:
                        copied = conn.execute(
                            f"COPY ({sql}) TO '{target}' (FORMAT PARQUET)"
                        ).fetchone()
                        rows = int(copied[0]) if copied else 0
                        os.replace(temp_path, final_path)
                    finally:
                        self.query_running.value = 0

                    ready_queue.put(("exported", rows))

                except RewriteError as e:
                    ready_queue.put(("error", f"{e.code}: {e}"))

                except duckdb.InterruptException:
                    ready_queue.put(
                        (
                            "error",
                            "57014: canceling statement due to user request",
                        )
                    )

                except Exception as e:
                    if "interrupt" in str(e).lower():
                        ready_queue.put(
                            (
                                "error",
                                "57014: canceling statement due to user request",
                            )
                        )
                    else:
                        ready_queue.put(("error", f"XX000: {e}"))

                finally:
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

            # Refresh the snapshot right before executing the command: the
            # catalog may have changed while the session was waiting.
            mc.refresh()

            # Limits may have changed between queries (shares/resource request).
            apply_limits()

            produced = False
            try:
                if mc.metadata is None:
                    raise RewriteError("catalog is not ready", "57P03")

                sql = rewrite_sql(
                    command,
                    mc.metadata,
                    context,
                    temp_tables=self._temp_tables(conn),
                )
                self.query_running.value = 1
                try:
                    reader = conn.execute(sql).to_arrow_reader(5000)

                    for batch in reader:
                        produced = True
                        slot = empty_queue.get()
                        self.write_slot(slot, batch)
                        ready_queue.put(slot)
                finally:
                    self.query_running.value = 0

            except RewriteError as e:
                # The client receives SQLSTATE and text; the session survives.
                ready_queue.put(("error", f"{e.code}: {e}"))

            except duckdb.InterruptException:
                ready_queue.put(
                    ("error", "57014: canceling statement due to user request")
                )

            except Exception as e:
                if "interrupt" in str(e).lower():
                    ready_queue.put(
                        ("error", "57014: canceling statement due to user request")
                    )
                else:
                    print(f"Error: {e}")
                    ready_queue.put(("error", f"XX000: {e}"))

            else:
                ready_queue.put(None if produced else ("empty",))

            finally:
                # A cancel that arrived at the very end must not affect the
                # next query in this session.
                self.cancel_event.clear()

                # Session process I/O metrics for mdtpdb.session_metrics.
                self._publish_io()

        stop_watcher.set()
        watcher.join(timeout=1)
        conn.close()

    def slot_offset(self, slot):
        return slot * SLOT_SIZE


    def serialize_batch(self, batch):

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

        offset = self.slot_offset(slot)

        size = struct.unpack_from("I", self.shm.buf, offset)[0]

        src = self.shm.buf[offset + 4 : offset + 4 + size]

        buf = pa.py_buffer(src)

        reader = pa.ipc.open_stream(buf)

        return reader.read_next_batch()


