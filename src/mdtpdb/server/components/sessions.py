# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Server session lifecycle, resource assignment and PG connection control."""

from __future__ import annotations

import socket
import time

from mdtpdb.catalog.metadata.model import Metadata
from mdtpdb.runtime.logger import log
from mdtpdb.runtime.resources import MIN_SESSION_MEMORY, ResourceLimitError, ResourceRequest
from mdtpdb.sql.rewrite import PermissionChecker, RewriteError
from mdtpdb.sql.text import lookup_name


class ServerSessionMixin:
    """Server mixin for sessions, resources and cancellation."""

    def metadata_lock_snapshot(self) -> dict:
        catalog = getattr(self, "catalog", None)
        snapshot = getattr(catalog, "lock_snapshot", None)
        if snapshot is None:
            return {"owner": None, "waiters": []}
        return snapshot()

    def sessions_snapshot(self, user: str | None = None):
        """
        Snapshot of sessions and their I/O metrics.

        A regular user sees only their own sessions, a superuser sees all.
        """
        manager = getattr(self, "session_manager", None) or getattr(self, "flight_server", None)
        if manager is None:
            return [], []

        with manager.lock:
            workers = list(manager.workers.values())

        sessions = []
        metrics = []
        lock = self.metadata_lock_snapshot()
        owner = lock.get("owner") or {}
        waiters = lock.get("waiters") or []
        owner_session = owner.get("session_id")
        owner_name = owner.get("session_id") or owner.get("user")

        def wait_matches(status) -> bool:
            session_id = status.get("session_id")
            user_name = status.get("user_name")
            for waiter in waiters:
                waiter_session = waiter.get("session_id")
                if waiter_session and session_id:
                    if waiter_session == session_id:
                        return True
                elif (
                    not waiter_session
                    and user_name
                    and (waiter.get("user") or "").lower() == user_name.lower()
                ):
                    return True
            return False

        for worker in workers:
            status = worker.status()

            if user and not self.is_superuser(user):
                if (status["user_name"] or "").lower() != user.lower():
                    continue

            sessions.append(
                {
                    "session_id": status["session_id"],
                    "user_name": status["user_name"],
                    "database_name": status["database_name"],
                    "schema_name": status["schema_name"],
                    "client": status["client"],
                    "client_ip": status.get("client_ip") or "",
                    "started_at": status["started_at"],
                    "state": status["state"],
                    "current_query": status["current_query"],
                    "last_query": status["last_query"],
                    "queries": status["queries"],
                    "memory_limit_bytes": status["memory_limit_bytes"],
                    "threads": status["threads"],
                    "resource_mode": status["resource_mode"],
                    "requested_memory_bytes": status["requested_memory_bytes"],
                    "requested_threads": status["requested_threads"],
                    "current_query_started_at": status["current_query_started_at"],
                    "progress_percent": status.get("progress_percent"),
                    "waiting_for_client": status.get(
                        "waiting_for_client", False
                    ),
                    "waiting_for_client_seconds": status.get(
                        "waiting_for_client_seconds"
                    ),
                    "pid": status.get("pid"),
                    "cpu_seconds": status.get("cpu_seconds"),
                    "memory_bytes": status.get("memory_bytes"),
                    "query_read_bytes": status.get("query_read_bytes"),
                    "query_write_bytes": status.get("query_write_bytes"),
                    "query_read_ops": status.get("query_read_ops"),
                    "query_write_ops": status.get("query_write_ops"),
                    "locked_by": owner_name,
                    "blocked_by": owner_name if wait_matches(status) else None,
                    "lock_state": (
                        "holding"
                        if owner_session
                        and owner_session == status["session_id"]
                        else "waiting"
                        if wait_matches(status)
                        else None
                    ),
                }
            )
            metrics.append(
                {"session_id": status["session_id"], **status["io"]}
            )

        return sessions, metrics

    def active_queries_snapshot(self, user: str | None = None) -> list[dict]:
        """Rows for mdp.active_queries (running queries only)."""
        sessions, _ = self.sessions_snapshot(user)
        now = time.time()
        host = socket.gethostname()
        rows = []
        for session in sessions:
            if session.get("state") != "running":
                continue
            started = session.get("current_query_started_at")
            duration = (
                max(0.0, now - started.timestamp())
                if hasattr(started, "timestamp")
                else None
            )
            cpu_seconds = session.get("cpu_seconds")
            cpu_percent = (
                (100.0 * cpu_seconds / duration)
                if cpu_seconds is not None and duration and duration > 0
                else None
            )
            rows.append(
                {
                    "session_id": session["session_id"],
                    "user_name": session.get("user_name"),
                    "database_name": session.get("database_name"),
                    "schema_name": session.get("schema_name"),
                    "host": host,
                    "client_ip": session.get("client_ip") or "",
                    "client": session.get("client"),
                    "query": session.get("current_query"),
                    "started_at": started,
                    "duration_seconds": duration,
                    "progress_percent": session.get("progress_percent"),
                    "waiting_for_client": session.get(
                        "waiting_for_client", False
                    ),
                    "waiting_for_client_seconds": session.get(
                        "waiting_for_client_seconds"
                    ),
                    "cpu_seconds": cpu_seconds,
                    "cpu_percent": cpu_percent,
                    "memory_bytes": session.get("memory_bytes"),
                    "read_bytes": session.get("query_read_bytes"),
                    "write_bytes": session.get("query_write_bytes"),
                    "read_ops": session.get("query_read_ops"),
                    "write_ops": session.get("query_write_ops"),
                    "threads": session.get("threads"),
                    "memory_limit_bytes": session.get("memory_limit_bytes"),
                    "pid": session.get("pid"),
                    "state": session.get("state"),
                    "locked_by": session.get("locked_by"),
                    "blocked_by": session.get("blocked_by"),
                    "lock_state": session.get("lock_state"),
                    "operation_id": None,
                    "kind": "query",
                    "table_name": None,
                }
            )

        queue = getattr(self, "dml_queue", None)
        if queue is not None:
            try:
                jobs = queue.active_queries()
            except Exception:
                log.warning("dml_queue: active query snapshot failed", exc_info=True)
                jobs = []
            for job in jobs:
                job_user = job.get("user")
                if (
                    user
                    and not self.is_superuser(user)
                    and (job_user or "").lower() != user.lower()
                ):
                    continue
                started = job.get("started_at") or job.get("enqueued_at")
                duration = (
                    max(0.0, now - started.timestamp())
                    if hasattr(started, "timestamp")
                    else None
                )
                rows.append(
                    {
                        "session_id": None,
                        "user_name": job_user,
                        "database_name": job.get("database"),
                        "schema_name": job.get("schema"),
                        "host": host,
                        "client_ip": str(job.get("client_ip") or ""),
                        "client": "dml-worker",
                        "query": job.get("sql"),
                        "started_at": started,
                        "duration_seconds": duration,
                        "progress_percent": None,
                        "waiting_for_client": False,
                        "waiting_for_client_seconds": None,
                        "cpu_seconds": None,
                        "cpu_percent": None,
                        "memory_bytes": None,
                        "read_bytes": None,
                        "write_bytes": None,
                        "read_ops": None,
                        "write_ops": None,
                        "threads": None,
                        "memory_limit_bytes": None,
                        "pid": None,
                        "state": job.get("status"),
                        "locked_by": None,
                        "blocked_by": None,
                        "lock_state": None,
                        "operation_id": job.get("operation_id"),
                        "kind": job.get("kind"),
                        "table_name": job.get("table"),
                    }
                )
        return rows

    def system_metrics_snapshot(self) -> dict:
        resources = self.resources_snapshot()
        return self.host_metrics.sample(
            resources.get("active_sessions", 0),
            resources.get("active_queries", 0),
        )

    def resources_snapshot(self) -> dict:
        """Resource plan plus current load (for mdp.resources and health)."""
        snapshot = dict(self.resource_manager.snapshot())

        manager = getattr(self, "session_manager", None) or getattr(self, "flight_server", None)
        active_sessions = 0
        active_queries = 0

        if manager is not None:
            with manager.lock:
                workers = list(manager.workers.values())

            active_sessions = len(workers)
            active_queries = sum(
                1 for worker in workers if worker.status()["state"] == "running"
            )

        snapshot["active_sessions"] = active_sessions
        snapshot["active_queries"] = active_queries
        return snapshot

    def assign_session_resources(self, worker) -> dict:
        """Assign limits before a query (share / OS / user request)."""
        manager = getattr(self, "session_manager", None) or getattr(self, "flight_server", None)
        if manager is None:
            return {}

        with manager.lock:
            workers = list(manager.workers.values())

        active = 1
        for other in workers:
            if other is worker:
                continue
            if other.status()["state"] == "running":
                active += 1

        limits = self.resource_manager.limits_for(
            active,
            worker.session.requested_memory_bytes,
            worker.session.requested_threads,
        )

        worker.set_effective_resources(
            limits.memory_bytes,
            limits.threads,
            limits.mode,
        )

        return {
            "memory_limit_bytes": limits.memory_bytes,
            "threads": limits.threads,
            "resource_mode": limits.mode,
            "active_queries": active,
        }

    def session_resources(self, session_id: str) -> dict:
        """Return effective and requested resource state for one session."""

        manager = getattr(self, "session_manager", None) or getattr(
            self,
            "flight_server",
            None,
        )
        worker = None
        if manager is not None:
            with manager.lock:
                worker = manager.workers.get(session_id)
        if worker is None:
            raise LookupError(f"session '{session_id}' not found")

        status = worker.status()
        return {
            "memory_limit_bytes": status["memory_limit_bytes"],
            "threads": status["threads"],
            "resource_mode": status["resource_mode"],
            "requested_memory_bytes": status["requested_memory_bytes"],
            "requested_threads": status["requested_threads"],
        }

    def apply_session_resources(
        self,
        session_id: str,
        user: str | None,
        request: ResourceRequest,
    ) -> dict:
        """Give a session more resources (RESOURCE privilege or superuser)."""
        manager = getattr(self, "session_manager", None) or getattr(self, "flight_server", None)
        worker = None

        if manager is not None:
            with manager.lock:
                worker = manager.workers.get(session_id)

        if worker is None:
            raise RuntimeError("session not found")

        database_name = worker.session.current_db or self.config.default_db_name
        metadata = Metadata.get()
        database = metadata.get_database(database_name)

        if database is None:
            raise RewriteError(f"database '{database_name}' not found", "3D000")

        # Permission to request resources is CONNECT on the database (or ALL/superuser).
        checker = PermissionChecker(metadata, user)
        checker.check(("CONNECT",), database)

        plan = self.resource_manager.plan

        if request.memory_bytes is not None:
            if request.memory_bytes < MIN_SESSION_MEMORY:
                raise ResourceLimitError(
                    f"memory must be at least "
                    f"{MIN_SESSION_MEMORY // (1024 * 1024)} MiB"
                )
            memory_cap = (
                plan.available_worker_memory_bytes
                or plan.total_memory_bytes
            )
            if memory_cap and request.memory_bytes > memory_cap:
                raise ResourceLimitError(
                    "memory request exceeds available worker memory"
                )

        if request.threads is not None:
            if not 1 <= request.threads <= plan.usable_logical_cpus:
                raise ResourceLimitError(
                    f"threads must be in 1..{plan.usable_logical_cpus}"
                )

        worker.set_requested_resources(
            request.memory_bytes,
            request.threads,
            clear_memory=request.clear_memory,
            clear_threads=request.clear_threads,
        )

        self.assign_session_resources(worker)
        status = worker.status()

        return {
            "memory_limit_bytes": status["memory_limit_bytes"],
            "threads": status["threads"],
            "resource_mode": status["resource_mode"],
            "requested_memory_bytes": status["requested_memory_bytes"],
            "requested_threads": status["requested_threads"],
        }

    def export_session_parquet(
        self,
        session_id: str,
        select_sql: str,
        temp_path: str,
        final_path: str,
        profile_context: dict | None = None,
    ) -> tuple[int, list[dict]]:
        """Run COPY ... TO parquet inside a session process."""
        manager = getattr(self, "session_manager", None) or getattr(self, "flight_server", None)
        worker = None

        if manager is not None:
            with manager.lock:
                worker = manager.workers.get(session_id)

        if worker is None:
            raise RuntimeError("session not found")

        return worker.export_parquet(
            select_sql,
            temp_path,
            final_path,
            profile_context=profile_context,
        )

    def set_session_setting(
        self,
        session_id: str,
        name: str,
        value: str,
        requester: str | None = None,
    ) -> dict:
        """Apply an allowlisted DuckDB setting to the caller's session."""
        manager = getattr(self, "session_manager", None) or getattr(
            self, "flight_server", None
        )
        worker = None
        if manager is not None:
            with manager.lock:
                worker = manager.workers.get(session_id)
        if worker is None:
            raise LookupError(f"session '{session_id}' not found")

        if self.users_configured() and requester:
            if (
                not self.is_superuser(requester)
                and (worker.session.user or "").lower()
                != requester.lower()
            ):
                raise RewriteError(
                    "permission denied to change session settings",
                    "42501",
                )
        return worker.set_session_setting(name, value)

    def use_session_database(
        self,
        session_id: str,
        database: str,
        requester: str | None = None,
    ) -> dict:
        """Switch a session's current database without changing its schema."""
        manager = getattr(self, "session_manager", None) or getattr(
            self, "flight_server", None
        )
        worker = None
        if manager is not None:
            with manager.lock:
                worker = manager.workers.get(session_id)
        if worker is None:
            raise LookupError(f"session '{session_id}' not found")

        if self.users_configured() and requester:
            if (
                not self.is_superuser(requester)
                and (worker.session.user or "").lower()
                != requester.lower()
            ):
                raise RewriteError(
                    "permission denied to change session database",
                    "42501",
                )

        metadata = Metadata.get()
        target = lookup_name(metadata.databases, database)
        if target is None:
            raise RewriteError(
                f"database '{database}' not found",
                "3D000",
            )

        if (worker.session.current_db or "").lower() != target.name.lower():
            try:
                worker.reconfigure(database=target.name)
            except RuntimeError as exc:
                if "while a query is running" in str(exc):
                    raise RewriteError(
                        "cannot change database while a query or result "
                        "stream is active",
                        "55006",
                    ) from exc
                raise
        return {
            "database": target.name,
            "schema": worker.session.current_schema,
        }

    def get_session_setting(
        self,
        session_id: str,
        name: str,
        requester: str | None = None,
    ) -> dict:
        """Read an allowlisted DuckDB setting from the caller's session."""
        manager = getattr(self, "session_manager", None) or getattr(
            self, "flight_server", None
        )
        worker = None
        if manager is not None:
            with manager.lock:
                worker = manager.workers.get(session_id)
        if worker is None:
            raise LookupError(f"session '{session_id}' not found")

        if self.users_configured() and requester:
            if (
                not self.is_superuser(requester)
                and (worker.session.user or "").lower()
                != requester.lower()
            ):
                raise RewriteError(
                    "permission denied to read session settings",
                    "42501",
                )
        return worker.get_session_setting(name)

    def cancel_query(
        self,
        session_id: str,
        requester: str | None = None,
        notify: bool = True,
    ) -> dict:
        """Cancel the query running in a session (own query or superuser)."""
        manager = getattr(self, "session_manager", None) or getattr(self, "flight_server", None)
        worker = None

        if manager is not None:
            with manager.lock:
                worker = manager.workers.get(session_id)

        if worker is None:
            raise LookupError(f"session '{session_id}' not found")

        if self.users_configured():
            if not requester:
                raise RewriteError(
                    "permission denied to cancel this query", "42501"
                )
            if not self.is_superuser(requester):
                if (worker.session.user or "").lower() != requester.lower():
                    raise RewriteError(
                        "permission denied to cancel this query", "42501"
                    )

        status = worker.status()
        if status["state"] != "running":
            return {
                "session_id": session_id,
                "user_name": worker.session.user,
                "cancelled": False,
                "reason": "session is idle",
            }

        worker.cancel(notify=notify)

        return {
            "session_id": session_id,
            "user_name": worker.session.user,
            "cancelled": True,
        }

    def kill_session(
        self,
        session_id: str,
        requester: str | None = None,
        caller_session_id: str | None = None,
    ) -> dict:
        """Forcibly terminate a session and its DuckDB child.

        The catalog and other sessions are untouched. Killing the session that
        is executing this command is refused: its response could not be
        delivered and the connection would be torn down mid-command.
        """
        if caller_session_id and caller_session_id == session_id:
            raise RewriteError("cannot kill the current session", "55000")

        manager = getattr(self, "session_manager", None) or getattr(self, "flight_server", None)
        worker = None
        if manager is not None:
            with manager.lock:
                worker = manager.workers.get(session_id)

        if worker is None:
            raise LookupError(f"session '{session_id}' not found")

        if self.users_configured():
            if not requester:
                raise RewriteError(
                    "permission denied to kill this session", "42501"
                )
            if not self.is_superuser(requester):
                if (worker.session.user or "").lower() != requester.lower():
                    raise RewriteError(
                        "permission denied to kill this session", "42501"
                    )

        if manager is not None:
            with manager.lock:
                manager.workers.pop(session_id, None)
                manager.session_tokens.pop(session_id, None)

        worker.close()
        return {
            "session_id": session_id,
            "user_name": worker.session.user,
            "killed": True,
        }
