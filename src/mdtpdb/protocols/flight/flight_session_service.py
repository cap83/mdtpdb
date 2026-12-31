# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Coordinator-side implementation of Arrow Flight session operations.

The Flight protocol server is a transport adapter. This service owns session
creation, action semantics, query tickets and ingestion streams so the same
contract can be used by a local adapter or a Flight gateway process.
"""

from __future__ import annotations

import json
import secrets
import threading
import time
import uuid

import pyarrow as pa

from mdtpdb.catalog.metadata.model import DEFAULT_SCHEMA
from mdtpdb.runtime.client_address import normalize_client_ip
from mdtpdb.runtime.logger import log
from mdtpdb.runtime.idempotency import normalize_request_id
from mdtpdb.runtime.password_policy import before_password_change_allowed
from mdtpdb.protocols.flight_sql.service import FlightSqlService
from mdtpdb.protocols.mdtp_flight.service import MdtpFlightService
from mdtpdb.protocols.postgres.text import first_line as _first_line
from mdtpdb.protocols.postgres.text import split_sqlstate as _split_sqlstate
from mdtpdb.session.sql_session_worker import SQLSessionWorker
from mdtpdb.sql.admin import (
    AdminSqlExecutor,
    parse_admin_call,
    parse_use_database,
)
from mdtpdb.sql.info import info_value, parse_info_calls
from mdtpdb.sql.text import strip_leading_comments
from mdtpdb.system_views.sessions import is_system_query
from mdtpdb.replication.protocol import REPLICATION_ACTION


class _ReaderLease:
    """Coordinator-side reader lease held for a query ticket lifetime."""

    def __init__(self, catalog, owner: str | None) -> None:
        self._catalog = (
            catalog
            if catalog is not None
            and hasattr(catalog, "acquire_reader_lease")
            else None
        )
        self._owner = owner
        self.token: str | None = None
        self.version: int | None = None

    def acquire(self, version: int | None = None) -> None:
        if self._catalog is None:
            return
        lease = self._catalog.acquire_reader_lease(
            version=version,
            owner=self._owner,
        )
        self.token = str(lease["token"])
        self.version = int(lease["version"])

    def release(self) -> None:
        token = self.token
        self.token = None
        if self._catalog is not None and token is not None:
            try:
                self._catalog.release_reader_lease(token)
            except Exception:
                log.debug("flight: reader lease release failed", exc_info=True)

    def reacquire(self) -> None:
        if self._catalog is None:
            return
        self.acquire(version=self.version)


class _QueryTicket:
    """Result-slot state, admission and reader-lease ownership."""

    def __init__(self, worker, admission, reader_lease=None) -> None:
        self._worker = worker
        self._admission = admission
        self._reader_lease = reader_lease
        self._closed = False

    def reacquire_reader_lease(self) -> None:
        if self._closed:
            return
        if self._reader_lease is not None:
            self._reader_lease.reacquire()

    def next_slot(self):
        try:
            slot = self._worker.next_result_slot()
        except Exception:
            self.close()
            raise
        if slot is None:
            try:
                self._worker.finish_result()
            finally:
                self._finish()
        return slot

    def release_slot(self, slot) -> None:
        self._worker.release_slot(slot)

    def close(self) -> None:
        if self._closed:
            return
        try:
            self._worker.finish_result()
        finally:
            self._finish()

    def _finish(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._admission is not None:
            self._admission.release()
        if self._reader_lease is not None:
            self._reader_lease.release()


class _IngestState:
    """One direct gateway-to-ingestion-worker stream."""

    def __init__(
        self,
        *,
        stream_id: str,
        session_id: str | None,
        state: dict,
        lease,
        admission,
    ) -> None:
        self.stream_id = stream_id
        self.session_id = session_id
        self.state = state
        self.lease = lease
        self.admission = admission
        self.started = time.perf_counter()
        self.released = False

    def release(self, *, failed: bool = False) -> None:
        if self.released:
            return
        self.released = True
        try:
            self.lease.release(failed=failed)
        finally:
            if self.admission is not None:
                self.admission.release()


class FlightSessionService:
    def __init__(self, server) -> None:
        self.server = server
        self.manager = server.session_manager
        self._lock = threading.Lock()
        self._ingest = {}
        self._flight_sql = FlightSqlService(server)
        self._flight_api = MdtpFlightService(server)
        self._admin_sql = AdminSqlExecutor(server)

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

    def _clear_active_queries(self, worker) -> None:
        """Abandon an old result stream before starting a new SQL query.

        A Flight SQL client may close a result set without reading every batch
        (or fail while reading a batch). The old child would otherwise keep its
        slot/reply stream alive and the next query could receive stale rows or
        a stale error. There is one worker per session, so a new query replaces
        the previous result.
        """
        session_id = worker.session.session_id
        states = self.manager.take_pending(session_id)
        active = bool(states) or getattr(worker, "state", None) == "running"
        if not active:
            return
        for state in states:
            try:
                state.close()
            except Exception:
                log.debug(
                    "flight: failed to close abandoned query state",
                    exc_info=True,
                )
        try:
            worker.abort_query()
        except Exception:
            log.debug(
                "flight: failed to reset session worker for new query",
                exc_info=True,
            )

    def _request_id(self, payload: dict) -> str | None:
        try:
            return normalize_request_id(payload.get("request_id"))
        except ValueError as exc:
            raise RuntimeError(str(exc)) from exc

    def _request_result(self, request_id: str | None) -> dict | None:
        if not request_id:
            return None
        catalog = getattr(self.server, "catalog", None)
        finder = getattr(catalog, "find_request", None)
        if finder is None:
            return None
        return finder(request_id)

    def _claim_request(self, request_id: str | None) -> dict | None:
        if not request_id:
            return None
        catalog = getattr(self.server, "catalog", None)
        claimer = getattr(catalog, "claim_request", None)
        if claimer is None:
            return self._request_result(request_id)
        return claimer(request_id, "flight_ingest")

    def _release_request(self, request_id: str | None) -> None:
        if not request_id:
            return
        catalog = getattr(self.server, "catalog", None)
        releaser = getattr(catalog, "release_request", None)
        if releaser is None:
            return
        try:
            releaser(request_id)
        except Exception:
            log.debug("flight: request claim release failed", exc_info=True)

    def flight_sql_authenticate(self, user: str, password: str) -> dict:
        """Create a session for the HTTP Basic Flight handshake."""

        database = getattr(self.server.config, "default_db_name", None)
        return self.login(
            {
                "user": user,
                "password": password,
                "database": database,
            }
        )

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
        if (
            plan.max_sessions_per_user > 0
            and self.manager.count_for_user(user) >= plan.max_sessions_per_user
        ):
            label = user or "<anonymous>"
            raise RuntimeError(
                f"too many sessions for user '{label}' "
                f"(max {plan.max_sessions_per_user})"
            )

        client = payload.get("client")
        protocol = "flight"
        client_ip = normalize_client_ip(payload.get("client_ip"))
        if isinstance(client, str) and client.startswith("mdtpdb-pg:"):
            protocol = "pg"
            client = client[len("mdtpdb-pg:") :]
            # The PG gateway connects to Flight from loopback; the actual
            # PostgreSQL peer is carried in the prefixed client field.
            client_ip = normalize_client_ip(client)
        profile_log = getattr(self.server, "profile_log", None)
        profile_sink = (
            profile_log.record
            if profile_log is not None and getattr(profile_log, "enabled", False)
            else None
        )
        worker = SQLSessionWorker(
            self.server.metadata_service.endpoint,
            user=user,
            database=payload.get("database"),
            schema=payload.get("schema") or DEFAULT_SCHEMA,
            client=client,
            memory_limit_bytes=plan.memory_per_session_bytes,
            threads=plan.threads_per_session,
            protocol=protocol,
            client_ip=client_ip,
            sessions_dir=str(self.server.sessions_dir),
            s3_config=self.server.config.s3,
            extensions_config=getattr(
                self.server.config, "duckdb_extensions", None
            ),
            process_memory_mb=self.server.config.workers.process_memory_mb,
            parquet_compression=self.server.config.parquet.compression,
            profile_sink=profile_sink,
            profile_settings={
                "plan_mode": getattr(
                    getattr(self.server.config, "profiling", None),
                    "plan_mode",
                    "slow",
                ),
                "slow_threshold_ms": getattr(
                    getattr(self.server.config, "profiling", None),
                    "slow_threshold_ms",
                    500.0,
                ),
            },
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
        if action_type == REPLICATION_ACTION:
            return self.server.replication_request(
                self._json_payload(body, "replication")
            )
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

    def flight_api_query(
        self,
        command: bytes,
        session_id: str | None,
        token: str | None,
    ):
        worker = self._session_worker(session_id, token)
        return self._flight_api.read(command, worker)

    def flight_api_command(
        self,
        action_type: str,
        body: bytes,
        session_id: str | None,
        token: str | None,
    ) -> bytes:
        worker = self._session_worker(session_id, token)
        return self._flight_api.action(action_type, body, worker)

    def flight_sql_metadata(
        self,
        command: bytes,
        session_id: str | None,
        token: str | None,
    ):
        worker = self._session_worker(session_id, token)
        return self._flight_sql.metadata(command, worker)

    def flight_sql_action(
        self,
        action_type: str,
        body: bytes,
        session_id: str | None,
        token: str | None,
    ) -> bytes:
        worker = self._session_worker(session_id, token)
        return self._flight_sql.action(action_type, body, worker)

    @staticmethod
    def _schema_sql(sql: str) -> str:
        text = strip_leading_comments(sql).strip().rstrip(";").strip()
        first = (text.split(None, 1)[0] if text else "").lower()
        if first in {"select", "with", "values"}:
            return (
                "SELECT * FROM ("
                f"{text}"
                ") AS __mdtpdb_flight_sql_schema LIMIT 0"
            )
        return text

    def flight_sql_query_schema(
        self,
        sql: str,
        session_id: str | None,
        token: str | None,
        peer: str | None = None,
    ):
        cleaned_sql = strip_leading_comments(sql).strip()
        if parse_info_calls(cleaned_sql) is not None:
            return self.query_start(session_id, token, sql, peer=peer)["schema"]
        if parse_use_database(cleaned_sql) is not None:
            # GetSchema must not execute a session-changing statement.
            return pa.schema([])
        admin_call = parse_admin_call(cleaned_sql)
        if admin_call is not None:
            return self._admin_sql.schema(admin_call)
        result = self.query_start(
            session_id,
            token,
            self._schema_sql(sql),
            peer=peer,
        )
        if not result.get("empty"):
            try:
                self.query_close(session_id, token, result["ticket"])
            except Exception:
                log.debug("flight: schema probe close failed", exc_info=True)
        return result["schema"]

    def flight_sql_bind_prepared(
        self,
        handle: bytes,
        table,
        session_id: str | None,
        token: str | None,
    ) -> None:
        worker = self._session_worker(session_id, token)
        self._flight_sql.bind_prepared(handle, table, worker)

    def flight_sql_prepared_query_start(
        self,
        handle: bytes,
        session_id: str | None,
        token: str | None,
        peer: str | None = None,
    ) -> dict:
        worker = self._session_worker(session_id, token)
        sql = self._flight_sql.prepared_sql(handle, worker)
        return self.query_start(session_id, token, sql, peer=peer)

    def flight_sql_prepared_query_schema(
        self,
        handle: bytes,
        session_id: str | None,
        token: str | None,
        peer: str | None = None,
    ):
        worker = self._session_worker(session_id, token)
        sql = self._flight_sql.prepared_sql(handle, worker)
        return self.flight_sql_query_schema(
            sql,
            session_id,
            token,
            peer=peer,
        )

    def _record_query_log(
        self,
        worker,
        sql: str,
        *,
        started_at: float,
        started_perf: float,
        status: str,
        code: str | None = None,
        error: str | None = None,
    ) -> None:
        query_log = getattr(self.server, "query_log", None)
        if query_log is None:
            return
        if getattr(worker.session, "protocol", "flight") == "pg":
            # The PostgreSQL gateway records every PG statement (including
            # statements handled locally without reaching this service).
            return
        query_log.record(
            sql=sql,
            user=worker.session.user,
            database=worker.session.current_db,
            schema=worker.session.current_schema,
            session_id=worker.session.session_id,
            client_ip=worker.session.client_ip,
            status=status,
            code=code,
            error=error,
            started_at=started_at,
            duration_seconds=time.perf_counter() - started_perf,
        )

    def _update_client_ip(self, worker, peer: str | None) -> None:
        if not peer:
            return
        if getattr(worker.session, "protocol", "flight") == "pg":
            return
        client_ip = normalize_client_ip(peer)
        if client_ip:
            worker.session.client_ip = client_ip

    def _run_logged_update(
        self,
        worker,
        sql: str,
        action,
        *,
        peer: str | None = None,
    ):
        self._update_client_ip(worker, peer)
        if getattr(worker.session, "protocol", "flight") == "pg":
            return action()
        started_perf = time.perf_counter()
        started_at = time.time()
        status = "ok"
        code = None
        error = None
        try:
            return action()
        except Exception as exc:
            status = "error"
            code, message = _split_sqlstate(_first_line(exc))
            error = message
            raise
        finally:
            self._record_query_log(
                worker,
                sql,
                started_at=started_at,
                started_perf=started_perf,
                status=status,
                code=code,
                error=error,
            )

    def flight_sql_update(
        self,
        sql: str,
        session_id: str | None,
        token: str | None,
        peer: str | None = None,
    ) -> int:
        worker = self._session_worker(session_id, token)
        return self._run_logged_update(
            worker,
            sql,
            lambda: self._flight_sql.statement_update(sql, worker),
            peer=peer,
        )

    def flight_sql_prepared_update(
        self,
        handle: bytes,
        session_id: str | None,
        token: str | None,
        peer: str | None = None,
    ) -> int:
        worker = self._session_worker(session_id, token)
        statements = self._flight_sql.prepared_sqls(handle, worker)

        def action() -> int:
            affected = 0
            for sql in statements:
                affected += int(
                    self._flight_sql.statement_update(sql, worker)
                )
            return affected

        return self._run_logged_update(
            worker,
            "; ".join(statements) or "<prepared update>",
            action,
            peer=peer,
        )

    def query_start(
        self,
        session_id: str | None,
        token: str | None,
        sql: str,
        peer: str | None = None,
    ) -> dict:
        worker = self._session_worker(session_id, token)
        self._update_client_ip(worker, peer)
        started_perf = time.perf_counter()
        started_at = time.time()
        status = "ok"
        code = None
        error = None
        try:
            return self._query_start_worker(worker, sql)
        except Exception as exc:
            status = "error"
            code, message = _split_sqlstate(_first_line(exc))
            error = message
            raise
        finally:
            self._record_query_log(
                worker,
                sql,
                started_at=started_at,
                started_perf=started_perf,
                status=status,
                code=code,
                error=error,
            )

    def _query_start_worker(self, worker, sql: str) -> dict:
        if (
            self.server.user_must_change_password(worker.session.user)
            and not before_password_change_allowed(sql)
        ):
            raise RuntimeError(
                "password change required: use ALTER USER current_user WITH PASSWORD"
            )

        cleaned_sql = strip_leading_comments(sql).strip()
        use_database = parse_use_database(cleaned_sql)
        if use_database is not None:
            self._clear_active_queries(worker)
            self.server.use_session_database(
                worker.session.session_id,
                use_database,
                requester=worker.session.user,
            )
            table = pa.table({})
            return {
                "schema": table.schema,
                "ticket": str(uuid.uuid4()),
                "empty": False,
                "first_slot": None,
                "table": table,
            }
        info_calls = parse_info_calls(cleaned_sql)
        if info_calls is not None:
            columns = {}
            for name, alias in info_calls:
                value = info_value(
                    self.server,
                    name,
                    user=worker.session.user,
                    database=worker.session.current_db,
                    schema=worker.session.current_schema,
                    session_id=worker.session.session_id,
                )
                columns[alias or name] = [value]
            table = pa.table(columns)
            return {
                "schema": table.schema,
                "ticket": str(uuid.uuid4()),
                "empty": False,
                "first_slot": None,
                "table": table,
            }

        admin_call = parse_admin_call(cleaned_sql)
        if admin_call is not None:
            if admin_call.name in {"mdp_set_setting", "mdp_get_setting"}:
                self._clear_active_queries(worker)
            table = self._admin_sql.execute_call(
                admin_call,
                user=worker.session.user,
                session_id=worker.session.session_id,
                database=worker.session.current_db,
                schema=worker.session.current_schema,
            )
            return {
                "schema": table.schema,
                "ticket": str(uuid.uuid4()),
                "empty": False,
                "first_slot": None,
                "table": table,
            }

        if is_system_query(sql):
            table = self.server.system_query(sql, worker.session.user)
            return {
                "schema": table.schema,
                "ticket": str(uuid.uuid4()),
                "empty": False,
                "first_slot": None,
                "table": table,
            }

        self.server.assign_session_resources(worker)

        admission = getattr(self.server, "admission", None)
        if admission is not None:
            admission.acquire()
        self._clear_active_queries(worker)
        reader_lease = _ReaderLease(
            getattr(self.server, "catalog", None),
            owner=worker.session.session_id,
        )
        metrics = getattr(self.server, "metrics", None)
        started = time.perf_counter()
        try:
            reader_lease.acquire()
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
            result = worker.start_result_slots()
        except Exception:
            reader_lease.release()
            if admission is not None:
                admission.release()
            raise
        ticket = str(uuid.uuid4())
        if result["kind"] == "empty":
            reader_lease.release()
            if admission is not None:
                admission.release()
            return {
                "schema": result["schema"],
                "ticket": ticket,
                "empty": True,
                "first_slot": None,
            }
        ticket_state = _QueryTicket(worker, admission, reader_lease)
        self.manager.add_pending(ticket, worker.session.session_id, ticket_state)
        return {
            "schema": result["schema"],
            "ticket": ticket,
            "empty": False,
            "first_slot": result["slot"],
        }

    def reacquire_reader_leases(self) -> None:
        """Restore active query pins after the catalog service restarts."""
        for state in self.manager.pending_states():
            try:
                state.reacquire_reader_lease()
            except Exception:
                log.exception("flight: cannot reacquire reader lease")

    def query_next(
        self,
        session_id: str | None,
        token: str | None,
        ticket: str,
    ) -> dict:
        worker = self._session_worker(session_id, token)
        state = self.manager.get_pending(session_id, ticket)
        if state is None:
            raise RuntimeError("result ticket not found")
        try:
            slot = state.next_slot()
        except Exception:
            self.manager.drop_pending(ticket)
            try:
                worker.abort_query()
            except Exception:
                log.debug(
                    "flight: failed to reset worker after result error",
                    exc_info=True,
                )
            raise
        if slot is None:
            self.manager.drop_pending(ticket)
        return {"slot": slot}

    def query_release(
        self,
        session_id: str | None,
        token: str | None,
        ticket: str,
        slot: int,
    ) -> dict:
        self._session_worker(session_id, token)
        state = self.manager.get_pending(session_id, ticket)
        if state is None:
            raise RuntimeError("result ticket not found")
        state.release_slot(slot)
        return {"released": True}

    def query_close(
        self,
        session_id: str | None,
        token: str | None,
        ticket: str,
    ) -> dict:
        worker = self._session_worker(session_id, token)
        state = self.manager.get_pending(session_id, ticket)
        if state is None:
            return {"closed": False}
        self.manager.drop_pending(ticket)
        active = getattr(worker, "state", None) == "running"
        state.close()
        if active:
            try:
                worker.abort_query()
            except Exception:
                log.debug(
                    "flight: failed to reset worker after ticket close",
                    exc_info=True,
                )
        return {"closed": True}

    def ingest_begin(
        self,
        payload: dict,
        session_id: str | None,
        token: str | None,
        schema=None,
    ) -> dict:
        worker = self._session_worker(session_id, token)
        if self.server.user_must_change_password(worker.session.user):
            raise RuntimeError(
                "password change required: use ALTER USER current_user WITH PASSWORD"
            )
        payload = dict(payload)
        current_db = getattr(worker.session, "current_db", None)
        current_schema = getattr(worker.session, "current_schema", None)
        if not payload.get("database") and current_db:
            payload["database"] = current_db
        if not payload.get("schema") and current_schema:
            payload["schema"] = current_schema
        request_id = self._request_id(payload)
        previous = self._claim_request(request_id)
        if previous is not None:
            return {"already_applied": True, "result": previous}
        admission = getattr(self.server, "admission", None)
        if admission is not None:
            admission.acquire()
        try:
            pool = getattr(self.server, "ingest_worker", None)
            if pool is None:
                raise RuntimeError("ingestion worker pool is not configured")
            state = self.server.prepare_ingest_stream(
                payload,
                schema,
                user=worker.session.user,
            )
            lease = pool.acquire()
        except Exception:
            self._release_request(request_id)
            if admission is not None:
                admission.release()
            raise
        stream_id = uuid.uuid4().hex
        ingest_state = _IngestState(
            stream_id=stream_id,
            session_id=worker.session.session_id,
            state=state,
            lease=lease,
            admission=admission,
        )
        with self._lock:
            self._ingest[stream_id] = ingest_state
        info = {
            "stream_id": stream_id,
            "worker_endpoint": lease.endpoint,
            "mode": "partitioned" if state["partitioned"] else "file",
            "json_columns": list(state.get("json_columns") or []),
            "list_types": dict(state.get("list_types") or {}),
            "column_types": list(state.get("column_types") or []),
        }
        if state["partitioned"]:
            info.update(
                {
                    "metadata": state["metadata"],
                    "database": state["database"],
                    "schema": state["schema"],
                    "table": state["table"],
                    "staging_dir": state["staging_dir"],
                    "operation_id": state["operation_id"],
                }
            )
        else:
            info["file_path"] = state["file_path"]
        return info

    def ingest_empty(
        self,
        payload: dict,
        session_id: str | None,
        token: str | None,
        schema=None,
    ) -> dict:
        worker = self._session_worker(session_id, token)
        if self.server.user_must_change_password(worker.session.user):
            raise RuntimeError(
                "password change required: use ALTER USER current_user WITH PASSWORD"
            )
        if schema is None:
            raise RuntimeError("do_put: input schema is required")
        payload = dict(payload)
        current_db = getattr(worker.session, "current_db", None)
        current_schema = getattr(worker.session, "current_schema", None)
        if not payload.get("database") and current_db:
            payload["database"] = current_db
        if not payload.get("schema") and current_schema:
            payload["schema"] = current_schema
        request_id = self._request_id(payload)
        previous = self._claim_request(request_id)
        if previous is not None:
            return previous
        admission = getattr(self.server, "admission", None)
        if admission is not None:
            admission.acquire()
        metrics = getattr(self.server, "metrics", None)
        started = time.perf_counter()
        try:
            data = pa.Table.from_batches([], schema=schema)
            result = self.server.ingest_table(
                payload,
                data,
                user=worker.session.user,
            )
        except Exception:
            self._release_request(request_id)
            if metrics is not None:
                metrics.ingest_finished(
                    "error", time.perf_counter() - started
                )
            raise
        else:
            if metrics is not None:
                metrics.ingest_finished(
                    "ok",
                    time.perf_counter() - started,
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
        finally:
            self._release_request(request_id)
            if admission is not None:
                admission.release()

    def ingest_finish(self, stream_id: str, worker_result: dict) -> dict:
        state = self._pop_stream(stream_id)
        metrics = getattr(self.server, "metrics", None)
        try:
            result = self.server.finish_ingest_stream(
                state.state,
                worker_result,
            )
        except Exception:
            if metrics is not None:
                metrics.ingest_finished(
                    "error", time.perf_counter() - state.started
                )
            raise
        else:
            if metrics is not None:
                metrics.ingest_finished(
                    "ok",
                    time.perf_counter() - state.started,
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
        finally:
            self.server.cleanup_ingest_stream(state.state)
            state.release()

    def ingest_abort(self, stream_id: str, failed: bool = False) -> None:
        try:
            state = self._pop_stream(stream_id)
        except RuntimeError:
            return
        try:
            self.server.cleanup_ingest_stream(state.state)
        finally:
            state.release(failed=bool(failed))

    def _pop_stream(self, stream_id: str) -> _IngestState:
        with self._lock:
            stream = self._ingest.pop(stream_id, None)
        if stream is None:
            raise RuntimeError("ingest stream not found")
        return stream

    def close(self) -> None:
        with self._lock:
            streams = list(self._ingest.values())
            self._ingest.clear()
        for stream in streams:
            try:
                self.server.cleanup_ingest_stream(stream.state)
            except Exception:
                log.exception("flight: ingest cleanup failed during shutdown")
            stream.release(failed=True)
        for worker in self.manager.snapshot():
            session_id = worker.session.session_id
            self.manager.remove(session_id)
            try:
                worker.close()
            except Exception:
                log.exception(
                    "flight: session close failed during shutdown"
                )
