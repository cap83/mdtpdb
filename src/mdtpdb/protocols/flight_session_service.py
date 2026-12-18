"""Coordinator-side implementation of Arrow Flight session operations.

The Flight protocol server is a transport adapter. This service owns session
creation, action semantics, query tickets and ingestion streams so the same
contract can be used by a local adapter or a Flight gateway process.
"""

from __future__ import annotations

import json
import queue
import secrets
import threading
import time
import uuid

import pyarrow as pa

from mdtpdb.catalog.metadata import DEFAULT_SCHEMA
from mdtpdb.core.logger import log
from mdtpdb.core.password_policy import before_password_change_allowed
from mdtpdb.core.session.sql_session_worker import SQLSessionWorker


_INGEST_END = object()
_INGEST_ABORT = object()


class _AdmittedGenerator:
    """Release an admission slot on exhaustion, error, close or GC."""

    def __init__(self, generator, release) -> None:
        self._generator = generator
        self._release = release
        self._released = False

    def __iter__(self):
        return self

    def __next__(self):
        try:
            return next(self._generator)
        except StopIteration:
            self._finish()
            raise
        except BaseException:
            self._finish()
            raise

    def _finish(self) -> None:
        if self._released:
            return
        self._released = True
        self._release()

    def close(self) -> None:
        try:
            close = getattr(self._generator, "close", None)
            if callable(close):
                close()
        finally:
            self._finish()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


class _RemoteIngestReader:
    def __init__(self, batches, schema=None) -> None:
        self._batches = batches
        self._schema = schema
        self._finished = False

    def __iter__(self):
        return self

    def __next__(self):
        item = self._batches.get()
        if item is _INGEST_END:
            self._finished = True
            raise StopIteration
        if item is _INGEST_ABORT:
            self._finished = True
            raise RuntimeError("ingest aborted")
        if isinstance(item, BaseException):
            self._finished = True
            raise item
        return item

    def read_all(self):
        if self._finished:
            if self._schema is not None:
                return pa.Table.from_batches([], schema=self._schema)
            return pa.table({})
        batches = []
        for batch in self:
            batches.append(batch)
        if self._schema is not None:
            return pa.Table.from_batches(batches, schema=self._schema)
        return pa.Table.from_batches(batches)


class _IngestStream:
    def __init__(
        self,
        service,
        payload: dict,
        user: str | None,
        schema=None,
        on_finish=None,
    ) -> None:
        self._service = service
        self._on_finish = on_finish
        self._payload = payload
        self._user = user
        self._batches = queue.Queue()
        self._reader = _RemoteIngestReader(self._batches, schema=schema)
        self._aborted = threading.Event()
        self._done = threading.Event()
        self.result = None
        self.error = None
        self.started = time.perf_counter()
        self._thread = threading.Thread(
            target=self._run,
            name="mdtpdb-flight-ingest",
            daemon=True,
        )
        self._thread.start()

    def _run(self) -> None:
        try:
            result = self._service._ingest_reader(
                self._payload,
                self._reader,
                self._user,
            )
            if self._aborted.is_set():
                raise RuntimeError("ingest aborted")
            self.result = result
        except BaseException as exc:
            self.error = exc
        finally:
            self._done.set()
            if self._on_finish is not None:
                self._on_finish()

    def put(self, table: pa.Table) -> None:
        for batch in table.to_batches():
            self._batches.put(batch)

    def finish(self) -> dict:
        self._batches.put(_INGEST_END)
        self._thread.join()
        if self.error is not None:
            raise self.error
        return dict(self.result or {})

    def abort(self) -> None:
        self._aborted.set()
        self._batches.put(_INGEST_ABORT)
        self._thread.join()


