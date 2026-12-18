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
from mdtpdb.core.logger import log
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
    """Coordinator-side handle for the supervised PostgreSQL gateway child."""

    def __init__(
        self,
        config,
        endpoints: list[str],
        startup_timeout: float = 30.0,
        restart_delay: float = 1.0,
    ) -> None:
        self._context = mp.get_context("spawn")
        self._config = config
        self._endpoints = list(endpoints)
        self._startup_timeout = float(startup_timeout)
        self._restart_delay = max(0.05, float(restart_delay))
        self._stop_requested = threading.Event()
        self._state_lock = threading.RLock()
        self._process = None
        self._job = None
        self._launch()

    def _launch(self) -> None:
        with self._state_lock:
            if self._stop_requested.is_set():
                return
            ready = self._context.Queue()
            process = self._context.Process(
                target=_gateway_main,
                args=(ready, self._config, self._endpoints),
                name="mdtpdb-pg-gateway",
                daemon=True,
            )
            process.start()
            job = ProcessJob.attach(process)
            try:
                status, message = ready.get(timeout=self._startup_timeout)
            except Exception as exc:
                process.terminate()
                process.join(timeout=5)
                if job is not None:
                    job.close()
                raise StartupError(
                    "PostgreSQL gateway did not start"
                ) from exc
            if status != "ok":
                process.join(timeout=5)
                if job is not None:
                    job.close()
                raise StartupError(
                    f"Cannot start PostgreSQL gateway: {message}"
                )
            if self._stop_requested.is_set():
                process.terminate()
                process.join(timeout=5)
                if job is not None:
                    job.close()
                return
            self._process = process
            self._job = job

    def _current_process(self):
        with self._state_lock:
            return self._process

    def _discard_current(self) -> None:
        with self._state_lock:
            process = self._process
            job = self._job
            self._process = None
            self._job = None
        if process is not None and process.is_alive():
            process.terminate()
            process.join(timeout=5)
        elif process is not None:
            process.join(timeout=1)
        if job is not None:
            job.close()

    def serve(self) -> None:
        try:
            while not self._stop_requested.is_set():
                process = self._current_process()
                if process is None:
                    try:
                        self._launch()
                    except Exception:
                        log.exception(
                            "pg gateway: restart failed; retrying"
                        )
                        if self._stop_requested.wait(self._restart_delay):
                            break
                        continue
                    process = self._current_process()
                    if process is None:
                        if self._stop_requested.wait(self._restart_delay):
                            break
                        continue
                process.join()
                if self._stop_requested.is_set():
                    break
                log.warning(
                    "pg gateway exited unexpectedly; restarting"
                )
                self._discard_current()
                if self._stop_requested.wait(self._restart_delay):
                    break
        except KeyboardInterrupt:
            raise

    def stop(self) -> None:
        self._stop_requested.set()
        self._discard_current()

    def __del__(self):
        try:
            self.stop()
        except Exception:
            pass
