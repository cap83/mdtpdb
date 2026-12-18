import pyarrow as pa

from mdtpdb.core.rpc_codec import decode_arrow_ipc, encode_arrow_ipc
from mdtpdb.protocols.flight_rpc import (
    BinaryRpcClientPool,
    FlightDataRpcServer,
)


class _FakeService:
    def __init__(self):
        self.ingested = []

    def query_next(self, session_id, token, ticket):
        return {"batch": pa.table({"value": [1, 2]})}

    def ingest_batch(self, stream_id, table):
        self.ingested.append((stream_id, table))


def test_flight_data_rpc_round_trips_arrow_batches():
    service = _FakeService()
    server = FlightDataRpcServer(service, endpoint_count=1)
    client = BinaryRpcClientPool(server.endpoints)
    try:
        result, body = client.call(
            "query_next",
            "session-1",
            "token-1",
            "ticket-1",
        )
        assert result == {"has_batch": True}
        assert decode_arrow_ipc(body).to_pydict() == {"value": [1, 2]}

        table = pa.table({"id": [7]})
        client.call(
            "ingest_batch",
            "stream-1",
            body=encode_arrow_ipc(table),
        )
        assert len(service.ingested) == 1
        stream_id, received = service.ingested[0]
        assert stream_id == "stream-1"
        assert received.to_pydict() == {"id": [7]}
    finally:
        client.close()
        server.close()
