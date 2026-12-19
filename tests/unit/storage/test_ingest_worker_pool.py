from mdtpdb.storage.ingestion import ingest_worker_pool


class _FakeSupervisor:
    created = []

    def __init__(self, factory, name="worker"):
        self.name = name
        self.closed = False
        self.invalidated = False
        self.created.append(self)

    def endpoint(self):
        return f"tcp://{self.name}"

    def invalidate(self):
        self.invalidated = True

    def close(self):
        self.closed = True


def test_ingestion_pool_leases_and_releases_supervisors(monkeypatch):
    _FakeSupervisor.created = []
    monkeypatch.setattr(
        ingest_worker_pool,
        "WorkerProcessSupervisor",
        _FakeSupervisor,
    )
    pool = ingest_worker_pool.IngestionWorkerPool(2)
    try:
        leases = [pool.acquire(), pool.acquire()]
        assert {lease.endpoint for lease in leases} == {
            "tcp://ingestion-0",
            "tcp://ingestion-1",
        }
        assert pool._free.qsize() == 0
        leases[0].release()
        assert pool._free.qsize() == 1
        leases[1].release(failed=True)
        assert any(supervisor.invalidated for supervisor in _FakeSupervisor.created)
        assert pool._free.qsize() == 2
    finally:
        pool.close()

    assert all(supervisor.closed for supervisor in _FakeSupervisor.created)
