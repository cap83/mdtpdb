import pyarrow as pa

from mdtpdb.core.rpc_codec import encode_arrow_ipc
from mdtpdb.protocols.flight_rpc import (
    BinaryRpcClientPool,
    FlightDataRpcServer,
)


class _FakeService:
    def __init__(self):
        self.ingested = []

    def ingest_batch(self, stream_id, table):
        self.ingested.append((stream_id, table))


def test_flight_data_rpc_round_trips_arrow_batches():
    service = _FakeService()
    server = FlightDataRpcServer(service, endpoint_count=1)
    client = BinaryRpcClientPool(server.endpoints)
    try:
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
