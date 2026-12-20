import threading

from mdtpdb.runtime.supervised_gateway import SupervisedGatewayProcess


class _StubbornProcess:
    def __init__(self):
        self.terminate_calls = 0
        self.kill_calls = 0
        self.joins = 0
        self.alive = True

    def is_alive(self):
        return self.alive

    def terminate(self):
        self.terminate_calls += 1

    def join(self, timeout=None):
        self.joins += 1
        if self.kill_calls:
            self.alive = False

    def kill(self):
        self.kill_calls += 1
        self.alive = False


def test_discard_current_kills_process_that_ignores_sigterm():
    gateway = object.__new__(SupervisedGatewayProcess)
    gateway._state_lock = threading.RLock()
    process = _StubbornProcess()
    gateway._process = process
    gateway._job = None
    gateway._log_label = "test gateway"

    gateway._discard_current()

    assert process.terminate_calls == 1
    assert process.kill_calls == 1
    assert not process.alive
    assert gateway._process is None
    assert gateway._job is None
