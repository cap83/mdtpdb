import threading

from mdtpdb.dml.workers import insert_worker_pool


class _FakeWorker:
    instances = []

    def __init__(self, **kwargs):
        self.calls = []
        self.closed = False
        self.kwargs = kwargs
        self.instances.append(self)

    def is_alive(self):
        return not self.closed

    def close(self):
        self.closed = True

    def execute_insert_batch(self, **kwargs):
        self.calls.append("insert")
        return [1]

    def execute_dml_rewrite(self, **kwargs):
        self.calls.append("rewrite")
        return {"rows": 1}


def test_pool_passes_process_memory_limit_to_workers(monkeypatch):
    _FakeWorker.instances = []
    monkeypatch.setattr(
        insert_worker_pool,
        "InsertWorkerProcess",
        _FakeWorker,
    )
    pool = insert_worker_pool.DmlWorkerPool(
        1,
        memory_limit_mb=256,
        threads=3,
        process_memory_mb=1024,
    )
    try:
        assert _FakeWorker.instances[0].kwargs == {
            "memory_limit_mb": 256,
            "threads": 3,
            "process_memory_mb": 1024,
            "timeout_ms": 86_400_000,
            "parquet_compression": "snappy",
            "temp_root": None,
        }
    finally:
        pool.close()


def test_pool_returns_workers_after_success(monkeypatch):
    _FakeWorker.instances = []
    monkeypatch.setattr(
        insert_worker_pool,
        "InsertWorkerProcess",
        _FakeWorker,
    )
    pool = insert_worker_pool.DmlWorkerPool(2)
    try:
        for _ in range(5):
            assert pool.execute_insert_batch(
                metadata={},
                jobs=[],
                file_path="x.parquet",
            ) == [1]
        assert pool._free.qsize() == 2
        assert sum(len(worker.calls) for worker in _FakeWorker.instances) == 5
    finally:
        pool.close()


class _CancelableWorker(_FakeWorker):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.started = threading.Event()
        self.release = threading.Event()

    def execute_insert_batch(self, **kwargs):
        self.started.set()
        self.release.wait(5)
        return [1]

    def cancel(self):
        self.release.set()


def test_pool_routes_cancel_to_the_active_operation(monkeypatch):
    _CancelableWorker.instances = []
    monkeypatch.setattr(
        insert_worker_pool,
        "InsertWorkerProcess",
        _CancelableWorker,
    )
    pool = insert_worker_pool.DmlWorkerPool(1)
    result = []
    thread = None
    try:
        thread = threading.Thread(
            target=lambda: result.append(
                pool.execute_insert_batch(
                    metadata={},
                    jobs=[{"operation_id": "dml_1"}],
                    file_path="x.parquet",
                )
            )
        )
        thread.start()
        worker = _CancelableWorker.instances[0]
        assert worker.started.wait(2)
        assert pool.cancel("dml_1") is True
        thread.join(timeout=5)
        assert not thread.is_alive()
        assert result == [[1]]
        assert pool.cancel("dml_1") is False
    finally:
        if thread is not None:
            thread.join(timeout=2)
        pool.close()
