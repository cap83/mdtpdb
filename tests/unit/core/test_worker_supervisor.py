from mdtpdb.runtime.worker_supervisor import WorkerProcessSupervisor


class _FakeWorker:
    def __init__(self, index):
        self.index = index
        self.alive = True
        self.closed = False
        self.fail = index == 0

    def is_alive(self):
        return self.alive

    def close(self):
        self.closed = True
        self.alive = False

    def write_stream(self, *args, **kwargs):
        if self.fail:
            self.alive = False
            raise RuntimeError("simulated worker failure")
        return {"worker": self.index}


def test_supervisor_replaces_a_failed_worker():
    created = []

    def factory():
        worker = _FakeWorker(len(created))
        created.append(worker)
        return worker

    supervisor = WorkerProcessSupervisor(factory, name="test")
    try:
        try:
            supervisor.call("write_stream", "ignored")
        except RuntimeError:
            pass
        else:
            raise AssertionError("first worker should have failed")

        result = supervisor.call("write_stream", "ignored")
        assert result == {"worker": 1}
        assert created[0].closed is True
        assert supervisor.is_alive() is True
    finally:
        supervisor.close()

    assert created[1].closed is True
