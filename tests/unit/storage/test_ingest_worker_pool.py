from mdtpdb.storage import ingest_worker_pool


class _FakeSupervisor:
    created = []

    def __init__(self, factory, name="worker"):
        self.name = name
        self.closed = False
        self.created.append(self)

    def write_stream(self, *args, **kwargs):
        return {"worker": self.name}

    def close(self):
        self.closed = True


def test_ingestion_pool_returns_supervisors(monkeypatch):
    _FakeSupervisor.created = []
    monkeypatch.setattr(
        ingest_worker_pool,
        "WorkerProcessSupervisor",
        _FakeSupervisor,
    )
    pool = ingest_worker_pool.IngestionWorkerPool(2)
    try:
        results = [pool.write_stream(file_path="x") for _ in range(5)]
        assert len(results) == 5
        assert pool._free.qsize() == 2
    finally:
        pool.close()

    assert all(supervisor.closed for supervisor in _FakeSupervisor.created)
