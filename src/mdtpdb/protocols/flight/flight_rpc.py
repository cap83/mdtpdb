# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""RPC surface between the Flight gateway and the coordinator."""

from __future__ import annotations

from mdtpdb.protocols.control.gateway_rpc import GatewayRpcServer, RpcClientPool


class FlightRpcServer(GatewayRpcServer):
    _ALLOWED = {
        "action",
        "flight_api_command",
        "flight_api_query",
        "flight_sql_action",
        "flight_sql_authenticate",
        "flight_sql_bind_prepared",
        "flight_sql_metadata",
        "flight_sql_prepared_query_schema",
        "flight_sql_prepared_query_start",
        "flight_sql_prepared_update",
        "flight_sql_query_schema",
        "flight_sql_update",
        "ingest_abort",
        "ingest_begin",
        "ingest_empty",
        "ingest_finish",
        "query_close",
        "query_next",
        "query_release",
        "query_start",
    }

    def _dispatch(self, method: str, args: list, kwargs: dict):
        if method not in self._ALLOWED:
            raise ValueError(f"flight RPC method '{method}' is not remotely callable")
        return getattr(self._server, method)(*args, **kwargs)


class FlightRpcBackend:
    """Gateway-side implementation of the FlightSessionService contract."""

    def __init__(
        self,
        endpoints: list[str],
        *,
        timeout_ms: int = 600_000,
    ) -> None:
        self._clients = RpcClientPool(
            list(endpoints),
            timeout_ms=timeout_ms,
        )

    def action(self, action_type, body, session_id, token):
        return self._clients.call(
            "action",
            action_type,
            body,
            session_id,
            token,
        )

    def flight_api_query(self, command, session_id, token):
        return self._clients.call(
            "flight_api_query",
            command,
            session_id,
            token,
        )

    def flight_api_command(self, action_type, body, session_id, token):
        return self._clients.call(
            "flight_api_command",
            action_type,
            body,
            session_id,
            token,
        )

    def query_start(self, session_id, token, sql, peer=None):
        return self._clients.call(
            "query_start",
            session_id,
            token,
            sql,
            peer,
        )

    def flight_sql_authenticate(self, user, password):
        return self._clients.call(
            "flight_sql_authenticate",
            user,
            password,
        )

    def flight_sql_bind_prepared(self, handle, table, session_id, token):
        return self._clients.call(
            "flight_sql_bind_prepared",
            handle,
            table,
            session_id,
            token,
        )

    def flight_sql_metadata(self, command, session_id, token):
        return self._clients.call(
            "flight_sql_metadata",
            command,
            session_id,
            token,
        )

    def flight_sql_action(self, action_type, body, session_id, token):
        return self._clients.call(
            "flight_sql_action",
            action_type,
            body,
            session_id,
            token,
        )

    def flight_sql_query_schema(
        self, sql, session_id, token, peer=None
    ):
        return self._clients.call(
            "flight_sql_query_schema",
            sql,
            session_id,
            token,
            peer,
        )

    def flight_sql_prepared_query_start(
        self, handle, session_id, token, peer=None
    ):
        return self._clients.call(
            "flight_sql_prepared_query_start",
            handle,
            session_id,
            token,
            peer,
        )

    def flight_sql_prepared_query_schema(
        self, handle, session_id, token, peer=None
    ):
        return self._clients.call(
            "flight_sql_prepared_query_schema",
            handle,
            session_id,
            token,
            peer,
        )

    def flight_sql_update(self, sql, session_id, token, peer=None):
        return self._clients.call(
            "flight_sql_update",
            sql,
            session_id,
            token,
            peer,
        )

    def flight_sql_prepared_update(
        self, handle, session_id, token, peer=None
    ):
        return self._clients.call(
            "flight_sql_prepared_update",
            handle,
            session_id,
            token,
            peer,
        )

    def query_next(self, session_id, token, ticket):
        return self._clients.call(
            "query_next",
            session_id,
            token,
            ticket,
        )

    def query_release(self, session_id, token, ticket, slot):
        return self._clients.call(
            "query_release",
            session_id,
            token,
            ticket,
            slot,
        )

    def query_close(self, session_id, token, ticket):
        return self._clients.call(
            "query_close",
            session_id,
            token,
            ticket,
        )

    def ingest_begin(self, payload, session_id, token, schema=None):
        return self._clients.call(
            "ingest_begin",
            payload,
            session_id,
            token,
            schema,
        )

    def ingest_empty(self, payload, session_id, token, schema=None):
        return self._clients.call(
            "ingest_empty",
            payload,
            session_id,
            token,
            schema,
        )

    def ingest_finish(self, stream_id, worker_result):
        return self._clients.call(
            "ingest_finish",
            stream_id,
            worker_result,
        )

    def ingest_abort(self, stream_id, failed=False):
        return self._clients.call(
            "ingest_abort",
            stream_id,
            failed,
        )

    def close(self) -> None:
        self._clients.close()
