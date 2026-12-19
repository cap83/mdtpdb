import pyarrow.parquet as pq

from mdtpdb.catalog.metadata.model import UserMetadata
from mdtpdb.catalog.metadata.codec import encode_metadata
from mdtpdb.dml.workers.insert_worker import InsertWorkerProcess


def test_insert_worker_runs_duckdb_and_writes_prepared_file(
    metadata_snapshot,
    workdir,
):
    metadata = metadata_snapshot
    table = metadata.get_table("main", "public", "orders")
    table.files = ["part-0.parquet"]
    UserMetadata(name="admin", is_superuser=True)
    metadata.resolve_links()

    output = workdir / "insert.parquet"
    worker = InsertWorkerProcess()
    try:
        rows = worker.execute_insert_batch(
            metadata=encode_metadata(metadata),
            jobs=[
                {
                    "operation_id": "insert-1",
                    "sql": "INSERT INTO public.orders (id) VALUES (1), (2)",
                    "user": "admin",
                    "database": "main",
                }
            ],
            file_path=str(output),
        )
    finally:
        worker.close()

    assert rows == [2]
    assert pq.read_table(output).to_pylist() == [{"id": 1}, {"id": 2}]
