"""RPC surface between the Flight gateway and the coordinator."""

from __future__ import annotations

from mdtpdb.protocols.gateway_rpc import GatewayRpcServer, RpcClientPool


class FlightRpcServer(GatewayRpcServer):
    _ALLOWED = {
        "action",
        "ingest_abort",
        "ingest_batch",
        "ingest_begin",
        "ingest_finish",
        "query_next",
        "query_start",
    }

    def _dispatch(self, method: str, args: list, kwargs: dict):
        if method not in self._ALLOWED:
            raise ValueError(f"flight RPC method '{method}' is not remotely callable")
        return getattr(self._server, method)(*args, **kwargs)


class FlightRpcBackend:
    """Gateway-side implementation of the FlightSessionService contract."""

    def __init__(self, endpoints: list[str]) -> None:
        self._clients = RpcClientPool(list(endpoints))

    def action(self, action_type, body, session_id, token):
        return self._clients.call(
            "action",
            action_type,
            body,
            session_id,
            token,
        )

    def query_start(self, session_id, token, sql):
        return self._clients.call("query_start", session_id, token, sql)

    def query_next(self, session_id, token, ticket):
        return self._clients.call(
            "query_next",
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

    def ingest_batch(self, stream_id, table):
        return self._clients.call("ingest_batch", stream_id, table)

    def ingest_finish(self, stream_id):
        return self._clients.call("ingest_finish", stream_id)

    def ingest_abort(self, stream_id):
        return self._clients.call("ingest_abort", stream_id)

    def close(self) -> None:
        self._clients.close()
