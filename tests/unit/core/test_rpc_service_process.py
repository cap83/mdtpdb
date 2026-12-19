import time

from mdtpdb.runtime.rpc_service_process import RpcServiceProcess


def _service_child(ready, stop):
    ready.put(("ok", ["tcp://127.0.0.1:1"]))
    stop.wait()


def test_rpc_service_process_restarts_unexpected_child_exit():
    service = RpcServiceProcess(
        target=_service_child,
        args=(),
        name="test-rpc-service",
        startup_timeout=10.0,
        restart_delay=0.05,
    )
    try:
        first = service._process
        assert first is not None
        first.terminate()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with service._state_lock:
                current = service._process
            if current is not None and current.pid != first.pid:
                break
            time.sleep(0.05)
        else:
            raise AssertionError("service child was not restarted")
        assert current.pid != first.pid
        assert service._clients is not None
    finally:
        service.close()
