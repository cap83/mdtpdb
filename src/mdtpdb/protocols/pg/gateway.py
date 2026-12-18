"""PostgreSQL gateway process.

The public PostgreSQL listener and its connection handlers run in a supervised
child process. The gateway owns no catalog state, DML queue or session workers;
it reaches the coordinator through the gateway RPC surface and opens Flight
sessions against the coordinator's Flight listener.
"""

from __future__ import annotations

import multiprocessing as mp
import socket
import threading
import time

from mdtpdb.core.errors import StartupError
from mdtpdb.core.process_job import ProcessJob
from mdtpdb.core.process_watchdog import start_parent_watchdog
from mdtpdb.protocols.gateway_rpc import GatewayServerProxy
from mdtpdb.protocols.pg.server import MdtpPostgresServer


def _wait_for_port(host: str, port: int, timeout: float = 15.0) -> None:
    target = "127.0.0.1" if host in ("", "0.0.0.0", "::") else host
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((target, port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(
        f"PostgreSQL gateway did not open {target}:{port}"
    )


def _gateway_main(ready_queue, config, endpoints) -> None:
    start_parent_watchdog()
    try:
        proxy = GatewayServerProxy(endpoints, config)
        listener = MdtpPostgresServer(proxy, config.host, config.pg_port)
        thread = threading.Thread(
            target=listener.serve,
            name="mdtpdb-pg-gateway-serve",
            daemon=True,
        )
        thread.start()
        _wait_for_port(config.host, config.pg_port)
        ready_queue.put(("ok", ""))
        thread.join()
    except BaseException as exc:
        try:
            ready_queue.put(("error", str(exc)))
        except Exception:
            pass


class PgGatewayProcess:
    """Coordinator-side handle for the PostgreSQL gateway child."""

    def __init__(
        self,
        config,
        endpoints: list[str],
        startup_timeout: float = 30.0,
    ) -> None:
        self._context = mp.get_context("spawn")
        self._ready = self._context.Queue()
        self._process = self._context.Process(
            target=_gateway_main,
            args=(self._ready, config, list(endpoints)),
            name="mdtpdb-pg-gateway",
            daemon=True,
        )
        self._process.start()
        self._job = ProcessJob.attach(self._process)
        self._closed = False
        try:
            status, message = self._ready.get(timeout=startup_timeout)
        except Exception as exc:
            self._process.terminate()
            self._process.join(timeout=5)
            if self._job is not None:
                self._job.close()
                self._job = None
            raise StartupError(
                "PostgreSQL gateway did not start"
            ) from exc
        if status != "ok":
            self._process.join(timeout=5)
            if self._job is not None:
                self._job.close()
                self._job = None
            raise StartupError(
                f"Cannot start PostgreSQL gateway: {message}"
            )

    def serve(self) -> None:
        try:
            self._process.join()
        except KeyboardInterrupt:
            raise

    def stop(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._process.is_alive():
            self._process.terminate()
            self._process.join(timeout=5)
        if getattr(self, "_job", None) is not None:
            self._job.close()
            self._job = None

    def __del__(self):
        try:
            self.stop()
        except Exception:
            pass
