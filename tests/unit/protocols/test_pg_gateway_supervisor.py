import threading

from mdtpdb.protocols.postgres.gateway import PgGatewayProcess


class _FakeProcess:
    def __init__(self):
        self.alive = True
        self.joined = False
        self.terminated = False

    def is_alive(self):
        return self.alive

    def join(self, timeout=None):
        self.joined = True
        self.alive = False

    def terminate(self):
        self.terminated = True
        self.alive = False


class _RestartingGateway(PgGatewayProcess):
    def __init__(self):
        self._stop_requested = threading.Event()
        self._state_lock = threading.RLock()
        self._restart_delay = 0.01
        self._process = None
        self._job = None
        self.launches = []

    def _launch(self):
        self.launches.append(1)
        process = _FakeProcess()
        with self._state_lock:
            self._process = process
        if len(self.launches) >= 2:
            self._stop_requested.set()


def test_pg_gateway_restarts_after_unexpected_exit():
    gateway = _RestartingGateway()
    gateway.serve()
    assert len(gateway.launches) == 2
    assert gateway._process is not None
    assert gateway._process.joined
