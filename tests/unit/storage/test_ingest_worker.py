import pyarrow as pa
import pyarrow.parquet as pq

from mdtpdb.storage.ingest_worker import IngestionWorkerProcess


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