class FlightSessionService:
    def __init__(self, server) -> None:
        self.server = server
        self.manager = server.session_manager
        self._lock = threading.Lock()
        self._ingest = {}

    def _json_payload(self, raw, what: str) -> dict:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        if not raw:
            return {}
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise RuntimeError(
                f"{what} payload must be JSON: {exc}"
            ) from exc
        if not isinstance(payload, dict):
            raise RuntimeError(f"{what} payload must be a JSON object")
        return payload

    def _session_worker(self, session_id: str | None, token: str | None):
        return self.manager.validate(session_id, token)

    def login(self, payload: dict) -> dict:
        user = payload.get("user")
        password = payload.get("password")

        if self.server.users_configured():
            metrics = getattr(self.server, "metrics", None)
            if not user:
                if metrics is not None:
                    metrics.auth_failure("invalid")
                raise RuntimeError("login requires user/password")
            if not self.server.authenticate(user, password or ""):
                if metrics is not None:
                    metrics.auth_failure("invalid")
                raise RuntimeError("authentication failed")

        plan = self.server.resource_manager.plan
        if self.manager.count() >= plan.max_sessions:
            raise RuntimeError(
                f"too many sessions (max {plan.max_sessions})"
            )

        worker = SQLSessionWorker(
            self.server.metadata_service.endpoint,
            user=user,
            database=payload.get("database"),
            schema=payload.get("schema") or DEFAULT_SCHEMA,
            client=payload.get("client"),
            memory_limit_bytes=plan.memory_per_share_bytes,
            threads=plan.threads_per_share,
            sessions_dir=str(self.server.sessions_dir),
            s3_config=self.server.config.s3,
            process_memory_mb=self.server.config.workers.process_memory_mb,
        )
        session_id = worker.session.session_id
        session_token = secrets.token_urlsafe(32)
        self.manager.register(worker, session_token)
        return {
            "session_id": session_id,
            "session_token": session_token,
        }

    def action(
        self,
        action_type: str,
        body: str,
        session_id: str | None,
        token: str | None,
    ) -> dict | None:
        if action_type == "login":
            return self.login(self._json_payload(body, "login"))
        if action_type == "health":
            return self.server.health()
        if action_type == "create_user":
            payload = self._json_payload(body, "create_user")
            caller = self._session_worker(session_id, token)
            if self.server.user_must_change_password(caller.session.user):
                raise RuntimeError(
                    "password change required before user management"
                )
            if self.server.users_configured() and not self.server.is_superuser(
                caller.session.user
            ):
                raise RuntimeError("create_user requires a superuser")
            return self.server.create_user(
                name=str(payload.get("user") or ""),
                password=str(payload.get("password") or ""),
                is_superuser=bool(payload.get("superuser", False)),
                update=bool(payload.get("update", False)),
            )
        if action_type == "compact":
            payload = self._json_payload(body, "compact")
            worker = self._session_worker(session_id, token)
            if self.server.users_configured() and not self.server.is_superuser(
                worker.session.user
            ):
                raise RuntimeError("compact requires a superuser")
            try:
                return self.server.compact(payload)
            except Exception as exc:
                log.info("flight: compact failed: %s", exc)
                raise
        if action_type == "backup_metadata":
            payload = self._json_payload(body, "backup_metadata")
            worker = self._session_worker(session_id, token)
            if self.server.users_configured() and not self.server.is_superuser(
                worker.session.user
            ):
                raise RuntimeError("backup_metadata requires a superuser")
            try:
                return self.server.backup_metadata(
                    str(payload.get("path") or ""),
                    user=worker.session.user,
                )
            except Exception as exc:
                log.info("flight: metadata backup failed: %s", exc)
                raise
        if action_type == "cancel":
            payload = self._json_payload(body, "cancel")
            caller = self._session_worker(session_id, token)
            target_id = payload.get("session_id") or caller.session.session_id
            return self.server.cancel_query(target_id, caller.session.user)
        if action_type == "kill":
            payload = self._json_payload(body, "kill")
            caller = self._session_worker(session_id, token)
            target_id = payload.get("session_id") or caller.session.session_id
            return self.server.kill_session(
                target_id,
                caller.session.user,
                caller_session_id=caller.session.session_id,
            )
        if action_type == "logout":
            target = str(body or "")
            worker = self._session_worker(target, token)
            self.manager.remove(target)
            worker.close()
            log.info("flight: closed session %s", target)
            return None
        return None

    def query_start(
        self,
        session_id: str | None,
        token: str | None,
        sql: str,
    ) -> dict:
        worker = self._session_worker(session_id, token)
        if (
            self.server.user_must_change_password(worker.session.user)
            and not before_password_change_allowed(sql)
        ):
            raise RuntimeError(
                "password change required: use ALTER USER current_user WITH PASSWORD"
            )

        self.server.assign_session_resources(worker)

        admission = getattr(self.server, "admission", None)
        if admission is not None:
            admission.acquire()
        metrics = getattr(self.server, "metrics", None)
        started = time.perf_counter()
        try:
            if metrics is not None:
                metrics.query_started("flight")
            try:
                worker.exec_sql(sql)
            except Exception:
                if metrics is not None:
                    metrics.query_finished(
                        "flight",
                        "error",
                        time.perf_counter() - started,
                        "XX000",
                    )
                raise
            else:
                if metrics is not None:
                    metrics.query_finished(
                        "flight", "ok", time.perf_counter() - started
                    )
            schema, generator = worker.get_schema_and_generator_raw()
        except Exception:
            if admission is not None:
                admission.release()
            raise
        if admission is not None:
            generator = _AdmittedGenerator(
                generator,
                admission.release,
            )
        ticket = str(uuid.uuid4())
        self.manager.add_pending(ticket, worker.session.session_id, generator)
        return {"schema": schema, "ticket": ticket}

    def query_next(
        self,
        session_id: str | None,
        token: str | None,
        ticket: str,
    ) -> dict:
        self._session_worker(session_id, token)
        generator = self.manager.get_pending(session_id, ticket)
        if generator is None:
            raise RuntimeError("result ticket not found")
        try:
            batch = next(generator)
        except StopIteration:
            self.manager.drop_pending(ticket)
            return {"batch": None}
        except Exception:
            self.manager.drop_pending(ticket)
            close = getattr(generator, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
            raise
        return {"batch": pa.Table.from_batches([batch])}

    def ingest_begin(
        self,
        payload: dict,
        session_id: str | None,
        token: str | None,
        schema=None,
    ) -> str:
        worker = self._session_worker(session_id, token)
        if self.server.user_must_change_password(worker.session.user):
            raise RuntimeError(
                "password change required: use ALTER USER current_user WITH PASSWORD"
            )
        admission = getattr(self.server, "admission", None)
        if admission is not None:
            admission.acquire()
        stream_id = uuid.uuid4().hex
        try:
            stream = _IngestStream(
                self,
                payload,
                worker.session.user,
                schema=schema,
                on_finish=(
                    admission.release if admission is not None else None
                ),
            )
        except Exception:
            if admission is not None:
                admission.release()
            raise
        with self._lock:
            self._ingest[stream_id] = stream
        return stream_id

    def ingest_batch(self, stream_id: str, table: pa.Table) -> None:
        stream = self._stream(stream_id)
        stream.put(table)

    def ingest_finish(self, stream_id: str) -> dict:
        stream = self._pop_stream(stream_id)
        metrics = getattr(self.server, "metrics", None)
        try:
            result = stream.finish()
        except Exception:
            if metrics is not None:
                metrics.ingest_finished(
                    "error", time.perf_counter() - stream.started
                )
            raise
        if metrics is not None:
            metrics.ingest_finished(
                "ok",
                time.perf_counter() - stream.started,
                rows=int(result.get("rows") or 0),
                bytes_=int(result.get("bytes") or 0),
            )
        log.info(
            "flight: ingested %s row(s) into %s.%s",
            result.get("rows"),
            result.get("schema"),
            result.get("table"),
        )
        return result

    def ingest_abort(self, stream_id: str) -> None:
        try:
            stream = self._pop_stream(stream_id)
        except RuntimeError:
            return
        stream.abort()

    def _stream(self, stream_id: str) -> _IngestStream:
        with self._lock:
            stream = self._ingest.get(stream_id)
        if stream is None:
            raise RuntimeError("ingest stream not found")
        return stream

    def _pop_stream(self, stream_id: str) -> _IngestStream:
        with self._lock:
            stream = self._ingest.pop(stream_id, None)
        if stream is None:
            raise RuntimeError("ingest stream not found")
        return stream

    def _ingest_reader(self, payload: dict, reader, user: str | None) -> dict:
        return self.server.ingest_reader(payload, reader, user=user)

    def close(self) -> None:
        with self._lock:
            streams = list(self._ingest.values())
            self._ingest.clear()
        for stream in streams:
            try:
                stream.abort()
            except Exception:
                log.exception("flight: ingest abort failed during shutdown")
        for worker in self.manager.snapshot():
            session_id = worker.session.session_id
            self.manager.remove(session_id)
            try:
                worker.close()
            except Exception:
                log.exception(
                    "flight: session close failed during shutdown"
                )
