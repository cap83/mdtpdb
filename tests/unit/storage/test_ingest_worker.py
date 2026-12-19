import pyarrow as pa
import pyarrow.parquet as pq

from mdtpdb.storage.ingestion.ingest_worker import (
    SHM_BATCH_OVERHEAD_BYTES,
    IngestionWorkerClient,
    IngestionWorkerProcess,
)


def test_ingest_worker_streams_batches_to_prepared_file(workdir):
    path = workdir / "streamed.parquet"
    worker = IngestionWorkerProcess()
    try:
        result = worker.write_stream(
            str(path),
            [
                pa.record_batch([pa.array([1, 2], type=pa.int64())], names=["id"]),
                pa.record_batch([pa.array([3], type=pa.int64())], names=["id"]),
            ],
        )
    finally:
        worker.close()

    assert result["rows"] == 3
    assert result["file"] == "streamed.parquet"
    assert pq.read_table(path).to_pylist() == [
        {"id": 1},
        {"id": 2},
        {"id": 3},
    ]


def test_ingest_worker_shared_memory_path(workdir):
    worker = IngestionWorkerProcess()
    try:
        for index, rows in enumerate((100_000, 500_000)):
            path = workdir / f"shared-memory-{index}.parquet"
            batch = pa.record_batch(
                [pa.array(range(rows), type=pa.int64())],
                names=["id"],
            )
            client = IngestionWorkerClient(worker.endpoint)
            try:
                begin = client.begin_file(
                    str(path),
                    shm_bytes=batch.nbytes + SHM_BATCH_OVERHEAD_BYTES,
                )
                assert begin["shm_size"] >= batch.nbytes
                assert client._shm is not None
                client.send_batch(batch)
                result = client.finish()
            finally:
                client.close()

            assert result["rows"] == rows
            assert pq.read_table(path).num_rows == rows
    finally:
        worker.close()
